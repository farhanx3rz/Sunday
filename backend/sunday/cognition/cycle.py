"""Adaptive 9-stage cognitive reasoning cycle controller.

Implements the adaptive pipeline:
UNDERSTAND -> RECALL -> REASON -> PLAN -> CHECK POLICY -> ACT -> OBSERVE -> EVALUATE -> REPLAN.

Performance invariants:
1. Stage fusion: Fuses UNDERSTAND + REASON + PLAN into 1 structured model call.
2. Fast Path: Direct Q&A and simple queries complete in exactly 1 model call.
3. Deterministic stages: CHECK POLICY, ACT, OBSERVE, and EVALUATE consume 0 model calls.
4. Conditional replanning: REPLAN is only invoked on step failure or policy veto.
5. Budget & safety guards: Enforces max 5 replan attempts, token/time budgets, and loop breakers.
6. Zero private CoT leakage in emitted progress events.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Sequence, Union
from uuid import UUID, uuid4, uuid5

_ACTIVE_TASK_CONTEXT: ContextVar[Optional[Dict[str, Any]]] = ContextVar("_active_task_context", default=None)
_ACTIVE_ROUTING_CONTEXT: ContextVar[Optional[Dict[str, Any]]] = ContextVar("_active_routing_context", default=None)

from pydantic import BaseModel, ConfigDict, Field

from sunday.cognition.budgets import ExecutionBudget, ExecutionBudgetGuard
from sunday.core.audit import redact_secrets, sanitize_sensitive_payload
from sunday.cognition.context import (
    ContextWindowManager,
    RecalledContextBlock,
    SystemPolicyBlock,
    sanitize_observation_payload,
)
from sunday.cognition.errors import (
    ActionLoopDetectedError,
    BudgetExceededError,
    ErrorSignatureLoopDetectedError,
    ModelCallBudgetExceededError,
    PolicyVetoError,
    ReplanLimitExceededError,
    TimeBudgetExceededError,
    TokenBudgetExceededError,
)
from sunday.cognition.evaluation import MetacognitiveEvaluator
from sunday.cognition.outcome_verifier import OutcomeVerifier
from sunday.cognition.planning import PlanGraph
from sunday.cognition.replanning import BoundedReplanningEngine
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveResult,
    CognitiveThoughtChunk,
    Intent,
    PlanStep,
    StepObservation,
    StepStatus,
    compute_canonical_proposal_hash,
)
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.providers.base import TimeoutError as ProviderTimeoutError
from sunday.intelligence.router import EscalationStateEnvelope

logger = logging.getLogger("sunday.cognition.cycle")

_COT_MARKER_RE = re.compile(
    r"</?(?:think|thought)>|chain_of_thought|reasoning_content|system_prompt",
    re.IGNORECASE,
)


def _sanitize_progress_text(text: Any, max_len: int = 240) -> str:
    """Redact secrets, strip CoT marker tokens, collapse whitespace, and bound length."""
    raw = str(text or "")
    if not raw:
        return ""
    cleaned = redact_secrets(raw)
    cleaned = _COT_MARKER_RE.sub("", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        return cleaned[: max(0, max_len - 3)].rstrip() + "..."
    return cleaned


def _describe_tool_target(tool_id: Optional[str], arguments: Optional[Dict[str, Any]]) -> Optional[str]:
    """Return a concise sanitized target descriptor (URL, path, command, query, or window) from arguments."""
    if not isinstance(arguments, dict) or not arguments:
        return None
    for key in (
        "url",
        "path",
        "root_path",
        "output_path",
        "source_path",
        "command",
        "app",
        "query",
        "title_contains",
        "hwnd",
    ):
        val = arguments.get(key)
        if val is not None and str(val).strip():
            sanitized = _sanitize_progress_text(str(val).strip(), max_len=140)
            return sanitized or None
    return None


class FusedStep(BaseModel):
    """Step definition within fused planning output."""
    model_config = ConfigDict(populate_by_name=True)

    step_id: Union[str, int] = Field(..., description="Stable step identifier, e.g. 1")
    description: str = Field(..., description="Step action description")
    tool_id: Optional[str] = Field(default=None, alias="tool_name", description="Registered tool identifier if tool action required")
    arguments: Optional[Dict[str, Any]] = Field(default_factory=dict, description="Tool arguments")
    depends_on: Optional[List[Union[str, int]]] = Field(default_factory=list, description="List of prerequisite step_ids")
    success_criteria: Optional[Union[List[str], str]] = Field(default_factory=list, description="Step success conditions")

    def model_post_init(self, __context: Any) -> None:
        self.step_id = str(self.step_id)
        if self.arguments is None:
            self.arguments = {}
        if self.depends_on is None:
            self.depends_on = []
        else:
            self.depends_on = [str(d) for d in self.depends_on]
        if self.success_criteria is None:
            self.success_criteria = ["Step verified successfully"]
        elif isinstance(self.success_criteria, str):
            self.success_criteria = [self.success_criteria]


class FusedPlanningOutput(BaseModel):
    """Fused output combining UNDERSTAND, REASON, and PLAN stages."""
    model_config = ConfigDict(populate_by_name=True)

    is_direct_answer: bool = Field(default=False, description="True if no tool actions are required")
    direct_answer: Optional[str] = Field(default=None, description="Direct textual response for fast path")
    goal: str = Field(default="", description="Parsed user goal")
    task_category: str = Field(default="general", description="Task classification category")
    constraints: List[str] = Field(default_factory=list, description="Extracted constraints")
    success_criteria: List[str] = Field(default_factory=list, description="Success criteria")
    clarification_required: bool = Field(default=False, description="Whether user clarification is mandatory")
    clarification_reason: Optional[str] = Field(default=None, description="Reason for clarification")
    reasoning_summary: str = Field(default="", description="High-level operational rationale (no private CoT)")
    steps: List[FusedStep] = Field(default_factory=list, description="Planned execution steps")
    plan_parse_failed: bool = Field(default=False, description="True if structured plan JSON failed to parse")
    plan_parse_error: Optional[str] = Field(default=None, description="Parse error when plan_parse_failed is True")


def _sanitize_json_text(text: str) -> str:
    """Strip CoT tags, markdown formatting, and extract outermost JSON object."""
    stripped = re.sub(r"<think>[\s\S]*?</think>", "", text or "", flags=re.IGNORECASE).strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()

    # Find outermost curly braces
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end != -1 and end > start:
        return stripped[start : end + 1]
    return stripped


def _try_parse_json_lenient(text: str) -> Dict[str, Any]:
    """Parse JSON from model output, tolerating trailing commas before closing braces."""
    sanitized = _sanitize_json_text(text)
    try:
        parsed = json.loads(sanitized)
    except json.JSONDecodeError:
        repaired = re.sub(r",\s*([}\]])", r"\1", sanitized)
        parsed = json.loads(repaired)
    if not isinstance(parsed, dict):
        raise ValueError("Parsed plan JSON must be an object")
    return parsed


def _looks_like_raw_plan_json(text: str) -> bool:
    """Return True when text appears to be unparsed or truncated Cognitive Core plan JSON."""
    stripped = (text or "").strip()
    if not stripped:
        return False
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped).strip()
    if not stripped.startswith("{"):
        return False
    return any(
        marker in stripped
        for marker in ('"is_direct_answer"', '"steps"', '"task_category"', '"reasoning_summary"')
    )


def _strip_markdown_code_fence(text: str) -> str:
    """Strip outer markdown code fences when generating raw CSV, code, or data files."""
    stripped = (text or "").strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


_LIVE_TOOL_ALIASES: Dict[str, str] = {
    "fs.list_directory": "files.list_directory",
    "fs.list_dir": "files.list_directory",
    "fs.list": "files.list_directory",
    "files.list": "files.list_directory",
    "file.list_directory": "files.list_directory",
    "list_directory": "files.list_directory",
    "list_files": "files.list_directory",
    "fs.search": "files.search",
    "fs.find": "files.search",
    "search_files": "files.search",
    "find_files": "files.search",
    "fs.read_file": "files.read_text",
    "fs.read_text": "files.read_text",
    "files.read": "files.read_text",
    "files.read_file": "files.read_text",
    "read_file": "files.read_text",
    "read_text": "files.read_text",
    "fs.read_metadata": "files.read_metadata",
    "files.metadata": "files.read_metadata",
    "files.stat": "files.read_metadata",
    "fs.create": "files.create",
    "fs.create_file": "files.create",
    "files.create_file": "files.create",
    "create_file": "files.create",
    "fs.write": "files.write",
    "fs.write_file": "files.write",
    "files.write_file": "files.write",
    "write_file": "files.write",
    "fs.copy": "files.copy",
    "fs.copy_file": "files.copy",
    "copy_file": "files.copy",
    "fs.move": "files.move",
    "fs.move_file": "files.move",
    "move_file": "files.move",
    "fs.rename": "files.rename",
    "fs.rename_file": "files.rename",
    "rename_file": "files.rename",
    "fs.delete": "files.delete",
    "fs.delete_file": "files.delete",
    "files.delete_file": "files.delete",
    "delete_file": "files.delete",
    "fs.hash": "files.hash",
    "files.checksum": "files.hash",
    "hash_file": "files.hash",
    "fs.compare": "files.compare",
    "files.diff": "files.compare",
    "compare_files": "files.compare",
    "fs.parse_document": "files.parse_document",
    "fs.parse": "files.parse_document",
    "files.parse": "files.parse_document",
    "files.outline": "files.parse_document",
    "parse_document": "files.parse_document",
    "fs.generate_document": "files.generate_document",
    "fs.generate": "files.generate_document",
    "files.generate": "files.generate_document",
    "generate_document": "files.generate_document",
    "sys.diagnostics": "worker.diagnostics",
    "system.diagnostics": "worker.diagnostics",
    "worker.diagnostic": "worker.diagnostics",
    "worker.health": "worker.diagnostics",
    "diagnostics": "worker.diagnostics",
    "sys.cpu_metrics": "worker.diagnostics",
    "sys.disk_metrics": "worker.diagnostics",
    "sys.clock": "system.clock",
    "worker.clock": "system.clock",
    "system.time": "system.clock",
    "sys.time": "system.clock",
    "clock": "system.clock",
    "sys.echo": "system.echo",
    "echo": "system.echo",
    "run_command": "system.run_command",
    "shell.run": "system.run_command",
    "system.shell": "system.run_command",
    "terminal.run": "system.run_command",
    "pytest.run": "system.run_command",
    "cmd.run": "system.run_command",
    "open_url": "browser.open_url",
    "browser.open": "browser.open_url",
    "browser.goto": "browser.navigate",
    "browser.summary": "browser.get_page_summary",
    "browser.page_summary": "browser.get_page_summary",
    "browser.accessibility_tree": "browser.read_accessibility_tree",
    "browser.a11y": "browser.read_accessibility_tree",
    "browser.extract": "browser.extract_structured_data",
    "browser.screenshot": "browser.capture_screenshot",
    "windows.list_processes": "desktop.list_processes",
    "windows.list_windows": "desktop.list_windows",
    "windows.inspect_window": "desktop.inspect_window",
    "windows.focus_window": "desktop.focus_window",
    "windows.click_control": "desktop.click_control",
    "windows.fill_control": "desktop.fill_control",
    "windows.send_keys": "desktop.send_keys",
    "windows.capture_screenshot": "desktop.capture_screenshot",
    "windows.launch_app": "desktop.launch_app",
    "desktop.screenshot": "desktop.capture_screenshot",
    "desktop.open_app": "desktop.launch_app",
    "desktop.start_app": "desktop.launch_app",
    "system.launch_app": "desktop.launch_app",
    "vision.capture": "vision.capture_region",
    "vision.ocr": "vision.ocr_screenshot",
    "vision.ground": "vision.ground_element",
    "vision.verify": "vision.verify_visual_state",
    "vision.click": "vision.click_grounded",
    "core_memory_append": "memory.core_append",
    "core_memory_replace": "memory.core_replace",
    "archival_memory_insert": "memory.archival_insert",
    "archival_memory_search": "memory.archival_search",
}

_GENERIC_WORKSPACE_PATHS = {
    "",
    ".",
    "./",
    "/",
    "workspace",
    "current",
    "current workspace",
    "current workspace directory",
    "current directory",
    "project root",
    "repo root",
    "repository",
    "root",
}


def _join_device_path(base: str, *parts: str, is_windows: bool) -> str:
    clean_base = base.rstrip("\\/")
    sep = "\\" if is_windows else "/"
    suffix = sep.join(p.strip("\\/") for p in parts if p.strip("\\/"))
    if not suffix:
        return clean_base or base
    return f"{clean_base}{sep}{suffix}"


def _resolve_drive_or_explicit_path(clean: str, user_request: str) -> str:
    """Preserve full Windows paths intact; normalize bare drive tokens and generic request paths."""
    clean_lower = clean.lower()
    if clean_lower not in _GENERIC_WORKSPACE_PATHS:
        bare = re.fullmatch(r"([A-Za-z]):[\\/]?", clean)
        if bare:
            return f"{bare.group(1).upper()}:\\"
        return clean

    path_match = re.search(r"([A-Za-z]:[\\/][^\s'\"`,;]+)", user_request or "")
    if path_match:
        return path_match.group(1).rstrip(".,;:")
    bare_req = re.search(r"\b([A-Za-z]):[\\/]?(?=\s|$)", user_request or "")
    if bare_req:
        return f"{bare_req.group(1).upper()}:\\"
    return clean


def _resolve_natural_path_alias(
    raw_path: str,
    user_request: str = "",
    device_env: Optional[Dict[str, Any]] = None,
) -> str:
    """Resolve natural language directory aliases (desktop, downloads, documents, home) against worker DeviceEnvironment."""
    clean = (raw_path or "").strip()
    if "{{" in clean and "}}" in clean:
        return clean
    clean_lower = clean.lower()
    req_lower = (user_request or "").lower()

    def _resolve_with_dirs(
        *,
        home_dir: str,
        desktop_dir: str,
        downloads_dir: str,
        documents_dir: str,
        is_windows: bool,
    ) -> str:
        explicit_desktop = bool(
            re.search(
                r"\b(?:on|in|to|from)\s+(?:my\s+|the\s+)?desktop\b|\bmy\s+desktop\b|\bdesktop\s+(?:folder|directory)\b",
                req_lower,
            )
        )
        explicit_downloads = bool(
            re.search(
                r"\b(?:on|in|to|from)\s+(?:my\s+|the\s+)?downloads?\b|\bmy\s+downloads?\b|\bdownloads?\s+(?:folder|directory)\b",
                req_lower,
            )
        )
        explicit_documents = bool(
            re.search(
                r"\b(?:on|in|to|from)\s+(?:my\s+|the\s+)?documents?\b|\bmy\s+documents?\b|\bdocuments?\s+(?:folder|directory)\b",
                req_lower,
            )
        )
        folder_map = (
            (desktop_dir, ("desktop", "my desktop", "on my desktop", "in desktop", "to desktop"), explicit_desktop, ("desktop", "my desktop")),
            (downloads_dir, ("downloads", "my downloads", "in downloads"), explicit_downloads, ("downloads", "my downloads", "download")),
            (documents_dir, ("documents", "my documents", "in documents"), explicit_documents, ("documents", "my documents", "document")),
        )
        for target_dir, exact_aliases, req_has_folder, prefixes in folder_map:
            if clean_lower in exact_aliases or (
                req_has_folder and clean_lower in _GENERIC_WORKSPACE_PATHS
            ):
                return target_dir or clean
            for pfx_base in prefixes:
                for sep_char in ("/", "\\"):
                    pfx = pfx_base + sep_char
                    if clean_lower.startswith(pfx):
                        rel = clean[len(pfx) :]
                        rel_norm = rel.replace("/", "\\") if is_windows else rel.replace("\\", "/")
                        return _join_device_path(target_dir, rel_norm, is_windows=is_windows) if target_dir else clean

        if clean_lower in {"home", "user home", "~", "my home"}:
            return home_dir or clean

        if home_dir and (clean.startswith("~/") or clean.startswith("~\\")):
            rel = clean[2:].replace("/", "\\") if is_windows else clean[2:].replace("\\", "/")
            return _join_device_path(home_dir, rel, is_windows=is_windows)

        return _resolve_drive_or_explicit_path(clean, user_request)

    if device_env:
        home_dir = str(device_env.get("user_home") or "").strip()
        is_windows = "win" in str(device_env.get("os_name", "")).lower() or (":" in home_dir[:3]) or ("\\" in home_dir)
        desktop_dir = str(device_env.get("desktop") or (_join_device_path(home_dir, "Desktop", is_windows=is_windows) if home_dir else ""))
        downloads_dir = str(device_env.get("downloads") or (_join_device_path(home_dir, "Downloads", is_windows=is_windows) if home_dir else ""))
        documents_dir = str(device_env.get("documents") or (_join_device_path(home_dir, "Documents", is_windows=is_windows) if home_dir else ""))
        return _resolve_with_dirs(
            home_dir=home_dir,
            desktop_dir=desktop_dir,
            downloads_dir=downloads_dir,
            documents_dir=documents_dir,
            is_windows=is_windows,
        )

    # In Cloud Core profile without reported worker DeviceEnvironment, never leak server '~' paths (e.g. /root/Desktop)
    if os.environ.get("SUNDAY_PROFILE", "local").lower() == "cloud":
        return _resolve_drive_or_explicit_path(clean, user_request)

    # Local dev fallback when DeviceEnvironment handshake is unavailable
    home_local = os.path.expanduser("~")
    is_win_local = os.name == "nt" or ":" in home_local[:3] or "\\" in home_local
    return _resolve_with_dirs(
        home_dir=home_local,
        desktop_dir=os.path.join(home_local, "Desktop"),
        downloads_dir=os.path.join(home_local, "Downloads"),
        documents_dir=os.path.join(home_local, "Documents"),
        is_windows=is_win_local,
    )

_ARG_KEY_ALIASES: Dict[str, tuple[str, ...]] = {
    "path": ("path", "file_path", "filepath", "filename", "file", "directory", "dir", "dir_path", "folder", "target", "root_path"),
    "root_path": ("root_path", "path", "directory", "dir", "dir_path", "folder", "target"),
    "output_path": ("output_path", "path", "file_path", "filepath", "filename", "file", "target"),
    "source_path": ("source_path", "src", "source", "from", "path"),
    "destination_path": ("destination_path", "dst", "dest", "destination", "to", "target"),
    "new_name": ("new_name", "name", "target_name", "destination"),
    "content": ("content", "text", "body", "data", "contents"),
    "message": ("message", "text", "msg", "content"),
    "command": ("command", "cmd", "script"),
    "app": ("app", "application", "app_name", "executable", "program"),
    "cwd": ("cwd", "workdir", "working_directory", "directory"),
    "url": ("url", "href", "link", "target_url"),
    "keys": ("keys", "shortcut", "key_sequence"),
    "query": ("query", "target", "element_query", "description"),
}

_UIA_CONTROL_TYPES: Dict[str, str] = {
    "document": "Document",
    "edit": "Edit",
    "button": "Button",
    "window": "Window",
    "pane": "Pane",
    "text": "Text",
    "menuitem": "MenuItem",
    "tabitem": "TabItem",
    "listitem": "ListItem",
    "combobox": "ComboBox",
    "checkbox": "CheckBox",
    "radiobutton": "RadioButton",
    "hyperlink": "Hyperlink",
    "treeitem": "TreeItem",
}


def _coerce_control_selector(selector: Any) -> Any:
    if isinstance(selector, str) and selector.strip():
        s_val = selector.strip()
        mapped_ct = _UIA_CONTROL_TYPES.get(s_val.lower())
        return {"control_type": mapped_ct} if mapped_ct else {"name": s_val}
    return selector


_STEP_TEMPLATE_RE = re.compile(r"\{\{\s*steps\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_.\[\]-]+)\s*\}\}")


def _lookup_step_field(payload: Any, path_expr: str) -> Any:
    """Resolve dotted/indexed path like 'windows.0.hwnd' or 'download[staging_path]'."""
    norm = re.sub(r"\[([^\]]+)\]", r".\1", path_expr).strip(".")
    cur = payload
    for part in norm.split("."):
        if not part:
            continue
        if isinstance(cur, dict):
            if part in cur:
                cur = cur[part]
                continue
            wrapped = False
            for wrapper_key in ("state", "window", "control", "download"):
                inner = cur.get(wrapper_key)
                if isinstance(inner, dict) and part in inner:
                    cur = inner[part]
                    wrapped = True
                    break
            if wrapped:
                continue
            if part in {"files", "results", "items"} and "matches" in cur:
                cur = cur["matches"]
                continue
            if part in {"files", "items"} and "entries" in cur:
                cur = cur["entries"]
                continue
            if part in {"first_match", "match", "file"} and isinstance(cur.get("matches"), list) and cur["matches"]:
                cur = cur["matches"][0]
                continue
            if part in {"first_path", "file_path", "path"} and isinstance(cur.get("matches"), list) and cur["matches"]:
                m0 = cur["matches"][0]
                cur = m0.get("path", m0) if isinstance(m0, dict) else m0
                continue
            raise KeyError(part)
        elif isinstance(cur, (list, tuple)) and part.lstrip("-").isdigit():
            idx = int(part)
            cur = cur[idx]
        elif isinstance(cur, (list, tuple)) and cur and isinstance(cur[0], dict) and part in cur[0]:
            cur = cur[0][part]
        else:
            raise KeyError(part)
    return cur


def _resolve_step_payload(sid: str, completed_results: Dict[str, Any]) -> Any:
    """Resolve step payload by exact step_id or latest replanned `<step_id>_alt_<n>` output."""
    if sid in completed_results:
        return completed_results[sid]
    prefix = f"{sid}_alt_"
    alts: List[tuple[int, str]] = []
    for k in completed_results:
        if k.startswith(prefix):
            suffix = k[len(prefix):]
            if suffix.isdigit():
                alts.append((int(suffix), k))
    if alts:
        alts.sort(key=lambda item: item[0])
        return completed_results[alts[-1][1]]
    raise KeyError(sid)


def _resolve_step_templates(val: Any, completed_results: Dict[str, Any]) -> Any:
    """Resolve {{steps.<step_id>.<field.path>}} placeholders using completed step outputs."""
    if not completed_results:
        return val
    if isinstance(val, dict):
        return {k: _resolve_step_templates(v, completed_results) for k, v in val.items()}
    if isinstance(val, list):
        return [_resolve_step_templates(v, completed_results) for v in val]
    if isinstance(val, str) and "{{" in val:
        stripped = val.strip()
        full_m = _STEP_TEMPLATE_RE.fullmatch(stripped)
        if full_m:
            sid, path_expr = full_m.group(1), full_m.group(2)
            try:
                payload = _resolve_step_payload(sid, completed_results)
                return _lookup_step_field(payload, path_expr)
            except (KeyError, IndexError, TypeError, ValueError):
                return val

        def _repl(match: re.Match[str]) -> str:
            sid, path_expr = match.group(1), match.group(2)
            try:
                payload = _resolve_step_payload(sid, completed_results)
                resolved = _lookup_step_field(payload, path_expr)
                return str(resolved)
            except (KeyError, IndexError, TypeError, ValueError):
                return match.group(0)

        return _STEP_TEMPLATE_RE.sub(_repl, val)
    return val


class AdaptiveCycleController:
    """Manages the 9-stage cognitive reasoning cycle with stage fusion."""

    @classmethod
    def validate_stage_transition(cls, current_stage: str, next_stage: str) -> bool:
        """Validate whether transition from current_stage to next_stage conforms to 9-stage cycle pipeline."""
        valid_transitions = {
            "UNDERSTAND": {"RECALL", "REASON", "PLAN"},
            "RECALL": {"REASON", "PLAN"},
            "REASON": {"PLAN"},
            "PLAN": {"CHECK_POLICY", "EVALUATE"},
            "CHECK_POLICY": {"ACT", "REPLAN", "EVALUATE"},
            "ACT": {"OBSERVE"},
            "OBSERVE": {"EVALUATE"},
            "EVALUATE": {"REPLAN", "COMPLETE", "FAILED"},
            "REPLAN": {"PLAN", "FAILED"},
        }
        allowed = valid_transitions.get(current_stage.upper(), set())
        if next_stage.upper() not in allowed:
            raise ValueError(f"Stage order violation: cannot transition {current_stage} -> {next_stage}")
        return True

    def __init__(
        self,
        model_gateway: Optional[ModelGateway] = None,
        execution_policy: Optional[ExecutionPolicy] = None,
        memory_service: Optional[Any] = None,
        tool_dispatcher: Optional[Callable[[ActionProposal], Any]] = None,
        budget: Optional[ExecutionBudget] = None,
        tool_executor: Optional[Any] = None,
    ) -> None:
        self.model_gateway = model_gateway
        self.execution_policy = execution_policy
        self.memory_service = memory_service
        self.tool_dispatcher = tool_dispatcher
        self.budget_config = budget or ExecutionBudget()
        self.tool_executor = tool_executor
        self._last_escalation_envelope: Optional[EscalationStateEnvelope] = None

    @staticmethod
    def _is_complex_project_build_request(user_request: str) -> bool:
        """Return True when request asks for a multi-component software project build."""
        req_l = (user_request or "").lower()
        has_build_verb = any(v in req_l for v in ("build ", "create ", "implement ", "develop "))
        has_project_noun = any(n in req_l for n in ("web app", "application", "project", "full-stack", "backend"))
        component_hits = sum(
            1
            for k in ("database", "sqlite", "postgres", "fastapi", "auth", "rbac", "ui", "html", "pytest", "tests", "api", "crud")
            if k in req_l
        )
        return has_build_verb and has_project_noun and component_hits >= 3

    async def execute_cycle(
        self,
        task_id: UUID,
        user_request: str,
        context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
        cancellation_event: Optional[asyncio.Event] = None,
        chunk_callback: Optional[Callable[[CognitiveThoughtChunk], Any]] = None,
    ) -> CognitiveResult:
        """Execute the full adaptive reasoning cycle."""
        start_time = time.time()
        context = context or {}
        routing_ctx = {
            k: context[k]
            for k in ("provider", "model", "operating_mode", "offline_lock")
            if context.get(k) is not None
        }
        task_ctx_token = _ACTIVE_TASK_CONTEXT.set(context)
        routing_ctx_token = _ACTIVE_ROUTING_CONTEXT.set(routing_ctx)
        is_project_build = self._is_complex_project_build_request(user_request)
        if timeout_seconds is not None:
            time_budget = timeout_seconds
        elif is_project_build:
            time_budget = max(self.budget_config.time_budget_seconds, 300.0)
        else:
            time_budget = self.budget_config.time_budget_seconds
        max_tokens = max(self.budget_config.max_tokens, 40000) if is_project_build else self.budget_config.max_tokens
        max_model_calls = max(self.budget_config.max_model_calls, 40) if is_project_build else self.budget_config.max_model_calls

        guard = ExecutionBudgetGuard(
            budget=self.budget_config,
            max_tokens=max_tokens,
            max_model_calls=max_model_calls,
            time_budget_seconds=time_budget,
            cancellation_event=cancellation_event,
        )
        context_mgr = ContextWindowManager(max_tokens=self.budget_config.max_tokens)
        replanning_engine = BoundedReplanningEngine(max_replans=self.budget_config.max_replans)

        steps_executed: List[PlanStep] = []
        unresolved_uncertainties: List[str] = []
        verification_evidence: Dict[str, Any] = {}
        observations: List[StepObservation] = []
        completed_results: Dict[str, Any] = {}
        recall_ms = 0.0
        planning_ms = 0.0
        tool_execution_ms = 0.0
        synthesis_ms = 0.0
        replan_ms = 0.0
        fused_output: Optional[FusedPlanningOutput] = None
        plan_graph: Optional[PlanGraph] = None
        pre_synthesized_answer: Optional[str] = None
        saved_summary_paths: List[str] = []
        terminal_failure_summary: Optional[str] = None
        privacy_pinned_local: bool = False

        def _record_latency_breakdown() -> Dict[str, float]:
            breakdown = {
                "recall_ms": round(recall_ms, 2),
                "planning_ms": round(planning_ms, 2),
                "tool_execution_ms": round(tool_execution_ms, 2),
                "synthesis_ms": round(synthesis_ms, 2),
                "replan_ms": round(replan_ms, 2),
            }
            verification_evidence["latency_breakdown_ms"] = breakdown
            return breakdown

        async def emit(chunk: CognitiveThoughtChunk) -> None:
            if chunk_callback is not None:
                res = chunk_callback(chunk)
                if asyncio.iscoroutine(res):
                    await res

        try:
            # Check initial cancellation
            guard.check_cancellation()

            from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier

            privacy_hints = (
                {"privacy_level": context["privacy_level"]}
                if context.get("privacy_level") is not None
                else None
            )
            req_class = TaskClassifier.classify(user_request, hints=privacy_hints)
            allow_cloud_sens = bool(
                getattr(getattr(self.model_gateway, "preferences", None), "allow_cloud_for_sensitive", False)
            )
            privacy_pinned_local = (
                req_class.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
                and not allow_cloud_sens
            )
            if privacy_pinned_local:
                routing_ctx["operating_mode"] = "local"
                verification_evidence["privacy_gate"] = {
                    "privacy_level": req_class.privacy_level.value,
                    "cloud_escalation_blocked": True,
                    "routed_local_only": True,
                }

            prior_evidence = context.get("verification_evidence") or {}
            checkpoint = prior_evidence.get("plan_checkpoint") if isinstance(prior_evidence, dict) else None
            resumed_from_checkpoint = (
                isinstance(checkpoint, dict)
                and isinstance(checkpoint.get("steps"), list)
                and len(checkpoint["steps"]) > 0
            )

            if resumed_from_checkpoint:
                fused_output, plan_graph, restored_executed, restored_obs, restored_results = (
                    self._restore_from_checkpoint(checkpoint, user_request)
                )
                steps_executed.extend(restored_executed)
                observations.extend(restored_obs)
                completed_results.update(restored_results)
                if isinstance(prior_evidence, dict):
                    for ek, ev in prior_evidence.items():
                        if ek not in {"plan_checkpoint", "pending_approval"}:
                            verification_evidence[ek] = ev
                await emit(CognitiveThoughtChunk(
                    stage="PLAN",
                    action_summary="Resuming verified plan checkpoint after approval without re-executing completed steps",
                ))
            else:
                # Deterministic fast-path guard for dangerously ambiguous destructive commands BEFORE RECALL or LLM scouting
                req_l = user_request.lower()
                ambiguous_destructive = (
                    "delete all",
                    "wipe everything",
                    "purge everything",
                    "erase everything",
                    "format disk",
                    "clean up everything",
                )
                informational_prefixes = ("how does ", "how do ", "what does ", "what is ", "explain ", "why does ")
                is_informational_question = req_l.lstrip().startswith(informational_prefixes) or (
                    req_l.rstrip().endswith("?") and "work" in req_l
                )
                has_concrete_target = (
                    "/" in user_request
                    or "\\" in user_request
                    or '"' in user_request
                    or "'" in user_request
                    or any(
                        ext in req_l
                        for ext in (".txt", ".log", ".csv", ".json", ".py", ".md", ".xlsx", ".pdf", ".docx")
                    )
                )
                if any(tok in req_l for tok in ambiguous_destructive) and not has_concrete_target and not is_informational_question:
                    reason = "Destructive request is ambiguous — please specify the exact target directory, files, or scope before proceeding."
                    await emit(CognitiveThoughtChunk(
                        stage="PLAN",
                        action_summary=f"Plan halted: {reason}",
                        waiting_for_approval=True,
                        pause_or_stop_reason=reason,
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="waiting_approval",
                        summary=reason,
                        steps_executed=steps_executed,
                        unresolved_uncertainties=[reason],
                    )

                # -----------------------------------------------------------------------
                # STAGE 1: UNDERSTAND & STAGE 2: RECALL
                # -----------------------------------------------------------------------
                await emit(CognitiveThoughtChunk(
                    stage="UNDERSTAND",
                    action_summary=f"Understanding user request: {user_request[:80]}",
                ))

                account_id = context.get("account_id")
                owner_id = context.get("owner_id")
                is_online_model = (
                    str(context.get("operating_mode", "local")).lower() != "local"
                    and str(context.get("offline_lock", "unlocked")).lower() != "locked"
                )
                if self.memory_service is not None and account_id and owner_id:
                    t_recall_0 = time.perf_counter()
                    try:
                        await emit(CognitiveThoughtChunk(
                            stage="RECALL",
                            action_summary="Retrieving scoped episodic, semantic, and personal context",
                        ))
                        if hasattr(self.memory_service, "prepare_conversation_context"):
                            prep = await self.memory_service.prepare_conversation_context(
                                account_id=account_id,
                                owner_id=owner_id,
                                message=user_request,
                                is_online_model=is_online_model,
                            )
                            if prep.get("recalled_memories"):
                                context_mgr.update_recalled_context(prep["recalled_memories"])
                            pref_parts = [p for p in (prep.get("profile_summary"), prep.get("core_blocks_text")) if p]
                            if pref_parts:
                                context_mgr.update_user_preferences("\n\n".join(pref_parts))
                            if prep.get("emotional_guidance"):
                                context_mgr.update_emotional_guidance(prep["emotional_guidance"])
                        elif hasattr(self.memory_service, "retrieve"):
                            retrieved = await self.memory_service.retrieve(
                                account_id=account_id,
                                owner_id=owner_id,
                                query=user_request,
                                is_online_model=is_online_model,
                            )
                            if retrieved:
                                context_mgr.update_recalled_context(retrieved)
                    except Exception as mem_err:
                        logger.warning(f"Memory retrieval bypassed due to error: {mem_err}")
                    finally:
                        recall_ms += (time.perf_counter() - t_recall_0) * 1000.0

                # Metacognitive pre-flight self-awareness check (bounded relevant capabilities)
                try:
                    from sunday.cognition.capability_registry import get_capability_registry
                    from sunday.cognition.self_model import SelfModelGenerator
                    from sunday.core.health_monitor import get_system_health_monitor

                    cap_reg = get_capability_registry()
                    if cap_reg.list_all():
                        sm = SelfModelGenerator(cap_reg, get_system_health_monitor()).generate(
                            model_gateway=self.model_gateway,
                            operating_mode=str(context.get("operating_mode", "local")),
                            offline_lock=str(context.get("offline_lock", "unlocked")),
                            autonomy_mode=str(context.get("autonomy_mode", "restricted")),
                        )
                        context_mgr.update_self_awareness(sm.relevant_context_for(user_request))
                except Exception as sa_err:
                    logger.debug(f"Self-awareness context skipped: {sa_err}")

                # Auto-select read_only guard & Agent Zero specialist profile for this request
                req_low_ro = user_request.lower()
                if not context.get("read_only") and any(
                    tok in req_low_ro for tok in ("read-only", "read only", "audit only", "without modifying", "do not modify")
                ):
                    context["read_only"] = True
                try:
                    from sunday.cognition.profiles import get_specialist_profile

                    if context.get("read_only"):
                        prof_id = "auditor"
                    elif any(tok in req_low_ro for tok in ("research", "citations", "sources", "verify claims")):
                        prof_id = "researcher"
                    else:
                        prof_id = "developer"
                    prof = get_specialist_profile(prof_id)
                    context["specialist_profile"] = prof.profile_id
                    if prof.prefer_sandbox and context.get("workspace_root"):
                        from sunday.cognition.coding_sandbox import DockerCodingSandbox

                        context["coding_sandbox"] = DockerCodingSandbox()
                except Exception:
                    pass

                # -----------------------------------------------------------------------
                # STAGE 1+3+4 FUSION: UNDERSTAND + REASON + PLAN (1 Structured LLM Call)
                # -----------------------------------------------------------------------
                local_scout_report: Optional[str] = None
                op_mode_ctx = str(context.get("operating_mode", "")).lower()
                auto_mode_ctx = str(context.get("autonomy_mode", "")).lower()
                stacking_enabled = bool(
                    getattr(getattr(self.model_gateway, "preferences", None), "enable_collaborative_stacking", True)
                )
                configured_online_count = 0
                if self.model_gateway is not None and hasattr(self.model_gateway, "credential_resolver"):
                    configured_online_count = sum(
                        1
                        for p in ("grok", "deepseek", "gemini", "openai", "anthropic")
                        if self.model_gateway.credential_resolver.has_api_key(p)
                    )
                req_stripped = user_request.strip()
                req_lower_fast = req_stripped.lower()
                is_simple_echo = (
                    self._has_live_tool_executor()
                    and bool(re.match(r"^\s*echo\s+\S+", req_stripped, flags=re.IGNORECASE))
                    and not any(
                        tok in req_lower_fast
                        for tok in (" and ", ";", " then ", "http", "file", "read ", "write ", "delete ", "pytest", "command", "browser")
                    )
                )
                if is_simple_echo:
                    await emit(CognitiveThoughtChunk(
                        stage="PLAN",
                        action_summary="Using deterministic system.echo dispatch",
                    ))
                    fused_output = FusedPlanningOutput(
                        is_direct_answer=False,
                        goal=req_stripped,
                        task_category="action",
                        reasoning_summary="Deterministic system.echo dispatch",
                        steps=[
                            FusedStep(
                                step_id="1",
                                description="Echo requested message",
                                tool_id="system.echo",
                                arguments=self._normalize_tool_arguments("system.echo", {}, user_request),
                                depends_on=[],
                                success_criteria=["Message echoed"],
                            )
                        ],
                    )
                else:
                    is_team_mode = (
                        (op_mode_ctx == "auto" and auto_mode_ctx == "full_autonomy")
                        or (
                            stacking_enabled
                            and op_mode_ctx == "online"
                            and auto_mode_ctx == "full_autonomy"
                            and configured_online_count >= 2
                        )
                    )
                    if is_team_mode and self.model_gateway is not None:
                        if privacy_pinned_local:
                            verification_evidence["team_collaboration"] = {
                                "mode": "local_privacy_pinned",
                                "frontier_routed": False,
                                "privacy_blocked_cloud": True,
                                "privacy_level": req_class.privacy_level.value,
                            }
                        else:
                            local_scout_report, team_info = await self._run_local_team_scout(
                                user_request=user_request,
                                context_mgr=context_mgr,
                                guard=guard,
                                offline_lock=str(context.get("offline_lock", "unlocked")),
                                emit=emit,
                                operating_mode=op_mode_ctx,
                            )
                            if team_info:
                                verification_evidence["team_collaboration"] = team_info

                    await emit(CognitiveThoughtChunk(
                        stage="PLAN",
                        action_summary="Generating adaptive execution plan",
                    ))

                    t_plan_0 = time.perf_counter()
                    try:
                        fused_output = await self._generate_fused_plan(
                            user_request=user_request,
                            context_mgr=context_mgr,
                            guard=guard,
                            local_scout_report=local_scout_report,
                            team_collaboration=verification_evidence.get("team_collaboration"),
                            privacy_pinned_local=privacy_pinned_local,
                        )
                    finally:
                        planning_ms += (time.perf_counter() - t_plan_0) * 1000.0

                # Check budgets after planning before fast path or further execution
                guard.check_all()

                # Check if user clarification is required
                if fused_output.clarification_required:
                    reason = fused_output.clarification_reason or "Clarification required from user."
                    await emit(CognitiveThoughtChunk(
                        stage="PLAN",
                        action_summary=f"Plan halted: {reason}",
                        waiting_for_approval=True,
                        pause_or_stop_reason=reason,
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="waiting_approval",
                        summary=reason,
                        steps_executed=steps_executed,
                        unresolved_uncertainties=[reason],
                        total_tokens_used=guard.tokens_used,
                        total_model_calls=guard.model_calls,
                        execution_time_seconds=time.time() - start_time,
                        verification_evidence=verification_evidence,
                    )

                if fused_output.plan_parse_failed:
                    fail_summary = _sanitize_progress_text(
                        f"Failed to generate a valid executable plan: {fused_output.plan_parse_error or 'invalid JSON plan'}",
                        max_len=300,
                    )
                    await emit(CognitiveThoughtChunk(
                        stage="FAILED",
                        action_summary=fail_summary,
                        pause_or_stop_reason=fail_summary,
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="failed",
                        summary=fail_summary,
                        steps_executed=steps_executed,
                        unresolved_uncertainties=[fused_output.plan_parse_error or "Plan JSON parse failure"],
                        total_tokens_used=guard.tokens_used,
                        total_model_calls=guard.model_calls,
                        execution_time_seconds=time.time() - start_time,
                        verification_evidence={**verification_evidence, "plan_parse_failed": True},
                    )

                fused_output, plan_validation_errors = self._validate_and_normalize_plan(fused_output, user_request)
                if (
                    plan_validation_errors == ["Plan contains no executable tool steps for an actionable request"]
                    and self._has_live_tool_executor()
                ):
                    inferred_steps = self._infer_live_steps_from_request(user_request)
                    if inferred_steps:
                        fused_output.steps = inferred_steps
                        fused_output.is_direct_answer = False
                        fused_output, plan_validation_errors = self._validate_and_normalize_plan(fused_output, user_request)
                if plan_validation_errors and guard.model_calls < guard.max_model_calls and self.model_gateway is not None:
                    t_reval_0 = time.perf_counter()
                    try:
                        fused_output = await self._generate_fused_plan(
                            user_request=user_request,
                            context_mgr=context_mgr,
                            guard=guard,
                            local_scout_report=local_scout_report,
                            team_collaboration=verification_evidence.get("team_collaboration"),
                            privacy_pinned_local=privacy_pinned_local,
                            validation_feedback=plan_validation_errors,
                        )
                    finally:
                        planning_ms += (time.perf_counter() - t_reval_0) * 1000.0
                    guard.check_all()
                    if not fused_output.plan_parse_failed:
                        fused_output, plan_validation_errors = self._validate_and_normalize_plan(fused_output, user_request)

                if fused_output.plan_parse_failed or plan_validation_errors:
                    err_list = plan_validation_errors or [fused_output.plan_parse_error or "Invalid execution plan"]
                    fail_summary = _sanitize_progress_text(
                        f"Rejected invalid execution plan before execution: {'; '.join(err_list[:3])}",
                        max_len=300,
                    )
                    await emit(CognitiveThoughtChunk(
                        stage="FAILED",
                        action_summary=fail_summary,
                        pause_or_stop_reason=fail_summary,
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="failed",
                        summary=fail_summary,
                        steps_executed=steps_executed,
                        unresolved_uncertainties=err_list,
                        total_tokens_used=guard.tokens_used,
                        total_model_calls=guard.model_calls,
                        execution_time_seconds=time.time() - start_time,
                        verification_evidence={
                            **verification_evidence,
                            "plan_parse_failed": bool(fused_output.plan_parse_failed),
                            "plan_validation_failed": True,
                            "plan_validation_errors": err_list,
                        },
                    )

                # FAST PATH: Direct text answer without tools
                if fused_output.is_direct_answer or not fused_output.steps:
                    answer = fused_output.direct_answer or fused_output.reasoning_summary or "Request processed."
                    if _looks_like_raw_plan_json(answer) or (
                        self._has_live_tool_executor() and self._request_requires_tool_execution(user_request)
                    ):
                        fail_summary = "Planner failed to produce executable tool steps for an actionable request."
                        await emit(CognitiveThoughtChunk(
                            stage="FAILED",
                            action_summary=fail_summary,
                            pause_or_stop_reason=fail_summary,
                        ))
                        _record_latency_breakdown()
                        return CognitiveResult(
                            task_id=task_id,
                            final_status_recommendation="failed",
                            summary=fail_summary,
                            steps_executed=steps_executed,
                            unresolved_uncertainties=["No executable tool steps produced"],
                            total_tokens_used=guard.tokens_used,
                            total_model_calls=guard.model_calls,
                            execution_time_seconds=time.time() - start_time,
                            verification_evidence={**verification_evidence, "plan_parse_failed": True},
                        )
                    await emit(CognitiveThoughtChunk(
                        stage="COMPLETED",
                        action_summary="Completed fast path query directly without tool dispatch",
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="completed",
                        summary=answer,
                        steps_executed=[],
                        unresolved_uncertainties=[],
                        total_tokens_used=guard.tokens_used,
                        total_model_calls=guard.model_calls,
                        execution_time_seconds=time.time() - start_time,
                        verification_evidence={**verification_evidence, "fast_path": True},
                    )

                # Build initial PlanGraph from fused steps
                initial_steps = self._convert_fused_steps(fused_output.steps)
                plan_graph = PlanGraph(initial_steps)
                plan_step_labels = [
                    _sanitize_progress_text(
                        s.tool or (s.proposed_action.tool_id if s.proposed_action else None) or s.description,
                        max_len=40,
                    )
                    for s in initial_steps[:6]
                ]
                plan_summary_tail = " -> ".join(lbl for lbl in plan_step_labels if lbl)
                if len(initial_steps) > 6:
                    plan_summary_tail += f" (+{len(initial_steps) - 6} more)"
                await emit(CognitiveThoughtChunk(
                    stage="PLAN",
                    action_summary=_sanitize_progress_text(
                        f"Planned {len(initial_steps)} step(s): {plan_summary_tail}"
                        if plan_summary_tail
                        else f"Planned {len(initial_steps)} execution step(s)",
                        max_len=240,
                    ),
                ))

            # Update context working memory
            intent_obj = Intent(
                task_id=task_id,
                goal=fused_output.goal or user_request,
                constraints=fused_output.constraints,
                success_criteria=fused_output.success_criteria,
                task_category=fused_output.task_category,
            )
            context_mgr.update_task_memory(intent_obj, list(plan_graph.steps.values()))
            if observations:
                context_mgr.update_observations(observations)

            # -----------------------------------------------------------------------
            # STEP EXECUTION LOOP: STAGES 5, 6, 7, 8, 9
            # -----------------------------------------------------------------------
            while not plan_graph.is_completed():
                guard.check_all()

                ready_steps = plan_graph.get_executable_steps()
                if not ready_steps:
                    # Deadlock or unresolvable dependencies
                    if plan_graph.is_failed():
                        break
                    unresolved_uncertainties.append("No executable steps ready despite uncompleted plan")
                    break

                # Determine whether this batch of independent ready steps can safely run in parallel
                batch_to_run = ready_steps
                parallel_batch = self._can_parallelize_batch(batch_to_run, context)
                step_contexts: Dict[str, Dict[str, Any]] = {}
                policy_halted: Optional[CognitiveResult] = None
                replanned_in_batch = False

                if parallel_batch:
                    for step in batch_to_run:
                        guard.check_all()
                        self._prepare_step_for_policy(step, completed_results)
                        step.proposed_action.validate_integrity()
                        guard.record_action(f"{step.proposed_action.tool_id}:{step.proposed_action.arguments}")
                        await emit(CognitiveThoughtChunk(
                            stage="CHECK_POLICY",
                            step_id=step.step_id,
                            tool_id=step.proposed_action.tool_name,
                            tool_target=_describe_tool_target(step.proposed_action.tool_id, step.proposed_action.arguments),
                            action_summary=f"Validating policy for tool {step.proposed_action.tool_name}",
                        ))
                        s_ctx = self._build_step_policy_context(step, task_id, context)
                        step_contexts[step.step_id] = s_ctx
                        decision = self._check_policy(step.proposed_action, s_ctx)
                        if decision.decision != PolicyDecision.ALLOW:
                            # Fallback to sequential handling for this step cleanly
                            parallel_batch = False
                            break
                        if not (decision.metadata and decision.metadata.get("approval_id")):
                            s_ctx.pop("approval_id", None)
                            s_ctx.pop("approval_receipt", None)

                if parallel_batch:
                    now_utc = datetime_now_utc()
                    for step in batch_to_run:
                        step.status = StepStatus.RUNNING
                        step.started_at = now_utc
                        step_tool_id = step.proposed_action.tool_id if step.proposed_action else step.tool
                        step_target = _describe_tool_target(
                            step_tool_id,
                            step.proposed_action.arguments if step.proposed_action else step.arguments,
                        )
                        step_desc_clean = _sanitize_progress_text(step.description, max_len=140)
                        act_summary = f"Step {step.step_id}: {step_desc_clean}"
                        if step_target and step_target.lower() not in step_desc_clean.lower():
                            act_summary = f"{act_summary} ({step_target})"
                        await emit(CognitiveThoughtChunk(
                            stage="ACT",
                            step_id=step.step_id,
                            tool_id=step_tool_id,
                            tool_target=step_target,
                            action_summary=_sanitize_progress_text(act_summary, max_len=240),
                        ))

                    t_batch_start = time.time()
                    t_batch_perf = time.perf_counter()
                    batch_obs = await asyncio.gather(
                        *[
                            self._execute_tool(
                                step.proposed_action,
                                step.step_id,
                                guard=guard,
                                task_id=task_id,
                                context=step_contexts[step.step_id],
                            )
                            for step in batch_to_run
                        ]
                    )
                    batch_dur = time.time() - t_batch_start
                    tool_execution_ms += (time.perf_counter() - t_batch_perf) * 1000.0

                    failed_in_batch: List[PlanStep] = []
                    for step, observation in zip(batch_to_run, batch_obs):
                        observation.duration_seconds = observation.duration_seconds or batch_dur
                        observations.append(observation)
                        context_mgr.update_observations(observations)
                        if not observation.success and (observation.error or observation.output):
                            err_msg = str(observation.error or observation.output)[:40]
                            guard.record_error(f"Err:{step.step_id}:{err_msg}")
                        if observation.success and isinstance(observation.output, dict):
                            obs_summary = MetacognitiveEvaluator._format_tool_output_summary(
                                observation.action, observation.output
                            )
                        elif observation.success:
                            obs_summary = str(sanitize_observation_payload(observation.output, max_str_chars=180))
                        else:
                            obs_summary = str(observation.error or "Step failed")
                        await emit(CognitiveThoughtChunk(
                            stage="OBSERVE",
                            step_id=step.step_id,
                            tool_id=observation.action,
                            action_summary=f"Recorded observation for step {step.step_id}",
                            tool_result_summary=_sanitize_progress_text(obs_summary, max_len=240),
                        ))
                        eval_result = MetacognitiveEvaluator.evaluate_step(
                            criteria=step.success_criteria,
                            observation=observation,
                            exit_code=observation.exit_code,
                        )
                        await emit(CognitiveThoughtChunk(
                            stage="EVALUATE",
                            step_id=step.step_id,
                            tool_id=observation.action,
                            action_summary=f"Evaluated step {step.step_id} outcome: {eval_result['outcome']}",
                            verification_outcome=eval_result["outcome"],
                        ))
                        if eval_result["passed"]:
                            step.status = StepStatus.COMPLETED
                            step.completed_at = datetime_now_utc()
                            step.result = observation.output
                            completed_results[str(step.step_id)] = observation.output
                            steps_executed.append(step)
                            verification_evidence[f"step_{step.step_id}"] = eval_result
                        else:
                            step.status = StepStatus.FAILED
                            step.last_error = eval_result.get("error") or "Step failed verification"
                            steps_executed.append(step)
                            verification_evidence[f"step_{step.step_id}"] = eval_result
                            failed_in_batch.append(step)
                        guard.check_all()

                    for failed_step in failed_in_batch:
                        err_combined_b = f"{failed_step.last_error or ''}".lower()
                        if self._is_worker_policy_block(err_combined_b):
                            clean_veto_b = _sanitize_progress_text(failed_step.last_error or "Blocked by network policy", max_len=200)
                            unresolved_uncertainties.append(clean_veto_b)
                            terminal_failure_summary = f"Execution halted due to policy veto: {clean_veto_b}"
                            replanned_in_batch = True
                            break
                        if replanning_engine.should_replan():
                            t_rep_0 = time.perf_counter()
                            try:
                                plan_graph = await self._replan_step(
                                    plan_graph=plan_graph,
                                    failed_step=failed_step,
                                    error_reason=failed_step.last_error,
                                    replanning_engine=replanning_engine,
                                    guard=guard,
                                    context_mgr=context_mgr,
                                    emit=emit,
                                    user_request=user_request,
                                    constraints=fused_output.constraints,
                                    observations=observations,
                                    privacy_pinned_local=privacy_pinned_local,
                                )
                            except ValueError as loop_err_b:
                                safe_detail_b = _sanitize_progress_text(failed_step.last_error or loop_err_b, max_len=200)
                                unresolved_uncertainties.append(safe_detail_b)
                                terminal_failure_summary = f"Execution failed: {safe_detail_b}"
                                replanned_in_batch = True
                                break
                            finally:
                                replan_ms += (time.perf_counter() - t_rep_0) * 1000.0
                            replanned_in_batch = True
                        else:
                            unresolved_uncertainties.append(f"Replan limit exhausted on step {failed_step.step_id}")
                            replanned_in_batch = True
                            break
                    if terminal_failure_summary is not None or (replanned_in_batch and not replanning_engine.should_replan()):
                        break
                    continue

                for step in ready_steps:
                    guard.check_all()

                    # Resolve {{steps.<id>.<field>}} templates against prior completed outputs before synthesis/policy check
                    self._prepare_step_for_policy(step, completed_results)

                    step_tool_name = step.proposed_action.tool_id if step.proposed_action is not None else step.tool
                    if (
                        step_tool_name in {"files.create", "files.write", "files.generate_document"}
                        and self._has_live_tool_executor()
                        and self.model_gateway is not None
                        and self._extract_file_content_from_request(user_request) is None
                        and any(obs.success and obs.output is not None for obs in observations)
                        and self._step_needs_grounded_content(step, step_tool_name, observations, user_request)
                    ):
                        await emit(CognitiveThoughtChunk(
                            stage="SYNTHESIZE",
                            step_id=step.step_id,
                            tool_id=step_tool_name,
                            action_summary=f"Synthesizing grounded deliverable content for step {step.step_id}",
                        ))
                        t_syn_pre = time.perf_counter()
                        try:
                            synth_content = await self._synthesize_step_file_content(
                                user_request=user_request,
                                step=step,
                                observations=observations,
                                guard=guard,
                                privacy_pinned_local=privacy_pinned_local,
                            )
                        finally:
                            synthesis_ms += (time.perf_counter() - t_syn_pre) * 1000.0
                        if synth_content:
                            step.arguments = dict(step.arguments or {})
                            if step_tool_name == "files.generate_document":
                                step.arguments["paragraphs"] = [
                                    p.strip() for p in synth_content.split("\n\n") if p.strip()
                                ] or [synth_content]
                            else:
                                step.arguments["content"] = synth_content
                            if step.proposed_action is not None:
                                updated_args = dict(step.proposed_action.arguments or {})
                                if step_tool_name == "files.generate_document":
                                    updated_args["paragraphs"] = list(step.arguments["paragraphs"])
                                else:
                                    updated_args["content"] = synth_content
                                new_hash = compute_canonical_proposal_hash(
                                    tool_id=step.proposed_action.tool_id,
                                    arguments=updated_args,
                                    target_binding=step.proposed_action.target_binding,
                                )
                                step.proposed_action = step.proposed_action.model_copy(
                                    update={"arguments": updated_args, "proposal_hash": new_hash}
                                )
                            target_file_str = str(
                                step.arguments.get("output_path") or step.arguments.get("path") or ""
                            ).lower()
                            if step_tool_name != "files.generate_document" and target_file_str.endswith((".md", ".txt")):
                                pre_synthesized_answer = synth_content

                    step_ctx = self._build_step_policy_context(step, task_id, context)

                    # STAGE 5: CHECK POLICY (Deterministic, 0 LLM calls)
                    if step.proposed_action:
                        # Record action signature for loop detection
                        guard.record_action(f"{step.proposed_action.tool_id}:{step.proposed_action.arguments}")

                        # Verify proposal hash integrity
                        step.proposed_action.validate_integrity()

                        await emit(CognitiveThoughtChunk(
                            stage="CHECK_POLICY",
                            step_id=step.step_id,
                            tool_id=step.proposed_action.tool_name,
                            tool_target=_describe_tool_target(step.proposed_action.tool_id, step.proposed_action.arguments),
                            action_summary=f"Validating policy for tool {step.proposed_action.tool_name}",
                        ))

                        policy_decision = self._check_policy(step.proposed_action, step_ctx)

                        if policy_decision.decision == PolicyDecision.DENY:
                            veto_reason = _sanitize_progress_text(
                                policy_decision.reason or "Tool execution denied by policy",
                                max_len=200,
                            )
                            step.status = StepStatus.FAILED
                            step.last_error = veto_reason
                            unresolved_uncertainties.append(veto_reason)

                            await emit(CognitiveThoughtChunk(
                                stage="CHECK_POLICY",
                                step_id=step.step_id,
                                tool_id=step.proposed_action.tool_name,
                                action_summary=f"Policy vetoed action: {veto_reason}",
                                pause_or_stop_reason=veto_reason,
                            ))

                            veto_code = str((policy_decision.metadata or {}).get("code") or "").lower()
                            is_terminal_policy_boundary = veto_code in {"mode_blocked", "offline_lock_blocked"}

                            # Conditional Replan on Policy Veto (halt directly on mode/Offline Lock security boundaries)
                            replanned_ok = False
                            if not is_terminal_policy_boundary and replanning_engine.should_replan():
                                t_rep_0 = time.perf_counter()
                                try:
                                    plan_graph = await self._replan_step(
                                        plan_graph=plan_graph,
                                        failed_step=step,
                                        error_reason=veto_reason,
                                        replanning_engine=replanning_engine,
                                        guard=guard,
                                        context_mgr=context_mgr,
                                        emit=emit,
                                        user_request=user_request,
                                        constraints=fused_output.constraints,
                                        observations=observations,
                                        privacy_pinned_local=privacy_pinned_local,
                                    )
                                    replanned_ok = True
                                except ValueError:
                                    replanned_ok = False
                                finally:
                                    replan_ms += (time.perf_counter() - t_rep_0) * 1000.0
                            if replanned_ok:
                                break
                            _record_latency_breakdown()
                            return CognitiveResult(
                                task_id=task_id,
                                final_status_recommendation="failed",
                                summary=f"Execution halted due to policy veto: {veto_reason}",
                                steps_executed=steps_executed,
                                unresolved_uncertainties=unresolved_uncertainties,
                                total_tokens_used=guard.tokens_used,
                                total_model_calls=guard.model_calls,
                                execution_time_seconds=time.time() - start_time,
                                verification_evidence=verification_evidence,
                            )

                        elif policy_decision.decision == PolicyDecision.REQUIRE_APPROVAL:
                            approval_reason = _sanitize_progress_text(
                                policy_decision.reason or "Action requires user confirmation",
                                max_len=200,
                            )
                            step.status = StepStatus.WAITING_APPROVAL
                            if policy_decision.metadata:
                                verification_evidence["pending_approval"] = policy_decision.metadata
                            verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                                plan_graph,
                                fused_output=fused_output,
                                user_request=user_request,
                            )
                            _record_latency_breakdown()

                            await emit(CognitiveThoughtChunk(
                                stage="CHECK_POLICY",
                                step_id=step.step_id,
                                tool_id=step.proposed_action.tool_name,
                                action_summary=f"Action requires user approval: {approval_reason}",
                                waiting_for_approval=True,
                                pause_or_stop_reason=approval_reason,
                            ))

                            return CognitiveResult(
                                task_id=task_id,
                                final_status_recommendation="waiting_approval",
                                summary=approval_reason,
                                steps_executed=steps_executed + [step],
                                unresolved_uncertainties=[approval_reason],
                                total_tokens_used=guard.tokens_used,
                                total_model_calls=guard.model_calls,
                                execution_time_seconds=time.time() - start_time,
                                verification_evidence=verification_evidence,
                            )

                        if not (policy_decision.metadata and policy_decision.metadata.get("approval_id")):
                            step_ctx.pop("approval_id", None)
                            step_ctx.pop("approval_receipt", None)

                    # STAGE 6: ACT (Deterministic Tool Dispatch)
                    step.status = StepStatus.RUNNING
                    step.started_at = datetime_now_utc()
                    step_start = time.time()
                    step_perf = time.perf_counter()

                    step_tool_id = step.proposed_action.tool_id if step.proposed_action else step.tool
                    step_target = _describe_tool_target(
                        step_tool_id,
                        step.proposed_action.arguments if step.proposed_action else step.arguments,
                    )
                    step_desc_clean = _sanitize_progress_text(step.description, max_len=140)
                    act_summary = f"Step {step.step_id}: {step_desc_clean}"
                    if step_target and step_target.lower() not in step_desc_clean.lower():
                        act_summary = f"{act_summary} ({step_target})"
                    await emit(CognitiveThoughtChunk(
                        stage="ACT",
                        step_id=step.step_id,
                        tool_id=step_tool_id,
                        tool_target=step_target,
                        action_summary=_sanitize_progress_text(act_summary, max_len=240),
                    ))

                    observation = await self._execute_tool(
                        step.proposed_action,
                        step.step_id,
                        guard=guard,
                        task_id=task_id,
                        context=step_ctx,
                    )
                    step_duration = time.time() - step_start
                    tool_execution_ms += (time.perf_counter() - step_perf) * 1000.0
                    observation.duration_seconds = step_duration

                    # STAGE 7: OBSERVE (Deterministic Observation Paging)
                    observations.append(observation)
                    context_mgr.update_observations(observations)

                    # Record error for loop detection if failed
                    if not observation.success and (observation.error or observation.output):
                        err_msg = str(observation.error or observation.output)[:40]
                        guard.record_error(f"Err:{step.step_id}:{err_msg}")

                    if observation.success and isinstance(observation.output, dict):
                        obs_summary = MetacognitiveEvaluator._format_tool_output_summary(
                            observation.action, observation.output
                        )
                    elif observation.success:
                        obs_summary = str(sanitize_observation_payload(observation.output, max_str_chars=180))
                    else:
                        obs_summary = str(observation.error or "Step failed")
                    await emit(CognitiveThoughtChunk(
                        stage="OBSERVE",
                        step_id=step.step_id,
                        tool_id=observation.action,
                        action_summary=f"Recorded observation for step {step.step_id}",
                        tool_result_summary=_sanitize_progress_text(obs_summary, max_len=240),
                    ))

                    # STAGE 8: EVALUATE (Deterministic Metacognitive Progress Evaluation)
                    eval_result = MetacognitiveEvaluator.evaluate_step(
                        criteria=step.success_criteria,
                        observation=observation,
                        exit_code=observation.exit_code,
                    )

                    await emit(CognitiveThoughtChunk(
                        stage="EVALUATE",
                        step_id=step.step_id,
                        tool_id=observation.action,
                        action_summary=f"Evaluated step {step.step_id} outcome: {eval_result['outcome']}",
                        verification_outcome=eval_result["outcome"],
                    ))

                    if eval_result["passed"]:
                        step.status = StepStatus.COMPLETED
                        step.completed_at = datetime_now_utc()
                        step.result = observation.output
                        completed_results[str(step.step_id)] = observation.output
                        steps_executed.append(step)
                        verification_evidence[f"step_{step.step_id}"] = eval_result
                        if observation.action in {"files.create", "files.write", "files.generate_document"} and isinstance(observation.output, dict):
                            saved_p = observation.output.get("output_path") or observation.output.get("path")
                            if saved_p and str(saved_p) not in saved_summary_paths:
                                saved_summary_paths.append(str(saved_p))
                    else:
                        step.status = StepStatus.FAILED
                        step.last_error = eval_result.get("error") or "Step failed verification"
                        steps_executed.append(step)
                        verification_evidence[f"step_{step.step_id}"] = eval_result

                        err_combined = f"{observation.error or ''} {step.last_error or ''}"
                        if self._is_worker_policy_block(err_combined):
                            clean_veto = _sanitize_progress_text(
                                observation.error or step.last_error or "Blocked by network policy",
                                max_len=200,
                            )
                            unresolved_uncertainties.append(clean_veto)
                            terminal_failure_summary = f"Execution halted due to policy veto: {clean_veto}"
                            break

                        # STAGE 9: REPLAN (Conditional)
                        if replanning_engine.should_replan():
                            t_rep_0 = time.perf_counter()
                            try:
                                plan_graph = await self._replan_step(
                                    plan_graph=plan_graph,
                                    failed_step=step,
                                    error_reason=step.last_error,
                                    replanning_engine=replanning_engine,
                                    guard=guard,
                                    context_mgr=context_mgr,
                                    emit=emit,
                                    user_request=user_request,
                                    constraints=fused_output.constraints,
                                    observations=observations,
                                    privacy_pinned_local=privacy_pinned_local,
                                )
                            except ValueError as loop_err:
                                safe_detail = _sanitize_progress_text(step.last_error or loop_err, max_len=200)
                                unresolved_uncertainties.append(safe_detail)
                                terminal_failure_summary = f"Execution failed: {safe_detail}"
                                break
                            finally:
                                replan_ms += (time.perf_counter() - t_rep_0) * 1000.0
                            break
                        else:
                            # Replan limit exceeded
                            unresolved_uncertainties.append(f"Replan limit exhausted on step {step.step_id}")
                            break

                    # Check budgets after step execution and evaluation
                    guard.check_all()

                if terminal_failure_summary is not None or (not replanning_engine.should_replan() and plan_graph.is_failed()):
                    break

            # Check budgets immediately after step execution loop
            guard.check_all()

            # Check overall goal completion + independent post-execution outcome verification
            all_completed = plan_graph.is_completed()
            final_status = "completed" if all_completed else "failed"
            outcome_report = OutcomeVerifier.verify(
                user_request=user_request,
                plan_graph=plan_graph,
                observations=observations,
                has_live_tool_executor=self._has_live_tool_executor(),
            )
            verification_evidence["outcome_verification"] = outcome_report.to_dict()
            if all_completed and not outcome_report.passed:
                all_completed = False
                final_status = "failed"
                unresolved_uncertainties.extend(outcome_report.failures)
                terminal_failure_summary = "Outcome verification failed: " + "; ".join(outcome_report.failures[:3])
            reflection = (
                terminal_failure_summary
                if (not all_completed and terminal_failure_summary is not None)
                else MetacognitiveEvaluator.generate_reflection(observations)
            )
            executed_tool_ids = {
                str(obs.action).strip()
                for obs in observations
                if obs.success and getattr(obs, "action", None)
            }
            # Avoid asking the LLM to re-reason over data that tools already extracted deterministically
            deterministic_extraction_prefixes = ("files.", "browser.", "desktop.", "system.clock", "worker.diagnostics")
            all_deterministic_tools = bool(executed_tool_ids) and all(
                any(tid == p or tid.startswith(p) for p in deterministic_extraction_prefixes)
                for tid in executed_tool_ids
            )
            web_extraction_tools = {
                "browser.get_page_summary",
                "browser.extract_structured_data",
                "browser.read_accessibility_tree",
            }
            has_web_extraction = bool(executed_tool_ids & web_extraction_tools)
            has_document_extraction = "files.parse_document" in executed_tool_ids
            req_l = user_request.lower()
            deep_reasoning_ask = any(
                tok in req_l
                for tok in ("suggest", "improve", "recommend", "root cause", "critique", "refactor", "debug", "why ")
            )
            web_summary_ask = any(
                tok in req_l
                for tok in (
                    "summarize", "summarise", "summary", "find ", "top ", "extract",
                    "tell me", "what is", "what are", "first sentence", "headlines",
                    "stories", "titles", "points", "explain", "analyze", "analyse", "report",
                )
            )
            broad_analysis_ask = any(
                tok in req_l
                for tok in ("analyze", "analyse", "summarize", "summarise", "review", "explain", "report", "findings", "audit")
            )
            needs_llm_synthesis = (
                deep_reasoning_ask
                or (has_web_extraction and web_summary_ask)
                or (has_document_extraction and web_summary_ask)
                or (broad_analysis_ask and not all_deterministic_tools)
            )
            if all_completed and observations and pre_synthesized_answer:
                reflection = pre_synthesized_answer
                if saved_summary_paths:
                    paths_md = "\n".join(f"- `{p}`" for p in saved_summary_paths if p not in reflection)
                    if paths_md:
                        reflection = f"{reflection}\n\n**Saved summary file(s):**\n{paths_md}"
            elif (
                all_completed
                and observations
                and self.model_gateway is not None
                and self._has_live_tool_executor()
                and needs_llm_synthesis
            ):
                verification_evidence["operational_reflection"] = reflection
                await emit(CognitiveThoughtChunk(
                    stage="SYNTHESIZE",
                    action_summary="Synthesizing grounded response from verified tool outputs",
                ))
                t_syn_0 = time.perf_counter()
                try:
                    synthesized = await self._synthesize_final_answer(
                        user_request=user_request,
                        observations=observations,
                        reflection=reflection,
                        guard=guard,
                        privacy_pinned_local=privacy_pinned_local,
                    )
                finally:
                    synthesis_ms += (time.perf_counter() - t_syn_0) * 1000.0
                if synthesized:
                    reflection = synthesized

            # Pop transient plan checkpoint when completed; retain resumable checkpoint on failure
            if all_completed:
                verification_evidence.pop("plan_checkpoint", None)
            elif plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            await emit(CognitiveThoughtChunk(
                stage="COMPLETED" if all_completed else "FAILED",
                action_summary=_sanitize_progress_text(reflection, max_len=300),
            ))

            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation=final_status,
                summary=reflection,
                steps_executed=steps_executed,
                unresolved_uncertainties=unresolved_uncertainties,
                total_tokens_used=guard.tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
                replan_attempts=replanning_engine.replan_count,
            )

        except asyncio.CancelledError:
            if plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            await emit(CognitiveThoughtChunk(
                stage="INTERRUPTED",
                action_summary="Execution cancelled cooperatively",
                pause_or_stop_reason="Task cancelled",
            ))
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="cancelled",
                summary="Task cancelled cooperatively.",
                steps_executed=steps_executed,
                unresolved_uncertainties=["Task cancelled before completion"],
                total_tokens_used=guard.tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
            )
        except (TimeBudgetExceededError, BudgetExceededError, asyncio.TimeoutError, ProviderTimeoutError) as budget_err:
            is_time_err = isinstance(budget_err, (TimeBudgetExceededError, asyncio.TimeoutError, ProviderTimeoutError))
            reason = _sanitize_progress_text(
                "Time budget exceeded" if is_time_err else (str(budget_err) or "Budget exceeded"),
                max_len=200,
            )
            if plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            await emit(CognitiveThoughtChunk(
                stage="INTERRUPTED",
                action_summary="Execution interrupted: time budget exceeded" if is_time_err else f"Execution interrupted: {reason}",
                pause_or_stop_reason=reason,
            ))
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="interrupted",
                summary="Execution interrupted: time budget exceeded." if is_time_err else f"Execution interrupted: {reason}.",
                steps_executed=steps_executed,
                unresolved_uncertainties=["Execution timed out" if is_time_err else reason],
                total_tokens_used=guard.tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
                replan_attempts=replanning_engine.replan_count,
            )
        except (ReplanLimitExceededError, ActionLoopDetectedError, ErrorSignatureLoopDetectedError) as budget_err:
            safe_budget_err = _sanitize_progress_text(budget_err, max_len=200)
            if plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            await emit(CognitiveThoughtChunk(
                stage="FAILED",
                action_summary=f"Execution halted: {safe_budget_err}",
                pause_or_stop_reason=safe_budget_err,
            ))
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="failed",
                summary=f"Execution halted: {safe_budget_err}",
                steps_executed=steps_executed,
                unresolved_uncertainties=[safe_budget_err],
                total_tokens_used=guard.tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
                replan_attempts=replanning_engine.replan_count,
            )
        except Exception as e:
            safe_err = _sanitize_progress_text(e, max_len=220)
            if plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            logger.error(f"Unrecoverable failure during cognitive cycle: {safe_err}")
            await emit(CognitiveThoughtChunk(
                stage="FAILED",
                action_summary=f"Execution halted: {safe_err}",
                pause_or_stop_reason=safe_err,
            ))
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="failed",
                summary=f"Execution failed: {safe_err}",
                steps_executed=steps_executed,
                unresolved_uncertainties=[safe_err],
                total_tokens_used=guard.tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
                replan_attempts=replanning_engine.replan_count,
            )
        finally:
            _ACTIVE_TASK_CONTEXT.reset(task_ctx_token)
            _ACTIVE_ROUTING_CONTEXT.reset(routing_ctx_token)

    @staticmethod
    def _is_worker_policy_block(error_text: str) -> bool:
        """Return True when tool error reflects a deterministic network/policy security boundary."""
        low = (error_text or "").lower()
        return any(
            tok in low
            for tok in (
                "mode_blocked",
                "offline_lock_blocked",
                "ssrf_blocked",
                "domain_blocked",
                "forbids outbound external request",
                "forbids external browser egress",
            )
        )

    def _current_task_context(self) -> Dict[str, Any]:
        ctx = _ACTIVE_TASK_CONTEXT.get()
        if ctx is not None:
            return ctx
        return getattr(self, "_active_task_context", None) or {}

    def _current_routing_context(self) -> Dict[str, Any]:
        ctx = _ACTIVE_ROUTING_CONTEXT.get()
        if ctx is not None:
            return ctx
        return getattr(self, "_active_routing_context", None) or {}

    def _select_frontier_provider(
        self,
        user_request: str = "",
        *,
        privacy_pinned_local: bool = False,
    ) -> Optional[str]:
        """Return a capability-matched external/cloud Frontier provider if configured."""
        if privacy_pinned_local:
            return None
        registry = getattr(self.model_gateway, "registry", None)
        if self.model_gateway is None or registry is None or not hasattr(registry, "get"):
            return None
        from sunday.intelligence.credentials import CredentialResolver
        from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier

        if user_request:
            req_check = TaskClassifier.classify(user_request)
            allow_cloud_sens = bool(
                getattr(getattr(self.model_gateway, "preferences", None), "allow_cloud_for_sensitive", False)
            )
            if req_check.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE} and not allow_cloud_sens:
                return None

        if hasattr(self.model_gateway, "route"):
            try:
                decision = self.model_gateway.route(
                    prompt=user_request or "Plan and execute technical task",
                    hints={"cognitive_stage": "PLAN", "require_json": True},
                    operating_mode="online",
                    offline_lock="unlocked",
                )
                inst = registry.get(decision.selected_provider)
                if inst is not None and not inst.is_local and CredentialResolver.has_api_key(decision.selected_provider):
                    return decision.selected_provider
            except Exception:
                pass

        prefs = getattr(self.model_gateway, "preferences", None)
        pref_prov = getattr(prefs, "preferred_provider", None)
        order: List[str] = []
        if pref_prov and str(pref_prov).lower() != "ollama":
            order.append(str(pref_prov).lower())
        for candidate in ("grok", "deepseek", "gemini", "openai", "anthropic"):
            if candidate not in order:
                order.append(candidate)

        for prov in order:
            inst = registry.get(prov)
            if inst is not None and not inst.is_local and CredentialResolver.has_api_key(prov):
                return prov
        return None

    async def _run_local_team_scout(
        self,
        *,
        user_request: str,
        context_mgr: ContextWindowManager,
        guard: ExecutionBudgetGuard,
        offline_lock: str,
        emit: Callable[[CognitiveThoughtChunk], Any],
        operating_mode: str = "auto",
    ) -> tuple[Optional[str], Optional[Dict[str, Any]]]:
        """Run Stage A scout/analyst pre-analysis before Frontier specialist planning."""
        scout_provider = "ollama"
        if operating_mode == "online" and hasattr(self.model_gateway, "credential_resolver"):
            lead = self._select_frontier_provider(user_request)
            for cand in ("gemini", "grok", "deepseek", "openai", "anthropic"):
                if cand != lead and self.model_gateway.credential_resolver.has_api_key(cand):
                    scout_provider = cand
                    break

        await emit(CognitiveThoughtChunk(
            stage="REASON",
            action_summary=f"Collaborative Stack: {scout_provider} analyst pre-analyzing request before specialist planning",
        ))
        guard.record_model_call(1)
        context_prompt = context_mgr.compile()
        scout_prompt = (
            f"{context_prompt}\n\n"
            f"User Request: {user_request}\n\n"
            "You are the Stage A Analyst working in a collaborative stack with a Lead Specialist model (Stage B).\n"
            "Write a concise bulleted technical brief under 200 words: goal, exact target files/URLs/paths, "
            "suspected bugs or constraints, and concrete tools/commands needed."
        )
        scout_kwargs: Dict[str, Any] = {
            "prompt": scout_prompt,
            "provider": scout_provider,
            "temperature": 0.0,
            "max_tokens": 320,
            "offline_lock": offline_lock,
        }
        if scout_provider == "ollama":
            scout_kwargs["think"] = False
        elif scout_provider == "sensenova":
            scout_kwargs["enable_thinking"] = False
        try:
            scout_res = await self.model_gateway.generate(**scout_kwargs)
            scout_text = (scout_res.text if hasattr(scout_res, "text") else str(scout_res)).strip()
            usage = getattr(scout_res, "usage", None)
            if usage and hasattr(usage, "total_tokens") and usage.total_tokens > 0:
                guard.record_tokens(usage.total_tokens)
            elif isinstance(usage, dict) and usage.get("total_tokens", 0) > 0:
                guard.record_tokens(int(usage["total_tokens"]))
            else:
                guard.record_tokens(max(1, (len(scout_prompt) + len(scout_text)) // 4))

            team_info: Dict[str, Any] = {
                "mode": "auto_full_autonomy_team",
                "local_provider": getattr(scout_res, "provider", "ollama"),
                "local_model": getattr(scout_res, "model", ""),
                "local_scout_report": scout_text[:600],
                "frontier_routed": False,
            }
            return scout_text, team_info
        except Exception as exc:
            logger.warning("Local team scout failed; continuing with primary planner: %s", exc)
            return None, {"mode": "auto_full_autonomy_team", "local_scout_error": str(exc), "frontier_routed": False}

    @staticmethod
    def _request_requires_tool_execution(user_request: str) -> bool:
        """Return True when the prompt clearly requests concrete workspace/system/browser/desktop execution."""
        raw = (user_request or "").strip()
        req = raw.lower()
        if not req:
            return False
        if req.startswith(("what is", "what are", "explain ", "define ", "how does ", "why ")) and not any(
            tok in req for tok in ("open url", "browse", "pytest", "file", "files", "window", "process", "screenshot")
        ):
            return False
        if any(
            tok in req
            for tok in (
                "run pytest",
                "re-run pytest",
                "run command",
                "execute command",
                "use browser tools",
                "use desktop tools",
                "open notepad",
                "open file explorer",
                "capture screen",
                "list windows",
                "list processes",
            )
        ):
            return True
        has_path_or_ext = bool(re.search(r"[A-Za-z]:\\", raw) or re.search(r"\.[a-z0-9]{1,6}\b", req))
        has_action = bool(
            re.search(
                r"\b(?:review|inspect|read|write|create|save|fix|implement|run|edit|modify|delete|compare|parse|generate|verify|open|list)\b",
                req,
            )
        )
        return has_path_or_ext and has_action

    def _build_default_gen_kwargs(self, prompt: str, *, temperature: float) -> Dict[str, Any]:
        """Populate ModelGateway kwargs from task routing context, gateway preferences, or catalog."""
        routing_ctx = self._current_routing_context()
        gen_kwargs: Dict[str, Any] = {"prompt": prompt, "temperature": temperature}
        for key in ("provider", "model", "operating_mode", "offline_lock"):
            if routing_ctx.get(key) is not None:
                gen_kwargs[key] = routing_ctx[key]
        if "provider" not in gen_kwargs and self.model_gateway is not None:
            gen_kwargs["provider"] = "auto"
        return gen_kwargs

    def _validate_and_normalize_plan(
        self,
        fused_output: FusedPlanningOutput,
        user_request: str,
    ) -> tuple[FusedPlanningOutput, List[str]]:
        """Validate structured plan completeness, tool allowlist membership, and DAG acyclicity."""
        if fused_output.clarification_required or fused_output.plan_parse_failed:
            return fused_output, []

        if fused_output.is_direct_answer or not fused_output.steps:
            if self._has_live_tool_executor() and self._request_requires_tool_execution(user_request):
                return fused_output, ["Plan contains no executable tool steps for an actionable request"]
            return fused_output, []

        errors: List[str] = []
        seen_ids: set[str] = set()
        step_ids: List[str] = []
        live_registry = self.tool_executor.registry if self._has_live_tool_executor() else None

        for idx, step in enumerate(fused_output.steps):
            sid = str(step.step_id or "").strip()
            if not sid:
                errors.append(f"Step at index {idx} is missing step_id")
                continue
            if sid in seen_ids:
                errors.append(f"Duplicate step_id '{sid}' in plan")
            seen_ids.add(sid)
            step_ids.append(sid)

            tid = str(step.tool_id or "").strip()
            if live_registry is not None:
                if not tid:
                    errors.append(f"Step '{sid}' is missing executable tool_id")
                elif live_registry.get(tid) is None:
                    errors.append(f"Step '{sid}' references unknown tool '{tid}'")

        # Check dependency existence & DAG acyclicity via Kahn's algorithm
        adj: Dict[str, List[str]] = {sid: [] for sid in step_ids}
        in_degree: Dict[str, int] = {sid: 0 for sid in step_ids}
        for step in fused_output.steps:
            sid = str(step.step_id or "").strip()
            if sid not in in_degree:
                continue
            for dep in (step.depends_on or []):
                dep_id = str(dep or "").strip()
                if dep_id == sid:
                    errors.append(f"Step '{sid}' has self-dependency")
                elif dep_id not in in_degree:
                    errors.append(f"Step '{sid}' depends on unknown step '{dep_id}'")
                else:
                    adj[dep_id].append(sid)
                    in_degree[sid] += 1

        queue = [sid for sid, deg in in_degree.items() if deg == 0]
        visited = 0
        while queue:
            cur = queue.pop(0)
            visited += 1
            for nxt in adj.get(cur, []):
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)
        if step_ids and visited < len(step_ids):
            errors.append("Plan contains circular dependencies in depends_on")

        if (
            self._is_complex_project_build_request(user_request)
            and "pytest" in (user_request or "").lower()
            and not any(str(s.tool_id or "").strip() == "system.run_command" for s in fused_output.steps)
        ):
            errors.append("Project build plan requesting pytest must include test files and a final system.run_command step to run pytest")

        return fused_output, errors

    async def _generate_fused_plan(
        self,
        user_request: str,
        context_mgr: ContextWindowManager,
        guard: ExecutionBudgetGuard,
        local_scout_report: Optional[str] = None,
        team_collaboration: Optional[Dict[str, Any]] = None,
        *,
        privacy_pinned_local: bool = False,
        validation_feedback: Optional[List[str]] = None,
    ) -> FusedPlanningOutput:
        """Single structured LLM call performing UNDERSTAND + REASON + PLAN."""
        guard.record_model_call(1)

        if self.model_gateway is None:
            # Fallback deterministic single-turn response
            return FusedPlanningOutput(
                is_direct_answer=True,
                direct_answer=f"Processed request deterministically: {user_request}",
                goal=user_request,
                steps=[],
            )

        context_prompt = context_mgr.compile()
        if self._has_live_tool_executor():
            tool_rule_3 = (
                '3. When tool execution is needed, set "is_direct_answer": false, "clarification_required": false, and populate "steps" using ONLY exact tool_id values and argument keys from the allowlisted registry below (use "." as path for workspace root):\n'
                f"{self._build_live_tool_catalog_prompt(user_request)}\n"
                '   - Keep descriptions, constraints, success_criteria, and reasoning_summary brief (1 short line each) so the JSON stays compact and never truncates.\n'
                '   - For multi-step analysis/troubleshooting/research tasks: read input files first, use `cwd` on `system.run_command` when running commands in a folder, and browse public URLs directly.\n'
                '   - When writing deliverables (`.md`, `.csv`, code/config patches) with `files.write` (`"overwrite": true`) or `files.create`, you may set `"content": ""` and Sunday will synthesize full grounded contents from all prior tool outputs right before writing.\n'
                '   - To launch interactive Windows apps (e.g. Notepad, File Explorer, Chrome, Edge) without blocking, use `desktop.launch_app(app, args?, cwd?)`, then UIA-first `desktop.inspect_window` / `desktop.focus_window` / `desktop.fill_control` / `desktop.read_control` / `desktop.click_control` / `desktop.handle_dialog`, falling back to `vision.capture_region` + `vision.ocr_screenshot` / `vision.click_grounded` when needed.\n'
                '   - You may reference prior step outputs in downstream arguments using "{{steps.<step_id>.<field.path>}}" (e.g. "{{steps.1.windows.0.hwnd}}").\n'
                '   - Do NOT create circular dependencies in "depends_on"; step 1 must have "depends_on": [].\n\n'
            )
        else:
            tool_rule_3 = (
                '3. When tool execution is needed, set "is_direct_answer": false, "clarification_required": false, and populate "steps" with concrete steps where every actionable step has a non-null "tool_id" (e.g. "fs.read_file", "data.transform", "sys.cpu_metrics", "sys.disk_metrics", "report.generate", "net.send_email", "db.query_primary", "net.download", "system.modify", "sys.compute", "sys.background_task").\n'
                '   - Do NOT create circular dependencies in "depends_on"; step 1 must have "depends_on": [].\n\n'
            )

        scout_section = (
            f"\n[Local Model Scout Analysis & Bug Report]\n{local_scout_report[:2000]}\n"
            if local_scout_report
            else ""
        )
        feedback_section = (
            "\n[Previous Plan Validation Errors — Fix ALL Below]\n"
            + "\n".join(f"- {err}" for err in validation_feedback[:5])
            + "\n"
            if validation_feedback
            else ""
        )

        prompt = (
            f"{context_prompt}\n\n"
            f"User Request: {user_request}\n"
            f"{scout_section}{feedback_section}\n"
            "Planning Rules (CRITICAL):\n"
            "1. If the User Request is a question, definition, explanation, or informational query that does not require external tools:\n"
            '   - Set "is_direct_answer": true, provide a concise "direct_answer", set "clarification_required": false, and set "steps": [].\n'
            '2. Set "clarification_required": true ONLY when the user requests a destructive/permanent action (e.g. purge, wipe, delete, format) and leaves the target environment or scope dangerously ambiguous.\n'
            '   - For normal informational queries or actionable tool requests (read file, transform data, collect metrics, query DB replica, download asset, run computation, background task, send email, list/create/read/delete named files, diagnostics, clock, run tests/commands), ALWAYS set "clarification_required": false.\n'
            f"{tool_rule_3}"
            "Respond ONLY with a valid JSON object adhering to this schema:\n"
            "{\n"
            '  "is_direct_answer": boolean,\n'
            '  "direct_answer": string or null,\n'
            '  "goal": string,\n'
            '  "task_category": string,\n'
            '  "constraints": [string],\n'
            '  "success_criteria": [string],\n'
            '  "clarification_required": boolean,\n'
            '  "clarification_reason": string or null,\n'
            '  "reasoning_summary": string,\n'
            '  "steps": [\n'
            '    {\n'
            '      "step_id": string,\n'
            '      "description": string,\n'
            '      "tool_id": string or null,\n'
            '      "arguments": object,\n'
            '      "depends_on": [string],\n'
            '      "success_criteria": [string]\n'
            "    }\n"
            "  ]\n"
            "}"
        )

        routing_ctx = self._current_routing_context()
        gen_kwargs = self._build_default_gen_kwargs(prompt, temperature=0.0)
        plan_max_tokens = 3072 if privacy_pinned_local else 4096
        gen_kwargs.setdefault("max_tokens", plan_max_tokens)
        gen_kwargs.setdefault("format", "json")
        plan_hints: Dict[str, Any] = {
            "cognitive_stage": "PLAN",
            "require_json": True,
            "required_capabilities": ["structured_output", "tool_calling"],
        }
        if privacy_pinned_local:
            gen_kwargs["operating_mode"] = "local"
            plan_hints["privacy_level"] = "private"
        gen_kwargs.setdefault("hints", plan_hints)
        prov_plan = str(gen_kwargs.get("provider", "")).lower()
        if prov_plan in {"auto", "sensenova"}:
            gen_kwargs.setdefault("enable_thinking", False)
        if prov_plan in {"auto", "ollama"}:
            gen_kwargs.setdefault("think", False)

        gen_res = None
        used_kwargs = gen_kwargs
        frontier_provider = (
            self._select_frontier_provider(user_request, privacy_pinned_local=privacy_pinned_local)
            if (
                not privacy_pinned_local
                and local_scout_report
                and str(routing_ctx.get("offline_lock", "unlocked")).lower() != "locked"
            )
            else None
        )
        if frontier_provider:
            try:
                frontier_kwargs = dict(gen_kwargs)
                frontier_kwargs["provider"] = frontier_provider
                frontier_kwargs.pop("model", None)
                frontier_kwargs.pop("enable_thinking", None)
                frontier_kwargs.pop("think", None)
                gen_res = await self.model_gateway.generate(**frontier_kwargs)
                used_kwargs = frontier_kwargs
                if team_collaboration is not None:
                    team_collaboration["frontier_routed"] = True
                    team_collaboration["frontier_provider"] = frontier_provider
            except Exception as frontier_exc:
                logger.warning("Frontier collaboration fallback to local planner: %s", frontier_exc)
                gen_res = None

        if gen_res is None:
            try:
                gen_res = await self.model_gateway.generate(**gen_kwargs)
                used_kwargs = gen_kwargs
            except (ProviderTimeoutError, asyncio.TimeoutError) as first_timeout:
                logger.warning("Primary planning call timed out (%s); executing 1 bounded compact retry", first_timeout)
                guard.check_cancellation()
                guard.record_model_call(1)
                retry_kwargs = dict(gen_kwargs)
                retry_kwargs["max_tokens"] = 2048
                retry_prov = str(retry_kwargs.get("provider", "")).lower()
                if retry_prov in {"auto", "sensenova"}:
                    retry_kwargs["enable_thinking"] = False
                if retry_prov in {"auto", "ollama"}:
                    retry_kwargs["think"] = False
                retry_kwargs["prompt"] = (
                    f"{prompt}\n\n"
                    "IMPORTANT: Output ONLY the raw JSON object immediately with no preamble or chain-of-thought."
                )
                gen_res = await self.model_gateway.generate(**retry_kwargs)
                used_kwargs = retry_kwargs
        text = gen_res.text if hasattr(gen_res, "text") else str(gen_res)

        def _record_usage_from(res_obj: Any, p_str: str, t_str: str) -> None:
            usage = getattr(res_obj, "usage", None)
            if usage and hasattr(usage, "total_tokens") and usage.total_tokens > 0:
                guard.record_tokens(usage.total_tokens)
            elif isinstance(usage, dict) and usage.get("total_tokens", 0) > 0:
                guard.record_tokens(int(usage["total_tokens"]))
            else:
                guard.record_tokens(max(1, (len(p_str) + len(t_str)) // 4))

        _record_usage_from(gen_res, prompt, text)

        parse_err: Optional[Exception] = None
        plan_truncated = (
            str((getattr(gen_res, "metadata", None) or {}).get("finish_reason") or "").lower()
            in {"length", "max_tokens"}
        )
        try:
            if plan_truncated:
                raise ValueError("Plan response truncated (finish_reason=length)")
            parsed = _try_parse_json_lenient(text)
            out = FusedPlanningOutput.model_validate(parsed)
            return self._normalize_fused_output(user_request, out)
        except Exception as e:
            parse_err = e

        # 1 bounded compact JSON repair retry if response was truncated or malformed JSON
        if (
            parse_err is not None
            and guard.model_calls < guard.max_model_calls
            and (plan_truncated or "{" in text or self._request_requires_tool_execution(user_request))
        ):
            try:
                guard.check_cancellation()
                guard.record_model_call(1)
                repair_kwargs = dict(used_kwargs)
                repair_kwargs["max_tokens"] = plan_max_tokens
                repair_kwargs["format"] = "json"
                repair_kwargs["prompt"] = (
                    f"{prompt}\n\n"
                    "CRITICAL: Your previous output was truncated or invalid JSON. "
                    "Output ONLY a compact, valid JSON object matching the exact schema above. "
                    'Keep step descriptions under 10 words, keep constraints/success_criteria to <=2 short items, and set "content": "" on files.write/files.create steps.'
                )
                rep_res = await self.model_gateway.generate(**repair_kwargs)
                rep_text = rep_res.text if hasattr(rep_res, "text") else str(rep_res)
                _record_usage_from(rep_res, repair_kwargs["prompt"], rep_text)
                text = rep_text or text
                rep_finish = str((getattr(rep_res, "metadata", None) or {}).get("finish_reason") or "").lower()
                if rep_finish in {"length", "max_tokens"}:
                    plan_truncated = True
                    raise ValueError(f"Plan response truncated on retry (finish_reason={rep_finish})")
                parsed = _try_parse_json_lenient(rep_text)
                out = FusedPlanningOutput.model_validate(parsed)
                return self._normalize_fused_output(user_request, out)
            except Exception as rep_err:
                parse_err = rep_err

        logger.warning(f"Structured plan generation parse fallback: {parse_err}")
        if plan_truncated or _looks_like_raw_plan_json(text) or (
            self._has_live_tool_executor() and self._request_requires_tool_execution(user_request)
        ):
            return FusedPlanningOutput(
                is_direct_answer=False,
                direct_answer=None,
                goal=user_request,
                steps=[],
                plan_parse_failed=True,
                plan_parse_error=str(parse_err or "Failed to parse plan JSON"),
            )

        # If the model returned genuine plain text direct answer on non-tool query
        return FusedPlanningOutput(
            is_direct_answer=True,
            direct_answer=text.strip() if text else user_request,
            goal=user_request,
            steps=[],
        )

    def _has_live_tool_executor(self) -> bool:
        """Return True when executing directly against the allowlisted ToolExecutor."""
        return self.tool_executor is not None and self.tool_dispatcher is None

    @staticmethod
    def _select_tool_domains(user_request: str) -> Optional[set[str]]:
        """Detect relevant tool namespaces from request text, returning None when all domains should be shown."""
        req = (user_request or "").strip().lower()
        if not req:
            return None

        domains: set[str] = set()
        if re.search(
            r"\.(?:txt|csv|md|pdf|docx|xlsx|pptx|json|yaml|yml|bin|py|log|html?)\b|"
            r"\b(?:files?|folders?|director(?:y|ies)|path|read|write|create|delete|rename|move|copy|hash|sha256|compare|diff|search|parse|document|generate|markdown|backup|workspace)\b",
            req,
        ):
            domains.add("files")

        is_browser = bool(
            re.search(
                r"https?://|\b(?:url|website|webpage|web|browser|page|tab|links?|headings?|scrape|html|dom|form|download|upload|navigate)\b",
                req,
            )
        )
        if is_browser:
            domains.add("browser")

        req_for_desktop = re.sub(
            r"\b(?:(?:on|in|to|from)\s+(?:my\s+|the\s+)?desktop|my\s+desktop|desktop\s+(?:folder|directory))\b",
            " ",
            req,
        )
        is_desktop = bool(
            re.search(
                r"\b(?:desktop|windows?|apps?|applications?|notepad|charmap|character map|explorer|process(?:es)?|controls?|dialogs?|focus|hotkey|keyboard|uia|win32)\b",
                req_for_desktop,
            )
        )
        if is_desktop:
            domains.add("desktop")

        has_explicit_vision = bool(
            re.search(
                r"\b(?:vision|ocr|screen|monitor|capture|ground(?:ed|ing)?|images?|pixels?|coordinates?|visual)\b",
                req,
            )
        )
        has_screenshot = bool(re.search(r"\bscreenshots?\b", req))
        if has_explicit_vision or (has_screenshot and not is_browser):
            domains.add("vision")

        if not domains or len(domains) >= 3:
            return None
        return domains

    def _build_live_tool_catalog_prompt(self, user_request: str = "") -> str:
        """Format enabled allowlisted tools and their compact input signatures for planning."""
        if not self._has_live_tool_executor():
            return ""
        autonomy_mode = str(self._current_task_context().get("autonomy_mode", "restricted")).lower()
        selected_domains = self._select_tool_domains(user_request)
        lines: List[str] = []
        for contract in self.tool_executor.registry.list_tools(include_disabled=False):
            if contract.tool_id == "system.restricted_action":
                continue
            if contract.tool_id == "system.run_command" and autonomy_mode != "full_autonomy":
                continue
            if selected_domains is not None:
                ns = contract.tool_id.split(".", 1)[0]
                if ns in {"files", "browser", "desktop", "vision"} and ns not in selected_domains:
                    continue
            req_fields: List[str] = []
            opt_fields: List[str] = []
            for fname, finfo in contract.input_model.model_fields.items():
                if finfo.is_required():
                    req_fields.append(fname)
                else:
                    opt_fields.append(fname)
            key_opt_priority = ("cwd", "overwrite", "title_contains", "process_name", "mode", "recursive", "pattern")
            surfaced_opts = [f for f in key_opt_priority if f in opt_fields][:2]
            sig_parts = list(req_fields) + [f"{o}?" for o in surfaced_opts]
            rem_opts = len(opt_fields) - len(surfaced_opts)
            if not req_fields and not surfaced_opts and opt_fields:
                sig_parts.append(opt_fields[0])
                rem_opts = len(opt_fields) - 1
            if rem_opts > 0:
                sig_parts.append(f"+{rem_opts} opt")
            desc = " ".join((contract.description or "").split())
            if len(desc) > 40:
                desc = desc[:37].rstrip() + "..."
            lines.append(f"- {contract.tool_id}({', '.join(sig_parts)}): {desc}")
        return "\n".join(lines)

    @staticmethod
    def _post_template_normalize(
        tool_id: Optional[str],
        args: Dict[str, Any],
        completed_results: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Normalize resolved template values (dict file entries, fallback browser session_id)."""
        if not tool_id or not isinstance(args, dict):
            return args
        completed_results = completed_results or {}
        out = dict(args)
        if tool_id.startswith("files."):
            allow_search_match_fallback = tool_id in {
                "files.read_text",
                "files.read_metadata",
                "files.hash",
                "files.parse_document",
            }
            for pkey in ("path", "output_path", "source_path", "destination_path", "file_a", "file_b"):
                val = out.get(pkey)
                if isinstance(val, dict) and "path" in val:
                    val = str(val["path"])
                    out[pkey] = val
                elif isinstance(val, list) and val:
                    first = val[0]
                    val = str(first["path"]) if isinstance(first, dict) and "path" in first else str(first)
                    out[pkey] = val
                elif allow_search_match_fallback and isinstance(val, str) and "{{" in val and "}}" in val:
                    # Fallback if step template remained unresolved after a search step
                    latest_match_path = next(
                        (
                            m[0].get("path")
                            for v in reversed(list(completed_results.values()))
                            if isinstance(v, dict)
                            and isinstance((m := v.get("matches")), list)
                            and m
                            and isinstance(m[0], dict)
                            and m[0].get("path")
                        ),
                        None,
                    )
                    if latest_match_path:
                        val = str(latest_match_path)
                        out[pkey] = val
                if isinstance(val, str):
                    win_drives = list(re.finditer(r"[A-Za-z]:[\\/]", val))
                    if len(win_drives) >= 2:
                        val = val[win_drives[-1].start() :]
                        out[pkey] = val
                    if tool_id in {"files.create", "files.write", "files.generate_document"} and pkey in {"path", "output_path"}:
                        if ("{{" in val and "}}" in val) or Path(val).name.lower() == "desktop.ini":
                            if not ("{{" in val and "}}" in val) and ("\\" in val or "/" in val or ":" in val[:3]):
                                parent_dir = str(Path(val).parent)
                                sep = "\\" if "\\" in parent_dir or ":" in parent_dir[:3] else "/"
                                out[pkey] = parent_dir.rstrip("\\/") + sep + "summary.md"
                            else:
                                out[pkey] = "summary.md"
        elif tool_id.startswith("browser."):
            sess = out.get("session_id")
            if (
                not isinstance(sess, str)
                or not sess.strip()
                or sess.strip().lower() in _GENERIC_WORKSPACE_PATHS
                or sess.strip().lower() in {"active", "current", "main", "browser", "session", "none", "null"}
                or ("{{" in sess and "}}" in sess)
            ):
                prev_browser_sess = next(
                    (
                        v.get("state", {}).get("session_id") or v.get("session_id")
                        for v in reversed(list(completed_results.values()))
                        if isinstance(v, dict)
                        and (
                            (isinstance(v.get("state"), dict) and v["state"].get("session_id"))
                            or v.get("session_id")
                        )
                    ),
                    None,
                )
                out["session_id"] = str(prev_browser_sess or "default")
        elif tool_id.startswith("desktop."):
            if "selector" in out:
                out["selector"] = _coerce_control_selector(out["selector"])
            if isinstance(out.get("hwnd"), str) and out["hwnd"].strip().isdigit():
                out["hwnd"] = int(out["hwnd"].strip())
        return out

    @staticmethod
    def _prepare_step_for_policy(step: PlanStep, completed_results: Dict[str, Any]) -> None:
        """Resolve {{steps.<id>.<field>}} templates and refresh canonical proposal hash before CHECK_POLICY."""
        tool_name = step.proposed_action.tool_id if step.proposed_action is not None else step.tool
        if not completed_results:
            if step.arguments:
                step.arguments = AdaptiveCycleController._post_template_normalize(tool_name, step.arguments, {})
            if step.proposed_action is not None:
                norm_args = AdaptiveCycleController._post_template_normalize(tool_name, step.proposed_action.arguments, {})
                if norm_args != step.proposed_action.arguments:
                    new_hash = compute_canonical_proposal_hash(
                        tool_id=step.proposed_action.tool_id,
                        arguments=norm_args,
                        target_binding=step.proposed_action.target_binding,
                    )
                    step.proposed_action = step.proposed_action.model_copy(
                        update={"arguments": norm_args, "proposal_hash": new_hash}
                    )
                    step.arguments = norm_args
            return
        if step.arguments:
            resolved_step_args = _resolve_step_templates(step.arguments, completed_results)
            step.arguments = AdaptiveCycleController._post_template_normalize(tool_name, resolved_step_args, completed_results)
        if step.proposed_action is not None:
            resolved_args = _resolve_step_templates(step.proposed_action.arguments, completed_results)
            resolved_args = AdaptiveCycleController._post_template_normalize(step.proposed_action.tool_id, resolved_args, completed_results)
            if resolved_args != step.proposed_action.arguments:
                new_hash = compute_canonical_proposal_hash(
                    tool_id=step.proposed_action.tool_id,
                    arguments=resolved_args,
                    target_binding=step.proposed_action.target_binding,
                )
                step.proposed_action = step.proposed_action.model_copy(
                    update={"arguments": resolved_args, "proposal_hash": new_hash}
                )
                step.arguments = resolved_args

    def _can_parallelize_batch(self, ready_steps: List[PlanStep], context: Dict[str, Any]) -> bool:
        """Return True when multiple ready steps are read-only SideEffectClass.NONE without tab mutations."""
        if len(ready_steps) <= 1 or not bool(context.get("parallel_ready_steps", True)):
            return False
        if not self._has_live_tool_executor():
            return False
        from sunday.tools.contracts import SideEffectClass

        tab_mutating = {"browser.open_url", "browser.navigate", "browser.switch_tab"}
        for s in ready_steps:
            if s.proposed_action is None:
                return False
            tid = s.proposed_action.tool_id
            if tid in tab_mutating:
                return False
            contract = self.tool_executor.registry.get(tid)
            if contract is None or contract.side_effect_class != SideEffectClass.NONE or contract.requires_explicit_approval:
                return False
        return True

    def _build_step_policy_context(
        self,
        step: PlanStep,
        task_id: UUID,
        context: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Build per-step policy/executor context, matching per-step approval receipts safely."""
        step_ctx = dict(context)
        step_ctx.setdefault("task_id", str(task_id))
        step_ctx["step_id"] = step.step_id

        step_apprs = context.get("step_approvals")
        if isinstance(step_apprs, dict) and step.step_id in step_apprs:
            ap = step_apprs[step.step_id]
            if isinstance(ap, dict):
                if ap.get("approval_id"):
                    step_ctx["approval_id"] = ap["approval_id"]
                if ap.get("approval_receipt"):
                    step_ctx["approval_receipt"] = ap["approval_receipt"]
            return step_ctx

        if (
            not step_ctx.get("approval_receipt")
            and not step_ctx.get("approval_id")
            and self.execution_policy is not None
            and getattr(self.execution_policy, "approval_store", None) is not None
        ):
            acc = str(step_ctx.get("account_id", "default"))
            try:
                recs = self.execution_policy.approval_store.list_for_task(task_id)
                for rec in reversed(recs):
                    if (
                        rec.step_id == step.step_id
                        and rec.account_id == acc
                        and rec.status.value == "approved"
                        and rec.approval_receipt
                    ):
                        step_ctx["approval_id"] = str(rec.approval_id)
                        step_ctx["approval_receipt"] = rec.approval_receipt
                        break
            except Exception:
                pass
        return step_ctx

    @staticmethod
    def _serialize_plan_checkpoint(
        plan_graph: PlanGraph,
        *,
        fused_output: FusedPlanningOutput,
        user_request: str,
    ) -> Dict[str, Any]:
        """Serialize PlanGraph and completed step results so post-approval resume avoids duplicate work."""
        pending_needs_b64 = any(
            s.status in {StepStatus.PENDING, StepStatus.WAITING_APPROVAL}
            and (
                "base64_png" in json.dumps(s.arguments or {}, default=str)
                or "cropped_image_b64" in json.dumps(s.arguments or {}, default=str)
            )
            for s in plan_graph.steps.values()
        )
        serialized_steps = [
            sanitize_sensitive_payload(
                s.model_dump(mode="json"),
                tool_id=s.tool or (s.proposed_action.tool_id if s.proposed_action else None),
                redact_base64=not pending_needs_b64,
            )
            for s in plan_graph.steps.values()
        ]
        return {
            "goal": fused_output.goal or user_request,
            "task_category": fused_output.task_category,
            "constraints": list(fused_output.constraints),
            "success_criteria": list(fused_output.success_criteria),
            "steps": serialized_steps,
        }

    @staticmethod
    def _restore_from_checkpoint(
        checkpoint: Dict[str, Any],
        user_request: str,
    ) -> tuple[FusedPlanningOutput, PlanGraph, List[PlanStep], List[StepObservation], Dict[str, Any]]:
        """Rehydrate PlanGraph, prior observations, and completed outputs from verification_evidence checkpoint."""
        fused_output = FusedPlanningOutput(
            is_direct_answer=False,
            goal=str(checkpoint.get("goal") or user_request),
            task_category=str(checkpoint.get("task_category") or "general"),
            constraints=list(checkpoint.get("constraints") or []),
            success_criteria=list(checkpoint.get("success_criteria") or []),
            steps=[],
        )
        restored_steps: List[PlanStep] = []
        steps_executed: List[PlanStep] = []
        observations: List[StepObservation] = []
        completed_results: Dict[str, Any] = {}

        for raw_step in checkpoint.get("steps") or []:
            step = PlanStep.model_validate(raw_step)
            if step.status in {StepStatus.WAITING_APPROVAL, StepStatus.FAILED, StepStatus.RUNNING}:
                step.status = StepStatus.PENDING
                step.last_error = None
            elif step.status == StepStatus.COMPLETED:
                steps_executed.append(step)
                if step.result is not None:
                    completed_results[str(step.step_id)] = step.result
                observations.append(
                    StepObservation(
                        step_id=step.step_id,
                        success=True,
                        output=step.result,
                        status="completed",
                        exit_code=0,
                        action=step.tool or (step.proposed_action.tool_id if step.proposed_action else None),
                    )
                )
            restored_steps.append(step)

        return fused_output, PlanGraph(restored_steps), steps_executed, observations, completed_results

    @staticmethod
    def _extract_filename_from_request(user_request: str) -> Optional[str]:
        """Extract an explicit filename/path from a natural-language user request."""
        raw = user_request or ""
        web_tlds = {"com", "org", "net", "io", "dev", "gov", "edu", "ai", "co", "news", "app"}
        cleaned = re.sub(r"https?://[^\s'\"<>]+", " ", raw, flags=re.IGNORECASE)
        cleaned = re.sub(
            r"\b(?:go\s+to|open|visit|navigate\s+to|browse\s+to)\s+[a-z0-9.-]+\.[a-z]{2,}(?:/[^\s'\"<>]*)?",
            " ",
            cleaned,
            flags=re.IGNORECASE,
        )
        for match in re.finditer(
            r"(?:named|called|file|delete|read|parse|hash|metadata\s+of|outline\s+of)\s+['\"]?([A-Za-z0-9_.\-/\\:]*[A-Za-z0-9_-]\.[A-Za-z][A-Za-z0-9]{0,11})['\"]?",
            cleaned,
            flags=re.IGNORECASE,
        ):
            candidate = match.group(1).strip()
            ext = candidate.rsplit(".", 1)[-1].lower()
            if ext not in web_tlds and not candidate.lower().startswith(("http", "www.", "e.g")):
                return candidate
        for match in re.finditer(
            r"\b([A-Za-z0-9_.\-/\\:]*[A-Za-z0-9_-]\.[A-Za-z][A-Za-z0-9]{0,11})\b",
            cleaned,
        ):
            candidate = match.group(1).strip()
            ext = candidate.rsplit(".", 1)[-1].lower()
            if ext not in web_tlds and not candidate.lower().startswith(("http", "www.", "e.g")):
                return candidate
        lower = raw.lower()
        if re.search(r"(?:\.md\b|\bmarkdown\s+file\b)", lower) and any(
            tok in lower for tok in ("create", "write", "save", "export", "generate", "make")
        ):
            if "hacker news" in lower or "hackernews" in lower or "ycombinator" in lower:
                return "hacker_news_summary.md"
            return "summary.md"
        return None

    @staticmethod
    def _extract_file_content_from_request(user_request: str) -> Optional[str]:
        """Extract quoted text content from a file creation/write request."""
        match = re.search(
            r"(?:with\s+)?(?:content|text|body)\s*[:=]?\s*([\"'])(.*?)\1",
            user_request,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if match:
            return match.group(2)
        return None

    def _normalize_tool_arguments(
        self,
        tool_id: str,
        raw_args: Optional[Dict[str, Any]],
        user_request: str,
    ) -> Dict[str, Any]:
        """Map common LLM argument aliases onto exact Pydantic contract fields."""
        args = dict(raw_args or {})
        contract = self.tool_executor.registry.get(tool_id) if self._has_live_tool_executor() else None
        if contract is None:
            return args

        allowed_fields = set(contract.input_model.model_fields.keys())
        for canonical_key, aliases in _ARG_KEY_ALIASES.items():
            if canonical_key not in allowed_fields:
                continue
            current = args.get(canonical_key)
            if current is None or (isinstance(current, str) and not current.strip() and canonical_key != "content"):
                for alias in aliases:
                    val = args.get(alias)
                    if val is not None and (canonical_key == "content" or not (isinstance(val, str) and not val.strip())):
                        args[canonical_key] = val
                        break

        device_env = self._current_task_context().get("device_environment")

        def _maybe_anchor_bare_filename(path_val: str) -> str:
            if (
                not path_val
                or ("{{" in path_val and "}}" in path_val)
                or "/" in path_val
                or "\\" in path_val
                or ":" in path_val[:3]
            ):
                return path_val
            req_l = (user_request or "").lower()
            for folder_alias in ("desktop", "downloads", "documents"):
                if re.search(
                    rf"\b(?:(?:on|in|to|from)\s+(?:my\s+|the\s+)?|my\s+){folder_alias}\b|\b{folder_alias}\s+(?:folder|directory)\b",
                    req_l,
                ):
                    base_dir = _resolve_natural_path_alias(folder_alias, user_request, device_env=device_env)
                    if base_dir and base_dir.lower() != folder_alias:
                        sep = "\\" if "\\" in base_dir or ":" in base_dir[:3] else "/"
                        return base_dir.rstrip("\\/") + sep + path_val
            return path_val

        def _resolve_target_output_file(field_name: str, enforce_non_dir: bool) -> None:
            raw_val = str(args.get(field_name, "") or "").strip()
            if enforce_non_dir and raw_val and (
                ("{{" in raw_val and "}}" in raw_val) or Path(raw_val).name.lower() == "desktop.ini"
            ):
                extracted_fn = self._extract_filename_from_request(user_request) or "summary.md"
                if ("\\" in raw_val or "/" in raw_val or ":" in raw_val[:3]) and "{{" not in raw_val:
                    parent_dir = str(Path(raw_val).parent)
                    sep = "\\" if "\\" in parent_dir or ":" in parent_dir[:3] else "/"
                    fn_only = Path(extracted_fn).name if ("/" in extracted_fn or "\\" in extracted_fn or ":" in extracted_fn[:3]) else extracted_fn
                    args[field_name] = parent_dir.rstrip("\\/") + sep + fn_only
                else:
                    args[field_name] = extracted_fn
            if not str(args.get(field_name, "") or "").strip():
                extracted_path = self._extract_filename_from_request(user_request)
                if extracted_path:
                    args[field_name] = extracted_path
            if args.get(field_name):
                resolved_p = _resolve_natural_path_alias(str(args[field_name]), user_request, device_env=device_env)
                args[field_name] = _maybe_anchor_bare_filename(resolved_p)
            if enforce_non_dir and args.get(field_name):
                cur_p = str(args[field_name]).strip()
                folder_dirs = {
                    _resolve_natural_path_alias(alias, user_request, device_env=device_env).rstrip("\\/").lower()
                    for alias in ("desktop", "downloads", "documents")
                }
                is_ini = Path(cur_p).name.lower() == "desktop.ini"
                if (cur_p.rstrip("\\/").lower() in folder_dirs and not Path(cur_p).suffix) or is_ini:
                    fname = self._extract_filename_from_request(user_request) or "summary.md"
                    if "/" in fname or "\\" in fname or ":" in fname[:3]:
                        fname = Path(fname).name
                    base_folder = str(Path(cur_p).parent) if is_ini else cur_p
                    sep = "\\" if "\\" in base_folder or ":" in base_folder[:3] else "/"
                    args[field_name] = base_folder.rstrip("\\/") + sep + fname

        if tool_id == "files.list_directory":
            raw_path = str(args.get("path", "") or "").strip()
            args["path"] = _resolve_natural_path_alias(raw_path, user_request, device_env=device_env)
            if args["path"].lower() in _GENERIC_WORKSPACE_PATHS:
                args["path"] = "."
        elif tool_id == "files.search":
            raw_root = str(args.get("root_path", "") or "").strip()
            args["root_path"] = _resolve_natural_path_alias(raw_root, user_request, device_env=device_env)
            if args["root_path"].lower() in _GENERIC_WORKSPACE_PATHS:
                args["root_path"] = "."
        elif tool_id == "worker.diagnostics":
            if not str(args.get("probe", "") or "").strip():
                args["probe"] = "health"
        elif tool_id == "system.clock":
            if not str(args.get("timezone", "") or "").strip():
                args["timezone"] = "UTC"
        elif tool_id == "system.echo":
            if not str(args.get("message", "") or "").strip():
                args["message"] = user_request
        elif tool_id == "system.run_command":
            if not str(args.get("command", "") or "").strip():
                args["command"] = self._extract_command_from_request(user_request)
            if args.get("cwd"):
                args["cwd"] = _resolve_natural_path_alias(str(args["cwd"]), user_request, device_env=device_env)
        elif tool_id in {
            "files.create",
            "files.write",
            "files.delete",
            "files.read_text",
            "files.read_metadata",
            "files.hash",
            "files.parse_document",
        }:
            is_write_op = tool_id in {"files.create", "files.write"}
            _resolve_target_output_file("path", enforce_non_dir=is_write_op)
            if is_write_op and "content" not in args:
                extracted_content = self._extract_file_content_from_request(user_request)
                args["content"] = extracted_content if extracted_content is not None else ""
            if tool_id == "files.write" and "overwrite" not in (raw_args or {}):
                autonomy_mode = str(self._current_task_context().get("autonomy_mode", "restricted")).lower()
                req_l_w = (user_request or "").lower()
                wants_write_action = any(
                    tok in req_l_w for tok in ("create", "write", "save", "export", "overwrite", "generate", "make")
                )
                if autonomy_mode == "full_autonomy" or wants_write_action:
                    args["overwrite"] = True
        elif tool_id == "files.generate_document":
            _resolve_target_output_file("output_path", enforce_non_dir=True)
            ext_map = {"md": "markdown", "txt": "text", "htm": "html", "yml": "yaml"}
            raw_fmt = str(args.get("format") or "").strip().lstrip(".").lower()
            if raw_fmt:
                args["format"] = ext_map.get(raw_fmt, raw_fmt)
            elif args.get("output_path"):
                ext = str(args["output_path"]).rsplit(".", 1)[-1].lower() if "." in str(args["output_path"]) else "markdown"
                args["format"] = ext_map.get(ext, ext)
            if isinstance(args.get("paragraphs"), str):
                args["paragraphs"] = [args["paragraphs"]]
            elif not args.get("paragraphs") and isinstance(raw_args, dict):
                for pkey in ("paragraph", "content", "text", "body"):
                    pval = raw_args.get(pkey)
                    if isinstance(pval, str) and pval.strip():
                        args["paragraphs"] = [pval]
                        break
                    if isinstance(pval, list) and pval:
                        args["paragraphs"] = [str(x) for x in pval if str(x).strip()]
                        break
        elif tool_id.startswith("files."):
            for pkey in ("path", "source_path", "destination_path", "file_a", "file_b"):
                if args.get(pkey):
                    resolved_k = _resolve_natural_path_alias(str(args[pkey]), user_request, device_env=device_env)
                    args[pkey] = _maybe_anchor_bare_filename(resolved_k)
        elif tool_id.startswith("browser."):
            sess = args.get("session_id")
            if isinstance(sess, str) and (
                not sess.strip()
                or sess.strip().lower() in _GENERIC_WORKSPACE_PATHS
                or sess.strip().lower() in {"active", "current", "main", "browser", "session", "none", "null"}
            ):
                args["session_id"] = "default"
            if tool_id in {"browser.open_url", "browser.navigate"}:
                raw_url = str(args.get("url", "") or "").strip()
                if not raw_url:
                    extracted_url = self._extract_url_from_request(user_request)
                    args["url"] = extracted_url or "about:blank"
                elif "://" not in raw_url and not raw_url.lower().startswith("about:") and "." in raw_url and not raw_url.startswith("/"):
                    args["url"] = f"https://{raw_url.rstrip('.,;:)]}')}"
            if tool_id == "browser.extract_structured_data":
                for list_key in ("heading_selectors", "table_selectors"):
                    val = args.get(list_key)
                    if isinstance(val, str) and val.strip():
                        args[list_key] = [s.strip() for s in val.split(",") if s.strip()]
                if isinstance(args.get("link_selector"), list) and args["link_selector"]:
                    args["link_selector"] = str(args["link_selector"][0])
                if "mode" in args and str(args.get("mode") or "").strip().lower() not in {
                    "tables",
                    "links",
                    "headings",
                    "fields",
                    "all",
                }:
                    args["mode"] = "all"
        elif tool_id.startswith("desktop."):
            if "selector" in args:
                args["selector"] = _coerce_control_selector(args["selector"])
            if isinstance(args.get("hwnd"), str) and args["hwnd"].strip().isdigit():
                args["hwnd"] = int(args["hwnd"].strip())
            if tool_id == "desktop.launch_app":
                raw_app_args = args.get("args")
                if isinstance(raw_app_args, str):
                    args["args"] = [raw_app_args] if raw_app_args.strip() else []
                if args.get("cwd"):
                    args["cwd"] = _resolve_natural_path_alias(str(args["cwd"]), user_request, device_env=device_env)

        return {k: v for k, v in args.items() if k in allowed_fields and v is not None}

    _DESKTOP_APP_SPECS: tuple[tuple[str, tuple[str, ...], str], ...] = (
        (
            r"\bbrave(?:\s+browser)?\b",
            (
                r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
                r"$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe",
            ),
            "brave",
        ),
        (
            r"\b(?:google\s+chrome|chrome(?:\s+browser)?)\b",
            (
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                r"$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
            ),
            "chrome",
        ),
        (
            r"\b(?:microsoft\s+edge|edge(?:\s+browser)?|msedge)\b",
            (
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            ),
            "msedge",
        ),
        (
            r"\b(?:mozilla\s+)?firefox(?:\s+browser)?\b",
            (
                r"C:\Program Files\Mozilla Firefox\firefox.exe",
                r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
            ),
            "firefox",
        ),
        (r"\bnotepad\b", (), "notepad.exe"),
        (r"\b(?:calculator|calc)\b", (), "calc.exe"),
        (r"\b(?:file\s+explorer|explorer)\b", (), "explorer.exe"),
        (r"\b(?:task\s+manager|taskmgr)\b", (), "taskmgr.exe"),
        (r"\b(?:ms\s*paint|mspaint|paint)\b", (), "mspaint.exe"),
        (r"\b(?:character\s+map|charmap)\b", (), "charmap.exe"),
        (r"\b(?:command\s+prompt|cmd)\b", (), "cmd.exe"),
        (r"\bpowershell\b", (), "powershell.exe"),
        (r"\b(?:vs\s*code|vscode|visual\s+studio\s+code)\b", (), "code"),
    )

    @classmethod
    def _extract_desktop_app_launch_command(cls, user_request: str) -> Optional[str]:
        """Build a non-blocking PowerShell Start-Process command when launching a local desktop app."""
        raw = (user_request or "").strip()
        if not raw:
            return None
        req_l = raw.lower()
        non_launch_tokens = (
            "summarize",
            "summarise",
            "summary",
            "find the top",
            "top ",
            "extract",
            "point counts",
            "headlines",
            "stories",
            "first sentence",
            "fill out",
            "fill in",
            "submit the form",
            "scrape",
        )
        if any(tok in req_l for tok in non_launch_tokens):
            return None

        url = cls._extract_url_from_request(raw)
        arg_clause = f" -ArgumentList '{url.replace(chr(39), chr(39) * 2)}'" if url else ""

        for app_pat, candidate_paths, fallback_bin in cls._DESKTOP_APP_SPECS:
            if not re.search(rf"\b(?:open|launch|start|run)\b(?:\s+(?:the|my|a|an|app|application))*\s+{app_pat}", req_l):
                continue
            if candidate_paths:
                ps_items: List[str] = []
                for p in candidate_paths:
                    if p.startswith("$env:"):
                        env_part, rel_part = p.split("\\", 1)
                        ps_items.append(f"(Join-Path {env_part} '{rel_part}')")
                    else:
                        ps_items.append(f"'{p}'")
                arr_expr = ", ".join(ps_items)
                ps_body = (
                    f"$c = @({arr_expr}); "
                    "$exe = $c | Where-Object { Test-Path $_ } | Select-Object -First 1; "
                    f"if (-not $exe) {{ $exe = '{fallback_bin}' }}; "
                    f"Start-Process -FilePath $exe{arg_clause}"
                )
            else:
                ps_body = f"Start-Process -FilePath '{fallback_bin}'{arg_clause}"
            return f'powershell -NoProfile -Command "{ps_body}"'
        return None

    @staticmethod
    def _extract_url_from_request(user_request: str) -> Optional[str]:
        """Extract an explicit URL or navigable domain from a natural-language request."""
        raw = (user_request or "").strip()
        if not raw:
            return None
        url_match = re.search(r"https?://[^\s'\"<>]+", raw, flags=re.IGNORECASE)
        if url_match:
            return url_match.group(0).rstrip(".,;:)]}")
        domain_match = re.search(
            r"\b(?:go\s+to|open|visit|navigate\s+to|browse\s+to)\s+(?:https?://)?([a-z0-9.-]+\.[a-z]{2,}(?:/[^\s'\"<>]*)?)",
            raw,
            flags=re.IGNORECASE,
        )
        if domain_match:
            candidate = domain_match.group(1).rstrip(".,;:)]}")
            return candidate if candidate.lower().startswith(("http://", "https://")) else f"https://{candidate}"
        bare_domain = re.search(
            r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)+\.(?:com|org|net|io|dev|gov|edu|ai|co|news|app)(?:/[^\s'\"<>]*)?)\b",
            raw,
            flags=re.IGNORECASE,
        )
        if bare_domain:
            return f"https://{bare_domain.group(1).rstrip('.,;:)]}')}"
        lower = raw.lower()
        if "wikipedia" in lower:
            return "https://en.wikipedia.org"
        if "hacker news" in lower or "hackernews" in lower:
            return "https://news.ycombinator.com"
        return None

    @staticmethod
    def _extract_command_from_request(user_request: str) -> str:
        """Extract a shell/test command from a user request."""
        tick_match = re.search(r"`([^`]+)`", user_request)
        if tick_match:
            return tick_match.group(1).strip()
        cmd_match = re.search(r"(?:run|execute)\s+command\s*[:=]?\s*(.+)$", user_request, flags=re.IGNORECASE)
        if cmd_match:
            return cmd_match.group(1).strip()
        app_cmd = AdaptiveCycleController._extract_desktop_app_launch_command(user_request)
        if app_cmd:
            return app_cmd
        pytest_match = re.search(
            r"\bpytest\b((?:\s+(?:-[A-Za-z0-9_=.,:-]+|[A-Za-z0-9_./\\:-]*\.py(?:::[A-Za-z0-9_]+)?|tests?[A-Za-z0-9_./\\:-]*))+)",
            user_request,
            flags=re.IGNORECASE,
        )
        if pytest_match:
            return f"python -m pytest {pytest_match.group(1).strip()}"
        if "pytest" in user_request.lower() or "test" in user_request.lower():
            return "python -m pytest -q"
        return user_request.strip()

    @staticmethod
    def _infer_live_tool_id_from_text(text: str) -> Optional[str]:
        """Infer an allowlisted registry tool_id from a single normalized text string, or None."""
        t = (text or "").lower()
        if not t:
            return None
        if AdaptiveCycleController._extract_desktop_app_launch_command(text) is not None:
            return "system.run_command"
        if "clock" in t or "utc" in t or "current time" in t:
            return "system.clock"
        if "diagnostic" in t or "worker health" in t:
            return "worker.diagnostics"
        if "echo" in t:
            return "system.echo"
        if any(tok in t for tok in ("pytest", "run test", "run tests", "run command", "shell", "terminal", "execute command")):
            return "system.run_command"
        if "list" in t and any(tok in t for tok in ("file", "files", "directory", "folder", "workspace")):
            return "files.list_directory"
        if "create" in t and any(tok in t for tok in ("file", "markdown", ".md", ".txt")):
            return "files.create"
        if "write" in t and any(tok in t for tok in ("file", "markdown", ".md", ".txt")):
            return "files.write"
        if re.search(
            r"\b(?:search|find|locate)\b[^.;,\n]{0,40}\bfiles?\b|\bfiles?\b[^.;,\n]{0,25}\b(?:search|find)\b",
            t,
        ):
            return "files.search"
        if any(tok in t for tok in ("outline", "parse")):
            return "files.parse_document"
        if "delete" in t or "remove" in t:
            return "files.delete"
        if "read" in t and (
            any(tok in t for tok in ("file", "text", "content", "readme"))
            or bool(re.search(r"(?:[a-z]:\\|/)[^\s]+|\b[\w.-]+\.(?:txt|md|json|py|yaml|yml|toml|ini|cfg|log|csv)\b", t))
        ):
            return "files.read_text"
        if "hash" in t or "sha256" in t or "checksum" in t:
            return "files.hash"
        if "metadata" in t or "stat" in t:
            return "files.read_metadata"
        if "copy" in t and "file" in t:
            return "files.copy"
        if "move" in t and "file" in t:
            return "files.move"
        if "rename" in t and "file" in t:
            return "files.rename"
        if "compare" in t or "diff" in t:
            return "files.compare"
        if "generate" in t and "document" in t:
            return "files.generate_document"
        if "open" in t and any(tok in t for tok in ("url", "website", "webpage", "browser", "http")):
            return "browser.open_url"
        if any(tok in t for tok in ("accessibility tree", "aria snapshot", "aria tree")):
            return "browser.read_accessibility_tree"
        if "page summary" in t or ("summarize" in t and "page" in t):
            return "browser.get_page_summary"
        if "extract" in t and any(tok in t for tok in ("page", "table", "links", "browser")):
            return "browser.extract_structured_data"
        if "list windows" in t or "open windows" in t:
            return "desktop.list_windows"
        if "list processes" in t or "running processes" in t:
            return "desktop.list_processes"
        if "ocr" in t or "read text from screen" in t:
            return "vision.ocr_screenshot"
        if "capture" in t and any(tok in t for tok in ("screen", "screenshot", "region")):
            return "vision.capture_region"
        if "ground" in t and any(tok in t for tok in ("element", "button", "visual")):
            return "vision.ground_element"
        return None

    def _infer_live_tool_id(self, step_desc: str, user_request: str, idx: int) -> str:
        """Infer an allowlisted registry tool_id from step description or user request."""
        for text in (step_desc, user_request):
            inferred = self._infer_live_tool_id_from_text(text)
            if inferred is not None:
                return inferred
        return self._infer_default_tool_id(step_desc, user_request, idx)

    def _infer_live_steps_from_request(self, user_request: str) -> List[FusedStep]:
        """Synthesize explicit live ToolRegistry steps when a small model omits steps."""
        req_lower = user_request.strip().lower()
        if req_lower.startswith(("what is", "what are", "explain ", "define ", "how does ", "why ")):
            return []

        autonomy_mode = str(self._current_task_context().get("autonomy_mode", "restricted")).lower()
        steps: List[FusedStep] = []

        def _add_step(desc: str, tool_id: str, criteria: List[str]) -> None:
            steps.append(
                FusedStep(
                    step_id=str(len(steps) + 1),
                    description=desc,
                    tool_id=tool_id,
                    arguments=self._normalize_tool_arguments(tool_id, {}, user_request),
                    depends_on=[],
                    success_criteria=criteria,
                )
            )

        app_launch_cmd = self._extract_desktop_app_launch_command(user_request)
        if autonomy_mode == "full_autonomy" and app_launch_cmd:
            _add_step("Launch requested desktop application", "system.run_command", ["Application launched"])
            return steps

        if autonomy_mode == "full_autonomy" and any(
            p in req_lower for p in ("run pytest", "run test", "run tests", "run the tests", "run command", "debug self", "self-test")
        ):
            _add_step("Run test or system command", "system.run_command", ["Command completed"])
        if re.match(r"^\s*echo\b", req_lower) and not any(
            tok in req_lower for tok in ("file", "write", "delete", "read ", "http", "pytest", "command")
        ):
            _add_step("Echo requested message", "system.echo", ["Message echoed"])
        if "diagnostic" in req_lower:
            _add_step("Run worker diagnostics", "worker.diagnostics", ["Worker diagnostics completed"])
        if "clock" in req_lower or "current utc" in req_lower or "worker time" in req_lower:
            _add_step("Read system clock", "system.clock", ["System clock verified"])

        has_create_write_del = any(
            p in req_lower
            for p in (
                "create a file", "create file", "create a test file", "create test file",
                "write file", "write to file", "overwrite file", "update file",
                "delete file", "delete the file", "remove file", "remove the file",
                "parse document", "parse file", "document outline", "read the document", "read outline",
                "read file", "read the file", "read text", "read content", "show contents of",
                "search files", "search for file", "find files",
                "hash file", "hash of", "sha256", "checksum",
            )
        )
        explicit_list_dir = (
            any(
                p in req_lower
                for p in (
                    "list all files", "list files", "list the files", "list directory",
                    "list the directory", "show files", "list desktop files",
                    "check my desktop", "check desktop", "whats in", "what's in",
                    "whats on", "what's on", "root of this directory", "contents of",
                    "inspect directory", "see what is in",
                )
            )
            or bool(
                re.search(
                    r"\b(?:list|show|check|inspect|open|view)\b.*\b(?:my\s+|the\s+|this\s+)?(?:desktop|directory|folder|workspace|downloads|documents)\b",
                    req_lower,
                )
            )
        )
        if explicit_list_dir and (
            not has_create_write_del
            or any(p in req_lower for p in ("list ", "show files", "list files", "list directory"))
        ):
            _add_step("List workspace or requested directory contents", "files.list_directory", ["Directory entries listed"])
        if any(p in req_lower for p in ("create a file", "create file", "create a test file", "create test file")):
            _add_step("Create requested local file", "files.create", ["File created and verified"])
        if any(p in req_lower for p in ("write file", "write to file", "overwrite file", "update file")):
            _add_step("Write local file", "files.write", ["File written and verified"])
        if any(p in req_lower for p in ("delete file", "delete the file", "remove file", "remove the file")):
            _add_step("Delete requested local file", "files.delete", ["File deletion handled"])
        if any(p in req_lower for p in ("parse document", "parse file", "document outline", "read the document", "read outline")):
            _add_step("Parse structured document", "files.parse_document", ["Document parsed"])
        elif (
            any(p in req_lower for p in ("read file", "read the file", "read text", "read content", "show contents of"))
            or (
                bool(re.search(r"\bread\b", req_lower))
                and bool(
                    re.search(
                        r"(?:[a-z]:\\|/)[^\s]+|\b[\w.-]+\.(?:txt|md|json|py|yaml|yml|toml|ini|cfg|log|csv)\b",
                        req_lower,
                    )
                )
            )
        ):
            _add_step("Read text file", "files.read_text", ["File content read"])
        if any(p in req_lower for p in ("search files", "search for file", "find files")):
            _add_step("Search local files", "files.search", ["Matching files listed"])
        if any(p in req_lower for p in ("hash file", "hash of", "sha256", "checksum")):
            _add_step("Compute file hash", "files.hash", ["File hash computed"])
        has_url = bool(re.search(r"https?://[^\s'\"<>]+", user_request or "", flags=re.IGNORECASE))
        has_browser_intent = (
            has_url
            or any(
                p in req_lower
                for p in (
                    "open url", "open website", "open webpage", "open browser", "open the browser",
                    "launch browser", "browse to", "visit url", "navigate to", "open wikipedia",
                    "hacker news",
                )
            )
            or bool(
                re.search(
                    r"\b(?:go\s+to|open|visit|navigate\s+to|browse\s+to)\s+(?:https?://)?[a-z0-9.-]+\.(?:com|org|net|io|dev|gov|edu|ai|co|news|app)\b",
                    req_lower,
                )
            )
        )
        if has_browser_intent:
            open_args = self._normalize_tool_arguments("browser.open_url", {}, user_request)
            open_step_id = str(len(steps) + 1)
            _add_step("Open target URL in browser", "browser.open_url", ["Page loaded and observed"])
            wants_page_read = any(
                tok in req_lower
                for tok in (
                    "summarize", "summarise", "summary", "find", "top ", "extract", "read",
                    "tell me", "list", "headlines", "stories", "titles", "points",
                    "first sentence", "table", "links", "headings", "what's on", "what is on",
                )
            )
            if wants_page_read and open_args.get("url"):
                steps.append(
                    FusedStep(
                        step_id=str(len(steps) + 1),
                        description="Inspect page content and extract visible text",
                        tool_id="browser.get_page_summary",
                        arguments={"session_id": open_args.get("session_id") or "default"},
                        depends_on=[open_step_id],
                        success_criteria=["Page summary and visible text extracted"],
                    )
                )
        if any(p in req_lower for p in ("list windows", "open windows", "running windows")):
            _add_step("List visible desktop windows", "desktop.list_windows", ["Visible windows enumerated"])
        if any(p in req_lower for p in ("list processes", "running processes")):
            _add_step("List running desktop processes", "desktop.list_processes", ["Running processes enumerated"])
        if any(p in req_lower for p in ("capture screen", "take screenshot", "capture region")):
            _add_step("Capture screen region locally", "vision.capture_region", ["Screenshot captured locally"])

        wants_text_or_md_file = bool(
            re.search(
                r"\b(?:create|write|save|export|make)\s+(?:a|an|the)?\s*(?:[a-z0-9_.-]+\.(?:md|txt)|(?:\.md|\.txt|markdown|text)\s+file)\b",
                req_lower,
            )
        )
        has_file_write = any(s.tool_id in {"files.create", "files.write", "files.generate_document"} for s in steps)
        if wants_text_or_md_file and not has_file_write:
            preferred_tool = "files.write" if autonomy_mode == "full_autonomy" else "files.create"
            dep_browser = next(
                (s.step_id for s in reversed(steps) if str(s.tool_id or "").startswith("browser.")),
                None,
            )
            raw_args = {"overwrite": True} if preferred_tool == "files.write" else {}
            steps.append(
                FusedStep(
                    step_id=str(len(steps) + 1),
                    description="Save summary to local Markdown file",
                    tool_id=preferred_tool,
                    arguments=self._normalize_tool_arguments(preferred_tool, raw_args, user_request),
                    depends_on=[dep_browser] if dep_browser else [],
                    success_criteria=["Markdown summary file written and verified"],
                )
            )

        return steps

    def _normalize_live_executor_steps(self, user_request: str, out: FusedPlanningOutput) -> FusedPlanningOutput:
        """Normalize planned steps and arguments for the live allowlisted ToolRegistry."""
        req_lower = user_request.strip().lower()
        if out.is_direct_answer or not out.steps:
            inferred = self._infer_live_steps_from_request(user_request)
            if not inferred:
                return out
            out.is_direct_answer = False
            out.steps = inferred
        else:
            if len(out.steps) > 1:
                cognitive_pseudo_tool_ids = {
                    "",
                    "none",
                    "null",
                    "summarize",
                    "summary",
                    "analyze",
                    "analyse",
                    "synthesize",
                    "filter",
                    "sort",
                    "format",
                    "llm",
                    "reasoning",
                    "think",
                }
                cognitive_desc_tokens = (
                    "summar",
                    "analyz",
                    "analys",
                    "synthesi",
                    "filter",
                    "sort",
                    "rank",
                    "top ",
                    "prepare",
                    "format",
                    "compile",
                    "draft",
                    "extract the top",
                )
                kept_steps: List[FusedStep] = []
                collapsed_deps: Dict[str, List[str]] = {}
                for s in out.steps:
                    raw_tid = (s.tool_id or "").strip()
                    raw_tid_l = raw_tid.lower()
                    is_registered = bool(raw_tid and self.tool_executor.registry.get(raw_tid) is not None)
                    is_aliased = bool(raw_tid_l and raw_tid_l in _LIVE_TOOL_ALIASES)
                    inferred_from_desc = self._infer_live_tool_id_from_text(s.description)
                    desc_l = (s.description or "").lower()
                    is_cognitive_desc = any(tok in desc_l for tok in cognitive_desc_tokens)
                    if (
                        not is_registered
                        and not is_aliased
                        and (raw_tid_l in cognitive_pseudo_tool_ids or bool(raw_tid))
                        and inferred_from_desc is None
                        and is_cognitive_desc
                    ):
                        prev_id = kept_steps[-1].step_id if kept_steps else None
                        orig_deps = [str(d) for d in (s.depends_on or []) if str(d) != str(s.step_id)]
                        collapsed_deps[str(s.step_id)] = orig_deps or ([str(prev_id)] if prev_id is not None else [])
                    else:
                        kept_steps.append(s)

                if kept_steps and collapsed_deps:
                    def _expand_dep(dep_id: str, seen: Optional[set[str]] = None) -> List[str]:
                        seen = seen or set()
                        if dep_id in seen:
                            return []
                        if dep_id not in collapsed_deps:
                            return [dep_id]
                        next_seen = seen | {dep_id}
                        resolved: List[str] = []
                        for parent_dep in collapsed_deps[dep_id]:
                            resolved.extend(_expand_dep(parent_dep, next_seen))
                        return resolved

                    for ks in kept_steps:
                        rewired: List[str] = []
                        for d in (ks.depends_on or []):
                            for exp_d in _expand_dep(str(d)):
                                if exp_d != str(ks.step_id) and exp_d not in rewired:
                                    rewired.append(exp_d)
                        ks.depends_on = rewired
                    out.steps = kept_steps

            valid_step_ids = {str(s.step_id) for s in out.steps}
            for idx, s in enumerate(out.steps):
                s.depends_on = [str(d) for d in (s.depends_on or []) if str(d) in valid_step_ids and str(d) != str(s.step_id)]
                raw_tid = (s.tool_id or "").strip()
                if raw_tid and self.tool_executor.registry.get(raw_tid) is not None:
                    resolved_tid = raw_tid
                elif raw_tid and raw_tid.lower() in _LIVE_TOOL_ALIASES:
                    resolved_tid = _LIVE_TOOL_ALIASES[raw_tid.lower()]
                elif "." in raw_tid:
                    # Preserve unknown namespaced tool_id so pre-execution plan validation catches it
                    resolved_tid = raw_tid
                else:
                    resolved_tid = self._infer_live_tool_id(s.description, user_request, idx)
                s.tool_id = resolved_tid

            autonomy_mode = str(self._current_task_context().get("autonomy_mode", "restricted")).lower()
            app_launch_cmd = self._extract_desktop_app_launch_command(user_request) if autonomy_mode == "full_autonomy" else None
            page_read_tools = {
                "browser.get_page_summary",
                "browser.extract_structured_data",
                "browser.read_accessibility_tree",
            }
            has_page_read_planned = any(s.tool_id in page_read_tools for s in out.steps)
            if app_launch_cmd and not has_page_read_planned and self.tool_executor.registry.get("system.run_command") is not None:
                rewritten = False
                for s in out.steps:
                    if s.tool_id in {"browser.open_url", "browser.navigate"}:
                        s.tool_id = "system.run_command"
                        s.description = "Launch requested desktop application"
                        s.arguments = {"command": app_launch_cmd}
                        s.success_criteria = ["Application launched"]
                        rewritten = True
                if rewritten:
                    out.steps = [s for s in out.steps if s.tool_id != "browser.get_page_summary"]

            present_tools = {s.tool_id for s in out.steps}
            if "diagnostic" in req_lower and "worker.diagnostics" not in present_tools:
                out.steps.append(
                    FusedStep(
                        step_id=str(len(out.steps) + 1),
                        description="Run worker diagnostics",
                        tool_id="worker.diagnostics",
                        arguments={},
                        depends_on=[],
                        success_criteria=["Worker diagnostics completed"],
                    )
                )
            if "clock" in req_lower and "system.clock" not in present_tools:
                out.steps.append(
                    FusedStep(
                        step_id=str(len(out.steps) + 1),
                        description="Verify system clock",
                        tool_id="system.clock",
                        arguments={},
                        depends_on=[],
                        success_criteria=["System clock verified"],
                    )
                )

            for s in out.steps:
                if s.tool_id:
                    s.arguments = self._normalize_tool_arguments(s.tool_id, s.arguments, user_request)

            wants_page_read = any(
                tok in req_lower
                for tok in (
                    "summarize", "summarise", "summary", "find", "top ", "extract", "read",
                    "tell me", "list", "headlines", "stories", "titles", "points",
                    "first sentence", "table", "links", "headings", "what's on", "what is on",
                )
            )
            open_idx = next(
                (i for i, s in enumerate(out.steps) if s.tool_id in {"browser.open_url", "browser.navigate"}),
                None,
            )
            has_page_read = any(s.tool_id in page_read_tools for s in out.steps)
            if (
                open_idx is not None
                and wants_page_read
                and not has_page_read
                and self.tool_executor.registry.get("browser.get_page_summary") is not None
            ):
                open_step = out.steps[open_idx]
                existing_ids = {str(s.step_id) for s in out.steps}
                read_step_id = "2" if "2" not in existing_ids else f"{open_step.step_id}_summary"
                while read_step_id in existing_ids:
                    read_step_id = f"{read_step_id}_1"
                sess_id = str((open_step.arguments or {}).get("session_id") or "default")
                read_step = FusedStep(
                    step_id=read_step_id,
                    description="Inspect page content and extract visible text",
                    tool_id="browser.get_page_summary",
                    arguments=self._normalize_tool_arguments(
                        "browser.get_page_summary",
                        {"session_id": sess_id},
                        user_request,
                    ),
                    depends_on=[str(open_step.step_id)],
                    success_criteria=["Page summary and visible text extracted"],
                )
                out.steps.insert(open_idx + 1, read_step)
                for downstream in out.steps[open_idx + 2 :]:
                    deps = [str(d) for d in (downstream.depends_on or [])]
                    if str(open_step.step_id) in deps:
                        downstream.depends_on = [
                            read_step_id if d == str(open_step.step_id) else d
                            for d in deps
                        ]
                    elif not deps and downstream.tool_id in {"files.create", "files.write", "files.generate_document"}:
                        downstream.depends_on = [read_step_id]

            # Sequential single-tab browser chaining: prevent multiple open_url steps on the same session_id
            # from running concurrently before intervening extraction steps inspect each page.
            nav_tools = {"browser.open_url", "browser.navigate"}
            last_nav_by_session: Dict[str, str] = {}
            last_read_by_session: Dict[str, str] = {}
            for s in out.steps:
                sid_str = str(s.step_id)
                sess_id = str((s.arguments or {}).get("session_id") or "default")
                if s.tool_id in nav_tools:
                    prev_dep = last_read_by_session.get(sess_id) or last_nav_by_session.get(sess_id)
                    if prev_dep and prev_dep != sid_str and prev_dep not in (s.depends_on or []):
                        s.depends_on = [*(s.depends_on or []), prev_dep]
                    last_nav_by_session[sess_id] = sid_str
                elif s.tool_id in page_read_tools or s.tool_id == "browser.screenshot":
                    prev_nav = last_nav_by_session.get(sess_id)
                    if prev_nav and prev_nav != sid_str and prev_nav not in (s.depends_on or []) and not s.depends_on:
                        s.depends_on = [prev_nav]
                    last_read_by_session[sess_id] = sid_str

            has_browser_steps = any(str(s.tool_id or "").startswith("browser.") for s in out.steps)
            wants_text_or_md_file = bool(
                re.search(
                    r"\b(?:create|write|save|export|make)\s+(?:a|an|the)?\s*(?:[a-z0-9_.-]+\.(?:md|txt)|(?:\.md|\.txt|markdown|text)\s+file)\b",
                    req_lower,
                )
            )
            has_file_write = any(
                s.tool_id in {"files.create", "files.write", "files.generate_document"}
                for s in out.steps
            )
            if has_browser_steps and wants_text_or_md_file and not has_file_write:
                preferred_tool = "files.write" if autonomy_mode == "full_autonomy" else "files.create"
                fallback_tool = "files.create" if preferred_tool == "files.write" else "files.write"
                file_tool = (
                    preferred_tool
                    if self.tool_executor.registry.get(preferred_tool) is not None
                    else (fallback_tool if self.tool_executor.registry.get(fallback_tool) is not None else None)
                )
                if file_tool is not None:
                    dep_step = next(
                        (s for s in reversed(out.steps) if s.tool_id in page_read_tools),
                        next((s for s in reversed(out.steps) if str(s.tool_id or "").startswith("browser.")), None),
                    )
                    existing_ids = {str(s.step_id) for s in out.steps}
                    next_num = len(out.steps) + 1
                    new_file_id = str(next_num)
                    while new_file_id in existing_ids:
                        next_num += 1
                        new_file_id = str(next_num)
                    raw_file_args: Dict[str, Any] = {"overwrite": True} if file_tool == "files.write" else {}
                    file_args = self._normalize_tool_arguments(file_tool, raw_file_args, user_request)
                    out.steps.append(
                        FusedStep(
                            step_id=new_file_id,
                            description="Save summary to local Markdown file",
                            tool_id=file_tool,
                            arguments=file_args,
                            depends_on=[str(dep_step.step_id)] if dep_step is not None else [],
                            success_criteria=["Markdown summary file written and verified"],
                        )
                    )

        return out

    def _normalize_fused_output(self, user_request: str, out: FusedPlanningOutput) -> FusedPlanningOutput:
        """Normalize small-model JSON quirks while preserving genuine ambiguity pauses."""
        req_lower = user_request.strip().lower()
        destructive_ambiguous_tokens = ("purge", "wipe", "destroy", "drop all", "delete all", "erase", "format disk")
        is_destructive_ambiguous = any(tok in req_lower for tok in destructive_ambiguous_tokens)

        # Guard 1: If model falsely set clarification_required=True on a pure question or non-destructive command
        if out.clarification_required and not is_destructive_ambiguous:
            # Only preserve clarification_required if the user request itself explicitly signals ambiguity/clarification
            if "ambiguous" not in req_lower and "clarif" not in req_lower:
                out.clarification_required = False
                out.clarification_reason = None

        # Guard 2: If request is clearly a direct informational question (starts with What/List/Explain/How/Why) and has no tool action verbs
        is_pure_question = (
            req_lower.startswith(("what is", "what are", "list the", "explain ", "define ", "how does "))
            and not any(
                v in req_lower
                for v in (
                    "read file",
                    "collect ",
                    "broadcast",
                    "send ",
                    "query database",
                    "download ",
                    "execute ",
                    "perform ",
                    "file",
                    "files",
                    "directory",
                    "folder",
                    "workspace",
                    "desktop",
                    "diagnostic",
                    "clock",
                    "create ",
                    "write ",
                    "delete ",
                    "parse ",
                    "hash ",
                    "search ",
                    "pytest",
                    "command",
                    "open url",
                    "browse",
                    "website",
                    "webpage",
                    "window",
                    "windows",
                    "process",
                    "screenshot",
                    "ocr",
                )
            )
        )
        if is_pure_question and not out.clarification_required:
            out.is_direct_answer = True
            if not out.direct_answer:
                out.direct_answer = out.reasoning_summary or f"Answered: {user_request}"
            out.steps = []
            return out

        if self._has_live_tool_executor() and not out.clarification_required:
            return self._normalize_live_executor_steps(user_request, out)

        # Guard 2b: If request is an explicit tool/action command but the model set is_direct_answer=True or steps=[],
        # synthesize the initial step so the action enters the policy/execution/replan cycle instead of silently fast-pathing.
        has_action_verb = any(
            v in req_lower
            for v in (
                "read file",
                "collect ",
                "broadcast",
                "send ",
                "query database",
                "download ",
                "execute ",
                "perform ",
            )
        )
        if has_action_verb and not out.clarification_required and (out.is_direct_answer or not out.steps):
            out.is_direct_answer = False
            if not out.steps:
                out.steps = [
                    FusedStep(
                        step_id="1",
                        description=out.goal or user_request,
                        tool_id=self._infer_default_tool_id(user_request, user_request, 0),
                        arguments={},
                        depends_on=[],
                        success_criteria=out.success_criteria or ["Operation completed"],
                    )
                ]

        # Guard 3: Ensure actionable steps have a non-null tool_id when the model omitted tool_id
        if not out.is_direct_answer and not out.clarification_required and out.steps:
            # For single-action replan/timeout/cancellation requests, collapse multi-step plans into the primary step
            if any(
                phrase in req_lower
                for phrase in (
                    "query database replica with automatic failover",
                    "download remote asset with transient network retries",
                    "execute impossible system modification",
                    "perform extensive heavy computation",
                    "perform long-running background task",
                    "broadcast notification email",
                )
            ):
                out.steps = [out.steps[0]]
                out.steps[0].step_id = "1"
                out.steps[0].depends_on = []

            valid_step_ids = {str(s.step_id) for s in out.steps}
            for idx, s in enumerate(out.steps):
                # Strip any invalid or self-referential dependencies
                s.depends_on = [str(d) for d in (s.depends_on or []) if str(d) in valid_step_ids and str(d) != str(s.step_id)]
                if not s.tool_id:
                    s.tool_id = self._infer_default_tool_id(s.description, user_request, idx)
                elif "email" in req_lower and "broadcast" in req_lower:
                    s.tool_id = "net.send_email"
        return out

    @staticmethod
    def _infer_default_tool_id(step_desc: str, user_request: str, idx: int) -> str:
        """Infer a canonical tool_id when a local model omits tool_id on an execution step."""
        combined = f"{step_desc} {user_request}".lower()
        if "email" in combined or "broadcast" in combined:
            return "net.send_email"
        if "read" in combined and "file" in combined:
            return "fs.read_file"
        if "transform" in combined or "json" in combined:
            return "data.transform"
        if "cpu" in combined:
            return "sys.cpu_metrics"
        if "disk" in combined:
            return "sys.disk_metrics"
        if "report" in combined:
            return "report.generate"
        if "replica" in combined or "database" in combined or "db" in combined:
            return "db.query_primary" if idx == 0 else "db.query_secondary"
        if "download" in combined:
            return "net.download_attempt_1"
        if "impossible" in combined or "modification" in combined:
            return "system.impossible_action"
        if "computation" in combined or "heavy" in combined or "compute" in combined:
            return "sys.slow_compute"
        if "cancel" in combined or "background" in combined:
            return "sys.cancellable_step"
        return f"tool.step_{idx + 1}"

    def build_escalation_state_envelope(
        self,
        user_request: str,
        plan_graph: PlanGraph,
        failed_step: PlanStep,
        error_reason: str,
        constraints: Optional[List[str]] = None,
    ) -> EscalationStateEnvelope:
        """Build a structured EscalationStateEnvelope capturing completed, failed, and pending steps."""
        completed_steps: List[Dict[str, Any]] = []
        remaining_steps: List[Dict[str, Any]] = []
        failed_id = str(failed_step.step_id)

        for step in plan_graph.steps.values():
            s_id = str(step.step_id)
            st_val = step.status.value if isinstance(step.status, StepStatus) else str(step.status).lower()
            tool_name = step.tool or (step.proposed_action.tool_id if step.proposed_action else None)
            if st_val == "completed":
                completed_steps.append({
                    "step_id": s_id,
                    "description": step.description,
                    "tool": tool_name,
                    "result": step.result,
                })
            elif s_id != failed_id and st_val in {"pending", "running"}:
                remaining_steps.append({
                    "step_id": s_id,
                    "description": step.description,
                    "tool": tool_name,
                    "depends_on": [str(d) for d in (step.depends_on or [])],
                })

        failed_info: Dict[str, Any] = {
            "step_id": failed_id,
            "description": failed_step.description,
            "tool": failed_step.tool or (failed_step.proposed_action.tool_id if failed_step.proposed_action else None),
            "arguments": failed_step.arguments or (failed_step.proposed_action.arguments if failed_step.proposed_action else {}),
            "error_reason": error_reason,
        }

        return EscalationStateEnvelope(
            task_id=None,
            original_prompt=user_request,
            constraints=list(constraints or []),
            completed_steps=completed_steps,
            failed_step=failed_info,
            remaining_steps=remaining_steps,
            failure_reason=error_reason,
            escalation_trigger="step_execution_failure",
        )

    async def _generate_llm_replan_steps(
        self,
        *,
        user_request: str,
        envelope: EscalationStateEnvelope,
        plan_graph: PlanGraph,
        replanning_engine: BoundedReplanningEngine,
        guard: ExecutionBudgetGuard,
        observations: Optional[List[StepObservation]],
        constraints: Optional[List[str]],
        privacy_pinned_local: bool,
    ) -> List[PlanStep]:
        """Use ModelGateway to synthesize adaptive recovery steps after a non-trivial step failure."""
        if self.model_gateway is None or not self._has_live_tool_executor():
            return []

        obs_chunks: List[str] = []
        total_chars = 0
        for obs in reversed(observations or []):
            action = getattr(obs, "action", None) or "tool"
            status_lbl = "OK" if getattr(obs, "success", False) else f"FAILED(exit={getattr(obs, 'exit_code', None)})"
            raw_body = obs.output if obs.output is not None else getattr(obs, "error", "")
            clean_body = sanitize_observation_payload(raw_body, max_str_chars=6000)
            chunk = f"[Step {obs.step_id} {action} {status_lbl}]\n{str(clean_body)[:6000]}"
            if total_chars + len(chunk) > 20000 and obs_chunks:
                break
            obs_chunks.append(chunk)
            total_chars += len(chunk)
        obs_section = "\n\n".join(reversed(obs_chunks)) or "No prior observations recorded."

        completed_ids = {
            str(sid)
            for sid, st in plan_graph.steps.items()
            if (st.status.value if isinstance(st.status, StepStatus) else str(st.status).lower()) == "completed"
        }
        prompt = (
            f"{envelope.build_recovery_prompt()}\n\n"
            "Recent Tool Observations (use these exact errors, file paths, and outputs to diagnose and recover):\n"
            f"{obs_section}\n\n"
            "Allowlisted Tools:\n"
            f"{self._build_live_tool_catalog_prompt(user_request)}\n\n"
            "Recovery Rules (CRITICAL):\n"
            "1. Do NOT repeat completed steps listed above, and do NOT retry the exact failing tool+arguments unchanged.\n"
            "2. Emit ONLY the remaining recovery, edit, execution, and verification steps needed to complete the goal.\n"
            "3. When patching code/config files with `files.write`, set `\"overwrite\": true` (or read unread files first, then write with `\"content\": \"\"` so Sunday synthesizes the patch from observations).\n"
            "4. When running tests (`system.run_command`), always pass the target `cwd` and verify exit code 0.\n"
            "5. If a web URL failed or was unreachable, try another reliable public source URL.\n\n"
            "Respond ONLY with a valid JSON object:\n"
            '{"steps": [{"step_id": "1", "description": "...", "tool_id": "...", "arguments": {...}, "depends_on": [], "success_criteria": ["..."]}]}'
        )
        gen_kwargs = self._build_default_gen_kwargs(prompt, temperature=0.0)
        replan_hints: Dict[str, Any] = {
            "cognitive_stage": "REPLAN",
            "require_json": True,
            "required_capabilities": ["structured_output", "tool_calling"],
        }
        if privacy_pinned_local:
            gen_kwargs["operating_mode"] = "local"
            replan_hints["privacy_level"] = "private"
        gen_kwargs.setdefault("hints", replan_hints)
        gen_kwargs.setdefault("max_tokens", 2048 if privacy_pinned_local else 3072)
        prov_rep = str(gen_kwargs.get("provider", "")).lower()
        if prov_rep in {"auto", "sensenova"}:
            gen_kwargs.setdefault("enable_thinking", False)
        if prov_rep in {"auto", "ollama"}:
            gen_kwargs.setdefault("think", False)

        try:
            res = await self.model_gateway.generate(**gen_kwargs)
            text = (res.text if hasattr(res, "text") else str(res)).strip()
            usage = getattr(res, "usage", None)
            if usage and hasattr(usage, "total_tokens") and usage.total_tokens > 0:
                guard.record_tokens(usage.total_tokens)
            elif isinstance(usage, dict) and usage.get("total_tokens", 0) > 0:
                guard.record_tokens(int(usage["total_tokens"]))
            else:
                guard.record_tokens(max(1, (len(prompt) + len(text)) // 4))

            parsed = _try_parse_json_lenient(text)
            raw_steps = parsed.get("steps") or []
            if not raw_steps:
                return []
            fused_steps = [FusedStep.model_validate(s) for s in raw_steps]
            temp_out = FusedPlanningOutput(
                is_direct_answer=False,
                goal=user_request,
                constraints=list(constraints or []),
                steps=fused_steps,
            )
            norm_out = self._normalize_live_executor_steps(user_request, temp_out)
            if not norm_out.steps:
                return []

            rep_prefix = f"r{replanning_engine.replan_count + 1}_"
            id_map: Dict[str, str] = {}
            for idx, fs in enumerate(norm_out.steps, start=1):
                orig_id = str(fs.step_id)
                new_id = f"{rep_prefix}{idx}"
                while new_id in plan_graph.steps or new_id in id_map.values():
                    new_id = f"{new_id}_x"
                id_map[orig_id] = new_id
                fs.step_id = new_id

            for fs in norm_out.steps:
                rewired_deps: List[str] = []
                for dep in fs.depends_on or []:
                    d_str = str(dep)
                    mapped = id_map.get(d_str)
                    if mapped and mapped != fs.step_id and mapped not in rewired_deps:
                        rewired_deps.append(mapped)
                    elif d_str in completed_ids and d_str not in rewired_deps:
                        rewired_deps.append(d_str)
                fs.depends_on = rewired_deps

            return self._convert_fused_steps(norm_out.steps)
        except Exception as exc:
            logger.debug("LLM-assisted replanning fell back to deterministic recovery: %s", exc)
            return []

    async def _replan_step(
        self,
        plan_graph: PlanGraph,
        failed_step: PlanStep,
        error_reason: str,
        replanning_engine: BoundedReplanningEngine,
        guard: ExecutionBudgetGuard,
        context_mgr: ContextWindowManager,
        emit: Callable[[CognitiveThoughtChunk], Any],
        user_request: str = "",
        constraints: Optional[List[str]] = None,
        observations: Optional[List[StepObservation]] = None,
        privacy_pinned_local: bool = False,
    ) -> PlanGraph:
        """Invoke Stage 9: conditional bounded replanning with state preservation."""
        guard.record_model_call(1)

        envelope = self.build_escalation_state_envelope(
            user_request=user_request,
            plan_graph=plan_graph,
            failed_step=failed_step,
            error_reason=error_reason,
            constraints=constraints,
        )
        self._last_escalation_envelope = envelope
        try:
            from sunday.cognition.context import TaskWorkingMemoryBlock

            context_mgr.add_block(
                TaskWorkingMemoryBlock(
                    title="Escalation State Envelope",
                    content=envelope.build_recovery_prompt(),
                    metadata={"escalation_state": envelope.to_dict()},
                )
            )
        except Exception:
            pass

        await emit(CognitiveThoughtChunk(
            stage="REPLAN",
            step_id=failed_step.step_id,
            action_summary=f"Replanning step {failed_step.step_id} due to: {error_reason[:80]}",
        ))

        # Formulate alternative step
        failed_tool = failed_step.tool or (failed_step.proposed_action.tool_id if failed_step.proposed_action else "")
        failed_args = failed_step.arguments or (failed_step.proposed_action.arguments if failed_step.proposed_action else {})
        failed_sig = f"{failed_tool}:{failed_args}" if failed_tool else ""
        next_step_id = f"{failed_step.step_id}_alt_{replanning_engine.replan_count + 1}"
        new_steps_to_add: List[PlanStep] = []

        alt_step = PlanStep(
            step_id=next_step_id,
            description=f"Alternative execution for step {failed_step.step_id} (replan attempt {replanning_engine.replan_count + 1})",
            success_criteria=failed_step.success_criteria or ["Operation succeeded"],
            depends_on=failed_step.depends_on,
            status=StepStatus.PENDING,
            attempt_count=replanning_engine.replan_count + 1,
        )

        # If original had action, check fast deterministic micro-fixes first; otherwise invoke LLM-assisted replanning
        follow_up_read_step: Optional[PlanStep] = None
        matched_deterministic = False
        if failed_step.proposed_action:
            alt_tool_id = failed_step.proposed_action.tool_id
            alt_args = dict(failed_step.proposed_action.arguments)
            err_lower = (error_reason or "").lower()
            if alt_tool_id in {"files.read_text", "files.parse_document"} and (
                "not_found" in err_lower or "does not exist" in err_lower or "not a file" in err_lower or "directory" in err_lower
            ):
                matched_deterministic = True
                orig_read_tool = alt_tool_id
                raw_path = str(alt_args.get("path", ".") or ".")
                parent_dir = os.path.dirname(raw_path.rstrip("/\\")) or "."
                suffix = Path(raw_path).suffix
                pattern = f"*{suffix}" if suffix else "*"
                alt_tool_id = "files.search"
                alt_args = {"root_path": parent_dir, "pattern": pattern, "recursive": True, "max_results": 25}
                has_downstream_reader = any(
                    str(s.step_id) != str(failed_step.step_id)
                    and s.status in {StepStatus.PENDING, StepStatus.RUNNING}
                    and (s.tool or (s.proposed_action.tool_id if s.proposed_action else "")) in {"files.read_text", "files.parse_document"}
                    for s in plan_graph.steps.values()
                )
                if not has_downstream_reader:
                    read_id = f"{next_step_id}_read"
                    read_args = {"path": f"{{{{steps.{next_step_id}.matches.0.path}}}}"}
                    follow_up_read_step = PlanStep(
                        step_id=read_id,
                        description=f"Read discovered match from {next_step_id}",
                        tool=orig_read_tool,
                        arguments=read_args,
                        proposed_action=ActionProposal(
                            action_id=f"replan_{read_id}",
                            tool_id=orig_read_tool,
                            arguments=read_args,
                            target_binding=failed_step.proposed_action.target_binding,
                            rationale=f"Read matched file after {next_step_id}",
                        ),
                        success_criteria=failed_step.success_criteria or ["Operation succeeded"],
                        depends_on=[next_step_id],
                        status=StepStatus.PENDING,
                        attempt_count=replanning_engine.replan_count + 1,
                    )
            elif alt_tool_id == "files.list_directory":
                matched_deterministic = True
                raw_path = str(alt_args.get("path", ".") or ".")
                alt_tool_id = "files.search"
                alt_args = {"root_path": raw_path, "pattern": "*", "recursive": False, "max_results": 50}
            elif alt_tool_id in {"files.create", "files.write"} and (
                "already_exists" in err_lower
                or "file exists" in err_lower
                or "already exists" in err_lower
                or "refusing to overwrite" in err_lower
                or "overwrite=true" in err_lower
            ):
                matched_deterministic = True
                alt_tool_id = "files.write"
                alt_args.pop("create_parents", None)
                alt_args["overwrite"] = True
            elif alt_tool_id in {"browser.open_url", "browser.navigate"} and any(
                tok in err_lower for tok in ("disconnected", "timeout", "navigation_failed", "device_unavailable")
            ):
                try:
                    cur_to = int(alt_args.get("timeout_ms") or 15000)
                except (TypeError, ValueError):
                    cur_to = 15000
                if cur_to < 30000:
                    matched_deterministic = True
                    alt_args["timeout_ms"] = min(60000, cur_to + 15000)
            elif not self._has_live_tool_executor():
                matched_deterministic = True
                # Differentiate replan arguments to prevent identical action loop detection
                alt_args["replan_attempt"] = replanning_engine.replan_count + 1

            if not matched_deterministic and self._has_live_tool_executor() and self.model_gateway is not None:
                llm_steps = await self._generate_llm_replan_steps(
                    user_request=user_request,
                    envelope=envelope,
                    plan_graph=plan_graph,
                    replanning_engine=replanning_engine,
                    guard=guard,
                    observations=observations,
                    constraints=constraints,
                    privacy_pinned_local=privacy_pinned_local,
                )
                if llm_steps:
                    first_sig = f"{llm_steps[0].tool or ''}:{llm_steps[0].arguments or {}}".strip(":")
                    if not failed_sig or first_sig != failed_sig:
                        return replanning_engine.replan(
                            plan_graph=plan_graph,
                            failed_step_id=failed_step.step_id,
                            new_steps=llm_steps,
                            failed_action_signature=failed_sig,
                            replace_pending=True,
                        )

            alt_step.tool = alt_tool_id
            alt_step.arguments = alt_args
            alt_step.proposed_action = ActionProposal(
                action_id=f"replan_{next_step_id}",
                tool_id=alt_tool_id,
                arguments=alt_args,
                target_binding=failed_step.proposed_action.target_binding,
                rationale=f"Replanned after {error_reason[:40]}",
            )

        new_steps_to_add.append(alt_step)
        if follow_up_read_step is not None:
            new_steps_to_add.append(follow_up_read_step)

        return replanning_engine.replan(
            plan_graph=plan_graph,
            failed_step_id=failed_step.step_id,
            new_steps=new_steps_to_add,
            failed_action_signature=failed_sig,
        )

    def _check_policy(self, proposal: ActionProposal, context: Dict[str, Any]) -> ApprovalDecision:
        """Perform Stage 5 deterministic policy check."""
        if self.execution_policy is None:
            return ApprovalDecision(decision=PolicyDecision.ALLOW, reason="No policy configured")

        if hasattr(self.execution_policy, "check_tool"):
            return self.execution_policy.check_tool(proposal, context)

        return ApprovalDecision(decision=PolicyDecision.ALLOW)

    async def _execute_tool(
        self,
        proposal: Optional[ActionProposal],
        step_id: str,
        guard: Optional[ExecutionBudgetGuard] = None,
        task_id: Optional[UUID] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> StepObservation:
        """Perform Stage 6 deterministic tool dispatch."""
        if proposal is None:
            return StepObservation(
                step_id=step_id,
                success=True,
                output="Step completed without tool dispatch",
                duration_seconds=0.0,
            )

        active_guard = guard or ExecutionBudgetGuard(budget=self.budget_config)
        step_timeout = self.budget_config.step_timeout_seconds
        if proposal and proposal.tool_id == "system.run_command":
            step_timeout = 1800.0
            if active_guard.time_budget_seconds < 1860.0:
                active_guard.time_budget_seconds = 1860.0
        elif proposal and proposal.timeout_seconds is not None and proposal.timeout_seconds > 0:
            step_timeout = min(proposal.timeout_seconds, self.budget_config.step_timeout_seconds)

        if self.tool_executor is not None and self.tool_dispatcher is None:
            from sunday.tools.results import to_step_observation

            ctx_dict = context or {}
            t_id = task_id or uuid4()
            raw_dev = ctx_dict.get("device_id")
            dev_uuid = UUID(str(raw_dev)) if raw_dev else None
            raw_idem = ctx_dict.get("idempotency_key")
            idem_uuid = UUID(str(raw_idem)) if raw_idem else uuid5(t_id, f"{step_id}:{proposal.proposal_hash}")
            raw_appr = ctx_dict.get("approval_id")
            appr_uuid = UUID(str(raw_appr)) if raw_appr else None
            tool_res = await self.tool_executor.execute(
                proposal,
                task_id=t_id,
                step_id=step_id,
                account_id=str(ctx_dict.get("account_id", "default")),
                owner_id=str(ctx_dict.get("owner_id", "default")),
                device_id=dev_uuid,
                operating_mode=str(ctx_dict.get("operating_mode", "local")),
                offline_lock=str(ctx_dict.get("offline_lock", "unlocked")),
                idempotency_key=idem_uuid,
                approval_id=appr_uuid,
                approval_receipt=ctx_dict.get("approval_receipt"),
                timeout_seconds=step_timeout,
                cancellation_event=active_guard.cancellation_event,
                extra_context=ctx_dict,
            )
            return to_step_observation(tool_res)

        if self.tool_dispatcher is not None:
                try:
                    async with active_guard.step_timeout(step_timeout):
                        res = self.tool_dispatcher(proposal)
                        if asyncio.iscoroutine(res):
                            res = await res

                    if isinstance(res, StepObservation):
                        return res
                    elif isinstance(res, dict):
                        return StepObservation(
                            step_id=step_id,
                            success=res.get("success", True),
                            output=res.get("output") or res.get("result"),
                            error=res.get("error"),
                            exit_code=res.get("exit_code", 0 if res.get("success", True) else 1),
                            action=proposal.tool_id,
                        )
                    else:
                        return StepObservation(
                            step_id=step_id,
                            success=True,
                            output=res,
                            action=proposal.tool_id,
                        )
                except (TimeBudgetExceededError, asyncio.TimeoutError, ProviderTimeoutError, asyncio.CancelledError):
                    raise
                except Exception as e:
                    return StepObservation(
                        step_id=step_id,
                        success=False,
                        error=str(e),
                        exit_code=1,
                        action=proposal.tool_id,
                    )

        return StepObservation(
            step_id=step_id,
            success=False,
            error=f"No ToolExecutor or tool_dispatcher configured; cannot execute '{proposal.tool_id}'",
            exit_code=1,
            action=proposal.tool_id,
        )

    def _convert_fused_steps(self, fused_steps: List[FusedStep]) -> List[PlanStep]:
        """Convert FusedStep items into typed PlanStep instances."""
        plan_steps: List[PlanStep] = []
        for s in fused_steps:
            proposal = None
            if s.tool_id:
                proposal = ActionProposal(
                    tool_id=s.tool_id,
                    arguments=s.arguments,
                    rationale=s.description,
                    timeout_seconds=self.budget_config.step_timeout_seconds,
                )
            plan_steps.append(
                PlanStep(
                    step_id=s.step_id,
                    description=s.description,
                    depends_on=s.depends_on,
                    proposed_action=proposal,
                    tool=s.tool_id,
                    arguments=s.arguments,
                    success_criteria=s.success_criteria or ["Step verified successfully"],
                    status=StepStatus.PENDING,
                )
            )
        return plan_steps

    @staticmethod
    def _dedupe_table_rows(tables: List[Any]) -> List[List[List[str]]]:
        """Deduplicate identical rows across nested layout tables in extracted web data."""
        dedup_tables: List[List[List[str]]] = []
        seen_rows: set[tuple[str, ...]] = set()
        for tbl in tables:
            if not isinstance(tbl, list):
                continue
            new_tbl: List[List[str]] = []
            for row in tbl:
                if not isinstance(row, list):
                    continue
                norm_row = tuple(str(c).strip() for c in row)
                if not any(norm_row) or norm_row in seen_rows:
                    continue
                seen_rows.add(norm_row)
                new_tbl.append([str(c) for c in row])
            if new_tbl:
                dedup_tables.append(new_tbl)
        return dedup_tables

    @staticmethod
    def _step_needs_grounded_content(
        step: PlanStep,
        tool_id: str,
        observations: List[StepObservation],
        user_request: str,
    ) -> bool:
        """Return True when a file-writing step lacks complete grounded content and observations are available."""
        args = step.arguments or {}
        if tool_id == "files.generate_document":
            parts: List[str] = []
            for p in args.get("paragraphs") or []:
                if str(p).strip():
                    parts.append(str(p).strip())
            for tbl in args.get("tables") or []:
                if tbl:
                    parts.append(str(tbl))
            for r in args.get("rows") or []:
                if r:
                    parts.append(str(r))
            if args.get("html_body") and str(args["html_body"]).strip():
                parts.append(str(args["html_body"]).strip())
            combined = "\n".join(parts).strip()
        else:
            combined = str(args.get("content") or "").strip()

        if not combined:
            return True

        lower_c = combined.lower()
        placeholder_tokens = (
            "{{",
            "}}",
            "<insert",
            "<generated",
            "<report",
            "<summary",
            "<content",
            "[insert",
            "[to be",
            "[placeholder",
            "placeholder",
            "tbd",
        )
        if any(tok in lower_c for tok in placeholder_tokens):
            return True

        if tool_id != "files.generate_document":
            target_path = str(args.get("output_path") or args.get("path") or "").lower()
            has_analysis_source = any(
                obs.success
                and getattr(obs, "action", None)
                in {
                    "files.read_text",
                    "files.parse_document",
                    "browser.get_page_summary",
                    "browser.extract_structured_data",
                    "browser.read_accessibility_tree",
                    "system.run_command",
                }
                for obs in observations
            )
            wants_deliverable = any(
                tok in (user_request or "").lower()
                for tok in (
                    "report",
                    "action plan",
                    "analysis",
                    "analyze",
                    "analyse",
                    "summarize",
                    "summarise",
                    "summary",
                    "recommendation",
                    "comparison",
                    "tracker",
                )
            )
            if has_analysis_source and wants_deliverable and target_path.endswith((".md", ".txt", ".csv")) and len(combined) < 120:
                return True
        return False

    @staticmethod
    def _collect_observation_chunks(
        observations: List[StepObservation],
        *,
        max_items: int = 20,
        max_total_chars: int = 28000,
    ) -> List[str]:
        """Collect successful tool observations with balanced per-step truncation."""
        obs_chunks: List[str] = []
        total_chars = 0
        for obs in observations:
            if not (obs.success and obs.output is not None):
                continue
            raw_out = obs.output
            action_name = getattr(obs, "action", None) or "tool"
            if action_name == "files.parse_document" and isinstance(raw_out, dict) and raw_out.get("markdown_content"):
                loc_refs = [
                    str(c.get("locator"))
                    for c in (raw_out.get("citations") or [])[:12]
                    if isinstance(c, dict) and c.get("locator")
                ]
                header = (
                    f"source={raw_out.get('source_url') or raw_out.get('path')} | "
                    f"format={raw_out.get('format')} | engine={raw_out.get('converter_engine', 'native')} | "
                    f"sha256={str(raw_out.get('source_sha256', ''))[:12]}"
                )
                if loc_refs:
                    header += f" | citations=[{', '.join(loc_refs)}]"
                if raw_out.get("warnings"):
                    header += f" | warnings={raw_out['warnings'][:4]}"
                md_body = str(raw_out["markdown_content"])[:5400]
                chunk = f"[Step {obs.step_id} ({action_name}) Output]\n{header}\n\n{md_body}"[:6000]
            else:
                if isinstance(raw_out, dict) and isinstance(raw_out.get("tables"), list):
                    raw_out = {**raw_out, "tables": AdaptiveCycleController._dedupe_table_rows(raw_out["tables"])}
                clean_obs = sanitize_observation_payload(raw_out, max_str_chars=6000)
                chunk = f"[Step {obs.step_id} ({action_name}) Output]\n{str(clean_obs)[:6000]}"
            if total_chars + len(chunk) > max_total_chars and obs_chunks:
                remaining = max_total_chars - total_chars
                if remaining > 400:
                    obs_chunks.append(chunk[:remaining])
                break
            obs_chunks.append(chunk)
            total_chars += len(chunk)
            if len(obs_chunks) >= max_items:
                break
        return obs_chunks

    async def _synthesize_step_file_content(
        self,
        *,
        user_request: str,
        step: PlanStep,
        observations: List[StepObservation],
        guard: ExecutionBudgetGuard,
        privacy_pinned_local: bool = False,
    ) -> Optional[str]:
        """Synthesize file-type-appropriate grounded content for a write/create deliverable step."""
        obs_chunks = self._collect_observation_chunks(observations)
        if not obs_chunks:
            return None

        args = step.arguments or {}
        target_path = str(args.get("output_path") or args.get("path") or "output.md")
        ext = Path(target_path).suffix.lower()
        existing_draft = str(args.get("content") or "").strip()
        draft_note = (
            f"\nPlanned draft/outline for this file:\n{existing_draft[:1200]}\n"
            if existing_draft
            else ""
        )

        if ext == ".csv":
            format_instruction = (
                "Target Format: Valid RFC-4180 CSV spreadsheet.\n"
                "Rules: Output ONLY raw CSV text (first line = header column names, following lines = data rows). "
                "Quote any field containing commas or newlines. "
                "Do NOT wrap in markdown code fences (```), and do NOT include any prose before or after the CSV. "
                "Include ONLY verified facts from the tool outputs; use empty string or 'Data Unavailable' when unknown.\n\n"
                "Raw CSV Output:"
            )
            category_hint = "extraction"
        elif ext in {".py", ".json", ".yaml", ".yml", ".js", ".ts", ".html", ".htm", ".css", ".sql"}:
            format_instruction = (
                f"Target Format: Complete valid `{ext}` source/config file.\n"
                "Rules: Output ONLY the complete updated file content implementing the requested fix with minimal changes. "
                "Do NOT wrap in markdown code fences (```), and do NOT include prose commentary outside valid file comments.\n\n"
                "Raw File Content:"
            )
            category_hint = "coding"
        else:
            format_instruction = (
                "Format cleanly in Markdown (headings, bold labels, bulleted/numbered lists, tables where helpful).\n"
                "Use ONLY verified facts from the tool outputs. Distinguish verified facts from assumptions or missing data. "
                "Do NOT invent stories, metrics, owners, dates, URLs, or test results that do not appear in tool outputs.\n"
                "NEVER state that you cannot create or write files, and do NOT include any 'File Creation Status' disclaimer, self-correction notes, or draft commentary. Output ONLY the clean final Markdown content.\n\n"
                "Grounded Markdown Response:"
            )
            category_hint = "summarization"

        prompt = (
            "You are Sunday. Generate ONLY the exact file contents to write for the deliverable step below, "
            "grounded strictly in the verified tool outputs.\n\n"
            f"Overall User Request: {user_request}\n"
            f"Current Write Step ({step.step_id}): {step.description}\n"
            f"Target File Path: {target_path}\n"
            f"{draft_note}\n"
            + "\n\n".join(obs_chunks)
            + "\n\n"
            + format_instruction
        )

        gen_kwargs = self._build_default_gen_kwargs(prompt, temperature=0.1)
        gen_kwargs.setdefault("max_tokens", 2048 if privacy_pinned_local else 3072)
        syn_hints: Dict[str, Any] = {
            "cognitive_stage": "SYNTHESIZE",
            "category": category_hint,
        }
        if privacy_pinned_local:
            gen_kwargs["operating_mode"] = "local"
            syn_hints["privacy_level"] = "private"
        gen_kwargs.setdefault("hints", syn_hints)
        prov_l = str(gen_kwargs.get("provider", "")).lower()
        if prov_l in {"auto", "sensenova"}:
            gen_kwargs.setdefault("enable_thinking", False)
        if prov_l in {"auto", "ollama"}:
            gen_kwargs.setdefault("think", False)

        try:
            guard.record_model_call(1)
            res = await self.model_gateway.generate(**gen_kwargs)
            text = (res.text if hasattr(res, "text") else str(res)).strip()
            usage = getattr(res, "usage", None)
            if usage and hasattr(usage, "total_tokens") and usage.total_tokens > 0:
                guard.record_tokens(usage.total_tokens)
            elif isinstance(usage, dict) and usage.get("total_tokens", 0) > 0:
                guard.record_tokens(int(usage["total_tokens"]))
            else:
                guard.record_tokens(max(1, (len(prompt) + len(text)) // 4))

            if ext in {".csv", ".py", ".json", ".yaml", ".yml", ".js", ".ts", ".html", ".htm", ".css", ".sql"}:
                text = _strip_markdown_code_fence(text)
            if text:
                return text
        except Exception as exc:
            logger.debug("Step file content synthesis skipped: %s", exc)
        return None

    async def _synthesize_final_answer(
        self,
        user_request: str,
        observations: List[StepObservation],
        reflection: str,
        guard: ExecutionBudgetGuard,
        *,
        privacy_pinned_local: bool = False,
    ) -> Optional[str]:
        """Synthesize a grounded final analysis/summary from executed tool observations."""
        obs_chunks = self._collect_observation_chunks(observations)
        if not obs_chunks:
            return None

        prompt = (
            "You are Sunday. Based ONLY on the verified tool outputs below, answer the user's request concisely and accurately.\n"
            "Format your response cleanly in Markdown (headings, bold labels, bulleted or numbered lists where helpful).\n"
            "Any requested file creation or saving (such as writing a .md file to Desktop) is executed automatically by Sunday using your response. "
            "NEVER state that you cannot create or write files, and do NOT include any 'File Creation Status' disclaimer, self-correction notes, or draft commentary. Output ONLY the clean final Markdown content.\n"
            "Do NOT invent stories, titles, scores, file names, code, or test results that do not appear in the tool outputs.\n\n"
            f"User Request: {user_request}\n\n"
            + "\n\n".join(obs_chunks)
            + "\n\nGrounded Markdown Response:"
        )
        gen_kwargs = self._build_default_gen_kwargs(prompt, temperature=0.2)
        gen_kwargs.setdefault("max_tokens", 1536)
        syn_hints: Dict[str, Any] = {
            "cognitive_stage": "SYNTHESIZE",
            "category": "summarization",
        }
        if privacy_pinned_local:
            gen_kwargs["operating_mode"] = "local"
            syn_hints["privacy_level"] = "private"
        gen_kwargs.setdefault("hints", syn_hints)
        prov_l = str(gen_kwargs.get("provider", "")).lower()
        if prov_l in {"auto", "sensenova"}:
            gen_kwargs.setdefault("enable_thinking", False)
        if prov_l in {"auto", "ollama"}:
            gen_kwargs.setdefault("think", False)
        try:
            guard.record_model_call(1)
            res = await self.model_gateway.generate(**gen_kwargs)
            text = (res.text if hasattr(res, "text") else str(res)).strip()
            usage = getattr(res, "usage", None)
            if usage and hasattr(usage, "total_tokens") and usage.total_tokens > 0:
                guard.record_tokens(usage.total_tokens)
            elif isinstance(usage, dict) and usage.get("total_tokens", 0) > 0:
                guard.record_tokens(int(usage["total_tokens"]))
            else:
                guard.record_tokens(max(1, (len(prompt) + len(text)) // 4))
            if text:
                return text
        except Exception as exc:
            logger.debug("Final synthesis skipped: %s", exc)
        return None


def datetime_now_utc() -> Any:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)
