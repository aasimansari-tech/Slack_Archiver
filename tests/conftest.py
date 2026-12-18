"""Shared pytest fixtures for async database and FastAPI API tests."""

from collections.abc import AsyncGenerator
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.security import AuthenticatedUser, SlackAuthVerifier, get_auth_verifier
from app.db.session import Base, create_engine_from_url, get_db
from app.main import create_app


class FakeAuthVerifier(SlackAuthVerifier):
    """In-memory OAuth token verifier for testing owner vs non-owner RBAC."""

    def __init__(self) -> None:
        super().__init__(Settings())
        self.tokens: dict[str, AuthenticatedUser] = {
            "owner-token": AuthenticatedUser(
                user_id="U_OWNER",
                team_id="T123",
                is_owner=True,
                is_primary_owner=True,
                scopes=frozenset({"channels:history", "channels:read", "users:read"}),
            ),
            "member-token": AuthenticatedUser(
                user_id="U_MEMBER",
                team_id="T123",
                is_owner=False,
                is_primary_owner=False,
                scopes=frozenset({"channels:history"}),
            ),
        }

    async def verify_token(self, token: str) -> AuthenticatedUser:
        from fastapi import HTTPException, status

        user = self.tokens.get(token)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token",
            )
        return user


@pytest_asyncio.fixture
async def db_engine() -> AsyncGenerator[AsyncEngine, None]:
    """Create a fresh in-memory SQLite async engine for each test."""
    engine = create_engine_from_url("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Return an async session maker bound to the in-memory test database."""
    return async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture
async def api_client(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncClient, None]:
    """Provide an HTTPX AsyncClient wired to the FastAPI app with test overrides."""
    app = create_app()
    fake_verifier = FakeAuthVerifier()

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_auth_verifier] = lambda: fake_verifier

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        yield client
