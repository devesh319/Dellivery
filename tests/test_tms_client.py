import asyncio
import json
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import Settings
from backend.db import create_database_engine
from backend.models import Base, Shipment
from backend.tms import client as tms

pytestmark = pytest.mark.anyio
BASE_URL = "https://tms.test"
SHIPMENT = f"{BASE_URL}/v1/shipments/A1"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def settings():
    return Settings(tms_base_url=BASE_URL, tms_api_key=SecretStr(uuid4().hex))


@pytest.fixture
async def client(settings):
    async with tms.TMSClient(settings) as client:
        yield client


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 0.0

        async def sleep(self, delay):
            self.now += delay

    clock = Clock()
    monkeypatch.setattr(tms, "monotonic", lambda: clock.now)
    monkeypatch.setattr(tms, "sleep", clock.sleep)
    return clock


async def test_transient_errors_back_off_and_honor_retry_after(client, clock, respx_mock):
    times = []
    responses = iter([
        httpx.Response(500),
        httpx.Response(503),
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json={"status": "open", "timeline": []}),
    ])

    def respond(request):
        times.append(clock.now)
        return next(responses)

    respx_mock.get(SHIPMENT).mock(side_effect=respond)
    assert await client.get_shipment("A1") == {"status": "open", "timeline": []}
    assert 0.5 <= times[1] - times[0] <= 0.75
    assert 1 <= times[2] - times[1] <= 1.5
    assert times[3] - times[2] == pytest.approx(7)


@pytest.mark.parametrize(("status", "attempts"), [(503, 4), (429, 4), (403, 1)])
async def test_http_failures_propagate(client, clock, respx_mock, status, attempts):
    route = respx_mock.get(SHIPMENT).respond(status)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        await client.get_shipment("A1")
    assert caught.value.response.status_code == status
    assert route.call_count == attempts


async def test_concurrent_clients_and_retries_share_only_their_keys_quota(
    client, settings, respx_mock, monkeypatch
):
    now = 0.0
    waiting, resume = asyncio.Event(), asyncio.Event()

    async def sleep(delay):
        nonlocal now
        if delay < 1:  # Backoff after the first failed GET.
            now += delay
            return
        assert delay == pytest.approx(60 - now)
        waiting.set()
        await resume.wait()

    monkeypatch.setattr(tms, "monotonic", lambda: now)
    monkeypatch.setattr(tms, "sleep", sleep)
    route = respx_mock.get(SHIPMENT).mock(
        side_effect=[httpx.Response(500)] + [httpx.Response(200, json={}) for _ in range(30)]
    )
    async with tms.TMSClient(settings) as same_tenant:
        await client.get_shipment("A1")
        await asyncio.gather(*(same_tenant.get_shipment("A1") for _ in range(27)))
        pending = asyncio.create_task(client.get_shipment("A1"))
        try:
            await asyncio.wait_for(waiting.wait(), timeout=2)
            assert route.call_count == 29
            other = settings.model_copy(update={"tms_api_key": SecretStr(uuid4().hex)})
            async with tms.TMSClient(other) as other_tenant:
                await other_tenant.get_shipment("A1")
            assert route.call_count == 30
        finally:
            now = 60
            resume.set()
            await pending
        assert route.call_count == 31


@pytest.mark.parametrize("dropped", [httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.ConnectError])
async def test_write_committed_before_response_was_lost(client, settings, respx_mock, clock, dropped):
    bookings = {}
    attempts = []

    def book(request):
        key = request.headers["Idempotency-Key"]
        assert request.headers["Authorization"] == f"Bearer {settings.tms_api_key.get_secret_value()}"
        attempts.append((key, request.content))
        if key not in bookings:
            bookings[key] = len(bookings) + 1
            raise dropped("response lost", request=request)
        return httpx.Response(200, json={"booking": bookings[key]})

    respx_mock.post(f"{SHIPMENT}/reattempt").mock(side_effect=book)
    day = datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=1)
    if day.weekday() == 6:
        day += timedelta(days=1)
    result = await client.reattempt("A1", "N2", date=day, slot="evening", note="After 5")
    assert result.json() == {"booking": 1}
    assert bookings == {"N2:reattempt": 1}
    first, retry = attempts
    assert first == retry
    assert json.loads(first[1]) == {"date": day.isoformat(), "slot": "evening", "note": "After 5"}


