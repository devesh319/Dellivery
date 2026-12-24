import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.config import Settings
from backend.main import create_app
from backend.models import Conversation, Message, Shipment, TimelineEvent


@pytest.fixture
def app(tmp_path):
    url = URL.create("sqlite", database=str(tmp_path / "test.db"))
    return create_app(Settings(database_url=str(url)))


def test_health(app):
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_database_persists_shipment_history(app):
    with TestClient(app):
        engine = app.state.db_engine
        assert set(inspect(engine).get_table_names()) == {
            "shipments", "conversations", "messages", "timeline_events",
        }

        with Session(engine) as session:
            shipment = Shipment(awb="TEST-001", reason_code="test_reason")
            conversation = Conversation(shipment=shipment, language="ta")
            conversation.messages.append(Message(role="agent", text="வணக்கம்"))
            shipment.timeline_events.append(TimelineEvent(event_type="ndr_received"))
            session.add(shipment)
            session.commit()

        with Session(engine) as session:
            shipment = session.scalars(select(Shipment).filter_by(awb="TEST-001")).one()
            assert shipment.status == "open"
            assert shipment.created_at is not None
            conversation, = shipment.conversations
            assert conversation.language == "ta"
            message, = conversation.messages
            assert message.text == "வணக்கம்"
            event, = shipment.timeline_events
            assert event.event_type == "ndr_received"


def test_database_rejects_an_orphan_message(app):
    with TestClient(app), Session(app.state.db_engine) as session:
        session.add(Message(conversation_id=999, role="agent", text="Hello"))
        with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
            session.flush()
