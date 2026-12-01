"""Multi-agent coding CLI orchestrator with side-by-side panes, Git worktrees, and durable dispatch isolation."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import AgentCLIProfile, DispatchResult, WorkspacePane, WorkspaceSession, WorktreeRecord
from .worktrees import GitWorktreeManager

_SAFE_PANE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CMD_SHELL_META_RE = re.compile(r'[&|<>^%!\r\n"]')

_KNOWN_CLIS = (
    ("antigravity", "Antigravity CLI", "agy"),
    ("claude", "Claude Code", "claude"),
    ("codex", "Codex CLI", "codex"),
    ("gemini", "Gemini CLI", "gemini"),
    ("aider", "Aider", "aider"),
    ("opencode", "OpenCode", "opencode"),
)
_KNOWN_CLIS_BY_ID = {row[0]: row for row in _KNOWN_CLIS}


def _resolve_cli_executable(cli_id: str, exe: str) -> Optional[str]:
    """Resolve CLI binary across PATH and common Windows install locations (including Antigravity CLI)."""
    import os

    candidates: List[str] = [exe]
    if cli_id == "antigravity":
        candidates.extend(["antigravity", "antigravity-ide"])
    for cand in candidates:
        found = shutil.which(cand)
        if found:
            return found

    localappdata_val = os.environ.get("LOCALAPPDATA", "").strip()
    if cli_id == "antigravity":
        home = Path.home()
        extra_paths = [
            home / ".gemini" / "bin" / "agy.exe",
        ]
        if localappdata_val:
            extra_paths.append(Path(localappdata_val) / "Programs" / "Antigravity IDE" / "bin" / "antigravity-ide.cmd")
        for p in extra_paths:
            if p.is_file():
                return str(p)

    appdata_val = os.environ.get("APPDATA", "").strip()
    if appdata_val:
        appdata_npm = Path(appdata_val) / "npm"
        if appdata_npm.is_dir():
            for cand in candidates:
                # On Windows, prefer executable .cmd/.exe/.bat before extensionless POSIX shims
                exts = (".cmd", ".exe", ".bat", ".ps1", "") if os.name == "nt" else ("", ".sh")
                for ext in exts:
                    p = appdata_npm / f"{cand}{ext}"
                    if p.is_file():
                        return str(p)
    return None


class CodingWorkspaceOrchestrator:
    """Manages isolated side-by-side coding CLI panes with durable request_id idempotency."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._worktrees = GitWorktreeManager()
        self._workspaces: Dict[str, WorkspaceSession] = {}
        self._dispatch_receipts: Dict[tuple[str, str], DispatchResult] = {}
        self._processes: Dict[str, subprocess.Popen[str]] = {}

    def check_workspace_owner(self, workspace_id: str, account_id: str) -> bool:
        with self._lock:
            ws = self._workspaces.get(workspace_id)
            if ws is None:
                return False
            return str(ws.account_id) == str(account_id)

    def detect_installed_clis(self) -> List[AgentCLIProfile]:
        profiles: List[AgentCLIProfile] = []
        for cli_id, display_name, exe in _KNOWN_CLIS:
            resolved = _resolve_cli_executable(cli_id, exe)
            profiles.append(
                AgentCLIProfile(
                    cli_id=cli_id,
                    display_name=display_name,
                    executable=exe,
                    installed=bool(resolved),
                    resolved_path=resolved,
                )
            )
        profiles.append(
            AgentCLIProfile(
                cli_id="sunday_native",
                display_name="Sunday Native Runner",
                executable=sys.executable,
                installed=True,
                resolved_path=sys.executable,
            )
        )
        return profiles

    def list_workspaces(self, account_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            items = [
                ws.to_dict()
                for ws in self._workspaces.values()
                if account_id is None or ws.account_id == account_id
            ]
            return items

    def create_workspace(
        self,
        *,
        name: str,
        repo_path: str,
        account_id: str = "default",
        panes_spec: Optional[List[Dict[str, Any]]] = None,
        use_worktrees: bool = True,
    ) -> WorkspaceSession:
        repo = Path(repo_path).resolve()
        if not repo.is_dir():
            raise ValueError(f"Repository path does not exist: {repo}")
        ws_id = f"ws-{uuid.uuid4().hex[:10]}"
        specs = panes_spec or [
            {"title": "Agent Pane 1", "cli_id": "sunday_native"},
            {"title": "Agent Pane 2", "cli_id": "sunday_native"},
        ]
        session = WorkspaceSession(
            workspace_id=ws_id,
            name=name.strip() or repo.name,
            repo_path=str(repo),
            account_id=str(account_id),
        )
        is_git_repo = (repo / ".git").exists()
        for idx, spec in enumerate(specs, start=1):
            pane_id = str(spec.get("pane_id") or f"pane-{idx}").strip()
            if not _SAFE_PANE_ID_RE.match(pane_id):
                raise ValueError(f"Invalid pane_id '{pane_id}': must match [A-Za-z0-9_-]{{1,64}}")
            title = str(spec.get("title") or f"Pane {idx}")
            cli_id = str(spec.get("cli_id") or "sunday_native")
            custom_cmd = spec.get("custom_command")
            wt_rec: Optional[WorktreeRecord] = None
            cwd = str(repo)
            init_note: Optional[str] = None
            if use_worktrees:
                if is_git_repo:
                    branch = str(spec.get("branch_name") or f"sunday/{ws_id}/{pane_id}")
                    sandbox_root = (repo / ".sunday_worktrees" / ws_id).resolve()
                    wt_dir = (sandbox_root / pane_id).resolve()
                    if not wt_dir.is_relative_to(sandbox_root):
                        raise ValueError(f"Worktree path escapes workspace sandbox for pane '{pane_id}'")
                    try:
                        wt_rec = self._worktrees.create_worktree(repo, branch, wt_dir, sandbox_root=sandbox_root)
                        cwd = wt_rec.worktree_path
                    except Exception as exc:
                        init_note = f"[worktree-fallback] Running directly in {repo} ({exc})"
                else:
                    init_note = f"[workspace] Direct mode in {repo} (no .git repository detected)"
            pane_obj = WorkspacePane(
                pane_id=pane_id,
                workspace_id=ws_id,
                title=title,
                cli_id=cli_id,
                cwd=cwd,
                worktree=wt_rec,
                custom_command=list(custom_cmd) if isinstance(custom_cmd, list) else None,
            )
            if init_note:
                pane_obj.output_lines.append(init_note)
            session.panes[pane_id] = pane_obj
        with self._lock:
            self._workspaces[ws_id] = session
        return session

    def _build_command(self, pane: WorkspacePane, prompt: str, cli_override: Optional[str]) -> List[str]:
        if pane.custom_command:
            return [str(part).replace("{prompt}", prompt) for part in pane.custom_command]
        eff_cli = (cli_override or pane.cli_id or "sunday_native").strip()
        if eff_cli == "sunday_native":
            return [sys.executable, "-m", "sunday.coding_orchestrator.native_runner", prompt, pane.pane_id]
        profile = _KNOWN_CLIS_BY_ID.get(eff_cli)
        if profile is None:
            raise ValueError(f"Unsupported or unknown coding CLI '{eff_cli}'")
        exe_name = profile[2]
        resolved = _resolve_cli_executable(eff_cli, exe_name)
        if not resolved:
            raise FileNotFoundError(f"Coding CLI '{eff_cli}' is not installed on this machine")
        if eff_cli in {"antigravity", "claude", "codex", "gemini", "opencode"}:
            args = [resolved, "-p", prompt]
        else:
            args = [resolved, prompt]
        if resolved.lower().endswith((".cmd", ".bat")):
            if _CMD_SHELL_META_RE.search(prompt):
                raise ValueError("Prompt contains shell metacharacters unsafe for Windows .cmd wrapper")
            return ["cmd.exe", "/c", *args]
        return args

    def _stream_process(self, pane: WorkspacePane, proc: subprocess.Popen[str]) -> None:
        proc_key = f"{pane.workspace_id}:{pane.pane_id}"
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    with self._lock:
                        pane.output_lines.append(line.rstrip("\r\n"))
            rc = proc.wait()
            with self._lock:
                if self._processes.get(proc_key) is proc or self._processes.get(proc_key) is None:
                    pane.exit_code = rc
                    if pane.status != "stopped":
                        pane.status = "completed" if rc == 0 else "failed"
        except Exception as exc:
            with self._lock:
                pane.output_lines.append(f"[orchestrator-error] {exc}")
                pane.status = "failed"
                pane.exit_code = -1
        finally:
            with self._lock:
                if self._processes.get(proc_key) is proc:
                    self._processes.pop(proc_key, None)

    def dispatch(
        self,
        *,
        workspace_id: str,
        request_id: str,
        prompt: str,
        target_pane_ids: Optional[List[str]] = None,
        cli_override: Optional[str] = None,
        wait: bool = False,
    ) -> DispatchResult:
        req_id = (request_id or "").strip()
        if not req_id:
            raise ValueError("request_id is required for durable dispatch isolation")
        with self._lock:
            existing = self._dispatch_receipts.get((workspace_id, req_id))
            if existing is not None:
                return DispatchResult(
                    request_id=existing.request_id,
                    workspace_id=existing.workspace_id,
                    dispatched_pane_ids=list(existing.dispatched_pane_ids),
                    replayed=True,
                    status=existing.status,
                    errors=dict(existing.errors),
                )
            ws = self._workspaces.get(workspace_id)
            if ws is None:
                raise KeyError(f"Unknown workspace_id: {workspace_id}")

            pane_ids = list(target_pane_ids) if target_pane_ids else list(ws.panes.keys())
            if not pane_ids:
                raise ValueError("No target panes specified")
            for pid in pane_ids:
                if pid not in ws.panes:
                    raise KeyError(f"Unknown pane_id '{pid}' in workspace '{workspace_id}'")

            dispatched: List[str] = []
            errors: Dict[str, str] = {}
            threads: List[threading.Thread] = []

            backend_root = str(Path(__file__).resolve().parents[2])
            proc_env = os.environ.copy()
            existing_pp = proc_env.get("PYTHONPATH", "")
            pp_parts = [
                str((Path(os.getcwd()) / p).resolve()) if not Path(p).is_absolute() else p
                for p in existing_pp.split(os.pathsep)
                if p.strip()
            ]
            if backend_root not in pp_parts:
                pp_parts.insert(0, backend_root)
            proc_env["PYTHONPATH"] = os.pathsep.join(pp_parts)

            for pid in pane_ids:
                pane = ws.panes[pid]
                try:
                    proc_key = f"{workspace_id}:{pid}"
                    prior_proc = self._processes.pop(proc_key, None)
                    if prior_proc is not None and prior_proc.poll() is None:
                        prior_proc.terminate()
                        try:
                            prior_proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            prior_proc.kill()
                            prior_proc.wait(timeout=2.0)
                    cmd = self._build_command(pane, prompt, cli_override)
                    pane.status = "running"
                    pane.last_request_id = req_id
                    pane.last_prompt = prompt
                    pane.exit_code = None
                    proc = subprocess.Popen(
                        cmd,
                        cwd=pane.cwd,
                        env=proc_env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
                    self._processes[proc_key] = proc
                    t = threading.Thread(target=self._stream_process, args=(pane, proc), daemon=True)
                    t.start()
                    threads.append(t)
                    dispatched.append(pid)
                except Exception as exc:
                    pane.status = "failed"
                    pane.output_lines.append(f"[dispatch-failed] {exc}")
                    errors[pid] = str(exc)

            receipt = DispatchResult(
                request_id=req_id,
                workspace_id=workspace_id,
                dispatched_pane_ids=dispatched,
                replayed=False,
                status="dispatched" if dispatched else "failed",
                errors=errors,
            )
            self._dispatch_receipts[(workspace_id, req_id)] = receipt

        if wait:
            for t in threads:
                t.join(timeout=15.0)
        return receipt

    def get_pane_output(self, workspace_id: str, pane_id: str) -> Dict[str, Any]:
        with self._lock:
            ws = self._workspaces.get(workspace_id)
            if ws is None or pane_id not in ws.panes:
                raise KeyError(f"Pane '{pane_id}' not found in '{workspace_id}'")
            pane = ws.panes[pane_id]
            diff = (
                self._worktrees.get_worktree_diff_stat(pane.worktree.worktree_path)
                if pane.worktree
                else {"status": "", "diff_stat": ""}
            )
            return {
                "workspace_id": workspace_id,
                "pane_id": pane_id,
                "status": pane.status,
                "exit_code": pane.exit_code,
                "lines": list(pane.output_lines),
                "git": diff,
            }

    def stop_pane(self, workspace_id: str, pane_id: str) -> Dict[str, Any]:
        with self._lock:
            ws = self._workspaces.get(workspace_id)
            if ws is None or pane_id not in ws.panes:
                raise KeyError(f"Pane '{pane_id}' not found in '{workspace_id}'")
            pane = ws.panes[pane_id]
            proc = self._processes.pop(f"{workspace_id}:{pane_id}", None)
            if proc is not None and proc.poll() is None:
                proc.terminate()
            pane.status = "stopped"
            return {"stopped": True, "workspace_id": workspace_id, "pane_id": pane_id}

    def delete_workspace(self, workspace_id: str, cleanup_worktrees: bool = True) -> bool:
        procs_to_stop: List[subprocess.Popen[str]] = []
        wt_paths: List[str] = []
        with self._lock:
            ws = self._workspaces.pop(workspace_id, None)
            if ws is None:
                return False
            for k in [k for k in self._dispatch_receipts if k[0] == workspace_id]:
                self._dispatch_receipts.pop(k, None)
            for pid, pane in ws.panes.items():
                proc = self._processes.pop(f"{workspace_id}:{pid}", None)
                if proc is not None:
                    procs_to_stop.append(proc)
                if cleanup_worktrees and pane.worktree is not None:
                    wt_paths.append(pane.worktree.worktree_path)
        for proc in procs_to_stop:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
        for wt_p in wt_paths:
            self._worktrees.remove_worktree(ws.repo_path, wt_p)
        return True


_orchestrator_singleton: Optional[CodingWorkspaceOrchestrator] = None


def get_coding_orchestrator() -> CodingWorkspaceOrchestrator:
    global _orchestrator_singleton
    if _orchestrator_singleton is None:
        _orchestrator_singleton = CodingWorkspaceOrchestrator()
    return _orchestrator_singleton
