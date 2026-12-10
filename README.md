# Night Watch: BYTE CITY AI Hackathon (RUET CSE Fest 2K27), Mission 01

A real-time fraud rule engine for Byte City Bank. It receives every event of a simulated
banking night on `POST /decide`, keeps the night in order, keeps every balance right,
compiles the risk desk's spoken English rules into exact rules, and returns one decision per event.

## Endpoints
| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | `{"status":"ok"}` |
| POST | `/decide` | one event in, one decision out |
| GET | `/selftest` | replays the practice Night 0 inside the server and reports the result (for us, not the grader) |

## How it works

```
request ─► parse JSON ─► validate (400 errors) ─► session lookup ─► ordering by seq ─► process ─► response
                                                       │                 │
                                                       │                 ├─ duplicate ─► stored answer / 409 PAYLOAD_MISMATCH
                                                       │                 ├─ future seq ─► park & wait (gap timeout 1500 ms)
                                                       │                 └─ given-up seq ─► 409 STALE_SEQ
money event: 1 money in ─► 2 frozen ─► 3 funds ─► 4 rules ─► 5 hold capacity ─► 6 freeze ─► 7 apply & store
```

| File | What it does |
|---|---|
| `app/main.py` | HTTP endpoints, session creation, account checks |
| `app/validate.py` | Request schema checks: MISSING_FIELD, INVALID_FIELD, UNKNOWN_TYPE |
| `app/engine.py` | One night: seq ordering, duplicates, gap timeout, ledger, holds, verdicts, freezes, the 7-step pipeline |
| `app/keywords.py` | The keyword table. Every feature is described by event types, key, filter, window, "current counts?" and aggregation |
| `app/features.py` | Computes event fields, built-in facts and features from the night's history |
| `app/rules.py` | Strict-type rule evaluator (`all/any/not`, `eq … is_missing`) and rule ordering |
| `app/compiler.py` | English → compiled rule. The outcome is read with regexes (fixed words); the condition comes from an LLM given the keyword table; automatic checks on numbers, quoted strings, windows and keywords; retry; cache |
| `app/replay.py` | Replays a Night file and compares every answer field by field |

### Key design decisions
* **Single process, in-memory state.** Every night is processed strictly in `seq` order inside an
  asyncio event loop, so concurrent requests for the same account can never double-spend.
* **Out-of-order delivery.** An event whose earlier seqs are missing is parked. If the gap is not
  filled within `gap_timeout_ms`, the missing seqs are given up and a late copy gets `409 STALE_SEQ`.
* **Idempotency.** Every answer is stored under its seq. A duplicate gets the stored answer; the same
  seq with a different payload gets `409 PAYLOAD_MISMATCH`. `received_at` is ignored in that comparison.
* **Features see the whole night**, including events from before the rule that reads them was added.
* **Several matched rules (not stated in the documents):** the most severe decision wins
  (DECLINE > HOLD > APPROVE), and reason codes are the matched rules' reasons in evaluation order
  (no duplicates, NONE dropped unless nothing else). This is all in `rules.combine()`.

## Configuration (environment variables)
| Variable | Meaning |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio key (first choice) |
| `GROQ_API_KEY` | Groq key (used if Gemini fails or is rate-limited) |
| `GEMINI_MODEL`, `GROQ_MODEL` | optional model override |
| `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_BASE_URL` | optional, any OpenAI-compatible API |
| `LLM_ORDER` | default `gemini,groq,openai` |
| `RULES_FIXTURE` | tests only: JSON file of pre-compiled rules |

## Run locally
```
pip install -r requirements.txt
uvicorn app.main:app --port 8000 --workers 1
python tests/run_night0.py http://localhost:8000
```
Tests without an API key:
```
RULES_FIXTURE=tests/fixture_night0.json uvicorn app.main:app --port 8000      # then tests/run_night0.py
RULES_FIXTURE=tests/fixture_scenarios.json uvicorn app.main:app --port 8000   # then tests/scenarios.py
```

## Deploy on Render
1. New → Web Service → connect this GitHub repository.
2. Runtime **Python**, Build command `pip install -r requirements.txt`,
   Start command `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`, plan **Free**.
3. Environment: `GEMINI_API_KEY` (and `GROQ_API_KEY` as a backup), `PYTHON_VERSION` = `3.12.7`.
4. After deploy, open `https://<your-service>.onrender.com/selftest` and check that it says `"all_ok": true`.
5. Keep it awake: add a free UptimeRobot HTTP monitor on `/health` every 5 minutes.

## Credits
- Team AstreX: Prince Mahmud (leader, East West University), Ishaque Al Abdullah (BUET), Imtiaz Kayes (East West University), Ahnaf Azim Sadid (BUET).
- Code written with the help of Claude (Anthropic), an AI assistant.
- Rule compilation at runtime: Google Gemini API, with Groq as a backup.
- Built with Python, FastAPI, Uvicorn and httpx; hosted on Render.
- `app/night0.json` is the organizers' practice night (Night 0), used only for the self-test.
