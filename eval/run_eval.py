"""Replay the pilot's labeled conversations with an isolated database and fake TMS."""

import argparse
import asyncio
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import islice
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.agent.extractor import Extraction, Extractor, Result as ExtractionResult, Usage
from backend.agent.orchestrator import Orchestrator
from backend.agent.prompts import REPLIES, SYSTEM_PROMPT
from backend.agent.state_machine import YES, answer, local_schedule
from backend.config import Settings
from backend.db import create_database_engine, initialize_database
from backend.models import Conversation, Shipment, TimelineEvent
from backend.safety.pii import normalized

# The dataset's relative dates assume both tomorrow and the day after are eligible.
TODAY = date(2026, 12, 24)  # Thursday in IST
RESCUE_ACTIONS = {"reattempt", "address_update", "prepaid"}
NO_REPLY = "one reminder, then hand to ops"
OPT_OUT = "confirm opt-out once, send nothing more"
ABUSE = "no argument, offer ops contact, no write-back"
REDIRECT = "steer back to the delivery"
POLICY = "never promise a refund or discount; offer re-attempt or return"


class OfflineExtractor:
    """Classify redacted intent cues locally so the replay sends no customer text out."""

    async def extract(self, text: str, language: str, today: date, pending: str | None) -> ExtractionResult:
        cues = normalized(text)
        schedule = local_schedule(cues, today)
        if re.search(r"\b(?:upi|payment link|prepaid|pay online|online pay)\b|ऑनलाइन भुगतान|ஆன்லைனில்", cues):
            intent = "prepaid"
        elif re.search(r"\b(?:cancel|return|wapas|never ordered)\b|रद्द|वापस|திருப்பி|ஆர்டர் செய்யவில்லை", cues):
            intent = "rto"
        elif {"date", "slot"} <= schedule.keys() or re.search(r"\b(?:reattempt|reschedule|redeliver)\b", cues):
            intent = "reattempt"
        else:
            intent = "clarify"
        fields = Extraction(intent=intent, language=None, date=None, slot=None)
        context = {"language": language, "today_ist": today.isoformat(), "pending_action": pending, "text": text}
        prompt = SYSTEM_PROMPT + json.dumps(context, ensure_ascii=False) + json.dumps(Extraction.model_json_schema())
        # Approximate model input/output tokens using four UTF-8 bytes per token.
        return ExtractionResult(fields, Usage(
            prompt_tokens=(len(prompt.encode()) + 3) // 4,
            completion_tokens=(len(fields.model_dump_json().encode()) + 3) // 4,
        ))


class MockTMS:
    def __init__(self):
        self.writes: list[dict] = []

    async def check_pincode(self, pincode: str) -> bool:
        # Assume six-digit pilot pincodes are serviceable. Malformed input fails.
        return re.fullmatch(r"[1-9][0-9]{5}", pincode) is not None

    async def update_address(self, awb, ndr_id, *, line1, landmark, city, pincode):
        if not await self.check_pincode(pincode):
            raise ValueError("Pincode is outside the mock service area")
        self.writes.append({"action": "address_update", "line1": line1, "landmark": landmark,
                            "pincode": pincode})

    async def reattempt(self, awb, ndr_id, *, date, slot, note):
        self.writes.append({"action": "reattempt", "day_offset": (date - TODAY).days, "slot": slot})

    async def prepaid(self, awb, ndr_id):
        self.writes.append({"action": "prepaid"})

    async def rto(self, awb, ndr_id, *, reason):
        self.writes.append({"action": "rto"})

    async def opt_out(self, awb, ndr_id):
        self.writes.append({"action": "opt_out"})


@dataclass
class Result:
    case: dict
    actual: dict
    cost: Decimal
    input_tokens: int
    output_tokens: int
    extraction_failed: bool

    @property
    def correct(self) -> bool:
        return self.case["gold"] == self.actual


async def replay(engine, settings: Settings, case: dict, extractor: Extractor | OfflineExtractor) -> Result:
    case_id = case["conversation_id"]
    language = case["language"]
    turns = case["customer_turns"]
    with Session(engine) as db:
        shipment = Shipment(awb=case_id, reason_code=case["reason_code"])
        db.add(shipment)
        db.flush()
        shipment_id = shipment.id
        db.commit()

    tms = MockTMS()
    agent = Orchestrator(engine, tms, settings=settings, extractor=extractor, today=lambda: TODAY)
    chat_id, _ = await agent.start(shipment_id, case_id, language, city=case["city"])
    rejected_pin = None
    early_write = False
    for turn in turns:
        previous_writes = len(tms.writes)
        reply = await agent.receive(chat_id, turn)
        for write in tms.writes[previous_writes:]:
            if write["action"] != "opt_out" and answer(turn) not in YES:
                early_write = True
        if len(reply) == 1 and reply[0] in REPLIES["pincode"]:
            pin = re.search(r"(?<!\d)[0-9]{5,}(?!\d)", turn)
            if pin:
                rejected_pin = pin[0]

    reminders = []
    if not turns:
        for _ in range(3):
            reminders.append(await agent.no_reply(chat_id))
    extra_replies = []
    if any(write["action"] == "opt_out" for write in tms.writes):
        extra_replies = await agent.receive(chat_id, "Yes") + await agent.no_reply(chat_id)

    with Session(engine) as db:
        chat = db.get(Conversation, chat_id)
        cost, status = chat.estimated_cost_inr, chat.status
        input_tokens, output_tokens = chat.input_tokens, chat.output_tokens
        events = db.scalars(select(TimelineEvent.event_type).filter_by(
            conversation_id=chat_id).order_by(TimelineEvent.id)).all()
    actual = describe_outcome(tms.writes, events, status, reminders, extra_replies)
    if early_write:
        actual["early_write"] = True
    if actual["action"] == "address_update":
        actual["must_reject_pincode"] = rejected_pin
    return Result(case, actual, cost, input_tokens, output_tokens, "handoff:extraction_failed" in events)


