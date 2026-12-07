"""Data models for Sunday's multi-agent coding CLI workspace & Git worktree orchestrator."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional


@dataclass(frozen=True)
class AgentCLIProfile:
    """Detected or configured coding CLI agent."""

    cli_id: str
    display_name: str
    executable: str
    installed: bool
    resolved_path: Optional[str] = None
    supports_prompt_arg: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cli_id": self.cli_id,
            "display_name": self.display_name,
            "executable": self.executable,
            "installed": self.installed,
            "resolved_path": self.resolved_path,
            "supports_prompt_arg": self.supports_prompt_arg,
        }


@dataclass
class WorktreeRecord:
    """Git worktree bound to an orchestrator pane."""

    repo_path: str
    worktree_path: str
    branch_name: str
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    base_commit_sha: Optional[str] = None
    result_commit_sha: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "repo_path": self.repo_path,
            "worktree_path": self.worktree_path,
            "branch_name": self.branch_name,
            "created_at": self.created_at,
            "base_commit_sha": self.base_commit_sha,
            "result_commit_sha": self.result_commit_sha,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorktreeRecord":
        return cls(
            repo_path=str(data["repo_path"]),
            worktree_path=str(data["worktree_path"]),
            branch_name=str(data["branch_name"]),
            created_at=str(data.get("created_at") or datetime.now(timezone.utc).isoformat()),
            base_commit_sha=data.get("base_commit_sha"),
            result_commit_sha=data.get("result_commit_sha"),
        )


@dataclass
class WorkspacePane:
    """Isolated execution pane running a coding CLI or Sunday native worker."""

    pane_id: str
    workspace_id: str
    title: str
    cli_id: str
    cwd: str
    worktree: Optional[WorktreeRecord] = None
    status: str = "idle"  # "idle" | "running" | "completed" | "failed" | "stopped" | "interrupted"
    last_request_id: Optional[str] = None
    last_prompt: Optional[str] = None
    exit_code: Optional[int] = None
    pid: Optional[int] = None
    error: Optional[str] = None
    output_lines: Deque[str] = field(default_factory=lambda: deque(maxlen=500))
    custom_command: Optional[List[str]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pane_id": self.pane_id,
            "workspace_id": self.workspace_id,
            "title": self.title,
            "cli_id": self.cli_id,
            "cwd": self.cwd,
            "worktree": self.worktree.to_dict() if self.worktree else None,
            "status": self.status,
            "last_request_id": self.last_request_id,
            "last_prompt": self.last_prompt,
            "exit_code": self.exit_code,
            "pid": self.pid,
            "error": self.error,
            "output_tail": list(self.output_lines)[-20:],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorkspacePane":
        wt_raw = data.get("worktree")
        return cls(
            pane_id=str(data["pane_id"]),
            workspace_id=str(data["workspace_id"]),
            title=str(data.get("title") or data["pane_id"]),
            cli_id=str(data.get("cli_id") or "sunday_native"),
            cwd=str(data.get("cwd") or ""),
            worktree=WorktreeRecord.from_dict(wt_raw) if isinstance(wt_raw, dict) else None,
            status=str(data.get("status") or "idle"),
            last_request_id=data.get("last_request_id"),
            last_prompt=data.get("last_prompt"),
            exit_code=data.get("exit_code"),
            pid=data.get("pid"),
            error=data.get("error"),
            output_lines=deque(list(data.get("output_tail") or []), maxlen=500),
            custom_command=list(data["custom_command"]) if isinstance(data.get("custom_command"), list) else None,
        )


@dataclass
class WorkspaceSession:
    """Multi-pane coding workspace session."""

    workspace_id: str
    name: str
    repo_path: str
    account_id: str
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    sandbox_mode: str = "governed_local"
    panes: Dict[str, WorkspacePane] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "name": self.name,
            "repo_path": self.repo_path,
            "account_id": self.account_id,
            "created_at": self.created_at,
            "sandbox_mode": self.sandbox_mode,
            "panes": [p.to_dict() for p in self.panes.values()],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorkspaceSession":
        panes_map: Dict[str, WorkspacePane] = {}
        for p_raw in data.get("panes") or []:
            if isinstance(p_raw, dict):
                pane = WorkspacePane.from_dict(p_raw)
                panes_map[pane.pane_id] = pane
        return cls(
            workspace_id=str(data["workspace_id"]),
            name=str(data.get("name") or ""),
            repo_path=str(data.get("repo_path") or ""),
            account_id=str(data.get("account_id") or "default"),
            created_at=str(data.get("created_at") or datetime.now(timezone.utc).isoformat()),
            sandbox_mode=str(data.get("sandbox_mode") or "governed_local"),
            panes=panes_map,
        )


@dataclass
class DispatchResult:
    """Durable receipt for a prompt dispatch into one or more panes."""

    request_id: str
    workspace_id: str
    dispatched_pane_ids: List[str]
    replayed: bool = False
    status: str = "dispatched"
    errors: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "workspace_id": self.workspace_id,
            "dispatched_pane_ids": list(self.dispatched_pane_ids),
            "replayed": self.replayed,
            "status": self.status,
            "errors": dict(self.errors),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DispatchResult":
        return cls(
            request_id=str(data["request_id"]),
            workspace_id=str(data["workspace_id"]),
            dispatched_pane_ids=list(data.get("dispatched_pane_ids") or []),
            replayed=bool(data.get("replayed", False)),
            status=str(data.get("status") or "dispatched"),
            errors=dict(data.get("errors") or {}),
        )
