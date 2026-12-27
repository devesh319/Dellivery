import asyncio
import json
import logging
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.agent.brand_policy import BRANDS, brand_policy
from backend.agent.orchestrator import Orchestrator
from backend.agent.prompts import LANGUAGES, OPENERS, REPLIES, localized
from backend.config import Settings
from backend.db import create_database_engine, initialize_database
from backend.models import Conversation, Message, Shipment, TimelineEvent
from backend.safety.pii import is_opt_out, mask_pii
from backend.tms.client import NDREvent, TMSClient


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def service(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'agent.db'}")
    initialize_database(engine)
    with Session(engine) as db:
        db.add(Shipment(awb="A1", reason_code="ADDRESS_ISSUE"))
        db.commit()
    tms = AsyncMock(spec=TMSClient)
    tms.check_pincode.return_value = True
    agent = Orchestrator(engine, tms, settings=Settings(openai_api_key=SecretStr("test")),
                         today=lambda: date(2026, 12, 24))  # Thursday in IST
    yield agent
    engine.dispose()


def stored(service, chat_id):
    with Session(service.engine) as db:
        return db.get(Conversation, chat_id)


def events(service, chat_id):
    with Session(service.engine) as db:
        return list(db.scalars(select(TimelineEvent.event_type).where(
            TimelineEvent.conversation_id == chat_id).order_by(TimelineEvent.id)))


def model_reply(intent, *, language=None, day=None, slot=None):
    return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(
        {"intent": intent, "language": language, "date": day, "slot": slot})}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20}}


def test_all_five_openers_are_distinct_in_each_language():
    assert set(OPENERS) == {"CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "CUSTOMER_REFUSED",
                            "COD_NOT_READY", "FUTURE_DELIVERY_REQUESTED"}
    for index in range(len(LANGUAGES)):
        assert len({variants[index] for variants in OPENERS.values()}) == 5
    assert all(len(set(variants)) == 4 for variants in OPENERS.values())


def test_all_pilot_brand_profiles_load():
    assert set(BRANDS) == {
        "boat", "mamaearth", "wakefit", "plum", "snitch", "bewakoof", "sugar cosmetics",
        "lenskart lite", "bombay shaving co", "the souled store",
    }
    assert len({profile.tone for profile in BRANDS.values()}) == len(BRANDS)
    assert brand_policy("  boAt ") is BRANDS["boat"]
    assert brand_policy("Unknown brand") is None


@pytest.mark.anyio
@pytest.mark.parametrize("request_text", [
    "ஆன்லைனில் பணம் செலுத்தலாமா?",
    "Change my address to Flat 302, Rose Lane, near the post office, Pune 411027",
])
async def test_brand_policy_blocks_model_and_local_actions(service, respx_mock, monkeypatch, request_text):
    profile = brand_policy("boAt")
    monkeypatch.setitem(BRANDS, "boat", profile.model_copy(update={
        "languages": ("en",), "allowed_actions": ("reattempt", "rto"),
    }))
    with Session(service.engine) as db:
        db.get(Shipment, 1).brand = "boAt"
        db.commit()
    cid, opener = await service.start(1, "N1", "ta")
    assert opener == ["How can I help with this delivery?"]
    assert stored(service, cid).language == "en"
    model = respx_mock.post("https://api.openai.com/v1/chat/completions").respond(
        json=model_reply("prepaid", language="ta"))
    assert await service.receive(cid, request_text) == ["I’ve passed this delivery to Operations."]
    assert stored(service, cid).language == "en"
    if request_text.startswith("ஆன்லைனில்"):
        prompt, turn = json.loads(model.calls.last.request.content)["messages"]
        assert profile.tone in prompt["content"]
        assert json.loads(prompt["content"].splitlines()[-1]) == {
            "tone": profile.tone, "languages": ["en"], "allowed_actions": ["reattempt", "rto"],
        }
        assert json.loads(turn["content"])["language"] == "en"
    else:
        assert not model.called
    assert stored(service, cid).draft is None
    assert "handoff:brand_policy" in events(service, cid)
    assert await service.receive(cid, "yes") == []
    assert not service.tms.mock_calls
    await service.receive(cid, "STOP")
    service.tms.opt_out.assert_awaited_once_with("A1", "N1")


@pytest.mark.parametrize("phone", ["9876543210", "+91-9876543210", "+91 (98765) 43210",
                                  "9876 543 210", "९८७६ ५४३ २१०", "௯௮௭௬ ௫௪௩ ௨௧௦",
                                  "९८७६५४३२१०", "123456789012", "+1 (415) 555-2671"])
def test_pii_masks_phone_numbers(phone):
    assert mask_pii(f"Call {phone}, please.") == "Call [REDACTED], please."


@pytest.mark.parametrize("intro", ["My name is", "Mera naam", "मेरा नाम", "என் பெயர்"])
def test_pii_masks_introduced_names(intro):
    projected = mask_pii(f"{intro} Priya Raman, pay online?", private_values=("Priya",))
    assert projected == f"{intro} [REDACTED], pay online?"
    assert mask_pii(projected) == projected


