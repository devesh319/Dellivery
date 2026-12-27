from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session

from backend.agent.extractor import Extractor
from backend.api.transcript_session import customer_chat_token
from backend.config import Settings
from backend.main import create_app
from backend.models import Conversation, Message, Shipment, TimelineEvent

OPS = "/api/ops"
CHAT = "/api/chat/conversations"
TMS_URL = "https://tms.example.test"


@pytest.fixture
def client(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'ops.db'}", enable_eval_hooks=False,
                        tms_base_url=TMS_URL, tms_api_key=SecretStr("sandbox-test"),
                        openai_api_key=SecretStr(""))
    with TestClient(create_app(settings)) as client:
        yield client


def add_chat(db, awb, **kwargs):
    shipment = Shipment(awb=awb, brand="Plum", reason_code="CUSTOMER_NOT_REACHABLE")
    chat = Conversation(shipment=shipment, language="ta", ndr_id=f"NDR-{awb}", **kwargs)
    db.add(chat)
    db.flush()
    return chat


def test_takeover_manual_reply_and_handback(client, monkeypatch):
    async def unexpected_extraction(*args):
        pytest.fail("A customer message during takeover reached the extractor")

    monkeypatch.setattr(Extractor, "extract", unexpected_extraction)
    with Session(client.app.state.db_engine) as db:
        chat = add_chat(db, "HANDOFF", status="confirming", draft={"action": "prepaid"})
        chat_id = chat.id
        db.commit()

    ops = f"{OPS}/conversations/{chat_id}"
    client.headers["X-Customer-Chat-Token"] = customer_chat_token("sandbox-test", chat_id)
    customer = f"{CHAT}/{chat_id}"
    assert client.post(f"{ops}/reply", json={"text": "Hello"}).status_code == 409
    assert client.post(f"{ops}/takeover").json() == {"human_takeover": True}
    assert client.post(f"{ops}/takeover", json={"human_takeover": True}).status_code == 200

    paused = client.post(f"{customer}/messages", json={"text": "Can you call me?"}).json()
    assert paused["conversation"]["human_takeover"] is True
    assert paused["conversation"]["status"] == "open"
    assert paused["replies"] == []
    assert [(msg["role"], msg["text"]) for msg in paused["messages"]] == [("customer", "Can you call me?")]

    reply = client.post(f"{ops}/reply", json={"text": "I’m checking with the delivery team."})
    assert reply.status_code == 201
    assert reply.json()["role"] == "ops"
    assert client.get(customer).json()["messages"][-1] == reply.json()
    assert client.post(f"{ops}/takeover", json={"human_takeover": False}).json() == {"human_takeover": False}

    # A deterministic policy reply confirms normal agent routing has resumed.
    resumed = client.post(f"{customer}/messages", json={"text": "Give me a discount"}).json()
    assert resumed["replies"]
    assert resumed["messages"][-1]["role"] == "agent"
    assert client.post(f"{ops}/reply", json={"text": "Hello"}).status_code == 409

    detail = client.get(f"{OPS}/shipments/HANDOFF").json()
    events = detail["timeline_events"]
    takeover_events = [event for event in events if event["event_type"] == "HUMAN_TAKEOVER"]
    assert [event["human_takeover"] for event in takeover_events] == [True, False]
    assert [(event["created_at"], event["id"]) for event in events] == sorted(
        (event["created_at"], event["id"]) for event in events)
    assert [msg["role"] for msg in detail["messages"]] == ["customer", "ops", "customer", "agent"]


def test_manual_reply_masks_pii_in_shared_transcripts(client):
    with Session(client.app.state.db_engine) as db:
        chat = add_chat(db, "MASKED-OPS", human_takeover=True)
        chat.private_values = ["Dev Example", "Lotus Residency"]
        cid = chat.id
        db.commit()

    reply = client.post(f"{OPS}/conversations/{cid}/reply", json={
        "text": "Dev Example, call 9876 543 210 about Lotus Residency.",
    })
    assert reply.status_code == 201
    safe = "[REDACTED], call [REDACTED] about [REDACTED]."
    assert reply.json()["text"] == safe
    assert client.get(f"{OPS}/shipments/MASKED-OPS").json()["messages"][-1]["text"] == safe
    assert client.get(f"{CHAT}/{cid}").json()["messages"][-1]["text"] == safe


