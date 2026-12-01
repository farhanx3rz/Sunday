"""Multi-agent coding CLI orchestration & isolated Git worktree runtime."""

from .models import AgentCLIProfile, DispatchResult, WorkspacePane, WorkspaceSession, WorktreeRecord
from .orchestrator import CodingWorkspaceOrchestrator, get_coding_orchestrator
from .worktrees import GitWorktreeError, GitWorktreeManager

__all__ = [
    "AgentCLIProfile",
    "CodingWorkspaceOrchestrator",
    "DispatchResult",
    "GitWorktreeError",
    "GitWorktreeManager",
    "WorkspacePane",
    "WorkspaceSession",
    "WorktreeRecord",
    "get_coding_orchestrator",
]
