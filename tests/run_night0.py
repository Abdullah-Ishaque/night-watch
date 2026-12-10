"""Replay Night 0 against a running server.  Usage: python tests/run_night0.py http://localhost:8000"""
import asyncio, json, sys, os
import httpx
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.replay import replay

async def main(base):
    night = json.load(open(os.path.join(os.path.dirname(__file__), "..", "app", "night0.json"), encoding="utf-8"))
    async with httpx.AsyncClient(timeout=10) as c:
        async def send(ev):
            r = await c.post(base.rstrip("/") + "/decide", json=ev)
            return r.status_code, r.json()
        import uuid
        res = await replay(night, send, session_id="T-" + uuid.uuid4().hex[:6])
    for r in res:
        print(("OK  " if r["ok"] else "FAIL"), r["seq"], r["type"], "; ".join(r["diffs"]))
    print(f"{sum(r['ok'] for r in res)}/{len(res)} correct")

asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"))
