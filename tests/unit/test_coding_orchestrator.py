"""Tests for Sunday's multi-agent coding CLI orchestrator and Git worktree isolation (Pillar 3)."""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from sunday.coding_orchestrator import CodingWorkspaceOrchestrator, GitWorktreeManager
from sunday.core.security import require_auth


def _init_temp_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Tester"], check=True, capture_output=True)
    (repo_dir / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)


def test_git_worktree_lifecycle_and_parallel_dispatch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_temp_git_repo(repo)

    orch = CodingWorkspaceOrchestrator()
    clis = orch.detect_installed_clis()
    assert any(c.cli_id == "antigravity" for c in clis)
    assert any(c.cli_id == "sunday_native" and c.installed for c in clis)

    # Non-git directory workspace creation succeeds when use_worktrees=False (use_worktrees=True fails closed)
    non_git = tmp_path / "plain_dir"
    non_git.mkdir(parents=True, exist_ok=True)
    direct_ws = orch.create_workspace(
        name="Plain Folder",
        repo_path=str(non_git),
        account_id="acct-dev",
        use_worktrees=False,
    )
    assert len(direct_ws.panes) == 2
    assert direct_ws.panes["pane-1"].cwd == str(non_git.resolve())
    assert orch.delete_workspace(direct_ws.workspace_id, cleanup_worktrees=True) is True

    ws = orch.create_workspace(
        name="Two-Pane Test",
        repo_path=str(repo),
        account_id="acct-dev",
        use_worktrees=True,
        panes_spec=[
            {"pane_id": "pane-a", "title": "Worker A", "cli_id": "sunday_native"},
            {"pane_id": "pane-b", "title": "Worker B", "cli_id": "sunday_native"},
        ],
    )
    assert len(ws.panes) == 2
    assert ws.panes["pane-a"].worktree is not None
    assert Path(ws.panes["pane-a"].cwd).is_dir()
    assert ws.panes["pane-a"].cwd != ws.panes["pane-b"].cwd

    # Real Git worktree list verifies both isolated branches exist
    wt_mgr = GitWorktreeManager()
    wts = wt_mgr.list_worktrees(repo)
    assert len(wts) >= 3  # main + 2 panes

    # Dispatch parallel brief and verify real stdout capture
    receipt = orch.dispatch(
        workspace_id=ws.workspace_id,
        request_id="req-unique-1",
        prompt="Audit module boundaries",
        wait=True,
    )
    assert receipt.replayed is False
    assert set(receipt.dispatched_pane_ids) == {"pane-a", "pane-b"}

    out_a = orch.get_pane_output(ws.workspace_id, "pane-a")
    out_b = orch.get_pane_output(ws.workspace_id, "pane-b")
    assert out_a["status"] == "completed"
    assert out_b["status"] == "completed"
    assert any("Audit module boundaries" in line for line in out_a["lines"])
    assert any("pane-a" in line for line in out_a["lines"])
    assert any("pane-b" in line for line in out_b["lines"])

    # Durable request_id replay does not re-dispatch
    replay = orch.dispatch(
        workspace_id=ws.workspace_id,
        request_id="req-unique-1",
        prompt="Audit module boundaries",
        wait=True,
    )
    assert replay.replayed is True
    assert replay.dispatched_pane_ids == receipt.dispatched_pane_ids

    assert orch.delete_workspace(ws.workspace_id, cleanup_worktrees=True) is True
    assert not Path(ws.panes["pane-a"].cwd).exists()


def test_orchestrator_rest_endpoints(tmp_path: Path) -> None:
    repo = tmp_path / "api_repo"
    _init_temp_git_repo(repo)
    app_mod = importlib.import_module("sunday.api.app")
    old = app_mod.app.dependency_overrides.get(require_auth)
    app_mod.app.dependency_overrides[require_auth] = lambda: {"sub": "orch-owner", "account_id": "orch-owner"}
    try:
        with TestClient(app_mod.app) as client:
            clis = client.get("/orchestrator/clis")
            assert clis.status_code == 200
            cli_body = clis.json()
            assert any(c["cli_id"] == "sunday_native" for c in cli_body["clis"])
            assert any(c["cli_id"] == "antigravity" for c in cli_body["clis"])
            assert "default_repo_path" in cli_body

            created = client.post(
                "/orchestrator/workspaces",
                json={
                    "name": "API Sprint",
                    "repo_path": str(repo),
                    "use_worktrees": True,
                    "panes": [
                        {"pane_id": "p1", "title": "Pane 1", "cli_id": "sunday_native"},
                        {"pane_id": "p2", "title": "Pane 2", "cli_id": "sunday_native"},
                    ],
                },
            )
            assert created.status_code == 200
            ws_id = created.json()["workspace"]["workspace_id"]

            disp = client.post(
                f"/orchestrator/workspaces/{ws_id}/dispatch",
                json={"request_id": "api-req-1", "prompt": "Check tests", "wait": True},
            )
            assert disp.status_code == 200
            assert disp.json()["replayed"] is False

            out = client.get(f"/orchestrator/workspaces/{ws_id}/panes/p1/output")
            assert out.status_code == 200
            assert out.json()["status"] == "completed"

            deleted = client.delete(f"/orchestrator/workspaces/{ws_id}")
            assert deleted.status_code == 200
            assert deleted.json()["deleted"] is True
    finally:
        if old is None:
            app_mod.app.dependency_overrides.pop(require_auth, None)
        else:
            app_mod.app.dependency_overrides[require_auth] = old
