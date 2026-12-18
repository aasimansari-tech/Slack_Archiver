# Slack Archiver: High-Throughput Asynchronous Data Persistence Engine

An automated, headless background synchronization system built with **Python**, **FastAPI**, and **SQLAlchemy (SQLite / PostgreSQL)** to archive Slack workspace messages beyond the free-tier 10,000-message visibility limit.

## Key Capabilities

- **Rate-Limited Data Ingestion Pipeline (`app/ingestion/rate_limiter.py`, `app/ingestion/slack_client.py`)**
  - Precision-tuned async token-bucket rate limiter (default 50 requests/minute for Slack Tier 4).
  - Queue-based async workers pulling up to 1,000 messages per request.
  - Automatic `HTTP 429 Too Many Requests` handling using the `Retry-After` header.
- **Incremental Syncing & Resilient Failure Recovery (`app/ingestion/worker.py`, `app/db/models.py`)**
  - Stateful delta-extraction using `[T_last_saved, T_current]` time-series bounds and cursor pagination.
  - Persists `next_cursor` on every page in `sync_checkpoints` so interrupted runs resume cleanly without duplicates.
- **Enterprise Access Controls (`app/core/security.py`, `app/api/routes/auth.py`)**
  - OAuth 2.0 verification checking Slack user profiles so only confirmed **Workspace Owners** can toggle channel synchronization or export data.
- **Custom Extraction REST API & Data Portability (`app/api/routes/messages.py`, `app/api/routes/export.py`)**
  - Query and filter archived messages by channel, user, text, and time range (`start_ts` / `end_ts`).
  - Export archived channel records to structured **JSON** or **CSV**.

## Quick Start (VS Code)

1. **Create & activate a virtual environment** inside `SDE/P1`:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Configure environment variables**:
   ```powershell
   Copy-Item .env.example .env
   ```
   - By default, it uses local SQLite (`sqlite+aiosqlite:///./slack_archiver.db`) so it runs immediately with zero external database setup.
   - To use PostgreSQL, set `DATABASE_URL="postgresql+asyncpg://user:pass@localhost:5432/slack_archiver"`.
   - Add your `SLACK_BOT_TOKEN` (and `SLACK_CLIENT_ID` / `SLACK_CLIENT_SECRET` for OAuth 2.0) when ready to connect a live Slack workspace.

3. **Run the server**:
   ```powershell
   uvicorn app.main:app --reload --reload-dir app
   ```
   Open interactive API docs at `http://127.0.0.1:8000/docs`.

4. **Run the test suite**:
   ```powershell
   pytest -v
   ```

## API Endpoints

| Method | Endpoint | Access | Description |
| --- | --- | --- | --- |
| `GET` | `/health` | Public | Service health, DB counts, and worker status |
| `GET` | `/api/v1/auth/slack/login` | Public | Get Slack OAuth 2.0 authorization URL |
| `GET` | `/api/v1/auth/slack/callback` | Owner | Exchange OAuth code & register workspace |
| `GET` | `/api/v1/auth/me` | Owner | Inspect verified Workspace Owner profile |
| `GET` | `/api/v1/channels` | Public | List channels and `SyncCheckpoint` status |
| `PATCH` | `/api/v1/channels/{id}/sync` | Owner | Enable/disable sync for a channel |
| `POST` | `/api/v1/channels/sync-now` | Owner | Trigger an immediate sync cycle |
| `GET` | `/api/v1/messages` | Public | Query/filter messages by time range & text |
| `GET` | `/api/v1/export` | Owner | Download archived messages as `json` or `csv` |