@pytest.mark.parametrize("address", ["Flat no. 12, MG Road", "House 14", "Plot #7A",
                                    "Door No. A-23/2", "38 Rose Lane"])
def test_pii_masks_addresses(address):
    assert mask_pii(f"It's at {address}. Come at 5 pm!") == "It's at [REDACTED]. Come at 5 pm!"


def test_pii_masks_private_values_and_email():
    message = "Ask PRIYA  RAMAN at Green Park or email priya+delivery@example.com. Call 234-567."
    assert mask_pii(message, private_values=("Priya Raman", "Green Park", "234-567")) == (
        "Ask [REDACTED] at [REDACTED] or email [REDACTED]. Call [REDACTED]."
    )


@pytest.mark.parametrize("message,private", [
    ("Contact Asha about the parcel", "Asha"),
    ("I will be at Tulsi Vihar, Building C. Can I pay online?", "Tulsi Vihar, Building C"),
    ("Please text Dev Example about the parcel", "Dev Example"),
    ("Pata: Gulmohar Enclave; kal bhejo", "Gulmohar Enclave"),
    ("पता: 42 नेहरू मार्ग; कल भेजें", "42 नेहरू मार्ग"),
    ("முகவரி: 12 காந்தி தெரு; நாளை அனுப்புங்கள்", "12 காந்தி தெரு"),
])
def test_masks_unstructured_contact_details(message, private):
    masked = mask_pii(message)
    assert private not in masked
    assert "[REDACTED]" in masked
    assert mask_pii(masked) == masked


@pytest.mark.anyio
async def test_unlisted_recipient_and_locality_stay_out_of_model_request(service, respx_mock):
    route = respx_mock.post("https://api.openai.com/v1/chat/completions").respond(
        json=model_reply("prepaid", language="en"))
    cid, _ = await service.start(1, "N1", "en")
    await service.receive(cid, "Contact Asha about the parcel. I will be at Tulsi Vihar, Building C. Can I pay online?")
    wire = json.loads(route.calls.last.request.content)
    cue = json.loads(wire["messages"][1]["content"])["text"]
    assert "pay online" in cue and cue.count("[REDACTED]") == 2
    assert all(value not in cue for value in ("Asha", "Tulsi", "Building C"))


@pytest.mark.anyio
@pytest.mark.parametrize("lang,name,address,phone,intent", [
    ("en", "Dev Example", "Lotus Residency", "9876 543 210", "Can I pay online?"),
    ("hinglish", "dev udaharan", "Gulmohar Enclave", "9876-543-210", "Online payment ho sakta hai?"),
    ("hi", "देव उदाहरण", "कमल निवास", "९८७६ ५४३ २१०", "क्या ऑनलाइन भुगतान कर सकता हूँ?"),
    ("ta", "தேவ் உதாரணம்", "தாமரை இல்லம்", "௯௮௭௬ ௫௪௩ ௨௧௦", "ஆன்லைனில் செலுத்தலாமா?"),
])
async def test_model_wire_payload_masks_known_free_text_pii(service, respx_mock, caplog,
                                                     lang, name, address, phone, intent):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")
    route = respx_mock.post("https://api.openai.com/v1/chat/completions").respond(
        json=model_reply("prepaid", language=lang))
    event = NDREvent.model_validate({
        "awb": "A1", "ndr_id": "N1", "reason_code": "COD_NOT_READY",
        "customer": {"name": name, "preferred_language": lang}, "address": {"line1": address},
    })
    cid, _ = await service.start_eval(event, "test-tenant")
    assert await service.receive(cid, f"{name}, {address}. {phone}. {intent}") == [
        localized(REPLIES["confirm_prepaid"], lang)
    ]
    payload = json.loads(route.calls.last.request.content)
    context = json.loads(payload["messages"][1]["content"])
    assert context["text"] == f"[REDACTED], [REDACTED]. [REDACTED]. {intent}"
    with Session(service.engine) as db:
        transcript = db.scalars(select(Message.text).where(Message.role == "customer")).one()
    for sink in (json.dumps(payload, ensure_ascii=False), transcript, caplog.text):
        assert all(value not in sink for value in (name, address, phone))


@pytest.mark.parametrize("message", ["Kal shaam ko bhej dena",
                                     "  I can't do 5 pm. Try in 1-3 days, please!\n",
                                     "I'll be on the road in 1-3 days. At 5 pm the road is busy.",
                                     "Can we try 2026-12-26 at 5 pm?"])
def test_pii_preserves_conversational_text(message):
    assert mask_pii(message) == message


