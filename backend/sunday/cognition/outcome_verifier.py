"""Independent post-execution outcome verifier eliminating false-positive completions."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
import io
import os
import re
from typing import Any, Dict, List, Optional

from sunday.cognition.planning import PlanGraph
from sunday.cognition.schemas import StepObservation


@dataclass
class OutcomeVerificationReport:
    """Structured result from independent post-execution deliverable and state checks."""

    passed: bool
    checks: List[Dict[str, Any]] = field(default_factory=list)
    failures: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "checks": list(self.checks),
            "failures": list(self.failures),
        }


class OutcomeVerifier:
    """Verifies that executed tasks actually produced their requested outcomes on disk/runtime."""

    _WRITE_TOOLS = {"files.write", "files.create", "files.generate_document"}
    _BROWSER_READ_TOOLS = {
        "browser.extract_structured_data",
        "browser.get_page_summary",
        "browser.read_accessibility_tree",
    }
    _CODE_EXTENSIONS = {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".json", ".toml", ".yaml", ".yml"}
    _TEXT_EXTENSIONS = {".md", ".markdown", ".txt", ".py", ".js", ".ts", ".json", ".csv", ".html", ".yaml", ".yml"}
    _TEST_CMD_TOKENS = ("pytest", "unittest", "npm test", "vitest", "cargo test", "go test")

    @classmethod
    def verify(
        cls,
        user_request: str,
        plan_graph: PlanGraph,
        observations: List[StepObservation],
        *,
        has_live_tool_executor: bool,
    ) -> OutcomeVerificationReport:
        """Independently verify file artifacts, spreadsheets, browser evidence, desktop state, and code tests."""
        if not has_live_tool_executor:
            return OutcomeVerificationReport(
                passed=True,
                checks=[{"kind": "skipped_unwired_executor", "passed": True}],
                failures=[],
            )

        checks: List[Dict[str, Any]] = []
        failures: List[str] = []

        cls._verify_written_deliverables(user_request, plan_graph, observations, checks, failures)
        cls._verify_browser_research(user_request, observations, checks, failures)
        cls._verify_desktop_operations(observations, checks, failures)
        cls._verify_code_tests(user_request, plan_graph, observations, checks, failures)

        return OutcomeVerificationReport(
            passed=len(failures) == 0,
            checks=checks,
            failures=failures,
        )

    @classmethod
    def _verify_written_deliverables(
        cls,
        user_request: str,
        plan_graph: PlanGraph,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        obs_by_step: Dict[str, StepObservation] = {str(o.step_id): o for o in observations}
        verified_paths: List[str] = []

        for step_id, step in plan_graph.steps.items():
            tool_id = str(step.tool or (step.proposed_action.tool_id if step.proposed_action else "") or "").strip()
            if tool_id not in cls._WRITE_TOOLS:
                continue
            obs = obs_by_step.get(str(step_id))
            if obs is None or not obs.success:
                continue
            args = step.arguments or (step.proposed_action.arguments if step.proposed_action else {}) or {}
            raw_path: Optional[str] = None
            if isinstance(obs.output, dict):
                raw_path = obs.output.get("path") or obs.output.get("output_path")
            if not raw_path:
                raw_path = args.get("path") or args.get("output_path")
            if not raw_path:
                failures.append(f"Deliverable write step {step_id} did not resolve a target path")
                checks.append({"kind": "file_deliverable", "step_id": step_id, "passed": False, "error": "missing path"})
                continue

            path_str = str(raw_path)
            if path_str not in verified_paths:
                verified_paths.append(path_str)
            cls._inspect_file_artifact(path_str, step_id, checks, failures)

        # Also fail if user explicitly requested creating a concrete file deliverable and zero write steps ran
        req_low = (user_request or "").lower()
        explicit_deliverable = re.search(
            r"\b(?:save|write|create|export|generate)\b[^\n]{0,80}\b[A-Za-z0-9_.\-]+\.(?:md|csv|xlsx|docx|txt|json)\b",
            req_low,
        )
        if explicit_deliverable and not verified_paths:
            msg = "Requested file deliverable was never created on disk"
            failures.append(msg)
            checks.append({"kind": "file_deliverable_missing", "passed": False, "error": msg})

    @classmethod
    def _inspect_file_artifact(
        cls,
        path_str: str,
        step_id: str,
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        if not os.path.isfile(path_str):
            msg = f"Expected deliverable file missing on disk: {path_str}"
            failures.append(msg)
            checks.append({"kind": "file_exists", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
            return

        size_bytes = os.path.getsize(path_str)
        if size_bytes <= 0:
            msg = f"Deliverable file is empty (0 bytes): {path_str}"
            failures.append(msg)
            checks.append({"kind": "file_nonempty", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
            return

        ext = os.path.splitext(path_str)[1].lower()
        if ext in cls._TEXT_EXTENSIONS:
            try:
                with open(path_str, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError as exc:
                msg = f"Unable to read back deliverable {path_str}: {exc}"
                failures.append(msg)
                checks.append({"kind": "file_readback", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
                return

            if not text.strip():
                msg = f"Deliverable file contains only whitespace: {path_str}"
                failures.append(msg)
                checks.append({"kind": "file_readback", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
                return
            if "{{steps." in text:
                msg = f"Deliverable contains unresolved step template placeholders: {path_str}"
                failures.append(msg)
                checks.append({"kind": "file_templates_resolved", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
                return

            if ext == ".csv":
                rows = [r for r in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in r)]
                max_cols = max((len(r) for r in rows), default=0)
                if len(rows) < 2 or max_cols < 2:
                    msg = f"CSV deliverable {path_str} invalid (rows={len(rows)}, cols={max_cols})"
                    failures.append(msg)
                    checks.append({"kind": "csv_inspect", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
                    return
                checks.append({
                    "kind": "csv_inspect",
                    "step_id": step_id,
                    "path": path_str,
                    "rows": len(rows),
                    "cols": max_cols,
                    "passed": True,
                })
                return

        elif ext == ".xlsx":
            try:
                import openpyxl

                wb = openpyxl.load_workbook(path_str, read_only=True, data_only=True)
                try:
                    nonempty_rows = 0
                    for ws in wb.worksheets:
                        for row in ws.iter_rows(values_only=True):
                            if any(cell is not None and str(cell).strip() for cell in row):
                                nonempty_rows += 1
                    if not wb.worksheets or nonempty_rows < 2:
                        msg = f"XLSX workbook {path_str} lacks populated rows (rows={nonempty_rows})"
                        failures.append(msg)
                        checks.append({"kind": "xlsx_inspect", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
                        return
                    checks.append({
                        "kind": "xlsx_inspect",
                        "step_id": step_id,
                        "path": path_str,
                        "sheets": len(wb.worksheets),
                        "rows": nonempty_rows,
                        "passed": True,
                    })
                    return
                finally:
                    wb.close()
            except Exception as exc:
                msg = f"XLSX workbook verification failed for {path_str}: {exc}"
                failures.append(msg)
                checks.append({"kind": "xlsx_inspect", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
                return

        checks.append({
            "kind": "file_readback",
            "step_id": step_id,
            "path": path_str,
            "size_bytes": size_bytes,
            "passed": True,
        })

    @classmethod
    def _verify_browser_research(
        cls,
        user_request: str,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        nav_obs = [o for o in observations if o.action in {"browser.open_url", "browser.navigate"} and o.success]
        if not nav_obs:
            return
        req_low = (user_request or "").lower()
        wants_research = bool(
            re.search(
                r"\b(?:research|compare|extract|summarize|summarise|find|headlines|stories|recommend|recommendation|price|prices|pricing|spec|specs|specifications?)\b",
                req_low,
            )
        )
        if not wants_research:
            return

        extract_obs = [o for o in observations if o.action in cls._BROWSER_READ_TOOLS and o.success]
        blocked_markers = (
            "access denied",
            "attention required",
            "just a moment",
            "verify you are human",
            "captcha",
            "too many requests",
            "403 forbidden",
        )
        valid_extracts = 0
        for o in extract_obs:
            out = o.output if isinstance(o.output, dict) else {"text": str(o.output or "")}
            state = out.get("state") if isinstance(out.get("state"), dict) else {}
            title = str(state.get("title") or "").strip().lower()
            parts = [
                str(out.get("visible_text") or ""),
                str(out.get("text") or ""),
                str(out.get("summary") or ""),
                str(out.get("structured_data") or ""),
                str(out.get("tables") or ""),
                str(out.get("headings") or ""),
                str(out.get("links") or ""),
            ]
            combined = " ".join(p.strip() for p in parts if p and p.strip())
            combined_low = combined.lower()
            is_blocked_page = any(m in title for m in blocked_markers) or (
                len(combined) < 1200 and any(m in combined_low for m in blocked_markers)
            )
            if len(combined) > 10 and not is_blocked_page:
                valid_extracts += 1

        if valid_extracts == 0:
            msg = "Browser navigation ran without any verified non-empty page extraction evidence"
            failures.append(msg)
            checks.append({"kind": "browser_research", "passed": False, "error": msg})
        else:
            checks.append({"kind": "browser_research", "valid_extractions": valid_extracts, "passed": True})

    @classmethod
    def _verify_desktop_operations(
        cls,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        desktop_obs = [o for o in observations if str(o.action or "").startswith("desktop.")]
        if not desktop_obs:
            return
        verified = [
            o
            for o in desktop_obs
            if o.success
            and isinstance(o.output, dict)
            and (
                any(
                    bool(o.output.get(k))
                    for k in ("state", "window", "windows", "processes", "controls", "screenshot_id")
                )
                or o.output.get("hwnd") is not None
            )
        ]
        if not verified:
            msg = "Desktop operation did not verify resulting application state"
            failures.append(msg)
            checks.append({"kind": "desktop_state", "passed": False, "error": msg})
        else:
            checks.append({"kind": "desktop_state", "verified_ops": len(verified), "passed": True})

    @classmethod
    def _verify_code_tests(
        cls,
        user_request: str,
        plan_graph: PlanGraph,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        test_obs_indices: List[tuple[int, int, StepObservation]] = []
        last_code_write_idx = -1

        for idx, obs in enumerate(observations):
            action = str(obs.action or "").strip()
            step = plan_graph.steps.get(str(obs.step_id))
            args = (step.arguments or (step.proposed_action.arguments if step.proposed_action else {}) or {}) if step else {}
            if action in cls._WRITE_TOOLS and obs.success:
                target = str((obs.output or {}).get("path") if isinstance(obs.output, dict) else args.get("path") or "")
                ext = os.path.splitext(target)[1].lower()
                if ext in cls._CODE_EXTENSIONS:
                    last_code_write_idx = idx
            elif action == "system.run_command":
                cmd = str(args.get("command") or (obs.output.get("command") if isinstance(obs.output, dict) else "") or "").lower()
                if any(tok in cmd for tok in cls._TEST_CMD_TOKENS):
                    rc = obs.output.get("return_code") if isinstance(obs.output, dict) else obs.exit_code
                    try:
                        rc_int = int(rc) if rc is not None else (-1 if not obs.success else 0)
                    except (TypeError, ValueError):
                        rc_int = -1
                    test_obs_indices.append((idx, rc_int, obs))

        if test_obs_indices:
            last_idx, last_rc, _ = test_obs_indices[-1]
            if last_rc != 0:
                msg = f"Latest test command exited with non-zero code {last_rc}"
                failures.append(msg)
                checks.append({"kind": "code_tests", "return_code": last_rc, "passed": False, "error": msg})
            elif last_code_write_idx > last_idx:
                msg = "Code file was modified after the latest passing test run; re-run tests required"
                failures.append(msg)
                checks.append({"kind": "code_tests_after_edit", "passed": False, "error": msg})
            else:
                checks.append({"kind": "code_tests", "return_code": 0, "passed": True})
        else:
            req_low = (user_request or "").lower()
            asks_test_run = any(tok in req_low for tok in ("run pytest", "re-run pytest", "run the tests", "tests pass"))
            if asks_test_run and last_code_write_idx >= 0:
                msg = "Requested test execution after code fix was not completed"
                failures.append(msg)
                checks.append({"kind": "code_tests_executed", "passed": False, "error": msg})

    @staticmethod
    def verify_code_engineering_loop(
        workspace_path: str,
        *,
        pytest_rc: int,
        lint_rc: int = 0,
        typecheck_rc: int = 0,
        changed_files: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Engineering-tier build verifier across pytest, lint, and type-check gates."""
        gate_failures: List[str] = []
        if int(pytest_rc) != 0:
            gate_failures.append(f"pytest failed with exit code {pytest_rc}")
        if int(lint_rc) != 0:
            gate_failures.append(f"lint failed with exit code {lint_rc}")
        if int(typecheck_rc) != 0:
            gate_failures.append(f"type-check failed with exit code {typecheck_rc}")
        return {
            "passed": len(gate_failures) == 0,
            "workspace_path": workspace_path,
            "pytest_rc": int(pytest_rc),
            "lint_rc": int(lint_rc),
            "typecheck_rc": int(typecheck_rc),
            "changed_files": list(changed_files or []),
            "failures": gate_failures,
        }

    @staticmethod
    def generate_unified_diff(original_text: str, updated_text: str, file_path: str) -> str:
        """Produce a clean PR-ready unified diff between before and after file contents."""
        import difflib

        lines = list(
            difflib.unified_diff(
                (original_text or "").splitlines(keepends=True),
                (updated_text or "").splitlines(keepends=True),
                fromfile=f"a/{file_path}",
                tofile=f"b/{file_path}",
            )
        )
        return "".join(lines)
