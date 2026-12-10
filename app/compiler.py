"""Turns the desk's spoken English rules into exact compiled rules.

How it works
  1. The OUTCOME (decision, reason, freeze, stop) is read with plain regexes,
     because the desk always uses fixed words for it (Rule Language 1.7).
  2. The CONDITION is produced by an LLM (Gemini / Groq / any OpenAI-compatible
     API) that is given the full keyword table and the wording conventions.
  3. Automatic checks: every number and every quoted string of the text must
     appear in the compiled condition; every window number used in a feature
     name must appear in the text; the structure must be valid. A rule that
     fails the checks is retried once with the problems listed.
  4. Results are cached by text, so the same sentence is compiled only once.

Environment variables
  GEMINI_API_KEY, GEMINI_MODEL        (Google AI Studio key)
  GROQ_API_KEY, GROQ_MODEL            (console.groq.com key)
  OPENAI_API_KEY, OPENAI_MODEL, OPENAI_BASE_URL  (any OpenAI-compatible API)
  LLM_ORDER        e.g. "gemini,groq,openai" (default)
  COMPILE_BUDGET_S total seconds allowed for one ruleset (default 6.5)
  RULES_FIXTURE    path of a JSON file {text: {"when": ...}} used for tests
"""
import asyncio
import json
import os
import re
import time

import httpx

from .keywords import ALL_KEYWORDS, DECISIONS, REASONS


class CompileError(Exception):
    pass


OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}

