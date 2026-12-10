"""Extra scenario tests (duplicates, stale, gap, freeze, verdicts, INTERNAL, capacity,
validation, 30-request burst).  Needs the server started with RULES_FIXTURE=tests/fixture_scenarios.json
Usage: python tests/scenarios.py http://localhost:8000"""
import asyncio, json, random, sys, time, uuid
import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
CUST = lambda cid: {"id": cid, "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
                    "home_geo": "Rajshahi", "account_age_days": 1000, "last_active_days": 1}
RULES = {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
    {"id": "T-CF", "priority": 1, "enabled": True, "text": "TXT-CF"},
    {"id": "T-DEC", "priority": 5, "enabled": True, "text": "TXT-DEC"},
    {"id": "T-HOLD", "priority": 10, "enabled": True, "text": "TXT-HOLD"},
    {"id": "T-OFF", "priority": 0, "enabled": False, "text": "TXT-OFF"}]}
FAILS = []

def ts(m):  # minutes after 23:00
    h, mm = divmod(m, 60)
    return f"2026-12-10T{23 + h:02d}:{mm:02d}:00+06:00" if h == 0 else f"2026-12-11T{h - 1:02d}:{mm:02d}:00+06:00"

def ev(sid, seq, typ, m, **kw):
    e = {"session_id": sid, "seq": seq, "type": typ, "ts": ts(m), "received_at": ts(m)}
    e.update(kw); return e

def tr(sid, seq, m, acct, cust, amt, cp="X-9", rail="NPSB", first_seen=None):
    return ev(sid, seq, "TRANSFER", m, customer=CUST(cust), account_id=acct, amount=amt, rail=rail,
              device_id="D-1", geo="Dhaka", counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen})

def check(name, got, **exp):
    st, body = got
    for k, v in exp.items():
        val = st if k == "status" else body.get(k)
        if val != v:
            FAILS.append(f"{name}: {k} = {val!r}, expected {v!r}")
            print("FAIL", name, k, val, "!=", v); return
    print("OK  ", name)

