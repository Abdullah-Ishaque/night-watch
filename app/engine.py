"""One simulated night: ordering, state, ledger and the decision pipeline."""
import asyncio
import json

from .compiler import compile_ruleset, CompileError
from .features import compute_fact, epoch, parse_ts, DHAKA
from .keywords import MONEY_IN, MONEY_OUT, EVENT_KEYWORDS, ALL_KEYWORDS
from .rules import run_rules, facts_read, ordered

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def payload_key(ev):
    """Identity of a delivery. received_at is network noise, so it is ignored."""
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"},
                      sort_keys=True, ensure_ascii=False)


class Session:
    def __init__(self, sid, start_event):
        cfg = start_event["config"]
        self.sid = sid
        self.cfg = cfg
        self.gap_s = cfg.get("gap_timeout_ms", 1500) / 1000.0
        self.capacity = cfg.get("hold_capacity_per_hour", 0)
        self.accounts = {}
        for a in cfg.get("accounts", []):
            self.accounts[a["account_id"]] = {"customer_id": a["customer_id"],
                                              "available": a["balance"], "frozen": False}
        self.ruleset_raw = cfg.get("rules") or {}
        self.default = (self.ruleset_raw.get("default") or {"decision": "APPROVE", "reason": "NONE"})
        self.rules = []                  # compiled rules (empty until compiled)
        self.next_seq = 1
        self.responses = {}              # seq -> (status, body, payload_key)
        self.events = {}                 # seq -> processed event
        self.given_up = set()
        self.parked = {}                 # seq -> (event, future, payload_key)
        self.history = []
        self.holds = {}                  # seq -> {"account", "amount", "to", "open"}
        self.holds_per_hour = {}
        self.confirmed_fraud = set()
        self.draining = False
        self.timer = None
        self.timer_for = None
        self.ended = False

    # ------------------------------------------------------------------ ordering
    async def submit(self, ev):
        """Called for every valid delivery. Returns (status, body)."""
        seq = ev["seq"]
        pk = payload_key(ev)
        if seq in self.responses:
            status, body, first_pk = self.responses[seq]
            if first_pk != pk:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return status, body
        if seq in self.given_up or seq < self.next_seq:
            return 409, {"error": "STALE_SEQ"}
        if seq in self.parked:
            _, fut, first_pk = self.parked[seq]
            if first_pk != pk:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await asyncio.shield(fut)
        fut = asyncio.get_running_loop().create_future()
        self.parked[seq] = (ev, fut, pk)
        await self.drain()
        return await asyncio.shield(fut)

    async def drain(self):
        if self.draining:
            return
        self.draining = True
        try:
            while self.next_seq in self.parked:
                seq = self.next_seq
                ev, fut, pk = self.parked.pop(seq)
                try:
                    status, body = await self.process(ev)
                except Exception as exc:  # never crash the night
                    print(f"[engine] error on {self.sid}#{seq}: {exc!r}", flush=True)
                    status, body = 200, self.safe_default(ev)
                self.responses[seq] = (status, body, pk)
                self.events[seq] = ev
                self.next_seq += 1
                if not fut.done():
                    fut.set_result((status, body))
        finally:
            self.draining = False
        self.arm_timer()

    def arm_timer(self):
        """If later events wait for a missing seq, give that seq gap_timeout to arrive."""
        if not self.parked or self.next_seq in self.parked:
            return
        if self.timer is not None and not self.timer.done() and self.timer_for == self.next_seq:
            return
        if self.timer is not None and not self.timer.done():
            self.timer.cancel()
        self.timer_for = self.next_seq
        self.timer = asyncio.get_running_loop().create_task(self._gap_wait(self.next_seq))

    async def _gap_wait(self, waiting_for):
        await asyncio.sleep(self.gap_s)
        if self.next_seq != waiting_for or self.draining:
            return
        # give up every missing seq below the earliest waiting event
        if not self.parked:
            return
        lowest = min(self.parked)
        while self.next_seq < lowest and self.next_seq not in self.parked:
            self.given_up.add(self.next_seq)
            self.next_seq += 1
        self.timer = None
        await self.drain()

    # ---------------------------------------------------------------- processing
    async def process(self, ev):
        t = ev["type"]
        ev["_t"] = epoch(ev["ts"])
        if t == "SESSION_START":
            ok = await self.load_rules(self.ruleset_raw)
            self.history.append(ev)
            return (200, dict(ACK)) if ok else (422, {"error": "COMPILATION_FAILED"})
        if t == "RULES_UPDATE":
            ok = await self.load_rules(ev["rules"])
            self.history.append(ev)
            return (200, dict(ACK)) if ok else (422, {"error": "COMPILATION_FAILED"})
        if t == "ANALYST_VERDICT":
            self.apply_verdict(ev)
            self.history.append(ev)
            return 200, dict(ACK)
        if t == "SESSION_END":
            self.ended = True
            self.history.append(ev)
            return 200, dict(ACK)
        if t in MONEY_IN or t in MONEY_OUT:
            body = self.money(ev)
            self.history.append(ev)
            return 200, body
        self.history.append(ev)       # LOGIN, SIM_SWAP, DEVICE_CHANGE, ...
        return 200, dict(ACK)

    async def load_rules(self, ruleset):
        try:
            compiled = await compile_ruleset(ruleset)
        except CompileError as exc:
            print(f"[engine] compile failed on {self.sid}: {exc}", flush=True)
            if not self.rules and ruleset is self.ruleset_raw:
                self.default = ruleset.get("default") or self.default
            return False
        except Exception as exc:
            print(f"[engine] compile crashed on {self.sid}: {exc!r}", flush=True)
            return False
        self.rules = compiled
        self.default = ruleset.get("default") or {"decision": "APPROVE", "reason": "NONE"}
        return True

    def apply_verdict(self, ev):
        ref = ev["ref_seq"]
        verdict = ev["verdict"]
        h = self.holds.get(ref)
        if h is not None and h["open"]:
            h["open"] = False
            if verdict == "FRAUD":
                self.accounts[h["account"]]["available"] += h["amount"]
            else:  # LEGIT: the reservation becomes the final debit
                if h["to"] is not None and h["to"] in self.accounts:
                    self.accounts[h["to"]]["available"] += h["amount"]
        if verdict == "FRAUD":
            target = self.events.get(ref)
            if target is not None and target.get("type") == "TRANSFER":
                self.confirmed_fraud.add(target["counterparty"]["account_id"])

    def safe_default(self, ev):
        if ev.get("type") in MONEY_IN or ev.get("type") in MONEY_OUT:
            acct = self.accounts.get(ev.get("account_id"), {})
            return {"decision": "DECLINE", "reason_codes": ["NONE"], "matched_rules": [],
                    "actions": [], "balance_after": acct.get("available"), "facts": {},
                    "explanation": "internal error"}
        return dict(ACK)

    # ---------------------------------------------------------- money pipeline
    def money(self, ev):
        t = ev["type"]
        acct_id = ev["account_id"]
        acct = self.accounts[acct_id]
        amount = ev["amount"]

        # 1. money coming in
        if t in MONEY_IN:
            acct["available"] += amount
            return self._resp("APPROVE", ["NONE"], [], [], acct["available"], {},
                              f"APPROVE: {t} of {amount} credited to {acct_id}.")
        # 2. frozen
        if acct["frozen"]:
            return self._resp("DECLINE", ["ACCOUNT_FROZEN"], [], [], acct["available"], {},
                              f"DECLINE: account {acct_id} is frozen.")
        # 3. funds
        if acct["available"] < amount:
            return self._resp("DECLINE", ["INSUFFICIENT_FUNDS"], [], [], acct["available"], {},
                              f"DECLINE: available balance {acct['available']} is lower than {amount}.")
        # 4. rule engine
        ctx = {"balance_before": acct["available"], "confirmed_fraud": self.confirmed_fraud}
        needed = []
        for r in ordered(self.rules):
            for f in facts_read(r["when"], []):
                if f not in needed:
                    needed.append(f)
        values = {f: compute_fact(f, ev, self.history, ctx) for f in needed}
        decision, reasons, matched, freeze = run_rules(self.rules, self.default, values)
        facts_out = {f: values[f] for f in needed
                     if f in ALL_KEYWORDS and f not in EVENT_KEYWORDS}

        # 5. hold capacity (by the Dhaka hour in which the event happened)
        hour_key = parse_ts(ev["ts"]).astimezone(DHAKA).strftime("%Y-%m-%dT%H")
        note = ""
        if decision == "HOLD":
            used = self.holds_per_hour.get(hour_key, 0)
            if used >= self.capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                note = " (analyst capacity for this hour used up)"
            else:
                self.holds_per_hour[hour_key] = used + 1

        # 6. freeze
        actions = []
        if decision == "DECLINE" and freeze:
            actions = [{"type": "FREEZE", "account_id": acct_id}]
            acct["frozen"] = True

        # 7. apply money effect
        to = None
        if t == "TRANSFER" and ev.get("rail") == "INTERNAL":
            to = ev["counterparty"]["account_id"]
        if decision == "APPROVE":
            acct["available"] -= amount
            if to is not None and to in self.accounts:
                self.accounts[to]["available"] += amount
        elif decision == "HOLD":
            acct["available"] -= amount
            self.holds[ev["seq"]] = {"account": acct_id, "amount": amount, "to": to, "open": True}

        by = ", ".join(matched) if matched else "default rule"
        shown = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts_out.items())
        expl = f"{decision} by {by} ({', '.join(reasons)}){note}; facts: {shown or 'none'}."
        return self._resp(decision, reasons, matched, actions, acct["available"], facts_out, expl)

    @staticmethod
    def _resp(decision, reasons, matched, actions, balance, facts, expl):
        return {"decision": decision, "reason_codes": list(reasons), "matched_rules": list(matched),
                "actions": actions, "balance_after": balance, "facts": facts, "explanation": expl}
