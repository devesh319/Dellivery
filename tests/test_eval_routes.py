import asyncio
import json
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agent.prompts import OPENERS, REPLIES, localized
from backend.config import Settings
from backend.main import create_app
from backend.models import Conversation, EvalSession, Message, Shipment, TimelineEvent
from backend.tms import client as tms

BASE_URL = "https://tms.test"
START = "/api/eval/conversations"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    return Settings(database_url=f"sqlite:///{tmp_path / 'eval.db'}", tms_base_url=BASE_URL,
                    tms_api_key=SecretStr(uuid4().hex))


def mock_feed(respx_mock):
    return respx_mock.get(f"{BASE_URL}/v1/ndr").mock(side_effect=[
        httpx.Response(200, json={"data": [], "next_page": 2}),
        httpx.Response(200, json={"data": [
            {"awb": "OTHER", "reason_code": "COD_NOT_READY"},
            {"awb": "TARGET", "ndr_id": "N1", "reason_code": "ADDRESS_ISSUE",
             "customer": {"preferred_language": "hi"}, "address": {"city": "Pune"}},
        ], "next_page": None}),
    ])


def test_hooks_unavailable_when_flag_is_false(settings, monkeypatch, respx_mock):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "false")
    with TestClient(create_app(Settings(database_url=settings.database_url))) as client:
        assert client.post(START, json={"awb": "A", "tms_api_key": "test"}).status_code == 404
        assert client.post(f"{START}/1/messages", json={"text": "STOP"}).status_code == 404
    assert not respx_mock.calls


def test_start_json_contract_and_persisted_outreach(settings, respx_mock):
    key = uuid4().hex
    feed = mock_feed(respx_mock)
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post(START, json={"awb": "TARGET", "tms_api_key": key})
        assert response.status_code == 200
        chat_id = response.json()["conversation_id"]
        assert isinstance(chat_id, int)
        opener = localized(OPENERS["ADDRESS_ISSUE"], "hi")
        assert response.json() == {"conversation_id": chat_id, "messages": [{"text": opener}]}
        with Session(app.state.db_engine) as db:
            chat = db.scalar(select(Conversation).join(EvalSession).where(EvalSession.handle == chat_id))
            assert (chat.ndr_id, chat.language, chat.city) == ("N1", "hi", "Pune")
            assert db.scalars(select(Shipment.awb)).all() == ["TARGET"]
            assert db.scalars(select(Message.text)).all() == [opener]
            event = db.scalars(select(TimelineEvent).filter_by(event_type="OUTREACH_SENT")).one()
            assert (event.shipment_id, event.conversation_id) == (chat.shipment_id, chat.id)
        assert chat.id != chat_id
        assert client.post(f"{START}/{chat.id}/messages", json={"text": "STOP"}).status_code == 404
        assert client.post(f"{START}/999/messages", json={"text": "STOP"}).status_code == 404
        bad_request = client.post(START, json={"tms_api_key": key})
        assert bad_request.status_code == 422
        assert key not in bad_request.text
    for page, call in enumerate(feed.calls, start=1):
        assert dict(call.request.url.params) == {
            "awb": "TARGET", "status": "open", "page": str(page), "per_page": "50",
        }
        assert call.request.headers["Authorization"] == f"Bearer {key}"


@pytest.mark.anyio
async def test_confirmed_address_write_completes_before_reply(settings, respx_mock):
    key = uuid4().hex
    mock_feed(respx_mock)
    lookup = respx_mock.get(f"{BASE_URL}/v1/pincodes/411021").respond(json={"serviceable": True})
    entered, release = asyncio.Event(), asyncio.Event()

    async def write(request):
        assert lookup.call_count == 2
        assert request.headers["Authorization"] == f"Bearer {key}"
        assert request.headers["Idempotency-Key"] == "N1:address"
        entered.set()
        await release.wait()
        return httpx.Response(204)

    address = respx_mock.post(f"{BASE_URL}/v1/shipments/TARGET/address").mock(side_effect=write)
    app = create_app(settings)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        created = await client.post(START, json={"awb": "TARGET", "tms_api_key": key})
        chat_id = created.json()["conversation_id"]
        url = f"{START}/{chat_id}/messages"
        response = await client.post(url, json={"text": "Flat 2, near Park, pincode 411021"})
        expect = localized(REPLIES["confirm_address"], "hi").format(details="Flat 2, Park, Pune, 411021")
        assert response.json() == {"messages": [{"text": expect}]}
        internal_id = int(created.headers["Customer-Chat-URL"].split("/chat/")[1].split("#")[0])
        history = f"/api/chat/conversations/{internal_id}"
        transcript = (await client.get(history)).json()["messages"]
        assert [m["text"] for m in transcript[-2:]] == ["Flat 2, near Park, pincode 411021", expect]
        assert "Flat 2" not in (await client.get("/api/ops/shipments/TARGET")).text
        client.cookies.clear()
        public = (await client.get(history)).json()["messages"]
        assert public[-2]["text"] == "address [REDACTED]"
        assert "[address]" in public[-1]["text"]
        customer_url = created.headers["Customer-Chat-URL"]
        assert customer_url.startswith(f"http://test/chat/{internal_id}#access=")
        headers = {"X-Customer-Chat-Token": customer_url.split("#access=")[1]}
        private = (await client.get(history, headers=headers)).json()["messages"]
        assert [m["text"] for m in private[-2:]] == ["Flat 2, near Park, pincode 411021", expect]
        assert (await client.get(history)).json()["messages"] == private
        assert not address.called

    # Recreate the app to prove the message route gets the original tenant key from storage.
    app = create_app(settings)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        pending = asyncio.create_task(client.post(url, json={"text": "हाँ, सही है"}))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            assert not pending.done()
        finally:
            release.set()
            response = await pending
        assert response.status_code == 200
        assert response.json() == {"messages": [{"text": localized(REPLIES["done"], "hi")}]}
        assert address.call_count == 1
        with Session(app.state.db_engine) as db:
            assert db.get(Conversation, internal_id).status == "resolved"
            assert db.scalars(select(TimelineEvent).filter_by(
                conversation_id=internal_id, event_type="write:address:success")).one()
        assert (await client.post(url, json={"text": "Yes"})).json() == {"messages": []}


