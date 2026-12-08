import asyncio
from collections.abc import AsyncIterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.config import get_settings


def normalize_database_url(raw_url: str, *, is_vercel: bool = False) -> tuple[str, dict]:
    """Normalize Postgres/SQLite URLs for SQLAlchemy async drivers."""
    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]
    elif url.startswith("sqlite://") and not url.startswith("sqlite+aiosqlite://"):
        url = "sqlite+aiosqlite://" + url[len("sqlite://") :]

    # Vercel's deployment directory (/var/task) is read-only; only /tmp is writable.
    if is_vercel and url.startswith("sqlite+aiosqlite://") and ":memory:" not in url and not url.startswith("sqlite+aiosqlite:////tmp/"):
        url = "sqlite+aiosqlite:////tmp/informer.db"

    connect_args: dict = {}
    if url.startswith("postgresql+asyncpg://"):
        parts = urlsplit(url)
        query_items = parse_qsl(parts.query, keep_blank_values=True)
        filtered: list[tuple[str, str]] = []
        for key, value in query_items:
            lowered = key.lower()
            if lowered == "sslmode":
                if value.lower() in ("require", "verify-ca", "verify-full"):
                    connect_args["ssl"] = "require"
            elif lowered == "channel_binding":
                continue
            else:
                filtered.append((key, value))
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(filtered), parts.fragment))

    return url, connect_args


settings = get_settings()
_db_url, _connect_args = normalize_database_url(settings.database_url, is_vercel=settings.is_vercel)
_is_sqlite = _db_url.startswith("sqlite+aiosqlite://")

_engine_kwargs: dict = {"echo": False, "connect_args": _connect_args}
if settings.is_vercel and not _is_sqlite:
    _engine_kwargs["poolclass"] = NullPool

engine = create_async_engine(_db_url, **_engine_kwargs)

if _is_sqlite:
    @event.listens_for(engine.sync_engine, "connect")
    def _configure_sqlite(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        if ":memory:" not in _db_url:
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

async_session_factory = async_sessionmaker(engine, expire_on_commit=False)

_schema_lock = asyncio.Lock()
_schema_ready = False


class Base(DeclarativeBase):
    pass


async def ensure_schema() -> None:
    """Ensure database tables exist (idempotent; enables zero-setup SQLite and serverless Postgres)."""
    global _schema_ready
    if _schema_ready:
        return
    async with _schema_lock:
        if _schema_ready:
            return
        from app import models  # noqa: F401
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        _schema_ready = True


async def get_db() -> AsyncIterator[AsyncSession]:
    await ensure_schema()
    async with async_session_factory() as session:
        yield session
