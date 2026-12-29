"""Unified System Health Monitor for Sunday Self-Awareness.

Monitors:
- Local inference (Ollama)
- Cloud inference (Grok / OpenAI-compatible)
- PostgreSQL & pgvector
- Memory service
- PC Worker connectivity
- Voice STT (Faster-Whisper/Whistle) & TTS (Kokoro)
- File operations

Uses bounded caching, timeouts, and passive failure/recovery signals.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from typing import Any, Dict, Optional
import uuid

from sunday.cognition.capability_registry import CapabilityRegistry, CapabilityStatus

logger = logging.getLogger("sunday.core.health_monitor")


def _norm_uuid(value: Any) -> str:
    """Normalize UUID strings across hyphenless SQLite hex values and canonical Python UUIDs."""
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return str(value)


class DependencyHealth(dict):
    """Typed dictionary-like health record for a runtime dependency."""


class SystemHealthMonitor:
    """Monitors runtime dependencies with bounded caching and passive signal updates."""

    def __init__(self, cache_ttl_seconds: float = 15.0, check_timeout: float = 2.5) -> None:
        self.cache_ttl_seconds = cache_ttl_seconds
        self.check_timeout = check_timeout
        self._dependency_states: Dict[str, Dict[str, Any]] = {}
        self._last_full_check: Optional[datetime] = None
        self._last_account_id: Optional[str] = None

    def record_passive_signal(
        self,
        dependency_id: str,
        *,
        healthy: bool,
        detail: str = "",
        status: Optional[str] = None,
    ) -> None:
        """Immediately update dependency health from live execution evidence."""
        resolved_status = status or (
            CapabilityStatus.OPERATIONAL.value if healthy else CapabilityStatus.UNAVAILABLE.value
        )
        self._dependency_states[dependency_id] = {
            "dependency_id": dependency_id,
            "status": resolved_status,
            "healthy": healthy,
            "detail": detail,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "source": "passive_signal",
        }

    def get_snapshot(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._dependency_states)

    async def check_all(
        self,
        *,
        force: bool = False,
        model_gateway: Optional[Any] = None,
        session_factory: Optional[Any] = None,
        device_repo: Optional[Any] = None,
        account_id: Optional[Any] = None,
        whistle_service: Optional[Any] = None,
        kokoro_service: Optional[Any] = None,
        capability_registry: Optional[CapabilityRegistry] = None,
    ) -> Dict[str, Dict[str, Any]]:
        now = datetime.now(timezone.utc)
        acc_key = str(account_id) if account_id is not None else None
        same_account = (acc_key == self._last_account_id)
        if (
            not force
            and same_account
            and self._last_full_check is not None
            and (now - self._last_full_check).total_seconds() < self.cache_ttl_seconds
            and self._dependency_states
        ):
            return dict(self._dependency_states)

        results: Dict[str, Dict[str, Any]] = {}

        # 1. PostgreSQL & pgvector
        if session_factory is not None:
            try:
                from sqlalchemy import text

                async def _ping_db() -> tuple[bool, bool]:
                    async with session_factory() as session:
                        await session.execute(text("SELECT 1"))
                        has_vec = False
                        try:
                            res = await session.execute(
                                text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                            )
                            has_vec = res.scalar_one_or_none() is not None
                        except Exception:
                            has_vec = False
                        return True, has_vec

                ok, has_vec = await asyncio.wait_for(_ping_db(), timeout=self.check_timeout)
                results["postgresql"] = {
                    "dependency_id": "postgresql",
                    "status": CapabilityStatus.OPERATIONAL.value if ok else CapabilityStatus.UNAVAILABLE.value,
                    "healthy": ok,
                    "detail": "Connected" if ok else "Unavailable",
                    "checked_at": now.isoformat(),
                }
                results["pgvector"] = {
                    "dependency_id": "pgvector",
                    "status": CapabilityStatus.OPERATIONAL.value if has_vec else CapabilityStatus.DEGRADED.value,
                    "healthy": has_vec,
                    "detail": "pgvector extension active" if has_vec else "Fallback Python cosine ranking active",
                    "checked_at": now.isoformat(),
                }
                results["memory"] = {
                    "dependency_id": "memory",
                    "status": CapabilityStatus.OPERATIONAL.value if ok else CapabilityStatus.UNAVAILABLE.value,
                    "healthy": ok,
                    "detail": "Persistent SQL memory operational",
                    "checked_at": now.isoformat(),
                }
            except Exception as exc:
                results["postgresql"] = {
                    "dependency_id": "postgresql",
                    "status": CapabilityStatus.UNAVAILABLE.value,
                    "healthy": False,
                    "detail": str(exc)[:160],
                    "checked_at": now.isoformat(),
                }
                results["memory"] = {
                    "dependency_id": "memory",
                    "status": CapabilityStatus.UNAVAILABLE.value,
                    "healthy": False,
                    "detail": "Database unavailable",
                    "checked_at": now.isoformat(),
                }
        else:
            results["postgresql"] = {
                "dependency_id": "postgresql",
                "status": CapabilityStatus.UNAVAILABLE.value,
                "healthy": False,
                "detail": "Running with in-memory store",
                "checked_at": now.isoformat(),
            }
            results["memory"] = {
                "dependency_id": "memory",
                "status": CapabilityStatus.UNAVAILABLE.value,
                "healthy": False,
                "detail": "No SQL session factory configured",
                "checked_at": now.isoformat(),
            }

        # 2. Local & Cloud inference (passive/cached via ModelGateway)
        if model_gateway is not None:
            local_models = [
                m for m in model_gateway.catalog.list_local()
                if getattr(m, "enabled", True) and m.id != "ollama:default"
            ]
            local_ok = len(local_models) > 0
            results["local_inference"] = {
                "dependency_id": "local_inference",
                "status": CapabilityStatus.OPERATIONAL.value if local_ok else CapabilityStatus.DEGRADED.value,
                "healthy": local_ok,
                "detail": f"{len(local_models)} local model(s) ready" if local_ok else "No local models discovered",
                "checked_at": now.isoformat(),
            }
            has_cloud_key = (
                hasattr(model_gateway, "credential_resolver")
                and any(
                    model_gateway.credential_resolver.has_api_key(p)
                    for p in ("grok", "openai", "anthropic", "gemini")
                )
            )
            results["cloud_inference"] = {
                "dependency_id": "cloud_inference",
                "status": CapabilityStatus.AVAILABLE.value if has_cloud_key else CapabilityStatus.UNAVAILABLE.value,
                "healthy": has_cloud_key,
                "detail": "Cloud API credentials configured" if has_cloud_key else "No cloud API key configured",
                "checked_at": now.isoformat(),
            }

        # 3. Voice STT / TTS
        if whistle_service is not None:
            st = whistle_service.status()
            ok = bool(st.get("available"))
            results["voice_stt"] = {
                "dependency_id": "voice_stt",
                "status": CapabilityStatus.OPERATIONAL.value if ok else CapabilityStatus.UNAVAILABLE.value,
                "healthy": ok,
                "detail": st.get("engine") or "Unavailable",
                "checked_at": now.isoformat(),
            }
        if kokoro_service is not None:
            st = kokoro_service.status()
            ok = bool(st.get("available"))
            results["voice_tts"] = {
                "dependency_id": "voice_tts",
                "status": CapabilityStatus.OPERATIONAL.value if ok else CapabilityStatus.UNAVAILABLE.value,
                "healthy": ok,
                "detail": st.get("engine") or "Unavailable",
                "checked_at": now.isoformat(),
            }
        try:
            from sunday.voice import ElevenLabsService

            el_st = ElevenLabsService().status()
            el_ok = bool(el_st.get("available"))
            results["voice_cloud_tts"] = {
                "dependency_id": "voice_cloud_tts",
                "status": CapabilityStatus.OPERATIONAL.value if el_ok else CapabilityStatus.UNAVAILABLE.value,
                "healthy": el_ok,
                "detail": f"ElevenLabs ({el_st.get('model')})" if el_ok else str(el_st.get("detail") or "API key not configured"),
                "checked_at": now.isoformat(),
            }
        except Exception:
            results["voice_cloud_tts"] = {
                "dependency_id": "voice_cloud_tts",
                "status": CapabilityStatus.UNAVAILABLE.value,
                "healthy": False,
                "detail": "Unavailable",
                "checked_at": now.isoformat(),
            }

        # 4. PC Worker connectivity
        worker_online = False
        files_healthy = False
        browser_healthy = False
        desktop_healthy = False
        vision_healthy = False
        worker_detail = "No paired PC worker connected"
        online_ws_ids: set[str] = set()
        try:
            from sunday.api import runtime as api_runtime

            online_ws_ids = {_norm_uuid(k) for k in getattr(api_runtime, "_device_connections", {}).keys()}
        except (ImportError, AttributeError):
            online_ws_ids = set()

        if device_repo is not None:
            try:
                from sqlalchemy import or_, select
                from sunday.db.models import Device, DeviceCapability

                async with device_repo.sessions() as session:
                    all_devices = []
                    if account_id is not None:
                        stmt = select(Device).where(
                            Device.revoked == False,
                            Device.account_id == str(account_id),
                        )
                        all_devices = list((await session.scalars(stmt)).all())
                    else:
                        fallback_filters = [Device.name == "Sunday-Local-Worker"]
                        if online_ws_ids:
                            id_variants = set(online_ws_ids) | {uid.replace("-", "") for uid in online_ws_ids}
                            fallback_filters.append(Device.id.in_(list(id_variants)))
                        stmt = select(Device).where(Device.revoked == False, or_(*fallback_filters))
                        all_devices = list((await session.scalars(stmt)).all())

                    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
                    active_devices = []
                    for d in all_devices:
                        is_ws_online = _norm_uuid(d.id) in online_ws_ids
                        is_recent = False
                        if d.last_seen_at is not None:
                            last_seen = (
                                d.last_seen_at.astimezone(timezone.utc).replace(tzinfo=None)
                                if d.last_seen_at.tzinfo is not None
                                else d.last_seen_at
                            )
                            is_recent = (now_naive - last_seen).total_seconds() < 120
                        if is_ws_online or is_recent:
                            active_devices.append(d)

                    if active_devices:
                        worker_online = True
                        worker_detail = f"{len(active_devices)} paired PC worker(s) online"
                        active_ids = [d.id for d in active_devices]
                        cap_rows = list(
                            (
                                await session.scalars(
                                    select(DeviceCapability).where(DeviceCapability.device_id.in_(active_ids))
                                )
                            ).all()
                        )
                        files_healthy = (
                            any(c.capability_id.startswith("files.") and c.healthy for c in cap_rows)
                            if cap_rows
                            else True
                        )
                        browser_healthy = (
                            any(c.capability_id.startswith("browser.") and c.healthy for c in cap_rows)
                            if cap_rows
                            else True
                        )
                        desktop_healthy = (
                            any(c.capability_id.startswith("desktop.") and c.healthy for c in cap_rows)
                            if cap_rows
                            else True
                        )
                        vision_healthy = (
                            any(c.capability_id.startswith("vision.") and c.healthy for c in cap_rows)
                            if cap_rows
                            else True
                        )
                    elif all_devices:
                        worker_detail = f"{len(all_devices)} paired device(s) registered, currently offline"
            except Exception as exc:
                worker_detail = f"Worker check error: {str(exc)[:100]}"

        results["pc_worker"] = {
            "dependency_id": "pc_worker",
            "status": CapabilityStatus.OPERATIONAL.value if worker_online else CapabilityStatus.UNAVAILABLE.value,
            "healthy": worker_online,
            "detail": worker_detail,
            "checked_at": now.isoformat(),
        }
        results["file_operations"] = {
            "dependency_id": "file_operations",
            "status": CapabilityStatus.OPERATIONAL.value if files_healthy else CapabilityStatus.UNAVAILABLE.value,
            "healthy": files_healthy,
            "detail": "Ready via paired PC worker" if files_healthy else "Requires online paired PC worker",
            "checked_at": now.isoformat(),
        }
        results["browser_runtime"] = {
            "dependency_id": "browser_runtime",
            "status": CapabilityStatus.OPERATIONAL.value if browser_healthy else CapabilityStatus.UNAVAILABLE.value,
            "healthy": browser_healthy,
            "detail": "Playwright ready via paired PC worker" if browser_healthy else "Requires online paired PC worker",
            "checked_at": now.isoformat(),
        }
        results["windows_uia"] = {
            "dependency_id": "windows_uia",
            "status": CapabilityStatus.OPERATIONAL.value if desktop_healthy else CapabilityStatus.UNAVAILABLE.value,
            "healthy": desktop_healthy,
            "detail": "Windows UIA ready via paired PC worker" if desktop_healthy else "Requires interactive Windows PC worker",
            "checked_at": now.isoformat(),
        }
        results["vision_runtime"] = {
            "dependency_id": "vision_runtime",
            "status": CapabilityStatus.OPERATIONAL.value if vision_healthy else CapabilityStatus.UNAVAILABLE.value,
            "healthy": vision_healthy,
            "detail": "Screen capture & RapidOCR ready via paired PC worker" if vision_healthy else "Requires online paired PC worker",
            "checked_at": now.isoformat(),
        }

        self._dependency_states.update(results)
        self._last_full_check = now
        self._last_account_id = acc_key

        if capability_registry is not None:
            self.sync_registry(capability_registry)

        return dict(self._dependency_states)

    async def run_canary_checks(
        self,
        *,
        model_gateway: Optional[Any] = None,
        session_factory: Optional[Any] = None,
        device_repo: Optional[Any] = None,
        account_id: Optional[Any] = None,
        capability_registry: Optional[CapabilityRegistry] = None,
        event_publisher: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Run bounded, read-only smoke probes for core capabilities and publish verification events."""
        now = datetime.now(timezone.utc)
        probes: list[Dict[str, Any]] = []

        async def _probe_memory() -> tuple[bool, str]:
            if session_factory is None:
                return False, "No SQL session factory configured"
            from sqlalchemy import text

            async def _ping() -> None:
                async with session_factory() as session:
                    await session.execute(text("SELECT 1"))

            await asyncio.wait_for(_ping(), timeout=self.check_timeout)
            return True, "SQL memory round-trip succeeded"

        async def _probe_model_routing() -> tuple[bool, str]:
            if model_gateway is None or not hasattr(model_gateway, "catalog"):
                return False, "ModelGateway unavailable"
            enabled = [
                m for m in model_gateway.catalog.list()
                if getattr(m, "enabled", True) and getattr(m, "id", "") != "ollama:default"
            ]
            if not enabled:
                return False, "No enabled local or cloud models discovered"
            return True, f"{len(enabled)} enabled model(s) available"

        async def _probe_pc_worker() -> tuple[bool, str]:
            snap = await self.check_all(
                force=True,
                model_gateway=model_gateway,
                session_factory=session_factory,
                device_repo=device_repo,
                account_id=account_id,
                capability_registry=capability_registry,
            )
            pw = snap.get("pc_worker", {})
            return bool(pw.get("healthy")), str(pw.get("detail") or pw.get("status") or "unknown")

        async def _probe_host_awareness() -> tuple[bool, str]:
            from sunday.core.system_profile import get_system_profiler

            prof = await asyncio.wait_for(
                asyncio.to_thread(get_system_profiler().get_profile),
                timeout=self.check_timeout,
            )
            if getattr(prof, "os_name", None) and getattr(prof, "cpu_name", None):
                return True, f"{prof.os_name} | {prof.cpu_name}"
            return False, "Host profile incomplete"

        probe_specs = (
            ("memory.long_term", "memory", _probe_memory),
            ("intelligence.model_routing", "local_inference", _probe_model_routing),
            ("browser.automation", "browser_runtime", _probe_pc_worker),
            ("system.host_awareness", None, _probe_host_awareness),
        )

        acct_str = str(account_id) if account_id is not None else "default"
        for cap_id, dep_id, fn in probe_specs:
            t0 = asyncio.get_running_loop().time()
            try:
                ok, detail = await fn()
            except Exception as exc:
                ok, detail = False, str(exc)[:160]
            dur_ms = round((asyncio.get_running_loop().time() - t0) * 1000.0, 2)
            if dep_id is not None:
                self.record_passive_signal(dep_id, healthy=ok, detail=detail)
            probes.append(
                {
                    "capability_id": cap_id,
                    "healthy": ok,
                    "detail": detail,
                    "duration_ms": dur_ms,
                }
            )
            if event_publisher is not None:
                try:
                    from sunday.cognition.outcome_verifier import VerificationStatus
                    from sunday.core.execution_events import ExecutionEvent, ExecutionStatus, FailureCategory

                    ev = ExecutionEvent(
                        account_id=acct_str,
                        task_id=f"canary-{now.strftime('%Y%m%d%H%M%S')}",
                        invocation_id=f"canary-{cap_id}-{uuid.uuid4().hex[:8]}",
                        capability_id=cap_id,
                        tool_id=f"canary.{cap_id}",
                        execution_status=ExecutionStatus.COMPLETED if ok else ExecutionStatus.FAILED,
                        verification_status=VerificationStatus.PASSED if ok else VerificationStatus.FAILED,
                        failure_category=FailureCategory.NONE if ok else FailureCategory.TOOL_ERROR,
                        duration_ms=dur_ms,
                        evidence_references=[detail[:160]],
                        source_component="canary_probe",
                    )
                    event_publisher.publish(ev)
                except Exception as pub_exc:
                    logger.debug("Canary event publish skipped for %s: %s", cap_id, pub_exc)

        if capability_registry is not None:
            self.sync_registry(capability_registry)

        passed = sum(1 for p in probes if p["healthy"])
        return {
            "checked_at": now.isoformat(),
            "passed": passed,
            "failed": len(probes) - passed,
            "probes": probes,
        }

    def sync_registry(self, registry: CapabilityRegistry) -> None:
        """Propagate dependency health states into registered capabilities."""
        for cap in registry.list_all():
            if not cap.dependencies:
                registry.update_state(
                    cap.id,
                    status=CapabilityStatus.OPERATIONAL if cap.authorized else CapabilityStatus.UNAUTHORIZED,
                    evidence=["No external runtime dependencies required"],
                )
                continue

            missing: list[str] = []
            degraded: list[str] = []
            evidence: list[str] = []
            for dep in cap.dependencies:
                st = self._dependency_states.get(dep)
                if st is None:
                    degraded.append(dep)
                    evidence.append(f"{dep}: unknown")
                elif not st.get("healthy"):
                    if st.get("status") == CapabilityStatus.DEGRADED.value:
                        degraded.append(dep)
                    else:
                        missing.append(dep)
                    evidence.append(f"{dep}: {st.get('detail', 'unavailable')}")
                else:
                    evidence.append(f"{dep}: {st.get('detail', 'operational')}")

            if not cap.authorized:
                new_status = CapabilityStatus.UNAUTHORIZED
            elif missing:
                new_status = CapabilityStatus.UNAVAILABLE
            elif degraded:
                new_status = CapabilityStatus.DEGRADED
            else:
                new_status = CapabilityStatus.OPERATIONAL

            limitations = [f"Requires {d}" for d in missing] + [f"Degraded dependency: {d}" for d in degraded]
            registry.update_state(
                cap.id,
                status=new_status,
                evidence=evidence,
                limitations=limitations,
            )


_default_health_monitor: Optional[SystemHealthMonitor] = None


def get_system_health_monitor() -> SystemHealthMonitor:
    global _default_health_monitor
    if _default_health_monitor is None:
        _default_health_monitor = SystemHealthMonitor()
    return _default_health_monitor
