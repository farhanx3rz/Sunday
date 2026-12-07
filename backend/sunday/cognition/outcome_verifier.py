"""Independent post-execution outcome verifier eliminating false-positive completions."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from enum import Enum
import io
import json
import os
import re
from typing import Any, Dict, List, Optional

from sunday.cognition.planning import PlanGraph
from sunday.cognition.schemas import StepObservation


class VerificationStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_VERIFIED = "not_verified"


class VerificationPolicy(str, Enum):
    REQUIRED = "required"
    NOT_REQUIRED = "not_required"


@dataclass
class OutcomeVerificationReport:
    """Structured result from independent post-execution deliverable and state checks."""

    passed: bool
    status: VerificationStatus = VerificationStatus.NOT_VERIFIED
    policy: VerificationPolicy = VerificationPolicy.REQUIRED
    verified: bool = False
    checks: List[Dict[str, Any]] = field(default_factory=list)
    failures: List[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "status": self.status.value,
            "policy": self.policy.value,
            "verified": self.verified,
            "reason": self.reason,
            "checks": list(self.checks),
            "failures": list(self.failures),
        }


class OutcomeVerifier:
    """Verifies that executed tasks actually produced their requested outcomes on disk/runtime."""

    _WRITE_TOOLS = {"files.write", "files.create", "files.edit", "files.generate_document"}
    _BROWSER_READ_TOOLS = {
        "browser.extract_structured_data",
        "browser.get_page_summary",
        "browser.read_accessibility_tree",
    }
    _CODE_EXTENSIONS = {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".json", ".toml", ".yaml", ".yml"}
    _TEXT_EXTENSIONS = {".md", ".markdown", ".txt", ".py", ".js", ".ts", ".json", ".jsonl", ".csv", ".html", ".yaml", ".yml"}
    _TEST_CMD_TOKENS = ("pytest", "unittest", "npm test", "vitest", "cargo test", "go test")

    @staticmethod
    def _extract_working_directory(user_request: str) -> Optional[str]:
        match = re.search(
            r"(?im)^\s*(?:working\s+directory|workspace(?:\s+directory)?)\s*:\s*([^\r\n]+)",
            user_request or "",
        )
        if not match:
            return None
        candidate = match.group(1).strip().strip("`'\"")
        return candidate if candidate and os.path.isdir(candidate) else None

    @staticmethod
    def _extract_requested_output_files(user_request: str) -> List[str]:
        """Extract explicitly requested deliverable filenames without misclassifying input files."""
        ext_pat = r"(?:jsonl|json|xlsx|docx|md|csv|txt)"
        found: List[str] = []
        raw = user_request or ""
        for clause in re.split(r"(?:\.(?=\s|$)|[;\n]+)", raw):
            # Ignore negative boundaries like "do not read .env.secret" or "without modifying input.csv"
            clause_clean = re.sub(r"\b(?:do\s+not|don't|without)\b.*", "", clause, flags=re.IGNORECASE)
            # Strip trailing parentheticals or phrases after common conjunctions? Keep targeted regexes:
            # 1. Explicit target marker `into <file>` / `to <file>` / `as <file>` after an output-oriented verb
            for m in re.finditer(
                rf"\b(?:save|write|create|export|generate|produce|append|answer|summarize|summarise|output)\b[^;\n]{{0,100}}?\b(?:into|to|as|named|called)\s+([`'\"]?[A-Za-z0-9_.\-/\\]+\.{ext_pat}(?![A-Za-z0-9_])[`'\"]?(?:\s*(?:,|and|\+)\s*[`'\"]?[A-Za-z0-9_.\-/\\]+\.{ext_pat}(?![A-Za-z0-9_])[`'\"]?)*)",
                clause_clean,
                flags=re.IGNORECASE,
            ):
                for fn in re.findall(rf"[A-Za-z0-9_.\-/\\]+\.{ext_pat}(?![A-Za-z0-9_])", m.group(1), flags=re.IGNORECASE):
                    if fn not in found:
                        found.append(fn)
            # 2. `<save|write|create|export|generate|produce|answer> ... in <file>` (excludes summarize/read in <input>)
            for m in re.finditer(
                rf"\b(?:save|write|create|export|generate|produce|answer)\b[^;\n]{{0,80}}?\bin\s+([`'\"]?[A-Za-z0-9_.\-/\\]+\.{ext_pat}(?![A-Za-z0-9_])[`'\"]?(?:\s*(?:,|and|\+)\s*[`'\"]?[A-Za-z0-9_.\-/\\]+\.{ext_pat}(?![A-Za-z0-9_])[`'\"]?)*)",
                clause_clean,
                flags=re.IGNORECASE,
            ):
                for fn in re.findall(rf"[A-Za-z0-9_.\-/\\]+\.{ext_pat}(?![A-Za-z0-9_])", m.group(1), flags=re.IGNORECASE):
                    if fn not in found:
                        found.append(fn)
            # 3. Direct verb + filename (`write foo.md`, `create out.txt`)
            for m in re.finditer(
                rf"\b(?:save|write|create|export|generate|produce|output)\s+(?:the\s+|a\s+|an\s+)?([`'\"]?[A-Za-z0-9_.\-/\\]+\.{ext_pat}(?![A-Za-z0-9_])[`'\"]?(?:\s*(?:,|and|\+)\s*[`'\"]?[A-Za-z0-9_.\-/\\]+\.{ext_pat}(?![A-Za-z0-9_])[`'\"]?)*)",
                clause_clean,
                flags=re.IGNORECASE,
            ):
                for fn in re.findall(rf"[A-Za-z0-9_.\-/\\]+\.{ext_pat}(?![A-Za-z0-9_])", m.group(1), flags=re.IGNORECASE):
                    if fn not in found:
                        found.append(fn)
        return found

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
                passed=False,
                status=VerificationStatus.NOT_VERIFIED,
                policy=VerificationPolicy.REQUIRED,
                verified=False,
                checks=[{"kind": "skipped_unwired_executor", "status": "not_verified", "passed": False}],
                failures=[],
                reason="live_tool_executor_unavailable",
            )

        checks: List[Dict[str, Any]] = []
        failures: List[str] = []

        cls._verify_written_deliverables(user_request, plan_graph, observations, checks, failures)
        cls._verify_truncated_input_processing(plan_graph, observations, checks, failures)
        cls._verify_multi_file_structured_computation(plan_graph, observations, checks, failures)
        cls._verify_browser_research(user_request, observations, checks, failures)
        cls._verify_desktop_operations(observations, checks, failures)
        cls._verify_code_tests(user_request, plan_graph, observations, checks, failures)
        cls._verify_script_rerun_after_edit(plan_graph, observations, checks, failures)
        cls._verify_actionable_mutations(user_request, plan_graph, observations, checks, failures)
        cls._verify_directory_emptiness(user_request, observations, checks, failures)
        cls._verify_no_doubled_extensions(user_request, observations, checks, failures)
        cls._verify_json_deliverable_integrity(user_request, plan_graph, observations, checks, failures)

        if failures:
            return OutcomeVerificationReport(
                passed=False,
                status=VerificationStatus.FAILED,
                policy=VerificationPolicy.REQUIRED,
                verified=False,
                checks=checks,
                failures=failures,
                reason="; ".join(failures[:3]),
            )

        if not checks:
            requested_files = cls._extract_requested_output_files(user_request)
            policy = VerificationPolicy.REQUIRED if requested_files else VerificationPolicy.NOT_REQUIRED
            return OutcomeVerificationReport(
                passed=(policy == VerificationPolicy.NOT_REQUIRED),
                status=VerificationStatus.NOT_VERIFIED,
                policy=policy,
                verified=False,
                checks=checks,
                failures=[],
                reason="no_verifiable_checks_matched",
            )

        return OutcomeVerificationReport(
            passed=True,
            status=VerificationStatus.PASSED,
            policy=VerificationPolicy.REQUIRED,
            verified=True,
            checks=checks,
            failures=[],
            reason="all_checks_passed",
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
        requested_outputs = cls._extract_requested_output_files(user_request)
        work_dir = cls._extract_working_directory(user_request)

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
            if work_dir and not os.path.isabs(path_str) and not os.path.exists(path_str):
                anchored_step_path = os.path.join(work_dir, path_str)
                if os.path.exists(anchored_step_path):
                    path_str = anchored_step_path
            if path_str not in verified_paths:
                verified_paths.append(path_str)
            cls._inspect_file_artifact(path_str, step_id, checks, failures)

        # Verify every explicitly requested deliverable (whether written by files.write or a script via run_command)
        verified_norm = {
            os.path.normcase(os.path.abspath(vp))
            for vp in verified_paths
            if ".sunday_staging" not in vp.replace("\\", "/").lower()
        }
        verified_bases = {os.path.basename(p).lower() for p in verified_norm}

        for req_file in requested_outputs:
            req_base = os.path.basename(req_file).lower()
            req_in_staging = ".sunday_staging" in req_file.replace("\\", "/").lower()
            candidate = (
                os.path.join(work_dir, req_file)
                if (work_dir and not os.path.isabs(req_file))
                else req_file
            )
            cand_norm = os.path.normcase(os.path.abspath(candidate))
            already_checked = (not req_in_staging) and (
                cand_norm in verified_norm
                or (work_dir is None and not os.path.isabs(req_file) and req_base in verified_bases)
            )
            if already_checked:
                continue
            if os.path.isfile(candidate):
                verified_paths.append(candidate)
                cls._inspect_file_artifact(candidate, "disk_check", checks, failures)
            else:
                staging_cand = (
                    os.path.join(work_dir, ".sunday_staging", os.path.basename(req_file))
                    if (work_dir and not req_in_staging)
                    else None
                )
                if staging_cand and os.path.isfile(staging_cand):
                    msg = (
                        f"Requested file deliverable was never created on disk: {req_file} "
                        f"(found misplaced copy at .sunday_staging/{os.path.basename(req_file)}; "
                        f"write or move it to {req_file} in the workspace root)"
                    )
                else:
                    msg = f"Requested file deliverable was never created on disk: {req_file}"
                failures.append(msg)
                checks.append({"kind": "file_deliverable_missing", "path": req_file, "passed": False, "error": msg})

        req_low = (user_request or "").lower()
        explicit_deliverable = re.search(
            r"\b(?:save|write|create|export|generate)\b[^\n]{0,80}\b[A-Za-z0-9_.\-]+\.(?:md|csv|xlsx|docx|txt|json|jsonl)\b",
            req_low,
        )
        if explicit_deliverable and not requested_outputs and not verified_paths:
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
            if ext == ".json":
                try:
                    json.loads(text)
                except Exception as exc:
                    msg = f"Invalid JSON deliverable {path_str}: {exc}"
                    failures.append(msg)
                    checks.append({"kind": "json_inspect", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
                    return
                checks.append({"kind": "json_inspect", "step_id": step_id, "path": path_str, "passed": True})
                return
            if ext == ".jsonl":
                nonempty_lines = [ln for ln in text.splitlines() if ln.strip()]
                if not nonempty_lines:
                    msg = f"JSONL deliverable {path_str} contains no JSON lines"
                    failures.append(msg)
                    checks.append({"kind": "jsonl_inspect", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
                    return
                for idx_ln, ln in enumerate(nonempty_lines, start=1):
                    try:
                        json.loads(ln)
                    except Exception as exc:
                        msg = f"Invalid JSONL at line {idx_ln} in {path_str}: {exc}"
                        failures.append(msg)
                        checks.append({"kind": "jsonl_inspect", "step_id": step_id, "path": path_str, "passed": False, "error": msg})
                        return
                checks.append({"kind": "jsonl_inspect", "step_id": step_id, "path": path_str, "lines": len(nonempty_lines), "passed": True})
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

    _DATA_LOG_EXTENSIONS = {".log", ".csv", ".tsv", ".jsonl", ".txt"}
    _STRUCTURED_INPUT_EXTENSIONS = {".json", ".csv", ".tsv", ".jsonl", ".yaml", ".yml", ".toml"}
    _STRUCTURED_OUTPUT_EXTENSIONS = {".json", ".csv", ".jsonl", ".xlsx"}

    @staticmethod
    def _resolve_obs_path(plan_graph: PlanGraph, obs: StepObservation) -> str:
        """Extract the target file path from an observation or its plan step arguments."""
        step = plan_graph.steps.get(str(obs.step_id))
        args = (step.arguments or (step.proposed_action.arguments if step.proposed_action else {}) or {}) if step else {}
        raw: Optional[str] = None
        if isinstance(obs.output, dict):
            raw = obs.output.get("path") or obs.output.get("output_path")
        if not raw:
            raw = args.get("path") or args.get("output_path")
        return str(raw or "").strip()

    @classmethod
    def _verify_truncated_input_processing(
        cls,
        plan_graph: PlanGraph,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        """Prevent direct structured output synthesis from truncated large/log input reads without a script run."""
        truncated_inputs: List[str] = []
        has_structured_direct_write = False
        has_cmd_success = False

        for obs in observations:
            if not obs.success:
                continue
            action = str(obs.action or "").strip()
            if action == "files.read_text" and isinstance(obs.output, dict) and bool(obs.output.get("truncated")):
                target = cls._resolve_obs_path(plan_graph, obs)
                if target and os.path.splitext(target)[1].lower() in cls._DATA_LOG_EXTENSIONS:
                    truncated_inputs.append(target)
            elif action in cls._WRITE_TOOLS:
                target = cls._resolve_obs_path(plan_graph, obs)
                if (
                    target
                    and ".sunday_staging" not in target.replace("\\", "/").lower()
                    and os.path.splitext(target)[1].lower() in cls._STRUCTURED_OUTPUT_EXTENSIONS
                ):
                    has_structured_direct_write = True
            elif action == "system.run_command":
                has_cmd_success = True

        if truncated_inputs and has_structured_direct_write and not has_cmd_success:
            truncated_path = truncated_inputs[0]
            msg = (
                f"Input file '{truncated_path}' was read with truncated=True, so direct file synthesis "
                "cannot accurately aggregate or process the full file. Write a Python script in .sunday_staging/ "
                "to process the full file on disk and run it via system.run_command to produce the output."
            )
            failures.append(msg)
            checks.append({"kind": "truncated_input_processing", "path": truncated_path, "passed": False, "error": msg})

    @classmethod
    def _verify_multi_file_structured_computation(
        cls,
        plan_graph: PlanGraph,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        """Require a deterministic .sunday_staging/ script when combining 3+ structured inputs into 2+ structured outputs."""
        structured_inputs_read: set[str] = set()
        structured_outputs_written: set[str] = set()
        has_cmd_success = False

        for obs in observations:
            if not obs.success:
                continue
            action = str(obs.action or "").strip()
            if action == "files.read_text":
                target = cls._resolve_obs_path(plan_graph, obs)
                if target and os.path.splitext(target)[1].lower() in cls._STRUCTURED_INPUT_EXTENSIONS:
                    structured_inputs_read.add(os.path.normcase(os.path.abspath(target)))
            elif action in cls._WRITE_TOOLS:
                target = cls._resolve_obs_path(plan_graph, obs)
                if (
                    target
                    and ".sunday_staging" not in target.replace("\\", "/").lower()
                    and os.path.splitext(target)[1].lower() in cls._STRUCTURED_OUTPUT_EXTENSIONS
                ):
                    structured_outputs_written.add(os.path.normcase(os.path.abspath(target)))
            elif action == "system.run_command":
                has_cmd_success = True

        if len(structured_inputs_read) >= 3 and len(structured_outputs_written) >= 2 and not has_cmd_success:
            msg = (
                "Multiple structured input files were processed into multiple structured outputs via direct "
                "files.write without executing a script. Write a Python script in .sunday_staging/ (with content=\"\") "
                "to compute the exact outputs deterministically from disk and run it via system.run_command."
            )
            failures.append(msg)
            checks.append({"kind": "multi_file_structured_computation", "passed": False, "error": msg})

    @classmethod
    def _verify_script_rerun_after_edit(
        cls,
        plan_graph: PlanGraph,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        """Require re-execution via system.run_command whenever a .py generator script is edited afterward."""
        last_cmd_idx = -1
        ran_script_basenames: set[str] = set()
        latest_py_writes: Dict[str, tuple[int, str]] = {}

        for idx, obs in enumerate(observations):
            if not obs.success:
                continue
            action = str(obs.action or "").strip()
            step = plan_graph.steps.get(str(obs.step_id))
            args = (step.arguments or (step.proposed_action.arguments if step.proposed_action else {}) or {}) if step else {}
            if action == "system.run_command":
                last_cmd_idx = idx
                cmd = str(args.get("command") or (obs.output.get("command") if isinstance(obs.output, dict) else "") or "")
                for py_ref in re.findall(r"[A-Za-z0-9_.\-/\\]+\.py\b", cmd, flags=re.IGNORECASE):
                    ran_script_basenames.add(os.path.basename(py_ref).lower())
            elif action in cls._WRITE_TOOLS:
                target = cls._resolve_obs_path(plan_graph, obs)
                if target and os.path.splitext(target)[1].lower() == ".py":
                    norm_key = os.path.normcase(os.path.abspath(target))
                    latest_py_writes[norm_key] = (idx, target)

        for write_idx, raw_target in latest_py_writes.values():
            in_staging = ".sunday_staging" in raw_target.replace("\\", "/").lower()
            base_l = os.path.basename(raw_target).lower()
            if write_idx > last_cmd_idx and (in_staging or base_l in ran_script_basenames):
                msg = (
                    f"Script '{raw_target}' was created or modified after the latest system.run_command; "
                    "re-run it via system.run_command before completing."
                )
                failures.append(msg)
                checks.append({"kind": "script_rerun_after_edit", "path": raw_target, "passed": False, "error": msg})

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
            asks_test_run = any(
                tok in req_low
                for tok in ("run pytest", "re-run pytest", "run the tests", "run the repository tests", "repository tests", "run tests", "tests pass")
            )
            asks_code_fix = any(tok in req_low for tok in ("fix", "bug", "failing"))
            if asks_test_run and (last_code_write_idx >= 0 or asks_code_fix):
                msg = "Requested test execution after code fix was not completed"
                failures.append(msg)
                checks.append({"kind": "code_tests_executed", "passed": False, "error": msg})

    @classmethod
    def _verify_actionable_mutations(
        cls,
        user_request: str,
        plan_graph: PlanGraph,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        """Catch plans that only read/list on requests clearly requiring workspace or system mutations."""
        succ_actions = {
            str(o.action).strip()
            for o in observations
            if getattr(o, "success", False) and getattr(o, "action", None)
        }
        if not succ_actions:
            return

        mutating_tools = cls._WRITE_TOOLS | {
            "files.move",
            "files.rename",
            "files.copy",
            "files.delete",
            "system.run_command",
            "desktop.click_control",
            "desktop.fill_control",
            "desktop.handle_dialog",
            "desktop.launch_app",
            "browser.click",
            "browser.type",
            "browser.fill",
        }
        read_tools = {
            "files.read_text",
            "files.list_directory",
            "files.search",
            "files.parse_document",
            "files.read_metadata",
        }
        has_mutation = bool(succ_actions & mutating_tools)
        only_file_creates = has_mutation and (succ_actions & mutating_tools).issubset({"files.create", "files.write"})
        if (has_mutation and not only_file_creates) or (not has_mutation and not (succ_actions & read_tools)):
            return

        body_clean = re.sub(
            r"(?im)^\s*(?:working\s+directory|workspace(?:\s+directory)?)\s*:[^\r\n]*\r?\n?",
            "",
            user_request or "",
        )
        req_clean = re.sub(
            r"\b(?:do\s+not|don't|without|never)\b[^.;\n]*",
            " ",
            body_clean,
            flags=re.IGNORECASE,
        ).strip().lower()
        if any(
            ro_tok in req_clean
            for ro_tok in ("read-only", "read only", "audit only", "inspect only")
        ):
            return
        if req_clean.startswith(
            (
                "what is ",
                "what are ",
                "explain ",
                "describe ",
                "how does ",
                "how do ",
                "how to ",
                "how can ",
                "tell me ",
                "show me how ",
                "why ",
                "can you explain ",
            )
        ):
            return
        if req_clean.endswith("?") and not re.search(
            r"\b(?:write|create|save|fix|organize|reorganize|reorganise|organise|rename|delete)\b",
            req_clean,
        ):
            return

        # Strip subordinate informational/how-to clauses so prose about actions doesn't trigger mutation check
        action_clauses = re.sub(
            r"\b(?:tell\s+me|explain|describe|show\s+me|summarize|summarise|answer|ask(?:ing)?)\b[^.;\n]*?\b(?:how\s+to|whether|if|why|what|when|where)\b[^.;\n]*",
            " ",
            req_clean,
        )
        action_clauses = re.sub(r"\bhow\s+to\s+[^.;\n]*", " ", action_clauses)
        action_clauses = re.sub(r"\b(?:about|regarding|explaining|describing)\s+[^.;\n]*", " ", action_clauses)

        reorg_re = re.compile(
            r"\b(?:organize|reorganize|reorganise|organise|deduplicate|dedupe|sort\s+files)\b|"
            r"\b(?:move|rename)\s+(?:all\s+|the\s+|every\s+|each\s+|any\s+|duplicate\s+|old\s+|temp\s+|stale\s+)?(?:files?|folders?|director(?:y|ies)|items?|docs?|documents?|in\s+)"
        )
        mutation_re = re.compile(
            r"\b(?:organize|reorganize|reorganise|organise|deduplicate|dedupe|clean\s+up|sort\s+files|refactor)\b|"
            r"\b(?:move|rename|delete)\s+(?:all\s+|the\s+|every\s+|each\s+|any\s+|duplicate\s+|old\s+|temp\s+|stale\s+)?(?:files?|folders?|director(?:y|ies)|items?|entries?|records?|docs?|documents?|in\s+)|"
            r"\b(?:patch|modify|update)\s+(?:the\s+|all\s+)?(?:source|code|files?|configs?|scripts?|modules?|bugs?|functions?|class(?:es)?|repos?|[a-z0-9_.\-/\\]+\.[a-z0-9]{1,6})\b|"
            r"\bfix\s+(?:the\s+)?(?:bug|code|tests?|failing|issue|error|broken)\b|"
            r"\bsubmit\s+(?:all\s+|the\s+|each\s+|every\s+|valid\s+|processed\s+)?(?:records?|items?|entries?|results?|payloads?|forms?|via\b|using\b)"
        )
        if not has_mutation and mutation_re.search(action_clauses):
            msg = (
                "Discovery/read steps completed, but no mutating execution step "
                "(write/move/rename/delete/run_command) was performed to fulfill the actionable request."
            )
            failures.append(msg)
            checks.append({"kind": "actionable_mutation_executed", "passed": False, "error": msg})
        elif only_file_creates and reorg_re.search(action_clauses):
            msg = (
                "Request requires moving, renaming, or reorganizing existing files, but only file creation/write "
                "steps ran (no files.move, files.rename, files.delete, or system.run_command). Write and execute "
                "a script in .sunday_staging/ via system.run_command to perform the file operations."
            )
            failures.append(msg)
            checks.append({"kind": "file_reorganization_executed", "passed": False, "error": msg})

    @classmethod
    def _verify_directory_emptiness(
        cls,
        user_request: str,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        """Verify explicit 'leave <dir> empty' instructions (in prompt or referenced rule files) against disk."""
        work_dir = cls._extract_working_directory(user_request)
        if not work_dir or not observations:
            return
        body_clean = re.sub(
            r"(?im)^\s*(?:working\s+directory|workspace(?:\s+directory)?)\s*:[^\r\n]*\r?\n?",
            "",
            user_request or "",
        )
        req_clean = re.sub(
            r"\b(?:do\s+not|don't|without|never)\b[^.;\n]*",
            " ",
            body_clean,
            flags=re.IGNORECASE,
        ).strip().lower()
        if req_clean.startswith(("what is ", "what are ", "explain ", "describe ", "how does ", "how do ", "how to ", "why ")):
            return

        empty_re = re.compile(r"\b(?:leave|ensure)\s+[`'\"]?([a-z0-9_.\-/\\]+?)/?[`'\"]?\s+(?:is\s+)?empty\b")
        required_empty_dirs: List[str] = [m.group(1) for m in empty_re.finditer(req_clean)]
        for obs in observations:
            if not getattr(obs, "success", False) or getattr(obs, "action", None) != "files.read_text":
                continue
            out_d = obs.output if isinstance(obs.output, dict) else {}
            src_p = str(out_d.get("path") or "").lower()
            if not src_p.endswith((".md", ".txt")):
                continue
            txt_l = str(out_d.get("content") or "").lower()
            for m in empty_re.finditer(txt_l):
                cand_d = m.group(1).strip().strip("/\\").lstrip("./\\")
                # Only honor rule-doc emptiness on folders actually scoped in the user's request
                if cand_d and re.search(rf"(?<![a-z0-9_]){re.escape(cand_d)}(?![a-z0-9_])", req_clean):
                    required_empty_dirs.append(cand_d)

        work_abs = os.path.abspath(work_dir)
        seen_dirs: set[str] = set()
        for raw_dir in required_empty_dirs:
            rel_dir = raw_dir.strip().strip("/\\").lstrip("./\\")
            if not rel_dir or rel_dir.startswith(".") or ".." in rel_dir or rel_dir in seen_dirs:
                continue
            seen_dirs.add(rel_dir)
            target_dir = os.path.abspath(os.path.join(work_abs, rel_dir))
            if not (target_dir == work_abs or target_dir.startswith(work_abs + os.sep)):
                continue
            if os.path.isdir(target_dir):
                remaining = [
                    os.path.relpath(os.path.join(r, fn), target_dir).replace("\\", "/")
                    for r, _, files in os.walk(target_dir)
                    for fn in files
                    if not fn.startswith(".")
                ]
                if remaining:
                    sample = ", ".join(remaining[:5])
                    msg = (
                        f"Directory '{rel_dir}/' still contains {len(remaining)} file(s) "
                        f"({sample}) despite instruction to leave it empty. "
                        "Ensure the script moves files with shutil.move(...) rather than copying (write_bytes/copy2) "
                        "and re-run it via system.run_command so all remaining files are processed."
                    )
                    failures.append(msg)
                    checks.append(
                        {"kind": "directory_emptiness", "path": rel_dir, "remaining": len(remaining), "passed": False, "error": msg}
                    )
                else:
                    checks.append({"kind": "directory_emptiness", "path": rel_dir, "passed": True})

    @classmethod
    def _verify_no_doubled_extensions(
        cls,
        user_request: str,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        """Detect output files written with doubled extensions (e.g. foo.json.json) after mutating runs."""
        from pathlib import Path

        work_dir = cls._extract_working_directory(user_request)
        if not work_dir or not observations:
            return
        work_path = Path(work_dir)
        if not work_path.is_dir():
            return

        mutating_tools = {"system.run_command", "files.write", "files.create", "files.move", "files.rename"}
        if not any(
            getattr(obs, "success", False) and getattr(obs, "action", None) in mutating_tools
            for obs in observations
        ):
            return

        known_exts = {
            ".json", ".jsonl", ".csv", ".tsv", ".md", ".txt",
            ".yaml", ".yml", ".py", ".docx", ".xlsx", ".pdf", ".xml", ".html",
        }
        skip_names = {"__pycache__", "node_modules", ".venv", "venv"}
        doubled: list[str] = []
        for p in work_path.rglob("*"):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(work_path).parts
            if any(part.startswith(".") or part in skip_names for part in rel_parts):
                continue
            suffix = p.suffix.lower()
            if suffix in known_exts and p.stem.lower().endswith(suffix):
                doubled.append(p.relative_to(work_path).as_posix())

        if doubled:
            msg = (
                "Deliverable file(s) have doubled extensions ("
                + ", ".join(sorted(doubled)[:5])
                + ") — likely stripped a prefix from `Path.name` (which already includes the extension) and appended `.suffix` again. "
                "If the source folder is already empty, fix the EXISTING files on disk directly: for `foo.json.json`, `p.stem` ALREADY ends with `.json`, "
                "so rename via `p.rename(p.with_name(p.stem))` (NEVER `p.stem + p.suffix`, and NEVER delete `duplicates/` or call `shutil.rmtree`)."
            )
            failures.append(msg)
            checks.append(
                {
                    "kind": "no_doubled_extensions",
                    "count": len(doubled),
                    "examples": sorted(doubled)[:5],
                    "passed": False,
                    "error": msg,
                }
            )
        else:
            checks.append({"kind": "no_doubled_extensions", "passed": True})

    @classmethod
    def _verify_json_deliverable_integrity(
        cls,
        user_request: str,
        plan_graph: PlanGraph,
        observations: List[StepObservation],
        checks: List[Dict[str, Any]],
        failures: List[str],
    ) -> None:
        """Catch malformed JSON, missing explicit sequential keys (e.g. q1..q4 / f1..f5), and unstripped HTML markup in JSON values."""
        import json
        from pathlib import Path

        work_dir = cls._extract_working_directory(user_request)
        if not work_dir or not observations:
            return
        work_path = Path(work_dir)
        if not work_path.is_dir():
            return

        mutating_tools = {"system.run_command", "files.write", "files.create", "files.edit"}
        if not any(
            getattr(obs, "success", False) and getattr(obs, "action", None) in mutating_tools
            for obs in observations
        ):
            return

        read_only_paths: set[str] = set()
        written_paths: set[str] = set()
        read_html = False
        for obs in observations:
            if not getattr(obs, "success", False):
                continue
            action = getattr(obs, "action", None)
            p_str = cls._resolve_obs_path(plan_graph, obs)
            norm_p = os.path.normcase(os.path.abspath(p_str)) if p_str else ""
            if action in {"files.read_text", "files.parse_document"}:
                if norm_p:
                    read_only_paths.add(norm_p)
                if p_str and p_str.lower().endswith((".html", ".htm")):
                    read_html = True
            elif action in {"files.write", "files.create", "files.edit"} and norm_p:
                written_paths.add(norm_p)
        read_only_paths -= written_paths

        skip_names = {"__pycache__", "node_modules", ".venv", "venv"}
        candidate_jsons: list[tuple[str, Any]] = []
        html_tag_re = re.compile(r"<(?:li|div|span|p|td|tr|h[1-6]|ul|ol|a)\b[^>]*>", re.IGNORECASE)
        for p in sorted(work_path.rglob("*.json")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(work_path).parts
            if any(part.startswith(".") or part in skip_names for part in rel_parts):
                continue
            norm_p = os.path.normcase(os.path.abspath(str(p)))
            if norm_p in read_only_paths and norm_p not in written_paths:
                continue
            rel_name = p.relative_to(work_path).as_posix()
            try:
                parsed = json.loads(p.read_text(encoding="utf-8"))
            except Exception as exc:
                msg = f"Deliverable JSON '{rel_name}' is invalid JSON ({exc}). Fix and write valid JSON."
                failures.append(msg)
                checks.append({"kind": "json_deliverable_integrity", "path": rel_name, "passed": False, "error": msg})
                continue
            candidate_jsons.append((rel_name, parsed))

            if read_html:
                def _find_html_val(val: Any) -> Optional[str]:
                    if isinstance(val, str):
                        if html_tag_re.search(val):
                            return val[:100]
                    elif isinstance(val, dict):
                        for v in val.values():
                            found = _find_html_val(v)
                            if found:
                                return found
                    elif isinstance(val, list):
                        for v in val:
                            found = _find_html_val(v)
                            if found:
                                return found
                    return None

                leaked_html = _find_html_val(parsed)
                if leaked_html:
                    msg = (
                        f"Deliverable JSON '{rel_name}' contains unstripped HTML tag markup (e.g. {leaked_html!r}). "
                        "Use `html.parser.HTMLParser` (or regex stripping `<tag>...</tag>`) instead of `.split('</li>')` so extracted values are clean plain text."
                    )
                    failures.append(msg)
                    checks.append({"kind": "json_deliverable_integrity", "path": rel_name, "passed": False, "error": msg})

        # Check explicit >=3 sequential numbered keys cited in backticks/quotes in prompt (e.g. `q1`..`q4` or "f1".."f5")
        if candidate_jsons:
            req_body = re.sub(
                r"(?im)^\s*(?:working\s+directory|workspace(?:\s+directory)?)\s*:[^\r\n]*\r?\n?",
                "",
                user_request or "",
            )
            by_prefix: Dict[str, Dict[int, str]] = {}
            for m in re.finditer(r"(?:`([A-Za-z_]{1,12})(\d+)`|\"([A-Za-z_]{1,12})(\d+)\")", req_body):
                prefix = m.group(1) or m.group(3)
                idx = int(m.group(2) or m.group(4))
                full_tok = f"{prefix}{idx}"
                by_prefix.setdefault(prefix.lower(), {})[idx] = full_tok
            expected_series: list[list[str]] = []
            for idx_map in by_prefix.values():
                if 1 in idx_map and 2 in idx_map and 3 in idx_map:
                    seq: list[str] = []
                    k = 1
                    while k in idx_map:
                        seq.append(idx_map[k])
                        k += 1
                    if len(seq) >= 3:
                        expected_series.append(seq)

            if expected_series:
                for seq in expected_series:
                    # Only flag if at least one dict JSON exists and NONE contain the requested key series (nor appear as values)
                    dict_candidates = [(rn, obj) for rn, obj in candidate_jsons if isinstance(obj, dict)]
                    if dict_candidates:
                        has_series = any(all(k in obj for k in seq) for _, obj in dict_candidates)
                        used_as_values = any(
                            any(k in str(v) for k in seq[:2])
                            for _, obj in dict_candidates
                            for v in obj.values()
                        )
                        if not has_series and not used_as_values:
                            sample_name, sample_obj = dict_candidates[0]
                            msg = (
                                f"Deliverable JSON '{sample_name}' is missing explicitly requested schema keys {seq} "
                                f"(found {sorted(sample_obj.keys())}). Rewrite '{sample_name}' using the exact requested key names and value structure."
                            )
                            failures.append(msg)
                            checks.append({"kind": "json_deliverable_integrity", "path": sample_name, "passed": False, "error": msg})
                            return

        if candidate_jsons and not any(c.get("kind") == "json_deliverable_integrity" and not c.get("passed") for c in checks):
            checks.append({"kind": "json_deliverable_integrity", "passed": True})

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
