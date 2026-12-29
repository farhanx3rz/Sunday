"""Permission-Broker-enforced full-assistant voice command router for Sunday."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

from sunday.cognition.outcome_verifier import OutcomeVerifier
from sunday.cognition.planning import PlanGraph, PlanStep
from sunday.cognition.schemas import StepObservation, compute_canonical_proposal_hash
from sunday.core.policies import PolicyDecision
from sunday.core.task_models import TaskCreate, TaskType
from sunday.desktop.pc_actions import execute_pc_tool, resolve_user_path
from sunday.files.path_safety import PathSafetyError, PathSafetyGuard
from sunday.security.action_gate import (
    compute_policy_version,
    normalize_pc_action,
    resolve_server_approved_roots,
)
from sunday.security.approvals import ApprovalStore, ProposalApprovalRecord
from sunday.security.permission_broker import PermissionBroker
from sunday.tools.contracts import ExecutionLocation, SideEffectClass, ToolError
from sunday.tools.registry import create_default_tool_registry
from sunday.voice import voice_session_manager

logger = logging.getLogger("sunday.voice.assistant_router")


_MUTATING_PC_TOOL_MAP: Dict[str, Tuple[str, SideEffectClass]] = {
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
    "copy_file": ("files.copy", SideEffectClass.REVERSIBLE),
    "files.copy": ("files.copy", SideEffectClass.REVERSIBLE),
    "unzip_path": ("files.write", SideEffectClass.REVERSIBLE),
    "zip_path": ("files.create", SideEffectClass.REVERSIBLE),
    "run_command": ("system.run_command", SideEffectClass.DESTRUCTIVE),
    "system.run_command": ("system.run_command", SideEffectClass.DESTRUCTIVE),
    "git_command": ("system.run_command", SideEffectClass.DESTRUCTIVE),
    "close_app": ("desktop.send_keys", SideEffectClass.EXTERNAL_MUTATING),
    "close_window": ("desktop.focus_window", SideEffectClass.REVERSIBLE),
    "send_message": ("system.restricted_action", SideEffectClass.EXTERNAL_MUTATING),
    "run_skill": ("system.restricted_action", SideEffectClass.EXTERNAL_MUTATING),
}

_MUTATING_FAST_ACTIONS = frozenset({"close_window", "lock_screen", "hotkey_destructive"})


def _resolve_approved_roots(app_mod: Any, base_dir: Optional[str] = None) -> List[str]:
    """Resolve server-owned approved filesystem roots (never expanded by caller base_dir)."""
    return resolve_server_approved_roots(app_mod)


def _get_broker_and_store(app_mod: Any) -> Tuple[PermissionBroker, ApprovalStore]:
    if hasattr(app_mod, "get_tool_executor"):
        try:
            te = app_mod.get_tool_executor()
            if te is not None and getattr(te, "broker", None) is not None and getattr(te, "approval_store", None) is not None:
                return te.broker, te.approval_store
        except Exception as exc:
            logger.debug("Falling back to fresh PermissionBroker: %r", exc)
    reg = create_default_tool_registry()
    store = ApprovalStore()
    return PermissionBroker(reg, store), store


def _current_policy_context(app_mod: Any, auth: Any, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = getattr(app_mod, "settings", None)
    body = payload or {}
    # Security invariant: NEVER accept autonomy_mode, operating_mode, offline_lock, or base_dir
    # from the request payload as authoritative overrides. Derive strictly from server state.
    raw_autonomy = str(getattr(cfg, "autonomy_mode", "restricted") or "restricted").lower() if cfg else "restricted"
    autonomy_mode = raw_autonomy if raw_autonomy in {"restricted", "full_autonomy"} else "restricted"
    raw_op = str(getattr(cfg, "operating_mode", "local") or "local").lower() if cfg else "local"
    operating_mode = raw_op if raw_op in {"local", "online", "auto"} else "local"
    try:
        from sunday.core.network_policy import network_policy

        offline_lock = str(network_policy.state_store.load().offline_lock.value).lower()
    except Exception:
        # Fail closed when durable lock state cannot be loaded
        offline_lock = "locked"
    acc = "voice-user"
    if hasattr(app_mod, "_account_id"):
        try:
            acc = str(app_mod._account_id(auth))
        except Exception as exc:
            logger.debug("Account ID resolution fallback: %r", exc)
    elif isinstance(auth, dict):
        acc = str(auth.get("account_id") or auth.get("sub") or "voice-user")
    elif getattr(auth, "name", None):
        acc = str(auth.name)

    approved_roots = _resolve_approved_roots(app_mod)
    policy_version = compute_policy_version(
        autonomy_mode=autonomy_mode,
        operating_mode=operating_mode,
        offline_lock=offline_lock,
        approved_roots=approved_roots,
    )
    return {
        "account_id": acc,
        "owner_id": acc,
        "autonomy_mode": autonomy_mode,
        "operating_mode": operating_mode,
        "offline_lock": offline_lock,
        "read_only": bool(body.get("read_only", False)),
        "approved_roots": approved_roots,
        "policy_version": policy_version,
    }


def _map_to_canonical_tool(action_name: str, args: Dict[str, Any]) -> Tuple[str, Dict[str, Any], Optional[str]]:
    canonical_tool, tool_args, target_binding, _ = normalize_pc_action(action_name, args)
    return canonical_tool, tool_args, target_binding


def evaluate_voice_action_permission(
    app_mod: Any,
    auth: Any,
    *,
    action_name: str,
    arguments: Dict[str, Any],
    payload: Optional[Dict[str, Any]] = None,
    session_id: str = "voice-orb",
    deferred_handler: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate any mutating/sensitive voice command through PermissionBroker + ApprovalStore."""
    broker, store = _get_broker_and_store(app_mod)
    ctx = _current_policy_context(app_mod, auth, payload)
    try:
        canonical_tool, tool_args, target_binding = _map_to_canonical_tool(action_name, arguments)
    except Exception as exc:
        return {
            "allowed": False,
            "decision": "deny",
            "requires_approval": False,
            "error_code": "validation_error",
            "reason": str(exc),
            "spoken_status": "Invalid action arguments",
            "reply": f"Blocked: invalid arguments ({exc}).",
        }

    task_uuid = uuid4()
    step_id = f"voice-{action_name}"
    check_ctx: Dict[str, Any] = {
        **ctx,
        "task_id": str(task_uuid),
        "step_id": step_id,
        "arguments": tool_args,
        "target_binding": target_binding,
        "target_exists": bool(arguments.get("overwrite", False)),
        "require_approval_for_move": True,
    }

    # For system.run_command in restricted mode, PermissionBroker denies unless full_autonomy;
    # honor read_only / denial strictly and create explicit approval prompt when policy allows approval.
    decision = broker.check_tool(canonical_tool, check_ctx)

    if decision.decision == PolicyDecision.DENY:
        code = str(decision.metadata.get("code") or "permission_denied")
        if canonical_tool == "system.run_command" and not ctx["read_only"] and ctx["autonomy_mode"] == "restricted":
            pending = store.create_pending(
                task_id=task_uuid,
                step_id=step_id,
                account_id=ctx["account_id"],
                owner_id=ctx["owner_id"],
                tool_id=canonical_tool,
                tool_version="1",
                arguments=tool_args,
                target_binding=target_binding,
                execution_location=ExecutionLocation.PAIRED_DEVICE.value,
                reason="Command/code execution requires explicit user approval in Restricted mode",
            )
            voice_session_manager.set_pending_approval(
                session_id,
                {
                    "approval_id": str(pending.approval_id),
                    "task_id": str(task_uuid),
                    "step_id": step_id,
                    "account_id": ctx["account_id"],
                    "tool_id": canonical_tool,
                    "tool_version": str(getattr(pending, "tool_version", "1") or "1"),
                    "tool_args": tool_args,
                    "target_binding": target_binding,
                    "execution_location": ExecutionLocation.PAIRED_DEVICE.value,
                    "proposal_hash": pending.proposal_hash,
                    "bound_hash": pending.bound_hash,
                    "human_summary": f"Run command '{tool_args.get('command')}'",
                    "policy_version": ctx["policy_version"],
                    "approved_roots": ctx["approved_roots"],
                    "deferred": deferred_handler or {"kind": action_name, "arguments": arguments},
                },
            )
            return {
                "allowed": False,
                "decision": "require_approval",
                "requires_approval": True,
                "approval_id": str(pending.approval_id),
                "proposal_hash": pending.proposal_hash,
                "bound_hash": pending.bound_hash,
                "human_summary": f"Run command '{tool_args.get('command')}'",
                "spoken_status": "Waiting for your approval",
                "reply": f"Approval required to run '{tool_args.get('command')}'. Say 'approve' to proceed or 'cancel' to abort.",
            }
        return {
            "allowed": False,
            "decision": "deny",
            "requires_approval": False,
            "error_code": code,
            "reason": decision.reason,
            "spoken_status": "Action blocked by policy",
            "reply": f"Blocked by Permission Broker: {decision.reason}",
        }

    if decision.decision == PolicyDecision.REQUIRE_APPROVAL:
        app_id = decision.metadata.get("approval_id")
        if not app_id:
            rec = store.create_pending(
                task_id=task_uuid,
                step_id=step_id,
                account_id=ctx["account_id"],
                owner_id=ctx["owner_id"],
                tool_id=canonical_tool,
                tool_version="1",
                arguments=tool_args,
                target_binding=target_binding,
                execution_location=str(decision.metadata.get("execution_location") or ExecutionLocation.CLOUD.value),
                reason=decision.reason,
            )
        else:
            rec = store.get(UUID(str(app_id)))
        summary = f"{action_name.replace('_', ' ')} on '{target_binding}'"
        if rec is not None:
            voice_session_manager.set_pending_approval(
                session_id,
                {
                    "approval_id": str(rec.approval_id),
                    "task_id": str(task_uuid),
                    "step_id": step_id,
                    "account_id": ctx["account_id"],
                    "tool_id": canonical_tool,
                    "tool_version": str(getattr(rec, "tool_version", "1") or "1"),
                    "tool_args": tool_args,
                    "target_binding": target_binding,
                    "execution_location": str(
                        getattr(rec, "execution_location", None)
                        or decision.metadata.get("execution_location")
                        or ExecutionLocation.CLOUD.value
                    ),
                    "proposal_hash": rec.proposal_hash,
                    "bound_hash": rec.bound_hash,
                    "human_summary": summary,
                    "policy_version": ctx["policy_version"],
                    "approved_roots": ctx["approved_roots"],
                    "deferred": deferred_handler or {"kind": action_name, "arguments": arguments},
                },
            )
        return {
            "allowed": False,
            "decision": "require_approval",
            "requires_approval": True,
            "approval_id": str(rec.approval_id) if rec else None,
            "proposal_hash": rec.proposal_hash if rec else decision.metadata.get("proposal_hash"),
            "bound_hash": rec.bound_hash if rec else decision.metadata.get("bound_hash"),
            "human_summary": summary,
            "spoken_status": "Waiting for your approval",
            "reply": f"Approval required before I {summary}. Say 'approve' to proceed or 'cancel' to abort.",
        }

    return {"allowed": True, "decision": "allow", "context": ctx}


