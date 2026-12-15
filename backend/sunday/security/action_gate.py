"""Central single action gate for voice, shortcut, companion, and PC-action execution."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sunday.core.audit import AuditEvent, AuditEventType, redact_secrets
from sunday.core.policies import PolicyDecision
from sunday.desktop.pc_actions import execute_pc_tool, resolve_user_path
from sunday.files.path_safety import PathSafetyError, PathSafetyGuard
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools.contracts import ExecutionLocation, SideEffectClass
from sunday.tools.registry import create_default_tool_registry

logger = logging.getLogger("sunday.security.action_gate")

_SAFE_READ_ONLY_UI_ACTIONS = frozenset({
    "time_now",
    "date_now",
    "system_status",
    "get_clipboard",
    "wait",
    "scroll",
})


class _StrictArgsBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PathOnlyArgs(_StrictArgsBase):
    path: str = Field(..., min_length=1)


class WriteFileArgs(_StrictArgsBase):
    path: str = Field(..., min_length=1)
    content: str = ""
    append: bool = False
    overwrite: bool = False


class CopyMoveArgs(_StrictArgsBase):
    source_path: str = Field(..., min_length=1)
    destination_path: str = Field(..., min_length=1)
    overwrite: bool = False


class RenameArgs(_StrictArgsBase):
    path: str = Field(..., min_length=1)
    new_name: str = Field(..., min_length=1)


class ZipArgs(_StrictArgsBase):
    source_path: str = Field(..., min_length=1)
    destination_path: Optional[str] = None


class UnzipArgs(_StrictArgsBase):
    source_path: str = Field(..., min_length=1)
    destination_path: Optional[str] = None


class CommandArgs(_StrictArgsBase):
    command: str = Field(..., min_length=1)
    cwd: Optional[str] = None


class GitArgs(_StrictArgsBase):
    subcommand: str = Field(default="status", min_length=1)
    repo_path: Optional[str] = None


class SearchArgs(_StrictArgsBase):
    root: str = Field(default=".", min_length=1)
    query: str = ""


_TOOL_MAP: Dict[str, Tuple[str, SideEffectClass]] = {
    "delete_path": ("files.delete", SideEffectClass.DESTRUCTIVE),
    "files.delete": ("files.delete", SideEffectClass.DESTRUCTIVE),
    "move_file": ("files.move", SideEffectClass.REVERSIBLE),
    "files.move": ("files.move", SideEffectClass.REVERSIBLE),
    "rename_path": ("files.rename", SideEffectClass.REVERSIBLE),
    "files.rename": ("files.rename", SideEffectClass.REVERSIBLE),
    "write_file": ("files.write", SideEffectClass.REVERSIBLE),
    "append_file": ("files.write", SideEffectClass.REVERSIBLE),
    "files.write": ("files.write", SideEffectClass.REVERSIBLE),
    "create_dir": ("files.create", SideEffectClass.REVERSIBLE),
    "files.create": ("files.create", SideEffectClass.REVERSIBLE),
    "copy_file": ("files.copy", SideEffectClass.REVERSIBLE),
    "files.copy": ("files.copy", SideEffectClass.REVERSIBLE),
    "unzip_path": ("files.write", SideEffectClass.REVERSIBLE),
    "zip_path": ("files.create", SideEffectClass.REVERSIBLE),
    "read_file": ("files.read_text", SideEffectClass.NONE),
    "files.read_text": ("files.read_text", SideEffectClass.NONE),
    "list_dir": ("files.list_directory", SideEffectClass.NONE),
    "files.list_directory": ("files.list_directory", SideEffectClass.NONE),
    "find_files": ("files.search", SideEffectClass.NONE),
    "files.search": ("files.search", SideEffectClass.NONE),
    "grep_code": ("files.search", SideEffectClass.NONE),
    "file_info": ("files.read_metadata", SideEffectClass.NONE),
    "files.read_metadata": ("files.read_metadata", SideEffectClass.NONE),
    "run_command": ("system.run_command", SideEffectClass.DESTRUCTIVE),
    "system.run_command": ("system.run_command", SideEffectClass.DESTRUCTIVE),
    "git_command": ("system.run_command", SideEffectClass.DESTRUCTIVE),
    "close_app": ("desktop.send_keys", SideEffectClass.EXTERNAL_MUTATING),
    "close_window": ("desktop.focus_window", SideEffectClass.REVERSIBLE),
    "lock_screen": ("system.restricted_action", SideEffectClass.EXTERNAL_MUTATING),
    "send_message": ("system.restricted_action", SideEffectClass.EXTERNAL_MUTATING),
    "run_skill": ("system.restricted_action", SideEffectClass.EXTERNAL_MUTATING),
    "hotkey": ("desktop.send_keys", SideEffectClass.EXTERNAL_MUTATING),
    "type_text": ("desktop.send_keys", SideEffectClass.EXTERNAL_MUTATING),
    "click_ui": ("desktop.click_control", SideEffectClass.EXTERNAL_MUTATING),
    "visual_click": ("vision.click_grounded", SideEffectClass.EXTERNAL_MUTATING),
    "chained_actions": ("system.run_command", SideEffectClass.DESTRUCTIVE),
    "launch_app": ("desktop.list_windows", SideEffectClass.NONE),
    "launch_start_app": ("desktop.list_windows", SideEffectClass.NONE),
    "focus_app": ("desktop.list_windows", SideEffectClass.NONE),
    "switch_window": ("desktop.list_windows", SideEffectClass.NONE),
    "minimize_window": ("desktop.list_windows", SideEffectClass.NONE),
    "snap_left": ("desktop.list_windows", SideEffectClass.NONE),
    "snap_right": ("desktop.list_windows", SideEffectClass.NONE),
    "show_desktop": ("desktop.list_windows", SideEffectClass.NONE),
    "open_site": ("desktop.list_windows", SideEffectClass.NONE),
    "navigate_url": ("desktop.list_windows", SideEffectClass.NONE),
    "brave_search": ("desktop.list_windows", SideEffectClass.NONE),
    "google_search": ("desktop.list_windows", SideEffectClass.NONE),
    "github_search": ("desktop.list_windows", SideEffectClass.NONE),
    "youtube_search": ("desktop.list_windows", SideEffectClass.NONE),
    "new_tab": ("desktop.list_windows", SideEffectClass.NONE),
    "new_window": ("desktop.list_windows", SideEffectClass.NONE),
    "next_tab": ("desktop.list_windows", SideEffectClass.NONE),
    "prev_tab": ("desktop.list_windows", SideEffectClass.NONE),
    "switch_tab": ("desktop.list_windows", SideEffectClass.NONE),
    "reopen_tab": ("desktop.list_windows", SideEffectClass.NONE),
    "navigate_back": ("desktop.list_windows", SideEffectClass.NONE),
    "navigate_forward": ("desktop.list_windows", SideEffectClass.NONE),
    "refresh_page": ("desktop.list_windows", SideEffectClass.NONE),
    "hard_refresh": ("desktop.list_windows", SideEffectClass.NONE),
    "scroll_up": ("desktop.list_windows", SideEffectClass.NONE),
    "scroll_down": ("desktop.list_windows", SideEffectClass.NONE),
    "scroll_left": ("desktop.list_windows", SideEffectClass.NONE),
    "scroll_right": ("desktop.list_windows", SideEffectClass.NONE),
    "scroll_top": ("desktop.list_windows", SideEffectClass.NONE),
    "scroll_bottom": ("desktop.list_windows", SideEffectClass.NONE),
    "scroll_to_section": ("desktop.list_windows", SideEffectClass.NONE),
    "zoom_in": ("desktop.list_windows", SideEffectClass.NONE),
    "zoom_out": ("desktop.list_windows", SideEffectClass.NONE),
    "zoom_reset": ("desktop.list_windows", SideEffectClass.NONE),
    "media_play_pause": ("desktop.list_windows", SideEffectClass.NONE),
    "media_next": ("desktop.list_windows", SideEffectClass.NONE),
    "media_prev": ("desktop.list_windows", SideEffectClass.NONE),
    "volume_up": ("desktop.list_windows", SideEffectClass.NONE),
    "volume_down": ("desktop.list_windows", SideEffectClass.NONE),
    "volume_mute": ("desktop.list_windows", SideEffectClass.NONE),
    "toggle_fullscreen": ("desktop.list_windows", SideEffectClass.NONE),
    "toggle_captions": ("desktop.list_windows", SideEffectClass.NONE),
    "theater_mode": ("desktop.list_windows", SideEffectClass.NONE),
    "seek_forward": ("desktop.list_windows", SideEffectClass.NONE),
    "seek_backward": ("desktop.list_windows", SideEffectClass.NONE),
    "open_folder": ("desktop.list_windows", SideEffectClass.NONE),
    "open_app_settings": ("desktop.list_windows", SideEffectClass.NONE),
    "open_browser_settings": ("desktop.list_windows", SideEffectClass.NONE),
    "open_windows_settings": ("desktop.list_windows", SideEffectClass.NONE),
    "open_bookmarks": ("desktop.list_windows", SideEffectClass.NONE),
    "open_downloads": ("desktop.list_windows", SideEffectClass.NONE),
    "open_extensions": ("desktop.list_windows", SideEffectClass.NONE),
    "open_history": ("desktop.list_windows", SideEffectClass.NONE),
    "open_devtools": ("desktop.list_windows", SideEffectClass.NONE),
    "open_incognito": ("desktop.list_windows", SideEffectClass.NONE),
    "open_start_menu": ("desktop.list_windows", SideEffectClass.NONE),
    "start_menu_search": ("desktop.list_windows", SideEffectClass.NONE),
    "find_on_page": ("desktop.list_windows", SideEffectClass.NONE),
    "go_to_page": ("desktop.list_windows", SideEffectClass.NONE),
    "next_page": ("desktop.list_windows", SideEffectClass.NONE),
    "prev_page": ("desktop.list_windows", SideEffectClass.NONE),
    "system_status": ("desktop.list_windows", SideEffectClass.NONE),
    "time_now": ("desktop.list_windows", SideEffectClass.NONE),
    "date_now": ("desktop.list_windows", SideEffectClass.NONE),
    "take_screenshot": ("desktop.list_windows", SideEffectClass.NONE),
    "view_source": ("desktop.list_windows", SideEffectClass.NONE),
    "bookmark_page": ("desktop.list_windows", SideEffectClass.NONE),
}


def compute_policy_version(
    *,
    autonomy_mode: str,
    operating_mode: str,
    offline_lock: str,
    approved_roots: Sequence[str],
) -> str:
    payload = json.dumps(
        {
            "autonomy_mode": autonomy_mode,
            "operating_mode": operating_mode,
            "offline_lock": offline_lock,
            "approved_roots": sorted(str(r) for r in approved_roots),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def resolve_server_approved_roots(app_mod: Any) -> List[str]:
    """Derive approved filesystem roots solely from server configuration (never caller payload)."""
    cfg = getattr(app_mod, "settings", None)
    roots = list(getattr(cfg, "restricted_roots", []) or []) if cfg else []
    raw_env = os.environ.get("SUNDAY_RESTRICTED_ROOTS", "").strip()
    if raw_env:
        roots.extend(p.strip() for p in raw_env.split(os.pathsep) if p.strip())
    if not roots:
        home = Path(os.path.expanduser("~")).resolve()
        roots.extend([
            os.getcwd(),
            str(home / "Desktop"),
            str(home / "Documents"),
            str(home / "Downloads"),
        ])
    seen = set()
    merged: List[str] = []
    for r in roots:
        if r and r not in seen:
            seen.add(r)
            merged.append(r)
    return merged


def normalize_pc_action(action_name: str, args: Dict[str, Any]) -> Tuple[str, Dict[str, Any], Optional[str], List[str]]:
    """Map any PC/voice action to a canonical tool ID, strict structured args, target binding, and path list.

    Raises ValueError if required path/command arguments are missing or invalid.
    """
    low = re.sub(r"\s+", "_", (action_name or "").strip().lower())
    canonical_tool, _ = _TOOL_MAP.get(low, (low, SideEffectClass.EXTERNAL_MUTATING))
    raw = dict(args or {})

    if low in {"delete_path", "files.delete"}:
        p = str(raw.get("path") or raw.get("arg") or raw.get("target") or "").strip()
        validated = PathOnlyArgs(path=p)
        return canonical_tool, {"path": validated.path}, validated.path, [validated.path]

    if low in {"create_dir", "files.create"}:
        p = str(raw.get("path") or raw.get("arg") or raw.get("target") or "").strip()
        validated = PathOnlyArgs(path=p)
        return canonical_tool, {"path": validated.path}, validated.path, [validated.path]

    if low in {"read_file", "files.read_text", "file_info", "files.read_metadata"}:
        p = str(raw.get("path") or raw.get("arg") or raw.get("target") or "").strip()
        validated = PathOnlyArgs(path=p)
        return canonical_tool, {"path": validated.path}, validated.path, [validated.path]

    if low in {"list_dir", "files.list_directory"}:
        p = str(raw.get("path") or raw.get("arg") or ".").strip()
        validated = PathOnlyArgs(path=p)
        return canonical_tool, {"path": validated.path}, validated.path, [validated.path]

    if low in {"find_files", "files.search", "grep_code"}:
        root = str(raw.get("root") or raw.get("path") or ".").strip()
        q = str(raw.get("query") or raw.get("arg") or "").strip()
        validated = SearchArgs(root=root, query=q)
        return canonical_tool, {"root_path": validated.root, "query": validated.query}, validated.root, [validated.root]

    if low in {"write_file", "append_file", "files.write"}:
        p = str(raw.get("path") or raw.get("arg") or raw.get("target") or "").strip()
        content = str(raw.get("content") if "content" in raw else (raw.get("extra") or ""))
        validated = WriteFileArgs(
            path=p,
            content=content,
            append=(low == "append_file" or bool(raw.get("append", False))),
            overwrite=bool(raw.get("overwrite", True)),
        )
        return canonical_tool, validated.model_dump(), validated.path, [validated.path]

    if low in {"copy_file", "files.copy", "move_file", "files.move"}:
        src = str(raw.get("src") or raw.get("source_path") or raw.get("arg") or "").strip()
        dst = str(raw.get("dst") or raw.get("destination_path") or raw.get("extra") or "").strip()
        validated = CopyMoveArgs(source_path=src, destination_path=dst, overwrite=bool(raw.get("overwrite", False)))
        return (
            canonical_tool,
            {"source_path": validated.source_path, "destination_path": validated.destination_path, "overwrite": validated.overwrite},
            f"{validated.source_path} -> {validated.destination_path}",
            [validated.source_path, validated.destination_path],
        )

    if low in {"rename_path", "files.rename"}:
        src = str(raw.get("src") or raw.get("path") or raw.get("arg") or "").strip()
        new_n = str(raw.get("new_name") or raw.get("extra") or "").strip()
        validated = RenameArgs(path=src, new_name=new_n)
        dest_p = str(Path(validated.path).parent / validated.new_name)
        return canonical_tool, {"path": validated.path, "new_name": validated.new_name}, dest_p, [validated.path, dest_p]

    if low == "zip_path":
        src = str(raw.get("src") or raw.get("path") or raw.get("arg") or "").strip()
        dst = raw.get("dst_zip") or raw.get("extra") or None
        dst_s = str(dst).strip() if dst else None
        validated = ZipArgs(source_path=src, destination_path=dst_s)
        paths = [validated.source_path] + ([validated.destination_path] if validated.destination_path else [])
        return canonical_tool, {"source_path": validated.source_path, **({"destination_path": validated.destination_path} if validated.destination_path else {})}, validated.destination_path or validated.source_path, paths

    if low == "unzip_path":
        src = str(raw.get("src_zip") or raw.get("path") or raw.get("arg") or "").strip()
        dst = raw.get("dst_dir") or raw.get("extra") or None
        dst_s = str(dst).strip() if dst else None
        validated = UnzipArgs(source_path=src, destination_path=dst_s)
        paths = [validated.source_path] + ([validated.destination_path] if validated.destination_path else [])
        return canonical_tool, {"source_path": validated.source_path, **({"destination_path": validated.destination_path} if validated.destination_path else {})}, validated.destination_path or validated.source_path, paths

    if low in {"run_command", "system.run_command", "chained_actions"}:
        cmd = str(raw.get("command") or raw.get("arg") or "").strip()
        cwd = str(raw.get("cwd")).strip() if raw.get("cwd") else None
        validated = CommandArgs(command=cmd, cwd=cwd)
        paths = [validated.cwd] if validated.cwd else []
        return "system.run_command", validated.model_dump(exclude_none=True), f"local:shell:{validated.command}", paths

    if low == "git_command":
        sub = str(raw.get("subcommand") or raw.get("arg") or "status").strip()
        repo_p = str(raw.get("repo_path")).strip() if raw.get("repo_path") else None
        validated = GitArgs(subcommand=sub, repo_path=repo_p)
        paths = [validated.repo_path] if validated.repo_path else []
        return "system.run_command", {"command": f"git {validated.subcommand}", **({"cwd": validated.repo_path} if validated.repo_path else {})}, f"local:git:{validated.subcommand}", paths

    arg_val = str(raw.get("arg") or raw.get("path") or raw.get("target") or "").strip()
    extra_val = str(raw.get("extra") or raw.get("content") or "").strip()
    if canonical_tool == "desktop.send_keys":
        return canonical_tool, {"hwnd": int(raw.get("hwnd") or 1), "binding_token": "voice-desktop-bind", "keys": arg_val or "alt+f4"}, f"window:{arg_val or 'active'}", []
    if canonical_tool == "system.restricted_action":
        return canonical_tool, {"target": arg_val or "external", "operation": extra_val or low}, arg_val or f"voice:{low}", []
    return canonical_tool, dict(raw), arg_val or f"voice:{low}", []


def _audit_action(actor: str, action: str, outcome: str, details: Dict[str, Any]) -> None:
    try:
        ev = AuditEvent(
            event_type=AuditEventType.TOOL_EXECUTION if hasattr(AuditEventType, "TOOL_EXECUTION") else AuditEventType.AUTH_SUCCESS,
            action=f"action_gate:{action}",
            outcome=outcome,
            details=json.loads(redact_secrets(json.dumps(details, default=str))),
        )
        ev.log()
    except Exception as exc:
        logger.debug("Action gate audit skipped: %r", exc)


def execute_action(
    actor: str,
    action: str,
    args: Dict[str, Any],
    *,
    app_mod: Any,
    auth: Any,
    payload: Optional[Dict[str, Any]] = None,
    session_id: str = "voice-orb",
    dry_run: bool = False,
    approved_roots: Optional[Sequence[str]] = None,
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Single canonical gate for all PC/voice actions: server-only policy -> PathSafetyGuard -> PermissionBroker -> execution + audit."""
    from sunday.voice.assistant_router import _current_policy_context, _get_broker_and_store

    ctx = _current_policy_context(app_mod, auth, payload)
    if approved_roots is not None:
        ctx["approved_roots"] = [str(r) for r in approved_roots if str(r).strip()]
    roots = ctx.get("approved_roots") or []
    if not roots:
        _audit_action(actor, action, "denied", {"reason": "no_approved_roots"})
        return {"ok": False, "allowed": False, "decision": "deny", "error_code": "permission_denied", "summary": "No approved filesystem roots configured."}

    try:
        canonical_tool, tool_args, target_binding, path_args = normalize_pc_action(action, args)
    except (ValidationError, ValueError) as exc:
        _audit_action(actor, action, "validation_error", {"error": str(exc)})
        return {"ok": False, "allowed": False, "decision": "deny", "error_code": "validation_error", "summary": f"Invalid action arguments: {exc}"}

    # Validate every path argument against server-approved roots
    guard = PathSafetyGuard(roots)
    for p_raw in path_args:
        try:
            resolved_cand = resolve_user_path(p_raw, base_dir=base_dir)
            guard.resolve_and_validate(str(resolved_cand), must_exist=None)
        except PathSafetyError as exc:
            _audit_action(actor, action, "denied_path", {"path": p_raw, "reason": exc.detail.message})
            return {"ok": False, "allowed": False, "decision": "deny", "error_code": exc.detail.code, "summary": exc.detail.message}

    low_act = re.sub(r"\s+", "_", (action or "").strip().lower())
    if low_act not in _SAFE_READ_ONLY_UI_ACTIONS:
        broker, _ = _get_broker_and_store(app_mod)
        check_ctx = {
            **ctx,
            "task_id": str(uuid4()),
            "step_id": f"{actor}-{low_act}",
            "arguments": tool_args,
            "target_binding": target_binding,
            "target_exists": bool(tool_args.get("overwrite", False)),
            "require_approval_for_move": True,
        }
        decision = broker.check_tool(canonical_tool, check_ctx)
        if decision.decision != PolicyDecision.ALLOW:
            _audit_action(actor, action, decision.decision.value, {"reason": decision.reason})
            return {
                "ok": False,
                "allowed": False,
                "decision": decision.decision.value,
                "requires_approval": decision.decision == PolicyDecision.REQUIRE_APPROVAL,
                "error_code": str(decision.metadata.get("code") or "permission_denied"),
                "summary": decision.reason,
                "policy_version": ctx.get("policy_version"),
            }

    res = execute_pc_tool(
        low_act,
        args,
        dry_run=dry_run,
        context={**ctx, "base_dir": base_dir},
        base_dir=base_dir,
        approved_roots=roots,
    )
    _audit_action(actor, action, "dry_run" if dry_run else ("ok" if res.get("ok") else "failed"), {"target": target_binding})
    return res