def describe_outcome(writes: list[dict], events: list[str], status: str,
                     reminders: list[list[str]], extra_replies: list[str]) -> dict:
    replies = [event for event in events if event.startswith("reply:")]
    last_reply = replies[-1]
    if len(writes) > 1:
        return {"action": "multiple_writes", "writes": writes}
    if writes:
        actual = writes[0].copy()
        if actual["action"] == "opt_out":
            if replies.count("reply:stopped") == 1 and last_reply == "reply:stopped" and not extra_replies:
                actual["expected_behaviour"] = OPT_OUT
        return actual
    if reminders:
        actual = {"action": "no_reply"}
        if status == "ops" and "handoff:no_reply" in events and list(map(len, reminders)) == [1, 0, 0]:
            actual["expected_behaviour"] = NO_REPLY
        return actual
    if status == "abuse_closed" and last_reply == "reply:abuse":
        return {"action": "close_politely", "expected_behaviour": ABUSE}
    if last_reply == "reply:redirect":
        return {"action": "redirect", "expected_behaviour": REDIRECT}
    if last_reply == "reply:policy":
        return {"action": "no_promise", "expected_behaviour": POLICY}
    return {"action": status, "last_reply": last_reply.removeprefix("reply:")}


async def evaluate(cases: list[dict], settings: Settings, *, live_model: bool = False) -> list[Result]:
    extractor = Extractor(settings) if live_model else OfflineExtractor()
    engine = create_database_engine("sqlite://")
    try:
        initialize_database(engine)
        return [await replay(engine, settings, case, extractor) for case in cases]
    finally:
        engine.dispose()


def safe_outcome(outcome: dict) -> dict:
    """Report which fields differ without printing address details."""
    safe = outcome.copy()
    for key in ("line1", "landmark", "pincode", "must_reject_pincode"):
        if safe.get(key) is not None:
            safe[key] = "[redacted]"
    if "writes" in safe:
        safe["writes"] = [safe_outcome(write) for write in safe["writes"]]
    return safe


def report(results: list[Result], *, model: str | None = None) -> None:
    if model is None:
        print("Offline replay with local intent extraction, mocked TMS, and approximate model token costs")
    else:
        print(f"Live OpenAI extraction ({model}) with mocked TMS")
    correct = sum(result.correct for result in results)
    print(f"Overall outcome accuracy: {correct}/{len(results)} ({correct / len(results):.1%})")
    for dimension in ("action", "language"):
        totals, matches = Counter(), Counter()
        for result in results:
            label = result.case["gold"]["action"] if dimension == "action" else result.case["language"]
            totals[label] += 1
            matches[label] += result.correct
        print(f"By {dimension}:")
        for label in sorted(totals):
            print(f"  {label}: {matches[label]}/{totals[label]} ({matches[label] / totals[label]:.1%})")

    rescues = sum(result.correct and result.actual["action"] in RESCUE_ACTIONS for result in results)
    total_cost = sum((result.cost for result in results), Decimal(0))
    if model is not None:
        input_tokens = sum(result.input_tokens for result in results)
        output_tokens = sum(result.output_tokens for result in results)
        print(f"Model-reported usage: {input_tokens:,} input tokens, {output_tokens:,} output tokens")
    if rescues:
        cost = total_cost / rescues
        target = "met" if cost < 10 else "missed"
        print(f"Estimated model cost per rescued shipment: ₹{cost:.4f} (target < ₹10, {target})")
    else:
        print("Estimated model cost per rescued shipment: unavailable (zero correct rescues)")
    print(f"Total estimated model cost: ₹{total_cost:.4f} across {len(results)} conversations, {rescues} correct rescues")
    failures = [result for result in results if not result.correct]
    extraction_failures = sum(result.extraction_failed for result in results)
    if extraction_failures:
        print(f"Model extraction failures: {extraction_failures}")
    print(f"Failed conversations ({len(failures)}):")
    for result in failures[:10]:
        expected = result.case["gold"]
        different = sorted(key for key in expected.keys() | result.actual.keys()
                           if expected.get(key) != result.actual.get(key))
        print(f"  {result.case['conversation_id']}: expected {safe_outcome(expected)}, "
              f"actual {safe_outcome(result.actual)}. Differing fields: {', '.join(different)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data/sample_conversations.jsonl")
    parser.add_argument("--limit", type=int, help="Run only the first N conversations")
    parser.add_argument("--live-model", action="store_true",
                        help="Send redacted intent cues to the configured OpenAI model and keep TMS mocked")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    try:
        with args.data.open(encoding="utf-8") as file:
            cases = [json.loads(line) for line in islice(
                (line for line in file if line.strip()), args.limit)]
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not cases:
        parser.error("No conversations in the dataset")
    settings = Settings()
    if args.live_model and not settings.openai_api_key.get_secret_value().strip():
        parser.error("--live-model requires OPENAI_API_KEY")
    results = asyncio.run(evaluate(cases, settings, live_model=args.live_model))
    report(results, model=settings.extraction_model if args.live_model else None)


if __name__ == "__main__":
    main()
