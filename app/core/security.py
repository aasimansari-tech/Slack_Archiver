"""OAuth 2.0 token verification and Workspace Owner RBAC enforcement."""

from dataclasses import dataclass, field
from fastapi import Depends, HTTPException, Header, status
import httpx

from app.core.config import Settings, get_settings


@dataclass(frozen=True)
class AuthenticatedUser:
    """Represents a verified Slack user and their workspace ownership status."""

    user_id: str
    team_id: str
    is_owner: bool
    is_primary_owner: bool = False
    scopes: frozenset[str] = field(default_factory=frozenset)


class SlackAuthVerifier:
    """Verifies Slack OAuth 2.0 tokens and checks Workspace Owner permissions."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def verify_token(self, token: str) -> AuthenticatedUser:
        """Call Slack auth.test and users.info to verify token, scopes, and owner role."""
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(
            base_url=self._settings.slack_api_base_url,
            timeout=10.0,
        ) as client:
            auth_resp = await client.post("/auth.test", headers=headers)
            auth_data = auth_resp.json()
            if not auth_data.get("ok"):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=f"Invalid Slack OAuth token: {auth_data.get('error', 'unauthorized')}",
                )

            raw_scopes = auth_resp.headers.get("X-OAuth-Scopes", "")
            scopes = frozenset(s.strip() for s in raw_scopes.split(",") if s.strip())
            user_id = auth_data.get("user_id", "")
            team_id = auth_data.get("team_id", "")

            if not user_id or not team_id:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Token does not identify a Slack user and workspace.",
                )

            user_resp = await client.get(
                "/users.info",
                headers=headers,
                params={"user": user_id},
            )
            user_data = user_resp.json()
            if not user_data.get("ok"):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=f"Unable to fetch user profile: {user_data.get('error', 'unknown')}",
                )

            user_obj = user_data.get("user", {})
            return AuthenticatedUser(
                user_id=user_id,
                team_id=team_id,
                is_owner=bool(user_obj.get("is_owner", False)),
                is_primary_owner=bool(user_obj.get("is_primary_owner", False)),
                scopes=scopes,
            )


def get_auth_verifier(settings: Settings = Depends(get_settings)) -> SlackAuthVerifier:
    """Provide the SlackAuthVerifier dependency (overrideable in tests)."""
    return SlackAuthVerifier(settings)


def _extract_bearer_token(
    authorization: str | None = Header(default=None),
    x_slack_token: str | None = Header(default=None),
) -> str:
    """Extract OAuth token from Authorization Bearer header or X-Slack-Token."""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if token:
            return token
    if x_slack_token and x_slack_token.strip():
        return x_slack_token.strip()
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing OAuth 2.0 Bearer token.",
    )


async def require_workspace_owner(
    token: str = Depends(_extract_bearer_token),
    verifier: SlackAuthVerifier = Depends(get_auth_verifier),
) -> AuthenticatedUser:
    """Enforce that the caller is an authenticated Slack Workspace Owner."""
    user = await verifier.verify_token(token)
    if not (user.is_owner or user.is_primary_owner):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Workspace Owner permissions are required for this operation.",
        )
    return user
