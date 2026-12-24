# Dellivery NDR Resolution Pilot

Dellivery helps customers resolve failed cash-on-delivery (COD) shipments in English, Hindi, Hinglish, and Tamil. The agent can book a re-attempt, correct a serviceable address, record prepaid intent so TMS sends a payment link, or request return to origin. The Ops Console shows shipment metrics, transcripts, and timelines and lets operators take over a conversation.

## Architecture

1. The TMS client polls open Non-Delivery Reports (NDRs) in pages of 50. `TMSClient.poll_ndr` is a one-pass import for a scheduler. The eval start hook looks up a single AWB in the paginated feed.
2. The orchestrator opens a conversation from the shipment’s NDR reason and language. Customer turns enter through the chat UI or the eval hooks. The agent masks personal data before model-based intent extraction. It validates the requested action and asks the customer to confirm.
3. The TMS client checks address serviceability and sends confirmed updates with deterministic idempotency keys. It stays below 30 requests per minute per key and retries transient failures.
4. FastAPI serves the API and the React frontend. The Ops Console at `/ops` and the customer chat at `/chat/<id>` poll every four seconds.

The pilot profiles in [backend/config/brands.json](backend/config/brands.json) configure the tone included in the extraction prompt, supported languages, and automated actions. A known brand falls back to its first configured language and hands disabled actions to Ops. Shipments without a configured brand use the standard pilot behavior.

## Local setup

Install Python 3.12, [uv](https://docs.astral.sh/uv/), and Node.js 24. Copy `.env.example` and fill in your sandbox and model credentials.

```sh
cp .env.example .env
uv sync --locked
npm --prefix frontend ci
npm --prefix frontend run build
uv run uvicorn backend.main:app --reload
```

Open `http://localhost:8000/ops`. For PostgreSQL, install the database driver with `uv sync --locked --extra postgres`.

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | Defaults to `sqlite:///./dellivery.db`. Use a `postgresql+psycopg://` URL for PostgreSQL. |
| `TMS_BASE_URL`, `TMS_API_KEY` | Sandbox URL and tenant key for normal chat and polling. Eval start takes its tenant key in the request. |
| `OPENAI_API_KEY`, `EXTRACTION_MODEL` | Model credentials and model name. Defaults to `gpt-4o-mini`. |
| `INPUT_INR_PER_MILLION`, `OUTPUT_INR_PER_MILLION` | Estimated token prices in INR. Defaults are 13 and 52. |
| `ENABLE_EVAL_HOOKS` | Set to `true` before starting FastAPI to enable the eval routes. Defaults to `false`. |

## Container deployment

```sh
docker build -t dellivery .
docker run --rm -p 8000:8000 --env-file .env \
  -v dellivery-data:/data dellivery
```

The image builds the frontend in a Node stage and installs locked Python 3.12 dependencies with uv. The runtime serves API and UI on port 8000 and exposes `GET /health`. A relative SQLite URL stores data under `/data`. Set `DATABASE_URL` to use PostgreSQL and keep one app process per sandbox key so its rate limiter covers the key’s traffic.

## Eval hooks

Set `ENABLE_EVAL_HOOKS=true` and restart FastAPI. Use an open sandbox AWB and its tenant key.

| Method and route | Request JSON | Successful response JSON |
| --- | --- | --- |
| `POST /api/eval/conversations` | `{"awb":"<open-sandbox-awb>","tms_api_key":"<sandbox-tenant-key>"}` | `{"conversation_id":1,"messages":[{"text":"<opening message>"}]}` |
| `POST /api/eval/conversations/{id}/messages` | `{"text":"<customer message>"}` | `{"messages":[{"text":"<agent reply>"}]}` |

Message arrays may be empty. The message hook runs the agent and completes any authorized TMS write-back synchronously before returning success. Keep the hooks disabled outside the sandbox demo and automated evaluation.

The recorded Phase 4 harness run matched **300/300** expected outcomes with live `gpt-4o-mini` and mocked TMS. The estimated model cost was **₹0.0076 per correctly rescued shipment**. [Benchmark notes](todo.md#phase-4-eval-hooks--offline-benchmark)

```sh
uv run pytest
uv run python eval/run_eval.py
uv run python eval/run_eval.py --live-model
```

## Demo walkthrough

- Ops Console URL: `https://<demo-host>/ops`
- Customer chat URL: `https://<demo-host>/chat/<conversation_id>`
- Eval API URL: `https://<demo-host>/api/eval/conversations`

1. Start a conversation through the eval start hook with a test AWB. Open the customer chat using the returned ID and locate the AWB in the Ops Console.
2. In the chat, ask for another attempt by giving an eligible date and slot. Choose a date one to three days away in IST, skipping Sunday, and use morning, afternoon, or evening. Confirm the proposed details in a separate message and check the write result in the Ops timeline.
3. Open a second test conversation to demonstrate takeover. Take over from Ops, send a manual reply, check that it appears in chat, and hand the conversation back to the agent.
