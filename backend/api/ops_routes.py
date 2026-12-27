from decimal import Decimal
from statistics import median

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from backend.agent.orchestrator import Orchestrator, PendingTMSWrite
from backend.api.chat_routes import (
    ChatMessage, ConversationState, MessageRequest, PrivateRoute, Timestamp, conversation_tms_settings,
)
from backend.api.transcript_session import customer_chat_token
from backend.db import read_session
from backend.models import Conversation, Message, Shipment, TimelineEvent
from backend.tms.client import TMSClient

router = APIRouter(prefix="/api/ops", route_class=PrivateRoute)


class ShipmentSummary(BaseModel):
    id: int
    awb: str
    brand: str | None
    reason_code: str
    status: str
    created_at: Timestamp
    latest_conversation: ConversationState | None


class EventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: int | None
    event_type: str
    created_at: Timestamp
    human_takeover: bool | None
    tms_http_status: int | None


class ShipmentDetail(ShipmentSummary):
    customer_chat_url: str | None
    conversations: list[ConversationState]
    messages: list[ChatMessage]
    timeline_events: list[EventView]


class Metrics(BaseModel):
    contacted: int
    resolved: int
    rescued_count: int
    rescued_pct: float
    median_time_to_resolve_mins: float | None
    cost_per_rescued_inr: float | None


class TakeoverRequest(BaseModel):
    human_takeover: bool | None = None


class TakeoverState(BaseModel):
    human_takeover: bool


class ReminderResult(BaseModel):
    sent: bool
    messages: list[str]
    status: str
    reminder_sent: bool


def _summary(shipment: Shipment, chat: Conversation | None) -> ShipmentSummary:
    return ShipmentSummary(id=shipment.id, awb=shipment.awb, brand=shipment.brand,
                           reason_code=shipment.reason_code, status=shipment.status,
                           created_at=shipment.created_at, latest_conversation=chat)


@router.get("/metrics")
async def get_metrics(request: Request) -> Metrics:
    async with read_session(request.app.state.db_engine) as db:
        sent = select(Conversation.shipment_id.label("shipment_id"), Message.created_at.label("sent_at")).join(
            Message, Message.conversation_id == Conversation.id).where(Message.role.in_(("agent", "ops")))
        outreach = select(TimelineEvent.shipment_id, TimelineEvent.created_at).where(
            TimelineEvent.event_type.in_(("OUTREACH_SENT", "reply:opener")))
        contact = sent.union_all(outreach).subquery()
        first_contact = dict(db.execute(select(contact.c.shipment_id, func.min(contact.c.sent_at))
                                        .group_by(contact.c.shipment_id)).all())

        resolution = TimelineEvent.event_type.like("state:%->resolved")
        first_resolution = dict(db.execute(select(TimelineEvent.shipment_id, func.min(TimelineEvent.created_at))
                                           .where(resolution).group_by(TimelineEvent.shipment_id)).all())
        # Older imports may carry the resolved state without its transition timestamp.
        resolved = set(first_resolution) | set(db.scalars(
            select(Conversation.shipment_id).where(Conversation.status == "resolved").distinct()))
        rescues = db.scalar(select(func.count(func.distinct(TimelineEvent.shipment_id))).where(
            TimelineEvent.event_type.in_(("write:reattempt:success", "write:address:success", "write:prepaid:success"))))
        cost = db.scalar(select(func.sum(Conversation.estimated_cost_inr))) or Decimal(0)

    durations = [(ended - first_contact[shipment_id]).total_seconds() / 60
                 for shipment_id, ended in first_resolution.items()
                 if shipment_id in first_contact and ended >= first_contact[shipment_id]]
    return Metrics(contacted=len(first_contact), resolved=len(resolved), rescued_count=rescues,
                   rescued_pct=100 * rescues / len(first_contact) if first_contact else 0,
                   median_time_to_resolve_mins=median(durations) if durations else None,
                   cost_per_rescued_inr=float(cost / rescues) if rescues else None)


