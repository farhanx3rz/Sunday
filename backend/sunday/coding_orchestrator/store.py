"""Durable SQLite WAL store for coding orchestrator workspaces and dispatch receipts."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Dict, List, Optional, Tuple

from .models import DispatchResult, WorkspaceSession


def _pid_alive(pid: Optional[int]) -> bool:
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class CodingWorkspaceStore:
    """Thread-safe SQLite WAL store for CodingWorkspaceOrchestrator durability."""

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        raw = db_path or os.environ.get("SUNDAY_CODING_STORE_PATH") or (
            Path(__file__).resolve().parents[3] / "sunday_coding_workspaces.db"
        )
        self.db_path = Path(raw)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS coding_workspaces (
                        workspace_id TEXT PRIMARY KEY,
                        account_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        repo_path TEXT NOT NULL,
                        sandbox_mode TEXT NOT NULL DEFAULT 'governed_local',
                        session_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_coding_ws_account ON coding_workspaces(account_id)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS coding_dispatch_receipts (
                        workspace_id TEXT NOT NULL,
                        request_id TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        receipt_json TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (workspace_id, request_id)
                    )
                    """
                )
                conn.commit()

    def save_workspace(self, session: WorkspaceSession) -> None:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(session.to_dict(), ensure_ascii=False)
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO coding_workspaces (
                        workspace_id, account_id, name, repo_path, sandbox_mode, session_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(workspace_id) DO UPDATE SET
                        account_id = excluded.account_id,
                        name = excluded.name,
                        repo_path = excluded.repo_path,
                        sandbox_mode = excluded.sandbox_mode,
                        session_json = excluded.session_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        session.workspace_id,
                        session.account_id,
                        session.name,
                        session.repo_path,
                        session.sandbox_mode,
                        payload,
                        session.created_at,
                        now,
                    ),
                )
                conn.commit()

    def load_all_workspaces(self) -> List[WorkspaceSession]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute("SELECT session_json FROM coding_workspaces ORDER BY created_at DESC").fetchall()
        out: List[WorkspaceSession] = []
        for r in rows:
            try:
                out.append(WorkspaceSession.from_dict(json.loads(r["session_json"])))
            except Exception:
                continue
        return out

    def delete_workspace(self, workspace_id: str, account_id: Optional[str] = None) -> bool:
        with self._lock:
            with self._connect() as conn:
                if account_id is not None:
                    cur = conn.execute(
                        "DELETE FROM coding_workspaces WHERE workspace_id = ? AND account_id = ?",
                        (workspace_id, account_id),
                    )
                else:
                    cur = conn.execute(
                        "DELETE FROM coding_workspaces WHERE workspace_id = ?",
                        (workspace_id,),
                    )
                conn.execute("DELETE FROM coding_dispatch_receipts WHERE workspace_id = ?", (workspace_id,))
                conn.commit()
                return cur.rowcount > 0

    def save_receipt(self, account_id: str, receipt: DispatchResult) -> None:
        payload = json.dumps(receipt.to_dict(), ensure_ascii=False)
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO coding_dispatch_receipts (workspace_id, request_id, account_id, receipt_json)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(workspace_id, request_id) DO UPDATE SET
                        receipt_json = excluded.receipt_json
                    """,
                    (receipt.workspace_id, receipt.request_id, account_id, payload),
                )
                conn.commit()

    def load_all_receipts(self) -> Dict[Tuple[str, str], DispatchResult]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute("SELECT workspace_id, request_id, receipt_json FROM coding_dispatch_receipts").fetchall()
        out: Dict[Tuple[str, str], DispatchResult] = {}
        for r in rows:
            try:
                out[(str(r["workspace_id"]), str(r["request_id"]))] = DispatchResult.from_dict(
                    json.loads(r["receipt_json"])
                )
            except Exception:
                continue
        return out

    def reconcile_on_startup(self) -> List[WorkspaceSession]:
        """Load persisted workspaces and mark stale 'running' panes as 'interrupted'."""
        sessions = self.load_all_workspaces()
        for sess in sessions:
            changed = False
            for pane in sess.panes.values():
                if pane.status == "running" and not _pid_alive(pane.pid):
                    pane.status = "interrupted"
                    pane.pid = None
                    pane.error = "backend_restarted_process_reconciled"
                    pane.output_lines.append("[recovery] Process interrupted by backend restart; no blind relaunch.")
                    changed = True
            if changed:
                self.save_workspace(sess)
        return sessions
