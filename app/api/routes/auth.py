"""Slack OAuth 2.0 authentication and Workspace Owner profile endpoints."""

from urllib.parse import urlencode
from fastapi import APIRouter, Depends, HTTPException, Query, status
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import AuthenticatedUser, SlackAuthVerifier, get_auth_verifier, require_workspace_owner
from app.db.models import Workspace
from app.db.session import get_db

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.get("/slack/login")
async def slack_oauth_login(settings: Settings = Depends(get_settings)) -> dict[str, str]:
    """Generate the Slack OAuth 2.0 authorization URL."""
    if not settings.slack_client_id:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="SLACK_CLIENT_ID is not configured.",
        )
    params = urlencode(
        {
            "client_id": settings.slack_client_id,
            "scope": ",".join(settings.slack_required_scopes),
            "redirect_uri": settings.slack_redirect_uri,
        }
    )
    return {"authorization_url": f"https://slack.com/oauth/v2/authorize?{params}"}


@router.get("/slack/callback")
async def slack_oauth_callback(
    code: str = Query(..., min_length=1),
    settings: Settings = Depends(get_settings),
    verifier: SlackAuthVerifier = Depends(get_auth_verifier),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Exchange OAuth code for token, verify Workspace Owner, and register workspace."""
    if not settings.slack_client_id or not settings.slack_client_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Slack OAuth client credentials are not configured.",
        )

    async with httpx.AsyncClient(base_url=settings.slack_api_base_url, timeout=15.0) as client:
        resp = await client.post(
            "/oauth.v2.access",
            data={
                "client_id": settings.slack_client_id,
                "client_secret": settings.slack_client_secret,
                "code": code,
                "redirect_uri": settings.slack_redirect_uri,
            },
        )
        data = resp.json()

    if not data.get("ok"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"OAuth token exchange failed: {data.get('error', 'unknown')}",
        )

    bot_token = data.get("access_token", "")
    team = data.get("team") or {}
    team_id = team.get("id", "")
    team_name = team.get("name", team_id)

    user_token = (data.get("authed_user") or {}).get("access_token") or bot_token
    verified = await verifier.verify_token(user_token)
    if not (verified.is_owner or verified.is_primary_owner):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a Workspace Owner can authorize Slack Archiver.",
        )

    workspace = await db.get(Workspace, team_id)
    if workspace is None:
        workspace = Workspace(id=team_id, name=team_name, bot_token=bot_token, is_active=True)
        db.add(workspace)
    else:
        workspace.name = team_name
        workspace.bot_token = bot_token
        workspace.is_active = True
    await db.commit()

    return {
        "status": "connected",
        "workspace_id": team_id,
        "workspace_name": team_name,
        "authorized_owner": verified.user_id,
    }


@router.get("/me")
async def get_current_owner(
    owner: AuthenticatedUser = Depends(require_workspace_owner),
) -> dict:
    """Return the currently authenticated Workspace Owner profile."""
    return {
        "user_id": owner.user_id,
        "team_id": owner.team_id,
        "is_owner": owner.is_owner,
        "is_primary_owner": owner.is_primary_owner,
        "scopes": sorted(owner.scopes),
    }
