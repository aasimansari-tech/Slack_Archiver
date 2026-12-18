"""Custom Extraction REST API for querying and filtering archived Slack messages."""

from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Message
from app.db.session import get_db

router = APIRouter(prefix="/api/v1/messages", tags=["messages"])


def parse_timestamp_param(value: str | None) -> float | None:
    """Parse either a Unix epoch string or an ISO-8601 datetime string into epoch seconds."""
    if value is None or not value.strip():
        return None
    raw = value.strip()
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid timestamp '{value}'. Provide a Unix epoch or ISO-8601 datetime.",
        ) from exc


def build_message_filters(
    channel_id: str | None = None,
    user_id: str | None = None,
    start_epoch: float | None = None,
    end_epoch: float | None = None,
    query: str | None = None,
) -> list:
    """Build SQLAlchemy filter clauses for message extraction and export."""
    clauses = []
    if channel_id:
        clauses.append(Message.channel_id == channel_id)
    if user_id:
        clauses.append(Message.user_id == user_id)
    if start_epoch is not None:
        clauses.append(Message.ts_epoch >= start_epoch)
    if end_epoch is not None:
        clauses.append(Message.ts_epoch <= end_epoch)
    if query:
        clauses.append(Message.text.ilike(f"%{query}%"))
    return clauses


@router.get("")
async def query_messages(
    channel_id: str | None = Query(default=None),
    user_id: str | None = Query(default=None),
    start_ts: str | None = Query(default=None, description="Unix epoch or ISO-8601 start time"),
    end_ts: str | None = Query(default=None, description="Unix epoch or ISO-8601 end time"),
    query: str | None = Query(default=None, description="Case-insensitive text filter"),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Query, filter, and extract historical messages using time-range parameters."""
    start_epoch = parse_timestamp_param(start_ts)
    end_epoch = parse_timestamp_param(end_ts)
    clauses = build_message_filters(
        channel_id=channel_id,
        user_id=user_id,
        start_epoch=start_epoch,
        end_epoch=end_epoch,
        query=query,
    )

    where_clause = and_(*clauses) if clauses else True
    total = (
        await db.execute(select(func.count(Message.id)).where(where_clause))
    ).scalar_one()

    rows = (
        await db.execute(
            select(Message)
            .where(where_clause)
            .order_by(Message.ts_epoch.asc())
            .offset(offset)
            .limit(limit)
        )
    ).scalars().all()

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [
            {
                "id": msg.id,
                "workspace_id": msg.workspace_id,
                "channel_id": msg.channel_id,
                "ts": msg.ts,
                "ts_epoch": msg.ts_epoch,
                "user_id": msg.user_id,
                "text": msg.text,
                "thread_ts": msg.thread_ts,
                "subtype": msg.subtype,
            }
            for msg in rows
        ],
    }
