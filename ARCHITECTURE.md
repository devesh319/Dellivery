# Architecture — Dellivery AI NDR Resolution Agent

This document describes the system design, data model, resilience patterns, privacy boundaries, and key engineering trade-offs for the Dellivery COD NDR Rescue pilot.

## High-Level Flow

```mermaid
flowchart LR
    TMS["Legacy TMS Sandbox<br/>(30 RPM, 50/page, flaky 5xx)"]
    Eval["Automated Eval Harness<br/>POST /api/eval/*"]
    UI["Customer Chat (/chat/:id)<br/>& Ops Console (/ops)"]
    API["FastAPI App<br/>(backend/main.py)"]
    Orch["Orchestrator & State Machine<br/>(backend/agent/)"]
    PII["PII Masker & Opt-Out Guard<br/>(backend/safety/pii.py)"]
    LLM["OpenAI gpt-4o-mini<br/>(Structured JSON Schema)"]
    Client["Resilient TMSClient<br/>(29 RPM, backoff, Idempotency-Key)"]
    DB[("SQLAlchemy DB<br/>SQLite local / PostgreSQL prod")]

    Eval --> API
    UI <-->|"REST + 4s polling"| API
    API --> Orch
    Orch --> PII
    PII -->|"masked text only"| LLM
    LLM -->|"typed Extraction JSON"| Orch
    Orch --> DB
    Orch --> Client
    Client <--> TMS
    TMS -.->|"paginated NDR feed (50/page)"| Client
```

FastAPI serves both the REST API and the built React + Vite + Tailwind frontend (`frontend/dist/`). `GET /` redirects to `/ops`, `/ops` serves the Ops Console, and `/chat/{conversation_id}` serves the WhatsApp-style customer chat simulator.

## Key Modules

| Path | Responsibility |
| --- | --- |
| `backend/main.py` | App factory, lifespan DB init/upgrade, router mounting (eval hooks gated by `ENABLE_EVAL_HOOKS`), static frontend serving, `GET /` redirect, `GET /health`. |
| `backend/config.py` | Pydantic `BaseSettings` loaded from `.env` (`DATABASE_URL`, `TMS_BASE_URL`, `TMS_API_KEY`, `OPENAI_API_KEY`, `EXTRACTION_MODEL`, INR token prices, `ENABLE_EVAL_HOOKS`). |
| `backend/models.py` | SQLAlchemy 2.0 ORM schema (`shipments`, `conversations`, `messages`, `timeline_events`). |
| `backend/db.py` | SQLite/PostgreSQL engine factory (enables SQLite foreign keys, normalizes Neon/Render `postgres://` URLs to `postgresql+psycopg`, disables prepared statements on `-pooler` hosts, hides SQL parameter & row dumps from logs) plus serialized `write_transaction`. |
| `backend/tms/client.py` | Async `TMSClient` enforcing a 29 RPM rolling 60s window per `tms_api_key`, honoring `Retry-After`, exponential backoff + jitter (4 attempts) on `429`/5xx/dropped connections, 50/page NDR pagination, pincode preflight check, and deterministic `Idempotency-Key: {ndr_id}:{action}` on writes. |
| `backend/safety/pii.py` | Deterministic `is_opt_out()` detector (EN/HI/Hinglish/TA), `mask_pii()` span redactor (phones, emails, introduced names, addresses, known private values), and `httpx` URL log redaction filter (`redact_tms_request_log`). |
| `backend/agent/orchestrator.py` | Turn lifecycle: suppression checks, takeover gating, PII masking, local fast-paths, structured LLM extraction, confirmation gate, durable `writing`/`stopping` intent persistence, and synchronous TMS write-back with retry. |
| `backend/agent/state_machine.py` | Deterministic rules: date/slot validation (IST +1 to +3 days, no Sundays, `morning`/`afternoon`/`evening`), local schedule/address/assent parsing, abuse/discount detection, and confirmation summaries. |
| `backend/agent/extractor.py` | Thin `httpx` wrapper over OpenAI Chat Completions with strict JSON Schema (`Extraction`: `intent`, `language`, `date`, `slot`), `temperature: 0`, `store: false`, and token usage tracking. Has no TMS tools or customer identifiers. |
| `backend/agent/prompts.py` | Static localized templates for all 5 NDR reason codes and replies across `en`, `hi` (Devanagari), `hinglish`, and `ta` (Tamil script). |
| `backend/agent/brand_policy.py` | Loads per-brand tone, allowed languages, and allowed actions from `backend/config/brands.json`. |
| `backend/api/eval_routes.py` | Exact automated eval contract mounted only when `ENABLE_EVAL_HOOKS=true`. |
| `backend/api/chat_routes.py` | Customer chat transcript/turn endpoints with private read-back cookie and HMAC `#access=` link check (`transcript_session.py`). |
| `backend/api/ops_routes.py` | Ops metrics, shipment list/filters, shipment detail/timeline, human takeover, manual reply, and `retry-write` endpoint. |
| `eval/run_eval.py` | Replays all 300 `data/sample_conversations.jsonl` cases offline or with `--live-model`, reporting accuracy and ₹ model cost per rescued shipment. |
| `frontend/src/main.jsx` | Single-bundle React UI for `/ops` and `/chat/:id` polling every 4 seconds. |