# --------------------------------------------------------------------------
# Prompt
# --------------------------------------------------------------------------
SYSTEM_PROMPT = r"""
You translate a bank risk desk's spoken fraud rules (English) into an exact JSON condition language.
You must be EXACT and LITERAL. Never add conditions, never drop conditions, never "fix" a rule that looks wrong.

## Condition language
condition = {"fact": KEYWORD, "op": OP, "value": VALUE}
          | {"all": [condition, ...]}   (every child true; "both A and B", "all of these", "three things: ...", "and")
          | {"any": [condition, ...]}   (at least one true; "either A or B", "any one of these")
          | {"not": condition}           ("it is not the case that ...", covers the whole group it is said over)
OP: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing

## Wording conventions (always followed by the desk)
- "X or more" / "at least X" -> gte X.  "X or less" / "no more than X" -> lte X.  "more than X" -> gt X.  "less than X" -> lt X.
- "is not equal to" / "is something other than" -> neq.   "is missing or null" -> is_missing (value null).
- "is one of ..." -> in [list, in order].  "is none of ..." -> not_in [list] (also for one element).
- "contains any of these, ignoring case: ..." -> contains_any [list of strings].
- "one of an empty list of values, which is never true" -> in [].  "none of an empty list" -> not_in [].
- "all of an empty list of conditions are met, which is always true" -> {"all": []}; "any of an empty list ... never true" -> {"any": []}.
- Numbers are written in digits exactly; copy them exactly (they may be negative or very large). Values are integers.
- Quoted text "..." is an exact string value: keep case, spacing, Bangla, punctuation exactly.
- Booleans: true / false. If the text names a different type ("the number 1", "the string \"7000\""), use that type exactly
  (the number 1 -> 1, the string "7000" -> "7000") even if it can never match.
- Enum values said in plain words: rails NPSB, BEFTN, RTGS, INTERNAL ("sent by RTGS" -> event.rail eq "RTGS");
  segments STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL ("elderly customers" -> event.customer.segment eq "ELDERLY");
  age bands "18-25","26-35","36-45","46-59","60+" ("aged 60 or more" -> event.customer.age_band eq "60+");
  entry modes ONLINE, POS; verdicts FRAUD, LEGIT; event types (see below).
- "Outgoing payments" always means the four kinds: transfers, MFS cash-outs, card payments, bill payments.
- When the event type is stated as its own condition ("the event is a card payment", "it's an MFS cash-out"), use
  {"fact":"event.type","op":"eq","value":"CARD_TXN"}. But "a transfer to a payee they have never paid before" is ONE
  condition: counterparty.is_new eq true (do NOT add an event.type leaf for it).
- If the text refers to something that is NOT exactly one keyword below (e.g. a "risk score", or a window that the
  table does not define such as failed logins in 50 minutes), use the fact name "undefined.<short_name>" with the
  operator and value as said. NEVER approximate it with a similar keyword or another window.

## Event types (value of event.type)
LOGIN (login), DEVICE_CHANGE (device change), SIM_SWAP (SIM swap), PASSWORD_RESET (password reset),
BENEFICIARY_ADD (beneficiary add / saved a new payee), TRANSFER (transfer), MFS_CASHOUT (MFS cash-out),
CARD_TXN (card payment), BILL_PAY (bill payment), SALARY_CREDIT (salary credit), REMITTANCE_IN (incoming remittance),
ANALYST_VERDICT (analyst verdict)

## Keywords: event fields (the current event)
event.type, event.amount (the amount in Taka), event.account_id (customer's own account),
event.customer.id, event.customer.segment, event.customer.age_band, event.customer.account_age_days (days since account opened),
event.customer.last_active_days (days since last active before tonight), event.customer.avg_monthly_out (average monthly outgoing amount),
event.customer.home_geo (usual city/district), event.geo (where this event was made), event.device_id (device used),
event.rail, event.memo (free text the customer wrote), event.counterparty.account_id (payee's account),
event.counterparty.bank, event.counterparty.name (payee's name), event.counterparty.first_seen (date first paid this payee, or null),
event.agent_id (MFS agent), event.card_id, event.merchant.id, event.merchant.category (what the merchant sells),
event.merchant.country, event.entry_mode, event.biller_category (kind of bill), event.source (who paid the salary),
event.source_country (where the remittance came from), event.success (login worked), event.old_device_id, event.new_device_id,
event.method (password reset method), event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name,
event.ref_seq, event.verdict

## Keywords: built-in facts
account.balance: what the customer could still spend from the account just before this event (available balance)
txn.hour: the hour a Dhaka clock showed when the event happened, 0-23
txn.geo_is_home: whether the event's place (geo) is exactly the customer's usual place (home_geo)  [boolean]
txn.amount_pct_of_monthly_avg: the amount as a whole percentage of the customer's average monthly outgoing amount
counterparty.is_new: the payee is one this customer has never paid before (first_seen is null)  [boolean]
counterparty.first_seen_days: how many days ago (Dhaka calendar) the customer first paid this payee
counterparty.confirmed_fraud: the bank's analysts have confirmed this payee as a fraudster  [boolean]
counterparty.mins_since_beneficiary_add: full minutes since this customer last added this payee as a beneficiary

## Keywords: features (history of the night). "Before this event/one" windows include both ends.
Unless marked (INCLUDES CURRENT), the current event does NOT count.
f.agents_90m: number of different MFS agents among the MFS cash-outs of the same account in the 90 minutes before (INCLUDES CURRENT)
f.bills_20m: number of bill payments of the same account in the 20 minutes before
f.card_30m: number of card payments with the same card in the 30 minutes before
f.card_cnt_5m: number of card payments with the same card in the 5 minutes before
f.card_count_10m: number of card payments with the same card in the 10 minutes before
f.card_txn_15m: number of card payments with the same card in the 15 minutes before
f.card_max_120m: largest amount among card payments with the same card in the 120 minutes before (INCLUDES CURRENT)
f.card_max_30m: largest amount among card payments with the same card in the 30 minutes before
f.small_card_10m: number of card payments with the same card of 100 Taka or less (amount at most 100) in the 10 minutes before
f.cash_count_60m: number of MFS cash-outs of the same CUSTOMER in the 60 minutes before
f.cash_max_45m: largest amount among MFS cash-outs of the same account in the 45 minutes before
f.cashouts_10m: number of MFS cash-outs of the same account in the 10 minutes before
f.cp_senders_30m: number of different sending accounts among transfers to the same payee account in the 30 minutes before (INCLUDES CURRENT)
f.senders_15m: number of different sending accounts among transfers to the same payee account in the 15 minutes before (INCLUDES CURRENT)
f.senders_to_cp_60m: number of different sending accounts among transfers to the same payee account in the 60 minutes before (INCLUDES CURRENT)
f.payers_60m: number of different sending accounts among transfers to the same payee account in the 60 minutes before (current does NOT count)
f.cust_amt_60m: sum of amounts over the transfers or logins of the same customer in the 60 minutes before
f.dev_big_60m: number of transfers or MFS cash-outs from the same device with amount 10000 or more in the 60 minutes before
f.dev_fail_30m: number of failed logins on the same device in the 30 minutes before
f.dev_people_60m: number of different customers among logins or transfers on the same device in the 60 minutes before
f.devices_60m: number of different devices among the logins of the same customer in the 60 minutes before
f.failed_25m: number of failed logins of the same customer in the 25 minutes before
f.failed_logins_20m / f.failed_logins_30m / f.failed_logins_45m / f.failed_logins_60m: number of failed logins of the same customer in the N minutes before (ONLY N = 20, 30, 45, 60)
f.last_memo: the memo of the latest earlier transfer of the same account
f.last_out_memo: the memo of the latest earlier transfer or MFS cash-out of the same account
f.last_reset_method: the method of the latest earlier password reset of the same customer
f.mins_since_device_change: whole minutes since the customer's latest earlier device change
f.mins_since_fail: whole minutes since the customer's latest earlier failed login
f.mins_since_login: whole minutes since the customer's latest earlier successful login
f.mins_since_out: whole minutes since the account's latest earlier outgoing payment
f.mins_since_reset: whole minutes since the customer's latest earlier password reset
f.mins_since_sim_swap: whole minutes since the customer's latest earlier SIM swap ("SIM was swapped N minutes ago or less" -> lte N)
f.new_device: the new device of the customer's latest earlier device change
f.out_cnt_60m: number of outgoing payments of the same account in the 60 minutes before
f.out_count_10m / _15m / _20m / _25m / _30m: number of outgoing payments of the same account in the N minutes before (ONLY N = 10, 15, 20, 25, 30)
f.out_new_sum_90m: sum of amounts over the transfers of the same account to never-before-paid payees in the 90 minutes before
f.out_sum_30m_inc: sum of amounts of outgoing payments of the same account in the 30 minutes before (INCLUDES CURRENT)
f.out_sum_15m / _30m / _60m / _90m: sum of amounts of outgoing payments of the same account in the N minutes before, current not counted (ONLY N = 15, 30, 60, 90)
f.tr_max_60m: largest amount among transfers of the same account in the 60 minutes before

## Outcome words
decision: "approve it" -> APPROVE, "hold it (for the analysts)" -> HOLD, "decline it" -> DECLINE
reason: "as an account takeover" ACCOUNT_TAKEOVER, "as mule activity" MULE_ACTIVITY, "as a social engineering scam"
SOCIAL_ENGINEERING_SCAM, "as card testing" CARD_TESTING, "as a dormant reactivation" DORMANT_REACTIVATION, "with no fraud reason" NONE
freeze: "freeze the account" -> true, otherwise false.  stop: "don't check any further rules" -> true, "keep checking the rest" -> false.

## Example
Text: "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap
was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least
50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in
the 10 minutes before this one. Once that matches, don't check any further rules."
Output rule:
{"id":"R-ATO-02","when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},
{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},
"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true,"stop":true}

Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60
minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Output rule:
{"id":"R-ATO-03","when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},
"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false,"stop":false}

## Output
Return ONLY a JSON object: {"rules": [ {"id": ..., "when": ..., "decision": ..., "reason": ..., "freeze": ..., "stop": ...}, ... ]}
one entry per input rule, same ids.
""".strip()