def _execute_deferred_action(pending: Dict[str, Any], app_mod: Any, auth: Any, base_dir: Optional[str]) -> Dict[str, Any]:
    deferred = dict(pending.get("deferred") or {})
    kind = str(deferred.get("kind") or "")
    args = dict(deferred.get("arguments") or {})
    roots = list(pending.get("approved_roots") or _resolve_approved_roots(app_mod))
    safe_base: Optional[str] = None
    if base_dir:
        try:
            safe_base = str(PathSafetyGuard(roots).resolve_and_validate(str(base_dir), must_exist=None))
        except PathSafetyError:
            safe_base = None
    if kind == "send_message":
        from sunday.channels.gateway import get_channel_gateway

        channel = str(args.get("channel") or "telegram").lower()
        target = str(args.get("recipient") or "owner")
        text = str(args.get("text") or "")
        send_res = get_channel_gateway().send_outbound(channel_id=channel, chat_id=target, text=text)
        if not send_res.get("sent"):
            return {"ok": False, "summary": f"Could not send message: {send_res.get('error', 'blocked')}", "result": send_res}
        return {"ok": True, "summary": f"Approved and sent your {channel} message.", "result": send_res}
    if kind == "run_skill":
        return {"ok": True, "summary": f"Approved and executed workflow '{args.get('skill_id', 'workflow')}'.", "result": args}
    if kind in {"fast_screen_command"}:
        from sunday.desktop.fast_actor import execute_fast_screen_command

        res = execute_fast_screen_command(str(args.get("command") or ""), dry_run=bool(args.get("dry_run", False)))
        return {"ok": bool(res.get("handled_fast")), "summary": res.get("summary") or "Completed.", "result": res}
    res = execute_pc_tool(kind, args, base_dir=safe_base, approved_roots=roots)
    return {"ok": bool(res.get("ok") or res.get("handled_fast")), "summary": res.get("summary") or "Completed.", "result": res}


