"""FastAPI application entrypoint and headless background worker lifecycle."""

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx

from app.api.routes import auth, channels, export, health, messages
from app.core.config import Settings, get_settings
from app.db.models import Workspace
from app.db.session import async_session_factory, init_db
from app.ingestion.worker import SlackArchiverWorker

logger = logging.getLogger(__name__)


async def _bootstrap_env_workspace(settings: Settings) -> None:
    """Register a workspace automatically if SLACK_BOT_TOKEN is configured in .env."""
    if not settings.slack_bot_token:
        return
    try:
        async with httpx.AsyncClient(base_url=settings.slack_api_base_url, timeout=10.0) as client:
            resp = await client.post(
                "/auth.test",
                headers={"Authorization": f"Bearer {settings.slack_bot_token}"},
            )
            data = resp.json()
        if not data.get("ok"):
            logger.warning("Configured SLACK_BOT_TOKEN failed auth.test: %s", data.get("error"))
            return
        team_id = data["team_id"]
        team_name = data.get("team", team_id)
    except Exception as exc:
        logger.warning("Skipping automatic workspace bootstrap: %s", exc)
        return

    async with async_session_factory() as session:
        existing = await session.get(Workspace, team_id)
        if existing is None:
            session.add(
                Workspace(
                    id=team_id,
                    name=team_name,
                    bot_token=settings.slack_bot_token,
                    is_active=True,
                )
            )
        else:
            existing.bot_token = settings.slack_bot_token
            existing.is_active = True
        await session.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize database tables and manage the headless SlackArchiverWorker."""
    settings = get_settings()
    await init_db()
    await _bootstrap_env_workspace(settings)

    worker = SlackArchiverWorker(
        session_factory=async_session_factory,
        settings=settings,
    )
    app.state.worker = worker

    if settings.enable_background_sync:
        worker.start()

    try:
        yield
    finally:
        await worker.stop()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        description="High-Throughput Asynchronous Slack Data Persistence Engine",
        version="0.1.0",
        lifespan=lifespan,
    )

    application.include_router(health.router)
    application.include_router(auth.router)
    application.include_router(channels.router)
    application.include_router(messages.router)
    application.include_router(export.router)

    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.exists():
        application.mount("/static", StaticFiles(directory=static_dir), name="static")

        @application.get("/", include_in_schema=False)
        async def serve_dashboard() -> FileResponse:
            """Serve the Slack Archiver web dashboard."""
            return FileResponse(static_dir / "index.html")

    return application


app = create_app()
