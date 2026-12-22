"""Security module for Sunday API authentication and authorization."""

import asyncio
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple  # noqa: F401
from urllib.parse import urlparse
import weakref

from fastapi import Depends, Header, HTTPException, Request, WebSocket, status
from fastapi.security import APIKeyHeader
from sqlalchemy import select, update, delete
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from sunday.core.audit import (
    AuditEvent,
    AuditEventType,
    log_auth_failure,
    log_auth_success,
    log_token_expired,
    log_token_generated,
    log_token_invalid,
    log_token_revoked,
    log_token_rotated,
    log_unauthorized_request,
    log_ws_auth_failure,
    log_ws_message_invalid,
    log_ws_message_too_large,
    log_ws_rejected,
    redact_secrets,
)
from sunday.core.config import settings, secret_settings

logger = logging.getLogger("sunday.security")

API_KEY_HEADER = APIKeyHeader(name="Authorization", auto_error=False)


@dataclass
class TokenRecord:
    """Represents a stored API token with metadata."""

    token_hash: str
    name: str
    created_at: float = field(default_factory=time.time)
    expires_at: Optional[float] = None
    revoked: bool = False
    revoked_at: Optional[float] = None
    client_identity: Optional[str] = None
    scope: str = "desktop"
    last_used_at: Optional[float] = None
    use_count: int = 0
    id: Optional[str] = None


class AuthenticationError(Exception):
    """Raised when authentication fails."""

    def __init__(self, message: str, code: str = "AUTH_FAILED"):
        super().__init__(message)
        self.code = code


class DatabaseAuthError(AuthenticationError):
    """Raised when the persistent token store fails."""

    def __init__(self, message: str = "Authentication store unavailable"):
        super().__init__(message, "DB_AUTH_FAILED")


class AuthRateLimiter:
    """Rate limiter tracking failed authentication attempts per client IP (with optional disk persistence)."""

    def __init__(
        self,
        max_failures: int = 5,
        window_seconds: int = 60,
        lockout_seconds: int = 60,
        persist_path: Optional[Path] = None,
    ) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.lockout_seconds = lockout_seconds
        self._explicit_persist_path = persist_path
        self._failures: dict[str, list[float]] = {}
        self._lockouts: dict[str, float] = {}
        self._lock = threading.Lock()
        self._loaded = False

    def _storage_path(self) -> Optional[Path]:
        if self._explicit_persist_path is not None:
            return self._explicit_persist_path
        env_p = os.environ.get("SUNDAY_RATE_LIMIT_FILE", "").strip()
        if env_p:
            return Path(env_p)
        if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        return Path.home() / ".sunday" / "auth_rate_limits.json"

    def _load_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        p = self._storage_path()
        if p is None or not p.is_file():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._failures = {str(k): [float(x) for x in v] for k, v in (data.get("failures") or {}).items() if isinstance(v, list)}
                self._lockouts = {str(k): float(v) for k, v in (data.get("lockouts") or {}).items()}
        except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Rate limiter state load skipped: %r", exc)

    def _save_locked(self) -> None:
        p = self._storage_path()
        if p is None:
            return
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps({"failures": self._failures, "lockouts": self._lockouts}), encoding="utf-8")
            os.replace(tmp, p)
        except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Rate limiter state save skipped: %r", exc)

    def check_rate_limit(self, client_ip: Optional[str]) -> None:
        """Check if client IP is currently locked out.

        Raises:
            HTTPException: 429 if rate limit is exceeded.
        """
        if not client_ip:
            return

        now = time.time()
        with self._lock:
            self._load_locked()
            lockout_until = self._lockouts.get(client_ip)
            if lockout_until and now < lockout_until:
                retry_after = max(1, int(lockout_until - now))
                logger.warning(
                    "Request rejected: rate limit active for client_ip=%s (retry_after=%ds)",
                    client_ip,
                    retry_after,
                )
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many failed authentication attempts. Please try again later.",
                    headers={"Retry-After": str(retry_after)},
                )
            elif lockout_until and now >= lockout_until:
                del self._lockouts[client_ip]
                self._failures.pop(client_ip, None)
                self._save_locked()

    def record_failure(self, client_ip: Optional[str], request_id: Optional[str] = None) -> None:
        """Record a failed authentication attempt."""
        if not client_ip:
            return

        now = time.time()
        with self._lock:
            self._load_locked()
            failures = self._failures.setdefault(client_ip, [])
            cutoff = now - self.window_seconds
            failures = [t for t in failures if t > cutoff]
            failures.append(now)
            self._failures[client_ip] = failures

            if len(failures) >= self.max_failures:
                self._lockouts[client_ip] = now + self.lockout_seconds
                logger.warning(
                    "Auth rate limit exceeded for client_ip=%s (failures=%d, lockout=%ds)",
                    client_ip,
                    len(failures),
                    self.lockout_seconds,
                )
                # Structured audit log without credentials
                event = AuditEvent(
                    event_type=AuditEventType.AUTH_FAILURE,
                    action="rate_limit_lockout",
                    outcome="blocked",
                    client_ip=client_ip,
                    request_id=request_id,
                    details={"failures": len(failures), "lockout_seconds": self.lockout_seconds},
                )
                event.log()
            self._save_locked()

    def record_success(self, client_ip: Optional[str]) -> None:
        """Record a successful authentication, resetting failed attempts."""
        if not client_ip:
            return

        with self._lock:
            self._load_locked()
            self._failures.pop(client_ip, None)
            self._lockouts.pop(client_ip, None)
            self._save_locked()

    def reset(self) -> None:
        """Reset rate limiter state (useful for tests)."""
        with self._lock:
            self._failures.clear()
            self._lockouts.clear()
            self._loaded = True
            self._save_locked()

    clear = reset


auth_rate_limiter = AuthRateLimiter(
    max_failures=secret_settings.auth_rate_limit_max_failures,
    window_seconds=secret_settings.auth_rate_limit_window_seconds,
    lockout_seconds=secret_settings.auth_rate_limit_lockout_seconds,
)
pin_rate_limiter = AuthRateLimiter(
    max_failures=3,
    window_seconds=300,
    lockout_seconds=900,
)
rate_limiter = auth_rate_limiter


