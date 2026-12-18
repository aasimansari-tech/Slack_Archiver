"""Data-portability module for exporting archived channel records to JSON or CSV."""

import csv
import io
import json
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.messages import build_message_filters, parse_timestamp_param
from app.core.security import AuthenticatedUser, require_workspace_owner
from app.db.models import Message
from app.db.session import get_db

router = APIRouter(prefix="/api/v1/export", tags=["export"])


@router.get("")
async def export_messages(
    format: Literal["json", "csv"] = Query(default="json"),
    channel_id: str | None = Query(default=None),
    user_id: str | None = Query(default=None),
    start_ts: str | None = Query(default=None),
    end_ts: str | None = Query(default=None),
    owner: AuthenticatedUser = Depends(require_workspace_owner),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Export archived messages for the authorized workspace as structured JSON or CSV."""
    clauses = build_message_filters(
        channel_id=channel_id,
        user_id=user_id,
        start_epoch=parse_timestamp_param(start_ts),
        end_epoch=parse_timestamp_param(end_ts),
    )
    clauses.append(Message.workspace_id == owner.team_id)

    rows = (
        await db.execute(
            select(Message).where(and_(*clauses)).order_by(Message.ts_epoch.asc())
        )
    ).scalars().all()

    filename_suffix = f"_{channel_id}" if channel_id else ""

    if format == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["workspace_id", "channel_id", "ts", "user_id", "text", "thread_ts", "subtype"])
        for msg in rows:
            writer.writerow([
                msg.workspace_id,
                msg.channel_id,
                msg.ts,
                msg.user_id or "",
                msg.text,
                msg.thread_ts or "",
                msg.subtype or "",
            ])
        return Response(
            content=buffer.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="slack_archive{filename_suffix}.csv"'
            },
        )

    payload = [
        {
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
    ]
    return Response(
        content=json.dumps(payload, indent=2, ensure_ascii=False),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="slack_archive{filename_suffix}.json"'
        },
    )
