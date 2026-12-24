# Pilot discovery

The Dellivery pilot helps customers resolve failed cash-on-delivery (COD) shipments in English, Hindi, Hinglish, or Tamil. A conversation belongs to a shipment and can end in a confirmed delivery action or a handoff to Operations.

## TMS integration

The [sandbox contract](tms_api.md) documents bearer-token authentication, the paginated NDR feed, shipment lookup, serviceability lookup, and shipment write endpoints. Polling uses 50 events per page and stops at `next_page: null`. Webhooks can supplement polling. Keep traffic below 30 requests per minute per tenant key, honor `Retry-After`, and use exponential backoff with jitter on 429s, 5xx responses, and timeouts. Reuse a deterministic idempotency key for retries of the same write.

## Pilot policy

- Offer re-attempts one to three days ahead in India Standard Time, excluding Sundays, in the morning, afternoon, or evening. The pilot window starts tomorrow even though the TMS also accepts same-day re-attempts.
- Collect a house or flat number, landmark, city, and six-digit pincode for an address change. Check serviceability before writing the update.
- Confirm details with the customer before shipment actions. For a prepaid conversion, record the intent so the TMS can send the payment link. Never promise refunds, discounts, or free delivery.
- After one unanswered reminder, hand off to Operations. Close abusive conversations politely and offer an Operations contact without writing to TMS. For explicit opt-outs, call the opt-out endpoint, send one confirmation, and stop messaging.
- Mask names, phone numbers, and addresses in third-party model prompts and logs. Keep evaluation endpoints disabled by default. The pilot targets a cost below ₹10 per rescued shipment.

## Local data and open questions

Store shipments, their conversations, conversation messages, and shipment timeline events in SQLite for local development. Use PostgreSQL for production. The sandbox reference still leaves the base URL, exact response schemas, and full reason-code vocabulary to be verified when sandbox access is available. Keep sandbox keys in environment configuration.
