# Implementation Checklist

## Phase 1: Scaffold & Database
- [x] Initialize Python project with `uv` (`pyproject.toml`, FastAPI app, `.env.example`).
- [x] Add `docs/discovery.md`.
- [x] Create SQLAlchemy models: `shipments`, `conversations`, `messages`, `timeline_events`.
- [x] Add healthcheck endpoint `GET /health` and basic DB test.

## Phase 2: Resilient TMS Client (`backend/tms/client.py`)
- [x] Implement per-key rate limiter (< 30 RPM), exponential backoff with jitter, and 50/page pagination.
- [x] Implement deterministic `Idempotency-Key` headers for all write-backs (reattempt, address update, prepaid, RTO, opt-out).
- [x] Implement pincode serviceability check.
- [x] Write `pytest` + `respx` unit tests simulating 500s, 429s, pagination, and dropped write responses.

## Phase 3: Safety Layer & Conversation Agent (`backend/safety/`, `backend/agent/`)
- [x] Build PII masker (phone, name, address) for LLM prompts and logs.
- [x] Build deterministic `"STOP"` / opt-out interceptor.
- [x] Build reason-specific openers for all 5 `reason_code` values in EN, HI, Hinglish, TA.
- [x] Build structured-output LLM extractor + deterministic state machine (Sunday/slot validator, pincode validator, confirmation gate, abuse/discount/off-topic handlers, 1-reminder cap).
- [x] Log every step to `timeline_events` and track token cost in ₹.

## Phase 4: Eval Hooks & Offline Benchmark
- [x] Implement `POST /api/eval/conversations` and synchronous `POST /api/eval/conversations/{id}/messages` behind `ENABLE_EVAL_HOOKS=true`.
- [x] Build `eval/run_eval.py` to evaluate all 300 `data/sample_conversations.jsonl` cases, reporting outcome accuracy and ₹ cost per rescued shipment.
- [x] Run evals and fix any failing edge cases until accuracy > 95%. The local replay matched 10/10 smoke cases and 300/300 full-run cases. Estimated model cost was ₹0.0037 per correct rescue using local intent extraction and mocked TMS. Pytest passed 51 tests.

The live `gpt-4o-mini` benchmark with mocked TMS improved from 191/300 to 300/300 after clarifying the structured-output intent definitions. The 40-case verification passed 40/40. The full run passed all 31 prepaid and 97 re-attempt cases and reported 95,547 input tokens and 2,990 output tokens. Estimated model cost was ₹0.0076 per correct rescue. Pytest passed 56 tests.

## Phase 5: Ops Console & WhatsApp-Style Chat UI (`frontend/`)
- [x] Build the Ops APIs and console (`/ops`) with six KPIs, shipment filters, a transcript and event timeline, takeover, and manual replies.
- [x] Build the customer chat API and WhatsApp-style simulator (`/chat/:id`). Poll both interfaces every four seconds.
- [x] Build the frontend and serve both pages and their assets from FastAPI.
- [x] Cover metrics, filtering, history, takeover, manual replies, handback, and opt-out during takeover in pytest.

The production frontend build and all 60 pytest tests passed. A browser smoke test verified both pages, bidirectional chat polling, takeover, handback, and timeline updates on one FastAPI server.

## Phase 6: Polish & Deployment
- [x] Add per-brand config (`backend/config/brands.json`: tone, languages, allowed actions).
- [x] Add `Dockerfile` and `.dockerignore`; verify live `/api/eval/*` against the TMS sandbox.
- [x] Write clear `README.md` with setup, architecture, eval results, and demo instructions.

The frontend production build and all 63 pytest tests passed. Both eval hooks returned HTTP 200 against the live TMS sandbox, and a confirmed re-attempt on a synthetic NDR completed synchronously. Docker image verification was blocked by the unavailable local daemon.

## Phase 7: Unattended NDR workflow
- [x] Poll the configured tenant at startup with the shared TMS quota, storing the failed-attempt time and one opener per NDR.
- [x] Persist and resume reminder and handoff deadlines, cancelling on customer reply or Ops takeover.
- [x] Verify unattended outreach, restart deduplication, and continued-silence handoff in pytest.

The full pytest suite passed 105 tests, and the frontend production build passed.

## Phase 8: Customer-facing regressions
- [x] Honor slot corrections and require clarification for ambiguous or rejected slots.
- [x] Confirm explicit opt-outs once and suppress later messaging in all four languages.
- [x] Regression-test serialized model input and mask manual Ops replies in shared transcripts.

The full pytest suite passed 135 tests, and the offline replay matched all 300 pilot outcomes.

## Phase 9: Rejected dates, contact preferences, and demo access
- [x] Test rejected dates, ambiguous dates, and a confirmed replacement weekday.
- [x] Cover the audit's opt-out paraphrases and shared-transcript/model-input masking cases.
- [x] Require operator access for Ops mutations and scoped credentials for customer and eval turns.
- [x] Verify 149 pytest tests, all 300 offline replay outcomes, and the frontend production build.