@router.get("/shipments")
async def list_shipments(request: Request, status: str | None = None, brand: str | None = None,
                         reason_code: str | None = None, language: str | None = None,
                         conversation_status: str | None = None,
                         q: str | None = Query(default=None, max_length=64),
                         limit: int | None = Query(default=None, ge=1, le=500),
                         offset: int = Query(default=0, ge=0)) -> list[ShipmentSummary]:
    latest_id = select(Conversation.id).where(Conversation.shipment_id == Shipment.id).order_by(
        Conversation.created_at.desc(), Conversation.id.desc()).limit(1).correlate(Shipment).scalar_subquery()
    query = select(Shipment, Conversation).outerjoin(Conversation, Conversation.id == latest_id)
    for column, value in ((Shipment.status, status), (Shipment.brand, brand),
                          (Shipment.reason_code, reason_code), (Conversation.language, language),
                          (Conversation.status, conversation_status)):
        if value is not None:
            query = query.where(column == value)
    if q and (needle := q.strip()):
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(Shipment.awb.ilike(f"%{escaped}%", escape="\\"))
    query = query.order_by(Shipment.created_at.desc(), Shipment.id.desc()).offset(offset)
    if limit is not None:
        query = query.limit(limit)

    async with read_session(request.app.state.db_engine) as db:
        rows = db.execute(query)
        return [_summary(shipment, chat) for shipment, chat in rows]


@router.get("/shipments/{awb}")
async def get_shipment(awb: str, request: Request) -> ShipmentDetail:
    async with read_session(request.app.state.db_engine) as db:
        shipment = db.scalar(select(Shipment).where(Shipment.awb == awb))
        if shipment is None:
            raise HTTPException(404, "Shipment not found")
        chats = list(db.scalars(select(Conversation).where(Conversation.shipment_id == shipment.id).order_by(
            Conversation.created_at, Conversation.id)))
        messages = list(db.scalars(select(Message).join(Conversation).where(
            Conversation.shipment_id == shipment.id).order_by(Message.created_at, Message.id)))
        events = list(db.scalars(select(TimelineEvent).where(TimelineEvent.shipment_id == shipment.id).order_by(
            TimelineEvent.created_at, TimelineEvent.id)))
        customer_url = None
        if chats:
            latest = chats[-1]
            key = latest.eval_tms_api_key or request.app.state.settings.tms_api_key.get_secret_value()
            if key:
                customer_url = f"/chat/{latest.id}#access={customer_chat_token(key, latest.id)}"
        return ShipmentDetail(customer_chat_url=customer_url, **_summary(shipment, chats[-1] if chats else None).model_dump(),
                              conversations=chats, messages=messages, timeline_events=events)


@router.post("/conversations/{conversation_id}/takeover")
async def takeover(conversation_id: int, request: Request, body: TakeoverRequest | None = None) -> TakeoverState:
    try:
        enabled = await Orchestrator(request.app.state.db_engine, None).set_takeover(
            conversation_id, body.human_takeover if body else None)
    except LookupError:
        raise HTTPException(404, "Conversation not found") from None
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None
    return TakeoverState(human_takeover=enabled)


@router.post("/conversations/{conversation_id}/reply", status_code=201)
async def reply(conversation_id: int, body: MessageRequest, request: Request) -> ChatMessage:
    try:
        message = await Orchestrator(request.app.state.db_engine, None).manual_reply(conversation_id, body.text)
    except LookupError:
        raise HTTPException(404, "Conversation not found") from None
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None
    return ChatMessage.model_validate(message)


@router.post("/conversations/{conversation_id}/remind")
async def remind(conversation_id: int, request: Request) -> ReminderResult:
    engine = request.app.state.db_engine
    try:
        messages = await Orchestrator(engine, None).no_reply(conversation_id)
    except LookupError:
        raise HTTPException(404, "Conversation not found") from None
    async with read_session(engine) as db:
        chat = db.get(Conversation, conversation_id)
        if chat is None:
            raise HTTPException(404, "Conversation not found")
        return ReminderResult(sent=bool(messages), messages=messages,
                              status=chat.status, reminder_sent=chat.reminder_sent)


@router.post("/conversations/{conversation_id}/retry-write", status_code=204)
async def retry_write(conversation_id: int, request: Request) -> None:
    engine = request.app.state.db_engine
    settings = await conversation_tms_settings(engine, request.app.state.settings, conversation_id)
    if not settings.tms_base_url or not settings.tms_api_key.get_secret_value():
        raise HTTPException(503, "TMS connection unavailable")
    try:
        async with TMSClient(settings) as tms:
            await Orchestrator(engine, tms, settings=settings).retry_pending_write(conversation_id)
    except LookupError:
        raise HTTPException(404, "Conversation not found") from None
    except PendingTMSWrite:
        raise HTTPException(502, "TMS write pending retry") from None
