from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool

from backend.api.eval_routes import router as eval_router
from backend.config import Settings
from backend.db import create_database_engine, initialize_database


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_database_engine(settings.database_url)
        try:
            await run_in_threadpool(initialize_database, engine)
            app.state.db_engine = engine
            yield
        finally:
            await run_in_threadpool(engine.dispose)

    app = FastAPI(title="Dellivery NDR Resolution", lifespan=lifespan)
    app.state.settings = settings
    if settings.enable_eval_hooks:
        app.include_router(eval_router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
