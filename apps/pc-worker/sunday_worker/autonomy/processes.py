"""Managed background process / daemon runner with bounded log capture."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
from typing import Any, Dict, Iterable, List, Optional, Sequence
from uuid import uuid4

import psutil

from sunday.autonomy.contracts import (
    BackgroundJobInfo,
    ProcessKillInput,
    ProcessKillOutput,
    ProcessLogsInput,
    ProcessLogsOutput,
    ProcessStartInput,
    ProcessStartOutput,
    ProcessStatusInput,
    ProcessStatusOutput,
)
from sunday.core.audit import redact_secrets
from sunday.files.path_safety import PathSafetyGuard
from sunday.tools.contracts import ToolError
from sunday_worker.files.adapter import _resolve_approved_roots

from .terminal import _scrubbed_env


@dataclass
class _ManagedJob:
    job_id: str
    pid: int
    label: Optional[str]
    command: str
    cwd: str
    started_at: str
    proc: subprocess.Popen[bytes]
    stdout_lines: deque[str] = field(default_factory=lambda: deque(maxlen=1000))
    stderr_lines: deque[str] = field(default_factory=lambda: deque(maxlen=1000))
    lock: threading.Lock = field(default_factory=threading.Lock)


class BackgroundProcessManager:
    """Starts, monitors, reads logs from, and terminates background processes."""

    MAX_JOBS = 16

    def __init__(
        self,
        *,
        approved_roots: Optional[Sequence[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
        self._guard = PathSafetyGuard(self.approved_roots)
        self._jobs: Dict[str, _ManagedJob] = {}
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
    def _pump_stream(stream: Any, target: deque[str], lock: threading.Lock) -> None:
        if stream is None:
            return
        try:
            for raw_line in iter(stream.readline, b""):
                text = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                with lock:
                    target.append(text)
        except Exception:
            pass

    def start_job(self, req: ProcessStartInput) -> Dict[str, Any]:
        with self._lock:
            if len(self._jobs) >= self.MAX_JOBS:
                # Prune oldest finished job
                finished = [jid for jid, j in self._jobs.items() if j.proc.poll() is not None]
                if finished:
                    self._jobs.pop(finished[0], None)
                if len(self._jobs) >= self.MAX_JOBS:
                    raise ToolError("capacity_exceeded", f"Maximum {self.MAX_JOBS} background jobs active")

            if req.cwd and req.cwd.strip():
                cwd_path = self._guard.resolve_and_validate(req.cwd.strip(), must_exist=True)
                if not cwd_path.is_dir():
                    raise ToolError("validation_error", f"process.start cwd is not a directory: {cwd_path}")
                resolved_cwd = str(cwd_path)
            else:
                resolved_cwd = self.approved_roots[0] if self.approved_roots else os.getcwd()

            if isinstance(req.argv, list) and req.argv:
                cmd_arg: Any = [str(a) for a in req.argv]
                use_shell = False
            else:
                tokens = shlex.split(req.command, posix=(os.name != "nt"))
                if os.name == "nt":
                    tokens = [
                        t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in {"'", '"'} else t
                        for t in tokens
                    ]
                cmd_arg = tokens if tokens else req.command
                use_shell = not bool(tokens)

            creationflags = 0
            if sys.platform == "win32":
                creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW

            try:
                proc = subprocess.Popen(
                    cmd_arg,
                    shell=use_shell,
                    cwd=resolved_cwd,
                    env=_scrubbed_env(),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=creationflags,
                )
            except OSError as exc:
                raise ToolError("execution_failed", f"Failed to start background process: {exc}") from exc

            job_id = f"job_{uuid4().hex[:10]}"
            started_at = datetime.now(timezone.utc).isoformat()
            job = _ManagedJob(
                job_id=job_id,
                pid=int(proc.pid),
                label=req.label,
                command=req.command,
                cwd=resolved_cwd,
                started_at=started_at,
                proc=proc,
            )
            threading.Thread(
                target=self._pump_stream,
                args=(proc.stdout, job.stdout_lines, job.lock),
                name=f"sunday-job-out-{job_id}",
                daemon=True,
            ).start()
            threading.Thread(
                target=self._pump_stream,
                args=(proc.stderr, job.stderr_lines, job.lock),
                name=f"sunday-job-err-{job_id}",
                daemon=True,
            ).start()
            self._jobs[job_id] = job
            return ProcessStartOutput(
                job_id=job_id,
                pid=job.pid,
                command=job.command,
                cwd=resolved_cwd,
                started_at=started_at,
            ).model_dump(mode="json")

    def status_jobs(self, req: ProcessStatusInput) -> Dict[str, Any]:
        with self._lock:
            targets = [self._jobs[req.job_id]] if (req.job_id and req.job_id in self._jobs) else (
                [] if req.job_id else list(self._jobs.values())
            )
            if req.job_id and not targets:
                raise ToolError("not_found", f"Background job '{req.job_id}' not found")

        infos: List[BackgroundJobInfo] = []
        running_count = 0
        for job in targets:
            rc = job.proc.poll()
            alive = rc is None
            if alive:
                running_count += 1
            cpu_pct = 0.0
            mem_mb = 0.0
            if alive:
                try:
                    p = psutil.Process(job.pid)
                    cpu_pct = round(float(p.cpu_percent(interval=0.0)), 2)
                    mem_mb = round(float(p.memory_info().rss) / (1024 * 1024), 2)
                except Exception:
                    pass
            infos.append(
                BackgroundJobInfo(
                    job_id=job.job_id,
                    pid=job.pid,
                    label=job.label,
                    command=job.command,
                    cwd=job.cwd,
                    alive=alive,
                    exit_code=rc,
                    started_at=job.started_at,
                    cpu_percent=cpu_pct,
                    memory_mb=mem_mb,
                )
            )
        return ProcessStatusOutput(jobs=infos, running_count=running_count).model_dump(mode="json")

    def read_logs(self, req: ProcessLogsInput) -> Dict[str, Any]:
        with self._lock:
            job = self._jobs.get(req.job_id)
            if job is None:
                raise ToolError("not_found", f"Background job '{req.job_id}' not found")
        with job.lock:
            out_lines = list(job.stdout_lines)[-req.tail_lines :] if req.stream in {"both", "stdout"} else []
            err_lines = list(job.stderr_lines)[-req.tail_lines :] if req.stream in {"both", "stderr"} else []
            truncated = len(job.stdout_lines) > req.tail_lines or len(job.stderr_lines) > req.tail_lines
        rc = job.proc.poll()
        return ProcessLogsOutput(
            job_id=job.job_id,
            stdout=redact_secrets("\n".join(out_lines)),
            stderr=redact_secrets("\n".join(err_lines)),
            alive=rc is None,
            exit_code=rc,
            truncated=truncated,
        ).model_dump(mode="json")

    def kill_job(self, req: ProcessKillInput) -> Dict[str, Any]:
        with self._lock:
            job = self._jobs.get(req.job_id)
            if job is None:
                raise ToolError("not_found", f"Background job '{req.job_id}' not found")
        if job.proc.poll() is None:
            try:
                parent = psutil.Process(job.pid)
                for child in parent.children(recursive=True):
                    try:
                        child.kill() if req.force else child.terminate()
                    except Exception:
                        pass
                parent.kill() if req.force else parent.terminate()
                job.proc.wait(timeout=3.0)
            except Exception:
                try:
                    job.proc.kill()
                except Exception:
                    pass
        rc = job.proc.poll()
        return ProcessKillOutput(
            job_id=job.job_id,
            pid=job.pid,
            killed=True,
            exit_code=rc,
        ).model_dump(mode="json")

    def close_all(self) -> None:
        with self._lock:
            jids = list(self._jobs.keys())
        for jid in jids:
            try:
                self.kill_job(ProcessKillInput(job_id=jid, force=True))
            except Exception:
                pass
        with self._lock:
            self._jobs.clear()

    def execute(self, tool_id: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_id == "process.start":
            return self.start_job(ProcessStartInput.model_validate(arguments))
        if tool_id == "process.status":
            return self.status_jobs(ProcessStatusInput.model_validate(arguments))
        if tool_id == "process.logs":
            return self.read_logs(ProcessLogsInput.model_validate(arguments))
        if tool_id == "process.kill":
            return self.kill_job(ProcessKillInput.model_validate(arguments))
        raise ValueError("unregistered tool")
