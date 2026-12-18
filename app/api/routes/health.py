"""Health and system status endpoints."""

from datetime import datetime, timezone
import json
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models import Channel, Message, SyncCheckpoint, Workspace
from app.db.session import get_db

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """Return service health, database counts, and background worker status."""
    workspaces_count = (await db.execute(select(func.count(Workspace.id)))).scalar_one()
    channels_count = (await db.execute(select(func.count(Channel.id)))).scalar_one()
    messages_count = (await db.execute(select(func.count(Message.id)))).scalar_one()

    worker = getattr(request.app.state, "worker", None)
    worker_running = bool(
        worker is not None and worker._task is not None and not worker._task.done()
    )

    return {
        "status": "ok",
        "worker_running": worker_running,
        "workspaces": workspaces_count,
        "channels": channels_count,
        "archived_messages": messages_count,
    }


@router.post("/api/v1/demo/seed")
async def seed_demo_data(
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
) -> dict[str, int | str]:
    """Populate sample workspace, channels, and messages for local UI testing."""
    if not settings.debug:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Demo seeding is disabled outside debug mode.",
        )

    ws_id = "T_DEMO"
    if await db.get(Workspace, ws_id) is None:
        db.add(Workspace(id=ws_id, name="Acme Distributed", bot_token="", is_active=True))

    demo_channels = [
        ("C_GENERAL", "general", False, "1700000300.000100"),
        ("C_ENG", "engineering", False, "1700000400.000100"),
        ("C_INCIDENTS", "incidents", True, "1700000500.000100"),
    ]
    for ch_id, name, is_private, last_ts in demo_channels:
        if await db.get(Channel, ch_id) is None:
            db.add(
                Channel(
                    id=ch_id,
                    workspace_id=ws_id,
                    name=name,
                    is_private=is_private,
                    sync_enabled=True,
                )
            )
            db.add(
                SyncCheckpoint(
                    channel_id=ch_id,
                    last_saved_ts=last_ts,
                    status="idle",
                    last_synced_at=datetime.now(timezone.utc),
                )
            )

    sample_messages = [
        ("C_GENERAL", "1700000100.000100", "U_ALICE", "Welcome to the archived workspace!"),
        ("C_GENERAL", "1700000300.000100", "U_BOB", "Slack Archiver keeps history past the 10,000-message limit."),
        ("C_ENG", "1700000200.000100", "U_CAROL", "Token-bucket rate limiter tuned to 50 req/min (Tier 4)."),
        ("C_ENG", "1700000400.000100", "U_ALICE", "Incremental cursor checkpointing verified after restart."),
        ("C_INCIDENTS", "1700000500.000100", "U_BOB", "HTTP 429 Retry-After backoff prevented rate-limit ban."),
    ]
    existing_keys = set(
        (await db.execute(select(Message.channel_id, Message.ts))).all()
    )
    added = 0
    for ch_id, ts, user_id, text in sample_messages:
        if (ch_id, ts) in existing_keys:
            continue
        db.add(
            Message(
                workspace_id=ws_id,
                channel_id=ch_id,
                ts=ts,
                ts_epoch=float(ts),
                user_id=user_id,
                text=text,
                raw_json=json.dumps({"channel": ch_id, "ts": ts, "user": user_id, "text": text}),
            )
        )
        added += 1

    await db.commit()
    return {"status": "seeded", "messages_added": added}
