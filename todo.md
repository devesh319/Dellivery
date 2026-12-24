# Implementation Checklist

## Phase 1: Scaffold & Database
- [x] Initialize Python project with `uv` (`pyproject.toml`, FastAPI app, `.env.example`).
- [x] Add `docs/discovery.md`.
- [x] Create SQLAlchemy models: `shipments`, `conversations`, `messages`, `timeline_events`.
- [x] Add healthcheck endpoint `GET /health` and basic DB test.

## Phase 2: Resilient TMS Client (`backend/tms/client.py`)
- [ ] Implement per-key rate limiter (< 30 RPM), exponential backoff with jitter, and 50/page pagination.
- [ ] Implement deterministic `Idempotency-Key` headers for all write-backs (reattempt, address update, prepaid, RTO, opt-out).
- [ ] Implement pincode serviceability check.
- [ ] Write `pytest` + `respx` unit tests simulating 500s, 429s, pagination, and dropped write responses.

## Phase 3: Safety Layer & Conversation Agent (`backend/safety/`, `backend/agent/`)
- [ ] Build PII masker (phone, name, address) for LLM prompts and logs.
- [ ] Build deterministic `"STOP"` / opt-out interceptor.
- [ ] Build reason-specific openers for all 5 `reason_code` values in EN, HI, Hinglish, TA.
- [ ] Build structured-output LLM extractor + deterministic state machine (Sunday/slot validator, pincode validator, confirmation gate, abuse/discount/off-topic handlers, 1-reminder cap).
- [ ] Log every step to `timeline_events` and track token cost in ₹.

## Phase 4: Eval Hooks & Offline Benchmark
- [ ] Implement `POST /api/eval/conversations` and synchronous `POST /api/eval/conversations/{id}/messages` behind `ENABLE_EVAL_HOOKS=true`.
- [ ] Build `eval/run_eval.py` to evaluate all 300 `data/sample_conversations.jsonl` cases, reporting outcome accuracy and ₹ cost per rescued shipment.
- [ ] Run evals and fix any failing edge cases until accuracy > 95%.

## Phase 5: Ops Console & WhatsApp-Style Chat UI (`frontend/`)
- [ ] Build Ops Console (`/ops`): KPI cards (contacted, resolved, rescued %, median time to resolve, ₹/rescue), filterable shipment table, chat viewer, per-shipment timeline, and Human Takeover toggle.
- [ ] Build WhatsApp-style customer chat UI (`/chat/:id`) for live demos.
- [ ] Wire FastAPI to serve the built frontend static files.

## Phase 6: Polish & Deployment
- [ ] Add per-brand config (`backend/config/brands.json`: tone, languages, allowed actions).
- [ ] Add `Dockerfile` and deployment config; verify live `/api/eval/*` against the TMS sandbox.
- [ ] Write clear `README.md` with setup, architecture, eval results, and demo instructions.