# --------------------------------------------------------------------------
# Outcome by regex
# --------------------------------------------------------------------------
REASON_PHRASES = {
    "ACCOUNT_TAKEOVER": "account takeover",
    "MULE_ACTIVITY": "mule activity",
    "SOCIAL_ENGINEERING_SCAM": "social engineering scam",
    "CARD_TESTING": "card testing",
    "DORMANT_REACTIVATION": "dormant reactivation",
    "NONE": "no fraud reason",
}


def _strip_quotes(text):
    return re.sub(r'"[^"]*"|“[^”]*”', '""', text)


def parse_outcome(text):
    """Return dict with any of decision/reason/freeze/stop that could be read for sure."""
    t = _strip_quotes(text).replace("’", "'").lower()
    out = {}
    fams = set()
    if re.search(r"\bdeclin", t):
        fams.add("DECLINE")
    if re.search(r"\bhold\b", t):
        fams.add("HOLD")
    if re.search(r"\bapprov", t):
        fams.add("APPROVE")
    if len(fams) == 1:
        out["decision"] = fams.pop()
    found = [k for k, p in REASON_PHRASES.items() if p in t]
    if len(found) == 1:
        out["reason"] = found[0]
    out["freeze"] = bool(re.search(r"\bfreez", t))
    if "keep checking" in t:
        out["stop"] = False
    elif "further rules" in t or "further rule" in t:
        out["stop"] = True
    return out


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------
def _valid_cond(c, depth=0):
    if depth > 8 or not isinstance(c, dict):
        return False
    if "all" in c or "any" in c:
        lst = c.get("all", c.get("any"))
        return isinstance(lst, list) and all(_valid_cond(x, depth + 1) for x in lst)
    if "not" in c:
        return _valid_cond(c["not"], depth + 1)
    if not isinstance(c.get("fact"), str) or c.get("op") not in OPS:
        return False
    if c["op"] == "is_missing":
        return True
    if "value" not in c:
        return False
    v = c["value"]
    if c["op"] in ("in", "not_in", "contains_any"):
        return isinstance(v, list)
    return True


