"""Replays a Night file (like Night_Watch_Night_0.json) and compares every answer.

send(event) must be an async function returning (status, body).
"""
import asyncio
import copy

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after")


def compare(expected_status, expected, status, body):
    """Return a list of mismatches (empty = correct)."""
    diffs = []
    if status != expected_status:
        diffs.append(f"status {status} != expected {expected_status}")
        return diffs
    if "error" in (expected or {}):
        if (body or {}).get("error") != expected["error"]:
            diffs.append(f"error {body} != expected {expected}")
        return diffs
    for k in GRADED:
        if k == "balance_after" and k not in expected:
            continue
        if body.get(k) != expected.get(k):
            diffs.append(f"{k}: got {body.get(k)!r}, expected {expected.get(k)!r}")
    for fname, fval in (expected.get("facts") or {}).items():
        got = (body.get("facts") or {}).get(fname)
        if got != fval or type(got) is not type(fval):
            diffs.append(f"facts.{fname}: got {got!r}, expected {fval!r}")
    return diffs


async def replay(night, send, session_id=None, stagger=0.03):
    deliveries = copy.deepcopy(night["deliveries"])
    if session_id:
        for d in deliveries:
            d["event"]["session_id"] = session_id
    # group consecutive out-of-order deliveries of the same block
    groups, i = [], 0
    while i < len(deliveries):
        d = deliveries[i]
        if d.get("wave") == "ooo":
            block = d.get("block")
            g = [d]
            i += 1
            while i < len(deliveries) and deliveries[i].get("wave") == "ooo" and deliveries[i].get("block") == block:
                g.append(deliveries[i])
                i += 1
            groups.append(g)
        else:
            groups.append([d])
            i += 1

    results = []
    for g in groups:
        async def one(d, delay):
            await asyncio.sleep(delay)
            status, body = await send(d["event"])
            return d, status, body
        outs = await asyncio.gather(*(one(d, k * stagger) for k, d in enumerate(g)))
        for d, status, body in outs:
            diffs = compare(d["status"], d["body"], status, body)
            results.append({"seq": d["event"]["seq"], "type": d["event"]["type"],
                            "ok": not diffs, "diffs": diffs, "got": body})
    return results
