from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool

from backend.config import Settings
from backend.db import create_database_engine
from backend.models import Base


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_database_engine(settings.database_url)
        try:
            await run_in_threadpool(Base.metadata.create_all, engine)
            app.state.db_engine = engine
            yield
        finally:
            await run_in_threadpool(engine.dispose)

    app = FastAPI(title="Dellivery NDR Resolution", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
