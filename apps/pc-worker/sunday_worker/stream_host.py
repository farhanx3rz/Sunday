"""Supervisor for the headless SundayStream (WebRTC 120fps) sidecar."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
from typing import Any, Dict, Optional, Tuple
from uuid import uuid4

logger = logging.getLogger("sunday_worker.stream_host")


def find_stream_host_binary() -> Optional[Path]:
    """Locate sunday_stream_host.exe on Windows."""
    if sys.platform != "win32":
        return None
    explicit = os.environ.get("SUNDAY_STREAM_HOST_BIN", "").strip()
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p
    worker_pkg = Path(__file__).resolve().parent
    repo_root = worker_pkg.parents[2]
    candidates = [
        worker_pkg / "_bin" / "sunday_stream_host.exe",
        repo_root / "third_party" / "tailremote" / "build" / "Release" / "sunday_stream_host.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


class StreamHostSupervisor:
    """Manages a single lazy-started sunday_stream_host.exe subprocess via NDJSON stdio."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._stdout_queue: queue.Queue[Optional[str]] = queue.Queue()
        self._reader_thread: Optional[threading.Thread] = None

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _start_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        exe = find_stream_host_binary()
        if exe is None:
            raise FileNotFoundError("sunday_stream_host.exe not found; run scripts/build_stream_host.ps1")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        self._stdout_queue = queue.Queue()
        proc = subprocess.Popen(
            [str(exe)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
        self._proc = proc

        def _read_stdout() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    self._stdout_queue.put(line)
            except Exception:
                pass
            finally:
                self._stdout_queue.put(None)

        t = threading.Thread(target=_read_stdout, name="sunday-stream-host-stdout", daemon=True)
        t.start()
        self._reader_thread = t

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            if proc is None:
                return
            try:
                if proc.poll() is None and proc.stdin is not None:
                    proc.stdin.write(json.dumps({"id": "stop", "cmd": "shutdown"}) + "\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

    def request(
        self,
        cmd: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        timeout: float = 12.0,
    ) -> Tuple[bool, int, Dict[str, Any], Optional[str]]:
        if cmd == "stop":
            self.stop()
            return True, 200, {"stopped": True}, None

        with self._lock:
            for attempt in range(2):
                try:
                    self._start_locked()
                except FileNotFoundError as exc:
                    return False, 503, {}, str(exc)
                except Exception as exc:
                    return False, 500, {}, f"Failed to start stream host: {exc}"

                proc = self._proc
                if proc is None or proc.stdin is None:
                    return False, 500, {}, "Stream host stdin unavailable"

                req_id = uuid4().hex[:12]
                msg = json.dumps({"id": req_id, "cmd": cmd, "payload": payload or {}}, separators=(",", ":"))
                try:
                    proc.stdin.write(msg + "\n")
                    proc.stdin.flush()
                except Exception as exc:
                    self.stop()
                    if attempt == 0:
                        continue
                    return False, 502, {}, f"Stream host write failed: {exc}"

                deadline = threading.Event()
                del deadline
                import time

                end_at = time.monotonic() + timeout
                while True:
                    rem = max(0.05, end_at - time.monotonic())
                    try:
                        raw_line = self._stdout_queue.get(timeout=rem)
                    except queue.Empty:
                        self.stop()
                        return False, 504, {}, f"Stream host timed out on '{cmd}'"

                    if raw_line is None:
                        self.stop()
                        if attempt == 0:
                            break
                        return False, 502, {}, "Stream host exited unexpectedly"

                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    try:
                        parsed = json.loads(stripped)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(parsed, dict):
                        continue
                    if parsed.get("id") not in (req_id, ""):
                        continue
                    ok = bool(parsed.get("ok", False))
                    status_code = int(parsed.get("status") or (200 if ok else 500))
                    data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
                    err = parsed.get("error")
                    return ok, status_code, data, str(err) if err else None

        return False, 500, {}, "Stream host unavailable"


_SUPERVISOR_LOCK = threading.Lock()
_SUPERVISOR: Optional[StreamHostSupervisor] = None


def get_stream_host_supervisor() -> StreamHostSupervisor:
    global _SUPERVISOR
    with _SUPERVISOR_LOCK:
        if _SUPERVISOR is None:
            _SUPERVISOR = StreamHostSupervisor()
        return _SUPERVISOR


def stop_stream_host_supervisor() -> None:
    global _SUPERVISOR
    with _SUPERVISOR_LOCK:
        if _SUPERVISOR is not None:
            _SUPERVISOR.stop()
