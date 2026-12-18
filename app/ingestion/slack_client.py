"""Async Slack Web API client wrapped with token-bucket rate limiting and 429 handling."""

from typing import Any
import httpx

from app.ingestion.rate_limiter import TokenBucketRateLimiter


class SlackAPIError(Exception):
    """Raised when the Slack Web API returns ok=false or an unexpected HTTP error."""


class SlackClient:
    """Async Slack API client with Tier 4 rate-limiting and Retry-After backoff."""

    def __init__(
        self,
        bot_token: str,
        rate_limiter: TokenBucketRateLimiter,
        base_url: str = "https://slack.com/api",
        max_retries: int = 5,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._bot_token = bot_token
        self._rate_limiter = rate_limiter
        self._base_url = base_url
        self._max_retries = max_retries
        self._transport = transport

    async def _request(self, method: str, endpoint: str, **kwargs: Any) -> dict[str, Any]:
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {self._bot_token}"

        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=30.0,
            transport=self._transport,
        ) as client:
            for attempt in range(self._max_retries + 1):
                await self._rate_limiter.acquire()
                resp = await client.request(method, endpoint, headers=headers, **kwargs)

                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("Retry-After", "1"))
                    await self._rate_limiter.notify_rate_limited(retry_after)
                    if attempt == self._max_retries:
                        raise SlackAPIError(
                            f"Slack rate limit exceeded after {self._max_retries} retries"
                        )
                    continue

                resp.raise_for_status()
                payload = resp.json()
                if not payload.get("ok"):
                    error = payload.get("error", "unknown_error")
                    if error == "ratelimited" and attempt < self._max_retries:
                        retry_after = float(resp.headers.get("Retry-After", "1"))
                        await self._rate_limiter.notify_rate_limited(retry_after)
                        continue
                    raise SlackAPIError(f"Slack API error on {endpoint}: {error}")
                return payload

        raise SlackAPIError(f"Exhausted retries calling {endpoint}")

    async def list_channels(
        self,
        cursor: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Fetch public/private channels visible to the bot."""
        params: dict[str, Any] = {
            "types": "public_channel,private_channel",
            "limit": limit,
            "exclude_archived": "false",
        }
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", "/conversations.list", params=params)

    async def fetch_channel_history(
        self,
        channel_id: str,
        oldest: str | None = None,
        latest: str | None = None,
        cursor: str | None = None,
        limit: int = 1000,
    ) -> dict[str, Any]:
        """Fetch a page of channel message history within [oldest, latest]."""
        params: dict[str, Any] = {
            "channel": channel_id,
            "limit": limit,
            "inclusive": "false",
        }
        if oldest:
            params["oldest"] = oldest
        if latest:
            params["latest"] = latest
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", "/conversations.history", params=params)
