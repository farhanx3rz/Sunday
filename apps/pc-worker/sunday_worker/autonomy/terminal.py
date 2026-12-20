"""Persistent interactive terminal session manager for Full Autonomy mode."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterable, Optional, Sequence
from uuid import uuid4

from sunday.autonomy.contracts import (
    TerminalCloseInput,
    TerminalCloseOutput,
    TerminalOpenInput,
    TerminalOpenOutput,
    TerminalReadInput,
    TerminalReadOutput,
    TerminalWriteInput,
    TerminalWriteOutput,
)
from sunday.core.audit import redact_secrets
from sunday.files.path_safety import PathSafetyGuard
from sunday.tools.contracts import ToolError
from sunday_worker.files.adapter import _resolve_approved_roots

_ALLOWED_TERMINAL_ENV_KEYS = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE", "COMPUTERNAME",
    "USERNAME", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "LANG",
    "LC_ALL", "LC_CTYPE", "TERM", "TZ", "PYTHONIOENCODING", "PYTHONUTF8",
    "VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONPATH",
})


def _scrubbed_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in _ALLOWED_TERMINAL_ENV_KEYS}
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    return env


@dataclass
class _TerminalSession:
    session_id: str
    shell: str
    cwd: str
    proc: subprocess.Popen[bytes]
    buffer: deque[str] = field(default_factory=lambda: deque(maxlen=256))
    lock: threading.Lock = field(default_factory=threading.Lock)
    reader_thread: Optional[threading.Thread] = None
    closed: bool = False


class PersistentTerminalManager:
    """Manages up to 8 concurrent persistent shell sessions with bounded ring-buffered output."""

    MAX_SESSIONS = 8

    def __init__(
        self,
        *,
        approved_roots: Optional[Sequence[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
        self._guard = PathSafetyGuard(self.approved_roots)
        self._sessions: Dict[str, _TerminalSession] = {}
        self._lock = threading.RLock()

    def update_scope(
        self,
        *,
        approved_roots: Optional[Iterable[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        with self._lock:
            self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
            self._guard = PathSafetyGuard(self.approved_roots)

    @staticmethod
    def _resolve_shell(requested: Optional[str]) -> tuple[list[str], str]:
        req = (requested or "").strip().lower()
        if sys.platform == "win32":
            if req in {"cmd", "cmd.exe"}:
                exe = shutil.which("cmd.exe") or "cmd.exe"
                return [exe, "/Q"], "cmd.exe"
            if req in {"pwsh", "pwsh.exe"} and shutil.which("pwsh"):
                return [shutil.which("pwsh") or "pwsh", "-NoLogo", "-NoProfile"], "pwsh"
            ps = shutil.which("powershell.exe") or "powershell.exe"
            return [ps, "-NoLogo", "-NoProfile", "-Command", "-"], "powershell.exe"
        if req in {"sh", "/bin/sh"}:
            return ["/bin/sh"], "sh"
        bash = shutil.which("bash") or "/bin/sh"
        return [bash], Path(bash).name

    def _start_reader(self, sess: _TerminalSession) -> None:
        def _pump() -> None:
            stdout = sess.proc.stdout
            if stdout is None:
                return
            try:
                while not sess.closed:
                    chunk = stdout.read1(4096) if hasattr(stdout, "read1") else stdout.read(1)
                    if not chunk:
                        break
                    text = chunk.decode("utf-8", errors="replace")
                    with sess.lock:
                        sess.buffer.append(text)
            except Exception:
                pass

        t = threading.Thread(target=_pump, name=f"sunday-term-{sess.session_id}", daemon=True)
        sess.reader_thread = t
        t.start()

    def _drain_output(self, sess: _TerminalSession, max_bytes: int = 16384) -> tuple[str, bool]:
        with sess.lock:
            if not sess.buffer:
                return "", False
            combined = "".join(sess.buffer)
            sess.buffer.clear()
        encoded = combined.encode("utf-8", errors="replace")
        truncated = len(encoded) > max_bytes
        if truncated:
            encoded = encoded[-max_bytes:]
            combined = encoded.decode("utf-8", errors="replace")
        return redact_secrets(combined), truncated

    def open_session(self, req: TerminalOpenInput) -> Dict[str, Any]:
        with self._lock:
            # Prune exited sessions if at capacity
            if len(self._sessions) >= self.MAX_SESSIONS:
                dead = [sid for sid, s in self._sessions.items() if s.proc.poll() is not None]
                for sid in dead:
                    self._sessions.pop(sid, None)
                if len(self._sessions) >= self.MAX_SESSIONS:
                    raise ToolError("capacity_exceeded", f"Maximum {self.MAX_SESSIONS} terminal sessions active")

            if req.cwd and req.cwd.strip():
                cwd_path = self._guard.resolve_and_validate(req.cwd.strip(), must_exist=True)
                if not cwd_path.is_dir():
                    raise ToolError("validation_error", f"terminal.open cwd is not a directory: {cwd_path}")
                resolved_cwd = str(cwd_path)
            else:
                resolved_cwd = self.approved_roots[0] if self.approved_roots else os.getcwd()

            argv, shell_label = self._resolve_shell(req.shell)
            try:
                proc = subprocess.Popen(
                    argv,
                    cwd=resolved_cwd,
                    env=_scrubbed_env(),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    bufsize=0,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
            except OSError as exc:
                raise ToolError("execution_failed", f"Failed to start terminal shell '{shell_label}': {exc}") from exc

            sid = f"term_{uuid4().hex[:10]}"
            sess = _TerminalSession(session_id=sid, shell=shell_label, cwd=resolved_cwd, proc=proc)
            self._start_reader(sess)
            self._sessions[sid] = sess
            return TerminalOpenOutput(
                session_id=sid,
                pid=int(proc.pid),
                shell=shell_label,
                cwd=resolved_cwd,
            ).model_dump(mode="json")

    def _get_session(self, session_id: str) -> _TerminalSession:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                raise ToolError("not_found", f"Terminal session '{session_id}' not found")
            return sess

    def write_session(self, req: TerminalWriteInput) -> Dict[str, Any]:
        sess = self._get_session(req.session_id)
        if sess.proc.poll() is not None or sess.proc.stdin is None:
            raise ToolError("session_closed", f"Terminal session '{req.session_id}' is no longer running")
        payload = req.data
        if req.add_newline and not payload.endswith(("\n", "\r\n")):
            payload += "\r\n" if sys.platform == "win32" else "\n"
        raw = payload.encode("utf-8")
        try:
            sess.proc.stdin.write(raw)
            sess.proc.stdin.flush()
        except OSError as exc:
            raise ToolError("execution_failed", f"Failed writing to terminal '{req.session_id}': {exc}") from exc
        if req.wait_ms > 0:
            time.sleep(min(req.wait_ms, 10000) / 1000.0)
        out, _trunc = self._drain_output(sess)
        rc = sess.proc.poll()
        return TerminalWriteOutput(
            session_id=sess.session_id,
            written_bytes=len(raw),
            output=out,
            alive=rc is None,
            exit_code=rc,
        ).model_dump(mode="json")

    def read_session(self, req: TerminalReadInput) -> Dict[str, Any]:
        sess = self._get_session(req.session_id)
        if req.wait_ms > 0:
            time.sleep(min(req.wait_ms, 10000) / 1000.0)
        out, truncated = self._drain_output(sess, max_bytes=req.max_bytes)
        rc = sess.proc.poll()
        return TerminalReadOutput(
            session_id=sess.session_id,
            output=out,
            truncated=truncated,
            alive=rc is None,
            exit_code=rc,
        ).model_dump(mode="json")

    def close_session(self, req: TerminalCloseInput) -> Dict[str, Any]:
        with self._lock:
            sess = self._sessions.pop(req.session_id, None)
        if sess is None:
            raise ToolError("not_found", f"Terminal session '{req.session_id}' not found")
        sess.closed = True
        try:
            if sess.proc.stdin:
                sess.proc.stdin.close()
        except Exception:
            pass
        if sess.proc.poll() is None:
            try:
                if req.force:
                    sess.proc.kill()
                else:
                    sess.proc.terminate()
                sess.proc.wait(timeout=3.0)
            except Exception:
                try:
                    sess.proc.kill()
                except Exception:
                    pass
        rc = sess.proc.poll()
        return TerminalCloseOutput(
            session_id=sess.session_id,
            closed=True,
            exit_code=rc,
        ).model_dump(mode="json")

    def close_all(self) -> None:
        with self._lock:
            sids = list(self._sessions.keys())
        for sid in sids:
            try:
                self.close_session(TerminalCloseInput(session_id=sid, force=True))
            except Exception:
                pass

    def execute(self, tool_id: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_id == "terminal.open":
            return self.open_session(TerminalOpenInput.model_validate(arguments))
        if tool_id == "terminal.write":
            return self.write_session(TerminalWriteInput.model_validate(arguments))
        if tool_id == "terminal.read":
            return self.read_session(TerminalReadInput.model_validate(arguments))
        if tool_id == "terminal.close":
            return self.close_session(TerminalCloseInput.model_validate(arguments))
        raise ValueError("unregistered tool")
