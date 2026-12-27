from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Numeric, String, Text, UniqueConstraint, false, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Shipment(Base):
    __tablename__ = "shipments"

    id: Mapped[int] = mapped_column(primary_key=True)
    awb: Mapped[str] = mapped_column(String(64), unique=True)
    brand: Mapped[str | None] = mapped_column(String(128))
    reason_code: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    conversations: Mapped[list["Conversation"]] = relationship(back_populates="shipment")
    timeline_events: Mapped[list["TimelineEvent"]] = relationship(back_populates="shipment")


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (UniqueConstraint("shipment_id", "ndr_id", name="uq_conversations_shipment_ndr"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"), index=True)
    language: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(32), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    ndr_id: Mapped[str | None] = mapped_column(String(128))
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    automatic_outreach: Mapped[bool] = mapped_column(Boolean, server_default=false())
    reminder_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Known sandbox values for local transcript and model-input redaction.
    private_values: Mapped[list[str] | None] = mapped_column(JSON)
    # The sandbox credential belongs to this eval conversation and is never returned.
    eval_tms_api_key: Mapped[str | None] = mapped_column(Text)
    # Operational draft for the confirmed TMS payload. Never include in logs or prompts.
    draft: Mapped[dict | None] = mapped_column(JSON)
    city: Mapped[str | None] = mapped_column(String(128))
    reminder_sent: Mapped[bool] = mapped_column(Boolean, server_default="0")
    human_takeover: Mapped[bool] = mapped_column(Boolean, server_default=false())
    input_tokens: Mapped[int] = mapped_column(server_default="0")
    output_tokens: Mapped[int] = mapped_column(server_default="0")
    estimated_cost_inr: Mapped[Decimal] = mapped_column(Numeric(16, 8), server_default="0")

    shipment: Mapped[Shipment] = relationship(back_populates="conversations")
    messages: Mapped[list["Message"]] = relationship(back_populates="conversation", order_by="Message.id")


class EvalSession(Base):
    __tablename__ = "eval_sessions"

    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), primary_key=True)
    handle: Mapped[int] = mapped_column(BigInteger, unique=True)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), index=True)
    role: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    customer_text: Mapped[str | None] = mapped_column(Text)
    transcript_owner: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class TimelineEvent(Base):
    __tablename__ = "timeline_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"), index=True)
    conversation_id: Mapped[int | None] = mapped_column(ForeignKey("conversations.id"))
    event_type: Mapped[str] = mapped_column(String(64))
    human_takeover: Mapped[bool | None] = mapped_column(Boolean)
    tms_http_status: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    shipment: Mapped[Shipment] = relationship(back_populates="timeline_events")