@pytest.mark.anyio
async def test_wire_payload_logs_and_cost(service, respx_mock, caplog):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")
    route = respx_mock.post("https://api.openai.com/v1/chat/completions").respond(json=model_reply("prepaid"))
    cid, _ = await service.start(1, "N1", "en")
    message = "My name is Priya Raman, +91 98765 43210. 38 Rose Lane. Can I pay online?"
    reply, = await service.receive(cid, message)
    assert "payment link" in reply
    payload = json.loads(route.calls.last.request.content)
    assert payload["response_format"]["json_schema"]["strict"]
    assert "pay online" in payload["messages"][1]["content"]
    with Session(service.engine) as db:
        transcript = " ".join(db.scalars(select(Message.text)))
    for sink in (json.dumps(payload), transcript, caplog.text):
        assert all(x.casefold() not in sink.casefold() for x in
                   ("98765", "43210", "Priya", "Raman", "38 Rose Lane", "Rose"))
    chat = stored(service, cid)
    assert (chat.input_tokens, chat.output_tokens) == (100, 20)
    assert chat.estimated_cost_inr == Decimal("0.00234")
    assert service.tms.mock_calls == []
    await service.receive(cid, "Yes, correct")
    service.tms.prepaid.assert_awaited_once_with("A1", "N1")
    assert await service.receive(cid, "Yes") == []
    assert events(service, cid)[-5:] == ["state:confirming->writing", "write:prepaid:attempt",
                                         "write:prepaid:success", "state:writing->resolved", "reply:done"]


@pytest.mark.anyio
@pytest.mark.parametrize("stop", ["STOP", "stop bhejna band karo", "संदेश भेजना बंद करो",
                                  "செய்திகள் அனுப்ப வேண்டாம்", "Please don't text me"])
async def test_stop_is_immediate_and_durable(service, stop):
    cid, _ = await service.start(1, "N1", "hinglish")
    sibling, _ = await service.start(1, "N2", "en")
    await service.receive(cid, "tomorrow morning")
    language = {"stop bhejna band karo": "hinglish", "संदेश भेजना बंद करो": "hi",
                "செய்திகள் அனுப்ப வேண்டாம்": "ta"}.get(stop, "en")
    assert await service.receive(cid, stop) == [localized(REPLIES["stopped"], language)]
    service.tms.opt_out.assert_awaited_once_with("A1", "N1")
    restarted = Orchestrator(service.engine, service.tms)
    for chat_id in (cid, sibling):
        assert await restarted.receive(chat_id, "yes") == []
        assert await restarted.receive(chat_id, stop) == []
        assert await restarted.no_reply(chat_id) == []
    assert await restarted.start(1, "N3", "en") == (cid, [])
    assert service.tms.opt_out.await_count == 1
    service.tms.reattempt.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("language,phrase", [
    ("en", "Please stop reaching out to me"),
    ("en", "No more delivery notifications"),
    ("en", "Please take my number off your list"),
    ("en", "Please do not send delivery notifications anymore"),
    ("hinglish", "Mujhe aur message nahi chahiye"),
    ("hinglish", "Mujhe delivery updates band kar do"),
    ("hi", "कृपया मुझसे संपर्क न करें"),
    ("ta", "தயவுசெய்து என்னைத் தொடர்பு கொள்ள வேண்டாம்"),
])
async def test_explicit_opt_out_paraphrase_suppresses_all_followups(service, language, phrase):
    cid, _ = await service.start(1, "N1", language)
    await service.set_takeover(cid, True)
    assert await service.receive(cid, phrase) == [localized(REPLIES["stopped"], language)]
    assert await service.receive(cid, "Yes") == []
    assert await service.receive(cid, phrase) == []
    assert await service.no_reply(cid) == []
    with pytest.raises(PermissionError):
        await service.manual_reply(cid, "Hello again")
    service.tms.opt_out.assert_awaited_once_with("A1", "N1")
    assert events(service, cid).count("reply:stopped") == 1


@pytest.mark.parametrize("phrase", [
    "Don't stop reaching out", "Stop wasting my time", "No more updates to my address.", "Don't opt out", "Don't stop texting me",
])
def test_opt_out_requires_withdrawal_of_contact(phrase):
    assert not is_opt_out(phrase)


@pytest.mark.anyio
@pytest.mark.parametrize("language,message,day,slot_label,assent", [
    ("en", "Please come tomorrow evening, not morning", "2026-12-25", "evening", "Yes"),
    ("en", "Tomorrow morning doesn't work, evening is fine", "2026-12-25", "evening", "Yes"),
    ("en", "Move the day after tomorrow morning to tomorrow evening", "2026-12-25", "evening", "Yes"),
    ("en", "Tomorrow morning, actually evening please", "2026-12-25", "evening", "Yes"),
    ("hinglish", "Kal shaam ko bhejo, subah nahi", "2026-12-25", "shaam", "Haan"),
    ("hi", "कल सुबह नहीं, शाम को भेजें", "2026-12-25", "शाम", "हाँ"),
    ("ta", "நாளை காலையில் வேண்டாம், மாலையில் அனுப்புங்கள்", "2026-12-25", "மாலை", "ஆம்"),
])
async def test_corrected_slot_is_proposed_then_written(service, respx_mock, language, message,
                                                    day, slot_label, assent):
    respx_mock.post("https://api.openai.com/v1/chat/completions").respond(json=model_reply(
        "reattempt", language=language, day=day, slot="morning"))
    cid, _ = await service.start(1, "N1", language)
    assert await service.receive(cid, "tomorrow morning")
    assert await service.receive(cid, message) == [
        localized(REPLIES["confirm_reattempt"], language).format(details=f"{day} ({slot_label})")
    ]
    service.tms.reattempt.assert_not_called()
    assert await service.receive(cid, assent)
    service.tms.reattempt.assert_awaited_once_with("A1", "N1", date=date.fromisoformat(day),
                                                 slot="evening", note="")


