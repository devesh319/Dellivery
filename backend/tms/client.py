"""Async client for the pilot's legacy TMS sandbox."""

import logging
import random
import re
from asyncio import sleep, to_thread
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from threading import Lock
from time import monotonic
from typing import AsyncIterator, Literal, Self
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from pydantic import AliasChoices, BaseModel, Field, StrictBool
from sqlalchemy import Engine

from backend.config import Settings
from backend.db import shipment_upsert
from backend.safety.pii import redact_tms_request_log

NDRStatus = Literal["open", "closed"]
Slot = Literal["morning", "afternoon", "evening"]


class NDRCustomer(BaseModel):
    preferred_language: str | None = None
    name: str | None = Field(default=None, repr=False)


class NDRAddress(BaseModel):
    city: str | None = None
    line1: str | None = Field(default=None, repr=False)
    pincode: str | int | None = Field(default=None, repr=False)


class NDREvent(BaseModel):
    awb: str = Field(min_length=1)
    brand: str | None = None
    reason_code: str = Field(min_length=1)
    status: NDRStatus | None = None
    ndr_id: str | None = Field(default=None, validation_alias=AliasChoices("ndr_id", "id"))
    attempted_at: datetime | None = None
    language: str | None = None
    city: str | None = None
    customer: NDRCustomer | None = None
    address: NDRAddress | None = None


class NDRPage(BaseModel):
    # Live sandbox returns "data"; keep "events"/"items" aliases for backward compatibility with tests.
    events: list[NDREvent] = Field(validation_alias=AliasChoices("data", "events", "items"))
    next_page: int | None = Field(gt=0)


class _Serviceability(BaseModel):
    serviceable: StrictBool


@dataclass
class _Window:
    starts: deque[float] = field(default_factory=deque)
    retry_at: float = 0.0


class RateLimiter:
    """Share a rolling 60-second window and Retry-After deadline per tenant."""

    def __init__(self) -> None:
        self._windows: dict[str, _Window] = {}
        self._lock = Lock()

    async def acquire(self, key: str) -> None:
        while True:
            with self._lock:
                now = monotonic()
                window = self._windows.setdefault(key, _Window())
                while window.starts and window.starts[0] <= now - 60:
                    window.starts.popleft()
                ready_at = window.retry_at
                if len(window.starts) >= 29:
                    ready_at = max(ready_at, window.starts[0] + 60)
                if ready_at <= now:
                    window.starts.append(now)
                    return
            await sleep(ready_at - now)

    def defer(self, key: str, seconds: float) -> None:
        with self._lock:
            window = self._windows[key]
            window.retry_at = max(window.retry_at, monotonic() + seconds)


_process_limiter = RateLimiter()


