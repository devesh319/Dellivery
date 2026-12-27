"""Sandbox eval hooks. The application mounts these only when explicitly enabled."""

from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, SecretStr, StringConstraints
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.agent.orchestrator import Orchestrator, PendingTMSWrite
from backend.api.transcript_session import customer_chat_token, transcript_owner
from backend.models import Conversation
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


def _stored_key(engine, conversation_id: int) -> str | None:
    with Session(engine) as db:
        chat = db.get(Conversation, conversation_id)
        return chat.eval_tms_api_key if chat else None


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
                    return Started(conversation_id=chat_id, messages=[EvalMessage(text=m) for m in messages])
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
    key = await run_in_threadpool(_stored_key, engine, conversation_id)
    if key is None:
        raise HTTPException(404, "Eval conversation not found")
    settings = request.app.state.settings.model_copy(update={"tms_api_key": SecretStr(key)})
    try:
        async with TMSClient(settings) as tms:
            response.headers["Cache-Control"] = "no-store"
            agent = Orchestrator(engine, tms, settings=settings, transcript_owner=transcript_owner(request, response))
            messages = await agent.receive(conversation_id, body.text)
    except LookupError:
        raise HTTPException(404, "Eval conversation not found") from None
    except PendingTMSWrite:
        raise HTTPException(502, "TMS write pending retry") from None
    return Replies(messages=[EvalMessage(text=m) for m in messages])
