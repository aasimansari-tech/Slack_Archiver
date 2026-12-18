"""Tests for incremental syncing, cursor pagination, and failure recovery."""

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.models import Channel, Message, SyncCheckpoint, Workspace
from app.ingestion.rate_limiter import TokenBucketRateLimiter
from app.ingestion.slack_client import SlackClient
from app.ingestion.worker import SlackArchiverWorker


@pytest.mark.asyncio
async def test_incremental_sync_cursor_pagination_and_crash_recovery(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify multi-page cursor pagination, mid-run crash recovery, and delta deduplication."""
    async with session_factory() as session:
        session.add(Workspace(id="T123", name="Test WS", bot_token="xoxb-test", is_active=True))
        session.add(Channel(id="C001", workspace_id="T123", name="general", sync_enabled=True))
        session.add(SyncCheckpoint(channel_id="C001", status="idle"))
        await session.commit()

    fail_second_page = True
    seen_oldest_params: list[str | None] = []
    seen_cursors: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal fail_second_page
        if request.url.path.endswith("/conversations.list"):
            return httpx.Response(
                200,
                json={"ok": True, "channels": [{"id": "C001", "name": "general", "is_private": False}]},
            )

        cursor = request.url.params.get("cursor")
        oldest = request.url.params.get("oldest")
        seen_cursors.append(cursor)
        seen_oldest_params.append(oldest)

        if oldest == "1700000002.000100":
            # Second cycle: only one new message since last_saved_ts
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [
                        {"ts": "1700000002.000100", "user": "U2", "text": "dup-boundary"},
                        {"ts": "1700000003.000100", "user": "U1", "text": "msg-3"},
                    ],
                    "has_more": False,
                },
            )

        if cursor is None:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [{"ts": "1700000001.000100", "user": "U1", "text": "msg-1"}],
                    "has_more": True,
                    "response_metadata": {"next_cursor": "cursor-page-2"},
                },
            )

        if cursor == "cursor-page-2" and fail_second_page:
            fail_second_page = False
            return httpx.Response(500, json={"ok": False, "error": "internal_error"})

        return httpx.Response(
            200,
            json={
                "ok": True,
                "messages": [{"ts": "1700000002.000100", "user": "U2", "text": "msg-2"}],
                "has_more": False,
            },
        )

    transport = httpx.MockTransport(handler)
    settings = Settings(slack_rate_limit_per_minute=6000)
    worker = SlackArchiverWorker(
        session_factory=session_factory,
        settings=settings,
        client_factory=lambda token, limiter: SlackClient(
            bot_token=token,
            rate_limiter=limiter,
            max_retries=0,
            transport=transport,
        ),
    )

    # Run 1: page 1 succeeds, page 2 fails -> page 1 is persisted and checkpoint preserves next_cursor
    stats1 = await worker.run_once()
    assert stats1["errors"] == 1

    async with session_factory() as session:
        saved_after_run1 = (await session.execute(select(func.count(Message.id)))).scalar_one()
        assert saved_after_run1 == 1
        cp = await session.get(SyncCheckpoint, "C001")
        assert cp is not None
        assert cp.status == "error"
        assert cp.next_cursor == "cursor-page-2"

    # Run 2: resumes directly from cursor-page-2 and completes
    stats2 = await worker.run_once()
    assert stats2["errors"] == 0
    assert stats2["messages_saved"] == 1
    assert "cursor-page-2" in seen_cursors

    async with session_factory() as session:
        cp = await session.get(SyncCheckpoint, "C001")
        assert cp is not None
        assert cp.status == "idle"
        assert cp.next_cursor is None
        assert cp.last_saved_ts == "1700000002.000100"

    # Run 3: incremental delta query uses oldest=1700000002.000100 and deduplicates
    stats3 = await worker.run_once()
    assert stats3["messages_saved"] == 1
    assert "1700000002.000100" in seen_oldest_params

    async with session_factory() as session:
        total = (await session.execute(select(func.count(Message.id)))).scalar_one()
        assert total == 3
