"""B2: Shadow-Mode Dry-Run Simulator with Predicted Evidence & Accuracy Tracking."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
from typing import Any, Dict, List, Optional
import uuid

from sunday.desktop.pc_actions import execute_pc_tool, resolve_user_path
from ._chain_utils import canonical_json, connect_wal, resolve_autonomy_db


TRUSTED_SHADOW_CLASSES = frozenset({"files_mutation", "directory_ops", "code_patch"})
DISABLED_SHADOW_CLASSES = frozenset({"external_network_mutation", "irreversible_os_admin"})
SHADOW_ALLOWED_TOOLS = frozenset({
    "read_file",
    "write_file",
    "append_file",
    "create_dir",
    "list_dir",
    "find_files",
    "search_files",
    "copy_file",
    "move_file",
    "rename_path",
    "delete_path",
    "zip_path",
    "unzip_path",
    "file_info",
})


def _snapshot_tree(root: Path) -> Dict[str, Dict[str, Any]]:
    snap: Dict[str, Dict[str, Any]] = {}
    if not root.is_dir():
        return snap
    root_res = root.resolve()
    for p in sorted(root.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        try:
            p.resolve().relative_to(root_res)
        except (ValueError, OSError):
            continue
        rel = p.relative_to(root).as_posix()
        if rel.startswith(".sunday_staging/"):
            continue
        data = p.read_bytes()
        text = ""
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = ""
        snap[rel] = {
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "text": text,
        }
    return snap


def _copy_tree_no_symlinks(src_root: Path, dst_root: Path) -> None:
    """Copy directory tree into shadow sandbox without following or copying external symlinks."""
    src_res = src_root.resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    for root_str, dirnames, filenames in os.walk(src_root, followlinks=False):
        cur = Path(root_str)
        safe_dirs = []
        for d in dirnames:
            dp = cur / d
            if dp.is_symlink():
                continue
            try:
                dp.resolve().relative_to(src_res)
                safe_dirs.append(d)
            except (ValueError, OSError):
                continue
        dirnames[:] = safe_dirs
        rel_dir = cur.relative_to(src_root)
        (dst_root / rel_dir).mkdir(parents=True, exist_ok=True)
        for fn in filenames:
            sp = cur / fn
            if sp.is_symlink():
                continue
            try:
                sp.resolve().relative_to(src_res)
            except (ValueError, OSError):
                continue
            shutil.copy2(sp, dst_root / rel_dir / fn)


class ShadowModeRunner:
    """Executes consequential file/directory plans in an isolated temp sandbox to produce simulated evidence."""

    AUTO_DISABLE_THRESHOLD = 0.80
    AUTO_DISABLE_MIN_SAMPLES = 5

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = resolve_autonomy_db(db_path)
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS shadow_runs (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        shadow_id TEXT UNIQUE NOT NULL,
                        account_id TEXT NOT NULL DEFAULT 'default',
                        task_class TEXT NOT NULL,
                        enabled INTEGER NOT NULL,
                        predicted_evidence_json TEXT NOT NULL,
                        actual_outcome_json TEXT DEFAULT '{}',
                        accuracy_score REAL DEFAULT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS ix_shadow_runs_class
                        ON shadow_runs(task_class, seq);
                    """
                )
                cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(shadow_runs)").fetchall()}
                if "account_id" not in cols:
                    conn.execute("ALTER TABLE shadow_runs ADD COLUMN account_id TEXT NOT NULL DEFAULT 'default'")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_shadow_runs_acct ON shadow_runs(account_id, seq)")
                conn.commit()

    def is_class_enabled(self, task_class: str) -> Dict[str, Any]:
        cls_key = str(task_class or "").strip().lower()
        if cls_key in DISABLED_SHADOW_CLASSES or (cls_key not in TRUSTED_SHADOW_CLASSES):
            return {"enabled": False, "reason": f"Shadow simulation disabled for '{cls_key}' (insufficient prediction fidelity)."}
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                rows = conn.execute(
                    "SELECT accuracy_score FROM shadow_runs WHERE task_class = ? AND accuracy_score IS NOT NULL ORDER BY seq DESC LIMIT 20",
                    (cls_key,),
                ).fetchall()
        if len(rows) >= self.AUTO_DISABLE_MIN_SAMPLES:
            avg_acc = sum(float(r["accuracy_score"]) for r in rows) / len(rows)
            if avg_acc < self.AUTO_DISABLE_THRESHOLD:
                return {
                    "enabled": False,
                    "reason": f"Auto-disabled '{cls_key}' because measured prediction accuracy ({avg_acc:.2f}) fell below {self.AUTO_DISABLE_THRESHOLD:.2f}.",
                    "measured_accuracy": round(avg_acc, 4),
                }
        return {"enabled": True, "reason": "Shadow simulation trustworthy for this task class."}

    def run_shadow(
        self,
        *,
        task_class: str,
        steps: List[Dict[str, Any]],
        base_dir: str,
        account_id: str = "default",
        approved_roots: Optional[List[str]] = None,
        shadow_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        cls_key = str(task_class or "").strip().lower()
        sid = shadow_id or str(uuid.uuid4())
        acct = str(account_id or "default").strip() or "default"
        now = datetime.now(timezone.utc).isoformat()
        gate = self.is_class_enabled(cls_key)
        if not gate["enabled"]:
            evidence = {"disabled_reason": gate["reason"], "files_created": [], "files_modified": [], "files_deleted": [], "steps": []}
            with self._lock:
                with closing(connect_wal(self.db_path)) as conn:
                    conn.execute(
                        "INSERT INTO shadow_runs(shadow_id, account_id, task_class, enabled, predicted_evidence_json, created_at) VALUES (?, ?, ?, 0, ?, ?)",
                        (sid, acct, cls_key, canonical_json(evidence), now),
                    )
                    conn.commit()
            return {
                "shadow_id": sid,
                "task_class": cls_key,
                "enabled": False,
                "reason": gate["reason"],
                "approval_summary": gate["reason"],
                "simulated_evidence": evidence,
            }

        from sunday.files.path_safety import DEFAULT_DENIED_SYSTEM_PATHS, PathSafetyGuard, check_raw_path_syntax

        check_raw_path_syntax(base_dir)
        src_root = Path(base_dir).resolve()
        eff_roots = approved_roots if approved_roots is not None else [str(src_root)]
        guard = PathSafetyGuard(eff_roots, denied_paths=DEFAULT_DENIED_SYSTEM_PATHS)
        guard.resolve_and_validate(str(src_root), must_exist=None)

        sandbox_parent = Path(tempfile.mkdtemp(prefix="sunday_shadow_"))
        sandbox_root = sandbox_parent / "workspace"
        try:
            if src_root.is_dir():
                _copy_tree_no_symlinks(src_root, sandbox_root)
            else:
                sandbox_root.mkdir(parents=True, exist_ok=True)

            before = _snapshot_tree(sandbox_root)
            ctx: Dict[str, Any] = {"base_dir": str(sandbox_root), "last_path": "", "last_output": ""}
            step_predictions: List[Dict[str, Any]] = []
            all_ok = True
            escape_blocked = False
            _CHECKED_PATH_KEYS = ("path", "src", "dst", "target", "arg", "extra", "dst_zip", "dst_dir", "src_zip", "root", "cwd")

            def _resolve_subst(val: Any) -> str:
                s = str(val).strip()
                if "$last_output" in s:
                    s = s.replace("$last_output", str(ctx.get("last_output") or ""))
                if "$last_path" in s:
                    s = s.replace("$last_path", str(ctx.get("last_path") or ""))
                return s

            for idx, step in enumerate(steps[:12], start=1):
                raw_tool = str(step.get("tool") or step.get("tool_id") or "").strip().lower()
                for prefix in ("files.", "fs.", "desktop."):
                    if raw_tool.startswith(prefix):
                        raw_tool = raw_tool[len(prefix):]
                t_name = {"write": "write_file", "read": "read_file", "mkdir": "create_dir", "delete": "delete_path"}.get(
                    raw_tool, raw_tool
                )
                raw_args = (
                    step.get("args")
                    if isinstance(step.get("args"), dict)
                    else (
                        step.get("arguments")
                        if isinstance(step.get("arguments"), dict)
                        else {k: v for k, v in step.items() if k not in {"tool", "tool_id"}}
                    )
                )
                if t_name not in SHADOW_ALLOWED_TOOLS:
                    all_ok = False
                    escape_blocked = True
                    step_predictions.append({
                        "step": idx,
                        "tool": t_name,
                        "ok": False,
                        "predicted_summary": f"Blocked: tool '{t_name}' is not permitted inside shadow file sandbox.",
                        "predicted_path": "",
                    })
                    break
                sandbox_resolved = sandbox_root.resolve()
                substituted_args = dict(raw_args)
                for path_key in _CHECKED_PATH_KEYS:
                    if path_key in raw_args and raw_args[path_key]:
                        if path_key == "extra" and t_name not in {"copy_file", "move_file", "rename_path", "zip_path", "unzip_path"}:
                            continue
                        raw_p = _resolve_subst(raw_args[path_key])
                        substituted_args[path_key] = raw_p
                        try:
                            cand_raw = (sandbox_root / raw_p).resolve()
                            cand_user = resolve_user_path(raw_p, base_dir=str(sandbox_root)).resolve()
                            cand_raw.relative_to(sandbox_resolved)
                            cand_user.relative_to(sandbox_resolved)
                        except (ValueError, OSError):
                            escape_blocked = True
                if escape_blocked:
                    all_ok = False
                    step_predictions.append({
                        "step": idx,
                        "tool": t_name,
                        "ok": False,
                        "predicted_summary": "Blocked: path escapes shadow sandbox root.",
                        "predicted_path": str(substituted_args.get("path") or ""),
                    })
                    break
                res = execute_pc_tool(
                    t_name,
                    substituted_args,
                    dry_run=False,
                    context=ctx,
                    base_dir=str(sandbox_root),
                    approved_roots=[str(sandbox_root)],
                )
                if res.get("path"):
                    ctx["last_path"] = str(res["path"])
                if res.get("output") is not None and str(res.get("output")) != "":
                    ctx["last_output"] = str(res["output"])
                step_ok = bool(res.get("ok"))
                if not step_ok:
                    all_ok = False
                step_predictions.append({
                    "step": idx,
                    "tool": t_name,
                    "ok": step_ok,
                    "predicted_summary": str(res.get("summary") or ""),
                    "predicted_path": str(res.get("path") or ""),
                })
                if not step_ok:
                    break

            after = _snapshot_tree(sandbox_root)
            created = sorted(k for k in after if k not in before)
            deleted = sorted(k for k in before if k not in after)
            modified = sorted(k for k in after if k in before and after[k]["sha256"] != before[k]["sha256"])

            diff_previews: Dict[str, str] = {}
            for rel in created[:5]:
                diff_previews[rel] = f"+ [NEW FILE] {after[rel]['size']} bytes\n" + after[rel]["text"][:300]
            for rel in modified[:5]:
                diff_lines = difflib.unified_diff(
                    before[rel]["text"].splitlines(),
                    after[rel]["text"].splitlines(),
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                    lineterm="",
                )
                diff_previews[rel] = "\n".join(list(diff_lines)[:20])
            for rel in deleted[:5]:
                diff_previews[rel] = f"- [DELETE FILE] {before[rel]['size']} bytes"

            evidence = {
                "sandbox_isolated": True,
                "sandbox_escape_blocked": escape_blocked,
                "predicted_verification_passed": all_ok,
                "files_created": created,
                "files_modified": modified,
                "files_deleted": deleted,
                "diff_previews": diff_previews,
                "steps": step_predictions,
            }
            approval_summary = (
                f"Shadow simulation ({cls_key}): +{len(created)} created, ~{len(modified)} modified, -{len(deleted)} deleted"
                + (f" ({', '.join(created[:3])})" if created else "")
                + f"; predicted verification: {'PASS' if all_ok else 'FAIL'}."
            )
            with self._lock:
                with closing(connect_wal(self.db_path)) as conn:
                    conn.execute(
                        "INSERT INTO shadow_runs(shadow_id, account_id, task_class, enabled, predicted_evidence_json, created_at) VALUES (?, ?, ?, 1, ?, ?)",
                        (sid, acct, cls_key, canonical_json(evidence), now),
                    )
                    conn.commit()
            return {
                "shadow_id": sid,
                "task_class": cls_key,
                "enabled": True,
                "sandbox_escape_blocked": escape_blocked,
                "reason": gate["reason"],
                "approval_summary": approval_summary,
                "simulated_evidence": evidence,
            }
        finally:
            shutil.rmtree(sandbox_parent, ignore_errors=True)

    def record_actual(
        self,
        shadow_id: str,
        *,
        account_id: Optional[str] = None,
        actual_created: Optional[List[str]] = None,
        actual_modified: Optional[List[str]] = None,
        actual_deleted: Optional[List[str]] = None,
        verification_passed: bool = True,
    ) -> Dict[str, Any]:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                row = conn.execute("SELECT * FROM shadow_runs WHERE shadow_id = ?", (shadow_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Unknown shadow_id: {shadow_id}")
                if account_id is not None and str(row["account_id"] or "default") != str(account_id):
                    raise PermissionError(f"Shadow run '{shadow_id}' does not belong to account '{account_id}'")
                if row["accuracy_score"] is not None:
                    raise ValueError(f"Shadow run '{shadow_id}' actual outcome is immutable and already recorded")
                pred = json.loads(str(row["predicted_evidence_json"]))
                pred_set = (
                    {("+", p) for p in (pred.get("files_created") or [])}
                    | {("~", p) for p in (pred.get("files_modified") or [])}
                    | {("-", p) for p in (pred.get("files_deleted") or [])}
                )
                act_set = (
                    {("+", p) for p in (actual_created or [])}
                    | {("~", p) for p in (actual_modified or [])}
                    | {("-", p) for p in (actual_deleted or [])}
                )
                if not pred_set and not act_set:
                    jaccard = 1.0
                else:
                    jaccard = len(pred_set & act_set) / max(1, len(pred_set | act_set))
                ver_match = 1.0 if bool(pred.get("predicted_verification_passed", True)) == bool(verification_passed) else 0.0
                accuracy = round(0.8 * jaccard + 0.2 * ver_match, 4)

                actual_doc = {
                    "actual_created": sorted(actual_created or []),
                    "actual_modified": sorted(actual_modified or []),
                    "actual_deleted": sorted(actual_deleted or []),
                    "verification_passed": bool(verification_passed),
                }
                conn.execute(
                    "UPDATE shadow_runs SET actual_outcome_json = ?, accuracy_score = ? WHERE shadow_id = ?",
                    (canonical_json(actual_doc), accuracy, shadow_id),
                )
                conn.commit()
        return {
            "shadow_id": shadow_id,
            "task_class": str(row["task_class"]),
            "accuracy_score": accuracy,
            "predicted_set_size": len(pred_set),
            "actual_set_size": len(act_set),
        }

    def get_run(self, shadow_id: str, *, account_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                r = conn.execute("SELECT * FROM shadow_runs WHERE shadow_id = ?", (shadow_id,)).fetchone()
        if r is None:
            return None
        if account_id is not None and str(r["account_id"] or "default") != str(account_id):
            return None
        return {
            "shadow_id": str(r["shadow_id"]),
            "task_class": str(r["task_class"]),
            "enabled": bool(r["enabled"]),
            "simulated_evidence": json.loads(str(r["predicted_evidence_json"])),
            "actual_outcome": json.loads(str(r["actual_outcome_json"] or "{}")),
            "accuracy_score": r["accuracy_score"],
            "created_at": str(r["created_at"]),
        }

    def get_accuracy_report(self, *, limit: int = 30) -> Dict[str, Any]:
        with self._lock:
            with closing(connect_wal(self.db_path)) as conn:
                rows = conn.execute("SELECT * FROM shadow_runs ORDER BY seq DESC LIMIT ?", (max(1, int(limit)),)).fetchall()
                agg_rows = conn.execute(
                    "SELECT task_class, COUNT(*) as cnt, AVG(accuracy_score) as avg_acc FROM shadow_runs WHERE accuracy_score IS NOT NULL GROUP BY task_class"
                ).fetchall()

        per_class: Dict[str, Any] = {}
        for c in sorted(TRUSTED_SHADOW_CLASSES | DISABLED_SHADOW_CLASSES):
            gate = self.is_class_enabled(c)
            per_class[c] = {"enabled": gate["enabled"], "reason": gate["reason"], "measured_runs": 0, "avg_accuracy": None}
        for a in agg_rows:
            c = str(a["task_class"])
            entry = per_class.setdefault(c, {"enabled": self.is_class_enabled(c)["enabled"], "reason": ""})
            entry["measured_runs"] = int(a["cnt"])
            entry["avg_accuracy"] = round(float(a["avg_acc"]), 4) if a["avg_acc"] is not None else None

        runs = [
            {
                "shadow_id": str(r["shadow_id"]),
                "task_class": str(r["task_class"]),
                "enabled": bool(r["enabled"]),
                "accuracy_score": r["accuracy_score"],
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]
        return {"per_class": per_class, "recent_runs": runs}


_shadow_singleton: Optional[ShadowModeRunner] = None


def get_shadow_runner() -> ShadowModeRunner:
    global _shadow_singleton
    if _shadow_singleton is None:
        _shadow_singleton = ShadowModeRunner()
    return _shadow_singleton

