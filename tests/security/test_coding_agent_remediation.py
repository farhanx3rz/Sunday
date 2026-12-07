"""Security and durability tests for Phase 2 coding-agent isolation."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
import pytest

from sunday.cognition.coding_sandbox import DockerCodingSandbox, SandboxUnavailableError
from sunday.coding_orchestrator import CodingWorkspaceOrchestrator, GitWorktreeManager
from sunday.coding_orchestrator.orchestrator import build_minimal_coding_env, redact_coding_output
from sunday.coding_orchestrator.store import CodingWorkspaceStore
from sunday.coding_orchestrator.worktrees import DirtyWorktreeError, WorktreeIsolationError


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "t@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "T"], check=True, capture_output=True)
    (repo_dir / "app.py").write_text("print('ok')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "app.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)


def test_worktree_failure_never_launches_in_original_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = CodingWorkspaceStore(tmp_path / "coding.db")
    orch = CodingWorkspaceOrchestrator(store=store, approved_roots=[str(tmp_path)])

    # Non-git dir with use_worktrees=True must fail closed
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(WorktreeIsolationError):
        orch.create_workspace(name="FailNonGit", repo_path=str(plain), account_id="acct-1", use_worktrees=True)

    # Git worktree add error must fail closed and never create a workspace pointing to live repo
    def _boom(*args, **kwargs):
        raise WorktreeIsolationError("simulated worktree failure")

    monkeypatch.setattr(orch._worktrees, "create_worktree", _boom)
    with pytest.raises(WorktreeIsolationError):
        orch.create_workspace(name="FailWT", repo_path=str(repo), account_id="acct-1", use_worktrees=True)
    assert orch.list_workspaces(account_id="acct-1") == []


def test_worktree_cleanup_blocks_root_and_dirty_worktrees(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    mgr = GitWorktreeManager()
    sandbox_root = repo / ".sunday_worktrees" / "ws1"
    wt = mgr.create_worktree(repo, "sunday/ws1/p1", sandbox_root / "p1", sandbox_root=sandbox_root)

    # Removing sandbox_root itself must be rejected
    with pytest.raises(WorktreeIsolationError):
        mgr.remove_worktree(repo, sandbox_root, sandbox_root=sandbox_root)

    # Dirty worktree must be preserved unless force_dirty=True
    (Path(wt.worktree_path) / "uncommitted.txt").write_text("important work", encoding="utf-8")
    with pytest.raises(DirtyWorktreeError):
        mgr.remove_worktree(repo, wt.worktree_path, sandbox_root=sandbox_root, force_dirty=False)
    assert Path(wt.worktree_path).exists()

    assert mgr.remove_worktree(repo, wt.worktree_path, sandbox_root=sandbox_root, force_dirty=True) is True


def test_minimal_subprocess_env_excludes_secrets_and_redacts_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-openai-99999")
    monkeypatch.setenv("SUNDAY_SECRET_KEY", "super-secret-signing-key")
    monkeypatch.setenv("SUNDAY_PROVENANCE_SECRET", "prov-secret-123")

    env = build_minimal_coding_env(backend_root="/tmp/backend")
    assert "OPENAI_API_KEY" not in env
    assert "SUNDAY_SECRET_KEY" not in env
    assert "SUNDAY_PROVENANCE_SECRET" not in env
    assert env.get("PYTHONNOUSERSITE") == "1"

    redacted = redact_coding_output("Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.aaa.bbb")
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in redacted


def test_docker_sandbox_unavailable_fails_closed_and_ownership_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = CodingWorkspaceStore(tmp_path / "coding.db")
    orch = CodingWorkspaceOrchestrator(
        store=store,
        approved_roots=[str(tmp_path)],
        sandbox_mode="docker",
        allow_unsandboxed_local=False,
    )
    ws = orch.create_workspace(
        name="DockerWS",
        repo_path=str(repo),
        account_id="acct-a",
        use_worktrees=True,
        panes_spec=[{"pane_id": "p1", "title": "P1", "cli_id": "sunday_native"}],
    )

    # Cross-account access denied
    with pytest.raises(PermissionError):
        orch.dispatch(workspace_id=ws.workspace_id, request_id="r1", prompt="hi", account_id="acct-b")
    with pytest.raises(PermissionError):
        orch.get_pane_output(ws.workspace_id, "p1", account_id="acct-b")

    # Docker unavailable -> fail closed with SandboxUnavailableError
    monkeypatch.setattr(DockerCodingSandbox, "check_available", staticmethod(lambda timeout_s=2.0: (False, "no docker")))
    with pytest.raises(SandboxUnavailableError, match="sandbox_unavailable"):
        orch.dispatch(workspace_id=ws.workspace_id, request_id="r2", prompt="hi", account_id="acct-a")

    # Restart recovery marks stale running panes as interrupted and preserves receipts
    ws.panes["p1"].status = "running"
    ws.panes["p1"].pid = 99999999
    store.save_workspace(ws)
    orch_restarted = CodingWorkspaceOrchestrator(store=store, approved_roots=[str(tmp_path)])
    reloaded = orch_restarted.get_pane_output(ws.workspace_id, "p1", account_id="acct-a")
    assert reloaded["status"] == "interrupted"

    orch_restarted.delete_workspace(ws.workspace_id, cleanup_worktrees=True, account_id="acct-a", force_dirty=True)
