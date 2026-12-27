# Pilot Discovery — Dellivery NDR Rescue

## 1. Problem & Today's Process

Dellivery delivers for ~2,000 D2C brands. Roughly **18% of cash-on-delivery (COD) orders fail on the first attempt**, generating a Non-Delivery Report (NDR) for reasons such as customer unreachable, address issue, future delivery requested, refused, or COD not ready.

- **Current workflow:** A **40-person NDR desk in Gurugram** manually calls customers from a spreadsheet.
- **Reach & timing:** They reach only **~35%** of customers, often after the courier has already marked the shipment for Return-to-Origin (RTO).
- **Business impact:** Every RTO costs the brand **₹150–₹200** in two-way freight. High RTO rates (~31% on pilot brands) are driving brand churn.

## 2. Users

| User | Need |
| --- | --- |
| **End customers (COD buyers)** | Fast WhatsApp-style resolution in their preferred language (English, Hindi script, Hinglish, or Tamil script) without spam. |
| **NDR desk agents (40, Gurugram)** | Single live console with transcripts, timelines, filters, and one-click takeover for escalations and no-replies. |
| **Head of Last-Mile Ops (Ritu Malhotra)** | Visibility into contacted, resolved, rescued %, median time to resolve, and ₹ cost per rescued shipment (<₹10 target). |
| **D2C brands** | Lower RTO without unauthorized promises (no refunds, discounts, or free delivery) and brand-appropriate language/action guardrails. |
| **Couriers** | Clean, single, valid updates in the TMS — never double-booked re-attempts or unserviceable pincodes. |

## 3. Success Metrics (4-Week Pilot Targets)

- **RTO rate (pilot brands):** down from **31% to < 24%**.
- **Re-attempt success rate:** **> 70%**.
- **Median time to resolve:** **< 2 hours** (with outreach within 30 minutes of failed attempt).
- **Unit cost:** **< ₹10 per rescued shipment** (LLM token cost measured at ₹0.0076/rescue on `gpt-4o-mini`; real rollout must also include WhatsApp messaging, infra, and Ops escalation costs).

## 4. Pilot Policy & TMS Constraints

Verified against the live sandbox (`https://d2fx6o52qv8n2b.cloudfront.net`, docs in [tms_api.md](tms_api.md)):

- **TMS reliability:** Paginated NDR feed (50/page, stops at `next_page: null`), **30 requests/min/key** (`429` + `Retry-After`), flaky 5xx and dropped responses. Client enforces **29 RPM**, exponential backoff + jitter, and deterministic `Idempotency-Key` headers on every write.
- **Re-attempt window:** **Tomorrow (+1 to +3 days in IST), no Sundays**, slots `morning`, `afternoon`, `evening`. *(Trade-off: the TMS accepts same-day re-attempts, but the pilot starts tomorrow to avoid promising runs already out for delivery.)*
- **Address updates:** Require house/flat number, landmark, city, and a valid 6-digit pincode verified serviceable via `GET /v1/pincodes/{pincode}` before writing.
- **COD-to-prepaid:** Capture intent and write `{"mode":"prepaid"}` to TMS; TMS sends the payment link.
- **Safety & brand rules:** Always confirm details before writing. Never promise refunds, discounts, or free delivery. Send at most **1 reminder** on no-reply, then hand off to Ops. Close abusive chats politely with Ops contact and **no TMS write-back**. On `"STOP"` / explicit opt-out, call TMS opt-out, confirm once, and stop all messaging. Mask phone numbers, names, and addresses before third-party LLM calls and logs.

## 5. Scope & Non-Scope

- **In scope (5-day pilot):** Resilient TMS client, multilingual chat agent (EN/HI/Hinglish/TA), confirmation gate, synchronous eval hooks (`ENABLE_EVAL_HOOKS=true`), per-shipment timeline, Ops Console with metrics and human takeover, WhatsApp-style web simulator (`/chat/:id`), offline/live-model eval harness on 300 sample conversations, per-brand config (`brands.json`), Docker/Render deployment.
- **Out of scope:** Live Meta WhatsApp Business API onboarding, hosting a payment gateway, automated refund/discount workflows, outbound AI voice calling, Ops Console SSO/RBAC, multi-region active-active rate limiting.

## 6. Key Risks & Mitigations

| Risk | Mitigation |
| --- | --- |
| **Double-booking couriers on retried writes** | Persist intent before sending (`writing`/`stopping`) and reuse deterministic `Idempotency-Key: {ndr_id}:{action}` on every retry. |
| **Rate-limit exhaustion / cascading 5xx** | Per-key rolling 60s limiter (<30 RPM), honor `Retry-After`, exponential backoff + jitter, manual Ops retry button for exhausted writes. |
| **PII leakage to LLM or logs** | Redact phones, emails, names, and addresses in `mask_pii()` before LLM calls; scrub AWBs/pincodes from `httpx` logs; hide SQL params/rows. |
| **False promises or unauthorized writes** | Static localized reply templates (LLM only classifies intent) + mandatory customer confirmation turn before any TMS write. |
| **Unserviceable pincodes / bad slots** | Validate date/slot in IST and check `GET /v1/pincodes/{pincode}` before proposing and writing address updates. |
| **Hidden-eval paraphrasing / cold starts** | Structured-output JSON schema + 300-case eval benchmark; note Render free tier sleeps after 15 min idle. |
