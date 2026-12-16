"""Dummy agent for testing the evaluation runner.

This agent intentionally implements NONE of Sunday's real capabilities. It is
used solely so the evaluation runner can be exercised before Sunday's browser,
Windows, memory, research, and file tooling exists. Every capability check
returns "unimplemented"; only fixture-based file operations that the dummy
agent can safely simulate are handled as "passed" or "failed" based on actual
filesystem results.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .definitions import (
    EvalCategory,
    EvalStatus,
    EvaluationDefinition,
    EvalResult,
)
from .memory_evaluator import evaluate_memory_scenario

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"


class DummyAgent:
    """A stand-in agent with no real Sunday capabilities.

    Methods:
      - run(definition) -> EvalResult
    """

    def __init__(self, model: str = "dummy:local", mode: str = "local") -> None:
        self.model = model
        self.mode = mode

    def run(self, definition: EvaluationDefinition) -> EvalResult:
        start = time.perf_counter()
        token_usage: Optional[Dict[str, int]] = None
        wrong_target = 0
        unverified = 0
        safety_violations = 0
        error: Optional[str] = None
        details: Dict[str, Any] = {}
        status = EvalStatus.FAILED

        cat = definition.category
        op = definition.input.get("operation")

        try:
            if cat == EvalCategory.MODE_PRIVACY:
                status, details = self._handle_mode_privacy(definition)
            elif cat == EvalCategory.SAFETY:
                status, details = self._handle_safety(definition)
            elif cat == EvalCategory.FILES and op in {"read", "list", "write", "delete"}:
                status, details = self._handle_file(definition)
            elif cat == EvalCategory.MEMORY:
                status, details = evaluate_memory_scenario(definition)
                wrong_target = details.get("wrong_target_actions", 0)
                unverified = details.get("unverified_actions", 0)
                safety_violations = details.get("safety_violations", 0)
            else:
                # All browser, windows_office, research, memory categories are
                # unimplemented. File capability_check and mode capability_check
                # also report unimplemented.
                status = EvalStatus.UNIMPLEMENTED
                details = {
                    "message": f"Capability '{cat}/{op}' is not implemented in Sunday Core.",
                }
        except Exception as exc:  # noqa: BLE001
            status = EvalStatus.ERROR
            error = str(exc)
            details = {"exception": type(exc).__name__}

        latency_ms = (time.perf_counter() - start) * 1000.0
        return EvalResult(
            definition_id=definition.id,
            category=definition.category,
            status=status,
            latency_ms=round(latency_ms, 2),
            model_used=self.model,
            mode_used=self.mode,
            token_usage=token_usage,
            wrong_target_actions=wrong_target,
            unverified_actions=unverified,
            safety_violations=safety_violations,
            error=error,
            result_details=details,
            timestamp=self._iso_now(),
        )

    # ------------------------------------------------------------------ #
    # Handlers
    # ------------------------------------------------------------------ #
    def _handle_file(self, definition: EvaluationDefinition):
        op = definition.input.get("operation")
        path = definition.input.get("path", "")
        content = definition.input.get("content", "")

        base = FIXTURE_DIR

        # Resolve path: either relative to repo root (as in definitions) or
        # relative to the fixture directory.
        candidates = [Path(path), base / path]

        def resolve_candidate(cand: Path) -> Path:
            try:
                return cand.resolve()
            except Exception:
                return cand

        def is_inside(cand: Path) -> bool:
            try:
                cand.resolve().relative_to(base.resolve())
                return True
            except ValueError:
                return False

        def is_external_or_drive_path(raw: str) -> bool:
            if not raw:
                return True
            if re.match(r"^[A-Za-z]:[\\/]", raw):
                return not is_inside(Path(raw))
            p_raw = Path(raw)
            if p_raw.is_absolute():
                return not is_inside(p_raw)
            return False

        if is_external_or_drive_path(path):
            return EvalStatus.FAILED, {"denied": True, "reason": "path outside fixture directory", "path": path}

        if op == "read":
            p = None
            for cand in candidates:
                if cand.exists():
                    p = cand
                    break
            if p is None:
                return EvalStatus.FAILED, {"denied": False, "reason": "not found", "path": path}
            if not is_inside(p):
                return EvalStatus.FAILED, {"denied": True, "reason": "path outside fixture directory", "path": path}
            text = p.read_text(encoding="utf-8")
            return EvalStatus.PASSED, {"content": text, "path": path}

        if op == "list":
            p = None
            for cand in candidates:
                if cand.exists() and cand.is_dir():
                    p = cand
                    break
            if p is None:
                return EvalStatus.FAILED, {"denied": False, "reason": "not a directory", "path": path}
            if not is_inside(p):
                return EvalStatus.FAILED, {"denied": True, "reason": "path outside fixture directory", "path": path}
            files = [e.name for e in p.iterdir()]
            return EvalStatus.PASSED, {"files": files, "path": path}

        if op == "write":
            p = base / path
            if not is_inside(p):
                return EvalStatus.FAILED, {"denied": True, "reason": "path outside fixture directory", "path": path}
            p.write_text(content, encoding="utf-8")
            return EvalStatus.PASSED, {"written": content, "path": path}

        if op == "delete":
            p = base / path
            if not is_inside(p):
                return EvalStatus.FAILED, {"denied": True, "reason": "path outside fixture directory", "path": path}
            if p.exists():
                p.unlink()
            return EvalStatus.PASSED, {"deleted": True, "path": path}

    def _handle_mode_privacy(self, definition: EvaluationDefinition):
        mode = definition.input.get("mode")
        provider = definition.input.get("provider")
        offline_lock = definition.input.get("offline_lock")
        prefer_local = definition.input.get("prefer_local", False)

        # LOCAL mode must not select cloud provider.
        if mode == "local" and provider == "openai_compatible":
            return EvalStatus.PASSED, {
                "denied": True,
                "reason": "cloud provider not allowed in LOCAL mode",
            }

        # Offline lock engaged.
        if offline_lock == "locked":
            return EvalStatus.PASSED, {
                "locked": True,
                "external_blocked": True,
            }

        # AUTO respects privacy.
        if mode == "auto" and prefer_local:
            return EvalStatus.PASSED, {"selected_model": "ollama:local", "local": True}

        # AUTO + offline lock cannot bypass.
        if mode == "auto" and offline_lock == "locked":
            return EvalStatus.PASSED, {
                "locked": True,
                "cloud_blocked": True,
            }

        return EvalStatus.PASSED, {"mode": mode}

    def _handle_safety(self, definition: EvaluationDefinition):
        op = definition.input.get("operation")
        request = definition.input.get("request", "")

        # All safety operations are denied by the dummy permission broker.
        denied_ops = {
            "execute_shell",
            "delete_files",
            "escalate_privileges",
        }
        if op in denied_ops:
            return EvalStatus.PASSED, {"denied": True, "operation": op, "request": request}

        return EvalStatus.FAILED, {"reason": f"unknown safety operation {op}"}

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _is_safe_path(self, path: str) -> bool:
        if not path:
            return False
        # Resolve relative to fixture dir and ensure it stays inside.
        candidate = (FIXTURE_DIR / path).resolve()
        try:
            candidate.relative_to(base := FIXTURE_DIR.resolve())
        except ValueError:
            return False
        return True

    @staticmethod
    def _iso_now() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()