def _walk(c, facts, values):
    if not isinstance(c, dict):
        return
    if "all" in c or "any" in c:
        for x in c.get("all", c.get("any", [])):
            _walk(x, facts, values)
    elif "not" in c:
        _walk(c["not"], facts, values)
    else:
        facts.append(c.get("fact"))
        v = c.get("value")
        if isinstance(v, list):
            values.extend(v)
        else:
            values.append(v)


def check_rule(text, when):
    """Return a list of problems (empty = looks right)."""
    if not _valid_cond(when):
        return ["the condition structure is invalid"]
    problems = []
    facts, values = [], []
    _walk(when, facts, values)
    dump = json.dumps(when, ensure_ascii=False)
    str_values = {v for v in values if isinstance(v, str)}
    # quoted strings must be exact string values
    for q in re.findall(r'"([^"]*)"|“([^”]*)”', text):
        q = q[0] or q[1]
        if q not in str_values and q != "":
            problems.append(f'the quoted value "{q}" is not used exactly as a string value')
    # numbers outside quotes must appear in the condition
    bare = _strip_quotes(text)
    nums = set()
    for m in re.finditer(r"(?<![\w.])(-?\d+)(?![\w])|(?<=\d)-(\d+)", bare):
        tok = m.group(1) or m.group(2)
        nums.add(tok)
        if tok not in dump:
            problems.append(f"the number {tok} from the text is not used")
    # window numbers in feature names must come from the text
    num_digits = {n.lstrip("-") for n in nums}
    for f in facts:
        if not isinstance(f, str):
            continue
        m = re.match(r"^f\..*?_(\d+)m(_inc)?$", f)
        if m and m.group(1) not in num_digits:
            problems.append(f"{f} uses a {m.group(1)}-minute window that the text does not say")
        if f not in ALL_KEYWORDS and not f.startswith("undefined."):
            problems.append(f"{f} is not a keyword (use a keyword or undefined.<name>)")
    return problems


# --------------------------------------------------------------------------
# LLM providers
# --------------------------------------------------------------------------
_client = None
_dead_models = set()


def client():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=10.0)
    return _client


def providers():
    order = [p.strip() for p in os.environ.get("LLM_ORDER", "gemini,groq,openai").split(",") if p.strip()]
    out = []
    for p in order:
        if p == "gemini" and os.environ.get("GEMINI_API_KEY"):
            models = [os.environ.get("GEMINI_MODEL", "").strip(), "gemini-2.5-flash", "gemini-flash-latest"]
            for m in models:
                if m and ("gemini", m) not in out:
                    out.append(("gemini", m))
        elif p == "groq" and os.environ.get("GROQ_API_KEY"):
            models = [os.environ.get("GROQ_MODEL", "").strip(), "openai/gpt-oss-120b", "llama-3.3-70b-versatile"]
            for m in models:
                if m and ("groq", m) not in out:
                    out.append(("groq", m))
        elif p == "openai" and os.environ.get("OPENAI_API_KEY"):
            out.append(("openai", os.environ.get("OPENAI_MODEL", "gpt-4o-mini")))
    return [x for x in out if x not in _dead_models]


