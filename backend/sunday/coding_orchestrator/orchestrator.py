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
from .store import CodingWorkspaceStore
from .worktrees import DirtyWorktreeError, GitWorktreeError, GitWorktreeManager, WorktreeIsolationError
import logging
logger = logging.getLogger(__name__)

_SAFE_PANE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CMD_SHELL_META_RE = re.compile(r'[&|<>^%!\r\n"]')
_ALLOWLISTED_CODING_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "TEMP",
    "TMP",
    "LANG",
    "LC_ALL",
)
_CLOUD_CODING_CLIS = frozenset({"antigravity", "claude", "codex", "gemini", "aider", "opencode"})


def build_minimal_coding_env(
    *,
    backend_root: Optional[str] = None,
    extra_allowed: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Build a strictly allowlisted subprocess environment (never copies os.environ)."""
    env: Dict[str, str] = {}
    for k in _ALLOWLISTED_CODING_ENV_KEYS:
        val = os.environ.get(k)
        if val:
            env[k] = val
    env["PYTHONNOUSERSITE"] = "1"
    if backend_root:
        env["PYTHONPATH"] = backend_root
    if extra_allowed:
        for k, v in extra_allowed.items():
            if k and v is not None:
                env[str(k)] = str(v)
    return env


def redact_coding_output(line: str) -> str:
    """Redact secrets/tokens from coding-agent output before persistence or display."""
    try:
        from sunday.core.audit import redact_secrets

        return str(redact_secrets(line) or "")
    except Exception:
        return line


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    """Terminate a subprocess and its child tree cleanly."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=3.0,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            logger.debug("Ignored error in _terminate_process_tree: %s", exc)
    else:
        try:
            import signal

            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception as exc:
            logger.debug("Ignored error in _terminate_process_tree: %s", exc)
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2.0)
        except Exception as exc:
            logger.debug("Ignored error in _terminate_process_tree: %s", exc)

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

    def __init__(
        self,
        *,
        store: Optional[CodingWorkspaceStore] = None,
        approved_roots: Optional[List[str]] = None,
        sandbox_mode: str = "governed_local",
        allow_unsandboxed_local: bool = True,
        permission_broker: Optional[Any] = None,
    ) -> None:
        from sunday.core.config import is_production_env

        self._lock = threading.RLock()
        self._worktrees = GitWorktreeManager()
        self._store = store or CodingWorkspaceStore()
        self._approved_roots = list(approved_roots) if approved_roots is not None else None
        if is_production_env():
            self._sandbox_mode = "docker"
            self._allow_unsandboxed_local = False
        else:
            self._sandbox_mode = str(sandbox_mode or "governed_local").strip().lower()
            self._allow_unsandboxed_local = bool(allow_unsandboxed_local)
        self._permission_broker = permission_broker
        self._workspaces: Dict[str, WorkspaceSession] = {}
        self._dispatch_receipts: Dict[tuple[str, str], DispatchResult] = {}
        self._processes: Dict[str, subprocess.Popen[str]] = {}
        for sess in self._store.reconcile_on_startup():
            self._workspaces[sess.workspace_id] = sess
        self._dispatch_receipts.update(self._store.load_all_receipts())

    def _validate_repo_path(self, repo_path: str) -> Path:
        from sunday.files.path_safety import DEFAULT_DENIED_SYSTEM_PATHS, PathSafetyError, PathSafetyGuard, check_raw_path_syntax

        check_raw_path_syntax(repo_path)
        resolved = Path(repo_path).resolve()
        if not resolved.is_dir():
            raise ValueError(f"Repository path does not exist: {resolved}")
        roots = self._approved_roots if self._approved_roots is not None else [str(resolved)]
        guard = PathSafetyGuard(roots, denied_paths=DEFAULT_DENIED_SYSTEM_PATHS)
        validated = guard.resolve_and_validate(str(resolved), must_exist=True)
        return Path(validated)

    def _require_owner(self, workspace_id: str, account_id: Optional[str]) -> WorkspaceSession:
        ws = self._workspaces.get(workspace_id)
        if ws is None:
            raise KeyError(f"Unknown workspace_id: {workspace_id}")
        if account_id is not None and str(ws.account_id) != str(account_id):
            raise PermissionError(f"Account '{account_id}' does not own workspace '{workspace_id}'")
        return ws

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
                if account_id is None or str(ws.account_id) == str(account_id)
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
        sandbox_mode: Optional[str] = None,
    ) -> WorkspaceSession:
        repo = self._validate_repo_path(repo_path)
        ws_id = f"ws-{uuid.uuid4().hex[:10]}"
        specs = panes_spec or [
            {"title": "Agent Pane 1", "cli_id": "sunday_native"},
            {"title": "Agent Pane 2", "cli_id": "sunday_native"},
        ]
        from sunday.core.config import is_production_env

        eff_sandbox_mode = (
            "docker"
            if is_production_env()
            else str(sandbox_mode or self._sandbox_mode or "governed_local").strip().lower()
        )
        session = WorkspaceSession(
            workspace_id=ws_id,
            name=name.strip() or repo.name,
            repo_path=str(repo),
            account_id=str(account_id),
            sandbox_mode=eff_sandbox_mode,
        )
        seen_pane_ids: set[str] = set()
        created_wt_paths: List[Path] = []
        wt_sandbox_root = (repo / ".sunday_worktrees" / ws_id).resolve()

        git_top: Optional[Path] = None
        if use_worktrees:
            git_top = self._worktrees.resolve_git_toplevel(repo)

        try:
            for idx, spec in enumerate(specs, start=1):
                pane_id = str(spec.get("pane_id") or f"pane-{idx}").strip()
                if not _SAFE_PANE_ID_RE.match(pane_id):
                    raise ValueError(f"Invalid pane_id '{pane_id}': must match [A-Za-z0-9_-]{{1,64}}")
                if pane_id in seen_pane_ids:
                    raise ValueError(f"Duplicate pane_id '{pane_id}' in workspace specification")
                seen_pane_ids.add(pane_id)

                title = str(spec.get("title") or f"Pane {idx}")
                cli_id = str(spec.get("cli_id") or "sunday_native")
                custom_cmd = spec.get("custom_command")
                wt_rec: Optional[WorktreeRecord] = None
                cwd = str(repo)
                init_note: Optional[str] = None
                if use_worktrees:
                    assert git_top is not None
                    branch = str(spec.get("branch_name") or f"sunday/{ws_id}/{pane_id}")
                    wt_dir = (wt_sandbox_root / pane_id).resolve()
                    if wt_dir == wt_sandbox_root or not wt_dir.is_relative_to(wt_sandbox_root):
                        raise WorktreeIsolationError(f"Worktree path escapes workspace sandbox for pane '{pane_id}'")
                    wt_rec = self._worktrees.create_worktree(git_top, branch, wt_dir, sandbox_root=wt_sandbox_root)
                    created_wt_paths.append(Path(wt_rec.worktree_path))
                    cwd = wt_rec.worktree_path
                else:
                    init_note = f"[workspace] Governed direct mode in {repo}"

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
        except Exception as exc:
            # Clean up any partial worktrees and fail closed (never fall back to original repo)
            for wt_p in created_wt_paths:
                try:
                    self._worktrees.remove_worktree(git_top or repo, wt_p, sandbox_root=wt_sandbox_root, force_dirty=True)
                except Exception as cleanup_exc:
                    logger.debug("Ignored error in create_workspace cleanup: %s", cleanup_exc)
            try:
                from sunday.core.audit import AuditEvent, AuditEventType, log_security_event

                log_security_event(
                    AuditEvent(
                        event_type=AuditEventType.PERMISSION_DENIED,
                        actor=str(account_id),
                        target=str(repo),
                        action="coding_workspace.create_worktree",
                        outcome="failure",
                        details={"error": str(exc)[:200]},
                    )
                )
            except Exception as audit_exc:
                logger.debug("Ignored error in create_workspace audit: %s", audit_exc)
            if isinstance(exc, GitWorktreeError):
                raise
            raise WorktreeIsolationError(f"Worktree isolation failed: {exc}") from exc

        with self._lock:
            self._workspaces[ws_id] = session
            self._store.save_workspace(session)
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

    def _stream_process(self, ws: WorkspaceSession, pane: WorkspacePane, proc: subprocess.Popen[str]) -> None:
        proc_key = f"{pane.workspace_id}:{pane.pane_id}"
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    clean_line = redact_coding_output(line.rstrip("\r\n"))
                    with self._lock:
                        pane.output_lines.append(clean_line)
            rc = proc.wait()
            with self._lock:
                if self._processes.get(proc_key) is proc or self._processes.get(proc_key) is None:
                    pane.exit_code = rc
                    pane.pid = None
                    if pane.status != "stopped":
                        pane.status = "completed" if rc == 0 else "failed"
                    if pane.worktree is not None:
                        pane.worktree.result_commit_sha = self._worktrees.get_head_commit(pane.worktree.worktree_path)
                    self._store.save_workspace(ws)
        except Exception as exc:
            with self._lock:
                pane.output_lines.append(redact_coding_output(f"[orchestrator-error] {exc}"))
                pane.status = "failed"
                pane.exit_code = -1
                pane.pid = None
                self._store.save_workspace(ws)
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
        account_id: Optional[str] = None,
        target_pane_ids: Optional[List[str]] = None,
        cli_override: Optional[str] = None,
        wait: bool = False,
    ) -> DispatchResult:
        req_id = (request_id or "").strip()
        if not req_id:
            raise ValueError("request_id is required for durable dispatch isolation")
        with self._lock:
            ws = self._require_owner(workspace_id, account_id)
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

            # Enforce durable Offline Lock for cloud CLIs
            try:
                from sunday.core.network_policy import network_policy

                if network_policy.state_store.load().offline_lock.value == "locked":
                    for pid in (list(target_pane_ids) if target_pane_ids else list(ws.panes.keys())):
                        eff = (cli_override or (ws.panes[pid].cli_id if pid in ws.panes else "")).strip().lower()
                        if eff in _CLOUD_CODING_CLIS:
                            raise PermissionError(f"Offline Lock blocks cloud coding CLI '{eff}'")
            except PermissionError:
                raise
            except Exception as exc:
                logger.debug("Ignored error in dispatch: %s", exc)

            # Enforce sandbox requirement before spawning any coding process
            from sunday.cognition.coding_sandbox import DockerCodingSandbox, SandboxUnavailableError
            from sunday.core.config import is_production_env

            eff_sandbox = "docker" if is_production_env() else str(ws.sandbox_mode or self._sandbox_mode or "governed_local").lower()
            use_docker_sandbox = eff_sandbox == "docker"
            if use_docker_sandbox:
                ok_docker, docker_msg = DockerCodingSandbox.check_available()
                if not ok_docker:
                    raise SandboxUnavailableError(f"sandbox_unavailable: {docker_msg}")
            elif not self._allow_unsandboxed_local:
                raise SandboxUnavailableError("sandbox_unavailable: unsandboxed local coding execution is disabled")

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
            proc_env = build_minimal_coding_env(backend_root=backend_root)
            sandbox_builder = DockerCodingSandbox() if use_docker_sandbox else None

            for pid in pane_ids:
                pane = ws.panes[pid]
                try:
                    proc_key = f"{workspace_id}:{pid}"
                    prior_proc = self._processes.pop(proc_key, None)
                    if prior_proc is not None and prior_proc.poll() is None:
                        _terminate_process_tree(prior_proc)
                    cmd = self._build_command(pane, prompt, cli_override)
                    if sandbox_builder is not None:
                        cmd = sandbox_builder.build_run_command(
                            workspace_root=pane.cwd,
                            command=cmd,
                            approved_roots=[pane.cwd],
                            require_approved_roots=True,
                        )["argv"]
                    pane.status = "running"
                    pane.last_request_id = req_id
                    pane.last_prompt = redact_coding_output(prompt)
                    pane.exit_code = None
                    pane.error = None
                    popen_kwargs: Dict[str, Any] = {
                        "cwd": pane.cwd,
                        "env": proc_env,
                        "stdout": subprocess.PIPE,
                        "stderr": subprocess.STDOUT,
                        "text": True,
                        "encoding": "utf-8",
                        "errors": "replace",
                    }
                    if os.name != "nt":
                        popen_kwargs["start_new_session"] = True
                    else:
                        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    proc = subprocess.Popen(cmd, **popen_kwargs)
                    pane.pid = proc.pid
                    self._processes[proc_key] = proc
                    t = threading.Thread(target=self._stream_process, args=(ws, pane, proc), daemon=True)
                    t.start()
                    threads.append(t)
                    dispatched.append(pid)
                except Exception as exc:
                    pane.status = "failed"
                    pane.pid = None
                    pane.error = str(exc)
                    pane.output_lines.append(redact_coding_output(f"[dispatch-failed] {exc}"))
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
            self._store.save_workspace(ws)
            self._store.save_receipt(ws.account_id, receipt)

        if wait:
            for t in threads:
                t.join(timeout=15.0)
        return receipt

    def get_pane_output(
        self,
        workspace_id: str,
        pane_id: str,
        *,
        account_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            ws = self._require_owner(workspace_id, account_id)
            if pane_id not in ws.panes:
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

    def stop_pane(
        self,
        workspace_id: str,
        pane_id: str,
        *,
        account_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            ws = self._require_owner(workspace_id, account_id)
            if pane_id not in ws.panes:
                raise KeyError(f"Pane '{pane_id}' not found in '{workspace_id}'")
            pane = ws.panes[pane_id]
            proc = self._processes.pop(f"{workspace_id}:{pane_id}", None)
            if proc is not None and proc.poll() is None:
                _terminate_process_tree(proc)
            pane.status = "stopped"
            pane.pid = None
            self._store.save_workspace(ws)
            return {"stopped": True, "workspace_id": workspace_id, "pane_id": pane_id}

    def delete_workspace(
        self,
        workspace_id: str,
        cleanup_worktrees: bool = True,
        *,
        account_id: Optional[str] = None,
        force_dirty: bool = False,
    ) -> bool:
        procs_to_stop: List[subprocess.Popen[str]] = []
        wt_records: List[WorktreeRecord] = []
        with self._lock:
            if workspace_id not in self._workspaces:
                return False
            ws = self._require_owner(workspace_id, account_id)
            self._workspaces.pop(workspace_id, None)
            for k in [k for k in self._dispatch_receipts if k[0] == workspace_id]:
                self._dispatch_receipts.pop(k, None)
            for pid, pane in ws.panes.items():
                proc = self._processes.pop(f"{workspace_id}:{pid}", None)
                if proc is not None:
                    procs_to_stop.append(proc)
                if cleanup_worktrees and pane.worktree is not None:
                    wt_records.append(pane.worktree)
            self._store.delete_workspace(workspace_id, account_id=ws.account_id)
        for proc in procs_to_stop:
            _terminate_process_tree(proc)
        for wt_rec in wt_records:
            wt_sandbox_root = (Path(wt_rec.repo_path) / ".sunday_worktrees" / workspace_id).resolve()
            self._worktrees.remove_worktree(
                wt_rec.repo_path,
                wt_rec.worktree_path,
                sandbox_root=wt_sandbox_root,
                force_dirty=force_dirty,
            )
        return True


_orchestrator_singleton: Optional[CodingWorkspaceOrchestrator] = None


def get_coding_orchestrator() -> CodingWorkspaceOrchestrator:
    global _orchestrator_singleton
    if _orchestrator_singleton is None:
        from sunday.core.config import is_production_env

        is_prod = is_production_env()
        _orchestrator_singleton = CodingWorkspaceOrchestrator(
            sandbox_mode="docker" if is_prod else "governed_local",
            allow_unsandboxed_local=not is_prod,
        )
    return _orchestrator_singleton
