"""Channel listing and Workspace Owner-restricted sync configuration endpoints."""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.security import AuthenticatedUser, require_workspace_owner
from app.db.models import Channel
from app.db.session import get_db

router = APIRouter(prefix="/api/v1/channels", tags=["channels"])


class ChannelSyncToggle(BaseModel):
    """Request body for enabling or disabling synchronization on a channel."""

    sync_enabled: bool


@router.get("")
async def list_channels(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """List all discovered Slack channels and their sync checkpoint state."""
    result = await db.execute(
        select(Channel).options(selectinload(Channel.checkpoint)).order_by(Channel.name)
    )
    channels = result.scalars().all()
    return [
        {
            "id": ch.id,
            "workspace_id": ch.workspace_id,
            "name": ch.name,
            "is_private": ch.is_private,
            "sync_enabled": ch.sync_enabled,
            "checkpoint": {
                "last_saved_ts": ch.checkpoint.last_saved_ts if ch.checkpoint else None,
                "next_cursor": ch.checkpoint.next_cursor if ch.checkpoint else None,
                "status": ch.checkpoint.status if ch.checkpoint else "idle",
                "last_error": ch.checkpoint.last_error if ch.checkpoint else None,
                "last_synced_at": (
                    ch.checkpoint.last_synced_at.isoformat()
                    if ch.checkpoint and ch.checkpoint.last_synced_at
                    else None
                ),
            },
        }
        for ch in channels
    ]


@router.patch("/{channel_id}/sync")
async def toggle_channel_sync(
    channel_id: str,
    payload: ChannelSyncToggle,
    owner: AuthenticatedUser = Depends(require_workspace_owner),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Toggle channel archival synchronization (Workspace Owner only)."""
    channel = await db.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Channel '{channel_id}' not found.",
        )
    if channel.workspace_id != owner.team_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot modify channels belonging to another workspace.",
        )

    channel.sync_enabled = payload.sync_enabled
    await db.commit()
    return {
        "channel_id": channel.id,
        "name": channel.name,
        "sync_enabled": channel.sync_enabled,
        "updated_by": owner.user_id,
    }


@router.post("/sync-now")
async def trigger_sync_now(
    request: Request,
    _: AuthenticatedUser = Depends(require_workspace_owner),
) -> dict:
    """Trigger an immediate synchronization cycle (Workspace Owner only)."""
    worker = getattr(request.app.state, "worker", None)
    if worker is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Background sync worker is not initialized.",
        )
    stats = await worker.run_once()
    return {"status": "completed", **stats}
