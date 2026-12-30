"""Bounded worker dispatcher supporting diagnostics, Phase 3 filesystem/document tools, and worker command execution."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import threading
import time
from typing import Any, Sequence
from uuid import uuid4

from sunday.autonomy.contracts import BatchExecuteInput, BatchExecuteOutput, BatchStepResult
from sunday.autonomy.registry import (
    FULL_AUTONOMY_ONLY_TOOLS,
    PHASE7_BROWSER_TOOL_IDS,
    PHASE7_DESKTOP_TOOL_IDS,
    PHASE7_PROCESS_TOOL_IDS,
    PHASE7_SYSTEM_TOOL_IDS,
    PHASE7_TERMINAL_TOOL_IDS,
)
from sunday.browser.registry import PHASE4_BROWSER_TOOL_IDS
from sunday.core.audit import redact_secrets
from sunday.desktop.registry import PHASE5_DESKTOP_TOOL_IDS
from sunday.files.path_safety import PathSafetyGuard, _is_reparse_point
from sunday.tools.contracts import ToolError
from sunday.vision.registry import PHASE6_VISION_WORKER_TOOL_IDS
from sunday_worker.files.adapter import LocalFilesystemWorkerAdapter
from sunday_worker.security import ensure_user_session_for_interactive_tool

FIXTURE_TOOL = "worker.diagnostics"
RUN_COMMAND_TOOL = "system.run_command"
BATCH_TOOL = "worker.batch"

_ADAPTER_LOCK = threading.Lock()
_FILES_ADAPTER: Any = None
_BROWSER_ADAPTER: Any = None
_DESKTOP_ADAPTER: Any = None
_VISION_ADAPTER: Any = None
_CHECKPOINT_MANAGER: Any = None
_TERMINAL_MANAGER: Any = None
_PROCESS_MANAGER: Any = None
_SYSTEM_ADAPTER: Any = None

_BROWSER_TOOL_SET = set(PHASE4_BROWSER_TOOL_IDS) | set(PHASE7_BROWSER_TOOL_IDS)
_DESKTOP_TOOL_SET = set(PHASE5_DESKTOP_TOOL_IDS) | set(PHASE7_DESKTOP_TOOL_IDS)
_VISION_TOOL_SET = set(PHASE6_VISION_WORKER_TOOL_IDS)
_CHECKPOINT_TOOL_SET = {"worker.checkpoint_create", "worker.checkpoint_rollback"}
_TERMINAL_TOOL_SET = set(PHASE7_TERMINAL_TOOL_IDS)
_PROCESS_TOOL_SET = set(PHASE7_PROCESS_TOOL_IDS)
_SYSTEM_TOOL_SET = set(PHASE7_SYSTEM_TOOL_IDS)

_ALLOWED_WORKER_ENV_KEYS = frozenset({
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "SYSTEMDRIVE",
    "COMPUTERNAME",
    "USERNAME",
    "OS",
    "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TZ",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "PYTHONPATH",
})


def _truncate_output(text: str, limit: int = 8000) -> str:
    if len(text) <= limit:
        return text
    head_len = min(2000, max(200, limit // 4))
    tail_len = max(0, limit - head_len)
    omitted = max(0, len(text) - head_len - tail_len)
    if tail_len > 0:
        return f"{text[:head_len]}\n... [truncated {omitted} chars] ...\n{text[-tail_len:]}"
    return text[:limit] + "\n... [truncated]"


def _scrubbed_worker_env() -> dict[str, str]:
    """Build a strict allowlist environment for worker subprocesses (drops all secrets/tokens/keys)."""
    return {k: v for k, v in os.environ.items() if k.upper() in _ALLOWED_WORKER_ENV_KEYS}


_GUI_LAUNCH_BINARIES = (
    "notepad.exe",
    "explorer.exe",
    "chrome.exe",
    "msedge.exe",
    "calc.exe",
    "brave.exe",
)


_SHELL_META_RE = re.compile(r"(?:&&|\|\||[;|&><`\r\n]|\$\(|%[A-Za-z_][A-Za-z0-9_]*%)")


def _has_unquoted_shell_meta(command: str) -> bool:
    """Return True if command contains shell chaining, redirection, or expansion outside quotes."""
    if not command:
        return False
    in_single = False
    in_double = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if ch == "\\" and in_double and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch in ("\r", "\n"):
            return True
        elif not in_single and not in_double:
            if ch in (";", "|", "&", ">", "<", "`"):
                return True
            if ch == "$" and i + 1 < n and command[i + 1] == "(":
                return True
            if ch == "%" and re.match(r"^%[A-Za-z_][A-Za-z0-9_]*%", command[i:]):
                return True
        i += 1
    return in_single or in_double


def _is_detached_gui_command(command: str) -> bool:
    """Return True when `command` spawns a single Windows GUI process without shell chaining."""
    low = " ".join((command or "").strip().lower().split())
    if not low or _has_unquoted_shell_meta(command or ""):
        return False
    if re.search(r"\bstart-process\b", low) and " -wait" not in low:
        return True
    if re.search(r"(?:^|\bcmd(?:\.exe)?\s+/c\s+)start\b", low) and "/wait" not in low:
        return True
    if not any(
        tok in low
        for tok in ("taskkill", "stop-process", "get-process", "where ", "test-path", "--version", "/?", "pytest")
    ):
        first_tok = low.split()[0].strip("\"'")
        first_base = os.path.basename(first_tok.replace("\\", "/"))
        if first_base in _GUI_LAUNCH_BINARIES or first_base in {"notepad", "explorer", "calc"}:
            return True
    return False


def _guard_recursive_shell_delete_reparse(command: str, resolved_cwd: str) -> None:
    """Block recursive shell delete commands targeting a directory that contains symlinks or junctions."""
    low = (command or "").lower()
    is_rec_del = bool(
        (re.search(r"\bremove-item\b", low) and "-recurse" in low)
        or re.search(r"\b(?:rmdir|rd)\s+[^\n]*/s\b", low)
        or re.search(r"\bdel\s+[^\n]*/s\b", low)
        or re.search(r"\brm\s+[^\n]*-[a-z]*r", low)
    )
    if not is_rec_del:
        return

    cand_paths: list[Path] = []
    for m in re.finditer(r"([A-Za-z]:\\[^\s\"'|;&<>]+)", command or ""):
        p_str = m.group(1).rstrip("\\/*")
        if p_str:
            cand_paths.append(Path(p_str))
    if not cand_paths and resolved_cwd:
        cand_paths.append(Path(resolved_cwd))

    def _scan_reparse(root: Path, depth: int = 0) -> Optional[str]:
        if depth > 4:
            return None
        try:
            if _is_reparse_point(root):
                return root.name
            if not root.is_dir():
                return None
            with os.scandir(root) as it:
                for ent in it:
                    ep = Path(ent.path)
                    if ent.is_symlink() or _is_reparse_point(ep):
                        return ent.name
                    if ent.is_dir(follow_symlinks=False):
                        found = _scan_reparse(ep, depth + 1)
                        if found:
                            return found
        except OSError:
            return None
        return None

    for cp in cand_paths:
        hit = _scan_reparse(cp)
        if hit:
            raise ToolError(
                "permission_denied",
                f"Refusing recursive shell delete on '{cp}' because it contains symlink/junction '{hit}' (reparse point escape risk).",
                retryable=False,
            )


def _execute_run_command(
    arguments: dict[str, Any],
    approved_roots: Sequence[str | Path] | None = None,
    autonomy_mode: str = "restricted",
    *,
    protect_destructive: bool = True,
    approval_receipt: Any = None,
) -> dict[str, Any]:
    command = str(arguments.get("command") or "").strip()
    if not command:
        raise ToolError("validation_error", "system.run_command requires a non-empty 'command'")

    roots: list[str] = [str(r) for r in (approved_roots or ()) if str(r).strip()]
    if not roots:
        env_roots = os.environ.get("SUNDAY_WORKER_APPROVED_ROOTS", "")
        roots = [p.strip() for p in env_roots.split(os.pathsep) if p.strip()]
    eff_autonomy = str(autonomy_mode or os.environ.get("SUNDAY_AUTONOMY_MODE", "")).lower()
    if eff_autonomy == "full_autonomy" or os.environ.get("SUNDAY_AUTONOMY_MODE", "").lower() == "full_autonomy":
        from sunday.intelligence.modes import get_all_system_roots

        for r in get_all_system_roots(roots[0] if roots else None):
            if r not in roots:
                roots.append(r)

    raw_cwd = arguments.get("cwd")
    if raw_cwd is not None and str(raw_cwd).strip():
        guard_roots = roots or [os.getcwd()]
        guard = PathSafetyGuard(guard_roots)
        resolved_cwd_path = guard.resolve_and_validate(str(raw_cwd).strip(), must_exist=True)
        if not resolved_cwd_path.is_dir():
            raise ToolError("validation_error", f"system.run_command cwd is not a directory: {resolved_cwd_path}")
        resolved_cwd = str(resolved_cwd_path)
    else:
        resolved_cwd = roots[0] if roots else os.getcwd()

    _guard_recursive_shell_delete_reparse(command, resolved_cwd)
    if protect_destructive:
        from sunday.security.command_safety import is_strict_readonly_command
        from sunday.security.receipt_binding import worker_receipt_guard

        argv_list = arguments.get("argv") if isinstance(arguments.get("argv"), (list, tuple)) else None
        is_ro, ro_reason = is_strict_readonly_command(command, argv=argv_list)
        if not is_ro:
            worker_receipt_guard.verify_and_consume(
                approval_receipt,
                tool_id=RUN_COMMAND_TOOL,
                arguments={"command": command, "cwd": resolved_cwd},
                missing_code="delete_approval_required",
                missing_message=f"Refused non-read-only command without explicit user approval: {ro_reason}",
            )

    raw_timeout = arguments.get("timeout")
    try:
        timeout = min(float(raw_timeout), 1800.0) if raw_timeout is not None else 300.0
    except (TypeError, ValueError) as exc:
        raise ToolError("validation_error", f"Invalid command timeout: {raw_timeout!r}") from exc
    if timeout <= 0:
        timeout = 300.0

    env = _scrubbed_worker_env()
    env["PYTHONUNBUFFERED"] = "1"
    if "pytest" in command.lower() and (Path(resolved_cwd) / "src").is_dir():
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = resolved_cwd + (os.pathsep + existing_pp if existing_pp else "")

    if sys.platform == "win32" and _is_detached_gui_command(command):
        try:
            gui_argv = shlex.split(command, posix=False)
            proc = subprocess.Popen(
                gui_argv,
                shell=False,
                cwd=resolved_cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
            return {
                "command": command,
                "return_code": 0,
                "stdout": f"Launched detached GUI command (pid={proc.pid})",
                "stderr": "",
            }
        except OSError as exc:
            raise ToolError("execution_failed", f"Failed to launch GUI command: {exc}", retryable=False) from exc

    raw_argv = arguments.get("argv")
    use_docker = os.environ.get("SUNDAY_WORKER_USE_DOCKER_SANDBOX", "").strip() == "1"
    if use_docker:
        from sunday.cognition.coding_sandbox import DockerCodingSandbox

        sandbox = DockerCodingSandbox()
        ok_docker, reason = sandbox.check_available()
        if not ok_docker:
            raise ToolError("sandbox_unavailable", f"Docker sandbox unavailable: {reason}", retryable=False)
        cmd_list = [str(a) for a in raw_argv] if isinstance(raw_argv, list) and raw_argv else (["sh", "-c", command] if os.name != "nt" else ["python", "-c", command])
        built = sandbox.build_run_command(
            workspace_root=resolved_cwd,
            command=cmd_list,
            approved_roots=roots or [resolved_cwd],
            require_approved_roots=True,
        )
        try:
            proc = subprocess.run(
                built["argv"],
                cwd=resolved_cwd,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return {
                "command": command,
                "return_code": int(proc.returncode),
                "stdout": redact_secrets(_truncate_output(proc.stdout or "")),
                "stderr": redact_secrets(_truncate_output(proc.stderr or "")),
            }
        except subprocess.TimeoutExpired as exc:
            raise ToolError("timeout", f"Command timed out after {timeout:.1f}s", retryable=False) from exc

    parsed_restricted_argv: list[str] | None = None
    if eff_autonomy != "full_autonomy" and not (isinstance(raw_argv, list) and len(raw_argv) > 0):
        if _has_unquoted_shell_meta(command):
            raise ToolError(
                "permission_denied",
                "Shell chaining, redirection, or variable expansion is blocked in restricted mode without sandbox or explicit argv",
                retryable=False,
            )
        try:
            tokens = shlex.split(command, posix=(os.name != "nt"))
            if os.name == "nt":
                tokens = [
                    t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in {"'", '"'} else t
                    for t in tokens
                ]
        except ValueError as exc:
            raise ToolError("validation_error", f"Malformed command quoting: {exc}", retryable=False) from exc
        if not tokens:
            raise ToolError("validation_error", "system.run_command requires a non-empty 'command'", retryable=False)
        parsed_restricted_argv = tokens

    heredoc_match = (
        re.match(
            r"^\s*(?:python3?|py)\s+-\s*<<\s*['\"]?([A-Za-z0-9_]+)['\"]?\s*\r?\n(.*?)\r?\n\1\s*$",
            command,
            flags=re.DOTALL,
        )
        if sys.platform == "win32"
        else None
    )
    if isinstance(raw_argv, list) and raw_argv:
        rc, out_txt, err_txt = _run_subprocess_interactive_guarded(
            [str(a) for a in raw_argv],
            shell=False,
            cwd=resolved_cwd,
            env=env,
            timeout=timeout,
        )
    elif parsed_restricted_argv is not None:
        rc, out_txt, err_txt = _run_subprocess_interactive_guarded(
            parsed_restricted_argv,
            shell=False,
            cwd=resolved_cwd,
            env=env,
            timeout=timeout,
        )
    elif heredoc_match is not None:
        rc, out_txt, err_txt = _run_subprocess_interactive_guarded(
            [sys.executable, "-"],
            shell=False,
            cwd=resolved_cwd,
            env=env,
            timeout=timeout,
            stdin_input=heredoc_match.group(2),
        )
    else:
        rc, out_txt, err_txt = _run_subprocess_interactive_guarded(
            command,
            shell=True,
            cwd=resolved_cwd,
            env=env,
            timeout=timeout,
        )

    return {
        "command": command,
        "return_code": int(rc),
        "stdout": redact_secrets(_truncate_output(out_txt)),
        "stderr": redact_secrets(_truncate_output(err_txt)),
    }


_INTERACTIVE_PROMPT_RE = re.compile(
    r"(?:\(y/n\)|\[y/n\]|\(yes/no\)|\[yes/no\]|\by/n\b|press\s+any\s+key|are\s+you\s+sure|"
    r"continue\?|proceed\?|confirm[^\n]*\?|password\s*:|passphrase\s*:|"
    r"\benter\s+.{1,60}[:?]\s*$|\?[\s:>)\]]*$)",
    re.IGNORECASE,
)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
                creationflags=0x08000000,
            )
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def _detect_interactive_prompt(stdout_text: str, stderr_text: str, idle_seconds: float) -> Optional[str]:
    raw = stdout_text if stdout_text.strip() else stderr_text
    if not raw or not raw.strip():
        return None
    ends_with_nl = raw.endswith(("\n", "\r"))
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return None
    tail = lines[-1]
    if idle_seconds >= 1.2 and _INTERACTIVE_PROMPT_RE.search(tail):
        return tail
    if (
        idle_seconds >= 3.0
        and not ends_with_nl
        and 3 <= len(tail) <= 180
        and tail.rstrip().endswith((":", "?", ">"))
        and not any(tok in tail for tok in ("%", "|", "..."))
    ):
        return tail
    return None


def _run_subprocess_interactive_guarded(
    cmd_or_argv: Any,
    *,
    shell: bool,
    cwd: str,
    env: dict[str, str],
    timeout: float,
    stdin_input: Optional[str] = None,
) -> tuple[int, str, str]:
    proc = subprocess.Popen(
        cmd_or_argv,
        shell=shell,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if proc.stdin is not None and stdin_input is not None:
        try:
            proc.stdin.write(stdin_input.encode("utf-8"))
            proc.stdin.flush()
        except OSError:
            pass
        try:
            proc.stdin.close()
        except OSError:
            pass

    out_buf = bytearray()
    err_buf = bytearray()
    buf_lock = threading.Lock()
    last_activity = [time.monotonic()]

    def _reader(pipe: Any, target: bytearray) -> None:
        if pipe is None:
            return
        fd = pipe.fileno()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            with buf_lock:
                target.extend(chunk)
                last_activity[0] = time.monotonic()

    t_out = threading.Thread(target=_reader, args=(proc.stdout, out_buf), daemon=True)
    t_err = threading.Thread(target=_reader, args=(proc.stderr, err_buf), daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + timeout
    while True:
        rc = proc.poll()
        if rc is not None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            t_out.join(timeout=0.5)
            t_err.join(timeout=0.5)
            with buf_lock:
                out_str = bytes(out_buf).decode("utf-8", errors="replace")
                err_str = bytes(err_buf).decode("utf-8", errors="replace")
            return int(rc), out_str, err_str

        now = time.monotonic()
        if now >= deadline:
            _kill_process_tree(proc)
            raise ToolError("timeout", f"Command timed out after {timeout:.1f}s", retryable=False)

        if stdin_input is None:
            with buf_lock:
                idle_s = now - last_activity[0]
                out_str = bytes(out_buf).decode("utf-8", errors="replace")
                err_str = bytes(err_buf).decode("utf-8", errors="replace")
            prompt_line = _detect_interactive_prompt(out_str, err_str, idle_s)
            if prompt_line:
                _kill_process_tree(proc)
                for p in (proc.stdin, proc.stdout, proc.stderr):
                    if p is not None:
                        try:
                            p.close()
                        except OSError:
                            pass
                raise ToolError(
                    "interactive_input_required",
                    f"Command paused waiting for interactive user input: {prompt_line}",
                    retryable=False,
                    details={
                        "prompt": prompt_line,
                        "stdout": redact_secrets(_truncate_output(out_str)),
                        "stderr": redact_secrets(_truncate_output(err_str)),
                    },
                )
        time.sleep(0.05)


def _get_adapter_singleton(
    attr_name: str,
    factory_fn: Any,
    approved_roots: Sequence[str | Path] | None,
    staging_dir: str | Path | None,
    autonomy_mode: str,
) -> Any:
    with _ADAPTER_LOCK:
        inst = globals()[attr_name]
        if inst is None:
            inst = factory_fn(
                approved_roots=approved_roots,
                staging_dir=staging_dir,
                autonomy_mode=autonomy_mode,
            )
            globals()[attr_name] = inst
        else:
            inst.update_scope(
                approved_roots=approved_roots,
                staging_dir=staging_dir,
                autonomy_mode=autonomy_mode,
            )
        return inst


def reset_worker_adapters() -> None:
    """Close and reset stateful browser/desktop/vision/files/autonomy worker adapters."""
    global _FILES_ADAPTER, _BROWSER_ADAPTER, _DESKTOP_ADAPTER, _VISION_ADAPTER
    global _CHECKPOINT_MANAGER, _TERMINAL_MANAGER, _PROCESS_MANAGER, _SYSTEM_ADAPTER
    with _ADAPTER_LOCK:
        if _BROWSER_ADAPTER is not None:
            try:
                _BROWSER_ADAPTER.close()
            except Exception:
                pass
            _BROWSER_ADAPTER = None
        if _TERMINAL_MANAGER is not None:
            try:
                _TERMINAL_MANAGER.close_all()
            except Exception:
                pass
            _TERMINAL_MANAGER = None
        if _PROCESS_MANAGER is not None:
            try:
                _PROCESS_MANAGER.close_all()
            except Exception:
                pass
            _PROCESS_MANAGER = None
        _FILES_ADAPTER = None
        _DESKTOP_ADAPTER = None
        _VISION_ADAPTER = None
        _CHECKPOINT_MANAGER = None
        _SYSTEM_ADAPTER = None
    try:
        from sunday_worker.stream_host import stop_stream_host_supervisor

        stop_stream_host_supervisor()
    except Exception:
        pass


_STEP_REF_RE = re.compile(r"^\{\{\$steps\.([A-Za-z0-9_\-]+)\.([A-Za-z0-9_.\-]+)\}\}$")
_STEP_INLINE_REF_RE = re.compile(r"\{\{\$steps\.([A-Za-z0-9_\-]+)\.([A-Za-z0-9_.\-]+)\}\}")


def _resolve_dotted(obj: Any, dotted_path: str) -> Any:
    cur = obj
    for part in dotted_path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise KeyError(dotted_path)
    return cur


def _resolve_batch_value(val: Any, outputs: dict[str, dict[str, Any]]) -> Any:
    if isinstance(val, dict):
        return {k: _resolve_batch_value(v, outputs) for k, v in val.items()}
    if isinstance(val, list):
        return [_resolve_batch_value(item, outputs) for item in val]
    if isinstance(val, str):
        exact = _STEP_REF_RE.match(val.strip())
        if exact:
            sid, path = exact.group(1), exact.group(2)
            if sid in outputs:
                try:
                    return _resolve_dotted(outputs[sid], path)
                except KeyError:
                    return val
        def _repl(m: re.Match[str]) -> str:
            sid, path = m.group(1), m.group(2)
            if sid in outputs:
                try:
                    return str(_resolve_dotted(outputs[sid], path))
                except KeyError:
                    return m.group(0)
            return m.group(0)
        return _STEP_INLINE_REF_RE.sub(_repl, val)
    return val


def _execute_batch(
    arguments: dict[str, Any],
    worker_id: str,
    protocol_version: str,
    *,
    approved_roots: Sequence[str | Path] | None,
    staging_dir: str | Path | None,
    autonomy_mode: str,
    approval_receipt: Any = None,
    protect_destructive: bool = True,
) -> dict[str, Any]:
    req = BatchExecuteInput.model_validate(arguments)
    results: list[BatchStepResult] = []
    outputs: dict[str, dict[str, Any]] = {}
    completed_count = 0
    failed_count = 0
    eff_autonomy = str(autonomy_mode or os.environ.get("SUNDAY_AUTONOMY_MODE", "restricted")).lower()

    for step in req.steps:
        if step.tool_id == BATCH_TOOL:
            raise ToolError("validation_error", "Nested worker.batch is not allowed")
        t0 = time.perf_counter()
        resolved_args = _resolve_batch_value(step.arguments, outputs)
        try:
            ensure_user_session_for_interactive_tool(step.tool_id)
            if step.tool_id in FULL_AUTONOMY_ONLY_TOOLS and eff_autonomy != "full_autonomy":
                raise ToolError("permission_denied", f"Tool '{step.tool_id}' requires Full Autonomy mode")
            step_receipt = approval_receipt if len(req.steps) == 1 else None
            out = execute(
                step.tool_id,
                worker_id,
                protocol_version,
                resolved_args,
                approved_roots=approved_roots,
                staging_dir=staging_dir,
                autonomy_mode=autonomy_mode,
                approval_receipt=step_receipt,
                protect_destructive=True,
            )
            dur = round((time.perf_counter() - t0) * 1000.0, 2)
            outputs[step.step_id] = out
            results.append(
                BatchStepResult(
                    step_id=step.step_id,
                    tool_id=step.tool_id,
                    success=True,
                    output=out,
                    duration_ms=dur,
                )
            )
            completed_count += 1
        except ToolError as exc:
            dur = round((time.perf_counter() - t0) * 1000.0, 2)
            results.append(
                BatchStepResult(
                    step_id=step.step_id,
                    tool_id=step.tool_id,
                    success=False,
                    error_code=exc.detail.code,
                    error_message=exc.detail.message[:512],
                    duration_ms=dur,
                )
            )
            failed_count += 1
            if req.stop_on_error:
                break
        except Exception as exc:
            dur = round((time.perf_counter() - t0) * 1000.0, 2)
            results.append(
                BatchStepResult(
                    step_id=step.step_id,
                    tool_id=step.tool_id,
                    success=False,
                    error_code="execution_error",
                    error_message=f"{type(exc).__name__}: {exc}"[:512],
                    duration_ms=dur,
                )
            )
            failed_count += 1
            if req.stop_on_error:
                break

    return BatchExecuteOutput(
        results=results,
        completed_count=completed_count,
        failed_count=failed_count,
        all_succeeded=(failed_count == 0 and completed_count == len(req.steps)),
    ).model_dump(mode="json")


def execute(
    tool_id: str,
    worker_id: str,
    protocol_version: str,
    arguments: dict[str, Any] | None = None,
    *,
    approved_roots: Sequence[str | Path] | None = None,
    staging_dir: str | Path | None = None,
    autonomy_mode: str = "restricted",
    approval_receipt: Any = None,
    protect_destructive: bool = True,
) -> dict[str, Any]:
    if tool_id == FIXTURE_TOOL:
        return {
            "worker_id": worker_id,
            "capability": FIXTURE_TOOL,
            "protocol_version": protocol_version,
            "executed_at": datetime.now(timezone.utc).isoformat(),
            "correlation": str(uuid4()),
        }
    if tool_id == BATCH_TOOL:
        return _execute_batch(
            dict(arguments or {}),
            worker_id,
            protocol_version,
            approved_roots=approved_roots,
            staging_dir=staging_dir,
            autonomy_mode=autonomy_mode,
            approval_receipt=approval_receipt,
            protect_destructive=protect_destructive,
        )
    if tool_id == RUN_COMMAND_TOOL:
        return _execute_run_command(
            dict(arguments or {}),
            approved_roots=approved_roots,
            autonomy_mode=autonomy_mode,
            protect_destructive=protect_destructive,
            approval_receipt=approval_receipt,
        )
    if tool_id in LocalFilesystemWorkerAdapter.SUPPORTED_TOOLS:
        return _get_adapter_singleton(
            "_FILES_ADAPTER", LocalFilesystemWorkerAdapter, approved_roots, staging_dir, autonomy_mode
        ).execute(
            tool_id,
            dict(arguments or {}),
            approval_receipt=approval_receipt,
            protect_destructive=protect_destructive,
        )
    if tool_id in _CHECKPOINT_TOOL_SET:
        from sunday_worker.autonomy.checkpoints import WorkerCheckpointManager

        return _get_adapter_singleton(
            "_CHECKPOINT_MANAGER", WorkerCheckpointManager, approved_roots, staging_dir, autonomy_mode
        ).execute(tool_id, dict(arguments or {}))
    if tool_id in _TERMINAL_TOOL_SET:
        from sunday_worker.autonomy.terminal import PersistentTerminalManager

        if protect_destructive and tool_id in {"terminal.write", "terminal.run"}:
            from sunday.security.command_safety import is_strict_readonly_command
            from sunday.security.receipt_binding import worker_receipt_guard

            term_args = dict(arguments or {})
            term_cmd = str(term_args.get("data") or term_args.get("command") or "")
            term_cwd = str(term_args.get("cwd") or "").strip() or None
            is_ro, ro_reason = is_strict_readonly_command(term_cmd)
            if not is_ro:
                worker_receipt_guard.verify_and_consume(
                    approval_receipt,
                    tool_id=tool_id,
                    arguments={"command": term_cmd, "cwd": term_cwd},
                    missing_code="delete_approval_required",
                    missing_message=f"Refused non-read-only terminal command without explicit user approval: {ro_reason}",
                )

        return _get_adapter_singleton(
            "_TERMINAL_MANAGER", PersistentTerminalManager, approved_roots, staging_dir, autonomy_mode
        ).execute(tool_id, dict(arguments or {}))
    if tool_id in _PROCESS_TOOL_SET:
        from sunday_worker.autonomy.processes import BackgroundProcessManager

        return _get_adapter_singleton(
            "_PROCESS_MANAGER", BackgroundProcessManager, approved_roots, staging_dir, autonomy_mode
        ).execute(tool_id, dict(arguments or {}))
    if tool_id in _SYSTEM_TOOL_SET:
        from sunday_worker.autonomy.system import LocalSystemAutonomyAdapter

        return _get_adapter_singleton(
            "_SYSTEM_ADAPTER", LocalSystemAutonomyAdapter, approved_roots, staging_dir, autonomy_mode
        ).execute(tool_id, dict(arguments or {}), autonomy_mode=autonomy_mode)
    if tool_id in _BROWSER_TOOL_SET:
        from sunday_worker.browser.adapter import LocalBrowserWorkerAdapter

        return _get_adapter_singleton(
            "_BROWSER_ADAPTER", LocalBrowserWorkerAdapter, approved_roots, staging_dir, autonomy_mode
        ).execute(tool_id, dict(arguments or {}))
    if tool_id in _DESKTOP_TOOL_SET:
        from sunday_worker.windows.desktop import LocalWindowsDesktopAdapter

        return _get_adapter_singleton(
            "_DESKTOP_ADAPTER", LocalWindowsDesktopAdapter, approved_roots, staging_dir, autonomy_mode
        ).execute(tool_id, dict(arguments or {}))
    if tool_id in _VISION_TOOL_SET:
        from sunday_worker.vision.adapter import LocalVisionWorkerAdapter

        return _get_adapter_singleton(
            "_VISION_ADAPTER", LocalVisionWorkerAdapter, approved_roots, staging_dir, autonomy_mode
        ).execute(tool_id, dict(arguments or {}))
    raise ValueError("unregistered tool")