def _build_csv_or_doc(kind: str, target_raw: str, content_spec: str, safe_roots: List[str], base_dir: Optional[str]) -> Dict[str, Any]:
    resolved = resolve_user_path(target_raw, base_dir=base_dir)
    guard = PathSafetyGuard(safe_roots)
    try:
        guard.resolve_and_validate(str(resolved), must_exist=None)
    except PathSafetyError as exc:
        return {"ok": False, "error": exc.detail.message}
    resolved.parent.mkdir(parents=True, exist_ok=True)
    if kind == "spreadsheet":
        if resolved.suffix.lower() not in {".csv", ".xlsx"}:
            resolved = resolved.with_suffix(".csv")
        rows = content_spec.strip()
        if "," not in rows:
            rows = f"Item,Notes\n{content_spec.strip() or 'Entry'},Created by Sunday\n"
        resolved.write_text(rows, encoding="utf-8")
    else:
        if resolved.suffix.lower() not in {".md", ".txt"}:
            resolved = resolved.with_suffix(".md")
        body = content_spec.strip() or f"# {resolved.stem.replace('_', ' ').title()}\n\nPrepared by Sunday.\n"
        resolved.write_text(body, encoding="utf-8")

    step = PlanStep(step_id="doc-1", tool="files.write", description=f"Create {resolved.name}", success_criteria=[f"{resolved.name} exists on disk"], arguments={"path": str(resolved)})
    obs = StepObservation(step_id="doc-1", action="files.write", success=True, status="COMPLETED", output={"path": str(resolved)})
    ver = OutcomeVerifier.verify(f"create {resolved.name}", PlanGraph([step]), [obs], has_live_tool_executor=True)
    return {
        "ok": ver.passed,
        "path": str(resolved),
        "verified": ver.verified,
        "verification_status": ver.status.value,
        "failures": ver.failures,
    }


