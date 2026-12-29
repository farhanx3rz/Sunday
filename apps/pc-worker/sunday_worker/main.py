"""Outbound worker bootstrap for the single harmless diagnostic fixture."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import asyncio
import inspect
import os
import platform
import sys
import threading
from typing import Any, Awaitable, Callable, Sequence

from sunday.device_protocol.contracts import (
    CapabilityStatus,
    DeviceCancel,
    DeviceCapabilityReport,
    DeviceEnvironment,
    DeviceHeartbeat,
    DeviceHello,
    DeviceResultAck,
    DeviceStreamSignal,
    DeviceStreamSignalReply,
    DeviceTaskAck,
    DeviceTaskEnvelope,
    DeviceTaskReject,
    DeviceTaskResult,
    register_protocol_tool,
)
from sunday.autonomy.registry import (
    PHASE7_AUTONOMY_TOOL_IDS,
    PHASE7_BROWSER_TOOL_IDS,
    PHASE7_DESKTOP_TOOL_IDS,
    PHASE7_FILES_TOOL_IDS,
    PHASE7_PROCESS_TOOL_IDS,
    PHASE7_SYSTEM_TOOL_IDS,
    PHASE7_TERMINAL_TOOL_IDS,
    PHASE7_WORKER_TOOL_IDS,
)
from sunday.browser.registry import PHASE4_BROWSER_TOOL_IDS
from sunday.desktop.registry import PHASE5_DESKTOP_TOOL_IDS
from sunday.files.registry import PHASE3_FILESYSTEM_TOOL_IDS
from sunday.tools.contracts import ToolError
from sunday.vision.registry import PHASE6_VISION_WORKER_TOOL_IDS

for _fs_tool in (
    *PHASE3_FILESYSTEM_TOOL_IDS,
    *PHASE4_BROWSER_TOOL_IDS,
    *PHASE5_DESKTOP_TOOL_IDS,
    *PHASE6_VISION_WORKER_TOOL_IDS,
    *PHASE7_AUTONOMY_TOOL_IDS,
):
    register_protocol_tool(_fs_tool)
register_protocol_tool("system.run_command")


def _collect_device_environment() -> DeviceEnvironment:
    """Capture actual user profile folders and filesystem roots of the worker PC."""
    home_dir = Path.home()
    home_str = str(home_dir)
    desktop_dir = home_dir / "Desktop"
    downloads_dir = home_dir / "Downloads"
    documents_dir = home_dir / "Documents"
    drives: list[str] = []
    if os.name == "nt":
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = f"{letter}:\\"
            if os.path.exists(drive):
                drives.append(drive)
    else:
        drives.append("/")
    return DeviceEnvironment(
        os_name=platform.system().lower() or ("windows" if os.name == "nt" else "posix"),
        user_home=home_str,
        desktop=str(desktop_dir) if desktop_dir.exists() else os.path.join(home_str, "Desktop"),
        downloads=str(downloads_dir) if downloads_dir.exists() else os.path.join(home_str, "Downloads"),
        documents=str(documents_dir) if documents_dir.exists() else os.path.join(home_str, "Documents"),
        cwd=os.getcwd(),
        drives=drives,
    )
from .cache import BoundedResultCache, CacheCapacityError, DurableEncryptedResultCache
from .config import WorkerConfig
from .dispatcher import execute, reset_worker_adapters
from .security import (
    ensure_user_session_for_interactive_tool,
    get_device_credential,
    get_windows_session_id,
    is_interactive_user_session,
    validate_lease,
)
from .transport import WorkerTransport


def _maybe_inject_upload_failure_once() -> bool:
    """TEST-ONLY (requires SUNDAY_TESTING=1): if SUNDAY_INJECT_UPLOAD_FAIL_ONCE points to a file, unlink it and return True."""
    if os.environ.get("SUNDAY_TESTING", "").strip() != "1":
        return False
    marker = os.environ.get("SUNDAY_INJECT_UPLOAD_FAIL_ONCE", "").strip()
    if not marker:
        return False
    p = Path(marker)
    try:
        if p.is_file():
            p.unlink()
            return True
    except OSError:
        pass
    return False


def _maybe_inject_upload_fail_after_send_once() -> bool:
    """TEST-ONLY (requires SUNDAY_TESTING=1): if SUNDAY_INJECT_UPLOAD_FAIL_AFTER_SEND_ONCE points to a file, unlink it and return True."""
    if os.environ.get("SUNDAY_TESTING", "").strip() != "1":
        return False
    marker = os.environ.get("SUNDAY_INJECT_UPLOAD_FAIL_AFTER_SEND_ONCE", "").strip()
    if not marker:
        return False
    p = Path(marker)
    try:
        if p.is_file():
            p.unlink()
            return True
    except OSError:
        pass
    return False


_OFFLINE_LOCK_CACHE_LOCK = threading.Lock()
_OFFLINE_LOCK_CACHE: tuple[str, str, int, int, bool] | None = None


def _offline_locked() -> bool:
    """Consult Sunday's durable lock signal with fast mtime/size stat caching."""
    global _OFFLINE_LOCK_CACHE
    try:
        from sunday.core.network_policy import network_policy

        active_path = str(network_policy.state_store._active_path())
        env_override = os.environ.get("SUNDAY_SECURITY_STATE_FILE", "")
        try:
            st = os.stat(active_path)
            mtime_ns = int(st.st_mtime_ns)
            st_size = int(st.st_size)
        except OSError:
            mtime_ns = -1
            st_size = -1

        with _OFFLINE_LOCK_CACHE_LOCK:
            cached = _OFFLINE_LOCK_CACHE
            if (
                cached is not None
                and cached[0] == active_path
                and cached[1] == env_override
                and cached[2] == mtime_ns
                and cached[3] == st_size
                and mtime_ns >= 0
            ):
                return cached[4]

        locked = network_policy.state_store.load().offline_lock.value == "locked"
        with _OFFLINE_LOCK_CACHE_LOCK:
            _OFFLINE_LOCK_CACHE = (active_path, env_override, mtime_ns, st_size, locked)
        return locked
    except Exception:
        # A worker cannot make a network decision without readable lock state.
        # Explicit installer lock remains a conservative fallback.
        return os.environ.get("SUNDAY_OFFLINE_LOCK", "").lower() in {"1", "true", "on"}


