# AGENTS.md — Dellivery AI NDR Resolution Agent

## Project Goal
Build a multilingual (English, Hindi, Hinglish, Tamil) AI chat agent for Dellivery's COD Non-Delivery Report (NDR) rescue pilot, integrated with a flaky legacy TMS sandbox, plus a live Ops Console and automated eval hooks.

## Tech Stack
- Backend: Python 3.12 (`uv`), FastAPI, Pydantic v2, `httpx`, SQLAlchemy (SQLite local, PostgreSQL prod), `pytest` + `respx` for mocking TMS failures.
- Frontend: React + Vite + Tailwind CSS (Ops Console at `/ops`, WhatsApp-style chat at `/chat/:id`).
- LLM: Fast, low-cost model with Structured Outputs (JSON schema) to keep cost < ₹10 per rescued shipment.

## Hard Constraints (Never Violate)
1. **TMS Integration (`docs/tms_api.md`):**
   - Poll paginated NDR feed (50/page); do not rely on webhooks alone.
   - Enforce < 30 requests/min rate limit per `tms_api_key`.
   - Retry HTTP 429, 5xx, and timeouts with exponential backoff + jitter.
   - Send a deterministic `Idempotency-Key` header on every write so retries after dropped responses never double-book couriers.
   - Always check pincode serviceability via the TMS pincode endpoint before writing an address update.
2. **Delivery & Policy Rules:**
   - Re-attempt window: today to 3 days ahead (IST), NO Sundays, slots: `morning`, `afternoon`, `evening`.
   - Address updates require house/flat number, landmark, and valid 6-digit serviceable pincode.
   - COD-to-prepaid: capture intent and write back to TMS (TMS sends the payment link).
   - Never promise refunds, discounts, or free delivery.
   - Always confirm details with the customer before writing to TMS.
   - One reminder on no-reply, then hand off to Ops.
   - Abuse: close politely, offer ops contact, NO TMS write-back.
   - `"STOP"` (or explicit opt-out): call TMS opt-out endpoint, confirm once, send nothing more.
3. **Privacy / Safety:**
   - Mask customer phone numbers, names, and addresses before sending prompts to any third-party LLM or writing logs.
4. **Eval Hooks (Exact Contract, gated by `ENABLE_EVAL_HOOKS=true`):**
   - `POST /api/eval/conversations` body `{"awb", "tms_api_key"}` -> returns `{"conversation_id", "messages": [{"text"}]}`.
   - `POST /api/eval/conversations/{id}/messages` body `{"text"}` -> runs agent + **synchronous** TMS write-back -> returns `{"messages": [{"text"}]}`.

## Working Rules
- Read `docs/tms_api.md` and `docs/discovery.md` before writing code.
- Work strictly one phase at a time from `todo.md`.
- Write and run `pytest` tests for every phase before marking it complete.
- Never hardcode secrets or tenant keys; load from `.env`.