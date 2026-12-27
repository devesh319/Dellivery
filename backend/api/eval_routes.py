"""Sandbox eval hooks. The application mounts these only when explicitly enabled."""

import logging
import re
import secrets
from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, SecretStr, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.agent.orchestrator import Orchestrator, PendingTMSWrite
from backend.api.transcript_session import customer_chat_token, transcript_owner
from backend.db import write_transaction
from backend.models import Conversation, EvalSession
from backend.tms.client import TMSClient


class EvalRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                # Validation errors can echo the submitted credential or customer text.
                raise HTTPException(422, "Invalid eval request") from None

        return handle


router = APIRouter(prefix="/api/eval", route_class=EvalRoute)


class StartRequest(BaseModel):
    awb: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    tms_api_key: SecretStr = Field(min_length=1)


class EvalMessage(BaseModel):
    text: str = Field(min_length=1)


class Replies(BaseModel):
    messages: list[EvalMessage]


class Started(Replies):
    conversation_id: int


def redact_eval_access_log(record: logging.LogRecord) -> bool:
    # Uvicorn's access logger receives (client, method, path, HTTP version, status).
    if isinstance(record.args, tuple) and len(record.args) == 5:
        client, method, path, version, status = record.args
        if isinstance(path, str) and path.startswith("/api/eval/conversations/"):
            path = re.sub(r"/conversations/\d+/messages", "/conversations/[redacted]/messages", path)
            record.args = (client, method, path, version, status)
    return True


async def _eval_handle(engine, chat_id: int) -> int:
    # Keep stateless judge calls compatible with JSON numbers and JavaScript integer precision.
    async with write_transaction(engine, chat_id=chat_id) as db:
        session = db.get(EvalSession, chat_id)
        if session is not None:
            return session.handle
        while True:
            handle = 2**52 + secrets.randbelow(2**52)
            try:
                with db.begin_nested():
                    db.add(EvalSession(conversation_id=chat_id, handle=handle))
                return handle
            except IntegrityError:
                if db.scalar(select(EvalSession.handle).where(EvalSession.handle == handle)) is None:
                    raise


def _eval_chat(engine, handle: int):
    if not 2**52 <= handle < 2**53:
        return None
    with Session(engine) as db:
        return db.execute(select(Conversation.id, Conversation.eval_tms_api_key)
                          .join(EvalSession).where(EvalSession.handle == handle)).one_or_none()


@router.post("/conversations")
async def start_conversation(body: StartRequest, request: Request, response: Response) -> Started:
    engine = request.app.state.db_engine
    settings = request.app.state.settings.model_copy(update={"tms_api_key": body.tms_api_key})
    try:
        async with TMSClient(settings) as tms:
            async for page in tms.ndr_pages(awb=body.awb):
                event = next((row for row in page if row.awb == body.awb and row.status != "closed"), None)
                if event is not None:
                    chat_id, messages = await Orchestrator(
                        engine, tms, settings=request.app.state.settings).start_eval(
                        event, body.tms_api_key.get_secret_value())
                    token = customer_chat_token(body.tms_api_key.get_secret_value(), chat_id)
                    response.headers["Customer-Chat-URL"] = f"{request.base_url}chat/{chat_id}#access={token}"
                    response.headers["Cache-Control"] = "no-store"
                    return Started(conversation_id=await _eval_handle(engine, chat_id), messages=[EvalMessage(text=m) for m in messages])
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise HTTPException(403, "TMS rejected the eval credential") from None
        if status != 404:
            raise HTTPException(502, "TMS NDR lookup failed") from None
    except PermissionError:
        raise HTTPException(403, "Shipment belongs to another eval credential") from None
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "TMS NDR lookup failed") from None
    raise HTTPException(404, "Open NDR not found")


@router.post("/conversations/{conversation_id}/messages")
async def post_message(conversation_id: int, body: EvalMessage, request: Request, response: Response) -> Replies:
    engine = request.app.state.db_engine
    record = await run_in_threadpool(_eval_chat, engine, conversation_id)
    if record is None:
        raise HTTPException(404, "Eval conversation not found")
    chat_id, key = record
    settings = request.app.state.settings.model_copy(update={"tms_api_key": SecretStr(key)})
    try:
        async with TMSClient(settings) as tms:
            response.headers["Cache-Control"] = "no-store"
            agent = Orchestrator(engine, tms, settings=settings, transcript_owner=transcript_owner(request, response))
            messages = await agent.receive(chat_id, body.text)
    except LookupError:
        raise HTTPException(404, "Eval conversation not found") from None
    except PendingTMSWrite:
        raise HTTPException(502, "TMS write pending retry") from None
    return Replies(messages=[EvalMessage(text=m) for m in messages])
