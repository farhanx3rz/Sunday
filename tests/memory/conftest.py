"""Test fixtures and harness for the Sunday Durable Memory Subsystem."""

from __future__ import annotations

import asyncio
from typing import AsyncGenerator, Generator
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from sunday.db.connection import Base
from sunday.intelligence.model_gateway import ModelGateway
from sunday.memory.models import (
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryRelation,
)


ACCOUNT_A = "11111111-1111-4111-a111-111111111111"
ACCOUNT_B = "22222222-2222-4222-b222-222222222222"
OWNER_1 = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
OWNER_2 = "bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb"


@pytest_asyncio.fixture
async def async_engine() -> AsyncGenerator[AsyncEngine, None]:
    """In-memory SQLite async engine configured with foreign key enforcement."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    yield engine

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)

    await engine.dispose()


@pytest_asyncio.fixture
async def async_session(async_engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    """Async session bound to the in-memory SQLite engine."""
    session_factory = async_sessionmaker(
        async_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with session_factory() as session:
        yield session


@pytest.fixture
def sync_session() -> Generator[Session, None, None]:
    """Synchronous SQLite session with foreign key enforcement for sync lifecycle tests."""
    from sqlalchemy import create_engine

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_maker = sessionmaker(bind=engine, expire_on_commit=False)
    session = session_maker()

    yield session

    session.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def model_gateway() -> ModelGateway:
    """Configured ModelGateway using deterministic fallback in test mode."""
    return ModelGateway()