class WorkerRuntime:
    """Constrained execution runtime with durable crash recovery and lease enforcement."""

    def __init__(
        self,
        config: WorkerConfig,
        cache: DurableEncryptedResultCache | BoundedResultCache | None = None,
        executor: Callable[..., dict] | None = None,
        *,
        approved_roots: Sequence[str] | None = None,
    ) -> None:
        self.config = config
        self.approved_roots: tuple[str, ...] = (
            tuple(str(r) for r in approved_roots)
            if approved_roots is not None
            else tuple(str(r) for r in config.approved_roots)
        )
        if cache is None:
            key_target = config.cache_key_target
            if key_target == "Sunday/WorkerCacheKey":
                key_target = f"Sunday/WorkerCacheKey/{config.device_id}"
            self.cache: DurableEncryptedResultCache | BoundedResultCache = DurableEncryptedResultCache(
                config.resolved_cache_path(),
                credential_target=key_target,
            )
        else:
            self.cache = cache
        self.executor = executor or execute
        sig = inspect.signature(self.executor)
        params = sig.parameters
        self._exec_simple_3arg = len(params) <= 3 and not any(
            p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
            for p in params.values()
        )
        self._exec_has_approved_roots = "approved_roots" in params
        self._exec_has_autonomy_mode = "autonomy_mode" in params
        self._exec_has_approval_receipt = "approval_receipt" in params
        self._exec_has_protect_destructive = "protect_destructive" in params
        self._cancelled_invocations: set[str] = set()
        self._active_tasks: dict[str, asyncio.Task[dict]] = {}

    def _has_approved_roots(self) -> bool:
        return bool(self.approved_roots or os.environ.get("SUNDAY_WORKER_APPROVED_ROOTS", "").strip())

    def advertised_capabilities(self) -> list[str]:
        interactive = is_interactive_user_session()
        caps = ["worker.diagnostics", "worker.batch", "system.info", "system.packages"]
        if sys.platform == "win32":
            caps.extend(["system.services", "windows.registry", "windows.task_schedule"])
        if self._has_approved_roots():
            caps.extend([
                "system.run_command",
                "worker.checkpoint_create",
                "worker.checkpoint_rollback",
                *PHASE3_FILESYSTEM_TOOL_IDS,
                *PHASE7_FILES_TOOL_IDS,
                *PHASE7_TERMINAL_TOOL_IDS,
                *PHASE7_PROCESS_TOOL_IDS,
            ])
        if interactive:
            caps.extend([
                *PHASE4_BROWSER_TOOL_IDS,
                *PHASE7_BROWSER_TOOL_IDS,
                *PHASE5_DESKTOP_TOOL_IDS,
                *PHASE7_DESKTOP_TOOL_IDS,
                *PHASE6_VISION_WORKER_TOOL_IDS,
                "system.notify",
            ])
            if sys.platform == "win32":
                from .stream_host import find_stream_host_binary

                if find_stream_host_binary() is not None:
                    caps.append("stream.webrtc_120fps")
        return caps

    def hello_message(self) -> dict:
        return DeviceHello(
            correlation_id=self.config.device_id,
            device_id=self.config.device_id,
            credential_epoch=self.config.credential_epoch,
            worker_version=self.config.worker_version,
            os_version=platform.platform()[:128],
            session_id=get_windows_session_id(),
            interactive_session=is_interactive_user_session(),
            capabilities=self.advertised_capabilities(),
            environment=_collect_device_environment(),
        ).model_dump(mode="json")

    def capability_report_message(self) -> dict:
        interactive = is_interactive_user_session()
        has_roots = self._has_approved_roots()
        caps = [
            CapabilityStatus(
                capability="worker.diagnostics",
                healthy=True,
                version="1",
                details={"interactive_session": interactive},
            ),
            CapabilityStatus(
                capability="system.run_command",
                healthy=has_roots,
                version="1",
                details={"approved_roots_configured": has_roots},
            ),
        ]
        for tool_id in PHASE3_FILESYSTEM_TOOL_IDS:
            caps.append(
                CapabilityStatus(
                    capability=tool_id,
                    healthy=has_roots,
                    version="1",
                    details={"approved_roots_configured": has_roots},
                )
            )
        for tool_id in PHASE4_BROWSER_TOOL_IDS:
            caps.append(
                CapabilityStatus(
                    capability=tool_id,
                    healthy=interactive and not _offline_locked(),
                    version="1",
                    details={"interactive_session": interactive, "offline_locked": _offline_locked()},
                )
            )
        for tool_id in PHASE5_DESKTOP_TOOL_IDS:
            caps.append(
                CapabilityStatus(
                    capability=tool_id,
                    healthy=interactive and sys.platform == "win32",
                    version="1",
                    details={"interactive_session": interactive},
                )
            )
        for tool_id in PHASE6_VISION_WORKER_TOOL_IDS:
            caps.append(
                CapabilityStatus(
                    capability=tool_id,
                    healthy=interactive,
                    version="1",
                    details={"interactive_session": interactive},
                )
            )
        for tool_id in (*PHASE7_WORKER_TOOL_IDS, *PHASE7_FILES_TOOL_IDS, *PHASE7_TERMINAL_TOOL_IDS, *PHASE7_PROCESS_TOOL_IDS):
            caps.append(
                CapabilityStatus(
                    capability=tool_id,
                    healthy=has_roots,
                    version="1",
                    details={"approved_roots_configured": has_roots},
                )
            )
        for tool_id in PHASE7_BROWSER_TOOL_IDS:
            caps.append(
                CapabilityStatus(
                    capability=tool_id,
                    healthy=interactive and not _offline_locked(),
                    version="1",
                    details={"interactive_session": interactive, "offline_locked": _offline_locked()},
                )
            )
        for tool_id in PHASE7_DESKTOP_TOOL_IDS:
            caps.append(
                CapabilityStatus(
                    capability=tool_id,
                    healthy=interactive and sys.platform == "win32",
                    version="1",
                    details={"interactive_session": interactive},
                )
            )
        for tool_id in PHASE7_SYSTEM_TOOL_IDS:
            win_only = tool_id in {"system.services", "windows.registry", "windows.task_schedule"}
            needs_ui = tool_id == "system.notify"
            caps.append(
                CapabilityStatus(
                    capability=tool_id,
                    healthy=(not win_only or sys.platform == "win32") and (not needs_ui or interactive),
                    version="1",
                    details={"interactive_session": interactive},
                )
            )
        if sys.platform == "win32":
            from .stream_host import find_stream_host_binary

            has_stream_bin = find_stream_host_binary() is not None
            if has_stream_bin:
                caps.append(
                    CapabilityStatus(
                        capability="stream.webrtc_120fps",
                        healthy=interactive and not _offline_locked(),
                        version="1",
                        details={"interactive_session": interactive, "offline_locked": _offline_locked()},
                    )
                )
        return DeviceCapabilityReport(
            correlation_id=self.config.device_id,
            device_id=self.config.device_id,
            credential_epoch=self.config.credential_epoch,
            worker_version=self.config.worker_version,
            os_version=platform.platform()[:128],
            session_id=get_windows_session_id(),
            interactive_session=interactive,
            capabilities=caps,
        ).model_dump(mode="json")

    async def on_connected(self, send: Callable[[dict], Awaitable[None]]) -> None:
        await send(self.hello_message())
        await send(self.capability_report_message())
        if isinstance(self.cache, DurableEncryptedResultCache):
            for key, pending_result in self.cache.pending_uploads():
                await send(pending_result)
                self.cache.mark_uploaded_pending_ack(key)

    async def handle_message(self, data: dict, send: Callable[[dict], Awaitable[None]]) -> None:
        kind = data.get("message_type")
        if kind == "device.refresh_capabilities":
            await send(self.capability_report_message())
            return

        if kind == "device.result_ack":
            ack_msg = DeviceResultAck.model_validate(data)
            if str(ack_msg.device_id) != str(self.config.device_id):
                return
            if isinstance(self.cache, DurableEncryptedResultCache):
                self.cache.mark_acknowledged_by_invocation(
                    str(ack_msg.invocation_id),
                    result_message_id=str(ack_msg.result_message_id),
                )
            return

        if kind == "device.cancel":
            cancel = DeviceCancel.model_validate(data)
            if str(cancel.device_id) != str(self.config.device_id):
                return
            inv_key = str(cancel.invocation_id)
            self._cancelled_invocations.add(inv_key)
            if len(self._cancelled_invocations) > 1024:
                self._cancelled_invocations.pop()
            running = self._active_tasks.get(inv_key)
            if running and not running.done():
                running.cancel()
            return

        if kind == "device.stream_signal":
            from .stream_host import get_stream_host_supervisor, stop_stream_host_supervisor

            sig = DeviceStreamSignal.model_validate(data)
            if str(sig.device_id) != str(self.config.device_id):
                return
            if _offline_locked():
                stop_stream_host_supervisor()
                reply = DeviceStreamSignalReply(
                    request_id=sig.request_id,
                    device_id=sig.device_id,
                    ok=False,
                    status_code=403,
                    error="OFFLINE LOCK active",
                )
                await send(reply.model_dump(mode="json"))
                return
            try:
                ensure_user_session_for_interactive_tool("desktop.capture_screenshot")
            except PermissionError as exc:
                reply = DeviceStreamSignalReply(
                    request_id=sig.request_id,
                    device_id=sig.device_id,
                    ok=False,
                    status_code=403,
                    error=str(exc),
                )
                await send(reply.model_dump(mode="json"))
                return
            ok, status_code, res_data, err_msg = await asyncio.to_thread(
                get_stream_host_supervisor().request,
                sig.action,
                sig.payload,
            )
            reply = DeviceStreamSignalReply(
                request_id=sig.request_id,
                device_id=sig.device_id,
                ok=ok,
                status_code=status_code,
                data=res_data,
                error=err_msg,
            )
            await send(reply.model_dump(mode="json"))
            return

        if kind != "device.task":
            return

        try:
            envelope = DeviceTaskEnvelope.model_validate(data)
            validate_lease(envelope, self.config.device_id, self.config.credential_epoch)
            ensure_user_session_for_interactive_tool(envelope.tool_id)

            inv_key = str(envelope.invocation_id)
            if inv_key in self._cancelled_invocations:
                self._cancelled_invocations.discard(inv_key)
                reject = DeviceTaskReject(
                    correlation_id=envelope.correlation_id,
                    device_id=envelope.device_id,
                    dispatch_id=envelope.dispatch_id,
                    lease_id=envelope.lease_id,
                    invocation_id=envelope.invocation_id,
                    reason="invocation cancelled before execution",
                )
                await send(reject.model_dump(mode="json"))
                return

            idemp_key = str(envelope.idempotency_key)
            cached = self.cache.get(idemp_key)
            if cached:
                await send(cached)
                if isinstance(self.cache, DurableEncryptedResultCache):
                    self.cache.mark_uploaded_pending_ack(idemp_key)
                return

            ack = DeviceTaskAck(
                correlation_id=envelope.correlation_id,
                device_id=envelope.device_id,
                dispatch_id=envelope.dispatch_id,
                lease_id=envelope.lease_id,
                invocation_id=envelope.invocation_id,
            )
            ack_payload = ack.model_dump(mode="json")
            if isinstance(self.cache, DurableEncryptedResultCache):
                try:
                    self.cache.record_pre_execution(envelope, ack_payload)
                except CacheCapacityError:
                    reject = DeviceTaskReject(
                        correlation_id=envelope.correlation_id,
                        device_id=envelope.device_id,
                        dispatch_id=envelope.dispatch_id,
                        lease_id=envelope.lease_id,
                        invocation_id=envelope.invocation_id,
                        reason="worker result cache saturated",
                    )
                    await send(reject.model_dump(mode="json"))
                    return

            await send(ack_payload)

            async def _run_tool() -> dict:
                if self._exec_simple_3arg:
                    return await asyncio.to_thread(
                        self.executor,
                        envelope.tool_id,
                        self.config.device_id,
                        envelope.protocol_version,
                    )
                kwargs: dict[str, Any] = {}
                if self._exec_has_approved_roots and self.approved_roots:
                    kwargs["approved_roots"] = self.approved_roots
                if self._exec_has_autonomy_mode:
                    kwargs["autonomy_mode"] = getattr(envelope, "autonomy_mode", "restricted")
                if self._exec_has_approval_receipt:
                    kwargs["approval_receipt"] = getattr(envelope, "approval_receipt", None)
                if self._exec_has_protect_destructive:
                    kwargs["protect_destructive"] = True
                return await asyncio.to_thread(
                    self.executor,
                    envelope.tool_id,
                    self.config.device_id,
                    envelope.protocol_version,
                    envelope.arguments,
                    **kwargs,
                )

            task = asyncio.create_task(_run_tool())
            self._active_tasks[inv_key] = task
            tool_success = True
            tool_summary = (
                "diagnostic fixture completed"
                if envelope.tool_id == "worker.diagnostics"
                else f"tool {envelope.tool_id} completed"
            )
            exec_timeout = self.config.execution_timeout_seconds
            if envelope.tool_id == "system.run_command":
                try:
                    req_to = float((envelope.arguments or {}).get("timeout") or 300.0)
                except (TypeError, ValueError):
                    req_to = 300.0
                exec_timeout = max(exec_timeout, min(req_to, 1800.0))
            if envelope.deadline is not None:
                dl = envelope.deadline if envelope.deadline.tzinfo is not None else envelope.deadline.replace(tzinfo=timezone.utc)
                remaining = (dl - datetime.now(timezone.utc)).total_seconds()
                if remaining > 0:
                    exec_timeout = max(exec_timeout, min(remaining, 1800.0))
            try:
                evidence = await asyncio.wait_for(task, timeout=exec_timeout)
            except asyncio.CancelledError:
                reject = DeviceTaskReject(
                    correlation_id=envelope.correlation_id,
                    device_id=envelope.device_id,
                    dispatch_id=envelope.dispatch_id,
                    lease_id=envelope.lease_id,
                    invocation_id=envelope.invocation_id,
                    reason="cancelled during execution",
                )
                await send(reject.model_dump(mode="json"))
                return
            except ToolError as exc:
                tool_success = False
                tool_summary = exc.detail.message[:1024]
                evidence = {"error_code": exc.detail.code, "details": exc.detail.details}
            except Exception as exc:
                if isinstance(self.cache, DurableEncryptedResultCache):
                    serialized = self.cache.record_unexpected_failure(
                        envelope,
                        f"unexpected worker error: {type(exc).__name__}",
                    )
                    await send(serialized)
                    self.cache.mark_uploaded_pending_ack(idemp_key)
                    return
                tool_success = False
                tool_summary = f"unexpected worker error: {type(exc).__name__}"
                evidence = {"error_code": "execution_error"}
            finally:
                self._active_tasks.pop(inv_key, None)

            result = DeviceTaskResult(
                correlation_id=envelope.correlation_id,
                device_id=envelope.device_id,
                dispatch_id=envelope.dispatch_id,
                lease_id=envelope.lease_id,
                invocation_id=envelope.invocation_id,
                success=tool_success,
                summary=tool_summary,
                evidence=evidence,
            )
            serialized = result.model_dump(mode="json")
            if isinstance(self.cache, DurableEncryptedResultCache):
                self.cache.record_completed_before_upload(idemp_key, serialized)
            else:
                self.cache.put(idemp_key, serialized)

            if _maybe_inject_upload_failure_once():
                raise OSError("TEST_INJECTED_UPLOAD_FAILURE_ONCE")

            await send(serialized)
            if isinstance(self.cache, DurableEncryptedResultCache):
                self.cache.mark_uploaded_pending_ack(idemp_key)
            if _maybe_inject_upload_fail_after_send_once():
                raise OSError("TEST_INJECTED_UPLOAD_FAILURE_AFTER_SEND_ONCE")
        except Exception as exc:
            if "TEST_INJECTED_UPLOAD_FAILURE_ONCE" in str(exc) or "TEST_INJECTED_UPLOAD_FAILURE_AFTER_SEND_ONCE" in str(exc):
                raise
            # The error is deliberately bounded and carries no OS, secret, or
            # arbitrary-command detail.
            if all(key in data for key in ("correlation_id", "device_id", "dispatch_id", "lease_id", "invocation_id")):
                reject = DeviceTaskReject(
                    correlation_id=data["correlation_id"],
                    device_id=data["device_id"],
                    dispatch_id=data["dispatch_id"],
                    lease_id=data["lease_id"],
                    invocation_id=data["invocation_id"],
                    reason="invalid or unexecutable fixture lease",
                )
                await send(reject.model_dump(mode="json"))


