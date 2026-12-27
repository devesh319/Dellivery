import asyncio
import logging
from contextlib import asynccontextmanager, nullcontext
from weakref import WeakValueDictionary

from sqlalchemy import URL, create_engine, event, func, inspect, make_url, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateColumn

from backend.models import Base, Conversation, Message, Shipment, TimelineEvent


def _hide_result_rows(record: logging.LogRecord) -> bool:
    return not (record.levelno == logging.DEBUG and record.msg == "Row %r")


def create_database_engine(database_url: str | URL) -> Engine:
    url = make_url(database_url)
    if url.drivername in ("postgres", "postgresql"):
        url = url.set(drivername="postgresql+psycopg")
    # DEBUG row dumps bypass hide_parameters and would expose private drafts.
    logging.getLogger("sqlalchemy.engine.Engine.dellivery").addFilter(_hide_result_rows)
    privacy = {"logging_name": "dellivery", "hide_parameters": True}
    if url.get_backend_name() != "sqlite":
        options: dict = {"pool_pre_ping": True}
        if url.drivername == "postgresql+psycopg" and "-pooler" in (url.host or ""):
            options["connect_args"] = {"prepare_threshold": None}
        return create_engine(url, **options, **privacy)

    options = {"connect_args": {"check_same_thread": False}}
    if url.database in (None, "", ":memory:"):
        options["poolclass"] = StaticPool
    engine = create_engine(url, **privacy, **options)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _connection_record):
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    return engine


def shipment_upsert(dialect: str):
    insert = {"sqlite": sqlite_insert, "postgresql": postgres_insert}[dialect]
    stmt = insert(Shipment.__table__)
    return stmt.on_conflict_do_update(
        index_elements=[Shipment.awb],
        set_={"reason_code": stmt.excluded.reason_code, "status": stmt.excluded.status,
              "brand": func.coalesce(stmt.excluded.brand, Shipment.brand)},
    )


def initialize_database(engine: Engine) -> None:
    """Create fresh tables and upgrade existing pilot databases."""
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        additions = {
            Message.__table__: ("customer_text", "transcript_owner"),
            Shipment.__table__: ("brand",),
            Conversation.__table__: ("ndr_id", "draft", "city", "reminder_sent", "input_tokens",
                                     "output_tokens", "estimated_cost_inr", "eval_tms_api_key",
                                     "human_takeover", "attempted_at", "automatic_outreach",
                                     "reminder_due_at", "private_values"),
            TimelineEvent.__table__: ("conversation_id", "human_takeover", "tms_http_status"),
        }
        for table, columns in additions.items():
            existing = {col["name"] for col in inspect(connection).get_columns(table.name)}
            for name in columns:
                if name not in existing:
                    ddl = str(CreateColumn(table.c[name]).compile(dialect=engine.dialect))
                    if name == "conversation_id":
                        ddl += " REFERENCES conversations(id)"
                    connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {ddl}")


_locks: WeakValueDictionary[Engine, asyncio.Lock] = WeakValueDictionary()


@asynccontextmanager
async def write_transaction(engine: Engine, *, shipment_id: int | None = None, chat_id: int | None = None):
    # SQLite has one writer (and in-memory SQLite shares one connection).
    # PostgreSQL serializes just the shipment, including all its conversations.
    sqlite = engine.dialect.name == "sqlite"
    lock = _locks.setdefault(engine, asyncio.Lock()) if sqlite else nullcontext()
    async with lock:
        with Session(engine, expire_on_commit=False) as db:
            if sqlite:
                await asyncio.to_thread(lambda: db.connection().exec_driver_sql("BEGIN IMMEDIATE"))
            elif shipment_id is not None or chat_id is not None:
                target = shipment_id if chat_id is None else select(
                    Conversation.shipment_id).where(Conversation.id == chat_id).scalar_subquery()
                await asyncio.to_thread(db.execute, select(Shipment.id).where(
                    Shipment.id == target).with_for_update())
            yield db
            db.commit()

@asynccontextmanager
async def read_session(engine: Engine):
    # In-memory SQLite shares one connection with the write transaction.
    lock = _locks.setdefault(engine, asyncio.Lock()) if isinstance(engine.pool, StaticPool) else nullcontext()
    async with lock:
        with Session(engine) as db:
            yield db
