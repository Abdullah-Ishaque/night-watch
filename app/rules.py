"""Rule evaluation (Rule Language sections 1.3 and 1.4).

A compiled rule looks like:
  {"id": "R-1", "priority": 10, "enabled": true,
   "when": <condition>,
   "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false},
   "stop": false}
"""
import unicodedata

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _kind(v):
    """JSON type of a value: bool, number, string, or None for anything else."""
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    return None


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(c, facts):
    op = c.get("op")
    fact = facts.get(c.get("fact"))
    value = c.get("value")
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    fk = _kind(fact)
    if fk is None:
        return False
    if op in ("eq", "neq"):
        if _kind(value) != fk:
            return False
        return (fact == value) if op == "eq" else (fact != value)
    if op in ("gt", "gte", "lt", "lte"):
        if fk != "number" or _kind(value) != "number":
            return False
        if op == "gt":
            return fact > value
        if op == "gte":
            return fact >= value
        if op == "lt":
            return fact < value
        return fact <= value
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        found = any(_kind(x) == fk and x == fact for x in value)
        return found if op == "in" else not found
    if op == "contains_any":
        if fk != "string" or not isinstance(value, list):
            return False
        hay = _norm(fact)
        return any(isinstance(x, str) and _norm(x) in hay for x in value)
    return False  # unknown operator


def evaluate(cond, facts):
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(evaluate(x, facts) for x in cond["all"])
    if "any" in cond:
        return any(evaluate(x, facts) for x in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], facts)
    return eval_leaf(cond, facts)


def facts_read(cond, out):
    """Collect every fact keyword a condition reads."""
    if not isinstance(cond, dict):
        return out
    if "all" in cond or "any" in cond:
        for x in cond.get("all", cond.get("any", [])):
            facts_read(x, out)
    elif "not" in cond:
        facts_read(cond["not"], out)
    elif isinstance(cond.get("fact"), str):
        out.append(cond["fact"])
    return out


def ordered(rules):
    """Enabled rules sorted by priority, ties by id (code-point order)."""
    return sorted((r for r in rules if r.get("enabled", True)),
                  key=lambda r: (r["priority"], r["id"]))


def run_rules(rules, default, facts):
    """Return (decision, reason_codes, matched_ids, freeze)."""
    matched = []
    for r in ordered(rules):
        if evaluate(r["when"], facts):
            matched.append(r)
            if r["stop"]:
                break
    if not matched:
        return default.get("decision", "APPROVE"), [default.get("reason", "NONE")], [], False
    return combine(matched)


def combine(matched):
    """How several matched rules combine.

    The documents do not state this explicitly. Chosen interpretation:
      * decision = the most severe matched decision (DECLINE > HOLD > APPROVE);
      * reason_codes = the reasons of the matched rules, in evaluation order,
        without duplicates, NONE dropped unless nothing else is left;
      * freeze = some matched DECLINE rule has freeze (Problem Statement 10.2 step 6).
    Change this one function if the organizers clarify differently.
    """
    decision = max((r["then"]["decision"] for r in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for r in matched:
        rc = r["then"]["reason"]
        if rc != "NONE" and rc not in reasons:
            reasons.append(rc)
    if not reasons:
        reasons = ["NONE"]
    freeze = any(r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched)
    return decision, reasons, [r["id"] for r in matched], freeze
