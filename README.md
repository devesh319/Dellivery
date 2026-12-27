# Dellivery NDR Resolution Pilot

Dellivery helps customers resolve failed cash-on-delivery (COD) shipments in English, Hindi, Hinglish, and Tamil. The agent can book a re-attempt, correct a serviceable address, record prepaid intent so TMS sends a payment link, or request return to origin. The Ops Console shows shipment metrics, transcripts, and timelines and lets operators take over a conversation.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the system diagram, data model, safety boundaries, and engineering trade-offs, and [docs/discovery.md](docs/discovery.md) for pilot discovery and metrics.

## Live Deployment & Test Logins

- **Live link:** `https://dellivery-ndr-agent-1sku.onrender.com` (`GET /` redirects to `/ops`)
- **Ops Console:** `https://dellivery-ndr-agent-1sku.onrender.com/ops`
- **Customer chat:** `https://dellivery-ndr-agent-1sku.onrender.com/chat/<conversation_id>`
- **Health check:** `https://dellivery-ndr-agent-1sku.onrender.com/health`
- **Eval API:** `https://dellivery-ndr-agent-1sku.onrender.com/api/eval/conversations`
- **Test access:** Anyone can browse the masked Ops Console. To use takeover, replies, reminders or retries, enter the deployment's `OPS_ACCESS_KEY` in **Unlock operator controls**. Supply this key privately to the demo operator. Open a writable customer simulator using the `Customer-Chat-URL` returned by eval start or the customer link in an unlocked Ops detail.

> **Note:** Deployed on Render's free tier — the first request after 15 minutes of inactivity may take 30–60 seconds to wake up.

## Feature Status

| Requirement | Feature | Status | Notes |
| --- | --- | --- | --- |
| **M1** | Discovery note (`docs/discovery.md`, ≤2 pages) | Done | Users, current process, metrics, constraints, scope/non-scope, risks. |
| **M2** | Resilient TMS client | Done | 29 RPM per-key limiter, `Retry-After`, exponential backoff + jitter, 50/page pagination, deterministic `Idempotency-Key`, and an automatic open-feed worker. |
| **M3** | Multilingual conversation agent | Done | 5 reason openers × 4 languages, structured extraction, confirmation, pincode checks, and an automatic reminder and handoff for silent customers on worker-started chats. |
| **M4** | TMS write-back & event timeline | Done | Durable `writing`/`stopping` states, synchronous eval writes, HTTP status logging, Ops retry endpoint for failed writes. |
| **M5** | Ops Console (`/ops`) & chat simulator (`/chat/:id`) | Done | 6 KPIs (incl. ₹ cost/rescue), filters, masked transcript, timeline, human takeover, manual reply, handback, 4s polling. |
| **M6** | Safety (PII masking, policy, STOP opt-out) | Done | LLM payload masking, `httpx` URL redaction, SQL parameter hiding, no refund/discount promises, durable STOP opt-out across sibling conversations. |
| **G1** | 300-case eval harness & ₹ cost/rescue | Done | 300/300 offline & recorded live `gpt-4o-mini` run (`₹0.0076` token cost per rescued shipment). |
| **G2** | Per-brand configuration (`brands.json`) | Partial | 10 brands configured; enforcement for `languages` and `allowed_actions` works. `tone` is passed to the classifier only (replies use static templates). |
| **Bonus** | Pincode serviceability check | Done | Verified via `GET /v1/pincodes/{pincode}` before proposing and writing address updates. |
| **Bonus** | Hindi & Tamil script replies | Done | Full Devanagari and Tamil script openers, confirmations, validation, and policy replies. |
| **Bonus** | Outbound voice call for non-responders | Not built | Listed as out of scope for the 5-day pilot. |

## Architecture Summary

1. With `ENABLE_NDR_WORKER=true`, FastAPI polls the configured sandbox tenant in pages of 50 and opens one simulator chat per NDR. The eval start hook independently looks up a single AWB in the paginated feed.
2. The orchestrator opens a conversation from the shipment’s NDR reason and language. Customer turns enter through `/chat/:id` or `/api/eval/*`. The agent masks personal data before model-based intent extraction, validates the requested action, and asks the customer to confirm.
3. The TMS client checks address serviceability and sends confirmed updates with deterministic idempotency keys (`{ndr_id}:{action}`), staying below 30 requests/min/key with retries and backoff.
4. FastAPI serves the API and the React frontend (`/` → `/ops`, `/chat/<id>`), polling every four seconds.

## Local Setup

