import asyncio
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agent.orchestrator import Orchestrator
from backend.config import Settings
from backend.db import create_database_engine, initialize_database
from backend.main import create_app
from backend.models import Conversation, Message, TimelineEvent
from backend.outreach import process_due_reminders
from backend.tms.client import NDREvent


def test_startup_worker_opens_fresh_ndr_once_across_restarts(tmp_path, respx_mock):
    base = "https://tms.test"
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'worker.db'}", tms_base_url=base,
        tms_api_key=SecretStr(uuid4().hex), enable_ndr_worker=True, enable_eval_hooks=False,
    )
    attempted_at = "2026-12-27T10:00:00Z"
    feed = respx_mock.get(f"{base}/v1/ndr", params={"status": "open", "page": 1, "per_page": 50})
    feed.respond(json={"data": [], "next_page": 2})
    second = respx_mock.get(f"{base}/v1/ndr", params={"status": "open", "page": 2, "per_page": 50})
    second.respond(json={"data": [{
        "awb": "AUTOMATIC", "ndr_id": "NDR-1", "reason_code": "ADDRESS_ISSUE",
        "attempted_at": attempted_at, "customer": {"preferred_language": "ta"},
    }], "next_page": 3})
    end = respx_mock.get(f"{base}/v1/ndr", params={"status": "open", "page": 3, "per_page": 50})
    end.respond(json={"data": [], "next_page": None})

    for startup in (1, 2):
        with TestClient(create_app(settings)) as client:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                response = client.get("/api/ops/shipments/AUTOMATIC")
                if end.call_count == startup and response.status_code == 200:
                    break
                time.sleep(0.01)
            assert end.call_count == startup
            assert response.status_code == 200
            detail = response.json()
            assert len(detail["conversations"]) == len(detail["messages"]) == 1
            chat = detail["latest_conversation"]
            assert chat["language"] == "ta" and chat["attempted_at"] == attempted_at
            assert client.get(f"/api/chat/conversations/{chat['id']}").json()["messages"] == detail["messages"]
            assert sum(event["event_type"] == "OUTREACH_SENT" for event in detail["timeline_events"]) == 1
    assert feed.call_count == 2


def test_reminder_deadlines_survive_restart_and_stop_after_first_reply(tmp_path):
    async def run():
        settings = Settings(database_url=f"sqlite:///{tmp_path / 'deadlines.db'}",
                            no_reply_reminder_seconds=60, no_reply_handoff_seconds=120)
        engine = create_database_engine(settings.database_url)
        initialize_database(engine)
        agent = Orchestrator(engine, None, settings=settings)
        chat_ids = []
        for n in range(2):
            cid, _ = await agent.start_outreach(NDREvent(
                awb=f"AWB-{n}", ndr_id=f"NDR-{n}", reason_code="CUSTOMER_NOT_REACHABLE"))
            chat_ids.append(cid)
        with Session(engine) as db:
            deadlines = [db.get(Conversation, cid).reminder_due_at.replace(tzinfo=UTC) for cid in chat_ids]
        due = max(deadlines)

        await process_due_reminders(agent, min(deadlines) - timedelta(seconds=1))
        assert await agent.no_reply(chat_ids[0]) == []  # Ops cannot advance the automatic timer.
        with Session(engine) as db:
            assert not any(chat.reminder_sent for chat in db.scalars(select(Conversation)))
        await process_due_reminders(agent, due)
        await agent.receive(chat_ids[1], "tomorrow evening")
        engine.dispose()

        engine = create_database_engine(settings.database_url)
        try:
            initialize_database(engine)
            agent = Orchestrator(engine, None, settings=settings)
            await process_due_reminders(agent, due + timedelta(seconds=119))
            with Session(engine) as db:
                assert db.get(Conversation, chat_ids[0]).status == "open"
            await process_due_reminders(agent, due + timedelta(seconds=120))
            await process_due_reminders(agent, due + timedelta(seconds=121))
            with Session(engine) as db:
                assert db.get(Conversation, chat_ids[0]).status == "ops"
                assert db.get(Conversation, chat_ids[1]).status != "ops"
                for cid in chat_ids:
                    assert db.scalars(select(TimelineEvent.event_type).where(
                        TimelineEvent.conversation_id == cid
                    )).all().count("reply:reminder") == 1
                assert len(db.scalars(select(Message).where(Message.conversation_id == chat_ids[0])).all()) == 2
        finally:
            engine.dispose()

    asyncio.run(run())
