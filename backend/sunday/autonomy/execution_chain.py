"""A2: Published Cross-Device Verified Execution Chain (Mobile -> Cloud -> PC Worker -> Verifier -> Memory -> Mobile)."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import threading
from typing import Any, Dict, List, Optional

from ._chain_utils import canonical_json, compute_chain_hash, connect_wal, resolve_autonomy_db


SIX_SURFACE_REQUIREMENTS = (
    "mobile_submit",
    "cloud_dispatch",
    "pc_worker_execute",
    "external_verify",
    "memory_write",
    "mobile_read",
)
# Backwards-compatible alias retained for existing callers/tests; represents all 6 canonical surfaces.
FOUR_SURFACE_REQUIREMENTS = SIX_SURFACE_REQUIREMENTS


class ExecutionChainLedger:
    """Append-only, SHA-256 hash-chained audit trail across mobile, cloud, PC worker, verifier, and memory."""

    GENESIS_HASH = "0" * 64

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = resolve_autonomy_db(db_path)
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS execution_chain_events (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id TEXT NOT NULL DEFAULT 'default',
                        task_id TEXT NOT NULL,
                        task_seq INTEGER NOT NULL,
                        correlation_id TEXT NOT NULL,
                        surface TEXT NOT NULL,
                        prev_hash TEXT NOT NULL,
                        entry_hash TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        timestamp TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS ix_exec_chain_task_seq
                        ON execution_chain_events(task_id, task_seq);
                    """
                )
                cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(execution_chain_events)").fetchall()}
                if "account_id" not in cols:
                    conn.execute("ALTER TABLE execution_chain_events ADD COLUMN account_id TEXT NOT NULL DEFAULT 'default'")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_exec_chain_correlation_id ON execution_chain_events(correlation_id)"
                )
                conn.commit()

    def record_surface_event(
        self,
        *,
        task_id: str,
        correlation_id: str,
        surface: str,
        account_id: str = "default",
        payload: Optional[Dict[str, Any]] = None,
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        ts = timestamp or datetime.now(timezone.utc).isoformat()
        tid = str(task_id).strip()
        cid = str(correlation_id).strip()
        surf = str(surface).strip().lower()
        acct = str(account_id or "default").strip() or "default"
        body = dict(payload or {})

        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                last = conn.execute(
                    "SELECT task_seq, entry_hash FROM execution_chain_events WHERE task_id = ? ORDER BY task_seq DESC LIMIT 1",
                    (tid,),
                ).fetchone()
                prev_hash = str(last["entry_hash"]) if last is not None else self.GENESIS_HASH
                task_seq = (int(last["task_seq"]) + 1) if last is not None else 1
                canonical_body = {
                    "task_id": tid,
                    "task_seq": task_seq,
                    "correlation_id": cid,
                    "surface": surf,
                    "payload": body,
                    "timestamp": ts,
                }
                entry_hash = compute_chain_hash(prev_hash, canonical_body)
                conn.execute(
                    """
                    INSERT INTO execution_chain_events(
                        account_id, task_id, task_seq, correlation_id, surface, prev_hash, entry_hash, payload_json, timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (acct, tid, task_seq, cid, surf, prev_hash, entry_hash, canonical_json(canonical_body), ts),
                )
                conn.commit()

        return {
            "account_id": acct,
            "task_id": tid,
            "task_seq": task_seq,
            "correlation_id": cid,
            "surface": surf,
            "prev_hash": prev_hash,
            "entry_hash": entry_hash,
            "payload": body,
            "timestamp": ts,
        }

    def export_chain(self, task_id: str, *, account_id: Optional[str] = None) -> Dict[str, Any]:
        tid = str(task_id).strip()
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                if account_id is not None:
                    rows = conn.execute(
                        "SELECT * FROM execution_chain_events WHERE task_id = ? AND account_id = ? ORDER BY task_seq ASC",
                        (tid, str(account_id)),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM execution_chain_events WHERE task_id = ? ORDER BY task_seq ASC",
                        (tid,),
                    ).fetchall()

        events: List[Dict[str, Any]] = []
        for r in rows:
            wrapped = json.loads(str(r["payload_json"]))
            events.append({
                "task_id": str(r["task_id"]),
                "task_seq": int(r["task_seq"]),
                "correlation_id": str(r["correlation_id"]),
                "surface": str(r["surface"]),
                "prev_hash": str(r["prev_hash"]),
                "entry_hash": str(r["entry_hash"]),
                "payload": wrapped.get("payload") or {},
                "timestamp": str(r["timestamp"]),
            })

        root_hash = events[-1]["entry_hash"] if events else self.GENESIS_HASH
        correlation_ids = sorted({e["correlation_id"] for e in events})
        export_doc = {
            "schema_version": "sunday.cross_device_chain.v2",
            "task_id": tid,
            "correlation_id": correlation_ids[0] if len(correlation_ids) == 1 else "",
            "root_hash": root_hash,
            "required_surfaces": list(SIX_SURFACE_REQUIREMENTS),
            "required_surface_count": len(SIX_SURFACE_REQUIREMENTS),
            "events": events,
        }
        verification = verify_chain_export(export_doc)
        export_doc.update(verification)
        return export_doc


def verify_chain_export(export_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Independent third-party verifier for exported cross-device execution chains."""
    events = list(export_doc.get("events") or [])
    tid = str(export_doc.get("task_id") or "")
    errors: List[str] = []

    if not events:
        return {
            "valid": False,
            "chain_valid": False,
            "correlation_consistent": False,
            "all_six_surfaces_verified": False,
            "all_four_surfaces_verified": False,
            "required_surfaces": list(SIX_SURFACE_REQUIREMENTS),
            "required_surface_count": len(SIX_SURFACE_REQUIREMENTS),
            "external_verification_passed": False,
            "timestamps_monotonic": False,
            "surfaces_present": [],
            "errors": ["empty_chain"],
        }

    expected_prev = ExecutionChainLedger.GENESIS_HASH
    prev_ts: Optional[datetime] = None
    corr_ids = set()
    surfaces_present: List[str] = []
    ext_verify_passed = False

    if "required_surface_count" in export_doc and int(export_doc["required_surface_count"]) != len(SIX_SURFACE_REQUIREMENTS):
        errors.append("inconsistent_required_surface_count")
    if "required_surfaces" in export_doc and tuple(export_doc["required_surfaces"] or []) != SIX_SURFACE_REQUIREMENTS:
        errors.append("inconsistent_required_surfaces")
    if "root_hash" in export_doc and str(export_doc.get("root_hash") or "") != str(events[-1].get("entry_hash") or ""):
        errors.append("root_hash_mismatch")

    for idx, ev in enumerate(events, start=1):
        if str(ev.get("task_id") or "") != tid:
            errors.append(f"event_{idx}_task_id_mismatch")
        if str(ev.get("prev_hash") or "") != expected_prev:
            errors.append(f"event_{idx}_prev_hash_mismatch")

        canonical_body = {
            "task_id": str(ev.get("task_id") or ""),
            "task_seq": int(ev.get("task_seq") or idx),
            "correlation_id": str(ev.get("correlation_id") or ""),
            "surface": str(ev.get("surface") or ""),
            "payload": ev.get("payload") or {},
            "timestamp": str(ev.get("timestamp") or ""),
        }
        recomputed = compute_chain_hash(expected_prev, canonical_body)
        if recomputed != str(ev.get("entry_hash") or ""):
            errors.append(f"event_{idx}_hash_mismatch")
        expected_prev = str(ev.get("entry_hash") or "")

        corr_ids.add(str(ev.get("correlation_id") or ""))
        surf = str(ev.get("surface") or "")
        surfaces_present.append(surf)
        if surf == "external_verify" and bool((ev.get("payload") or {}).get("passed")):
            ext_verify_passed = True

        try:
            cur_ts = datetime.fromisoformat(str(ev.get("timestamp") or ""))
            if prev_ts is not None and cur_ts < prev_ts:
                errors.append(f"event_{idx}_non_monotonic_timestamp")
            prev_ts = cur_ts
        except Exception:
            errors.append(f"event_{idx}_invalid_timestamp")

    chain_valid = not any("hash_mismatch" in e or "task_id_mismatch" in e for e in errors)
    correlation_consistent = len(corr_ids) == 1 and "" not in corr_ids
    timestamps_monotonic = not any("timestamp" in e for e in errors)
    all_six = all(s in surfaces_present for s in SIX_SURFACE_REQUIREMENTS)
    if not correlation_consistent:
        errors.append("inconsistent_correlation_id")
    if not all_six:
        errors.append("missing_required_surface")
    if not ext_verify_passed:
        errors.append("external_verification_not_passed")

    return {
        "valid": len(errors) == 0,
        "success": bool(ext_verify_passed and len(errors) == 0),
        "chain_valid": chain_valid,
        "correlation_consistent": correlation_consistent,
        "all_six_surfaces_verified": all_six,
        "all_four_surfaces_verified": all_six,
        "required_surfaces": list(SIX_SURFACE_REQUIREMENTS),
        "required_surface_count": len(SIX_SURFACE_REQUIREMENTS),
        "external_verification_passed": ext_verify_passed,
        "timestamps_monotonic": timestamps_monotonic,
        "surfaces_present": surfaces_present,
        "errors": errors,
    }


_chain_singleton: Optional[ExecutionChainLedger] = None


def get_execution_chain_ledger() -> ExecutionChainLedger:
    global _chain_singleton
    if _chain_singleton is None:
        _chain_singleton = ExecutionChainLedger()
    return _chain_singleton