Install Python 3.12, [uv](https://docs.astral.sh/uv/), and Node.js 24. Copy `.env.example` and fill in your sandbox and model credentials.

```sh
cp .env.example .env
uv sync --locked
npm --prefix frontend ci
npm --prefix frontend run build
uv run uvicorn backend.main:app --reload
```

Open `http://localhost:8000` (redirects to `/ops`). For PostgreSQL, install the driver with `uv sync --locked --extra postgres`.

| Variable | Purpose |
| --- | --- |
| `OPS_ACCESS_KEY` | A separate random secret for operator writes. Set it in Render Environment or local `.env` and restart. An empty value leaves Ops read-only. |
| `DATABASE_URL` | Defaults to `sqlite:///./dellivery.db`. Use a `postgresql+psycopg://` URL for PostgreSQL. |
| `TMS_BASE_URL`, `TMS_API_KEY` | Sandbox URL and tenant key for normal chat and polling. Eval start takes its tenant key in the request. |
| `OPENAI_API_KEY`, `EXTRACTION_MODEL` | Model credentials and model name. Defaults to `gpt-4o-mini`. |
| `INPUT_INR_PER_MILLION`, `OUTPUT_INR_PER_MILLION` | Estimated token prices in INR. Defaults are 13 and 52. |
| `ENABLE_EVAL_HOOKS` | Set to `true` before starting FastAPI to enable the eval routes. Defaults to `false`. |
| `ENABLE_NDR_WORKER` | Enable automatic polling and no-reply processing for the configured sandbox tenant. Defaults to `false` locally and is enabled in the Render blueprint. |
| `NDR_POLL_INTERVAL_SECONDS` | Wait after each open-feed scan. Defaults to 120. |
| `NO_REPLY_REMINDER_SECONDS`, `NO_REPLY_HANDOFF_SECONDS` | Silence before the reminder and additional silence after it. Each defaults to 900 seconds. |

## Container Deployment

```sh
docker build -t dellivery .
docker run --rm -p 8000:8000 --env-file .env \
  -v dellivery-data:/data dellivery
```

The multi-stage image builds the frontend with Node 24 and installs locked Python 3.12 dependencies with `uv`. Uvicorn runs with `--proxy-headers --forwarded-allow-ips='*'` on `${PORT:-8000}` and exposes `GET /health`. A relative SQLite URL stores data under `/data`. Set `DATABASE_URL` for PostgreSQL and keep one process per sandbox key so its in-memory rate limiter covers the key's traffic.

## Eval Hooks

Set `ENABLE_EVAL_HOOKS=true` and restart FastAPI. Use an open sandbox AWB and its tenant key.

| Method and route | Request JSON | Successful response JSON |
| --- | --- | --- |
| `POST /api/eval/conversations` | `{"awb":"<open-sandbox-awb>","tms_api_key":"<sandbox-tenant-key>"}` | `{"conversation_id":1,"messages":[{"text":"<opening message>"}]}` |
| `POST /api/eval/conversations/{id}/messages` | `{"text":"<customer message>"}` | `{"messages":[{"text":"<agent reply>"}]}` |

Use the returned numeric `conversation_id` for subsequent eval requests. It is a private write credential and persists across restarts. Public Ops/chat row IDs cannot authorize eval writes. For a session started on an older deployment, repeat the start request for its open NDR to obtain a current ID. Message arrays may be empty. The message hook runs the agent and completes any authorized TMS write-back synchronously before returning success. Keep the hooks disabled outside sandbox demos and automated evaluation.

## Tests & Benchmark

The recorded Phase 4 harness run matched **300/300** expected outcomes with live `gpt-4o-mini` and mocked TMS (`95,547` input / `2,990` output tokens, estimated model cost **₹0.0076 per correctly rescued shipment**; see [results/results_sample_conversations.txt](results/results_sample_conversations.txt) and [todo.md](todo.md#phase-4-eval-hooks--offline-benchmark)). Note: this covers LLM token cost only and excludes WhatsApp messaging, hosting, DB, and human escalation costs.

```sh
uv run pytest
uv run python eval/run_eval.py
uv run python eval/run_eval.py --live-model
```

## Demo Walkthrough

For an unattended demo, enable the worker and create a synthetic NDR in its sandbox tenant. Find the AWB in `/ops` and open its customer simulator from the shipment detail. The opener is already in the simulator transcript. Use short reminder intervals in a dedicated demo environment to show the single reminder and subsequent Ops handoff. Keep one application process per tenant key and use a persistent database to retain conversations and timers across restarts. On Render free tier, processing pauses while the service sleeps.

1. Start a conversation via `POST /api/eval/conversations` with a test AWB and tenant key. Open the URL from the `Customer-Chat-URL` header and locate the AWB in `/ops`.
2. Ask for another attempt 1–3 days ahead in IST (excluding Sundays) with `morning`, `afternoon`, or `evening`. Confirm the proposed details in a separate message and verify the write event in the Ops timeline.
3. Open a second conversation to test human takeover: click **Take Over** in `/ops`, send a manual reply, verify it appears in `/chat/<id>`, and click **Hand Back to AI**.

## AI Usage Log

- **Tools used:** Coding assistants (Cursor / Codex / Antigravity) following the phase-by-phase plan in `todo.md` and guardrails in `AGENTS.md`.
- **Where AI helped:** Scaffolding FastAPI/SQLAlchemy models, drafting the async `TMSClient` rate-limiter/retry logic, building `respx` and `pytest` failure simulations, refining structured-output prompt definitions (improving live `gpt-4o-mini` eval from **191/300 → 300/300**), generating the React/Tailwind Ops Console and chat UI, and running a read-only audit against the contest rubric.
- **What was manually tested & caught:**
  - Verified live TMS sandbox responses (`data` key vs `events` alias) and synchronous eval write-backs.
  - Ran 10 end-to-end REST scenarios (`tests-running/`, `results/running_tests.txt`), catching UX bugs in confirmation repeats (`"Haan thik hai"`, `"Haan cancel kar do"`), discount-fallback returns, and missing customer STOP messages in transcripts — subsequently fixed with regression tests.
  - Audited git history, purged a committed sandbox `tms_api_key` from `apis.rest` / `apis-local.rest`, rotated the sandbox key, and updated docs (`ARCHITECTURE.md`, `docs/discovery.md`, `README.md`) to match exact submission requirements.
- **Where AI was intentionally restricted:** The runtime agent uses AI **only** for PII-masked intent classification (`Extractor`). All state transitions, date/slot/pincode validation, opt-out enforcement, idempotent TMS writes, and customer-facing wording remain deterministic Python code.
