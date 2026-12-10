"""Keyword table of the Night Watch Rule Language (Rule Language section 2).

Every feature is described by the same small set of parameters so that one
generic function (features.compute_feature) can compute all of them.
"""

OUT4 = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_IN = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT = OUT4
MONEY = MONEY_IN | MONEY_OUT


def _failed(e):
    return e.get("success") is False


def _succeeded(e):
    return e.get("success") is True


def _amount_gte_10000(e):
    a = e.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a >= 10000


def _amount_lte_100(e):
    a = e.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a <= 100


def _first_seen_null(e):
    cp = e.get("counterparty")
    return not isinstance(cp, dict) or cp.get("first_seen") is None


# agg kinds:
#   count            -> number of qualifying events            (empty: 0)
#   sum              -> sum of event.amount                     (empty: 0)
#   max              -> largest event.amount                    (empty: missing)
#   distinct:<path>  -> number of different values at <path>    (empty: 0)
#   latest:<path>    -> value at <path> of latest earlier event (no window)
#   mins_since       -> whole minutes since latest earlier event (no window)
def F(types, key, agg, win=None, inc=False, filt=None):
    return {"types": frozenset(types), "key": key, "agg": agg,
            "win": win, "inc": inc, "filt": filt}


FEATURES = {
    "f.agents_90m": F({"MFS_CASHOUT"}, "account_id", "distinct:agent_id", 90, True),
    "f.bills_20m": F({"BILL_PAY"}, "account_id", "count", 20),
    "f.card_30m": F({"CARD_TXN"}, "card_id", "count", 30),
    "f.card_cnt_5m": F({"CARD_TXN"}, "card_id", "count", 5),
    "f.card_count_10m": F({"CARD_TXN"}, "card_id", "count", 10),
    "f.card_max_120m": F({"CARD_TXN"}, "card_id", "max", 120, True),
    "f.card_max_30m": F({"CARD_TXN"}, "card_id", "max", 30),
    "f.card_txn_15m": F({"CARD_TXN"}, "card_id", "count", 15),
    "f.cash_count_60m": F({"MFS_CASHOUT"}, "customer.id", "count", 60),
    "f.cash_max_45m": F({"MFS_CASHOUT"}, "account_id", "max", 45),
    "f.cashouts_10m": F({"MFS_CASHOUT"}, "account_id", "count", 10),
    "f.cp_senders_30m": F({"TRANSFER"}, "counterparty.account_id", "distinct:account_id", 30, True),
    "f.cust_amt_60m": F({"TRANSFER", "LOGIN"}, "customer.id", "sum", 60),
    "f.dev_big_60m": F({"TRANSFER", "MFS_CASHOUT"}, "device_id", "count", 60, False, _amount_gte_10000),
    "f.dev_fail_30m": F({"LOGIN"}, "device_id", "count", 30, False, _failed),
    "f.dev_people_60m": F({"LOGIN", "TRANSFER"}, "device_id", "distinct:customer.id", 60),
    "f.devices_60m": F({"LOGIN"}, "customer.id", "distinct:device_id", 60),
    "f.failed_25m": F({"LOGIN"}, "customer.id", "count", 25, False, _failed),
    "f.last_memo": F({"TRANSFER"}, "account_id", "latest:memo"),
    "f.last_out_memo": F({"TRANSFER", "MFS_CASHOUT"}, "account_id", "latest:memo"),
    "f.last_reset_method": F({"PASSWORD_RESET"}, "customer.id", "latest:method"),
    "f.mins_since_device_change": F({"DEVICE_CHANGE"}, "customer.id", "mins_since"),
    "f.mins_since_fail": F({"LOGIN"}, "customer.id", "mins_since", None, False, _failed),
    "f.mins_since_login": F({"LOGIN"}, "customer.id", "mins_since", None, False, _succeeded),
    "f.mins_since_out": F(OUT4, "account_id", "mins_since"),
    "f.mins_since_reset": F({"PASSWORD_RESET"}, "customer.id", "mins_since"),
    "f.mins_since_sim_swap": F({"SIM_SWAP"}, "customer.id", "mins_since"),
    "f.new_device": F({"DEVICE_CHANGE"}, "customer.id", "latest:new_device_id"),
    "f.out_cnt_60m": F(OUT4, "account_id", "count", 60),
    "f.out_new_sum_90m": F({"TRANSFER"}, "account_id", "sum", 90, False, _first_seen_null),
    "f.out_sum_30m_inc": F(OUT4, "account_id", "sum", 30, True),
    "f.payers_60m": F({"TRANSFER"}, "counterparty.account_id", "distinct:account_id", 60),
    "f.senders_15m": F({"TRANSFER"}, "counterparty.account_id", "distinct:account_id", 15, True),
    "f.senders_to_cp_60m": F({"TRANSFER"}, "counterparty.account_id", "distinct:account_id", 60, True),
    "f.small_card_10m": F({"CARD_TXN"}, "card_id", "count", 10, False, _amount_lte_100),
    "f.tr_max_60m": F({"TRANSFER"}, "account_id", "max", 60),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = F({"LOGIN"}, "customer.id", "count", _n, False, _failed)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = F(OUT4, "account_id", "count", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = F(OUT4, "account_id", "sum", _n)

BUILTINS = frozenset({
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})

EVENT_KEYWORDS = frozenset({
    "event.type", "event.amount", "event.account_id",
    "event.customer.id", "event.customer.segment", "event.customer.age_band",
    "event.customer.account_age_days", "event.customer.last_active_days",
    "event.customer.avg_monthly_out", "event.customer.home_geo",
    "event.geo", "event.device_id", "event.rail", "event.memo",
    "event.counterparty.account_id", "event.counterparty.bank",
    "event.counterparty.name", "event.counterparty.first_seen",
    "event.agent_id", "event.card_id", "event.merchant.id",
    "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country",
    "event.success", "event.old_device_id", "event.new_device_id",
    "event.method", "event.beneficiary.account_id", "event.beneficiary.bank",
    "event.beneficiary.name", "event.ref_seq", "event.verdict",
})

ALL_KEYWORDS = frozenset(FEATURES) | BUILTINS | EVENT_KEYWORDS

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = ("ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE")