@respx.mock
def test_stop_still_applies_during_takeover(client):
    with Session(client.app.state.db_engine) as db:
        chat = add_chat(db, "SUPPRESSED", human_takeover=True)
        chat_id = chat.id
        db.commit()

    stop = respx.post(f"{TMS_URL}/v1/shipments/SUPPRESSED/opt-out").mock(return_value=httpx.Response(200))
    client.headers["X-Customer-Chat-Token"] = customer_chat_token("sandbox-test", chat_id)
    customer = f"{CHAT}/{chat_id}/messages"
    stopped = client.post(customer, json={"text": "STOP"}).json()
    assert stopped["conversation"]["status"] == "opted_out"
    assert stopped["messaging_closed"]
    assert len(stopped["replies"]) == 1
    assert client.post(customer, json={"text": "STOP"}).json()["replies"] == []
    hello = client.post(customer, json={"text": "Hello?"}).json()
    assert hello["replies"] == []
    assert hello["conversation"]["status"] == "opted_out"
    transcript = client.get(f"{CHAT}/{chat_id}").json()["messages"]
    assert (transcript[-1]["role"], transcript[-1]["text"]) == ("customer", "Hello?")
    assert stop.call_count == 1
    assert stop.calls.last.request.headers["Idempotency-Key"]
    assert client.post(f"{OPS}/conversations/{chat_id}/reply", json={"text": "Hello"}).status_code == 409


def test_shipment_filters_use_latest_conversation_and_detail_has_history(client):
    now = datetime(2026, 12, 20, tzinfo=UTC)
    with Session(client.app.state.db_engine) as db:
        old = add_chat(db, "FILTER", created_at=now, eval_tms_api_key="private-test-key",
                       draft={"line1": "private address"})
        latest = Conversation(shipment=old.shipment, language="hi", created_at=now)
        db.add(latest)
        old.messages.append(Message(role="agent", text="First attempt", created_at=now))
        latest.messages.append(Message(role="agent", text="Latest attempt", created_at=now))
        db.add(Shipment(awb="NO-CHAT", reason_code="OTHER", status="closed"))
        db.commit()
        latest_id = latest.id

    response = client.get(f"{OPS}/shipments", params={
        "status": "open", "brand": "Plum", "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hi",
    })
    assert response.status_code == 200
    shipment, = response.json()
    assert shipment["awb"] == "FILTER"
    assert shipment["latest_conversation"]["id"] == latest_id
    assert shipment["latest_conversation"]["human_takeover"] is False
    assert client.get(f"{OPS}/shipments", params={"language": "ta"}).json() == []

    detail = client.get(f"{OPS}/shipments/FILTER")
    assert detail.headers["Cache-Control"] == "no-store"
    assert [msg["text"] for msg in detail.json()["messages"]] == ["First attempt", "Latest attempt"]
    assert "private-test-key" not in detail.text
    assert "private address" not in detail.text
    assert client.get(f"{OPS}/shipments/NO-CHAT").json()["latest_conversation"] is None
    assert client.get(f"{OPS}/shipments/MISSING").status_code == 404
    assert client.get(f"{CHAT}/999").status_code == 404


def test_metrics_count_distinct_shipments_and_use_all_model_costs(client):
    response = client.get(f"{OPS}/metrics")
    assert response.json() == {
        "contacted": 0, "resolved": 0, "rescued_count": 0, "rescued_pct": 0,
        "median_time_to_resolve_mins": None, "cost_per_rescued_inr": None,
    }
    now = datetime(2026, 12, 20, tzinfo=UTC)
    with Session(client.app.state.db_engine) as db:
        for awb, action, minutes, cost in [
            ("RESCUE", "reattempt", 5, "1.75"),
            ("RETURN", "rto", 15, "0.75"),
            ("OPEN", None, 0, "0.50"),
        ]:
            chat = add_chat(db, awb, status="resolved" if action else "open", estimated_cost_inr=Decimal(cost))
            chat.messages.extend([Message(role="agent", text="Hi", created_at=now),
                                  Message(role="agent", text="Follow-up", created_at=now + timedelta(minutes=2))])
            if action:
                ended = now + timedelta(minutes=minutes)
                for event in (f"write:{action}:success", "state:writing->resolved"):
                    db.add(TimelineEvent(shipment_id=chat.shipment_id, conversation_id=chat.id,
                                         event_type=event, created_at=ended))
            if awb == "RESCUE":
                duplicate = Conversation(shipment=chat.shipment, status="resolved", language="en")
                db.add(duplicate)
                db.flush()
                db.add(TimelineEvent(shipment_id=chat.shipment_id, conversation_id=duplicate.id,
                                     event_type="write:prepaid:success", created_at=now + timedelta(days=1)))
        db.commit()

    metrics = client.get(f"{OPS}/metrics").json()
    assert metrics == {
        "contacted": 3, "resolved": 2, "rescued_count": 1, "rescued_pct": pytest.approx(100 / 3),
        "median_time_to_resolve_mins": 10, "cost_per_rescued_inr": 3,
    }


