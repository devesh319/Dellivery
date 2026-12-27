from contextlib import AsyncExitStack
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, ConfigDict, SecretStr, StringConstraints, model_validator
from sqlalchemy import select

from backend.agent.orchestrator import CONTACT_SUPPRESSED, Orchestrator, PendingTMSWrite, TMSUnavailable
from backend.api.transcript_session import transcript_owner, valid_customer_chat_token
from backend.config import Settings
from backend.db import read_session
from backend.models import Conversation
from backend.safety.pii import mask_pii
from backend.tms.client import TMSClient


class PrivateRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                response = await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "Invalid request") from None
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


router = APIRouter(prefix="/api/chat", route_class=PrivateRoute)

Timestamp = Annotated[datetime, AfterValidator(
    lambda value: value if value.tzinfo else value.replace(tzinfo=UTC)
)]


class MessageRequest(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class ChatMessage(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: int
    role: str
    text: str
    created_at: Timestamp

    @model_validator(mode="after")
    def mask_legacy_ops_text(self):
        if self.role == "ops":
            self.text = mask_pii(self.text)
        return self


class ConversationState(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    language: str
    human_takeover: bool
    reminder_sent: bool = False
    automatic_outreach: bool = False
    attempted_at: Timestamp | None = None
    created_at: Timestamp


class ChatTranscript(BaseModel):
    conversation: ConversationState
    awb: str
    can_send: bool
    messaging_closed: bool
    messages: list[ChatMessage]


class ChatTurn(ChatTranscript):
    replies: list[str]


async def _transcript(request: Request, conversation_id: int, owner: str | None, response: Response) -> ChatTranscript:
    async with read_session(request.app.state.db_engine) as db:
        chat = db.get(Conversation, conversation_id)
        if chat is None:
            raise HTTPException(404, "Conversation not found")
        suppressed = db.scalar(select(Conversation.id).where(
            Conversation.shipment_id == chat.shipment_id,
            Conversation.status.in_(CONTACT_SUPPRESSED),
        ).limit(1))
        key = chat.eval_tms_api_key or request.app.state.settings.tms_api_key.get_secret_value()
        customer_link = (not chat.eval_tms_api_key or request.app.state.settings.enable_eval_hooks) and (
            valid_customer_chat_token(request, response, key, chat.id))
        messages = []
        for row in chat.messages:
            message = ChatMessage.model_validate(row)
            if row.customer_text is not None and (customer_link or (owner and row.transcript_owner == owner)):
                message.text = row.customer_text
            messages.append(message)
        return ChatTranscript(can_send=customer_link, conversation=chat, awb=chat.shipment.awb, messages=messages,
                              messaging_closed=suppressed is not None or chat.status in {"resolved", "abuse_closed"})


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: int, request: Request, response: Response) -> ChatTranscript:
    return await _transcript(request, conversation_id, transcript_owner(request), response)


async def conversation_tms_settings(engine, settings: Settings, conversation_id: int) -> Settings:
    async with read_session(engine) as db:
        chat = db.get(Conversation, conversation_id)
        if chat is None:
            raise HTTPException(404, "Conversation not found")
        if chat.eval_tms_api_key:
            # Never send an eval shipment's writes under the deployment's tenant.
            key = chat.eval_tms_api_key if settings.enable_eval_hooks else ""
            settings = settings.model_copy(update={"tms_api_key": SecretStr(key)})
    return settings


@router.post("/conversations/{conversation_id}/messages")
async def post_message(conversation_id: int, body: MessageRequest, request: Request,
                       response: Response) -> ChatTurn:
    owner = transcript_owner(request, response)
    engine = request.app.state.db_engine
    settings = await conversation_tms_settings(engine, request.app.state.settings, conversation_id)

    if not valid_customer_chat_token(request, response, settings.tms_api_key.get_secret_value(), conversation_id):
        raise HTTPException(403, "Open your private customer chat link to send a message")
    try:
        async with AsyncExitStack() as stack:
            tms = None
            if settings.tms_base_url and settings.tms_api_key.get_secret_value():
                tms = await stack.enter_async_context(TMSClient(settings))
            replies = await Orchestrator(engine, tms, settings=settings, transcript_owner=owner).receive(
                conversation_id, body.text, capture_handoff=True)
    except LookupError:
        raise HTTPException(404, "Conversation not found") from None
    except TMSUnavailable:
        raise HTTPException(503, "TMS connection unavailable") from None
    except PendingTMSWrite:
        raise HTTPException(502, "TMS write pending retry") from None
    transcript = await _transcript(request, conversation_id, owner, response)
    return ChatTurn(**transcript.model_dump(), replies=replies)
