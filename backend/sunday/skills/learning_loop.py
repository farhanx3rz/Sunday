"""Closed skill-learning loop and agentskills.io SKILL.md import/export."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Dict, List, Optional

from sunday.core.audit import redact_secrets, sanitize_sensitive_payload

from sunday.skills.models import (
    SkillDefinition,
    SkillProvenance,
    SkillSource,
    SkillStepTemplate,
)
import logging
logger = logging.getLogger(__name__)


def _bump_patch_version(version: str) -> str:
    parts = [p for p in (version or "1.0.0").strip().split(".") if p.isdigit()]
    while len(parts) < 3:
        parts.append("0")
    parts[2] = str(int(parts[2]) + 1)
    return ".".join(parts[:3])


class SkillLearningLoop:
    """Tracks durable, account+version-scoped skill execution telemetry and refines skills."""

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        self._lock = threading.RLock()
        raw = db_path or os.environ.get("SUNDAY_SKILL_LEARNING_DB") or (
            Path(__file__).resolve().parents[3] / "sunday_skill_learning.db"
        )
        self.db_path = Path(raw)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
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
                    CREATE TABLE IF NOT EXISTS skill_learning_stats (
                        account_id TEXT NOT NULL,
                        skill_id TEXT NOT NULL,
                        skill_version TEXT NOT NULL,
                        runs INTEGER NOT NULL DEFAULT 0,
                        successes INTEGER NOT NULL DEFAULT 0,
                        failures INTEGER NOT NULL DEFAULT 0,
                        verified_passes INTEGER NOT NULL DEFAULT 0,
                        not_verified_runs INTEGER NOT NULL DEFAULT 0,
                        total_latency_ms REAL NOT NULL DEFAULT 0.0,
                        avg_latency_ms REAL NOT NULL DEFAULT 0.0,
                        success_rate REAL,
                        failure_categories_json TEXT NOT NULL DEFAULT '{}',
                        recent_errors_json TEXT NOT NULL DEFAULT '[]',
                        feedback_notes_json TEXT NOT NULL DEFAULT '[]',
                        last_execution_id TEXT,
                        last_task_id TEXT,
                        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (account_id, skill_id, skill_version)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS skill_user_feedback (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id TEXT NOT NULL,
                        skill_id TEXT NOT NULL,
                        skill_version TEXT NOT NULL,
                        helpful INTEGER,
                        rating INTEGER,
                        comment TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                conn.commit()

    def record_execution(
        self,
        skill_id: str,
        *,
        account_id: str = "default",
        skill_version: str = "1.0.0",
        success: bool,
        verification_status: str = "not_verified",
        latency_ms: float = 0.0,
        failure_category: str = "none",
        error_summary: Optional[str] = None,
        user_feedback: Optional[str] = None,
        execution_id: Optional[str] = None,
        task_id: Optional[str] = None,
        inputs_metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        acc = str(account_id or "default").strip()
        sid = str(skill_id or "").strip()
        ver = str(skill_version or "1.0.0").strip()
        _ = sanitize_sensitive_payload(inputs_metadata or {})
        with self._lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    """
                    SELECT * FROM skill_learning_stats
                    WHERE account_id = ? AND skill_id = ? AND skill_version = ?
                    """,
                    (acc, sid, ver),
                ).fetchone()
                runs = int(row["runs"]) if row else 0
                successes = int(row["successes"]) if row else 0
                failures = int(row["failures"]) if row else 0
                ver_passes = int(row["verified_passes"]) if row else 0
                not_ver = int(row["not_verified_runs"]) if row else 0
                total_lat = float(row["total_latency_ms"]) if row else 0.0
                fail_cats = json.loads(row["failure_categories_json"]) if row else {}
                recent_errs = json.loads(row["recent_errors_json"]) if row else []
                fb_notes = json.loads(row["feedback_notes_json"]) if row else []

                runs += 1
                if success:
                    successes += 1
                else:
                    failures += 1
                    fc = str(failure_category or "tool_error")
                    fail_cats[fc] = int(fail_cats.get(fc, 0)) + 1
                if str(verification_status).lower() == "passed":
                    ver_passes += 1
                elif str(verification_status).lower() == "not_verified":
                    not_ver += 1

                total_lat += max(0.0, float(latency_ms))
                avg_lat = round(total_lat / runs, 2)
                s_rate = round(successes / runs, 4)
                if error_summary and error_summary.strip():
                    clean_err = str(redact_secrets(error_summary.strip()) or "")[:240]
                    recent_errs.append(clean_err)
                    recent_errs = recent_errs[-10:]
                if user_feedback and user_feedback.strip():
                    clean_fb = str(redact_secrets(user_feedback.strip()) or "")[:240]
                    fb_notes.append(clean_fb)
                    fb_notes = fb_notes[-10:]

                conn.execute(
                    """
                    INSERT INTO skill_learning_stats (
                        account_id, skill_id, skill_version, runs, successes, failures,
                        verified_passes, not_verified_runs, total_latency_ms, avg_latency_ms,
                        success_rate, failure_categories_json, recent_errors_json, feedback_notes_json,
                        last_execution_id, last_task_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(account_id, skill_id, skill_version) DO UPDATE SET
                        runs = excluded.runs,
                        successes = excluded.successes,
                        failures = excluded.failures,
                        verified_passes = excluded.verified_passes,
                        not_verified_runs = excluded.not_verified_runs,
                        total_latency_ms = excluded.total_latency_ms,
                        avg_latency_ms = excluded.avg_latency_ms,
                        success_rate = excluded.success_rate,
                        failure_categories_json = excluded.failure_categories_json,
                        recent_errors_json = excluded.recent_errors_json,
                        feedback_notes_json = excluded.feedback_notes_json,
                        last_execution_id = excluded.last_execution_id,
                        last_task_id = excluded.last_task_id,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        acc, sid, ver, runs, successes, failures, ver_passes, not_ver,
                        total_lat, avg_lat, s_rate,
                        json.dumps(fail_cats), json.dumps(recent_errs), json.dumps(fb_notes),
                        execution_id, task_id,
                    ),
                )
                conn.commit()
                return {
                    "account_id": acc,
                    "skill_id": sid,
                    "skill_version": ver,
                    "status": "measured",
                    "runs": runs,
                    "successes": successes,
                    "failures": failures,
                    "verified_passes": ver_passes,
                    "not_verified_runs": not_ver,
                    "total_latency_ms": total_lat,
                    "avg_latency_ms": avg_lat,
                    "success_rate": s_rate,
                    "failure_categories": fail_cats,
                    "recent_errors": recent_errs,
                    "feedback_notes": fb_notes,
                }

    def record_user_feedback(
        self,
        skill_id: str,
        *,
        account_id: str = "default",
        skill_version: str = "1.0.0",
        helpful: Optional[bool] = None,
        rating: Optional[int] = None,
        comment: str = "",
    ) -> Dict[str, Any]:
        acc = str(account_id or "default").strip()
        sid = str(skill_id or "").strip()
        ver = str(skill_version or "1.0.0").strip()
        clean_comment = str(redact_secrets(comment) or "")[:500]
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO skill_user_feedback (account_id, skill_id, skill_version, helpful, rating, comment)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (acc, sid, ver, None if helpful is None else int(bool(helpful)), rating, clean_comment),
                )
                conn.commit()
        return {
            "account_id": acc,
            "skill_id": sid,
            "skill_version": ver,
            "helpful": helpful,
            "rating": rating,
            "comment": clean_comment,
        }

    def get_stats(
        self,
        skill_id: str,
        *,
        account_id: str = "default",
        skill_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        acc = str(account_id or "default").strip()
        sid = str(skill_id or "").strip()
        with self._lock:
            with self._connect() as conn:
                if skill_version is not None:
                    row = conn.execute(
                        """
                        SELECT * FROM skill_learning_stats
                        WHERE account_id = ? AND skill_id = ? AND skill_version = ?
                        """,
                        (acc, sid, str(skill_version)),
                    ).fetchone()
                else:
                    row = conn.execute(
                        """
                        SELECT * FROM skill_learning_stats
                        WHERE account_id = ? AND skill_id = ?
                        ORDER BY updated_at DESC LIMIT 1
                        """,
                        (acc, sid),
                    ).fetchone()
        if row is None or int(row["runs"]) == 0:
            return {
                "account_id": acc,
                "skill_id": sid,
                "skill_version": skill_version or "unknown",
                "status": "untested",
                "runs": 0,
                "successes": 0,
                "failures": 0,
                "verified_passes": 0,
                "not_verified_runs": 0,
                "avg_latency_ms": 0.0,
                "success_rate": None,
                "failure_categories": {},
                "recent_errors": [],
                "feedback_notes": [],
            }
        return {
            "account_id": row["account_id"],
            "skill_id": row["skill_id"],
            "skill_version": row["skill_version"],
            "status": "measured",
            "runs": int(row["runs"]),
            "successes": int(row["successes"]),
            "failures": int(row["failures"]),
            "verified_passes": int(row["verified_passes"]),
            "not_verified_runs": int(row["not_verified_runs"]),
            "avg_latency_ms": float(row["avg_latency_ms"]),
            "success_rate": float(row["success_rate"]) if row["success_rate"] is not None else None,
            "failure_categories": json.loads(row["failure_categories_json"] or "{}"),
            "recent_errors": json.loads(row["recent_errors_json"] or "[]"),
            "feedback_notes": json.loads(row["feedback_notes_json"] or "[]"),
        }

    def refine_skill_definition(
        self,
        skill_def: SkillDefinition,
        *,
        failure_reason: Optional[str] = None,
        user_feedback: Optional[str] = None,
    ) -> SkillDefinition:
        data = skill_def.model_dump()
        data["version"] = _bump_patch_version(skill_def.version)
        checks = list(data.get("verification_checks") or [])
        preconditions = list(data.get("preconditions") or [])
        if failure_reason and failure_reason.strip():
            note = f"Guard against: {failure_reason.strip()[:160]}"
            if note not in preconditions:
                preconditions.append(note)
        if user_feedback and user_feedback.strip():
            fb_check = f"Feedback check: {user_feedback.strip()[:160]}"
            if fb_check not in checks:
                checks.append(fb_check)
        data["preconditions"] = preconditions[:20]
        data["verification_checks"] = checks[:20]
        prov = dict(data.get("provenance") or {})
        prov["origin"] = f"{prov.get('origin', 'learned')}:refined@{data['version']}"
        data["provenance"] = prov
        return SkillDefinition.model_validate(data)

    @staticmethod
    def export_agentskills_md(skill_def: SkillDefinition) -> str:
        """Export a SkillDefinition into an agentskills.io-compatible SKILL.md document."""
        tools_str = ", ".join(skill_def.required_tool_ids)
        lines: List[str] = [
            "---",
            f"name: {skill_def.name}",
            f"skill_id: {skill_def.skill_id}",
            f"description: {skill_def.description}",
            f"version: {skill_def.version}",
            f"allowed-tools: [{tools_str}]",
            "license: Apache-2.0",
            "---",
            "",
            f"# {skill_def.name}",
            "",
            skill_def.description,
            "",
            "## Preconditions",
        ]
        for pre in skill_def.preconditions or ["Required tools are authorized"]:
            lines.append(f"- {pre}")
        lines.append("")
        lines.append("## Steps")
        for idx, step in enumerate(skill_def.steps, start=1):
            lines.append(f"{idx}. **{step.step_id}** (`{step.tool_id}`): {step.description}")
            if step.argument_template:
                lines.append(f"   - args: `{json.dumps(step.argument_template, sort_keys=True)}`")
        lines.append("")
        lines.append("## Verification")
        for chk in skill_def.verification_checks or ["Verify all steps succeed cleanly"]:
            lines.append(f"- {chk}")
        lines.append("")
        return "\n".join(lines)

    @staticmethod
    def import_agentskills_md(markdown_text: str, *, skill_id: Optional[str] = None) -> SkillDefinition:
        """Parse an agentskills.io SKILL.md document into a validated SkillDefinition."""
        text = (markdown_text or "").strip()
        frontmatter: Dict[str, str] = {}
        body = text
        fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.DOTALL)
        if fm_match:
            fm_raw, body = fm_match.group(1), fm_match.group(2)
            for line in fm_raw.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    frontmatter[k.strip().lower()] = v.strip()

        name = (frontmatter.get("name") or "Imported AgentSkill").strip()
        if len(name) < 2:
            name = f"Skill {name}".strip()
        raw_sid = skill_id or frontmatter.get("skill_id") or f"imported.{re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_') or 'skill'}"
        if len(raw_sid) < 3:
            raw_sid = f"skill.{raw_sid}"
        desc = frontmatter.get("description") or f"Imported skill {name}"
        if len(desc) < 4:
            desc = f"Skill: {desc}"
        version = frontmatter.get("version") or "1.0.0"

        allowed_raw = frontmatter.get("allowed-tools", "").strip("[] ")
        tools = [t.strip() for t in allowed_raw.split(",") if t.strip()]

        steps: List[SkillStepTemplate] = []
        step_re = re.compile(r"^\d+\.\s+\*\*([^*]+)\*\*\s+\(`([^`]+)`\):\s*(.+)$")
        args_re = re.compile(r"^-\s+args:\s*`(\{.*\})`\s*$")
        for line in body.splitlines():
            stripped = line.strip()
            m = step_re.match(stripped)
            if m:
                steps.append(
                    SkillStepTemplate(
                        step_id=m.group(1).strip()[:64],
                        tool_id=m.group(2).strip()[:128],
                        description=m.group(3).strip()[:500],
                    )
                )
            else:
                ma = args_re.match(stripped)
                if ma and steps:
                    try:
                        parsed_args = json.loads(ma.group(1))
                        if isinstance(parsed_args, dict):
                            steps[-1].argument_template = parsed_args
                    except Exception as exc:
                        logger.debug("Ignored error in import_agentskills_md: %s", exc)
        if not steps:
            fallback_tool = tools[0] if tools else "files.list_dir"
            steps.append(
                SkillStepTemplate(
                    step_id="step-1",
                    tool_id=fallback_tool,
                    description=desc[:500],
                )
            )
        if not tools:
            tools = list(dict.fromkeys(s.tool_id for s in steps))

        return SkillDefinition(
            skill_id=raw_sid[:128],
            name=name[:200],
            description=desc[:1000],
            version=version[:32],
            source=SkillSource.THIRD_PARTY,
            required_tool_ids=tools[:20],
            steps=steps[:20],
            provenance=SkillProvenance(author="agentskills.io", origin="imported:skill.md"),
        )


_loop_singleton: Optional[SkillLearningLoop] = None
_loop_lock = threading.Lock()


def get_skill_learning_loop() -> SkillLearningLoop:
    global _loop_singleton
    with _loop_lock:
        if _loop_singleton is None:
            _loop_singleton = SkillLearningLoop()
        return _loop_singleton