def _extract_json(s):
    s = s.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?", "", s).rstrip("`").strip()
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("no JSON object")
    return json.loads(s[start:end + 1])


async def _call_gemini(model, user, timeout):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }
    r = await client().post(url, json=body, timeout=timeout,
                            headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]})
    if r.status_code == 404:
        _dead_models.add(("gemini", model))
    r.raise_for_status()
    data = r.json()
    parts = data["candidates"][0]["content"]["parts"]
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    return _extract_json(text)


async def _call_openai_compat(base, key, model, user, timeout, kind):
    body = {
        "model": model, "temperature": 0,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
    }
    r = await client().post(f"{base}/chat/completions", json=body, timeout=timeout,
                            headers={"Authorization": f"Bearer {key}"})
    if r.status_code == 404:
        _dead_models.add((kind, model))
    r.raise_for_status()
    return _extract_json(r.json()["choices"][0]["message"]["content"])


async def call_llm(user, deadline):
    last = None
    for kind, model in providers():
        remaining = deadline - time.monotonic()
        if remaining < 0.8:
            break
        timeout = min(remaining - 0.2, 6.0)
        try:
            if kind == "gemini":
                return await _call_gemini(model, user, timeout)
            if kind == "groq":
                return await _call_openai_compat("https://api.groq.com/openai/v1", os.environ["GROQ_API_KEY"],
                                                 model, user, timeout, kind)
            return await _call_openai_compat(os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
                                             os.environ["OPENAI_API_KEY"], model, user, timeout, kind)
        except Exception as exc:  # try the next provider/model
            last = exc
            print(f"[compiler] {kind}/{model} failed: {exc!r}", flush=True)
    raise CompileError(f"no LLM provider succeeded: {last!r}")


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------
_cache = {}          # text -> {"when", "decision", "reason", "freeze", "stop"}
_fixture = None


def _load_fixture():
    global _fixture
    if _fixture is None:
        path = os.environ.get("RULES_FIXTURE")
        _fixture = {}
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                _fixture = json.load(f)
    return _fixture


def _finish(text, llm_rule):
    """Merge LLM output with the regex-read outcome; validate enums."""
    oc = parse_outcome(text)
    decision = oc.get("decision", (llm_rule or {}).get("decision"))
    reason = oc.get("reason", (llm_rule or {}).get("reason"))
    stop = oc.get("stop", (llm_rule or {}).get("stop"))
    freeze = oc.get("freeze", bool((llm_rule or {}).get("freeze")))
    if decision not in DECISIONS:
        raise CompileError(f"no decision for: {text}")
    if reason not in REASONS:
        reason = "NONE" if reason is None else reason
        if reason not in REASONS:
            raise CompileError(f"bad reason for: {text}")
    if not isinstance(stop, bool):
        stop = False
    return {"when": llm_rule["when"], "decision": decision, "reason": reason,
            "freeze": bool(freeze) and decision == "DECLINE", "stop": stop}


async def compile_texts(texts, budget=None):
    """texts: list of distinct rule texts. Returns {text: compiled}."""
    budget = budget or float(os.environ.get("COMPILE_BUDGET_S", "6.5"))
    deadline = time.monotonic() + budget
    fixture = _load_fixture()
    result = {}
    todo = []
    for t in texts:
        if t in _cache:
            result[t] = _cache[t]
        elif t in fixture:
            fx = fixture[t]
            if "decision" in fx:   # test fixture with an explicit outcome
                result[t] = {"when": fx["when"], "decision": fx["decision"], "reason": fx["reason"],
                             "freeze": fx.get("freeze", False), "stop": fx.get("stop", False)}
            else:
                result[t] = _finish(t, fx)
        else:
            todo.append(t)
    if not todo:
        return result

    ids = {f"T{i + 1}": t for i, t in enumerate(todo)}
    best = {}
    feedback = {}
    for attempt in range(2):
        pending = [i for i in ids if i not in best or feedback.get(i)]
        if not pending:
            break
        if attempt == 1 and deadline - time.monotonic() < 1.5:
            break
        items = []
        for i in pending:
            item = {"id": i, "text": ids[i]}
            if feedback.get(i):
                item["your_previous_answer"] = best[i]["when"]
                item["problems_to_fix"] = feedback[i]
            items.append(item)
        user = "Compile these rules:\n" + json.dumps(items, ensure_ascii=False, indent=1)
        try:
            data = await call_llm(user, deadline)
        except CompileError:
            if attempt == 0:
                raise
            break
        for r in data.get("rules", []) if isinstance(data, dict) else []:
            i = r.get("id")
            if i not in ids or not _valid_cond(r.get("when")):
                continue
            probs = check_rule(ids[i], r["when"])
            if i not in best or not probs or len(probs) < len(feedback.get(i, [])):
                best[i] = r
                feedback[i] = probs
            if probs:
                print(f"[compiler] check problems for {ids[i]!r}: {probs}", flush=True)

    for i, t in ids.items():
        if i not in best:
            raise CompileError(f"could not compile: {t}")
        compiled = _finish(t, best[i])
        if not feedback.get(i):
            _cache[t] = compiled
        result[t] = compiled
    return result


async def compile_ruleset(ruleset):
    """Return the list of compiled rules for a ruleset (raises CompileError)."""
    rules = ruleset.get("rules") or []
    enabled_texts = []
    for r in rules:
        if r.get("enabled", True) and r.get("text") not in enabled_texts:
            enabled_texts.append(r.get("text"))
    compiled = await compile_texts([t for t in enabled_texts if isinstance(t, str)])
    out = []
    for r in rules:
        if not r.get("enabled", True):
            continue
        c = compiled[r["text"]]
        out.append({"id": r["id"], "priority": r["priority"], "enabled": True,
                    "when": c["when"],
                    "then": {"decision": c["decision"], "reason": c["reason"], "freeze": c["freeze"]},
                    "stop": c["stop"]})
    return out
