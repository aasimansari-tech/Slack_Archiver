"""Tests for FastAPI endpoints: health, OAuth RBAC, message extraction, and export."""

import json
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Channel, Message, SyncCheckpoint, Workspace


@pytest.mark.asyncio
async def test_health_endpoint(api_client: AsyncClient) -> None:
    """Verify /health returns status ok and zero initial counts."""
    resp = await api_client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["archived_messages"] == 0


@pytest.mark.asyncio
async def test_dashboard_and_demo_seed(api_client: AsyncClient) -> None:
    """Verify GET / serves the web dashboard and /api/v1/demo/seed populates sample data."""
    page = await api_client.get("/")
    assert page.status_code == 200
    assert "Slack Archiver" in page.text

    seed = await api_client.post("/api/v1/demo/seed")
    assert seed.status_code == 200
    assert seed.json()["messages_added"] == 5


@pytest.mark.asyncio
async def test_owner_rbac_and_extraction_and_export(
    api_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify Workspace Owner RBAC, time-range message extraction, and JSON/CSV export."""
    async with session_factory() as session:
        session.add(Workspace(id="T123", name="Acme", bot_token="xoxb-test", is_active=True))
        session.add(Channel(id="C001", workspace_id="T123", name="engineering", sync_enabled=True))
        session.add(SyncCheckpoint(channel_id="C001", status="idle", last_saved_ts="1700000200.000000"))
        session.add_all([
            Message(
                workspace_id="T123",
                channel_id="C001",
                ts="1700000100.000000",
                ts_epoch=1700000100.0,
                user_id="U_OWNER",
                text="Deploy started",
                raw_json='{"ts":"1700000100.000000"}',
            ),
            Message(
                workspace_id="T123",
                channel_id="C001",
                ts="1700000200.000000",
                ts_epoch=1700000200.0,
                user_id="U_MEMBER",
                text="Database migration complete",
                raw_json='{"ts":"1700000200.000000"}',
            ),
        ])
        await session.commit()

    # 1. Missing token -> 401
    unauth = await api_client.patch("/api/v1/channels/C001/sync", json={"sync_enabled": False})
    assert unauth.status_code == 401

    # 2. Non-owner token -> 403
    non_owner = await api_client.patch(
        "/api/v1/channels/C001/sync",
        json={"sync_enabled": False},
        headers={"Authorization": "Bearer member-token"},
    )
    assert non_owner.status_code == 403

    # 3. Workspace Owner token -> 200
    owner_ok = await api_client.patch(
        "/api/v1/channels/C001/sync",
        json={"sync_enabled": False},
        headers={"Authorization": "Bearer owner-token"},
    )
    assert owner_ok.status_code == 200
    assert owner_ok.json()["sync_enabled"] is False

    # 4. Custom Extraction API with time-range and query filter
    msg_resp = await api_client.get(
        "/api/v1/messages",
        params={"channel_id": "C001", "start_ts": "1700000150", "query": "migration"},
    )
    assert msg_resp.status_code == 200
    msg_data = msg_resp.json()
    assert msg_data["total"] == 1
    assert msg_data["items"][0]["text"] == "Database migration complete"

    # 5. Export JSON (Workspace Owner only)
    json_export = await api_client.get(
        "/api/v1/export",
        params={"format": "json", "channel_id": "C001"},
        headers={"Authorization": "Bearer owner-token"},
    )
    assert json_export.status_code == 200
    exported_items = json.loads(json_export.text)
    assert len(exported_items) == 2

    # 6. Export CSV (Workspace Owner only)
    csv_export = await api_client.get(
        "/api/v1/export",
        params={"format": "csv", "channel_id": "C001"},
        headers={"Authorization": "Bearer owner-token"},
    )
    assert csv_export.status_code == 200
    assert "workspace_id,channel_id,ts,user_id,text" in csv_export.text
    assert "Deploy started" in csv_export.text
