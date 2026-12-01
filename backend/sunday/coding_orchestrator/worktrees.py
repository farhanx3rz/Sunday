"""Safe Git worktree creation, listing, diff-stat, and cleanup manager."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List

from .models import WorktreeRecord

_SAFE_BRANCH_RE = re.compile(r"^[a-zA-Z0-9._/-]{1,80}$")


class GitWorktreeError(RuntimeError):
    """Raised when a Git worktree operation fails or violates path safety."""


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
        return subprocess.run(
            ["git", "-C", str(repo_path), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def create_worktree(
        self,
        repo_path: str | Path,
        branch_name: str,
        target_dir: str | Path,
        *,
        sandbox_root: str | Path | None = None,
    ) -> WorktreeRecord:
        repo = Path(repo_path).resolve()
        if not (repo / ".git").exists() or not repo.is_dir():
            raise GitWorktreeError(f"Repository path is not a valid git repository: {repo}")
        branch = self._validate_branch_name(branch_name)

        target = Path(target_dir).resolve()
        # Prevent path traversal escaping sandbox
        if ".." in Path(target_dir).parts:
            raise GitWorktreeError(f"Path traversal not permitted in target_dir: {target_dir}")
        root_bound = Path(sandbox_root).resolve() if sandbox_root is not None else (repo / ".sunday_worktrees").resolve()
        if not target.is_relative_to(root_bound):
            raise GitWorktreeError(f"Worktree target '{target}' must stay inside '{root_bound}'")
        target.parent.mkdir(parents=True, exist_ok=True)

        # Create or attach worktree branch
        proc = self._run_git(repo, ["worktree", "add", "-b", branch, str(target)])
        if proc.returncode != 0:
            # Retry without -b in case branch already exists
            proc2 = self._run_git(repo, ["worktree", "add", str(target), branch])
            if proc2.returncode != 0:
                raise GitWorktreeError(
                    f"git worktree add failed: {(proc2.stderr or proc.stderr or '').strip()}"
                )
        return WorktreeRecord(
            repo_path=str(repo),
            worktree_path=str(target),
            branch_name=branch,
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

    def remove_worktree(self, repo_path: str | Path, worktree_path: str | Path) -> bool:
        repo = Path(repo_path).resolve()
        wt = Path(worktree_path).resolve()
        sandbox_root = (repo / ".sunday_worktrees").resolve()
        if not wt.is_relative_to(sandbox_root):
            raise GitWorktreeError(f"Refusing to remove worktree outside '{sandbox_root}': {wt}")
        proc = self._run_git(repo, ["worktree", "remove", "--force", str(wt)])
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
        self._run_git(repo, ["worktree", "prune"])
        return proc.returncode == 0 or not wt.exists()