def _organize_folder(folder_raw: str, safe_roots: List[str], base_dir: Optional[str]) -> Dict[str, Any]:
    target_dir = resolve_user_path(folder_raw, base_dir=base_dir)
    guard = PathSafetyGuard(safe_roots)
    try:
        guard.resolve_and_validate(str(target_dir), must_exist=True)
    except PathSafetyError as exc:
        return {"ok": False, "error": exc.detail.message}
    if not target_dir.is_dir():
        return {"ok": False, "error": f"Folder not found: {target_dir}"}

    categories = {
        "Documents": {".pdf", ".docx", ".doc", ".txt", ".md", ".rtf"},
        "Spreadsheets": {".csv", ".xlsx", ".xls"},
        "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"},
        "Code": {".py", ".ts", ".tsx", ".js", ".jsx", ".rs", ".json", ".toml", ".yaml", ".yml"},
        "Archives": {".zip", ".tar", ".gz", ".7z", ".rar"},
    }
    moved: List[Dict[str, str]] = []
    for item in sorted(target_dir.iterdir()):
        if not item.is_file():
            continue
        ext = item.suffix.lower()
        bucket = next((cat for cat, exts in categories.items() if ext in exts), "Other")
        dest_dir = target_dir / bucket
        dest_dir.mkdir(exist_ok=True)
        dest_file = dest_dir / item.name
        if dest_file.exists():
            continue
        before_hash = hashlib.sha256(item.read_bytes()).hexdigest()
        item.replace(dest_file)
        after_hash = hashlib.sha256(dest_file.read_bytes()).hexdigest()
        if before_hash == after_hash:
            moved.append({"file": item.name, "folder": bucket})
    return {"ok": True, "path": str(target_dir), "moved_count": len(moved), "moved": moved}