def test_takeover_masks_pii_in_ops_transcript(client):
    with Session(client.app.state.db_engine) as db:
        chat = add_chat(db, "MASKED-TAKEOVER", human_takeover=True)
        chat_id = chat.id
        db.commit()

    client.headers["X-Customer-Chat-Token"] = customer_chat_token("sandbox-test", chat_id)
    raw = "Call me on 9876543210, my email is priya@example.com"
    client.post(f"{CHAT}/{chat_id}/messages", json={"text": raw})
    ops_detail = client.get(f"{OPS}/shipments/MASKED-TAKEOVER").text
    assert "9876543210" not in ops_detail
    assert "priya@example.com" not in ops_detail
    assert "[REDACTED]" in ops_detail


def test_remind_endpoint_and_conversation_status_filter(client):
    with Session(client.app.state.db_engine) as db:
        chat = add_chat(db, "REMIND-ME", status="open")
        chat_id = chat.id
        db.commit()

    assert len(client.get(f"{OPS}/shipments", params={"conversation_status": "open"}).json()) == 1
    assert client.get(f"{OPS}/shipments", params={"conversation_status": "ops"}).json() == []

    first = client.post(f"{OPS}/conversations/{chat_id}/remind")
    assert first.status_code == 200
    assert first.json()["sent"] is True
    assert first.json()["reminder_sent"] is True
    assert first.json()["status"] == "open"

    second = client.post(f"{OPS}/conversations/{chat_id}/remind")
    assert second.status_code == 200
    assert second.json()["sent"] is False
    assert second.json()["status"] == "ops"

    third = client.post(f"{OPS}/conversations/{chat_id}/remind")
    assert third.status_code == 200
    assert third.json()["sent"] is False
    assert third.json()["status"] == "ops"

    assert len(client.get(f"{OPS}/shipments", params={"conversation_status": "ops"}).json()) == 1
    assert client.post(f"{OPS}/conversations/999/remind").status_code == 404


def test_ops_controls_are_open_and_private_chat_link_is_scoped(client):
    with Session(client.app.state.db_engine) as db:
        chat = add_chat(db, "PRIVATE")
        cid = chat.id
        other = add_chat(db, "OTHER").id
        db.commit()
    detail = "/api/ops/shipments/PRIVATE"
    link = client.get(detail).json()["customer_chat_url"]
    assert link is not None and "#access=" in link
    assert client.post(f"{OPS}/conversations/{cid}/takeover", json={"human_takeover": True}).status_code == 200
    assert client.post(f"{OPS}/conversations/{cid}/takeover", json={"human_takeover": False}).status_code == 200
    assert client.post(f"{CHAT}/{cid}/messages", json={"text": "hello"}).status_code == 403
    token = {"X-Customer-Chat-Token": link.split("#access=")[1]}
    assert client.post(f"{CHAT}/{other}/messages", headers=token, json={"text": "hello"}).status_code == 403
    assert client.post(f"{CHAT}/{cid}/messages", headers=token, json={"text": "tomorrow morning"}).status_code == 200


def test_shipments_supports_pagination_and_safe_awb_search(client):
    with Session(client.app.state.db_engine) as db:
        for awb in ("DLV-100", "DLV-200", "DLV_300", "OTHER-999"):
            add_chat(db, awb)
        db.commit()

    page1 = client.get(f"{OPS}/shipments", params={"limit": 2, "offset": 0}).json()
    page2 = client.get(f"{OPS}/shipments", params={"limit": 2, "offset": 2}).json()
    assert len(page1) == 2 and len(page2) == 2
    assert {row["awb"] for row in page1 + page2} == {"DLV-100", "DLV-200", "DLV_300", "OTHER-999"}
    assert [row["awb"] for row in client.get(f"{OPS}/shipments", params={"q": "dlv-"}).json()] == [
        "DLV-200", "DLV-100",
    ]
    assert [row["awb"] for row in client.get(f"{OPS}/shipments", params={"q": "_300"}).json()] == ["DLV_300"]
    assert client.get(f"{OPS}/shipments", params={"q": "%"}).json() == []
