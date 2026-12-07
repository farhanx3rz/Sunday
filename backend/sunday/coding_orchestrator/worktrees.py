"""Safe Git worktree creation, listing, diff-stat, and cleanup manager."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from .models import WorktreeRecord

_SAFE_BRANCH_RE = re.compile(r"^[a-zA-Z0-9._/-]{1,80}$")
_SAFE_GIT_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
)


def _safe_git_env() -> Dict[str, str]:
    """Minimal allowlisted environment for Git subprocesses (no API keys or secrets)."""
    env = {k: os.environ[k] for k in _SAFE_GIT_ENV_KEYS if k in os.environ and os.environ[k]}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


class GitWorktreeError(RuntimeError):
    """Raised when a Git worktree operation fails or violates path safety."""


class WorktreeIsolationError(GitWorktreeError):
    """Raised when isolated Git worktree creation or boundary enforcement fails."""


class DirtyWorktreeError(GitWorktreeError):
    """Raised when refusing to force-remove a dirty worktree containing uncommitted changes."""


class GitWorktreeManager:
    """Manages isolated Git worktrees per coding agent pane."""

    @staticmethod
    def _validate_branch_name(branch_name: str) -> str:
        clean = (branch_name or "").strip()
        if not clean or ".." in clean or clean.startswith("-") or not _SAFE_BRANCH_RE.match(clean):
            raise GitWorktreeError(f"Unsafe or invalid branch name: {branch_name!r}")
        return clean

    @staticmethod
    def _run_git(repo_path: Path, args: List[str]) -> subprocess.CompletedProcess[str]:
        kwargs: Dict[str, object] = {
            "capture_output": True,
            "text": True,
            "timeout": 30,
            "check": False,
            "env": _safe_git_env(),
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.run(["git", "-C", str(repo_path), *args], **kwargs)  # type: ignore[arg-type]

    def resolve_git_toplevel(self, repo_path: str | Path) -> Path:
        """Resolve the authoritative Git repository top-level directory (supports .git dir, .git file, and subdirs)."""
        repo = Path(repo_path).resolve()
        if not repo.is_dir():
            raise WorktreeIsolationError(f"Repository path does not exist: {repo}")
        proc = self._run_git(repo, ["rev-parse", "--show-toplevel"])
        if proc.returncode != 0 or not proc.stdout.strip():
            raise WorktreeIsolationError(f"Repository path is not a valid git repository: {repo}")
        return Path(proc.stdout.strip()).resolve()

    def get_head_commit(self, path: str | Path) -> Optional[str]:
        target = Path(path).resolve()
        if not target.is_dir():
            return None
        proc = self._run_git(target, ["rev-parse", "HEAD"])
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
        return None

    def is_dirty(self, worktree_path: str | Path) -> bool:
        wt = Path(worktree_path).resolve()
        if not wt.is_dir():
            return False
        proc = self._run_git(wt, ["status", "--porcelain"])
        return proc.returncode == 0 and bool(proc.stdout.strip())

    def create_worktree(
        self,
        repo_path: str | Path,
        branch_name: str,
        target_dir: str | Path,
        *,
        sandbox_root: str | Path | None = None,
    ) -> WorktreeRecord:
        repo = self.resolve_git_toplevel(repo_path)
        branch = self._validate_branch_name(branch_name)

        if ".." in Path(target_dir).parts:
            raise WorktreeIsolationError(f"Path traversal not permitted in target_dir: {target_dir}")
        target = Path(target_dir).resolve()
        root_bound = Path(sandbox_root).resolve() if sandbox_root is not None else (repo / ".sunday_worktrees").resolve()
        if target == root_bound or not target.is_relative_to(root_bound):
            raise WorktreeIsolationError(f"Worktree target '{target}' must stay strictly inside '{root_bound}'")
        target.parent.mkdir(parents=True, exist_ok=True)

        base_sha = self.get_head_commit(repo)
        # Create or attach worktree branch
        proc = self._run_git(repo, ["worktree", "add", "-b", branch, str(target)])
        if proc.returncode != 0:
            # Retry without -b in case branch already exists
            proc2 = self._run_git(repo, ["worktree", "add", str(target), branch])
            if proc2.returncode != 0:
                raise WorktreeIsolationError(
                    f"git worktree add failed: {(proc2.stderr or proc.stderr or '').strip()}"
                )
        return WorktreeRecord(
            repo_path=str(repo),
            worktree_path=str(target),
            branch_name=branch,
            base_commit_sha=base_sha,
            result_commit_sha=self.get_head_commit(target),
        )

    def list_worktrees(self, repo_path: str | Path) -> List[Dict[str, str]]:
        repo = Path(repo_path).resolve()
        proc = self._run_git(repo, ["worktree", "list", "--porcelain"])
        if proc.returncode != 0:
            return []
        records: List[Dict[str, str]] = []
        current: Dict[str, str] = {}
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                if current:
                    records.append(current)
                    current = {}
                continue
            if line.startswith("worktree "):
                current["worktree_path"] = line[len("worktree ") :].strip()
            elif line.startswith("HEAD "):
                current["head"] = line[len("HEAD ") :].strip()
            elif line.startswith("branch "):
                current["branch"] = line[len("branch ") :].strip()
        if current:
            records.append(current)
        return records

    def get_worktree_diff_stat(self, worktree_path: str | Path) -> Dict[str, str]:
        wt = Path(worktree_path).resolve()
        if not wt.is_dir():
            return {"status": "", "diff_stat": ""}
        status_proc = self._run_git(wt, ["status", "--short"])
        diff_proc = self._run_git(wt, ["diff", "--stat"])
        return {
            "status": status_proc.stdout.strip(),
            "diff_stat": diff_proc.stdout.strip(),
        }

    def remove_worktree(
        self,
        repo_path: str | Path,
        worktree_path: str | Path,
        *,
        sandbox_root: str | Path | None = None,
        force_dirty: bool = False,
    ) -> bool:
        repo = Path(repo_path).resolve()
        wt = Path(worktree_path).resolve()
        effective_sandbox = (
            Path(sandbox_root).resolve()
            if sandbox_root is not None
            else (repo / ".sunday_worktrees").resolve()
        )
        if wt == effective_sandbox or not wt.is_relative_to(effective_sandbox):
            raise WorktreeIsolationError(f"Refusing to remove worktree outside '{effective_sandbox}': {wt}")
        if wt.exists() and not force_dirty and self.is_dirty(wt):
            raise DirtyWorktreeError(f"Refusing to delete dirty worktree with uncommitted changes: {wt}")
        args = ["worktree", "remove", "--force", str(wt)] if force_dirty else ["worktree", "remove", str(wt)]
        proc = self._run_git(repo, args)
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
        self._run_git(repo, ["worktree", "prune"])
        return proc.returncode == 0 or not wt.exists()
