"""Shared schemas, sanitization, path resolution, and template helpers for AdaptiveCycleController."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

from sunday.core.audit import redact_secrets

_COT_MARKER_RE = re.compile(
    r"</?(?:think|thought)>|chain_of_thought|reasoning_content|system_prompt",
    re.IGNORECASE,
)


def _strip_rel_prefix(raw: str) -> str:
    """Strip leading './' or '.\\' prefixes and leading slashes without stripping dots from dotfiles/dotdirs."""
    s = (raw or "").strip()
    while s.startswith("./") or s.startswith(".\\"):
        s = s[2:]
    return s.lstrip("/\\")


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
    needs_followup: bool = Field(default=False, description="True when discovery steps should feed into a follow-up planning turn")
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
    """Parse JSON from model output, tolerating trailing commas and unescaped control characters."""
    sanitized = _sanitize_json_text(text)
    try:
        parsed = json.loads(sanitized)
    except json.JSONDecodeError:
        repaired = re.sub(r",\s*([}\]])", r"\1", sanitized)
        parsed = json.loads(repaired, strict=False)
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
    "files.edit_file": "files.edit",
    "fs.edit": "files.edit",
    "edit_file": "files.edit",
    "patch_file": "files.edit",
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
    "execute": "system.run_command",
    "run": "system.run_command",
    "bash": "system.run_command",
    "shell": "system.run_command",
    "powershell": "system.run_command",
    "python.run": "system.run_command",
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
    "old_text": ("old_text", "old_string", "search", "find"),
    "new_text": ("new_text", "new_string", "replacement", "replace"),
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



def datetime_now_utc() -> Any:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)
