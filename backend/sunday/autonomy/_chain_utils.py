"""Shared SQLite WAL and deterministic SHA-256 hash-chain helpers."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Dict


DEFAULT_AUTONOMY_DB = str(
    Path(__file__).resolve().parents[3] / "autonomy_trust.db"
)


def resolve_autonomy_db(db_path: str | None = None) -> str:
    """Resolve SQLite path for autonomy ledgers with env override for isolation/tests."""
    chosen = (db_path or os.environ.get("SUNDAY_AUTONOMY_DB") or DEFAULT_AUTONOMY_DB).strip()
    parent = os.path.dirname(os.path.abspath(chosen))
    if parent:
        os.makedirs(parent, exist_ok=True)
    return chosen


def connect_wal(db_path: str) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode and generous busy timeout."""
    conn = sqlite3.connect(db_path, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def canonical_json(data: Any) -> str:
    """Deterministic canonical JSON serialization for reproducible SHA-256 chain hashes."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def compute_chain_hash(prev_hash: str, payload: Dict[str, Any]) -> str:
    """Compute SHA-256 hash binding prev_hash to canonicalized payload."""
    body = f"{prev_hash}|{canonical_json(payload)}"
    return hashlib.sha256(body.encode("utf-8")).hexdigest()