async def test_write_contracts_and_address_preflight(client, settings, respx_mock):
    address = {"line1": "Flat 1", "landmark": "Park", "city": "Chennai", "pincode": "600001"}
    lookup = respx_mock.get(f"{BASE_URL}/v1/pincodes/600001").respond(200, json={"serviceable": True})
    expected = [
        ("address", address), ("payment-mode", {"mode": "prepaid"}),
        ("rto", {"reason": "declined"}), ("opt-out", {}),
    ]
    for path, _ in expected:
        respx_mock.post(f"{SHIPMENT}/{path}").respond(204)

    await client.update_address("A1", "N2", **address)
    await client.prepaid("A1", "N2")
    await client.rto("A1", "N2", reason="declined")
    await client.opt_out("A1", "N2")

    assert respx_mock.calls[0] == lookup.calls[0]
    for call, (path, payload) in zip(respx_mock.calls[1:], expected, strict=True):
        assert str(call.request.url) == f"{SHIPMENT}/{path}"
        assert call.request.headers["Authorization"] == f"Bearer {settings.tms_api_key.get_secret_value()}"
        assert call.request.headers["Idempotency-Key"] == f"N2:{path}"
        assert json.loads(call.request.content) == payload


@pytest.mark.parametrize("result", [{"serviceable": False}, {}, {"serviceable": "false"}])
async def test_address_fails_closed(client, respx_mock, result):
    lookup = respx_mock.get(f"{BASE_URL}/v1/pincodes/600001").respond(200, json=result)
    with pytest.raises((ValueError, ValidationError)):
        await client.update_address("A1", "N2", line1="2", landmark="Park", city="Chennai", pincode="600001")
    assert list(respx_mock.calls) == list(lookup.calls)


async def test_invalid_pincode_never_contacts_tms(client, respx_mock):
    with pytest.raises(ValueError, match="six digits"):
        await client.update_address("A1", "N2", line1="2", landmark="Park", city="Chennai", pincode="60001")
    assert not respx_mock.calls


async def test_poll_upserts_each_page_and_preserves_shipment_identity(client, respx_mock):
    events = [{"awb": f"A{i}", "reason_code": "absent"} for i in range(50)]
    feed = respx_mock.get(f"{BASE_URL}/v1/ndr")
    feed.mock(side_effect=[
        httpx.Response(200, json={"events": events, "next_page": 3}),
        httpx.Response(200, json={"events": [{"awb": "B", "reason_code": "refused"}], "next_page": None}),
        httpx.Response(200, json={"events": [{"awb": "A0", "reason_code": "resolved"}], "next_page": None}),
    ])
    engine = create_database_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        assert await client.poll_ndr(engine) == 51
        with Session(engine) as session:
            original_id = session.scalar(select(Shipment.id).where(Shipment.awb == "A0"))
        assert await client.poll_ndr(engine, status="closed") == 1
        with Session(engine) as session:
            shipments = {s.awb: s for s in session.scalars(select(Shipment))}
            assert len(shipments) == 51
            assert shipments["B"].status == "open"
            updated = shipments["A0"]
            assert (updated.id, updated.reason_code, updated.status) == (original_id, "resolved", "closed")
    finally:
        engine.dispose()
    assert [dict(call.request.url.params) for call in feed.calls] == [
        {"status": "open", "page": "1", "per_page": "50"},
        {"status": "open", "page": "3", "per_page": "50"},
        {"status": "closed", "page": "1", "per_page": "50"},
    ]
