"""Request validation (Problem Statement sections 7 and 8.4).

validate_event() returns None when the event is valid, otherwise the error
code (MISSING_FIELD, INVALID_FIELD, UNKNOWN_TYPE).
Session / account checks are done in main.py because they need state.
"""
import re
from datetime import datetime, date

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}

EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
}


class Invalid(Exception):
    def __init__(self, code):
        self.code = code


# ---- type checkers -------------------------------------------------------
def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_str(v):
    return isinstance(v, str)


def is_bool(v):
    return isinstance(v, bool)


def is_ts(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def is_date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        date.fromisoformat(v)
        return True
    except ValueError:
        return False


def pos_int(v):
    return is_int(v) and v > 0


def nonneg_int(v):
    return is_int(v) and v >= 0


def enum(values):
    return lambda v: isinstance(v, str) and v in values


def obj(v):
    return isinstance(v, dict)


# ---- helpers ---------------------------------------------------------------
def need(d, key, check):
    """Required field: absent or null -> MISSING_FIELD, wrong -> INVALID_FIELD."""
    if key not in d or d[key] is None:
        raise Invalid("MISSING_FIELD")
    if not check(d[key]):
        raise Invalid("INVALID_FIELD")
    return d[key]


def optional(d, key, check):
    if key in d and d[key] is not None and not check(d[key]):
        raise Invalid("INVALID_FIELD")


CUSTOMER_FIELDS = [
    ("id", is_str), ("segment", enum(SEGMENTS)), ("age_band", enum(AGE_BANDS)),
    ("account_age_days", nonneg_int), ("last_active_days", nonneg_int),
    ("avg_monthly_out", nonneg_int), ("home_geo", is_str),
]


def check_customer(e):
    c = need(e, "customer", obj)
    for k, chk in CUSTOMER_FIELDS:
        need(c, k, chk)


def check_counterparty(e):
    cp = need(e, "counterparty", obj)
    need(cp, "account_id", is_str)
    need(cp, "bank", is_str)
    need(cp, "name", is_str)
    # first_seen: the key is required, the value may be null
    if "first_seen" not in cp:
        raise Invalid("MISSING_FIELD")
    if cp["first_seen"] is not None and not is_date(cp["first_seen"]):
        raise Invalid("INVALID_FIELD")


def check_money(e):
    check_customer(e)
    need(e, "account_id", is_str)
    need(e, "amount", pos_int)


def check_ruleset(r):
    if not obj(r):
        raise Invalid("INVALID_FIELD")
    need(r, "rules", lambda v: isinstance(v, list))
    need(r, "default", obj)


def _type_checks(t, e):
    if t == "ANALYST_VERDICT":
        need(e, "ref_seq", is_int)
        need(e, "verdict", enum(VERDICTS))
    elif t == "BENEFICIARY_ADD":
        check_customer(e)
        b = need(e, "beneficiary", obj)
        need(b, "account_id", is_str)
        need(b, "bank", is_str)
        need(b, "name", is_str)
    elif t == "BILL_PAY":
        check_money(e)
        need(e, "biller_category", is_str)
    elif t == "CARD_TXN":
        check_money(e)
        need(e, "card_id", is_str)
        m = need(e, "merchant", obj)
        need(m, "id", is_str)
        need(m, "category", is_str)
        need(m, "country", is_str)
        need(e, "entry_mode", enum(ENTRY_MODES))
    elif t == "DEVICE_CHANGE":
        check_customer(e)
        need(e, "old_device_id", is_str)
        need(e, "new_device_id", is_str)
    elif t == "LOGIN":
        check_customer(e)
        need(e, "device_id", is_str)
        need(e, "geo", is_str)
        need(e, "success", is_bool)
    elif t == "MFS_CASHOUT":
        check_money(e)
        need(e, "agent_id", is_str)
        need(e, "geo", is_str)
        optional(e, "memo", is_str)
    elif t == "PASSWORD_RESET":
        check_customer(e)
        need(e, "device_id", is_str)
        need(e, "method", is_str)
    elif t == "REMITTANCE_IN":
        check_money(e)
        need(e, "source_country", is_str)
    elif t == "SALARY_CREDIT":
        check_money(e)
        need(e, "source", is_str)
    elif t == "RULES_UPDATE":
        if "rules" not in e or e["rules"] is None:
            raise Invalid("MISSING_FIELD")
        check_ruleset(e["rules"])
    elif t == "SESSION_START":
        cfg = need(e, "config", obj)
        need(cfg, "night_start", is_ts)
        need(cfg, "night_end", is_ts)
        need(cfg, "hold_capacity_per_hour", nonneg_int)
        need(cfg, "gap_timeout_ms", nonneg_int)
        accts = need(cfg, "accounts", lambda v: isinstance(v, list))
        for a in accts:
            if not obj(a):
                raise Invalid("INVALID_FIELD")
            need(a, "account_id", is_str)
            need(a, "customer_id", is_str)
            need(a, "balance", is_int)
        if "rules" not in cfg or cfg["rules"] is None:
            raise Invalid("MISSING_FIELD")
        check_ruleset(cfg["rules"])
    elif t == "SIM_SWAP":
        check_customer(e)
    elif t == "TRANSFER":
        check_money(e)
        need(e, "rail", enum(RAILS))
        need(e, "device_id", is_str)
        need(e, "geo", is_str)
        check_counterparty(e)
        optional(e, "memo", is_str)
    # SESSION_END: nothing besides the envelope


def validate_event(e):
    """Return None if valid, else an error code string."""
    try:
        # envelope
        if "type" not in e or e["type"] is None:
            raise Invalid("MISSING_FIELD")
        need(e, "session_id", is_str)
        need(e, "seq", lambda v: is_int(v) and v >= 1)
        if not isinstance(e["type"], str):
            raise Invalid("INVALID_FIELD")
        if e["type"] not in EVENT_TYPES:
            raise Invalid("UNKNOWN_TYPE")
        need(e, "ts", is_ts)
        need(e, "received_at", is_ts)
        _type_checks(e["type"], e)
        return None
    except Invalid as exc:
        return exc.code
