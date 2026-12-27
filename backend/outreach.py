"""Import the open NDR feed and advance durable no-reply deadlines."""

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select

from backend.agent.orchestrator import Orchestrator
from backend.db import read_session
from backend.models import Conversation

logger = logging.getLogger(__name__)


async def poll_open_ndrs(agent: Orchestrator) -> None:
    while True:
        try:
            async for page in agent.tms.ndr_pages():
                for event in page:
                    if not event.ndr_id or not event.ndr_id.strip() or event.status == "closed":
                        continue
                    try:
                        await agent.start_outreach(event)
                    except PermissionError:
                        # An AWB already assigned to a different tenant must stay isolated.
                        continue
        except Exception as exc:
            logger.warning("NDR polling cycle failed (%s)", type(exc).__name__)
        await asyncio.sleep(agent.settings.ndr_poll_interval_seconds)


async def process_due_reminders(agent: Orchestrator, now: datetime) -> None:
    async with read_session(agent.engine) as db:
        due_ids = list(db.scalars(select(Conversation.id).where(
            Conversation.reminder_due_at <= now
        ).order_by(Conversation.reminder_due_at, Conversation.id)))
    for chat_id in due_ids:
        # Recheck under the shipment lock with the reply and takeover paths.
        await agent.no_reply(chat_id, now=now)


async def watch_reminders(agent: Orchestrator) -> None:
    while True:
        try:
            await process_due_reminders(agent, datetime.now(UTC))
        except Exception as exc:
            logger.warning("NDR reminder cycle failed (%s)", type(exc).__name__)
        await asyncio.sleep(1)
