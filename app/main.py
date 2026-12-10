"""Night Watch: HTTP service (GET /health, POST /decide, GET /selftest).

Run with exactly ONE worker process (all state is in memory):
  uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
"""
import asyncio
import json
import os
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .engine import Session
from .keywords import MONEY
from .validate import validate_event
from .replay import replay

app = FastAPI(title="Night Watch")
SESSIONS = {}
CREATED = {}
HERE = os.path.dirname(__file__)


def _reject_constant(x):
    raise ValueError(f"invalid JSON constant {x}")


def err(status, code):
    return JSONResponse(status_code=status, content={"error": code})


def cleanup():
    """Forget nights that started more than 8 hours ago (memory hygiene)."""
    now = time.time()
    for sid in [s for s, t in CREATED.items() if now - t > 8 * 3600]:
        SESSIONS.pop(sid, None)
        CREATED.pop(sid, None)


async def handle(ev):
    """Process one parsed JSON object. Returns (status, body)."""
    code = validate_event(ev)
    if code:
        return 400, {"error": code}
    sid = ev["session_id"]
    sess = SESSIONS.get(sid)
    if sess is None:
        if ev["type"] != "SESSION_START":
            return 400, {"error": "UNKNOWN_SESSION"}
        cleanup()
        sess = Session(sid, ev)
        SESSIONS[sid] = sess
        CREATED[sid] = time.time()
    if ev["type"] in MONEY:
        if ev["account_id"] not in sess.accounts:
            return 400, {"error": "UNKNOWN_ACCOUNT"}
        if (ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL"
                and ev["counterparty"]["account_id"] not in sess.accounts):
            return 400, {"error": "UNKNOWN_ACCOUNT"}
    return await sess.submit(ev)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw, parse_constant=_reject_constant)
    except Exception:
        return err(400, "MALFORMED_JSON")
    if not isinstance(ev, dict):
        return err(400, "MALFORMED_JSON")
    try:
        status, body = await asyncio.wait_for(asyncio.shield(handle(ev)), timeout=7.8)
    except asyncio.TimeoutError:
        return err(503, "TIMEOUT")
    return JSONResponse(status_code=status, content=body)


@app.get("/selftest")
async def selftest():
    """Replays Night 0 against this server's own engine (uses the LLM for the rules)."""
    with open(os.path.join(HERE, "night0.json"), encoding="utf-8") as f:
        night = json.load(f)

    async def send(event):
        return await handle(json.loads(json.dumps(event)))

    t0 = time.monotonic()
    results = await replay(night, send, session_id=f"SELFTEST-{uuid.uuid4().hex[:8]}")
    passed = sum(r["ok"] for r in results)
    return {"night": night.get("night"), "passed": passed, "total": len(results),
            "all_ok": passed == len(results), "seconds": round(time.monotonic() - t0, 2),
            "llm_configured": any(os.environ.get(k) for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY")),
            "results": results}
