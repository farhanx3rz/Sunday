"""A1: Earned Autonomy with a Published, Tamper-Evident Trust Ledger."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import IntEnum
import json
import threading
from typing import Any, Dict, List, Optional, Tuple
import uuid

from ._chain_utils import canonical_json, compute_chain_hash, connect_wal, resolve_autonomy_db


class AutonomyLevel(IntEnum):
    """Per-category earned autonomy levels (L0..L3)."""

    L0 = 0  # Strictly ask / blocked without explicit approval
    L1 = 1  # Supervised (default starting tier for standard categories)
    L2 = 2  # Earned Autonomy (low-friction execution within verified bounds)
    L3 = 3  # High-Trust Earned Autonomy


_DEFAULT_CATEGORIES: Tuple[str, ...] = (
    "files_mutation",
    "browser_actions",
    "desktop_control",
    "code_and_tests",
    "system_commands",
)


@dataclass
class VerifiedOutcomeRecord:
    """One verified outcome event per mutating tool/task invocation."""

    category: str
    verification_passed: bool
    tool_id: str = "unknown"
    task_id: str = ""
    invocation_id: str = ""
    consequential: bool = True
    approval_outcome: str = "none"  # approved | rejected | auto | none
    replan_triggered: bool = False
    duplicate_side_effect: bool = False
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    record_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    evidence: Dict[str, Any] = field(default_factory=dict)

    def outcome_score(self) -> float:
        if self.duplicate_side_effect or not self.verification_passed or self.approval_outcome == "rejected":
            return 0.0
        if self.replan_triggered:
            return 0.75
        return 1.0

    def is_clean(self) -> bool:
        return (
            bool(self.verification_passed)
            and not bool(self.duplicate_side_effect)
            and str(self.approval_outcome or "none").lower() != "rejected"
            and not bool(self.replan_triggered)
        )


def _compute_decayed_score(scores_oldest_first: List[float], *, window: int = 20, decay: float = 0.92) -> float:
    recent = scores_oldest_first[-window:]
    if not recent:
        return 0.0
    total_w = 0.0
    weighted_sum = 0.0
    n = len(recent)
    for idx, val in enumerate(recent):
        age = (n - 1) - idx
        w = decay ** age
        weighted_sum += w * float(val)
        total_w += w
    return round(weighted_sum / max(1e-9, total_w), 4)


def _evaluate_step(
    level: AutonomyLevel,
    clean_streak: int,
    scores: List[float],
    rec: VerifiedOutcomeRecord,
) -> Tuple[AutonomyLevel, int, Optional[str]]:
    """Pure state-transition function so third parties can deterministically replay outcomes."""
    scores.append(rec.outcome_score())
    window_score = _compute_decayed_score(scores)
    reason: Optional[str] = None
    new_level = level
    new_streak = clean_streak + 1 if rec.is_clean() else 0

    # Fast-demote hard caps (never averaged out)
    if rec.duplicate_side_effect:
        if level != AutonomyLevel.L0:
            new_level = AutonomyLevel.L0
        reason = "duplicate_side_effect"
    elif (not rec.verification_passed) and rec.consequential:
        if level == AutonomyLevel.L3:
            new_level = AutonomyLevel.L1
        elif level == AutonomyLevel.L2:
            new_level = AutonomyLevel.L1
        elif level == AutonomyLevel.L1:
            new_level = AutonomyLevel.L0
        reason = "consequential_verification_failure"
    elif str(rec.approval_outcome or "").lower() == "rejected":
        if level >= AutonomyLevel.L2:
            new_level = AutonomyLevel(int(level) - 1)
        elif level == AutonomyLevel.L1:
            new_level = AutonomyLevel.L0
        reason = "user_rejection"
    elif not rec.verification_passed and level >= AutonomyLevel.L2:
        new_level = AutonomyLevel.L1
        reason = "verification_failure"

    # Slow-graduate asymmetry (only when clean and not demoted)
    if reason is None and rec.is_clean():
        if level == AutonomyLevel.L0 and new_streak >= 5 and window_score >= 0.85:
            new_level = AutonomyLevel.L1
            reason = "graduated_L0_to_L1"
        elif level == AutonomyLevel.L1 and new_streak >= 10 and window_score >= 0.90:
            new_level = AutonomyLevel.L2
            reason = "graduated_L1_to_L2"
        elif level == AutonomyLevel.L2 and new_streak >= 20 and window_score >= 0.95:
            new_level = AutonomyLevel.L3
            reason = "graduated_L2_to_L3"

    return new_level, new_streak, reason


class EarnedAutonomyLedger:
    """SQLite-backed earned autonomy tracker with append-only hash-chained ledger."""

    WINDOW_SIZE = 20
    DECAY = 0.92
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
                    CREATE TABLE IF NOT EXISTS autonomy_categories (
                        category TEXT PRIMARY KEY,
                        account_id TEXT NOT NULL DEFAULT 'default',
                        level INTEGER NOT NULL DEFAULT 1,
                        score REAL NOT NULL DEFAULT 0.0,
                        sample_size INTEGER NOT NULL DEFAULT 0,
                        clean_streak INTEGER NOT NULL DEFAULT 0,
                        post_grad_total INTEGER NOT NULL DEFAULT 0,
                        post_grad_failures INTEGER NOT NULL DEFAULT 0,
                        last_transition_reason TEXT DEFAULT '',
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS autonomy_outcomes (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        record_id TEXT UNIQUE NOT NULL,
                        account_id TEXT NOT NULL DEFAULT 'default',
                        category TEXT NOT NULL,
                        tool_id TEXT NOT NULL,
                        task_id TEXT NOT NULL,
                        invocation_id TEXT NOT NULL,
                        verification_passed INTEGER NOT NULL,
                        consequential INTEGER NOT NULL,
                        approval_outcome TEXT NOT NULL,
                        replan_triggered INTEGER NOT NULL,
                        duplicate_side_effect INTEGER NOT NULL,
                        outcome_score REAL NOT NULL,
                        timestamp TEXT NOT NULL,
                        evidence_json TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS ix_autonomy_outcomes_cat_seq
                        ON autonomy_outcomes(category, seq);
                    CREATE TABLE IF NOT EXISTS autonomy_ledger (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id TEXT NOT NULL DEFAULT 'default',
                        category TEXT NOT NULL,
                        entry_type TEXT NOT NULL,
                        prev_hash TEXT NOT NULL,
                        entry_hash TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        timestamp TEXT NOT NULL
                    );
                    """
                )
                for tbl in ("autonomy_categories", "autonomy_outcomes", "autonomy_ledger"):
                    cols = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                    if "account_id" not in cols:
                        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN account_id TEXT NOT NULL DEFAULT 'default'")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_autonomy_outcomes_acct_inv ON autonomy_outcomes(account_id, invocation_id)"
                )
                now = datetime.now(timezone.utc).isoformat()
                for cat in _DEFAULT_CATEGORIES:
                    conn.execute(
                        "INSERT OR IGNORE INTO autonomy_categories(category, account_id, level, score, sample_size, clean_streak, updated_at) VALUES (?, 'default', 1, 0.0, 0, 0, ?)",
                        (cat, now),
                    )
                conn.commit()

    def _append_ledger_locked(
        self,
        conn: Any,
        *,
        category: str,
        entry_type: str,
        payload: Dict[str, Any],
        timestamp: str,
    ) -> Dict[str, Any]:
        row = conn.execute("SELECT entry_hash FROM autonomy_ledger ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = str(row["entry_hash"]) if row is not None else self.GENESIS_HASH
        canonical_payload = {
            "category": category,
            "entry_type": entry_type,
            "payload": payload,
            "timestamp": timestamp,
        }
        entry_hash = compute_chain_hash(prev_hash, canonical_payload)
        payload_json = canonical_json(canonical_payload)
        cur = conn.execute(
            "INSERT INTO autonomy_ledger(category, entry_type, prev_hash, entry_hash, payload_json, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (category, entry_type, prev_hash, entry_hash, payload_json, timestamp),
        )
        return {
            "seq": int(cur.lastrowid),
            "category": category,
            "entry_type": entry_type,
            "prev_hash": prev_hash,
            "entry_hash": entry_hash,
            "payload": payload,
            "timestamp": timestamp,
        }

    def _ensure_category_locked(self, conn: Any, category: str) -> Any:
        row = conn.execute("SELECT * FROM autonomy_categories WHERE category = ?", (category,)).fetchone()
        if row is None:
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "INSERT INTO autonomy_categories(category, level, score, sample_size, clean_streak, updated_at) VALUES (?, 1, 0.0, 0, 0, ?)",
                (category, now),
            )
            row = conn.execute("SELECT * FROM autonomy_categories WHERE category = ?", (category,)).fetchone()
        return row

    def record_outcome(
        self,
        rec: VerifiedOutcomeRecord,
        *,
        account_id: str = "default",
        verification_status: str = "passed",
    ) -> Dict[str, Any]:
        cat = str(rec.category or "general").strip().lower() or "general"
        acct = str(account_id or "default").strip() or "default"
        ver_status_norm = str(verification_status or "passed").strip().lower()
        effective_verified = bool(rec.verification_passed) and (ver_status_norm == "passed")
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                if rec.invocation_id:
                    dup = conn.execute(
                        "SELECT record_id, category, outcome_score FROM autonomy_outcomes WHERE account_id = ? AND invocation_id = ? LIMIT 1",
                        (acct, rec.invocation_id),
                    ).fetchone()
                    if dup is not None:
                        cat_row = self._ensure_category_locked(conn, cat)
                        return {
                            "record_id": str(dup["record_id"]),
                            "category": str(dup["category"]),
                            "level": int(cat_row["level"]),
                            "deduplicated": True,
                            "outcome_score": float(dup["outcome_score"]),
                        }
                cat_row = self._ensure_category_locked(conn, cat)
                cur_level = AutonomyLevel(int(cat_row["level"]))
                clean_streak = int(cat_row["clean_streak"])
                sample_size = int(cat_row["sample_size"]) + 1
                post_grad_total = int(cat_row["post_grad_total"])
                post_grad_failures = int(cat_row["post_grad_failures"])

                if cur_level >= AutonomyLevel.L2:
                    post_grad_total += 1
                    if not effective_verified or rec.duplicate_side_effect:
                        post_grad_failures += 1

                hist_rows = conn.execute(
                    "SELECT outcome_score FROM autonomy_outcomes WHERE category = ? AND account_id = ? ORDER BY seq ASC",
                    (cat, acct),
                ).fetchall()
                scores = [float(r["outcome_score"]) for r in hist_rows]

                if ver_status_norm != "passed" and rec.verification_passed:
                    # Unverified / skipped outcomes must NEVER increment streaks or graduate autonomy
                    eff_rec = VerifiedOutcomeRecord(
                        record_id=rec.record_id,
                        category=rec.category,
                        verification_passed=False,
                        tool_id=rec.tool_id,
                        task_id=rec.task_id,
                        invocation_id=rec.invocation_id,
                        consequential=rec.consequential,
                        approval_outcome=rec.approval_outcome,
                        replan_triggered=rec.replan_triggered,
                        duplicate_side_effect=rec.duplicate_side_effect,
                        timestamp=rec.timestamp,
                        evidence={**dict(rec.evidence or {}), "verification_status": ver_status_norm},
                    )
                    o_score = 0.0
                    new_level, new_streak, trans_reason = cur_level, clean_streak, ""
                else:
                    eff_rec = rec
                    o_score = eff_rec.outcome_score()
                    new_level, new_streak, trans_reason = _evaluate_step(cur_level, clean_streak, list(scores), eff_rec)

                new_score = _compute_decayed_score(scores + [o_score], window=self.WINDOW_SIZE, decay=self.DECAY)

                conn.execute(
                    """
                    INSERT INTO autonomy_outcomes(
                        record_id, account_id, category, tool_id, task_id, invocation_id,
                        verification_passed, consequential, approval_outcome,
                        replan_triggered, duplicate_side_effect, outcome_score,
                        timestamp, evidence_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        eff_rec.record_id,
                        acct,
                        cat,
                        eff_rec.tool_id,
                        eff_rec.task_id,
                        eff_rec.invocation_id,
                        int(bool(eff_rec.verification_passed)),
                        int(bool(eff_rec.consequential)),
                        str(eff_rec.approval_outcome or "none").lower(),
                        int(bool(eff_rec.replan_triggered)),
                        int(bool(eff_rec.duplicate_side_effect)),
                        o_score,
                        eff_rec.timestamp,
                        canonical_json(eff_rec.evidence),
                    ),
                )

                outcome_entry = self._append_ledger_locked(
                    conn,
                    category=cat,
                    entry_type="outcome",
                    payload={
                        "account_id": acct,
                        "record_id": eff_rec.record_id,
                        "tool_id": eff_rec.tool_id,
                        "task_id": eff_rec.task_id,
                        "verification_passed": bool(eff_rec.verification_passed),
                        "verification_status": ver_status_norm,
                        "consequential": bool(eff_rec.consequential),
                        "approval_outcome": str(eff_rec.approval_outcome or "none").lower(),
                        "replan_triggered": bool(eff_rec.replan_triggered),
                        "duplicate_side_effect": bool(eff_rec.duplicate_side_effect),
                        "outcome_score": o_score,
                    },
                    timestamp=eff_rec.timestamp,
                )

                transition_entry = None
                last_reason = str(cat_row["last_transition_reason"] or "")
                if new_level != cur_level:
                    trigger_rows = conn.execute(
                        "SELECT record_id FROM autonomy_outcomes WHERE category = ? ORDER BY seq DESC LIMIT 10",
                        (cat,),
                    ).fetchall()
                    last_reason = trans_reason or ("graduated" if new_level > cur_level else "demoted")
                    transition_entry = self._append_ledger_locked(
                        conn,
                        category=cat,
                        entry_type="transition",
                        payload={
                            "from_level": int(cur_level),
                            "to_level": int(new_level),
                            "reason": last_reason,
                            "window_score": new_score,
                            "sample_size": sample_size,
                            "clean_streak": new_streak,
                            "trigger_record_ids": [str(r["record_id"]) for r in reversed(trigger_rows)],
                        },
                        timestamp=rec.timestamp,
                    )

                conn.execute(
                    """
                    UPDATE autonomy_categories
                    SET level = ?, score = ?, sample_size = ?, clean_streak = ?,
                        post_grad_total = ?, post_grad_failures = ?,
                        last_transition_reason = ?, updated_at = ?
                    WHERE category = ?
                    """,
                    (
                        int(new_level),
                        new_score,
                        sample_size,
                        new_streak,
                        post_grad_total,
                        post_grad_failures,
                        last_reason,
                        rec.timestamp,
                        cat,
                    ),
                )
                conn.commit()

        return {
            "category": cat,
            "previous_level": int(cur_level),
            "level": int(new_level),
            "level_label": f"L{int(new_level)}",
            "score": new_score,
            "sample_size": sample_size,
            "clean_streak": new_streak,
            "transition": transition_entry,
            "outcome_entry_hash": outcome_entry["entry_hash"],
        }

    def demote_category(
        self,
        category: str,
        *,
        target_level: Optional[int] = None,
        actor: str = "user",
        reason: str = "manual_demotion",
    ) -> Dict[str, Any]:
        cat = str(category or "general").strip().lower()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                row = self._ensure_category_locked(conn, cat)
                cur_level = int(row["level"])
                next_level = max(0, cur_level - 1) if target_level is None else max(0, min(3, int(target_level)))
                if next_level > cur_level:
                    raise ValueError(f"Cannot demote '{cat}' upward from L{cur_level} to L{next_level}")
                entry = self._append_ledger_locked(
                    conn,
                    category=cat,
                    entry_type="manual_demotion",
                    payload={
                        "from_level": cur_level,
                        "to_level": next_level,
                        "actor": actor,
                        "reason": reason,
                    },
                    timestamp=now,
                )
                conn.execute(
                    "UPDATE autonomy_categories SET level = ?, clean_streak = 0, last_transition_reason = ?, updated_at = ? WHERE category = ?",
                    (next_level, reason, now, cat),
                )
                conn.commit()
        return {
            "category": cat,
            "from_level": cur_level,
            "level": next_level,
            "level_label": f"L{next_level}",
            "reason": reason,
            "entry_hash": entry["entry_hash"],
        }

    def kill_switch(self, *, actor: str = "kill_switch", reason: str = "emergency_kill_switch") -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        demoted: List[Dict[str, Any]] = []
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                rows = conn.execute("SELECT category, level FROM autonomy_categories ORDER BY category ASC").fetchall()
                for row in rows:
                    cat = str(row["category"])
                    cur_level = int(row["level"])
                    entry = self._append_ledger_locked(
                        conn,
                        category=cat,
                        entry_type="kill_switch_demote",
                        payload={
                            "from_level": cur_level,
                            "to_level": 0,
                            "actor": actor,
                            "reason": reason,
                        },
                        timestamp=now,
                    )
                    conn.execute(
                        "UPDATE autonomy_categories SET level = 0, clean_streak = 0, last_transition_reason = ?, updated_at = ? WHERE category = ?",
                        (reason, now, cat),
                    )
                    demoted.append({"category": cat, "from_level": cur_level, "to_level": 0, "entry_hash": entry["entry_hash"]})
                conn.commit()
        return {"engaged": True, "demoted_count": len(demoted), "categories": demoted}

    def ingest_canonical_event(self, event: Any) -> Dict[str, Any]:
        """Authoritative server-side ingestion from canonical ExecutionEvent."""
        ver_status = getattr(getattr(event, "verification_status", None), "value", str(getattr(event, "verification_status", "not_verified"))).lower()
        ex_status = getattr(getattr(event, "execution_status", None), "value", str(getattr(event, "execution_status", "failed"))).lower()
        cat_raw = str(getattr(event, "capability_id", None) or getattr(event, "tool_id", None) or "general")
        cat_map = {
            "files.operations": "files_mutation",
            "browser.automation": "browser_automation",
            "desktop.automation": "desktop_ops",
            "vision.perception": "desktop_ops",
            "system.core_tools": "code_patch",
            "research.web_intelligence": "research",
        }
        mapped_cat = cat_map.get(cat_raw, "general")
        rec = VerifiedOutcomeRecord(
            category=mapped_cat,
            verification_passed=(ver_status == "passed" and ex_status == "completed"),
            tool_id=str(getattr(event, "tool_id", None) or cat_raw),
            task_id=str(getattr(event, "task_id", None) or ""),
            invocation_id=str(getattr(event, "invocation_id", None) or getattr(event, "event_id", "")),
            consequential=True,
            approval_outcome=str(getattr(event, "approval_outcome", "not_required") or "not_required"),
            replan_triggered=int(getattr(event, "retry_count", 0) or 0) > 0,
            duplicate_side_effect=False,
            evidence={"event_id": str(getattr(event, "event_id", "")), "source_component": str(getattr(event, "source_component", ""))},
        )
        return self.record_outcome(
            rec,
            account_id=str(getattr(event, "account_id", "default") or "default"),
            verification_status=ver_status,
        )

    def reset_category(self, category: str = "all", *, level: int = 1, account_id: str = "default") -> Dict[str, Any]:
        """Reset one or all categories to a known baseline level (e.g. L1)."""
        now = datetime.now(timezone.utc).isoformat()
        target_lvl = max(0, min(3, int(level)))
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                if category.strip().lower() == "all":
                    cats = [str(r["category"]) for r in conn.execute("SELECT category FROM autonomy_categories").fetchall()]
                else:
                    cats = [str(category).strip().lower()]
                    self._ensure_category_locked(conn, cats[0])
                for cat in cats:
                    conn.execute("DELETE FROM autonomy_outcomes WHERE category = ?", (cat,))
                    self._append_ledger_locked(
                        conn,
                        category=cat,
                        entry_type="reset",
                        payload={"to_level": target_lvl, "reason": "reset"},
                        timestamp=now,
                    )
                    conn.execute(
                        "UPDATE autonomy_categories SET level = ?, score = 0.0, sample_size = 0, clean_streak = 0, post_grad_total = 0, post_grad_failures = 0, last_transition_reason = 'reset', updated_at = ? WHERE category = ?",
                        (target_lvl, now, cat),
                    )
                conn.commit()
        return {"reset": True, "categories": cats, "level": target_lvl}

    def graduate_category(self, category: str, *, actor: str = "system") -> Dict[str, Any]:
        """Idempotently graduate a category one tier if eligible; thread-safe against concurrent calls."""
        cat = str(category or "general").strip().lower()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                row = self._ensure_category_locked(conn, cat)
                cur_level = int(row["level"])
                streak = int(row["clean_streak"])
                score = float(row["score"])
                if cur_level >= 3:
                    return {"category": cat, "level": cur_level, "already_graduated": True}
                req_streak = {0: 5, 1: 10, 2: 20}.get(cur_level, 10)
                req_score = {0: 0.85, 1: 0.90, 2: 0.95}.get(cur_level, 0.90)
                if streak < req_streak or score < req_score:
                    return {
                        "category": cat,
                        "level": cur_level,
                        "graduated": False,
                        "already_graduated": False,
                        "reason": f"Not eligible: streak={streak}/{req_streak}, score={score:.2f}/{req_score:.2f}",
                    }
                next_level = cur_level + 1
                entry = self._append_ledger_locked(
                    conn,
                    category=cat,
                    entry_type="transition",
                    payload={
                        "from_level": cur_level,
                        "to_level": next_level,
                        "reason": "manual_or_api_graduation",
                        "actor": actor,
                    },
                    timestamp=now,
                )
                conn.execute(
                    "UPDATE autonomy_categories SET level = ?, last_transition_reason = 'graduated', updated_at = ? WHERE category = ?",
                    (next_level, now, cat),
                )
                conn.commit()
        return {
            "category": cat,
            "from_level": cur_level,
            "level": next_level,
            "graduated": True,
            "already_graduated": False,
            "entry_hash": entry["entry_hash"],
        }

    def verify_chain(self) -> Dict[str, Any]:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                rows = conn.execute("SELECT * FROM autonomy_ledger ORDER BY seq ASC").fetchall()
        expected_prev = self.GENESIS_HASH
        for r in rows:
            if str(r["prev_hash"]) != expected_prev:
                return {"valid": False, "entries": len(rows), "broken_seq": int(r["seq"]), "reason": "prev_hash_mismatch"}
            payload_obj = json.loads(str(r["payload_json"]))
            recomputed = compute_chain_hash(expected_prev, payload_obj)
            if recomputed != str(r["entry_hash"]):
                return {"valid": False, "entries": len(rows), "broken_seq": int(r["seq"]), "reason": "entry_hash_mismatch"}
            expected_prev = str(r["entry_hash"])
        return {"valid": True, "entries": len(rows), "head_hash": expected_prev}

    def reproduce_transitions(self, category: str) -> Dict[str, Any]:
        """Re-derive all category transitions directly from raw ledger events & outcomes."""
        cat = str(category or "general").strip().lower()
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                ledger_rows = conn.execute(
                    "SELECT * FROM autonomy_ledger WHERE category = ? ORDER BY seq ASC",
                    (cat,),
                ).fetchall()

        level = AutonomyLevel.L1
        streak = 0
        scores: List[float] = []
        reproduced: List[Dict[str, Any]] = []
        recorded_transitions: List[Dict[str, Any]] = []

        for r in ledger_rows:
            etype = str(r["entry_type"])
            wrapped = json.loads(str(r["payload_json"]))
            payload = wrapped.get("payload") or {}
            if etype == "outcome":
                rec = VerifiedOutcomeRecord(
                    record_id=str(payload.get("record_id") or ""),
                    category=cat,
                    tool_id=str(payload.get("tool_id") or "unknown"),
                    task_id=str(payload.get("task_id") or ""),
                    verification_passed=bool(payload.get("verification_passed", False)),
                    consequential=bool(payload.get("consequential", True)),
                    approval_outcome=str(payload.get("approval_outcome") or "none"),
                    replan_triggered=bool(payload.get("replan_triggered", False)),
                    duplicate_side_effect=bool(payload.get("duplicate_side_effect", False)),
                    timestamp=str(r["timestamp"]),
                )
                prev_lvl = level
                level, streak, reason = _evaluate_step(level, streak, scores, rec)
                if level != prev_lvl:
                    reproduced.append({"from_level": int(prev_lvl), "to_level": int(level), "reason": reason})
            elif etype in {"manual_demotion", "kill_switch_demote"}:
                prev_lvl = level
                level = AutonomyLevel(int(payload.get("to_level", 0)))
                streak = 0
                reproduced.append({"from_level": int(prev_lvl), "to_level": int(level), "reason": payload.get("reason"), "manual": True})
            elif etype == "reset":
                level = AutonomyLevel(int(payload.get("to_level", 1)))
                streak = 0
                scores.clear()
                reproduced.clear()
                recorded_transitions.clear()
            elif etype == "transition":
                t_reason = payload.get("reason")
                to_lvl = int(payload.get("to_level", 0))
                if t_reason == "manual_or_api_graduation":
                    prev_lvl = level
                    level = AutonomyLevel(to_lvl)
                    reproduced.append({"from_level": int(prev_lvl), "to_level": int(level), "reason": t_reason})
                recorded_transitions.append({
                    "from_level": int(payload.get("from_level", 0)),
                    "to_level": to_lvl,
                    "reason": t_reason,
                    "entry_hash": str(r["entry_hash"]),
                })

        repro_pairs = [(t["from_level"], t["to_level"], t["reason"]) for t in reproduced if t["reason"] and not t.get("manual")]
        rec_pairs = [(t["from_level"], t["to_level"], t["reason"]) for t in recorded_transitions]
        return {
            "category": cat,
            "final_level": int(level),
            "reproduced_transitions": reproduced,
            "recorded_transitions": recorded_transitions,
            "matches": repro_pairs == rec_pairs,
        }

    def get_category_card(self, category: str) -> Dict[str, Any]:
        cat = str(category or "general").strip().lower()
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                row = self._ensure_category_locked(conn, cat)
                recent_rows = conn.execute(
                    "SELECT record_id, verification_passed, outcome_score, duplicate_side_effect, approval_outcome, timestamp FROM autonomy_outcomes WHERE category = ? ORDER BY seq DESC LIMIT 20",
                    (cat,),
                ).fetchall()
                last_demotion = conn.execute(
                    "SELECT entry_hash, payload_json, timestamp FROM autonomy_ledger WHERE category = ? AND entry_type IN ('transition', 'manual_demotion', 'kill_switch_demote') ORDER BY seq DESC LIMIT 1",
                    (cat,),
                ).fetchone()

        level = int(row["level"])
        score = float(row["score"])
        streak = int(row["clean_streak"])
        sample_size = int(row["sample_size"])
        last_n = [float(r["outcome_score"]) for r in reversed(recent_rows)]
        trend = "stable"
        if len(last_n) >= 4:
            first_half = sum(last_n[: len(last_n) // 2]) / max(1, len(last_n) // 2)
            second_half = sum(last_n[len(last_n) // 2 :]) / max(1, len(last_n) - len(last_n) // 2)
            if second_half - first_half >= 0.05:
                trend = "improving"
            elif first_half - second_half >= 0.05:
                trend = "declining"

        req_streak = {0: 5, 1: 10, 2: 20}.get(level)
        req_score = {0: 0.85, 1: 0.90, 2: 0.95}.get(level)
        recommendation = (
            f"Max level L3 earned."
            if req_streak is None
            else (
                f"Ready to graduate to L{level + 1}"
                if streak >= req_streak and score >= float(req_score or 0.9)
                else f"{max(0, req_streak - streak)} clean outcomes needed for L{level + 1} (score {score:.2f} / target {req_score:.2f})"
            )
        )

        notice = None
        if last_demotion is not None:
            p = (json.loads(str(last_demotion["payload_json"])) or {}).get("payload") or {}
            if int(p.get("to_level", level)) < int(p.get("from_level", level)):
                notice = {
                    "reason": p.get("reason"),
                    "from_level": p.get("from_level"),
                    "to_level": p.get("to_level"),
                    "evidence_hash": str(last_demotion["entry_hash"]),
                    "timestamp": str(last_demotion["timestamp"]),
                }

        post_total = int(row["post_grad_total"])
        post_fail = int(row["post_grad_failures"])
        rej_count = sum(1 for r in recent_rows if str(r["approval_outcome"] or "").lower() == "rejected")
        return {
            "category": cat,
            "level": level,
            "level_label": f"L{level}",
            "score": score,
            "sample_size": sample_size,
            "clean_streak": streak,
            "rejection_count": rej_count,
            "last_n": last_n,
            "trend": trend,
            "recommendation": recommendation,
            "demotion_notice": notice,
            "post_graduation_total": post_total,
            "post_graduation_failure_rate": round(post_fail / post_total, 4) if post_total > 0 else 0.0,
            "updated_at": str(row["updated_at"]),
        }

    def calibration_check(self) -> Dict[str, Any]:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                rows = conn.execute(
                    "SELECT category, post_grad_total, post_grad_failures FROM autonomy_categories ORDER BY category ASC"
                ).fetchall()
        total = sum(int(r["post_grad_total"]) for r in rows)
        failures = sum(int(r["post_grad_failures"]) for r in rows)
        return {
            "post_graduation_outcomes": total,
            "post_graduation_failures": failures,
            "post_graduation_failure_rate": round(failures / total, 4) if total > 0 else 0.0,
            "per_category": {
                str(r["category"]): {
                    "total": int(r["post_grad_total"]),
                    "failures": int(r["post_grad_failures"]),
                    "failure_rate": round(int(r["post_grad_failures"]) / int(r["post_grad_total"]), 4)
                    if int(r["post_grad_total"]) > 0
                    else 0.0,
                }
                for r in rows
            },
        }

    def get_dashboard(self, *, ledger_limit: int = 50) -> Dict[str, Any]:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                cats = [str(r["category"]) for r in conn.execute("SELECT category FROM autonomy_categories ORDER BY category ASC").fetchall()]
                ledger_rows = conn.execute(
                    "SELECT * FROM autonomy_ledger ORDER BY seq DESC LIMIT ?",
                    (max(1, int(ledger_limit)),),
                ).fetchall()
                trans_rows = conn.execute(
                    "SELECT * FROM autonomy_ledger WHERE entry_type IN ('transition', 'manual_demotion', 'kill_switch_demote') ORDER BY seq DESC LIMIT 30"
                ).fetchall()

        cards = [self.get_category_card(cat) for cat in cats]
        ledger = [
            {
                "seq": int(r["seq"]),
                "category": str(r["category"]),
                "entry_type": str(r["entry_type"]),
                "prev_hash": str(r["prev_hash"]),
                "entry_hash": str(r["entry_hash"]),
                "payload": (json.loads(str(r["payload_json"])) or {}).get("payload") or {},
                "timestamp": str(r["timestamp"]),
            }
            for r in ledger_rows
        ]
        transitions = [
            {
                "seq": int(r["seq"]),
                "category": str(r["category"]),
                "entry_type": str(r["entry_type"]),
                "entry_hash": str(r["entry_hash"]),
                "payload": (json.loads(str(r["payload_json"])) or {}).get("payload") or {},
                "timestamp": str(r["timestamp"]),
            }
            for r in trans_rows
        ]
        chain = self.verify_chain()
        return {
            "cards": cards,
            "transitions": transitions,
            "ledger": ledger,
            "chain": chain,
            "calibration_check": self.calibration_check(),
        }

    def export_qualification(self) -> Dict[str, Any]:
        dash = self.get_dashboard(ledger_limit=500)
        repro = {c["category"]: self.reproduce_transitions(c["category"]) for c in dash["cards"]}
        return {
            "schema_version": "sunday.autonomy_qualification.v1",
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "chain_verification": dash["chain"],
            "calibration_check": dash["calibration_check"],
            "cards": dash["cards"],
            "transitions": dash["transitions"],
            "reproducibility": repro,
        }


_ledger_singleton: Optional[EarnedAutonomyLedger] = None


def get_autonomy_ledger() -> EarnedAutonomyLedger:
    global _ledger_singleton
    if _ledger_singleton is None:
        _ledger_singleton = EarnedAutonomyLedger()
    return _ledger_singleton