@pytest.mark.anyio
@pytest.mark.parametrize("request_text", [
    "Do not come tomorrow; Wednesday evening works.",
    "Don't come tomorrow morning; Wednesday evening works.",
])
async def test_rejected_relative_day_and_accepted_weekday(service, respx_mock, request_text):
    service.today = lambda: date(2026, 12, 27)
    respx_mock.post("https://api.openai.com/v1/chat/completions").respond(
        json=model_reply("reattempt", language="en", day="2026-12-28", slot="evening"))
    cid, _ = await service.start(1, "N1", "en")
    assert await service.receive(cid, request_text) == [
        localized(REPLIES["confirm_reattempt"], "en").format(details="2026-12-30 (evening)")]
    service.tms.reattempt.assert_not_called()
    await service.receive(cid, "Yes")
    service.tms.reattempt.assert_awaited_once_with("A1", "N1", date=date(2026, 12, 30),
                                                 slot="evening", note="")


@pytest.mark.anyio
@pytest.mark.parametrize("correction,day", [
    ("kal shaam nhi, parso subah", date(2026, 12, 29)),
    ("parso shaam nahi, kal subah", date(2026, 12, 28)),
])
async def test_hinglish_slot_correction_and_haan_chalega_from_hindi_chat(service, correction, day):
    service.today = lambda: date(2026, 12, 27)
    cid, _ = await service.start(1, "N1", "hi")
    assert await service.receive(cid, correction) == [
        localized(REPLIES["confirm_reattempt"], "hinglish").format(details=f"{day} (subah)")
    ]
    service.tms.reattempt.assert_not_called()
    assert await service.receive(cid, "haan chalega") == [localized(REPLIES["done"], "hinglish")]
    service.tms.reattempt.assert_awaited_once_with("A1", "N1", date=day, slot="morning", note="")
    assert await service.receive(cid, "haan chalega") == []


@pytest.mark.anyio
@pytest.mark.parametrize("message", ["Not morning", "Tomorrow morning or evening", "Please don’t come tomorrow morning", "Tomorrow or Saturday evening"])
async def test_rejected_or_ambiguous_slot_cannot_reuse_old_proposal(service, respx_mock, message):
    respx_mock.post("https://api.openai.com/v1/chat/completions").respond(
        json=model_reply("reattempt", language="en", day="2026-12-25", slot="morning"))
    cid, _ = await service.start(1, "N1", "en")
    await service.receive(cid, "tomorrow morning")
    assert await service.receive(cid, message) == [localized(REPLIES["schedule"], "en")]
    await service.receive(cid, "Yes")
    service.tms.reattempt.assert_not_called()


@pytest.mark.anyio
async def test_dropped_optout_response_blocks_reminders_and_retries_same_write(service):
    cid, _ = await service.start(1, "N1", "en")
    service.tms.opt_out.side_effect = [httpx.ReadTimeout("lost"), None]
    with pytest.raises(RuntimeError, match="pending retry"):
        await service.receive(cid, "STOP")
    assert stored(service, cid).status == "stopping"
    assert await service.no_reply(cid) == []
    assert len(await service.receive(cid, "yes")) == 1
    assert await service.receive(cid, "STOP") == []
    assert service.tms.opt_out.await_args_list[0] == service.tms.opt_out.await_args_list[1]
    assert "write:opt_out:failed" in events(service, cid)


@pytest.mark.anyio
@pytest.mark.parametrize("invalid", ["2026-12-27 morning", "2026-12-28 evening", "Sunday morning",
                                     "tomorrow night"])
async def test_invalid_schedule_and_confirmation_gate(service, invalid):
    cid, _ = await service.start(1, "N1", "en")
    reply, = await service.receive(cid, invalid)
    assert "excluding Sundays" in reply
    await service.receive(cid, "yes")
    service.tms.reattempt.assert_not_called()
    reply, = await service.receive(cid, "parso subah")
    assert "2026-12-26" in reply and "subah" in reply
    reply, = await service.receive(cid, "tomorrow evening")
    assert "2026-12-25" in reply and "evening" in reply
    service.tms.reattempt.assert_not_called()
    await service.receive(cid, "haan sahi hai")
    service.tms.reattempt.assert_awaited_once_with("A1", "N1", date=date(2026, 12, 25),
                                                  slot="evening", note="")


@pytest.mark.anyio
async def test_same_day_reattempt_allowed_except_sunday(service):
    cid, _ = await service.start(1, "N1", "en")
    reply, = await service.receive(cid, "today evening")
    assert "2026-12-24" in reply and "evening" in reply
    service.tms.reattempt.assert_not_called()
    await service.receive(cid, "Yes")
    service.tms.reattempt.assert_awaited_once_with("A1", "N1", date=date(2026, 12, 24),
                                                  slot="evening", note="")

    service.today = lambda: date(2026, 12, 27)  # Sunday in IST
    cid2, _ = await service.start(1, "N2", "en")
    reply, = await service.receive(cid2, "today evening")
    assert "excluding Sundays" in reply