async def _run(config: WorkerConfig, credential: str) -> None:
    runtime = WorkerRuntime(config)
    beats_task: asyncio.Task[None] | None = None

    async def connected(send) -> None:
        nonlocal beats_task
        if beats_task is not None and not beats_task.done():
            beats_task.cancel()
        await runtime.on_connected(send)

        # Heartbeats are tied to this socket and therefore stop immediately on
        # reconnect, shutdown, or OFFLINE LOCK.
        async def beats() -> None:
            while transport.connected and not _offline_locked():
                await asyncio.sleep(30)
                if transport.connected and not _offline_locked():
                    try:
                        await send(
                            DeviceHeartbeat(
                                correlation_id=config.device_id,
                                device_id=config.device_id,
                                credential_epoch=config.credential_epoch,
                                capabilities=runtime.advertised_capabilities(),
                                active_invocation_ids=list(runtime._active_tasks.keys())[:16],
                            ).model_dump(mode="json")
                        )
                    except Exception:
                        break

        beats_task = asyncio.create_task(beats())

    transport = WorkerTransport(
        config,
        credential,
        runtime.handle_message,
        _offline_locked,
        connected,
        on_offline_lock=reset_worker_adapters,
    )
    try:
        await transport.run()
    finally:
        if beats_task is not None and not beats_task.done():
            beats_task.cancel()
        try:
            reset_worker_adapters()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(prog="sunday-pc-worker", description="Sunday Phase 0.5 constrained PC worker")
    parser.add_argument("--version", action="store_true", help="Print worker version and exit")
    parser.add_argument("--health-check", action="store_true", help="Run worker local security/capability self-check and exit")
    parser.add_argument("--egress-probe", metavar="HOST:PORT", help="Attempt a single TCP connection to verify OS firewall egress blocking (exits 0 when blocked)")
    args = parser.parse_args(argv)

    if args.egress_probe:
        import socket
        host, sep, port_str = args.egress_probe.rpartition(":")
        if not sep or not host:
            print(json.dumps({"blocked": False, "error": "invalid_target"}))
            return 2
        try:
            with socket.create_connection((host, int(port_str)), timeout=2.0):
                print(json.dumps({"blocked": False, "target": args.egress_probe}))
                return 2
        except OSError as exc:
            print(json.dumps({"blocked": True, "target": args.egress_probe, "error": str(exc)}))
            return 0

    all_supported = sorted(
        [
            "worker.diagnostics",
            "system.run_command",
            *PHASE3_FILESYSTEM_TOOL_IDS,
            *PHASE4_BROWSER_TOOL_IDS,
            *PHASE5_DESKTOP_TOOL_IDS,
            *PHASE6_VISION_WORKER_TOOL_IDS,
            *PHASE7_AUTONOMY_TOOL_IDS,
        ]
    )

    if args.version:
        print(
            json.dumps(
                {
                    "worker": "sunday-pc-worker",
                    "version": "0.2.0",
                    "capabilities": ["worker.diagnostics"],
                    "supported_capabilities": all_supported,
                }
            )
        )
        return 0

    if args.health_check:
        sid = get_windows_session_id()
        print(
            json.dumps(
                {
                    "worker": "sunday-pc-worker",
                    "version": "0.2.0",
                    "offline_locked": _offline_locked(),
                    "windows_session_id": sid,
                    "interactive_session": is_interactive_user_session(sid),
                    "capabilities": ["worker.diagnostics"],
                    "supported_capabilities": all_supported,
                }
            )
        )
        return 0

    if _offline_locked():
        return 0
    raw_roots = os.environ.get("SUNDAY_WORKER_APPROVED_ROOTS", "")
    parsed_roots = tuple(p.strip() for p in raw_roots.split(os.pathsep) if p.strip())
    config = WorkerConfig(
        cloud_url=os.environ["SUNDAY_WORKER_CLOUD_URL"],
        device_id=os.environ["SUNDAY_WORKER_DEVICE_ID"],
        credential_epoch=int(os.environ.get("SUNDAY_WORKER_CREDENTIAL_EPOCH", "1")),
        tls_ca_file=os.environ.get("SUNDAY_WORKER_TLS_CA_FILE"),
        approved_roots=parsed_roots,
    )
    credential_target = os.environ.get("SUNDAY_WORKER_CREDENTIAL_TARGET")
    asyncio.run(_run(config, get_device_credential(credential_target) if credential_target else get_device_credential()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
