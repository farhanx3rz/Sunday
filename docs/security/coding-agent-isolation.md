# Coding-Agent Isolation & Security Architecture

## 1. Threat Model
Coding agents (`antigravity`, `claude`, `codex`, `gemini`, `aider`, `opencode`, `sunday_native`) execute untrusted or semi-trusted edits and shell commands. Without strict boundaries, a coding agent could:
- Modify the live repository directly if worktree creation fails.
- Read parent backend secrets (API keys, DB credentials, signing secrets) from `os.environ`.
- Access arbitrary host directories or escape via symlinks.
- Exhaust host CPU/memory/PIDs or exfiltrate data over the network.

## 2. Enforced Controls
1. **Fail-Closed Git Worktree Isolation** (`backend/sunday/coding_orchestrator/worktrees.py`, `orchestrator.py`):
   - `resolve_git_toplevel()` uses `git rev-parse --show-toplevel` (supports `.git` directories, `.git` files, and subdirectories).
   - When `use_worktrees=True`, any worktree failure (including non-Git directories or `git worktree add` errors) cleans up partial worktrees, logs a security audit event, and raises `WorktreeIsolationError` — **never** falling back to the original live repository.
   - `remove_worktree()` rejects `wt == sandbox_root` or paths outside `sandbox_root`, and refuses to delete dirty worktrees (`DirtyWorktreeError`) unless `force_dirty=True`.
2. **Container Sandbox & Fail-Closed `sandbox_unavailable`** (`backend/sunday/cognition/coding_sandbox.py`, `orchestrator.py`):
   - `DockerCodingSandbox` enforces `--network=none`, `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--read-only`, `--tmpfs=/tmp:rw,noexec,nosuid,size=128m`, `--ipc=none`, `--user=1000:1000`, `--pids-limit`, `--memory`, and `--cpus`, and never mounts the Docker socket.
   - In `sandbox_mode="docker"` (default when `SUNDAY_ENV=production`), `DockerCodingSandbox.check_available()` is probed before spawn; if unavailable, `SandboxUnavailableError("sandbox_unavailable: ...")` is raised and execution is blocked.
3. **Minimal Allowlisted Environment & Secret Redaction** (`build_minimal_coding_env`, `redact_coding_output`):
   - Subprocesses receive only `PATH`, `SYSTEMROOT`, `COMSPEC`, `PATHEXT`, `WINDIR`, `TEMP`, `TMP`, `LANG`, `LC_ALL`, `PYTHONNOUSERSITE=1`, and `PYTHONPATH` (when `backend_root` is set). API keys, DB passwords, and signing secrets are never passed.
   - Pane output is scrubbed via `redact_secrets` before persistence or display.
4. **Authentication, Ownership & Offline Lock** (`api/routers/orchestrator.py`, `orchestrator.py`):
   - Every REST endpoint requires valid token authentication (`_orchestrator_auth` no longer falls back to anonymous `"default"` on loopback).
   - Every service method (`dispatch`, `get_pane_output`, `stop_pane`, `delete_workspace`, `list_workspaces`) enforces `account_id` ownership.
   - Durable `OfflineLock` blocks all cloud coding CLIs when locked.

## 3. Residual Risks & Operating Requirements
- Docker container isolation depends on a running Docker daemon on the host; in `governed_local` dev mode (`allow_unsandboxed_local=True`), OS-level filesystem/network isolation is weaker than Docker and relies on worktree + allowlisted env boundaries.
- Production deployments must run with `SUNDAY_ENV=production` and a working Docker daemon.