@pytest.mark.anyio
@pytest.mark.parametrize(("language", "sunday", "guidance"), [
    ("en", "Sunday morning", "excluding Sundays"),
    ("hinglish", "Ravivar subah", "Sunday chhodkar"),
    ("hi", "रविवार सुबह", "रविवार छोड़कर"),
    ("ta", "ஞாயிறு காலை", "ஞாயிற்றுக்கிழமை தவிர"),
])
async def test_schedule_validation_is_localized(service, language, sunday, guidance):
    cid, _ = await service.start(1, "N1", "en")
    reply, = await service.receive(cid, sunday)
    assert guidance in reply
    assert stored(service, cid).language == language
    assert await service.receive(cid, "2026-12-28") == [reply]
    assert await service.receive(cid, "2026-12-28 morning") == [REPLIES["schedule"][0]]
    service.tms.reattempt.assert_not_awaited()


@pytest.mark.anyio
async def test_language_follows_model_turns_in_one_conversation(service, respx_mock):
    turns = [
        ("क्या मैं ऑनलाइन भुगतान कर सकता हूँ?", "hi"),
        ("Online payment ho payegi?", "hinglish"),
        ("ஆன்லைனில் பணம் செலுத்தலாமா?", "ta"),
        ("Can I pay online?", "en"),
    ]
    model = respx_mock.post("https://api.openai.com/v1/chat/completions").mock(side_effect=[
        httpx.Response(200, json=model_reply("prepaid", language=language)) for _, language in turns
    ])
    cid, opener = await service.start(1, "N1", "en")
    assert opener == [localized(OPENERS["ADDRESS_ISSUE"], "en")]
    previous = "en"
    for customer_text, language in turns:
        assert await service.receive(cid, customer_text) == [localized(REPLIES["confirm_prepaid"], language)]
        assert stored(service, cid).language == language
        payload = json.loads(model.calls.last.request.content)
        assert json.loads(payload["messages"][1]["content"])["language"] == previous
        previous = language
    service.tms.prepaid.assert_not_awaited()


@pytest.mark.anyio
async def test_local_address_turns_keep_language_until_customer_switches(service):
    cid, _ = await service.start(1, "N1", "en", city="Pune")
    assert await service.receive(cid, "मेरा पता बदलना है") == [localized(REPLIES["pincode"], "hi")]
    assert await service.receive(cid, "411021") == [localized(REPLIES["line1"], "hi")]
    assert await service.receive(cid, "Flat 2, near Park") == [
        localized(REPLIES["confirm_address"], "hi").format(details="Flat 2, Park, Pune, 411021")
    ]
    service.tms.update_address.assert_not_awaited()
    assert await service.receive(cid, "ஆம் சரி") == [localized(REPLIES["done"], "ta")]
    service.tms.update_address.assert_awaited_once()


@pytest.mark.anyio
async def test_address_correction_and_check_before_confirm(service):
    cid, _ = await service.start(1, "N1", "en", city="Pune")
    reply, = await service.receive(cid, "Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102")
    assert reply == localized(REPLIES["pincode"], "hinglish")
    service.tms.check_pincode.assert_not_awaited()
    await service.receive(cid, "yes")
    service.tms.check_pincode.side_effect = [False, True]
    reply, = await service.receive(cid, "Sorry, 411020 hai")
    assert reply == localized(REPLIES["pincode"], "hinglish")
    reply, = await service.receive(cid, "Sorry, 411021 hai")
    address = dict(line1="Flat 302, Shanti Apartments, Sector 21", landmark="SBI ATM",
                   city="Pune", pincode="411021")
    assert all(value in reply for value in address.values())
    service.tms.update_address.assert_not_awaited()
    with Session(service.engine) as db:
        transcript = " ".join(db.scalars(select(Message.text)))
        assert all(value not in transcript for value in address.values())
    await service.receive(cid, "हाँ, सही है")
    service.tms.update_address.assert_awaited_once_with("A1", "N1", **address)


@pytest.mark.anyio
async def test_address_fields_strip_inline_phone_and_email_before_tms_write(service):
    cid, _ = await service.start(1, "N1", "en", city="Bengaluru")
    reply, = await service.receive(
        cid,
        "Flat 302, Shanti Apartments, near SBI ATM, call 9876543210, email dev@example.com, pincode 560038",
    )
    assert "9876543210" not in reply
    assert "dev@example.com" not in reply
    assert "Flat 302, Shanti Apartments, SBI ATM, Bengaluru, 560038" in reply
    service.tms.update_address.return_value = httpx.Response(201)
    await service.receive(cid, "Yes")
    service.tms.update_address.assert_awaited_once_with(
        "A1", "N1",
        line1="Flat 302, Shanti Apartments",
        landmark="SBI ATM",
        city="Bengaluru",
        pincode="560038",
    )
    with Session(service.engine) as db:
        success = db.scalars(select(TimelineEvent).where(
            TimelineEvent.conversation_id == cid,
            TimelineEvent.event_type == "write:address:success",
        )).one()
        assert success.tms_http_status == 201