def test_ops_retries_only_the_confirmed_reattempt_after_tms_500(settings, respx_mock, monkeypatch):
    async def skip_backoff(_delay):
        pass

    monkeypatch.setattr(tms, "sleep", skip_backoff)
    mock_feed(respx_mock)
    day = datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=1)
    if day.weekday() == 6:
        day += timedelta(days=1)
    write = respx_mock.post(f"{BASE_URL}/v1/shipments/TARGET/reattempt").mock(side_effect=[
        httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "Private upstream details"}})
        for _ in range(4)
    ] + [httpx.Response(204)])

    with TestClient(create_app(settings)) as client:
        key = uuid4().hex
        created = client.post(START, json={"awb": "TARGET", "tms_api_key": key})
        chat_id = created.json()["conversation_id"]
        url = f"{START}/{chat_id}/messages"
        internal_id = client.get("/api/ops/shipments/TARGET").json()["latest_conversation"]["id"]
        settings.ops_access_key = SecretStr(uuid4().hex)
        client.headers["Authorization"] = f"Bearer {settings.ops_access_key.get_secret_value()}"
        retry_url = f"/api/ops/conversations/{internal_id}/retry-write"
        assert client.post(url, json={"text": f"{day} evening"}).status_code == 200
        assert client.post(retry_url).status_code == 204
        assert not write.called

        failed = client.post(url, json={"text": "yes"})
        assert failed.status_code == 502
        assert failed.json() == {"detail": "TMS write pending retry"}
        assert write.call_count == 4
        history = client.get("/api/ops/shipments/TARGET").json()
        assert history["latest_conversation"]["status"] == "writing"
        event = history["timeline_events"][-1]
        assert (event["event_type"], event["tms_http_status"]) == ("write:reattempt:failed", 500)
        assert "Private upstream details" not in json.dumps(history)

        assert client.post(retry_url).status_code == 204
        assert client.post(retry_url).status_code == 204
        history = client.get("/api/ops/shipments/TARGET").json()
        assert history["latest_conversation"]["status"] == "resolved"
        assert history["messages"][-1]["text"] == localized(REPLIES["done"], "en")
        assert [event["event_type"] for event in history["timeline_events"][-3:]] == [
            "write:reattempt:success", "state:writing->resolved", "reply:done",
        ]

    assert write.call_count == 5
    for call in write.calls:
        assert call.request.headers["Authorization"] == f"Bearer {key}"
        assert call.request.headers["Idempotency-Key"] == "N1:reattempt"
        assert json.loads(call.request.content) == {"date": day.isoformat(), "slot": "evening", "note": ""}



def test_eval_inbound_after_stop(settings, respx_mock):
    mock_feed(respx_mock)
    write = respx_mock.post(f"{BASE_URL}/v1/shipments/TARGET/opt-out").respond(204)
    with TestClient(create_app(settings)) as client:
        created = client.post(START, json={"awb": "TARGET", "tms_api_key": uuid4().hex}).json()
        chat_id = created["conversation_id"]
        url = f"{START}/{chat_id}/messages"
        assert len(client.post(url, json={"text": "मैसेज भेजना बंद करो ?"}).json()["messages"]) == 1
        assert client.post(url, json={"text": "Hello?"}).json() == {"messages": []}
        transcript = client.get("/api/ops/shipments/TARGET").json()["messages"]
        assert [m["role"] for m in transcript] == ["agent", "customer", "agent", "customer"]
        assert transcript[-1]["text"] == "Hello?"
        assert write.call_count == 1
