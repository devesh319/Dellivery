import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from backend.agent.orchestrator import Orchestrator
from backend.api.chat_routes import router as chat_router
from backend.api.eval_routes import redact_eval_access_log, router as eval_router
from backend.api.ops_routes import router as ops_router
from backend.config import Settings
from backend.db import create_database_engine, initialize_database
from backend.outreach import poll_open_ndrs, watch_reminders
from backend.tms.client import TMSClient

FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_database_engine(settings.database_url)
        try:
            await run_in_threadpool(initialize_database, engine)
            app.state.db_engine = engine
            if settings.enable_ndr_worker:
                async with TMSClient(settings) as tms, asyncio.TaskGroup() as tasks:
                    agent = Orchestrator(engine, tms, settings=settings)
                    poller = tasks.create_task(poll_open_ndrs(agent))
                    reminders = tasks.create_task(watch_reminders(agent))
                    try:
                        yield
                    finally:
                        poller.cancel()
                        reminders.cancel()
            else:
                yield
        finally:
            await run_in_threadpool(engine.dispose)

    app = FastAPI(title="Dellivery NDR Resolution", lifespan=lifespan)
    app.state.settings = settings
    app.include_router(ops_router)
    app.include_router(chat_router)
    if settings.enable_eval_hooks:
        logging.getLogger("uvicorn.access").addFilter(redact_eval_access_log)
        app.include_router(eval_router)

    assets = FRONTEND_DIST / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/ops", status_code=307)

    @app.get("/ops", include_in_schema=False)
    @app.get("/chat/{conversation_id:int}", include_in_schema=False)
    def frontend() -> FileResponse:
        index = FRONTEND_DIST / "index.html"
        if not index.is_file():
            raise HTTPException(503, "Build the frontend with npm run build")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
