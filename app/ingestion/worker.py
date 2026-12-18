"""Headless background worker for incremental Slack channel synchronization."""

import asyncio
from datetime import datetime, timezone
import json
import logging
import time
from typing import Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.models import Channel, Message, SyncCheckpoint, Workspace
from app.ingestion.rate_limiter import TokenBucketRateLimiter
from app.ingestion.slack_client import SlackClient

logger = logging.getLogger(__name__)


class SlackArchiverWorker:
    """Queue-based async worker with incremental delta syncing and crash recovery."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        rate_limiter: TokenBucketRateLimiter | None = None,
        client_factory: Callable[[str, TokenBucketRateLimiter], SlackClient] | None = None,
        worker_concurrency: int = 3,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._rate_limiter = rate_limiter or TokenBucketRateLimiter(
            rate_per_minute=settings.slack_rate_limit_per_minute
        )
        self._client_factory = client_factory or (
            lambda token, limiter: SlackClient(
                bot_token=token,
                rate_limiter=limiter,
                base_url=settings.slack_api_base_url,
            )
        )
        self._worker_concurrency = worker_concurrency
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start the headless background polling loop."""
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._poll_loop(), name="slack-archiver-poller")

    async def stop(self) -> None:
        """Gracefully stop the background polling loop."""
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled error during Slack sync cycle")

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._settings.sync_poll_interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    async def run_once(self) -> dict[str, int]:
        """Run one complete sync cycle across all active workspaces and enabled channels."""
        stats = {"channels_synced": 0, "messages_saved": 0, "errors": 0}
        async with self._session_factory() as session:
            workspaces = (
                await session.execute(select(Workspace).where(Workspace.is_active.is_(True)))
            ).scalars().all()

        if not workspaces:
            return stats

        queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        for ws in workspaces:
            if not ws.bot_token:
                continue
            await self._discover_channels(ws)
            async with self._session_factory() as session:
                channels = (
                    await session.execute(
                        select(Channel).where(
                            Channel.workspace_id == ws.id,
                            Channel.sync_enabled.is_(True),
                        )
                    )
                ).scalars().all()
            for ch in channels:
                await queue.put((ws.bot_token, ch.id))

        if queue.empty():
            return stats

        async def _consumer() -> None:
            while not queue.empty():
                try:
                    token, channel_id = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    saved = await self.sync_channel(token, channel_id)
                    stats["channels_synced"] += 1
                    stats["messages_saved"] += saved
                except Exception as exc:
                    logger.warning("Channel %s sync failed: %s", channel_id, exc)
                    stats["errors"] += 1
                finally:
                    queue.task_done()

        workers = [
            asyncio.create_task(_consumer())
            for _ in range(min(self._worker_concurrency, queue.qsize()))
        ]
        await asyncio.gather(*workers)
        return stats

    async def _discover_channels(self, workspace: Workspace) -> None:
        """Fetch channels from Slack and upsert any newly discovered channels."""
        client = self._client_factory(workspace.bot_token, self._rate_limiter)
        cursor: str | None = None
        discovered: list[dict] = []

        while True:
            resp = await client.list_channels(cursor=cursor)
            discovered.extend(resp.get("channels", []))
            cursor = (resp.get("response_metadata") or {}).get("next_cursor") or None
            if not cursor:
                break

        async with self._session_factory() as session:
            for ch_data in discovered:
                ch_id = ch_data["id"]
                existing = await session.get(Channel, ch_id)
                if existing is None:
                    session.add(
                        Channel(
                            id=ch_id,
                            workspace_id=workspace.id,
                            name=ch_data.get("name", ch_id),
                            is_private=bool(ch_data.get("is_private", False)),
                            sync_enabled=True,
                        )
                    )
                    session.add(SyncCheckpoint(channel_id=ch_id, status="idle"))
                else:
                    existing.name = ch_data.get("name", existing.name)
                    existing.is_private = bool(ch_data.get("is_private", existing.is_private))
            await session.commit()

    async def sync_channel(self, bot_token: str, channel_id: str) -> int:
        """Incrementally sync a single channel using [T_last_saved, T_current] + cursor recovery."""
        client = self._client_factory(bot_token, self._rate_limiter)
        total_saved = 0

        async with self._session_factory() as session:
            channel = await session.get(Channel, channel_id)
            if channel is None or not channel.sync_enabled:
                return 0

            checkpoint = await session.get(SyncCheckpoint, channel_id)
            if checkpoint is None:
                checkpoint = SyncCheckpoint(channel_id=channel_id, status="idle")
                session.add(checkpoint)
                await session.flush()

            oldest = checkpoint.last_saved_ts
            # Resume in-progress latest bound if recovering from crash, else use current epoch
            latest = checkpoint.in_progress_latest_ts or f"{time.time():.6f}"
            cursor = checkpoint.next_cursor

            checkpoint.status = "syncing"
            checkpoint.last_error = None
            checkpoint.in_progress_latest_ts = latest
            await session.commit()

            max_ts_seen: str | None = oldest

        try:
            while True:
                page = await client.fetch_channel_history(
                    channel_id=channel_id,
                    oldest=oldest,
                    latest=latest,
                    cursor=cursor,
                    limit=self._settings.slack_batch_size,
                )
                raw_messages = page.get("messages", [])
                next_cursor = (page.get("response_metadata") or {}).get("next_cursor") or None
                has_more = bool(page.get("has_more", False)) and bool(next_cursor)

                async with self._session_factory() as session:
                    saved_this_page, page_max_ts = await self._persist_messages(
                        session=session,
                        workspace_id=channel.workspace_id,
                        channel_id=channel_id,
                        raw_messages=raw_messages,
                    )
                    total_saved += saved_this_page
                    if page_max_ts and (max_ts_seen is None or float(page_max_ts) > float(max_ts_seen)):
                        max_ts_seen = page_max_ts

                    checkpoint = await session.get(SyncCheckpoint, channel_id)
                    assert checkpoint is not None
                    if has_more:
                        checkpoint.next_cursor = next_cursor
                    else:
                        if max_ts_seen is not None:
                            checkpoint.last_saved_ts = max_ts_seen
                        checkpoint.next_cursor = None
                        checkpoint.in_progress_latest_ts = None
                        checkpoint.status = "idle"
                        checkpoint.last_synced_at = datetime.now(timezone.utc)
                    await session.commit()

                if not has_more:
                    break
                cursor = next_cursor

        except Exception as exc:
            async with self._session_factory() as session:
                checkpoint = await session.get(SyncCheckpoint, channel_id)
                if checkpoint is not None:
                    checkpoint.status = "error"
                    checkpoint.last_error = str(exc)
                    await session.commit()
            raise

        return total_saved

    async def _persist_messages(
        self,
        session: AsyncSession,
        workspace_id: str,
        channel_id: str,
        raw_messages: list[dict],
    ) -> tuple[int, str | None]:
        """Persist a page of messages, deduplicating by (channel_id, ts)."""
        if not raw_messages:
            return 0, None

        ts_list = [msg["ts"] for msg in raw_messages if "ts" in msg]
        existing_ts = set(
            (
                await session.execute(
                    select(Message.ts).where(
                        Message.channel_id == channel_id,
                        Message.ts.in_(ts_list),
                    )
                )
            )
            .scalars()
            .all()
        )

        saved = 0
        max_ts: str | None = None
        for msg in raw_messages:
            ts = msg.get("ts")
            if not ts:
                continue
            if max_ts is None or float(ts) > float(max_ts):
                max_ts = ts
            if ts in existing_ts:
                continue
            existing_ts.add(ts)
            session.add(
                Message(
                    workspace_id=workspace_id,
                    channel_id=channel_id,
                    ts=ts,
                    ts_epoch=float(ts),
                    user_id=msg.get("user") or msg.get("bot_id"),
                    text=msg.get("text", ""),
                    thread_ts=msg.get("thread_ts"),
                    subtype=msg.get("subtype"),
                    raw_json=json.dumps(msg, ensure_ascii=False),
                )
            )
            saved += 1

        return saved, max_ts