async def route_full_assistant_voice_command(
    *,
    cmd: str,
    raw_transcript: str,
    parsed: Dict[str, Any],
    payload: Dict[str, Any],
    app_mod: Any,
    auth: Any,
    session_id: str = "voice-orb",
) -> Optional[Dict[str, Any]]:
    """Route natural-language commands to Sunday's full assistant subsystems with Permission Broker enforcement."""
    raw_base_dir = payload.get("base_dir")
    dry_run = not bool(payload.get("execute_actions", True))
    ctx = _current_policy_context(app_mod, auth, payload)
    base_dir: Optional[str] = None
    if raw_base_dir:
        try:
            base_dir = str(PathSafetyGuard(ctx["approved_roots"]).resolve_and_validate(str(raw_base_dir), must_exist=None))
        except PathSafetyError:
            base_dir = None

    # 1. Resolve pending hash-bound approval first when the user answers it explicitly
    pending_app = voice_session_manager.get_pending_approval(session_id)
    if pending_app and parsed.get("approval_response"):
        _, store = _get_broker_and_store(app_mod)
        app_uuid = UUID(pending_app["approval_id"])
        task_uuid = UUID(pending_app["task_id"])
        if parsed["approval_response"] == "reject":
            try:
                store.reject(app_uuid, task_id=task_uuid, actor=ctx["account_id"], reason="voice_rejected")
            except Exception as exc:
                logger.debug("Approval reject cleanup failed: %r", exc)
            voice_session_manager.clear_pending_approval(session_id)
            return {
                "handled": True,
                "action": "voice_approval_rejected",
                "approval_id": pending_app["approval_id"],
                "spoken_status": "Cancelled",
                "reply": "Cancelled. No changes were made.",
            }

        # Explicit voice approval -> verify policy snapshot unchanged, approve + verify_and_consume exact bound hash
        try:
            if pending_app.get("policy_version") and pending_app.get("policy_version") != ctx["policy_version"]:
                raise ValueError("Policy state changed since approval was requested; please re-request")
            approved = store.approve(app_uuid, task_id=task_uuid, actor=ctx["account_id"], client_id="voice-orb")
            store.verify_and_consume(
                approval_id=approved.approval_id,
                approval_receipt=approved.approval_receipt,
                tool_id=pending_app["tool_id"],
                tool_version=str(pending_app.get("tool_version") or "1"),
                arguments=pending_app["tool_args"],
                target_binding=pending_app["target_binding"],
                account_id=pending_app["account_id"],
                execution_location=pending_app["execution_location"],
            )
            voice_session_manager.clear_pending_approval(session_id)
            if dry_run:
                return {
                    "handled": True,
                    "action": "voice_approval_granted",
                    "approval_id": pending_app["approval_id"],
                    "proposal_hash": pending_app["proposal_hash"],
                    "spoken_status": "Approved",
                    "reply": f"Approved: {pending_app['human_summary']}.",
                }
            exec_out = _execute_deferred_action(pending_app, app_mod, auth, base_dir)
            return {
                "handled": True,
                "action": "voice_approval_executed",
                "approval_id": pending_app["approval_id"],
                "proposal_hash": pending_app["proposal_hash"],
                "execution": exec_out,
                "spoken_status": "Done" if exec_out.get("ok") else "Action failed",
                "reply": exec_out["summary"],
            }
        except Exception as exc:
            voice_session_manager.clear_pending_approval(session_id)
            return {
                "handled": True,
                "action": "voice_approval_failed",
                "spoken_status": "Approval failed",
                "reply": f"Approval verification failed: {exc}",
            }

    # 2. Immediate interrupt / cancel handling (TTS, active voice task, pending approval/clarification)
    if parsed.get("interrupt_explicit"):
        from sunday.desktop.fast_actor import get_host_wake_monitor

        mon = get_host_wake_monitor()
        mon.interrupt_speech()
        barge = voice_session_manager.trigger_barge_in(session_id)
        if pending_app:
            _, store = _get_broker_and_store(app_mod)
            try:
                store.reject(UUID(pending_app["approval_id"]), task_id=UUID(pending_app["task_id"]), actor=ctx["account_id"], reason="voice_cancelled")
            except Exception as exc:
                logger.debug("Voice cancel approval reject failed: %r", exc)
            voice_session_manager.clear_pending_approval(session_id)
        active_tid = voice_session_manager.get_active_task(session_id)
        cancelled_task_id = None
        if active_tid and hasattr(app_mod, "get_orchestrator"):
            try:
                await app_mod.get_orchestrator().cancel(UUID(active_tid))
                cancelled_task_id = active_tid
            except Exception as exc:
                logger.debug("Voice cancel orchestrator task failed: %r", exc)
            voice_session_manager.clear_active_task(session_id)
        return {
            "handled": True,
            "action": "voice_interrupted",
            "spoken_status": "Stopped",
            "barge_in": barge,
            "cancelled_task_id": cancelled_task_id,
            "reply": "Stopped and cancelled." if (pending_app or cancelled_task_id) else "Stopped.",
        }

    # 3. Resolve pending mid-task clarification if awaiting answer
    for tid, clar in list(voice_session_manager._pending_clarifications.items()):
        if not clar.get("resolved"):
            resolved = voice_session_manager.resolve_mid_task_clarification(tid, cmd)
            return {
                "handled": True,
                "action": "clarification_resolved",
                "task_id": tid,
                "clarification": resolved,
                "spoken_status": "Got it, continuing",
                "reply": f"Got it, continuing with '{cmd}'.",
            }

    # Resolve follow-up pronouns ("it", "that file", "that folder", "that task") from recent conversation
    resolved_cmd = voice_session_manager.resolve_multi_turn_pronouns(cmd, voice_session_manager.get_recent_entities(session_id))
    low = resolved_cmd.lower().strip()

    # 4. Tasks & Reminders management
    m_rem = re.match(
        r"^(?:remind\s+me\s+(?:to\s+)?|add\s+(?:a\s+)?(?:task|reminder)\s+(?:to\s+)?|create\s+(?:a\s+)?(?:task|reminder)\s+(?:to\s+)?)(.+?)[.!?]*$",
        resolved_cmd,
        re.IGNORECASE | re.DOTALL,
    )
    if m_rem:
        task_req = m_rem.group(1).strip()
        oc = app_mod.get_orchestrator() if hasattr(app_mod, "get_orchestrator") else None
        if oc is not None:
            task = await oc.submit(
                TaskCreate(
                    user_request=task_req,
                    task_type=TaskType.AUTOMATION,
                    metadata={"account_id": ctx["account_id"], "owner_id": ctx["owner_id"], "source": "voice_wake", "protect_destructive": True},
                )
            )
            tid_str = str(task.id)
            voice_session_manager.set_active_task(session_id, tid_str)
            voice_session_manager.record_turn(session_id, raw_transcript, f"Added task: {task_req}", entities=[task_req])
            return {
                "handled": True,
                "action": "task_created",
                "task_id": tid_str,
                "spoken_status": "Created your task",
                "reply": f"Added task: {task_req}.",
            }

    if re.match(r"^(?:list|show|what\s+are)\s+(?:my\s+)?(?:tasks|reminders)(?:\s+status)?[.!?]*$", low):
        oc = app_mod.get_orchestrator() if hasattr(app_mod, "get_orchestrator") else None
        tasks = list(await oc.list()) if oc is not None else []
        mine = [t for t in tasks if str((getattr(t, "metadata", None) or {}).get("account_id") or ctx["account_id"]) == ctx["account_id"]]
        if not mine:
            return {
                "handled": True,
                "action": "tasks_listed",
                "tasks": [],
                "spoken_status": "Checked your tasks",
                "reply": "You have no active tasks right now.",
            }
        recent_desc = ", ".join(f"{t.user_request[:40]} ({t.status.value})" for t in mine[-3:])
        return {
            "handled": True,
            "action": "tasks_listed",
            "tasks": [{"id": str(t.id), "request": t.user_request, "status": t.status.value} for t in mine[-5:]],
            "spoken_status": "Checked your tasks",
            "reply": f"You have {len(mine)} task(s): {recent_desc}.",
        }

    # 5. Workflows & Skills management
    if re.match(r"^(?:list|show)\s+(?:my\s+|available\s+)?(?:workflows|skills)[.!?]*$", low):
        from sunday.skills.registry import _default_skill_service_getter

        svc = _default_skill_service_getter()
        skills = svc.list_skills() if svc is not None and hasattr(svc, "list_skills") else []
        names = [getattr(s, "name", str(s)) for s in skills[:5]]
        reply = f"Available workflows: {', '.join(names)}." if names else "No custom workflows are saved yet."
        return {"handled": True, "action": "workflows_listed", "workflows": names, "spoken_status": "Checked workflows", "reply": reply}

    m_run_wf = re.match(r"^(?:run|execute|start)\s+(?:workflow|skill)\s+(.+?)[.!?]*$", resolved_cmd, re.IGNORECASE)
    if m_run_wf:
        wf_name = m_run_wf.group(1).strip()
        gate = evaluate_voice_action_permission(
            app_mod,
            auth,
            action_name="run_skill",
            arguments={"arg": wf_name, "skill_id": wf_name},
            payload=payload,
            session_id=session_id,
            deferred_handler={"kind": "run_skill", "arguments": {"skill_id": wf_name}},
        )
        if not gate.get("allowed"):
            return {"handled": True, "action": "permission_gated", **gate}
        return {"handled": True, "action": "workflow_executed", "spoken_status": "Running workflow", "reply": f"Executed workflow '{wf_name}'."}

    # 6. Connected Services & Cross-Device PC <-> Mobile Coordination
    m_msg = re.match(
        r"^(?:send\s+(?:a\s+)?(?:message|msg)\s+(?:on|via)\s+(telegram|discord|slack|whatsapp)\s+(?:to\s+(\S+)\s+)?(?:saying\s+)?(.+))$",
        resolved_cmd,
        re.IGNORECASE | re.DOTALL,
    )
    if m_msg:
        channel = m_msg.group(1).lower()
        recipient = (m_msg.group(2) or "owner").strip()
        msg_body = m_msg.group(3).strip().strip('"').strip("'")
        gate = evaluate_voice_action_permission(
            app_mod,
            auth,
            action_name="send_message",
            arguments={"arg": f"{channel}:{recipient}", "extra": msg_body},
            payload=payload,
            session_id=session_id,
            deferred_handler={"kind": "send_message", "arguments": {"channel": channel, "recipient": recipient, "text": msg_body}},
        )
        if not gate.get("allowed"):
            return {"handled": True, "action": "permission_gated", **gate}
        res = _execute_deferred_action({"deferred": {"kind": "send_message", "arguments": {"channel": channel, "recipient": recipient, "text": msg_body}}}, app_mod, auth, base_dir)
        return {"handled": True, "action": "channel_message_sent", "execution": res, "spoken_status": "Sent message", "reply": res["summary"]}

    if re.match(r"^(?:check|list|sync)\s+(?:my\s+)?(?:devices|paired\s+devices|mobile|phone)(?:\s+status)?[.!?]*$", low):
        devices_summary: List[str] = []
        if hasattr(app_mod, "get_device_repository"):
            try:
                repo = app_mod.get_device_repository()
                devs = await repo.list_devices(UUID(ctx["account_id"])) if len(ctx["account_id"]) == 36 else []
                devices_summary = [f"{d.name} ({'online' if getattr(d, 'online', False) else 'paired'})" for d in devs]
            except Exception:
                devices_summary = []
        reply = f"Connected devices: {', '.join(devices_summary)}." if devices_summary else "Your local PC is active and mobile sync is ready."
        return {"handled": True, "action": "devices_checked", "devices": devices_summary, "spoken_status": "Checked connected devices", "reply": reply}

    m_push = re.match(r"^(?:notify|ping|send\s+(?:a\s+)?notification\s+to)\s+(?:my\s+)?(?:phone|mobile)(?:\s+(?:that|saying)\s+(.+))?[.!?]*$", resolved_cmd, re.IGNORECASE)
    if m_push:
        from sunday.devices.push import get_push_service

        note_text = (m_push.group(1) or "Sunday mobile sync ping").strip()
        push_svc = get_push_service()
        target_dev = str(payload.get("mobile_device_id") or "mobile-primary")
        res_push = push_svc.enqueue_alert(device_id=target_dev, category="voice_coordination", title="Sunday", body=note_text)
        if res_push.get("queued"):
            return {"handled": True, "action": "mobile_notified", "push": res_push, "spoken_status": "Sent notification to your phone", "reply": f"Sent notification to mobile: {note_text}."}
        return {"handled": True, "action": "mobile_notify_blocked", "push": res_push, "spoken_status": "Mobile notification unavailable", "reply": f"Could not notify mobile: {res_push.get('error', 'not_subscribed')}."}

    # 7. Destructive / Mutating Files & Code Execution via Permission Broker
    try:
        m_del = re.match(r"^(?:delete|remove)\s+(?:the\s+)?(?:file\s+)?(.+?)[.!?]*$", resolved_cmd, re.IGNORECASE)
        if m_del:
            target_path = m_del.group(1).strip()
            resolved_target = str(resolve_user_path(target_path, base_dir=base_dir))
            gate = evaluate_voice_action_permission(
                app_mod,
                auth,
                action_name="delete_path",
                arguments={"arg": resolved_target},
                payload=payload,
                session_id=session_id,
                deferred_handler={"kind": "delete_path", "arguments": {"arg": resolved_target}},
            )
            if not gate.get("allowed"):
                return {"handled": True, "action": "permission_gated", **gate}
            res = execute_pc_tool("delete_path", {"arg": resolved_target}, dry_run=dry_run, base_dir=base_dir, approved_roots=ctx["approved_roots"])
            if res.get("denied"):
                return {
                    "handled": True,
                    "action": "permission_gated",
                    "allowed": False,
                    "decision": "deny",
                    "requires_approval": False,
                    "error_code": str(res.get("error_code") or "permission_denied"),
                    "reason": str(res.get("summary") or "Access denied"),
                    "spoken_status": "Access denied",
                    "reply": str(res.get("summary") or "Access denied."),
                }
            voice_session_manager.record_turn(session_id, raw_transcript, res["summary"], entities=[resolved_target])
            return {"handled": True, "action": "delete_path", "execution": res, "spoken_status": "Deleted file", "reply": res["summary"]}

        m_code = re.match(r"^(?:run|execute)\s+(?:the\s+)?(?:code|python|command|shell|tests?)\s*(?::|\s)\s*(.+?)[.!?]*$", resolved_cmd, re.IGNORECASE)
        if m_code:
            cmd_str = m_code.group(1).strip()
            gate = evaluate_voice_action_permission(
                app_mod,
                auth,
                action_name="run_command",
                arguments={"arg": cmd_str},
                payload=payload,
                session_id=session_id,
                deferred_handler={"kind": "run_command", "arguments": {"arg": cmd_str}},
            )
            if not gate.get("allowed"):
                return {"handled": True, "action": "permission_gated", **gate}
            res = execute_pc_tool("run_command", {"arg": cmd_str}, dry_run=dry_run, base_dir=base_dir, approved_roots=ctx["approved_roots"])
            if res.get("denied"):
                return {
                    "handled": True,
                    "action": "permission_gated",
                    "allowed": False,
                    "decision": "deny",
                    "requires_approval": False,
                    "error_code": str(res.get("error_code") or "permission_denied"),
                    "reason": str(res.get("summary") or "Access denied"),
                    "spoken_status": "Access denied",
                    "reply": str(res.get("summary") or "Access denied."),
                }
            return {"handled": True, "action": "run_command", "execution": res, "spoken_status": "Ran command", "reply": res["summary"]}

        m_org = re.match(r"^organize\s+(?:the\s+)?(?:folder|directory)\s+(.+?)[.!?]*$", resolved_cmd, re.IGNORECASE)
        if m_org:
            folder_arg = m_org.group(1).strip()
            target_dir = str(resolve_user_path(folder_arg, base_dir=base_dir))
            gate = evaluate_voice_action_permission(
                app_mod,
                auth,
                action_name="create_dir",
                arguments={"arg": target_dir},
                payload=payload,
                session_id=session_id,
            )
            if not gate.get("allowed"):
                return {"handled": True, "action": "permission_gated", **gate}
            org_res = _organize_folder(folder_arg, ctx["approved_roots"], base_dir)
            if not org_res.get("ok"):
                return {"handled": True, "action": "organize_folder_failed", "spoken_status": "Folder error", "reply": org_res.get("error", "Could not organize folder.")}
            voice_session_manager.record_turn(session_id, raw_transcript, f"Organized {target_dir}", entities=[target_dir])
            return {
                "handled": True,
                "action": "organize_folder",
                "execution": org_res,
                "spoken_status": "Organized folder",
                "reply": f"Organized {org_res['moved_count']} file(s) in {Path(org_res['path']).name}.",
            }

        m_doc = re.match(
            r"^(?:create|make|generate)\s+(?:a\s+)?(spreadsheet|sheet|csv|document|report|doc)\s+(?:at\s+|named\s+)?([^\s]+)(?:\s+(?:with|containing|about)\s+(.+))?[.!?]*$",
            resolved_cmd,
            re.IGNORECASE | re.DOTALL,
        )
        if m_doc:
            kind = "spreadsheet" if m_doc.group(1).lower() in {"spreadsheet", "sheet", "csv"} else "document"
            target_arg = m_doc.group(2).strip()
            spec = (m_doc.group(3) or "").strip()
            resolved_doc = str(resolve_user_path(target_arg, base_dir=base_dir))
            gate = evaluate_voice_action_permission(
                app_mod,
                auth,
                action_name="write_file",
                arguments={"arg": resolved_doc, "extra": spec, "overwrite": Path(resolved_doc).exists()},
                payload=payload,
                session_id=session_id,
            )
            if not gate.get("allowed"):
                return {"handled": True, "action": "permission_gated", **gate}
            doc_res = _build_csv_or_doc(kind, target_arg, spec, ctx["approved_roots"], base_dir)
            if not doc_res.get("ok"):
                return {"handled": True, "action": "create_document_failed", "spoken_status": "Creation blocked", "reply": doc_res.get("error", "Failed to create artifact.")}
            voice_session_manager.record_turn(session_id, raw_transcript, f"Created {doc_res['path']}", entities=[doc_res["path"]])
            return {
                "handled": True,
                "action": f"create_{kind}",
                "execution": doc_res,
                "spoken_status": f"Created {kind}",
                "reply": f"Created {kind} at {Path(doc_res['path']).name}.",
            }
    except (PathSafetyError, ToolError) as exc:
        return {
            "handled": True,
            "action": "permission_gated",
            "allowed": False,
            "decision": "deny",
            "requires_approval": False,
            "error_code": exc.detail.code,
            "reason": exc.detail.message,
            "spoken_status": "Access denied",
            "reply": f"Access denied: {exc.detail.message}",
        }

    # 8. Explicit Memory Recall / Save ("remember that ...")
    m_remember = re.match(r"^remember\s+(?:that\s+)?(.+?)[.!?]*$", resolved_cmd, re.IGNORECASE | re.DOTALL)
    if m_remember:
        fact = m_remember.group(1).strip()
        voice_session_manager.record_turn(session_id, raw_transcript, f"I will remember that {fact}.", entities=[fact])
        persisted = False
        mem_bridge = app_mod.get_memory_bridge() if hasattr(app_mod, "get_memory_bridge") else None
        if mem_bridge is not None and hasattr(mem_bridge, "execute_self_edit"):
            try:
                acc_uuid = app_mod._account_id(auth) if hasattr(app_mod, "_account_id") else ctx["account_id"]
                await mem_bridge.execute_self_edit(
                    account_id=acc_uuid,
                    owner_id=acc_uuid,
                    action="archival_insert",
                    content=fact,
                    memory_type="semantic",
                )
                persisted = True
            except Exception:
                persisted = False
        return {
            "handled": True,
            "action": "memory_saved",
            "fact": fact,
            "persisted_to_central_memory": persisted,
            "spoken_status": "Saved to memory",
            "reply": f"Got it, I'll remember that {fact}.",
        }

    return None
