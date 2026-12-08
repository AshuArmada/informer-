import datetime as dt
import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import github as github_mod
from app import poller
from app.config import Settings
from app.db import Base, normalize_database_url
from app.models import ProviderSettings, SavedRepo, Snapshot
from app.provider_settings import ProviderUpdate
from app.routers import settings as settings_routes
from app.security import decrypt_token


def test_normalize_database_url_handles_neon_and_sqlite():
    pg_url, pg_args = normalize_database_url(
        "postgres://user:pass@ep-cool.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    assert pg_url == "postgresql+asyncpg://user:pass@ep-cool.us-east-2.aws.neon.tech/neondb"
    assert pg_args == {"ssl": "require"}

    sq_url, sq_args = normalize_database_url("sqlite:///./informer.db")
    assert sq_url == "sqlite+aiosqlite:///./informer.db"
    assert sq_args == {}

    vercel_sq_url, _ = normalize_database_url("sqlite+aiosqlite:///./informer.db", is_vercel=True)
    assert vercel_sq_url == "sqlite+aiosqlite:////tmp/informer.db"


@pytest.mark.asyncio
async def test_github_token_env_fallback_and_remove(tmp_path, monkeypatch):
    db_file = tmp_path / "env_token.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fernet_key = Fernet.generate_key().decode()
    test_settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{db_file}",
        secret_key=fernet_key,
        github_token="ghp_envfallback123456",
    )
    monkeypatch.setattr(github_mod, "get_settings", lambda: test_settings)
    monkeypatch.setattr(settings_routes, "get_settings", lambda: test_settings)

    async with session_factory() as db:
        status = await settings_routes.get_settings_status(db)
        assert status.configured is True
        assert status.masked_hint == "ghp_••••3456"
        client = await github_mod.get_github_client(db)
        await client.aclose()

        # Removing explicitly disables env fallback
        removed = await settings_routes.remove_token(db)
        assert removed.configured is False
        with pytest.raises(github_mod.GitHubTokenNotConfigured):
            await github_mod.get_github_client(db)

    await engine.dispose()


@pytest.mark.asyncio
async def test_sqlite_snapshots_and_provider_settings_work_without_postgres(tmp_path, monkeypatch):
    db_file = tmp_path / "test_informer.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fernet_key = Fernet.generate_key().decode()
    test_settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{db_file}",
        secret_key=fernet_key,
        poll_interval_minutes=10,
    )
    monkeypatch.setattr(settings_routes, "get_settings", lambda: test_settings)
    monkeypatch.setattr(poller, "get_settings", lambda: test_settings)
    monkeypatch.setattr("app.security.get_settings", lambda: test_settings)

    t1 = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5)
    t2 = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)

    async with session_factory() as db:
        # Provider upsert works on SQLite
        body = ProviderUpdate(
            ai_provider="gemini",
            openai_model="gpt-4.1-mini",
            gemini_model="gemini-2.5-flash",
            ollama_model="llama3.2:3b",
            ollama_base_url="http://127.0.0.1:11434",
            ai_timeout_seconds=180,
            gemini_api_key="gem-secret-123",
        )
        res = await settings_routes.update_providers(body, db)
        assert res["ai_provider"] == "gemini"
        stored_row = await db.get(ProviderSettings, 1)
        assert stored_row is not None
        assert json.loads(decrypt_token(stored_row.encrypted_payload))["gemini_api_key"] == "gem-secret-123"

        # Snapshots + saved exclusion + velocity delta work on SQLite
        db.add_all(
            [
                Snapshot(repo_full_name="a/one", stars=100, description="one", language="Python", html_url="https://github.com/a/one", captured_at=t1),
                Snapshot(repo_full_name="b/two", stars=200, description="two", language="TypeScript", html_url="https://github.com/b/two", captured_at=t1),
                Snapshot(repo_full_name="a/one", stars=125, description="one", language="Python", html_url="https://github.com/a/one", captured_at=t2),
                Snapshot(repo_full_name="b/two", stars=205, description="two", language="TypeScript", html_url="https://github.com/b/two", captured_at=t2),
                SavedRepo(repo_full_name="b/two", description="two", language="TypeScript", html_url="https://github.com/b/two", stars=205),
            ]
        )
        await db.commit()

        trending = await poller.get_trending_snapshot(db, force_refresh=False)
        assert [r["repo_full_name"] for r in trending["repos"]] == ["a/one"]
        assert trending["repos"][0]["star_delta"] == 25

    await engine.dispose()