async def main():
    async with httpx.AsyncClient(timeout=10) as c:
        async def send(e, raw=None):
            r = await c.post(BASE + "/decide", content=raw if raw is not None else json.dumps(e),
                             headers={"content-type": "application/json"})
            return r.status_code, r.json()
        sid = "S-" + uuid.uuid4().hex[:6]
        start = ev(sid, 1, "SESSION_START", 0, config={"night_start": ts(0), "night_end": ts(300),
                  "hold_capacity_per_hour": 2, "gap_timeout_ms": 1500, "rules": RULES,
                  "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                               {"account_id": "A-2", "customer_id": "C-2", "balance": 5000}]})
        # validation
        check("malformed json", await send(None, raw="{bad"), status=400, error="MALFORMED_JSON")
        check("json array", await send(None, raw="[1]"), status=400, error="MALFORMED_JSON")
        check("unknown session", await send(ev("S-none", 2, "SIM_SWAP", 1, customer=CUST("C-1"))), status=400, error="UNKNOWN_SESSION")
        check("start", await send(start), status=200, decision="ACK")
        check("dup start", await send(start), status=200, decision="ACK")
        check("unknown type", await send(ev(sid, 2, "WIRE", 1)), status=400, error="UNKNOWN_TYPE")
        bad = tr(sid, 2, 1, "A-1", "C-1", 500); del bad["counterparty"]["first_seen"]
        check("first_seen key missing", await send(bad), status=400, error="MISSING_FIELD")
        check("amount bool", await send(tr(sid, 2, 1, "A-1", "C-1", True)), status=400, error="INVALID_FIELD")
        check("amount 0", await send(tr(sid, 2, 1, "A-1", "C-1", 0)), status=400, error="INVALID_FIELD")
        check("unknown account", await send(tr(sid, 2, 1, "A-7", "C-1", 50)), status=400, error="UNKNOWN_ACCOUNT")
        check("internal to unknown", await send(tr(sid, 2, 1, "A-1", "C-1", 50, cp="A-9", rail="INTERNAL")), status=400, error="UNKNOWN_ACCOUNT")
        check("bad ts", await send({**tr(sid, 2, 1, "A-1", "C-1", 50), "ts": "2026-12-10 23:01"}), status=400, error="INVALID_FIELD")
        # seq 2 approve
        s2 = tr(sid, 2, 1, "A-1", "C-1", 500)
        check("approve small", await send(s2), decision="APPROVE", balance_after=99500, matched_rules=[])
        check("duplicate same", await send({**s2, "received_at": ts(3)}), decision="APPROVE", balance_after=99500)
        check("duplicate different", await send({**s2, "amount": 501}), status=409, error="PAYLOAD_MISMATCH")
        # seq 3 lost: seq 4 must wait for the gap timeout, then seq 3 is stale
        t0 = time.monotonic()
        r4 = await send(ev(sid, 4, "SIM_SWAP", 4, customer=CUST("C-1")))
        waited = time.monotonic() - t0
        check(f"gap wait ({waited:.2f}s)", r4, decision="ACK")
        if not 1.3 < waited < 3: FAILS.append(f"gap wait {waited}")
        check("late copy stale", await send(ev(sid, 3, "LOGIN", 3, customer=CUST("C-1"), device_id="D", geo="X", success=False)), status=409, error="STALE_SEQ")
        # seq 5 hold
        check("hold", await send(tr(sid, 5, 5, "A-1", "C-1", 2000)), decision="HOLD", reason_codes=["ACCOUNT_TAKEOVER"],
              matched_rules=["T-HOLD"], balance_after=97500)
        check("verdict FRAUD", await send(ev(sid, 6, "ANALYST_VERDICT", 6, ref_seq=5, verdict="FRAUD")), decision="ACK")
        r7 = await send(tr(sid, 7, 7, "A-1", "C-1", 100))
        check("confirmed fraud payee", r7, decision="DECLINE", matched_rules=["T-CF"], balance_after=99500, actions=[])
        check("facts", (r7[0], r7[1]["facts"]), **{"counterparty.confirmed_fraud": True, "account.balance": None})
        check("verdict repeat (no money)", await send(ev(sid, 8, "ANALYST_VERDICT", 8, ref_seq=5, verdict="FRAUD")), decision="ACK")
        check("decline+freeze", await send(tr(sid, 9, 9, "A-1", "C-1", 60000, cp="X-5")), decision="DECLINE",
              actions=[{"type": "FREEZE", "account_id": "A-1"}], matched_rules=["T-DEC"], balance_after=99500)
        check("frozen", await send(tr(sid, 10, 10, "A-1", "C-1", 10, cp="X-5")), decision="DECLINE",
              reason_codes=["ACCOUNT_FROZEN"], matched_rules=[], balance_after=99500)
        check("salary into frozen", await send(ev(sid, 11, "SALARY_CREDIT", 11, customer=CUST("C-1"), account_id="A-1",
              amount=1000, source="ACME")), decision="APPROVE", balance_after=100500, reason_codes=["NONE"])
        check("internal hold (2nd hold this hour)", await send(tr(sid, 12, 12, "A-2", "C-2", 1000, cp="A-1", rail="INTERNAL")),
              decision="HOLD", balance_after=4000)
        check("capacity exceeded", await send(tr(sid, 13, 13, "A-2", "C-2", 1000, cp="X-5")), decision="APPROVE",
              reason_codes=["HOLD_CAPACITY_EXCEEDED"], matched_rules=["T-HOLD"], balance_after=3000)
        check("verdict LEGIT internal", await send(ev(sid, 14, "ANALYST_VERDICT", 14, ref_seq=12, verdict="LEGIT")), decision="ACK")
        check("receiver credited", await send(ev(sid, 15, "REMITTANCE_IN", 15, customer=CUST("C-1"), account_id="A-1",
              amount=1, source_country="QA")), balance_after=101501)
        check("insufficient", await send(tr(sid, 16, 16, "A-2", "C-2", 9999, cp="X-5")), decision="DECLINE",
              reason_codes=["INSUFFICIENT_FUNDS"], balance_after=3000)
        check("new hour, hold ok", await send(tr(sid, 17, 61, "A-2", "C-2", 1000, cp="X-5")), decision="HOLD", balance_after=2000)
        check("end", await send(ev(sid, 18, "SESSION_END", 62)), decision="ACK")

        # burst: 30 concurrent transfers, shuffled, 10 fit in the balance
        sid2 = "B-" + uuid.uuid4().hex[:6]
        st = ev(sid2, 1, "SESSION_START", 0, config={"night_start": ts(0), "night_end": ts(300),
               "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
               "rules": {"version": "E", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
               "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}]})
        await send(st)
        evs = [tr(sid2, s, s, "A-1", "C-1", 1000) for s in range(2, 32)]
        random.shuffle(evs)
        outs = await asyncio.gather(*(send(e) for e in evs))
        by_seq = sorted(zip([e["seq"] for e in evs], outs))
        ok = all((o[1]["decision"] == "APPROVE") == (s <= 11) for s, o in by_seq) and by_seq[-1][1][1]["balance_after"] == 0
        print("OK  " if ok else "FAIL", "burst of 30 in random order")
        if not ok: FAILS.append("burst")
    print("\nALL PASSED" if not FAILS else f"\n{len(FAILS)} FAILED: {FAILS}")

asyncio.run(main())