## Data Model

![ER Diagram](diagrams/er-diagram-v2.png)

- **`shipments`**: `id`, `awb` (unique), `brand`, `reason_code`, `status` (`open`/`closed`), `created_at`.
- **`conversations`**: `id`, `shipment_id` (FK), `ndr_id`, `attempted_at`, `language`, `status` (`open`, `collecting`, `confirming`, `writing`, `stopping`, `resolved`, `ops`, `abuse_closed`, `opted_out`), `city`, `draft` (JSON payload awaiting confirmation/write), `automatic_outreach`, `reminder_due_at`, `reminder_sent`, `human_takeover`, `eval_tms_api_key`, `input_tokens`, `output_tokens`, `estimated_cost_inr`, `created_at`.
- **`eval_sessions`** stores one private, randomly generated numeric handle per eval conversation. Only the authenticated sandbox lookup issues this handle.
- **`messages`**: `id`, `conversation_id` (FK), `role` (`customer`, `agent`, `ops`), `text` (redacted transcript shown in Ops), `customer_text` (private unredacted read-back for authorized customer session only), `transcript_owner` (SHA-256 hash of session cookie), `created_at`.
- **`timeline_events`**: `id`, `shipment_id` (FK), `conversation_id` (FK), `event_type` (e.g., `OUTREACH_SENT`, `state:confirming->writing`, `write:reattempt:attempt`, `write:reattempt:failed`, `write:reattempt:success`, `HUMAN_TAKEOVER`, `HUMAN_REPLY`, `handoff:no_reply`), `human_takeover`, `tms_http_status`, `created_at`.

Schema creation and additive column upgrades run automatically on startup via `initialize_database()` in `backend/db.py`.

## Conversation State Machine & Write Safety

1. **Deterministic opt-out first:** `is_opt_out()` runs before takeover, LLM extraction, and pending proposals. It persists `status = "stopping"` and `draft = {"action": "opt_out"}`, calls `POST /v1/shipments/{awb}/opt-out` with `Idempotency-Key: {ndr_id}:opt-out`, confirms once, and suppresses all future outreach/replies across sibling conversations for that shipment.
2. **Confirmation gate:** No `reattempt`, `address`, `prepaid`, or `rto` write executes until the customer explicitly confirms the exact proposed details in a subsequent turn. Conflicting instructions (e.g., saying `"cancel kar do"` while confirming a re-attempt) pivot to the new proposal instead of executing the old one.
3. **Durable write-before-send:** Before contacting the TMS, the authorized payload is committed with `status = "writing"` (or `"stopping"`). If retries exhaust on 429/5xx/dropped connections, the API returns HTTP `502` (`"TMS write pending retry"`) while keeping the intent intact so Ops (`POST /api/ops/conversations/{id}/retry-write`) retries the exact same payload and `Idempotency-Key`.
4. **Synchronous eval contract:**
   - `POST /api/eval/conversations` `{"awb", "tms_api_key"}` → looks up the open NDR via paginated `GET /v1/ndr?awb=...` → returns `{"conversation_id", "messages": [{"text"}]}` and sets `Customer-Chat-URL` header for private address read-back.
   - `POST /api/eval/conversations/{id}/messages` `{"text"}` → runs the agent and completes any confirmed TMS write-back synchronously before returning `{"messages": [{"text"}]}`.