@pytest.mark.anyio
async def test_extractor_retries_transient_errors_and_fails_fast_on_401(service, respx_mock, monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    route = respx_mock.post("https://api.openai.com/v1/chat/completions").mock(side_effect=[
        httpx.ConnectError("reset"),
        httpx.Response(429, headers={"Retry-After": "1"}),
        httpx.Response(200, json=model_reply("prepaid", language="en")),
    ])
    cid, _ = await service.start(1, "N1", "en")
    assert await service.receive(cid, "Can I pay online?") == [localized(REPLIES["confirm_prepaid"], "en")]
    assert route.call_count == 3

    unauthorized = respx_mock.post("https://api.openai.com/v1/chat/completions").respond(401)
    cid2, _ = await service.start(1, "N2", "en")
    assert await service.receive(cid2, "Can I pay online?") == [localized(REPLIES["ops"], "en")]
    assert unauthorized.call_count == 4


@pytest.mark.anyio
@pytest.mark.parametrize("intro", ["House no is missing. Full address: ", "The address is wrong. It is "])
async def test_address_intro_preserves_unlabeled_house_number(service, intro):
    cid, _ = await service.start(1, "N1", "en", city="Pune")
    reply, = await service.receive(cid, intro + "B-17, Green Park Extension, near Park, pincode 411021")
    assert "B-17, Green Park Extension, Park, Pune, 411021" in reply
    service.tms.update_address.assert_not_awaited()
    await service.receive(cid, "Yes")
    service.tms.update_address.assert_awaited_once_with(
        "A1", "N1", line1="B-17, Green Park Extension", landmark="Park", city="Pune", pincode="411021")


@pytest.mark.anyio
async def test_missing_house_landmark_and_city(service):
    cid, _ = await service.start(1, "N1", "en")
    for message, expected in [("Rose Lane, pincode 600020", "house or flat"),
                              ("B-17, Green Park Extension", "landmark"),
                              ("Hanuman temple", "city"), ("Chennai", "B-17")]:
        reply, = await service.receive(cid, message)
        assert expected in reply
    service.tms.update_address.assert_not_awaited()
    await service.receive(cid, "ஆம், சரி")
    service.tms.update_address.assert_awaited_once_with(
        "A1", "N1", line1="B-17, Green Park Extension", landmark="Hanuman temple",
        city="Chennai", pincode="600020")


@pytest.mark.anyio
async def test_abuse_closes_without_any_write(service):
    cid, _ = await service.start(1, "N1", "en")
    abuse = "You people are useless idiots, stop wasting my time"
    assert not is_opt_out(abuse)
    reply, = await service.receive(cid, abuse)
    assert "Operations" in reply
    assert await service.receive(cid, "yes") == []
    assert await service.no_reply(cid) == []
    assert service.tms.mock_calls == []


@pytest.mark.anyio
@pytest.mark.parametrize(("message", "language"), [
    ("Give me a discount", "en"), ("Can you refund me?", "en"),
    ("தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.", "ta"),
])
async def test_policy_cancels_pending_confirmation(service, message, language):
    cid, _ = await service.start(1, "N1", "en")
    await service.receive(cid, "tomorrow evening")
    reply, = await service.receive(cid, message)
    assert reply == localized(REPLIES["policy"], language)
    await service.receive(cid, "yes")
    assert service.tms.mock_calls == []


@pytest.mark.anyio
async def test_offtopic_then_refusal_and_replayed_confirmation(service, respx_mock):
    route = respx_mock.post("https://api.openai.com/v1/chat/completions")
    route.mock(side_effect=[
        httpx.Response(200, json=model_reply("off_topic", language="hinglish")),
        httpx.Response(200, json=model_reply("rto", language="en")),
    ])
    cid, _ = await service.start(1, "N1", "en")
    reply, = await service.receive(cid, "Aaj match kaun jeeta?")
    assert reply == localized(REPLIES["redirect"], "hinglish")
    reply, = await service.receive(cid, "I never ordered this. Cancel it.")
    assert "Return this parcel" in reply
    service.tms.rto.assert_not_awaited()
    replies = await asyncio.gather(service.receive(cid, "yes"), service.receive(cid, "yes"))
    assert sum(map(len, replies)) == 1
    service.tms.rto.assert_awaited_once_with("A1", "N1", reason="customer_requested_return")


@pytest.mark.anyio
async def test_reminder_cap_and_handoff(service):
    cid, _ = await service.start(1, "N1", "ta")
    assert len(await service.no_reply(cid)) == 1
    assert await service.no_reply(cid) == []
    assert await service.no_reply(cid) == []
    assert stored(service, cid).status == "ops"
    assert events(service, cid).count("reply:reminder") == 1
    assert events(service, cid).count("handoff:no_reply") == 1
    assert service.tms.mock_calls == []


def test_upgrade_populated_phase_two_database(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as cx:
        cx.exec_driver_sql("CREATE TABLE conversations (id INTEGER PRIMARY KEY, shipment_id INTEGER, language TEXT, status TEXT, created_at DATETIME)")
        cx.exec_driver_sql("CREATE TABLE timeline_events (id INTEGER PRIMARY KEY, shipment_id INTEGER, event_type TEXT, created_at DATETIME)")
        cx.execute(text("INSERT INTO conversations (id, language, status) VALUES (1, 'hi', 'open')"))
    initialize_database(engine)
    initialize_database(engine)
    with Session(engine) as db:
        chat = db.get(Conversation, 1)
        assert chat.status == "open" and chat.estimated_cost_inr == chat.input_tokens == 0
    engine.dispose()


@pytest.mark.anyio
async def test_serviceability_failure_during_an_edit_invalidates_old_confirmation(service):
    cid, _ = await service.start(1, "N1", "en", city="Chennai")
    await service.receive(cid, "Flat 1, near Lake, pincode 600020")
    service.tms.check_pincode.side_effect = httpx.ReadTimeout("unavailable")
    await service.receive(cid, "pincode 600021")
    assert await service.receive(cid, "yes") == []
    assert stored(service, cid).status == "ops"
    service.tms.update_address.assert_not_awaited()


@pytest.mark.anyio
async def test_address_requires_actual_house_number_and_exact_pin(service, caplog):
    caplog.set_level(logging.DEBUG)
    cid, _ = await service.start(1, "N1", "en", city="Pune")
    reply, = await service.receive(cid, "Sector 21, near Rose Garden, pincode 411021")
    assert "house or flat" in reply
    reply, = await service.receive(cid, "Flat 9, pincode 411021X")
    assert "six-digit" in reply
    service.tms.check_pincode.assert_not_awaited()
    assert "Rose Garden" not in caplog.text and "411021" not in caplog.text


@pytest.mark.anyio
async def test_stale_confirmation_revalidates_date(service):
    cid, _ = await service.start(1, "N1", "en")
    await service.receive(cid, "tomorrow afternoon")
    service.today = lambda: date(2026, 12, 26)
    await service.receive(cid, "yes")
    assert stored(service, cid).status == "collecting"
    service.tms.reattempt.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(("language", "customer_text", "intent", "action"), [
    ("en", "Could the courier visit later?", "reattempt", "reattempt"),
    ("hinglish", "Kal shaam ko bhej dena", "reattempt", "reattempt"),
    ("hi", "क्या मैं ऑनलाइन भुगतान कर सकता हूँ?", "prepaid", "prepaid"),
    ("hinglish", "Parcel sender ko wapas karo", "rto", "rto"),
    ("ta", "வேறு இடத்தில் தர வேண்டும்", "address_update", "address"),
])
async def test_structured_intents_reach_the_correct_confirmation_path(
    service, respx_mock, language, customer_text, intent, action
):
    schedule = {"day": "2026-12-26", "slot": "evening"} if intent == "reattempt" else {}
    route = respx_mock.post("https://api.openai.com/v1/chat/completions").respond(
        json=model_reply(intent, language=language, **schedule))
    cid, _ = await service.start(1, "N1", language, city="Chennai")
    await service.receive(cid, customer_text)

    payload = json.loads(route.calls.last.request.content)
    context = json.loads(payload["messages"][1]["content"])
    schema = payload["response_format"]["json_schema"]["schema"]
    assert context["language"] == language
    assert context["text"] == customer_text
    with Session(service.engine) as db:
        assert db.scalar(select(Message.text).filter_by(conversation_id=cid, role="customer")) == customer_text
    assert intent in schema["properties"]["intent"]["enum"]
    assert set(schema["required"]) == {"intent", "language", "date", "slot"}
    assert schema["additionalProperties"] is False
    assert stored(service, cid).draft["action"] == action
    if action == "address":
        assert stored(service, cid).status == "collecting"
        await service.receive(cid, "Flat 4, near station, pincode 600020")
        assert route.call_count == 1
    assert stored(service, cid).status == "confirming"
    for name in ("reattempt", "prepaid", "rto", "update_address"):
        getattr(service.tms, name).assert_not_awaited()
    await service.receive(cid, "yes")
    assert stored(service, cid).status == "resolved"


@pytest.mark.anyio
@pytest.mark.parametrize("message", [
    None,
    {"content": '{"intent":"confirm","action":"prepaid"}'},
])
async def test_malformed_structured_output_records_usage_and_cannot_write(service, respx_mock, message):
    result = model_reply("prepaid")
    result["choices"][0]["message"] = message
    respx_mock.post("https://api.openai.com/v1/chat/completions").respond(json=result)
    cid, _ = await service.start(1, "N1", "en")
    await service.receive(cid, "pay online")
    await service.receive(cid, "yes")
    assert stored(service, cid).input_tokens == 100
    assert "llm:invalid_response" in events(service, cid)
    assert service.tms.mock_calls == []


@pytest.mark.anyio
async def test_address_rechecks_live_serviceability_on_confirmation(service, respx_mock, caplog):
    caplog.set_level(logging.DEBUG)
    settings = Settings(tms_base_url="https://tms.test", tms_api_key=SecretStr("mock-only"))
    lookup = respx_mock.get("https://tms.test/v1/pincodes/600020").mock(side_effect=[
        httpx.Response(200, json={"serviceable": True}),
        httpx.Response(200, json={"serviceable": False}),
    ])
    async with TMSClient(settings) as tms:
        agent = Orchestrator(service.engine, tms)
        cid, _ = await agent.start(1, "N1", "en", city="Chennai")
        reply, = await agent.receive(cid, "B-17, Green Park Extension, Hanuman temple அருகில், பின்கோடு 600020")
        assert "B-17, Green Park Extension, Hanuman temple, Chennai, 600020" in reply
        assert lookup.call_count == 1
        reply, = await agent.receive(cid, "yes")
        assert "six-digit" in reply
        assert lookup.call_count == len(respx_mock.calls) == 2
        assert stored(service, cid).status == "collecting"
        assert "600020" not in caplog.text and "Hanuman temple" not in caplog.text


@pytest.mark.anyio
@pytest.mark.parametrize("reply", ["Haan thik hai", "हाँ ठीक है"])
async def test_live_schedule_confirmation(service, reply):
    cid, _ = await service.start(1, "N1", "hi")
    await service.receive(cid, "tomorrow morning")
    await service.receive(cid, reply)
    assert stored(service, cid).status == "resolved"
    service.tms.reattempt.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("reply", ["Haan cancel kar do", "Haan thik hai, wapas kar do"])
async def test_return_confirmation_matches_pending_action(service, reply):
    cid, _ = await service.start(1, "N1", "hi")
    await service.receive(cid, "tomorrow morning")
    await service.receive(cid, reply)
    service.tms.reattempt.assert_not_awaited()
    service.tms.rto.assert_not_awaited()
    assert stored(service, cid).draft == {"action": "rto"}
    await service.receive(cid, reply)
    service.tms.rto.assert_awaited_once()
    assert stored(service, cid).status == "resolved"


@pytest.mark.anyio
async def test_discount_fallback_proposes_return(service):
    cid, _ = await service.start(1, "N1", "en")
    await service.receive(cid, "200 rupay discount do tabhi lunga warna wapas le jao")
    reply = await service.receive(cid, "Nhi, agar discount nhi toh cancel kardo.")
    assert reply == [localized(REPLIES["confirm_rto"], stored(service, cid).language)]
    service.tms.rto.assert_not_awaited()
    await service.receive(cid, "haan")
    service.tms.rto.assert_awaited_once()


@pytest.mark.anyio
async def test_eval_opt_out_preserves_customer_turn_once(service):
    cid, _ = await service.start(1, "N1", "en")
    text = "Message send band karo"
    await service.receive(cid, text)
    assert await service.receive(cid, "Hello?") == []
    with Session(service.engine) as db:
        assert [(m.role, m.text) for m in db.get(Conversation, cid).messages][1:] == [
            ("customer", text), ("agent", localized(REPLIES["stopped"], "hinglish")), ("customer", "Hello?")]
    service.tms.opt_out.assert_awaited_once()


@pytest.mark.anyio
async def test_regex_edge_cases_do_not_hijack_schedule_or_policy(service, respx_mock):
    from backend.agent import state_machine as rules

    assert not rules.address_clue("Address is fine, deliver tomorrow evening")
    assert not rules.address_clue("Don't change address, just cancel it")
    assert rules.edge_intent("No discount needed, send tomorrow evening") is None
    assert "slot" not in rules.local_schedule("good morning", date(2026, 12, 24))
    assert rules.return_instruction("Haan, cancel it please")
    assert rules.return_instruction("Haan, return the order")

    cid, _ = await service.start(1, "N1", "en", city="Mumbai")
    reply, = await service.receive(cid, "Flat 302, Shanti Apartments, near SBI ATM, Pune 411021")
    assert "Pune, 411021" in reply and "Mumbai" not in reply

    cid2, _ = await service.start(1, "N2", "en", city="Bengaluru")
    reply2, = await service.receive(cid2, "My address is 42 MG Road, near Metro, 560001")
    assert "42 MG Road" in reply2 and "560001" in reply2

    respx_mock.post("https://api.openai.com/v1/chat/completions").respond(
        json=model_reply("reattempt", language="en", day="2026-12-25", slot="evening"))
    cid3, _ = await service.start(1, "N3", "en")
    reply3, = await service.receive(cid3, "No discount needed, address is fine, send tomorrow evening")
    assert "2026-12-25" in reply3

    # Existing non-eval conversation (eval_tms_api_key IS NULL) must reject eval hijack.
    event = NDREvent(awb="A1", ndr_id="N99", reason_code="ADDRESS_ISSUE")
    with pytest.raises(PermissionError):
        await service.start_eval(event, "tenant-key-1")


def test_conversation_unique_constraint_prevents_duplicate_ndr(service):
    from sqlalchemy.exc import IntegrityError

    with Session(service.engine) as db:
        db.add(Conversation(shipment_id=1, ndr_id="DUP1", language="en"))
        db.commit()
        db.add(Conversation(shipment_id=1, ndr_id="DUP1", language="hi"))
        with pytest.raises(IntegrityError):
            db.flush()