def _retry_after(value: str | None) -> float:
    if value is None:
        return 0
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        deadline = parsedate_to_datetime(value)
        return max(0, (deadline - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return 0


def _upsert_page(engine: Engine, events: list[NDREvent], status: NDRStatus) -> None:
    if not events:
        return
    # Executemany preserves feed order even when a page repeats an AWB.
    rows = [
        {"awb": event.awb, "brand": event.brand, "reason_code": event.reason_code,
         "status": event.status or status}
        for event in events
    ]
    with engine.begin() as connection:
        connection.execute(shipment_upsert(engine.dialect.name), rows)


class TMSClient:
    def __init__(self, settings: Settings | None = None, *, limiter: RateLimiter | None = None):
        settings = settings or Settings()
        self._key = settings.tms_api_key.get_secret_value()
        if not settings.tms_base_url or not self._key:
            raise ValueError("TMS_BASE_URL and TMS_API_KEY are required")
        self._limiter = limiter or _process_limiter
        logging.getLogger("httpx").addFilter(redact_tms_request_log)
        self._http = httpx.AsyncClient(
            base_url=settings.tms_base_url,
            headers={"Authorization": f"Bearer {self._key}"},
            timeout=10.0,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        await self._http.aclose()

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        for attempt in range(4):
            await self._limiter.acquire(self._key)
            try:
                response = await self._http.request(method, path, **kwargs)
            except (httpx.TimeoutException, httpx.ReadError, httpx.RemoteProtocolError, httpx.ConnectError):
                # The server may already have committed a write before disconnecting.
                if attempt == 3:
                    raise
            else:
                if response.status_code != 429 and not 500 <= response.status_code < 600:
                    response.raise_for_status()
                    return response
                if retry_after := _retry_after(response.headers.get("Retry-After")):
                    self._limiter.defer(self._key, retry_after)
                if attempt == 3:
                    response.raise_for_status()
            base_delay = 0.5 * 2**attempt
            await sleep(base_delay + random.uniform(0, base_delay / 2))
        raise AssertionError("retry loop exhausted without a response")

    async def get_shipment(self, awb: str) -> dict:
        response = await self._request("GET", f"/v1/shipments/{quote(awb, safe='')}")
        return response.json()

    async def ndr_pages(
        self, *, status: NDRStatus = "open", awb: str | None = None
    ) -> AsyncIterator[list[NDREvent]]:
        page = 1
        while True:
            params = {"status": status, "page": str(page), "per_page": "50"}
            if awb is not None:
                params["awb"] = awb
            response = await self._request("GET", "/v1/ndr", params=params)
            result = NDRPage.model_validate(response.json())
            if result.next_page is not None and result.next_page <= page:
                raise ValueError("TMS next_page must advance")
            yield result.events
            if result.next_page is None:
                return
            page = result.next_page

    async def poll_ndr(self, engine: Engine, *, status: NDRStatus = "open") -> int:
        """Poll once. Commit each page atomically and return the number of events read."""
        count = 0
        async for events in self.ndr_pages(status=status):
            await to_thread(_upsert_page, engine, events, status)
            count += len(events)
        return count

    async def is_serviceable(self, pincode: str) -> bool:
        return await self.check_pincode(pincode)

    async def check_pincode(self, pincode: str) -> bool:
        if not re.fullmatch(r"[0-9]{6}", pincode):
            raise ValueError("Pincode must contain six digits")
        response = await self._request("GET", f"/v1/pincodes/{pincode}")
        return _Serviceability.model_validate(response.json()).serviceable

    async def _write(self, awb: str, ndr_id: str, action: str, payload: dict) -> httpx.Response:
        if not ndr_id.strip():
            raise ValueError("A write requires an NDR ID")
        return await self._request(
            "POST",
            f"/v1/shipments/{quote(awb, safe='')}/{action}",
            headers={"Idempotency-Key": f"{ndr_id}:{action}"},
            json=payload,
        )

    async def reattempt(
        self, awb: str, ndr_id: str, *, date: date, slot: Slot, note: str
    ) -> httpx.Response:
        today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        if not 0 <= (date - today).days <= 3 or date.weekday() == 6:
            raise ValueError("Re-attempt must be today to 3 days ahead in IST, excluding Sundays")
        if slot not in ("morning", "afternoon", "evening"):
            raise ValueError("Invalid re-attempt slot")
        return await self._write(
            awb, ndr_id, "reattempt", {"date": date.isoformat(), "slot": slot, "note": note}
        )

    async def update_address(
        self, awb: str, ndr_id: str, *, line1: str, landmark: str, city: str, pincode: str
    ) -> httpx.Response:
        if not all(value.strip() for value in (line1, landmark, city)):
            raise ValueError("Address line, landmark, and city are required")
        if not await self.is_serviceable(pincode):
            raise ValueError("Pincode is outside the service area")
        return await self._write(
            awb, ndr_id, "address",
            {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode},
        )

    async def prepaid(self, awb: str, ndr_id: str) -> httpx.Response:
        return await self._write(awb, ndr_id, "payment-mode", {"mode": "prepaid"})

    async def rto(self, awb: str, ndr_id: str, *, reason: str) -> httpx.Response:
        return await self._write(awb, ndr_id, "rto", {"reason": reason})

    async def opt_out(self, awb: str, ndr_id: str) -> httpx.Response:
        return await self._write(awb, ndr_id, "opt-out", {})
