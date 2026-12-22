"""Database connection management and session handling."""

import asyncio
import os
from typing import AsyncGenerator, Optional

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from sunday.core.config import settings
import logging
logger = logging.getLogger(__name__)


def configure_sqlite_engine(engine: object) -> None:
    """Enable SQLite WAL mode and 30s busy timeout to avoid concurrent write lock errors."""
    sync_eng = getattr(engine, "sync_engine", None)
    if sync_eng is None or "sqlite" not in str(getattr(sync_eng, "url", "")).lower():
        return

    @event.listens_for(sync_eng, "connect")
    def _set_sqlite_pragmas(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models."""


_engine = None
_session_factory = None
_engine_loop_id: int | None = None
_engine_loop: asyncio.AbstractEventLoop | None = None


def reset_engine() -> None:
    """Reset the engine and session factory for testing or reconfiguration."""
    global _engine, _session_factory, _engine_loop_id, _engine_loop
    old_engine = _engine
    _engine = None
    _session_factory = None
    _engine_loop_id = None
    _engine_loop = None
    if old_engine is not None:
        try:
            sync_eng = getattr(old_engine, "sync_engine", None)
            if sync_eng is not None:
                sync_eng.dispose()
        except Exception as exc:
            logger.debug("Ignored error in reset_engine: %s", exc)


def init_engine(database_url: Optional[str] = None) -> None:
    """Initialize the async engine and session factory."""
    global _engine, _session_factory, _engine_loop_id, _engine_loop
    url = database_url or settings.database_url
    if not url:
        raise ValueError("Database URL is not configured.")
    try:
        running = asyncio.get_running_loop()
        _engine_loop_id = id(running)
        _engine_loop = running
    except RuntimeError:
        _engine_loop_id = None
        _engine_loop = None
    kwargs: dict = {"echo": settings.debug}
    if "sqlite" in url.lower():
        kwargs["connect_args"] = {"timeout": 30.0}
    if os.environ.get("PYTEST_CURRENT_TEST"):
        kwargs["poolclass"] = NullPool
    else:
        kwargs["pool_pre_ping"] = True
    _engine = create_async_engine(url, **kwargs)
    configure_sqlite_engine(_engine)
    _session_factory = async_sessionmaker(
        _engine, class_=AsyncSession, expire_on_commit=False
    )


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the session factory, re-initializing if bound to a different closed loop."""
    if _session_factory is not None:
        try:
            running = asyncio.get_running_loop()
            if _engine_loop is not None and (_engine_loop is not running or _engine_loop.is_closed()):
                reset_engine()
        except RuntimeError:
            pass
    if _session_factory is None:
        init_engine()
    return _session_factory


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async session as a dependency."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def health_check() -> bool:
    """Check database connectivity."""
    from sqlalchemy import text

    factory = get_session_factory()
    async with factory() as session:
        await session.execute(text("SELECT 1"))
        return True
