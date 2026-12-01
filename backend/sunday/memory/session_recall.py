"""SQLite FTS5 cross-session conversation recall and extractive session summarization."""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


class SessionRecallStore:
    """BM25 full-text search across past conversation turns with per-account isolation."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS session_turns_fts USING fts5(
                    session_id UNINDEXED,
                    account_id UNINDEXED,
                    role UNINDEXED,
                    content,
                    summary,
                    timestamp UNINDEXED,
                    tokenize='porter unicode61'
                )
                """
            )
            self._conn.commit()

    def index_turn(
        self,
        account_id: str,
        session_id: str,
        role: str,
        content: str,
        summary: str = "",
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        ts = timestamp or datetime.now(timezone.utc).isoformat()
        clean_acc = str(account_id or "default").strip()
        clean_sess = str(session_id or "default").strip()
        clean_role = str(role or "user").strip()
        clean_content = str(content or "").strip()
        clean_summary = str(summary or "").strip()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO session_turns_fts(session_id, account_id, role, content, summary, timestamp)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (clean_sess, clean_acc, clean_role, clean_content, clean_summary, ts),
            )
            self._conn.commit()
            rowid = cur.lastrowid
        return {
            "rowid": rowid,
            "session_id": clean_sess,
            "account_id": clean_acc,
            "role": clean_role,
            "timestamp": ts,
        }

    @staticmethod
    def _sanitize_fts_query(query: str) -> str:
        tokens = ["".join(ch for ch in tok if ch.isalnum() or ch in ("_", "-")) for tok in (query or "").split()]
        tokens = [t for t in tokens if t]
        if not tokens:
            return ""
        return " OR ".join(f'"{t}"' for t in tokens)

    def search(
        self,
        account_id: str,
        query: str,
        *,
        limit: int = 10,
        session_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        fts_q = self._sanitize_fts_query(query)
        if not fts_q:
            return []
        acc = str(account_id or "default").strip()
        sql = (
            "SELECT session_id, account_id, role, content, summary, timestamp, "
            "snippet(session_turns_fts, 3, '[', ']', '...', 18) AS snippet, "
            "bm25(session_turns_fts) AS rank "
            "FROM session_turns_fts "
            "WHERE session_turns_fts MATCH ? AND account_id = ?"
        )
        params: List[Any] = [fts_q, acc]
        if session_id:
            sql += " AND session_id = ?"
            params.append(str(session_id).strip())
        sql += " ORDER BY rank ASC LIMIT ?"
        params.append(max(1, min(100, int(limit))))

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [
            {
                "session_id": row["session_id"],
                "role": row["role"],
                "content": row["content"],
                "summary": row["summary"],
                "snippet": row["snippet"],
                "timestamp": row["timestamp"],
                "bm25_score": float(row["rank"]),
            }
            for row in rows
        ]

    def summarize_session(self, account_id: str, session_id: str) -> Dict[str, Any]:
        acc = str(account_id or "default").strip()
        sess = str(session_id or "").strip()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT role, content, summary, timestamp
                FROM session_turns_fts
                WHERE account_id = ? AND session_id = ?
                ORDER BY rowid ASC
                """,
                (acc, sess),
            ).fetchall()
        if not rows:
            return {
                "session_id": sess,
                "turn_count": 0,
                "summary": "",
                "highlights": [],
            }
        highlights: List[str] = []
        for r in rows:
            text = (r["summary"] or r["content"] or "").strip()
            if text:
                highlights.append(f"[{r['role']}] {text[:160]}")
        summary_text = " | ".join(highlights[:5])
        return {
            "session_id": sess,
            "turn_count": len(rows),
            "summary": summary_text,
            "highlights": highlights[:8],
            "last_timestamp": rows[-1]["timestamp"],
        }


_recall_singleton: Optional[SessionRecallStore] = None
_recall_lock = threading.Lock()


def get_session_recall_store() -> SessionRecallStore:
    global _recall_singleton
    with _recall_lock:
        if _recall_singleton is None:
            is_test = "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
            if is_test:
                _recall_singleton = SessionRecallStore(":memory:")
            else:
                home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or "."
                _recall_singleton = SessionRecallStore(Path(home) / ".sunday" / "session_recall.db")
        return _recall_singleton