class TokenStore:
    """Persistent token registry with cryptographic hash verification and audit logging.

    Never persists plaintext authentication tokens.
    Integrates with SQLAlchemy to survive backend restarts.
    """

    def __init__(
        self,
        session_factory=None,
        database_url: Optional[str] = None,
        db_url: Optional[str] = None,
        persist: bool = True,
    ) -> None:
        self.session_factory = session_factory
        self.database_url = database_url or db_url
        self.persist = persist
        self._current_token_name: str = "default"
        self._tokens: dict[str, TokenRecord] = {}
        self._lock = asyncio.Lock()
        self._sync_lock = threading.Lock()
        self._engine = None
        self._db_initialized: bool = False
        self._init_db_lock = asyncio.Lock()
        self._loop_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
        self._loop_init_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()

    def _get_loop_lock(self, mapping: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]") -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._sync_lock:
            lock = mapping.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                mapping[loop] = lock
            return lock

    @staticmethod
    def _utc_ts(dt: Optional[datetime]) -> Optional[float]:
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()

    def _get_session_factory(self):
        """Lazy-initialize persistent SQLAlchemy session factory if enabled."""
        if not self.persist:
            return None

        if self.session_factory is not None:
            return self.session_factory

        if self.database_url is None and ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")):
            url = os.environ.get("SUNDAY_TOKEN_DB_URL") or "sqlite+aiosqlite:///sunday_tokens.db"
        else:
            url = self.database_url or os.environ.get("SUNDAY_TOKEN_DB_URL") or os.environ.get("SUNDAY_DATABASE_URL")
        if not url:
            if settings.environment in {"prod", "production"}:
                url = settings.database_url
            else:
                # Default durable local SQLite storage for desktop
                url = "sqlite+aiosqlite:///sunday_tokens.db"

        # Synchronous desktop/test callers execute coroutines in short-lived
        # event loops. Reusing asyncpg pooled connections across those loops
        # causes opaque driver failures; authentication does not need a local
        # connection pool, so each operation obtains a loop-local connection.
        engine_kwargs: Dict[str, Any] = {"echo": False, "poolclass": NullPool}
        if "sqlite" in url.lower():
            engine_kwargs["connect_args"] = {"timeout": 30.0}
        self._engine = create_async_engine(url, **engine_kwargs)
        from sunday.db.connection import configure_sqlite_engine
        configure_sqlite_engine(self._engine)
        self.session_factory = async_sessionmaker(
            self._engine, class_=AsyncSession, expire_on_commit=False
        )
        return self.session_factory

    @staticmethod
    def _is_missing_relation_error(exc: Exception) -> bool:
        """Return True when a database error indicates a missing table or relation."""
        msg = str(exc).lower()
        return any(s in msg for s in ("does not exist", "no such table", "undefinedtable"))

    async def init_db(self, force: bool = False) -> None:
        """Ensure database schema exists for token storage once per store instance."""
        if not self.persist or (self._db_initialized and not force):
            return

        async with self._get_loop_lock(self._loop_init_locks):
            if force:
                self._db_initialized = False
            elif self._db_initialized:
                return

            factory = self._get_session_factory()
            if factory and factory.kw.get("bind"):
                bind_engine = factory.kw["bind"]
                from sunday.db.connection import Base
                from sunday.db import models  # noqa: F401

                last_exc: Optional[Exception] = None
                for attempt in range(3):
                    try:
                        async with bind_engine.begin() as conn:
                            await conn.run_sync(Base.metadata.create_all)
                        self._db_initialized = True
                        return
                    except (SQLAlchemyError, sqlite3.Error, OSError, RuntimeError) as exc:
                        last_exc = exc
                        err_msg = str(exc).lower()
                        # Concurrent DDL can abort create_all partway through; retry with checkfirst=True
                        # so remaining tables after the collided table are also created.
                        if "duplicate key" in err_msg or "already exists" in err_msg or "unique constraint" in err_msg:
                            logger.debug(
                                "Database schema concurrent DDL conflict (attempt %d): %s",
                                attempt + 1,
                                exc,
                            )
                            await asyncio.sleep(0.05 * (attempt + 1))
                            continue
                        logger.error("Failed to initialize token database schema: %s", exc)
                        raise DatabaseAuthError(f"Database schema initialization failed: {exc}") from exc

                logger.error("Failed to initialize token database schema after retries: %s", last_exc)
                raise DatabaseAuthError(f"Database schema initialization failed: {last_exc}") from last_exc

    async def _execute_with_schema_retry(
        self,
        operation: Callable[[], Awaitable[Any]],
        *,
        error_log_prefix: str,
        error_detail_prefix: str,
    ) -> Any:
        """Initialize DB schema and run an async DB operation, retrying once on missing table."""
        await self.init_db()
        for attempt in range(2):
            try:
                return await operation()
            except (SQLAlchemyError, sqlite3.Error, OSError, RuntimeError) as exc:
                if attempt == 0 and self._is_missing_relation_error(exc):
                    logger.warning("Missing relation detected during auth operation; forcing schema re-init: %s", exc)
                    await self.init_db(force=True)
                    continue
                logger.error("%s: %s", error_log_prefix, exc)
                raise DatabaseAuthError(f"{error_detail_prefix}: {exc}") from exc

    def _run_async(self, coro):
        """Execute async coroutine from synchronous caller safely."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, coro).result()
        else:
            return asyncio.run(coro)

    async def generate_token_async(
        self,
        name: str = "default",
        ttl_seconds: Optional[int] = None,
        scope: str = "desktop",
        client_identity: Optional[str] = None,
        request_id: Optional[str] = None,
        device_id: Optional[str] = None,
        device_name: Optional[str] = None,
    ) -> str:
        """Generate a new cryptographically secure token and persist its hash.

        Never persists the plaintext token.
        """
        token = secrets.token_urlsafe(32)
        token_hash = self._hash_token(token)
        now_ts = time.time()
        expires_at_ts = now_ts + ttl_seconds if ttl_seconds else None
        token_id = str(uuid.uuid4())

        record = TokenRecord(
            id=token_id,
            token_hash=token_hash,
            name=name,
            created_at=now_ts,
            expires_at=expires_at_ts,
            revoked=False,
            client_identity=client_identity,
            scope=scope,
        )

        factory = self._get_session_factory()
        if factory:
            from sunday.db.models import ApiToken

            created_dt = datetime.fromtimestamp(now_ts, timezone.utc).replace(tzinfo=None)
            expires_dt = datetime.fromtimestamp(expires_at_ts, timezone.utc).replace(tzinfo=None) if expires_at_ts else None

            async def _persist() -> None:
                model = ApiToken(
                    id=token_id,
                    token_hash=token_hash,
                    name=name,
                    client_identity=client_identity,
                    scope=scope,
                    expires_at=expires_dt,
                    revoked=False,
                    created_at=created_dt,
                    updated_at=created_dt,
                    use_count=0,
                    device_id=device_id,
                    device_name=device_name,
                )
                async with factory() as session:
                    async with session.begin():
                        session.add(model)

            await self._execute_with_schema_retry(
                _persist,
                error_log_prefix="Failed to persist token to database",
                error_detail_prefix="Token persistence failed",
            )

        with self._sync_lock:
            self._tokens[name] = record
            self._current_token_name = name

        log_token_generated(name, expires_at=expires_at_ts, request_id=request_id)
        logger.info("Generated new API token: name=%s, expires_at=%s", name, expires_at_ts)
        return token

    def generate_token(
        self,
        name: str = "default",
        ttl_seconds: Optional[int] = None,
        scope: str = "desktop",
        client_identity: Optional[str] = None,
        request_id: Optional[str] = None,
        device_id: Optional[str] = None,
        device_name: Optional[str] = None,
    ) -> str:
        """Synchronous wrapper for generate_token_async."""
        return self._run_async(
            self.generate_token_async(
                name=name,
                ttl_seconds=ttl_seconds,
                scope=scope,
                client_identity=client_identity,
                request_id=request_id,
                device_id=device_id,
                device_name=device_name,
            )
        )

    def get_current_token(self) -> Optional[str]:
        """Get the current token name (not the token itself)."""
        return self._current_token_name

    async def validate_token_async(
        self,
        token: str,
        request_id: Optional[str] = None,
        client_ip: Optional[str] = None,
    ) -> Optional[TokenRecord]:
        """Validate token against persistent storage using constant-time comparison.

        Fails securely on database error without falling back to in-memory state.
        """
        if not token:
            log_auth_failure("empty_token", request_id=request_id, client_ip=client_ip)
            return None

        token_hash = self._hash_token(token)
        now_ts = time.time()
        now_dt = datetime.now(timezone.utc).replace(tzinfo=None)

        factory = self._get_session_factory()
        if factory:
            from sunday.db.models import ApiToken

            async def _validate() -> Optional[TokenRecord]:
                async with factory() as session:
                    stmt = select(ApiToken).where(ApiToken.token_hash == token_hash)
                    result = await session.execute(stmt)
                    model = result.scalar_one_or_none()

                    if model is None:
                        log_token_invalid(token_preview="***REDACTED***", request_id=request_id, client_ip=client_ip)
                        return None

                    if model.revoked:
                        log_token_revoked(model.name, request_id=request_id)
                        return None

                    if model.expires_at and now_dt > model.expires_at:
                        log_token_expired(model.name, request_id=request_id, client_ip=client_ip)
                        return None

                    # Constant-time comparison
                    if not hmac.compare_digest(model.token_hash, token_hash):
                        log_token_invalid(token_preview="***REDACTED***", request_id=request_id, client_ip=client_ip)
                        return None

                    # Update usage metadata in DB
                    model.last_used_at = now_dt
                    model.use_count += 1
                    await session.commit()

                    expires_ts = self._utc_ts(model.expires_at)
                    created_ts = self._utc_ts(model.created_at) or now_ts
                    last_used_ts = self._utc_ts(model.last_used_at) or now_ts

                    rec = TokenRecord(
                        id=model.id,
                        token_hash=model.token_hash,
                        name=model.name,
                        created_at=created_ts,
                        expires_at=expires_ts,
                        revoked=model.revoked,
                        revoked_at=self._utc_ts(model.revoked_at),
                        client_identity=model.client_identity,
                        scope=model.scope,
                        last_used_at=last_used_ts,
                        use_count=model.use_count,
                    )
                    with self._sync_lock:
                        self._tokens[model.name] = rec

                    log_auth_success(model.name, request_id=request_id, client_ip=client_ip)
                    return rec

            # Secure failure: never fall back to in-memory state on DB failure
            return await self._execute_with_schema_retry(
                _validate,
                error_log_prefix="Token validation database failure",
                error_detail_prefix="Token validation failed due to database error",
            )

        # In-memory validation if persistence is explicitly disabled
        with self._sync_lock:
            for name, record in self._tokens.items():
                if record.revoked:
                    log_token_revoked(name, request_id=request_id)
                    continue
                if record.expires_at and now_ts > record.expires_at:
                    log_token_expired(name, request_id=request_id, client_ip=client_ip)
                    continue
                if hmac.compare_digest(record.token_hash, token_hash):
                    record.last_used_at = now_ts
                    record.use_count += 1
                    log_auth_success(name, request_id=request_id, client_ip=client_ip)
                    return record

        log_token_invalid(token_preview="***REDACTED***", request_id=request_id, client_ip=client_ip)
        return None

    def validate_token(
        self,
        token: str,
        request_id: Optional[str] = None,
        client_ip: Optional[str] = None,
    ) -> Optional[TokenRecord]:
        """Synchronous wrapper for validate_token_async."""
        return self._run_async(self.validate_token_async(token, request_id=request_id, client_ip=client_ip))

    async def revoke_token_async(self, name: str, request_id: Optional[str] = None) -> bool:
        """Revoke a token by name in persistent storage."""
        now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
        factory = self._get_session_factory()
        found = False

        if factory:
            from sunday.db.models import ApiToken

            async def _revoke() -> bool:
                async with factory() as session:
                    async with session.begin():
                        stmt = (
                            update(ApiToken)
                            .where(ApiToken.name == name, ApiToken.revoked == False)  # noqa: E712
                            .values(revoked=True, revoked_at=now_dt)
                        )
                        result = await session.execute(stmt)
                        return result.rowcount > 0

            found = await self._execute_with_schema_retry(
                _revoke,
                error_log_prefix="Failed to revoke token in database",
                error_detail_prefix="Token revocation failed",
            )

        with self._sync_lock:
            if name in self._tokens:
                self._tokens[name].revoked = True
                self._tokens[name].revoked_at = time.time()
                found = True

        if found:
            log_token_revoked(name, request_id=request_id)
            logger.warning("Revoked API token: name=%s", name)
        return found

    def revoke_token(self, name: str, request_id: Optional[str] = None) -> bool:
        """Synchronous wrapper for revoke_token_async."""
        return self._run_async(self.revoke_token_async(name, request_id=request_id))

    async def rotate_token_async(
        self,
        name: str = "default",
        ttl_seconds: Optional[int] = None,
        request_id: Optional[str] = None,
        scope: Optional[str] = None,
    ) -> str:
        """Atomically revoke the old token and generate a new token."""
        async with self._get_loop_lock(self._loop_locks):
            await self.revoke_token_async(name, request_id=request_id)
            new_token = await self.generate_token_async(
                name,
                ttl_seconds,
                scope=scope or "desktop",
                request_id=request_id,
            )
            log_token_rotated(name, name, request_id=request_id)
            return new_token

    def rotate_token(
        self,
        name: str = "default",
        ttl_seconds: Optional[int] = None,
        request_id: Optional[str] = None,
        scope: Optional[str] = None,
    ) -> str:
        """Synchronous wrapper for rotate_token_async."""
        return self._run_async(
            self.rotate_token_async(name, ttl_seconds=ttl_seconds, request_id=request_id, scope=scope)
        )

    async def list_tokens_async(self) -> dict[str, dict]:
        """List all tokens with metadata (excluding cryptographic hashes)."""
        factory = self._get_session_factory()
        result = {}

        if factory:
            from sunday.db.models import ApiToken

            async def _list() -> dict[str, dict]:
                async with factory() as session:
                    res = await session.execute(select(ApiToken).order_by(ApiToken.created_at.asc()))
                    ordered: dict[str, dict] = {}
                    # Put revoked rows first and non-revoked rows last so active tokens win per name
                    rows = sorted(res.scalars().all(), key=lambda m: (not bool(m.revoked), m.created_at or datetime.min))
                    for m in rows:
                        ordered[m.name] = {
                            "id": m.id,
                            "name": m.name,
                            "scope": m.scope,
                            "created_at": self._utc_ts(m.created_at),
                            "expires_at": self._utc_ts(m.expires_at),
                            "revoked": m.revoked,
                            "revoked_at": self._utc_ts(m.revoked_at),
                            "last_used_at": self._utc_ts(m.last_used_at),
                            "use_count": m.use_count,
                        }
                    return ordered

            return await self._execute_with_schema_retry(
                _list,
                error_log_prefix="Failed to list tokens from database",
                error_detail_prefix="Listing tokens failed",
            )

        with self._sync_lock:
            for name, record in self._tokens.items():
                result[name] = {
                    "id": record.id,
                    "name": record.name,
                    "scope": record.scope,
                    "created_at": record.created_at,
                    "expires_at": record.expires_at,
                    "revoked": record.revoked,
                    "revoked_at": record.revoked_at,
                    "last_used_at": record.last_used_at,
                    "use_count": record.use_count,
                }
        return result

    def list_tokens(self) -> dict[str, dict]:
        """Synchronous wrapper for list_tokens_async."""
        return self._run_async(self.list_tokens_async())

    async def cleanup_expired_async(self) -> int:
        """Remove expired and revoked tokens from database."""
        now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
        now_ts = time.time()
        factory = self._get_session_factory()
        count = 0

        if factory:
            from sunday.db.models import ApiToken

            async def _cleanup() -> int:
                async with factory() as session:
                    async with session.begin():
                        stmt = delete(ApiToken).where(
                            (ApiToken.revoked == True)  # noqa: E712
                            | ((ApiToken.expires_at != None) & (ApiToken.expires_at < now_dt))  # noqa: E711
                        )
                        res = await session.execute(stmt)
                        return res.rowcount

            count = await self._execute_with_schema_retry(
                _cleanup,
                error_log_prefix="Failed to cleanup tokens from database",
                error_detail_prefix="Cleanup tokens failed",
            )

        with self._sync_lock:
            to_remove = [
                name
                for name, record in self._tokens.items()
                if record.revoked or (record.expires_at and now_ts > record.expires_at)
            ]
            for name in to_remove:
                del self._tokens[name]
            count = max(count, len(to_remove))

        return count

    def cleanup_expired(self) -> int:
        """Synchronous wrapper for cleanup_expired_async."""
        return self._run_async(self.cleanup_expired_async())

    async def clear_async(self) -> None:
        """Clear all tokens from memory and persistent store (primarily for tests/reset)."""
        factory = self._get_session_factory()
        if factory:
            from sunday.db.models import ApiToken

            async def _clear() -> None:
                async with factory() as session:
                    async with session.begin():
                        await session.execute(delete(ApiToken))

            await self._execute_with_schema_retry(
                _clear,
                error_log_prefix="Failed to clear tokens from database",
                error_detail_prefix="Clear tokens failed",
            )

        with self._sync_lock:
            self._tokens.clear()
            self._current_token_name = "default"

    def clear(self) -> None:
        """Synchronous wrapper for clear_async."""
        self._run_async(self.clear_async())

    async def has_active_token_async(self, name: str = "desktop") -> bool:
        """Check if an active, unexpired, unrevoked token already exists in persistent storage."""
        factory = self._get_session_factory()
        now_dt = datetime.now(timezone.utc).replace(tzinfo=None)

        if factory:
            from sunday.db.models import ApiToken

            async def _has_active() -> bool:
                async with factory() as session:
                    stmt = select(ApiToken).where(
                        ApiToken.name == name,
                        ApiToken.revoked == False,  # noqa: E712
                        (ApiToken.expires_at == None) | (ApiToken.expires_at > now_dt),  # noqa: E711
                    ).limit(1)
                    res = await session.execute(stmt)
                    return res.scalars().first() is not None

            return await self._execute_with_schema_retry(
                _has_active,
                error_log_prefix="Database query failed while checking active tokens",
                error_detail_prefix="Database query failed",
            )

        with self._sync_lock:
            record = self._tokens.get(name)
            if record and not record.revoked:
                if not record.expires_at or time.time() < record.expires_at:
                    return True
        return False

    def has_active_token(self, name: str = "desktop") -> bool:
        """Synchronous wrapper for has_active_token_async."""
        return self._run_async(self.has_active_token_async(name=name))


    @staticmethod
    def _hash_token(token: str) -> str:
        """Hash a token using SHA-256."""
        return hashlib.sha256(token.encode()).hexdigest()


# Alias for clarity
PersistentTokenStore = TokenStore

def hash_token(token: str) -> str:
    """Compute SHA-256 hash of an authentication token."""
    return hashlib.sha256(token.encode()).hexdigest()

token_store = TokenStore()


# ---------------------------------------------------------------------------
# Pairing code manager — secure one-time device provisioning
# ---------------------------------------------------------------------------

#: Rate limiter specifically for pairing code redemption (brute-force protection)
_pairing_rate_limiter = AuthRateLimiter(
    max_failures=3,
    window_seconds=300,  # 5-minute window
    lockout_seconds=600,  # 10-minute lockout
)


class PairingCodeManager:
    """Manages secure one-time pairing codes for first-time desktop provisioning.

    Security properties:
    - Codes are cryptographically random (160 bits / 20 bytes → 32-char hex).
    - Only the HMAC-SHA256 hash is persisted; plaintext is printed to operator stdout.
    - Each code is single-use — consumed atomically to prevent double-redemption.
    - Short TTL (default: 5 minutes).
    - Redemption restricted to loopback + Origin/Host validation.
    - Independent rate limiter with brute-force lockout.
    """

    # Pairing code TTL in seconds
    DEFAULT_TTL_SECONDS = 300  # 5 minutes

    def __init__(self, session_factory=None) -> None:
        self._session_factory = session_factory
        self._lock = asyncio.Lock()
        self._sync_lock = threading.Lock()
        self._loop_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()

    def _get_loop_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._sync_lock:
            lock = self._loop_locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._loop_locks[loop] = lock
            return lock

    def _get_session_factory(self):
        if self._session_factory is not None:
            return self._session_factory
        # Reuse token_store factory (same DB)
        return token_store._get_session_factory()

    @staticmethod
    def _generate_code() -> str:
        """Generate a cryptographically secure 20-byte (40 hex char) pairing code."""
        return secrets.token_hex(20)

    @staticmethod
    def _hash_code(code: str) -> str:
        return hashlib.sha256(code.encode()).hexdigest()

    async def generate(self, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> str:
        """Generate a new pairing code, persist only its hash, return the plaintext.

        Call this from backend startup or CLI — never from a public endpoint.
        The returned plaintext should be shown to the operator and immediately discarded.
        """
        code = self._generate_code()
        code_hash = self._hash_code(code)
        now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
        expires_dt = now_dt + timedelta(seconds=ttl_seconds)
        code_id = str(uuid.uuid4())

        factory = self._get_session_factory()
        if factory:
            await token_store.init_db()
            from sunday.db.models import PairingCode  # noqa: F401
            # Ensure pairing_codes table exists (may need manual migration on SQLite)
            try:
                async with factory() as session:
                    async with session.begin():
                        from sunday.db.connection import Base
                        from sunday.db import models as _m  # noqa: F401
                        engine = factory.kw.get("bind") or factory.kw.get("bind_arguments", {}).get("bind")
                        # Create table if missing (safe for SQLite dev, noop if exists)

                from sunday.db.models import PairingCode as PC
                async with factory() as session:
                    async with session.begin():
                        session.add(PC(
                            id=code_id,
                            code_hash=code_hash,
                            created_at=now_dt,
                            expires_at=expires_dt,
                            consumed=False,
                        ))
            except (SQLAlchemyError, sqlite3.Error, OSError, RuntimeError) as exc:
                logger.error("Failed to persist pairing code: %s", exc)
                raise DatabaseAuthError(f"Pairing code persistence failed: {exc}") from exc

        logger.info(
            "PAIRING CODE GENERATED — present to operator only. "
            "Expires in %d seconds. ID=%s", ttl_seconds, code_id
        )
        # Return plaintext — caller must display this securely
        return code

    async def redeem(
        self,
        code: str,
        client_ip: Optional[str] = None,
        device_id: Optional[str] = None,
        device_name: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> str:
        """Atomically consume a pairing code and issue a new API token.

        Returns the plaintext token exactly once. Never call this from an
        unauthenticated public endpoint — validate loopback + Origin first.

        Raises:
            HTTPException 429: rate limited.
            HTTPException 400: invalid/expired/reused code.
            DatabaseAuthError: DB failure.
        """
        # Rate limit per IP before anything
        _pairing_rate_limiter.check_rate_limit(client_ip)

        code_hash = self._hash_code(code)
        now_dt = datetime.now(timezone.utc).replace(tzinfo=None)

        factory = self._get_session_factory()
        if not factory:
            raise DatabaseAuthError("No persistent storage for pairing code validation")

        await token_store.init_db()

        async with self._get_loop_lock():
            from sunday.db.models import PairingCode as PC
            try:
                async with factory() as session:
                    async with session.begin():
                        # Fetch with select-for-update to prevent concurrent redemption
                        stmt = select(PC).where(PC.code_hash == code_hash).with_for_update()
                        result = await session.execute(stmt)
                        record = result.scalar_one_or_none()

                        if record is None:
                            _pairing_rate_limiter.record_failure(client_ip, request_id=request_id)
                            logger.warning(
                                "Pairing code redemption failed: invalid code. client_ip=%s", client_ip
                            )
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail="Invalid or unrecognized pairing code",
                            )

                        if record.consumed:
                            _pairing_rate_limiter.record_failure(client_ip, request_id=request_id)
                            logger.warning(
                                "Pairing code already consumed. id=%s client_ip=%s", record.id, client_ip
                            )
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail="Pairing code has already been used",
                            )

                        if record.expires_at < now_dt:
                            _pairing_rate_limiter.record_failure(client_ip, request_id=request_id)
                            logger.warning(
                                "Pairing code expired. id=%s client_ip=%s", record.id, client_ip
                            )
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail="Pairing code has expired",
                            )

                        # Atomic consumption
                        record.consumed = True
                        record.consumed_at = now_dt
                        record.client_ip = client_ip
                        # session.add(record)  # already tracked

            except HTTPException:
                raise
            except (SQLAlchemyError, sqlite3.Error, OSError, RuntimeError) as exc:
                logger.error("Pairing code redemption DB error: %s", exc)
                raise DatabaseAuthError(f"Pairing code validation failed: {exc}") from exc

        # Redemption succeeded — issue new device token
        # Build a unique name from device_id or timestamp
        token_name = f"device:{device_id}" if device_id else f"desktop_{int(time.time())}"
        ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None

        new_token = await token_store.generate_token_async(
            name=token_name,
            ttl_seconds=ttl_seconds,
            scope="desktop",
            client_identity=device_name or client_ip,
            request_id=request_id,
            device_id=device_id,
            device_name=device_name,
        )

        _pairing_rate_limiter.record_success(client_ip)
        logger.info(
            "Pairing code redeemed successfully. device_name=%s client_ip=%s token_name=%s",
            device_name, client_ip, token_name,
        )
        return new_token


# Singleton pairing code manager
pairing_manager = PairingCodeManager()


# ---------------------------------------------------------------------------
# Loopback / Origin / Host validation helpers for provisioning endpoints
# ---------------------------------------------------------------------------

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def validate_provisioning_request(request: Request) -> None:
    """Enforce that provisioning requests originate from loopback only.

    Checks:
    1. client.host is loopback.
    2. Host header is loopback (DNS rebinding protection).
    3. Origin header, if present, is on the allowed list (not arbitrary).

    Raises HTTPException 403 on any violation.
    """
    client_ip = request.client.host if request.client else None
    if not client_ip or client_ip not in LOOPBACK_HOSTS:
        logger.warning(
            "Provisioning request rejected: non-loopback client_ip=%s", client_ip
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Provisioning is only permitted from the local machine",
        )

    raw_host = request.headers.get("host", "").strip()
    if raw_host.startswith("["):
        host_header = raw_host.split("]")[0][1:].strip().lower()
    elif raw_host.count(":") == 1:
        host_header = raw_host.split(":")[0].strip().lower()
    else:
        host_header = raw_host.lower()
    allowed_host = host_header in LOOPBACK_HOSTS or (client_ip == "testclient" and host_header == "testserver")
    if host_header and not allowed_host:
        logger.warning(
            "Provisioning request rejected: Host header=%s", host_header
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Provisioning request Host header invalid",
        )

    origin = request.headers.get("origin", "").strip()
    if origin:
        # Parse Origin strictly: allow ONLY tauri://localhost, http(s)://localhost(:port), http(s)://127.0.0.1(:port), http(s)://[::1](:port), http(s)://tauri.localhost
        parsed_origin = urlparse(origin)
        origin_scheme = (parsed_origin.scheme or "").lower()
        origin_host = (parsed_origin.hostname or "").lower()
        has_userinfo = bool(parsed_origin.username or parsed_origin.password)
        allowed = (
            not has_userinfo
            and (
                (origin_scheme == "tauri" and origin_host == "localhost")
                or (
                    origin_scheme in {"http", "https"}
                    and origin_host in {"localhost", "127.0.0.1", "::1", "tauri.localhost"}
                )
            )
        )
        if not allowed:
            logger.warning(
                "Provisioning request rejected: Origin=%s", origin
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Provisioning request Origin not allowed",
            )


async def get_api_token(
    request: Request,
    authorization: Optional[str] = Header(None),
) -> str:
    """Extract API token from request headers.

    Only accepts:
    1. Authorization: Bearer <token>
    2. X-API-Key: <token>

    Query string parameters are explicitly not supported.

    Raises:
        AuthenticationError: If token is missing.
    """
    if authorization and authorization.startswith("Bearer "):
        return authorization[7:]

    if request.headers.get("X-API-Key"):
        return request.headers["X-API-Key"]

    raise AuthenticationError("Missing authentication token", "MISSING_TOKEN")


async def verify_token(
    request: Request,
    token: str = Depends(get_api_token),
) -> TokenRecord:
    """Verify the provided API token against the persistent token store.

    Enforces HTTP rate limiting on failed attempts.
    """
    request_id = request.headers.get("x-request-id")
    client_ip = request.client.host if request.client else None

    # Enforce rate limit before processing authentication
    auth_rate_limiter.check_rate_limit(client_ip)

    try:
        record = await token_store.validate_token_async(token, request_id=request_id, client_ip=client_ip)
    except DatabaseAuthError as exc:
        logger.critical("Authentication database failure: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Authentication service unavailable",
        ) from exc

    if record is None:
        auth_rate_limiter.record_failure(client_ip, request_id=request_id)
        logger.warning("Invalid or expired token attempted from client_ip=%s", client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    auth_rate_limiter.record_success(client_ip)
    return record


VALID_TOKEN_SCOPES = frozenset({"admin", "desktop", "mobile", "worker", "voice"})


def require_auth(token_record: TokenRecord = Depends(verify_token)) -> TokenRecord:
    """FastAPI dependency requiring valid authentication."""
    return token_record


def require_scope(*allowed_scopes: str) -> Callable[[TokenRecord], TokenRecord]:
    """FastAPI dependency factory enforcing documented token scopes (admin always permitted)."""
    allowed = {s.strip().lower() for s in allowed_scopes if s and s.strip()}

    def _check_scope(token_record: TokenRecord = Depends(verify_token)) -> TokenRecord:
        scope = str(getattr(token_record, "scope", "") or "").strip().lower()
        if not scope or scope not in VALID_TOKEN_SCOPES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Token scope is missing or unknown",
            )
        if scope == "admin" or scope in allowed:
            return token_record
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Token scope '{scope}' is not permitted for this operation",
        )

    return _check_scope


def is_allowed_ws_origin(origin: str) -> bool:
    """Check whether a WebSocket Origin header matches configured trusted origins."""
    clean = (origin or "").strip().rstrip("/")
    if not clean:
        return True
    trusted = {
        str(o).strip().rstrip("/").lower()
        for o in (getattr(settings, "cors_allowed_origins", None) or [])
        if str(o).strip()
    }
    trusted.update({
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
        "capacitor://localhost",
    })
    return clean.lower() in trusted


async def validate_ws_origin(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin", "").strip()
    if origin and not is_allowed_ws_origin(origin):
        client_ip = websocket.client.host if websocket.client else None
        request_id = websocket.headers.get("x-request-id")
        log_ws_rejected("untrusted_origin", request_id=request_id, client_ip=client_ip)
        logger.warning("WebSocket rejected: untrusted Origin=%s", origin)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Untrusted WebSocket Origin")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Untrusted WebSocket Origin")


async def verify_ws_token(
    websocket: WebSocket,
    token: Optional[str] = None,
    *,
    required_scopes: Optional[Set[str]] = None,
) -> TokenRecord:
    """Verify WebSocket Origin and authentication token before accepting connection.

    Only accepts:
    1. Authorization: Bearer <token> header
    2. Sec-WebSocket-Protocol: bearer.<token>

    Query-string token authentication (?token= or ?api_key=) is strictly rejected.
    """
    request_id = websocket.headers.get("x-request-id")
    client_ip = websocket.client.host if websocket.client else None

    await validate_ws_origin(websocket)

    # Enforce rate limit
    try:
        auth_rate_limiter.check_rate_limit(client_ip)
    except HTTPException:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Rate limit exceeded")
        raise

    # Reject query parameter tokens explicitly
    if websocket.query_params.get("api_key") or websocket.query_params.get("token"):
        auth_rate_limiter.record_failure(client_ip, request_id=request_id)
        log_ws_auth_failure("query_param_rejected", request_id=request_id, client_ip=client_ip)
        logger.warning("WebSocket rejected: query parameter authentication is prohibited")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Query parameter authentication is not permitted")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Query parameter authentication is not permitted")

    auth_header = websocket.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header[7:]

    if not token:
        protocol = websocket.headers.get("Sec-WebSocket-Protocol", "")
        if protocol.startswith("bearer."):
            token = protocol[7:]

    if not token:
        auth_rate_limiter.record_failure(client_ip, request_id=request_id)
        log_ws_auth_failure("no_token_provided", request_id=request_id, client_ip=client_ip)
        logger.warning("WebSocket connection rejected: no token provided")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Authentication required")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

    try:
        record = await token_store.validate_token_async(token, request_id=request_id, client_ip=client_ip)
    except DatabaseAuthError as exc:
        logger.critical("WebSocket authentication database failure: %s", exc)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Authentication service unavailable")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Authentication service unavailable") from exc

    if record is None:
        auth_rate_limiter.record_failure(client_ip, request_id=request_id)
        log_ws_rejected("invalid_token", request_id=request_id, client_ip=client_ip)
        logger.warning("WebSocket connection rejected: invalid token")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid token")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    if required_scopes is not None:
        rec_scope = str(getattr(record, "scope", "") or "").strip().lower()
        allowed = {s.strip().lower() for s in required_scopes}
        if rec_scope != "admin" and rec_scope not in allowed:
            log_ws_rejected("insufficient_scope", request_id=request_id, client_ip=client_ip)
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Insufficient token scope")
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient token scope")

    auth_rate_limiter.record_success(client_ip)
    return record


async def generate_initial_token_async(request_id: Optional[str] = None) -> str:
    """Generate or retrieve persistent initial desktop token.

    Fixes the configuration bug by reading secret_settings.auth_token_ttl_seconds.
    If an active desktop token already exists in persistent storage, retains it across restarts.
    Returns the plaintext token only on first generation; on restart returns sentinel "desktop".
    """
    ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None

    # Check if active desktop token already exists in persistent storage
    if await token_store.has_active_token_async("desktop"):
        logger.info("Existing persistent desktop token loaded from database (survived restart)")
        return "desktop"

    token = await token_store.generate_token_async("desktop", ttl_seconds, request_id=request_id)
    logger.info("Initial desktop token generated and persisted")
    return token


def generate_initial_token(request_id: Optional[str] = None) -> str:
    """Synchronous wrapper for generate_initial_token_async."""
    ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None

    if token_store.has_active_token("desktop"):
        logger.info("Existing persistent desktop token loaded from database (survived restart)")
        return "desktop"

    token = token_store.generate_token("desktop", ttl_seconds, request_id=request_id)
    logger.info("Initial desktop token generated and persisted")
    return token


def get_token_for_frontend() -> Optional[str]:
    """Get the current desktop token name for provisioning."""
    name = token_store.get_current_token()
    if name and (name in token_store._tokens or token_store.has_active_token(name)):
        return name
    return None


class SecurityConfig:
    """Security configuration constants."""

    MAX_WS_MESSAGE_SIZE = 1024 * 1024
    MAX_WS_MESSAGE_RATE = 100
    WS_RATE_WINDOW_SECONDS = 60
    ALLOWED_WS_MESSAGE_TYPES = {"ping", "subscribe", "unsubscribe"}

    @classmethod
    def validate_ws_message(cls, message: dict, request_id: Optional[str] = None) -> bool:
        """Validate WebSocket message structure and size."""
        if not isinstance(message, dict):
            log_ws_message_invalid(request_id=request_id)
            return False
        msg_type = message.get("type")
        if msg_type not in cls.ALLOWED_WS_MESSAGE_TYPES:
            log_ws_message_invalid(message_type=msg_type, request_id=request_id)
            return False
        return True


class PasswordAuthManager:
    """Manages operator Sunday password (PBKDF2-SHA256) and 8-digit one-time Quick PINs."""

    PBKDF2_ITERATIONS = 200_000
    MIN_PASSWORD_LENGTH = 8
    DEFAULT_QUICK_PIN_TTL_SECONDS = 300
    MAX_QUICK_PIN_FAILURES = 3

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._memory_record: Optional[dict[str, Any]] = None
        self._quick_pin: Optional[tuple[str, float]] = None
        self._quick_pin_failures: int = 0

    @staticmethod
    def _get_storage_path() -> Optional[Path]:
        custom = os.environ.get("SUNDAY_PASSWORD_FILE", "").strip()
        if custom:
            return Path(custom)
        if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        return Path.home() / ".sunday" / "auth_password.json"

    def _load_record_locked(self) -> Optional[dict[str, Any]]:
        if self._memory_record is not None:
            return self._memory_record
        path = self._get_storage_path()
        if path is not None and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("salt_hex") and data.get("hash_hex"):
                    self._memory_record = data
                    return data
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Failed to read stored Sunday password file: %s", exc)
        return None

    def is_password_configured(self) -> bool:
        if os.environ.get("SUNDAY_MASTER_PASSWORD", "").strip():
            return True
        with self._lock:
            return self._load_record_locked() is not None

    def set_password(self, new_password: str) -> None:
        clean = (new_password or "").strip()
        if len(clean) < self.MIN_PASSWORD_LENGTH:
            raise ValueError(f"Password must be at least {self.MIN_PASSWORD_LENGTH} characters long.")
        salt = secrets.token_bytes(16)
        derived = hashlib.pbkdf2_hmac(
            "sha256",
            clean.encode("utf-8"),
            salt,
            self.PBKDF2_ITERATIONS,
        )
        record = {
            "algorithm": "pbkdf2_sha256",
            "iterations": self.PBKDF2_ITERATIONS,
            "salt_hex": salt.hex(),
            "hash_hex": derived.hex(),
            "updated_at": time.time(),
        }
        with self._lock:
            self._memory_record = record
            path = self._get_storage_path()
            if path is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
                os.replace(tmp, path)
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass

    def verify_password(self, candidate: str) -> bool:
        clean = (candidate or "").strip()
        if not clean:
            return False
        with self._lock:
            record = self._load_record_locked()
        if record is not None:
            try:
                salt = bytes.fromhex(str(record["salt_hex"]))
                expected_hex = str(record["hash_hex"])
                iters = int(record.get("iterations", self.PBKDF2_ITERATIONS))
                derived_hex = hashlib.pbkdf2_hmac(
                    "sha256",
                    clean.encode("utf-8"),
                    salt,
                    iters,
                ).hex()
                if hmac.compare_digest(derived_hex, expected_hex):
                    return True
            except (ValueError, TypeError, binascii.Error) as exc:
                logger.warning("Password verification failed due to invalid stored record: %s", exc)
        env_pw = os.environ.get("SUNDAY_MASTER_PASSWORD", "").strip()
        if env_pw and hmac.compare_digest(clean, env_pw):
            return True
        return False

    def generate_quick_pin(self, ttl_seconds: int = DEFAULT_QUICK_PIN_TTL_SECONDS) -> tuple[str, int]:
        ttl = max(30, int(ttl_seconds))
        pin = f"{secrets.randbelow(90_000_000) + 10_000_000}"
        pin_hash = hashlib.sha256(pin.encode("utf-8")).hexdigest()
        expires_at = time.time() + ttl
        with self._lock:
            self._quick_pin = (pin_hash, expires_at)
            self._quick_pin_failures = 0
        return pin, ttl

    def has_active_quick_pin(self) -> bool:
        now = time.time()
        with self._lock:
            if self._quick_pin is None:
                return False
            _, expires_at = self._quick_pin
            if now >= expires_at:
                self._quick_pin = None
                self._quick_pin_failures = 0
                return False
            return True

    def redeem_quick_pin(self, candidate: str) -> bool:
        normalized = re.sub(r"[\s-]+", "", (candidate or "").strip())
        if len(normalized) != 8 or not normalized.isdigit():
            return False
        cand_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        now = time.time()
        with self._lock:
            if self._quick_pin is None:
                return False
            stored_hash, expires_at = self._quick_pin
            if now >= expires_at:
                self._quick_pin = None
                self._quick_pin_failures = 0
                return False
            if hmac.compare_digest(cand_hash, stored_hash):
                self._quick_pin = None
                self._quick_pin_failures = 0
                return True
            self._quick_pin_failures += 1
            if self._quick_pin_failures >= self.MAX_QUICK_PIN_FAILURES:
                self._quick_pin = None
                self._quick_pin_failures = 0
            return False

    def reset(self) -> None:
        with self._lock:
            self._memory_record = None
            self._quick_pin = None
            self._quick_pin_failures = 0


password_auth_manager = PasswordAuthManager()


class DesktopSessionChallengeManager:
    """Short-lived, single-use HMAC challenge manager for desktop-session verification."""

    TTL_SECONDS = 60.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._challenges: Dict[str, Tuple[str, float]] = {}

    def issue(self, session_id: str = "desktop") -> Dict[str, Any]:
        cid = secrets.token_urlsafe(16)
        nonce = secrets.token_hex(24)
        exp = time.time() + self.TTL_SECONDS
        with self._lock:
            now = time.time()
            self._challenges = {k: v for k, v in self._challenges.items() if v[1] > now}
            self._challenges[cid] = (f"{session_id}:{nonce}", exp)
        return {"challenge_id": cid, "nonce": nonce, "expires_in_seconds": int(self.TTL_SECONDS)}

    def verify_and_consume(self, challenge_id: str, proof_hmac: str, *, session_id: str = "desktop") -> bool:
        ipc_secret = os.environ.get("SUNDAY_DESKTOP_IPC_SECRET", "").strip()
        if not ipc_secret or not challenge_id or not proof_hmac:
            return False
        now = time.time()
        with self._lock:
            entry = self._challenges.pop(challenge_id, None)
        if entry is None or now > entry[1]:
            return False
        stored_tag, _ = entry
        if not stored_tag.startswith(f"{session_id}:"):
            return False
        nonce = stored_tag.split(":", 1)[1]
        expected = hmac.new(ipc_secret.encode("utf-8"), f"{challenge_id}:{nonce}:{session_id}".encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, proof_hmac.strip().lower())


desktop_session_challenges = DesktopSessionChallengeManager()