## Security & Privacy Boundaries

- **LLM boundary:** `Extractor` receives `{language, today_ist, pending_action, text}` after the orchestrator masks common PII patterns and known TMS names, address lines, and pincodes. The known values are stored locally on the conversation for subsequent masking. They are absent from the model context and API schemas. The extractor has no tool access.
- **Ops & log boundary:** Customer address confirmations are stored in `Message.text` as `[address]`/`address [REDACTED]`; unredacted values are only returned to the submitting session cookie or the HMAC-signed `Customer-Chat-URL` fragment token. `httpx` logs scrub shipment AWBs and pincodes from URLs, and SQLAlchemy disables parameter and row dumps.
- **Multi-tenant eval isolation:** Eval conversations store their originating tenant key in `eval_tms_api_key` (never returned in API responses) so write-backs never use the deployment's default key.

## Design Trade-offs & Known Limitations

| Decision | Trade-off / Limitation |
| --- | --- |
| **Static templates + structured LLM classifier** | Keeps LLM cost ultra-low (**₹0.0076** token cost per rescue on `gpt-4o-mini`), eliminates hallucinated refund/discount promises, and gives predictable EN/HI/Hinglish/TA copy. Trade-off: `brands.json` `tone` currently guides extraction only and does not vary customer-facing phrasing. |
| **Re-attempt window: tomorrow (+1 to +3 days IST), no Sundays** | Stricter than the TMS API's "today to +3 days" rule to avoid promising same-day courier runs that are already dispatched. |
| **In-memory per-process rate limiter (29 RPM)** | Zero external dependencies (no Redis) and exact per-key rolling window + `Retry-After` handling, but requires a single app process per tenant key in production. |
| **Polling UI (4s) over WebSockets** | Simple, stateless, works cleanly on free-tier hosting and survives restarts. Trade-off: `GET /api/ops/shipments` is not yet paginated, so very large imports (>1k shipments) will need pagination/search. |
| **Operator and customer access** | Public Ops reads show masked transcripts. Ops writes require a server-configured bearer key, held in browser memory while unlocked. Customer writes require a per-chat link or the scoped cookie established with that link. Eval messages use their separate private numeric handle. Tenant credentials remain stored in the pilot database. |
| **Token-only cost metric** | The ₹0.0076/rescue figure measures LLM tokens only; real unit economics must add WhatsApp Business API template/conversation fees (₹0.12–₹0.88/msg), hosting, DB, and human-escalation cost (still well below ₹150–₹200 RTO loss). |
| **In-process outreach and reminders** | With `ENABLE_NDR_WORKER=true`, one lifespan poller reads the configured tenant's open feed using the shared per-key limiter. The shipment transaction stores the NDR ID, failed-attempt timestamp, opener, and first deadline together. A separate timer loop rechecks due conversations under the same shipment lock as inbound messages. Replies and takeover cancel the timer. After a restart the persisted deadline resumes, and the handoff delay starts when the reminder is posted. Outreach appears in the web simulator. |
| **Render free tier** | Service sleeps after 15 minutes of inactivity, so cold starts can add 30–60s to the first request. |
| **Additive schema upgrades without Alembic** | Fast and zero-boilerplate for SQLite/PostgreSQL pilot deployments; `Conversation` enforces a unique constraint on `(shipment_id, ndr_id)` for fresh schemas, and production should adopt Alembic migrations. |
| **Known hardening items** | `TimelineEvent` does not yet store redacted write payloads (date/slot, pincode, `Idempotency-Key`); masking unknown names and addresses depends on recognizable text patterns; `GET /api/ops/shipments` lacks pagination/search for >1k shipments. |
