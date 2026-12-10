"""Facts a rule can read: event fields, built-in facts and features.

history = list of already-processed events (dicts, in seq order). Each event
carries "_t" = its ts as epoch seconds (added by the engine).
"""
from datetime import datetime, date, timedelta, timezone

from .keywords import FEATURES, BUILTINS, EVENT_KEYWORDS

DHAKA = timezone(timedelta(hours=6))


def parse_ts(s):
    return datetime.fromisoformat(s)


def epoch(s):
    return int(parse_ts(s).timestamp())


def get_path(d, path):
    """Dotted path lookup; None when absent or null."""
    cur = d
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _vkey(v):
    """Values of different JSON types are different (True != 1)."""
    return (type(v).__name__, v)


def compute_feature(name, ev, history):
    spec = FEATURES[name]
    key_val = get_path(ev, spec["key"])
    if key_val is None:
        return None
    t = ev["_t"]
    types, filt, win, agg = spec["types"], spec["filt"], spec["win"], spec["agg"]

    def qualifies(e):
        if e.get("type") not in types:
            return False
        kv = get_path(e, spec["key"])
        if kv is None or _vkey(kv) != _vkey(key_val):
            return False
        if filt is not None and not filt(e):
            return False
        if win is not None and not (t - win * 60 <= e["_t"] <= t):
            return False
        return True

    # "latest" and "mins_since" look only at earlier events
    if agg == "mins_since" or agg.startswith("latest:"):
        latest = None
        for e in reversed(history):
            if qualifies(e):
                latest = e
                break
        if latest is None:
            return None
        if agg == "mins_since":
            return (t - latest["_t"]) // 60
        return get_path(latest, agg.split(":", 1)[1])

    pool = [e for e in history if qualifies(e)]
    if spec["inc"] and qualifies(ev):
        pool.append(ev)

    if agg == "count":
        return len(pool)
    if agg == "sum":
        return sum(e["amount"] for e in pool
                   if isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool))
    if agg == "max":
        amts = [e["amount"] for e in pool
                if isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool)]
        return max(amts) if amts else None
    if agg.startswith("distinct:"):
        path = agg.split(":", 1)[1]
        vals = set()
        for e in pool:
            v = get_path(e, path)
            if v is not None:
                vals.add(_vkey(v))
        return len(vals)
    return None


def compute_builtin(name, ev, history, ctx):
    t = ev["type"]
    if name == "account.balance":
        return ctx["balance_before"]
    if name == "txn.hour":
        return parse_ts(ev["ts"]).astimezone(DHAKA).hour
    if name == "txn.geo_is_home":
        geo = ev.get("geo")
        if geo is None:
            return None
        return geo == get_path(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        avg = get_path(ev, "customer.avg_monthly_out") or 0
        return (ev["amount"] * 100) // max(1, avg)

    if t != "TRANSFER":
        return None
    cp = ev.get("counterparty") or {}
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return None
        today = parse_ts(ev["ts"]).astimezone(DHAKA).date()
        return (today - date.fromisoformat(fs)).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in ctx["confirmed_fraud"]
    if name == "counterparty.mins_since_beneficiary_add":
        cust = get_path(ev, "customer.id")
        payee = cp.get("account_id")
        for e in reversed(history):
            if (e.get("type") == "BENEFICIARY_ADD"
                    and get_path(e, "customer.id") == cust
                    and get_path(e, "beneficiary.account_id") == payee):
                return (ev["_t"] - e["_t"]) // 60
        return None
    return None


def compute_fact(name, ev, history, ctx):
    """Value of any keyword (None = missing). Unknown names are missing."""
    if name in EVENT_KEYWORDS:
        return get_path(ev, name[len("event."):])
    if name in BUILTINS:
        return compute_builtin(name, ev, history, ctx)
    if name in FEATURES:
        return compute_feature(name, ev, history)
    return None
