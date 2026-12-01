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

    def to_dict(self) -> Dict[str, Any]:
        return {
            "repo_path": self.repo_path,
            "worktree_path": self.worktree_path,
            "branch_name": self.branch_name,
            "created_at": self.created_at,
        }


@dataclass
class WorkspacePane:
    """Isolated execution pane running a coding CLI or Sunday native worker."""

    pane_id: str
    workspace_id: str
    title: str
    cli_id: str
    cwd: str
    worktree: Optional[WorktreeRecord] = None
    status: str = "idle"  # "idle" | "running" | "completed" | "failed" | "stopped"
    last_request_id: Optional[str] = None
    last_prompt: Optional[str] = None
    exit_code: Optional[int] = None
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
            "output_tail": list(self.output_lines)[-20:],
        }


@dataclass
class WorkspaceSession:
    """Multi-pane coding workspace session."""

    workspace_id: str
    name: str
    repo_path: str
    account_id: str
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    panes: Dict[str, WorkspacePane] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "name": self.name,
            "repo_path": self.repo_path,
            "account_id": self.account_id,
            "created_at": self.created_at,
            "panes": [p.to_dict() for p in self.panes.values()],
        }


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
