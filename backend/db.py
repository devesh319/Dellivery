import logging

from sqlalchemy import URL, create_engine, event, inspect, make_url
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateColumn

from backend.models import Base, Conversation, Shipment, TimelineEvent


def _hide_result_rows(record: logging.LogRecord) -> bool:
    return not (record.levelno == logging.DEBUG and record.msg == "Row %r")


def create_database_engine(database_url: str | URL) -> Engine:
    url = make_url(database_url)
    # DEBUG row dumps bypass hide_parameters and would expose private drafts.
    logging.getLogger("sqlalchemy.engine.Engine.dellivery").addFilter(_hide_result_rows)
    privacy = {"logging_name": "dellivery", "hide_parameters": True}
    if url.get_backend_name() != "sqlite":
        return create_engine(url, pool_pre_ping=True, **privacy)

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
        set_={"reason_code": stmt.excluded.reason_code, "status": stmt.excluded.status},
    )


def initialize_database(engine: Engine) -> None:
    """Create fresh tables and upgrade existing pilot databases."""
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        additions = {
            Conversation.__table__: ("ndr_id", "draft", "city", "reminder_sent", "input_tokens",
                                     "output_tokens", "estimated_cost_inr", "eval_tms_api_key"),
            TimelineEvent.__table__: ("conversation_id",),
        }
        for table, columns in additions.items():
            existing = {col["name"] for col in inspect(connection).get_columns(table.name)}
            for name in columns:
                if name not in existing:
                    ddl = str(CreateColumn(table.c[name]).compile(dialect=engine.dialect))
                    if name == "conversation_id":
                        ddl += " REFERENCES conversations(id)"
                    connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {ddl}")
