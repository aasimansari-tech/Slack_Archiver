"""Tests for token-bucket rate limiting and HTTP 429 Retry-After backoff."""

import asyncio
import httpx
import pytest

from app.ingestion.rate_limiter import TokenBucketRateLimiter
from app.ingestion.slack_client import SlackClient


@pytest.mark.asyncio
async def test_token_bucket_respects_capacity_and_429_cooldown() -> None:
    """Verify acquire consumes tokens and notify_rate_limited enforces Retry-After delay."""
    limiter = TokenBucketRateLimiter(rate_per_minute=600, capacity=2)

    await limiter.acquire()
    await limiter.acquire()

    # Trigger 429 cooldown for 0.15s
    await limiter.notify_rate_limited(0.15)
    start = asyncio.get_running_loop().time()
    await limiter.acquire()
    elapsed = asyncio.get_running_loop().time() - start

    assert elapsed >= 0.12


@pytest.mark.asyncio
async def test_slack_client_retries_on_http_429_with_retry_after() -> None:
    """Verify SlackClient backs off on HTTP 429 using Retry-After and succeeds."""
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                status_code=429,
                headers={"Retry-After": "0.05"},
                json={"ok": False, "error": "ratelimited"},
            )
        return httpx.Response(
            status_code=200,
            json={"ok": True, "messages": [{"ts": "1700000001.000100", "text": "hello"}], "has_more": False},
        )

    transport = httpx.MockTransport(handler)
    limiter = TokenBucketRateLimiter(rate_per_minute=6000)
    client = SlackClient(bot_token="xoxb-test", rate_limiter=limiter, transport=transport)

    payload = await client.fetch_channel_history(channel_id="C001")
    assert attempts == 2
    assert len(payload["messages"]) == 1
    assert payload["messages"][0]["text"] == "hello"
