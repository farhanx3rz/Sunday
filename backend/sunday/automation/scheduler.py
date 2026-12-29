"""Cloud-authoritative scheduler & proactive trigger engine (Phase 10)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional
import uuid

from sunday.automation.models import (
    MisfirePolicy,
    OfflineDevicePolicy,
    ScheduleCreate,
    ScheduleKind,
    ScheduleRecord,
    ScheduleRunRecord,
    ScheduleRunStatus,
    ScheduleStatus,
    ScheduleUpdate,
    compute_schedule_proposal_hash,
    utcnow_naive,
)
from sunday.automation.recurrence import compute_next_run, validate_timezone
from sunday.automation.repository import SqlScheduleRepository
from sunday.core.events import Event, EventType
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType

logger = logging.getLogger("sunday.automation.scheduler")

DeviceAvailabilityFn = Callable[[str, str], Awaitable[bool]]
NotificationFn = Callable[[str, str, Optional[str], Dict[str, Any]], None]


class CloudSchedulerService:
    """Manages persistent schedules, misfire recovery, retries, events, and Orchestrator dispatch."""

    def __init__(
        self,
        *,
        repository: SqlScheduleRepository,
        orchestrator_getter: Callable[[], Any],
        device_availability_checker: Optional[DeviceAvailabilityFn] = None,
        notification_emitter: Optional[NotificationFn] = None,
        autonomy_mode_getter: Optional[Callable[[], str]] = None,
        operating_mode_getter: Optional[Callable[[], str]] = None,
        auto_execute: bool = True,
        poll_interval_seconds: float = 15.0,
        defer_retry_seconds: int = 60,
    ) -> None:
        self.repo = repository
        self._orchestrator_getter = orchestrator_getter
        self._device_checker = device_availability_checker
        self._notify = notification_emitter
        self._autonomy_mode_getter = autonomy_mode_getter or (lambda: "restricted")
        self._operating_mode_getter = operating_mode_getter or (lambda: "local")
        self.auto_execute = auto_execute
        self.poll_interval_seconds = poll_interval_seconds
        self.defer_retry_seconds = defer_retry_seconds

        self._loop_task: Optional[asyncio.Task[None]] = None
        self._stopping = False
        self._subscribed_publisher_id: Optional[int] = None
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._tick_lock = asyncio.Lock()
        self._event_lock = asyncio.Lock()
        from sunday.automation.heartbeat import HeartbeatEvaluator

        self.heartbeat = HeartbeatEvaluator()

    def attach_orchestrator(self, orchestrator: Optional[Any] = None) -> None:
        """Subscribe once to Orchestrator.publisher for task completion/failure & event triggers."""
        oc = orchestrator or self._orchestrator_getter()
        if oc is None or getattr(oc, "publisher", None) is None:
            return
        pub = oc.publisher
        if self._subscribed_publisher_id == id(pub):
            return
        pub.subscribe(self._on_core_event)
        self._subscribed_publisher_id = id(pub)

    def _emit(
        self,
        event_type: EventType,
        *,
        account_id: str,
        schedule_id: str,
        task_id: Optional[uuid.UUID] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        body = {"account_id": str(account_id), "schedule_id": str(schedule_id), **(payload or {})}
        try:
            oc = self._orchestrator_getter()
            if oc is not None and getattr(oc, "publisher", None) is not None:
                oc.publisher.emit(event_type, task_id=task_id, payload=body, source="sunday.automation")
        except Exception as exc:
            logger.debug("Ignored error in _emit: %s", exc)
        if self._notify is not None:
            try:
                self._notify(str(account_id), event_type.value, str(task_id) if task_id else None, body)
            except Exception as exc:
                logger.debug("Ignored error in _emit: %s", exc)

    def _on_core_event(self, event: Event) -> None:
        """Schedule async reaction to core events without blocking EventPublisher."""
        if event.source == "sunday.automation":
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.handle_core_event(event))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def start(self, *, now_utc: Optional[datetime] = None) -> None:
        self.attach_orchestrator()
        await self.recover_on_startup(now_utc=now_utc)
        self._stopping = False
        if self._loop_task is None or self._loop_task.done():
            self._loop_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._stopping = True
        if self._loop_task is not None and not self._loop_task.done():
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
        self._loop_task = None
        for bg in list(self._background_tasks):
            if not bg.done():
                bg.cancel()
        self._background_tasks.clear()

    async def drain(self) -> None:
        """Await all pending Orchestrator worker runs and scheduler background event tasks."""
        for _ in range(10):
            oc = self._orchestrator_getter()
            worker_map = getattr(getattr(oc, "worker", None), "_running", None) if oc else None
            worker_tasks = [t for t in list(worker_map.values()) if not t.done()] if isinstance(worker_map, dict) else []
            bg_tasks = [t for t in list(self._background_tasks) if not t.done()]
            if not worker_tasks and not bg_tasks:
                break
            await asyncio.gather(*(worker_tasks + bg_tasks), return_exceptions=True)
            await asyncio.sleep(0)

    async def _poll_loop(self) -> None:
        while not self._stopping:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Scheduler tick error: %s", exc)
            await asyncio.sleep(self.poll_interval_seconds)

    async def create_schedule(
        self,
        *,
        account_id: str,
        owner_id: str,
        payload: ScheduleCreate,
        now_utc: Optional[datetime] = None,
    ) -> ScheduleRecord:
        tz_name = validate_timezone(payload.timezone)
        now = (now_utc or utcnow_naive()).replace(tzinfo=None)
        next_run = compute_next_run(
            kind=payload.schedule_kind,
            schedule_rule=payload.schedule_rule,
            recurrence_rule=payload.recurrence_rule,
            tz_name=tz_name,
            after_utc=now,
            is_initial=True,
        )
        prop_hash = compute_schedule_proposal_hash(
            user_request=payload.user_request,
            task_type=payload.task_type,
            skill_id=payload.skill_id,
            target_device_id=payload.target_device_id,
            permission_policy_ref=payload.permission_policy_ref,
        )
        rec = await self.repo.create_schedule(
            account_id=str(account_id),
            owner_id=str(owner_id),
            payload=payload,
            resolved_timezone=tz_name,
            next_run_at=next_run,
            proposal_hash=prop_hash,
        )
        self._emit(
            EventType.SCHEDULE_CREATED,
            account_id=str(account_id),
            schedule_id=rec.id,
            payload={"name": rec.name, "timezone": rec.timezone, "next_run_at": rec.next_run_at.isoformat() if rec.next_run_at else None},
        )
        return rec

    async def update_schedule(
        self,
        account_id: str,
        schedule_id: str,
        patch: ScheduleUpdate,
        *,
        now_utc: Optional[datetime] = None,
    ) -> Optional[ScheduleRecord]:
        existing = await self.repo.get_schedule(str(account_id), schedule_id)
        if existing is None:
            return None

        tz_name = validate_timezone(patch.timezone if patch.timezone is not None else existing.timezone)
        if patch.timezone is not None:
            patch = patch.model_copy(update={"timezone": tz_name})

        recompute_next = any(
            v is not None for v in (patch.timezone, patch.schedule_rule, patch.recurrence_rule)
        )
        recomputed_next: Optional[datetime] = existing.next_run_at
        if recompute_next:
            now = (now_utc or utcnow_naive()).replace(tzinfo=None)
            recomputed_next = compute_next_run(
                kind=existing.schedule_kind,
                schedule_rule=patch.schedule_rule if patch.schedule_rule is not None else existing.schedule_rule,
                recurrence_rule=patch.recurrence_rule if patch.recurrence_rule is not None else existing.recurrence_rule,
                tz_name=tz_name,
                after_utc=now,
                is_initial=True,
            )

        return await self.repo.apply_user_update(
            str(account_id),
            schedule_id,
            patch,
            recomputed_next_run=recomputed_next,
            recompute_next=recompute_next,
        )

    async def pause_schedule(self, account_id: str, schedule_id: str) -> Optional[ScheduleRecord]:
        existing = await self.repo.get_schedule(str(account_id), schedule_id)
        if existing is None:
            return None
        return await self.repo.update_schedule_fields(
            schedule_id,
            account_id=str(account_id),
            fields={"enabled": False, "status": ScheduleStatus.PAUSED.value},
        )

    async def resume_schedule(
        self,
        account_id: str,
        schedule_id: str,
        *,
        now_utc: Optional[datetime] = None,
    ) -> Optional[ScheduleRecord]:
        existing = await self.repo.get_schedule(str(account_id), schedule_id)
        if existing is None or existing.status == ScheduleStatus.CANCELLED:
            return existing
        now = (now_utc or utcnow_naive()).replace(tzinfo=None)
        next_run = existing.next_run_at
        if existing.schedule_kind == ScheduleKind.RECURRING and (next_run is None or next_run <= now):
            next_run = compute_next_run(
                kind=existing.schedule_kind,
                schedule_rule=existing.schedule_rule,
                recurrence_rule=existing.recurrence_rule,
                tz_name=existing.timezone,
                after_utc=now,
                is_initial=False,
            )
        prop_hash = compute_schedule_proposal_hash(
            user_request=existing.user_request,
            task_type=existing.task_type,
            skill_id=existing.skill_id,
            target_device_id=existing.target_device_id,
            permission_policy_ref=existing.permission_policy_ref,
        )
        return await self.repo.update_schedule_fields(
            schedule_id,
            account_id=str(account_id),
            fields={
                "enabled": True,
                "status": ScheduleStatus.ACTIVE.value,
                "next_run_at": next_run,
                "proposal_hash": prop_hash,
                "consecutive_failures": 0,
            },
        )

    async def cancel_schedule(self, account_id: str, schedule_id: str) -> Optional[ScheduleRecord]:
        updated = await self.repo.update_schedule_fields(
            schedule_id,
            account_id=str(account_id),
            fields={"enabled": False, "status": ScheduleStatus.CANCELLED.value, "next_run_at": None},
        )
        if updated is not None:
            self._emit(
                EventType.SCHEDULE_CANCELLED,
                account_id=str(account_id),
                schedule_id=updated.id,
                payload={"name": updated.name},
            )
        return updated

    async def recover_on_startup(self, *, now_utc: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Reconcile missed runs across restarts according to explicit misfire policy (never unbounded replay)."""
        now = (now_utc or utcnow_naive()).replace(tzinfo=None)
        due = await self.repo.list_due_schedules(now)
        actions: List[Dict[str, Any]] = []

        for sched in due:
            if sched.next_run_at is None or sched.next_run_at >= now:
                continue
            missed_slot = sched.next_run_at
            # Treat slots strictly in the past (missed while offline/down) under misfire_policy
            if sched.misfire_policy == MisfirePolicy.SKIP:
                next_future = compute_next_run(
                    kind=sched.schedule_kind,
                    schedule_rule=sched.schedule_rule,
                    recurrence_rule=sched.recurrence_rule,
                    tz_name=sched.timezone,
                    after_utc=now,
                    is_initial=False,
                )
                new_status = (
                    ScheduleStatus.COMPLETED.value
                    if sched.schedule_kind in {ScheduleKind.ONCE, ScheduleKind.REMINDER}
                    else ScheduleStatus.ACTIVE.value
                )
                await self.repo.try_claim_run(
                    schedule_id=sched.id,
                    account_id=sched.account_id,
                    idempotency_key=f"sched:{sched.id}:missed:{missed_slot.isoformat()}",
                    scheduled_for=missed_slot,
                    status=ScheduleRunStatus.SKIPPED,
                )
                await self.repo.update_schedule_fields(
                    sched.id,
                    fields={
                        "next_run_at": next_future,
                        "status": new_status,
                        "enabled": new_status == ScheduleStatus.ACTIVE.value,
                        "last_outcome": "missed_skipped",
                    },
                )
                self._emit(
                    EventType.SCHEDULE_SKIPPED,
                    account_id=sched.account_id,
                    schedule_id=sched.id,
                    payload={"reason": "misfire_skip", "missed_for": missed_slot.isoformat()},
                )
                actions.append({"schedule_id": sched.id, "action": "skipped"})
            elif sched.misfire_policy == MisfirePolicy.ASK_USER:
                await self.repo.try_claim_run(
                    schedule_id=sched.id,
                    account_id=sched.account_id,
                    idempotency_key=f"sched:{sched.id}:missed:{missed_slot.isoformat()}",
                    scheduled_for=missed_slot,
                    status=ScheduleRunStatus.WAITING_APPROVAL,
                )
                await self.repo.update_schedule_fields(
                    sched.id,
                    fields={
                        "status": ScheduleStatus.WAITING_APPROVAL.value,
                        "last_outcome": "missed_awaiting_user",
                        "last_error": "Missed scheduled window while core was offline; user confirmation requested",
                    },
                )
                self._emit(
                    EventType.TASK_APPROVAL_REQUESTED,
                    account_id=sched.account_id,
                    schedule_id=sched.id,
                    payload={"reason": "misfire_ask_user", "missed_for": missed_slot.isoformat(), "notify": True},
                )
                actions.append({"schedule_id": sched.id, "action": "ask_user"})
            else:
                # RUN_ONCE: dispatch exactly once for the missed window and advance past now (no backlog replay)
                dispatched = await self._dispatch_schedule(
                    sched,
                    slot_time=missed_slot,
                    now_utc=now,
                    idempotency_key=f"sched:{sched.id}:{missed_slot.isoformat()}:attempt:1",
                )
                actions.append({"schedule_id": sched.id, "action": "run_once", "dispatched": dispatched})

        return actions

    async def tick(self, *, now_utc: Optional[datetime] = None) -> List[ScheduleRunRecord]:
        """Evaluate due schedules and dispatch them through Cloud Orchestrator."""
        async with self._tick_lock:
            now = (now_utc or utcnow_naive()).replace(tzinfo=None)
            due = await self.repo.list_due_schedules(now)
            runs: List[ScheduleRunRecord] = []
            for sched in due:
                slot = sched.next_run_at or now
                meta = dict(sched.metadata or {})
                attempt = int(meta.get("pending_retry_attempt") or 1)
                idem = f"sched:{sched.id}:{slot.isoformat()}:attempt:{attempt}"
                run = await self._dispatch_schedule(
                    sched,
                    slot_time=slot,
                    now_utc=now,
                    idempotency_key=idem,
                    attempt=attempt,
                )
                if run is not None:
                    runs.append(run)
            return runs

    async def _is_device_available(self, account_id: str, device_id: str) -> bool:
        if self._device_checker is not None:
            return await self._device_checker(account_id, device_id)
        try:
            from sunday.api import app as api_app
            repo = api_app.get_device_repository()
            details = await repo.list_devices_detailed(uuid.UUID(str(account_id)))
            for dev in details:
                if str(dev.get("id")) == str(device_id):
                    return bool(dev.get("online")) and not bool(dev.get("revoked"))
            return False
        except Exception:
            return False

    def _effective_autonomy_mode(self, schedule: ScheduleRecord) -> str:
        """Never broaden a schedule's permissions beyond the stricter of schedule policy and runtime policy."""
        runtime_mode = str(self._autonomy_mode_getter() or "restricted").lower()
        sched_ref = str(schedule.permission_policy_ref or "restricted").lower()
        if runtime_mode != "full_autonomy" or sched_ref != "full_autonomy":
            return "restricted"
        return "full_autonomy"

    async def _dispatch_schedule(
        self,
        sched: ScheduleRecord,
        *,
        slot_time: datetime,
        now_utc: datetime,
        idempotency_key: str,
        attempt: int = 1,
    ) -> Optional[ScheduleRunRecord]:
        # 1. Verify approval freshness and proposal integrity before claiming or running
        expected_hash = compute_schedule_proposal_hash(
            user_request=sched.user_request,
            task_type=sched.task_type,
            skill_id=sched.skill_id,
            target_device_id=sched.target_device_id,
            permission_policy_ref=sched.permission_policy_ref,
        )
        approval_expired = sched.approval_expires_at is not None and sched.approval_expires_at.replace(tzinfo=None) <= now_utc
        proposal_changed = bool(sched.proposal_hash) and expected_hash != sched.proposal_hash
        if approval_expired or proposal_changed:
            reason = "Approval expired" if approval_expired else "Schedule proposal changed; fresh approval required"
            await self.repo.update_schedule_fields(
                sched.id,
                fields={
                    "status": ScheduleStatus.WAITING_APPROVAL.value,
                    "last_outcome": "approval_required",
                    "last_error": reason,
                },
            )
            self._emit(
                EventType.TASK_APPROVAL_REQUESTED,
                account_id=sched.account_id,
                schedule_id=sched.id,
                payload={"reason": reason, "notify": True},
            )
            return None

        # 2. Target paired PC availability check (never fall back to an unintended machine)
        if sched.target_device_id:
            online = await self._is_device_available(sched.account_id, sched.target_device_id)
            if not online:
                if sched.offline_device_policy == OfflineDevicePolicy.SKIP:
                    next_run = compute_next_run(
                        kind=sched.schedule_kind,
                        schedule_rule=sched.schedule_rule,
                        recurrence_rule=sched.recurrence_rule,
                        tz_name=sched.timezone,
                        after_utc=now_utc,
                        is_initial=False,
                    )
                    run = await self.repo.try_claim_run(
                        schedule_id=sched.id,
                        account_id=sched.account_id,
                        idempotency_key=f"skip-offline:{idempotency_key}",
                        scheduled_for=slot_time,
                        attempt=attempt,
                        status=ScheduleRunStatus.SKIPPED,
                    )
                    if run is not None:
                        await self.repo.update_run(
                            run.id,
                            outcome="device_offline_skipped",
                            error=f"Target device {sched.target_device_id} offline",
                            finished_at=now_utc,
                        )
                    new_status = (
                        ScheduleStatus.COMPLETED.value
                        if sched.schedule_kind in {ScheduleKind.ONCE, ScheduleKind.REMINDER}
                        else ScheduleStatus.ACTIVE.value
                    )
                    await self.repo.update_schedule_fields(
                        sched.id,
                        fields={
                            "next_run_at": next_run,
                            "status": new_status,
                            "enabled": new_status == ScheduleStatus.ACTIVE.value,
                            "last_outcome": "device_offline_skipped",
                            "last_error": f"Target device {sched.target_device_id} offline",
                        },
                    )
                    self._emit(
                        EventType.SCHEDULE_SKIPPED,
                        account_id=sched.account_id,
                        schedule_id=sched.id,
                        payload={"reason": "device_offline", "target_device_id": sched.target_device_id},
                    )
                    return run

                # DEFER or NOTIFY: defer next_run_at without targeting any other device
                deferred_at = now_utc + timedelta(seconds=self.defer_retry_seconds)
                run = await self.repo.try_claim_run(
                    schedule_id=sched.id,
                    account_id=sched.account_id,
                    idempotency_key=f"defer-offline:{sched.id}:{slot_time.isoformat()}",
                    scheduled_for=slot_time,
                    attempt=attempt,
                    status=ScheduleRunStatus.DEFERRED,
                )
                if run is not None:
                    await self.repo.update_run(
                        run.id,
                        outcome="device_offline_deferred",
                        error=f"Target device {sched.target_device_id} offline",
                    )
                await self.repo.update_schedule_fields(
                    sched.id,
                    fields={
                        "next_run_at": deferred_at,
                        "last_outcome": "device_offline_deferred",
                        "last_error": f"Target device {sched.target_device_id} offline",
                    },
                )
                self._emit(
                    EventType.SCHEDULE_DEFERRED,
                    account_id=sched.account_id,
                    schedule_id=sched.id,
                    payload={
                        "reason": "device_offline",
                        "target_device_id": sched.target_device_id,
                        "notify": sched.offline_device_policy == OfflineDevicePolicy.NOTIFY,
                        "deferred_until": deferred_at.isoformat(),
                    },
                )
                return run

        # 3. Atomically claim this slot via unique idempotency_key
        run = await self.repo.try_claim_run(
            schedule_id=sched.id,
            account_id=sched.account_id,
            idempotency_key=idempotency_key,
            scheduled_for=slot_time,
            attempt=attempt,
            status=ScheduleRunStatus.CLAIMED,
        )
        if run is None:
            return None

        # 4. Advance schedule next_run_at BEFORE execution so concurrent ticks cannot re-claim
        next_run = compute_next_run(
            kind=sched.schedule_kind,
            schedule_rule=sched.schedule_rule,
            recurrence_rule=sched.recurrence_rule,
            tz_name=sched.timezone,
            after_utc=now_utc,
            is_initial=False,
        )
        clean_meta = dict(sched.metadata or {})
        clean_meta.pop("pending_retry_attempt", None)
        next_status = (
            ScheduleStatus.COMPLETED.value
            if sched.schedule_kind in {ScheduleKind.ONCE, ScheduleKind.REMINDER}
            else ScheduleStatus.ACTIVE.value
        )
        await self.repo.update_schedule_fields(
            sched.id,
            fields={
                "next_run_at": next_run,
                "last_run_at": now_utc,
                "status": next_status,
                "enabled": next_status == ScheduleStatus.ACTIVE.value,
                "metadata_json": json.dumps(clean_meta),
            },
        )

        # 5. Submit exclusively through Cloud Orchestrator (never direct tool execution)
        oc = self._orchestrator_getter()
        if oc is None:
            await self.repo.update_run(
                run.id,
                status=ScheduleRunStatus.FAILED,
                outcome="orchestrator_unavailable",
                error="Cloud Orchestrator is unavailable",
                finished_at=now_utc,
            )
            return run

        try:
            tt = TaskType(sched.task_type)
        except ValueError:
            tt = TaskType.AUTOMATION

        from sunday.core.network_policy import network_policy

        eff_autonomy = self._effective_autonomy_mode(sched)
        eff_operating = str(self._operating_mode_getter() or "local").lower()
        durable_lock = network_policy.state_store.load().offline_lock.value
        task_meta: Dict[str, Any] = {
            **clean_meta,
            "account_id": str(sched.account_id),
            "owner_id": str(sched.owner_id),
            "schedule_id": sched.id,
            "schedule_run_id": run.id,
            "schedule_attempt": attempt,
            "skill_id": sched.skill_id,
            "device_id": sched.target_device_id,
            "require_device_connected": bool(sched.target_device_id),
            "autonomy_mode": eff_autonomy,
            "protect_destructive": True,
            "operating_mode": eff_operating,
            "offline_lock": durable_lock,
            "permission_policy_ref": sched.permission_policy_ref,
            "session_kind": "scheduled",
        }

        task = await oc.submit(
            TaskCreate(
                user_request=sched.user_request,
                task_type=tt,
                metadata=task_meta,
            )
        )
        updated_run = await self.repo.update_run(
            run.id,
            status=ScheduleRunStatus.DISPATCHED,
            task_id=str(task.id),
            outcome="submitted",
        )
        await self.repo.update_schedule_fields(
            sched.id,
            fields={"last_outcome": f"dispatched:{task.status.value if hasattr(task.status, 'value') else task.status}"},
        )
        self._emit(
            EventType.SCHEDULE_TRIGGERED,
            account_id=sched.account_id,
            schedule_id=sched.id,
            task_id=uuid.UUID(str(task.id)),
            payload={"run_id": run.id, "attempt": attempt},
        )

        if self.auto_execute and getattr(task, "status", None) == TaskStatus.QUEUED:
            try:
                await oc.execute(task.id)
            except Exception as exc:
                logger.warning("Scheduled task execution failed for schedule %s: %s", sched.id, exc)

        return updated_run or run

    async def handle_core_event(self, event: Event) -> None:
        """React to Orchestrator task outcomes (retries + dependencies) and conditional events."""
        async with self._event_lock:
            await self._handle_core_event_locked(event)

    async def _handle_core_event_locked(self, event: Event) -> None:
        ev_name = event.type.value if isinstance(event.type, EventType) else str(event.type)
        payload = event.payload if isinstance(event.payload, dict) else {}

        # 1. Task lifecycle follow-up for schedule runs (including Worker.update({'status': ...}) progress events)
        effective_status: Optional[str] = None
        if event.type == EventType.TASK_COMPLETED:
            effective_status = "completed"
        elif event.type == EventType.TASK_FAILED:
            effective_status = "failed"
        elif event.type == EventType.TASK_CANCELLED:
            effective_status = "cancelled"
        elif event.type == EventType.TASK_PROGRESS and isinstance(payload.get("update"), dict):
            raw_st = payload["update"].get("status")
            if raw_st is not None:
                st_val = str(getattr(raw_st, "value", raw_st)).lower()
                if st_val in {"completed", "failed", "cancelled"}:
                    effective_status = st_val

        if event.task_id is not None and effective_status is not None:
            run = await self.repo.get_run_by_task_id(str(event.task_id))
            if run is not None:
                sched = await self.repo.get_schedule_internal(run.schedule_id)
                now = utcnow_naive()
                if effective_status == "completed":
                    await self.repo.update_run(
                        run.id,
                        status=ScheduleRunStatus.COMPLETED,
                        outcome="completed",
                        finished_at=now,
                    )
                    if sched is not None:
                        await self.repo.update_schedule_fields(
                            sched.id,
                            fields={"consecutive_failures": 0, "last_outcome": "completed", "last_error": None},
                        )
                        deps = await self.repo.list_dependent_schedules(depends_on_schedule_id=sched.id)
                        for dep in deps:
                            if dep.account_id == sched.account_id:
                                await self._dispatch_schedule(
                                    dep,
                                    slot_time=now,
                                    now_utc=now,
                                    idempotency_key=f"dep-sched:{dep.id}:{run.id}",
                                )
                elif effective_status == "failed":
                    update_dict = payload.get("update") if isinstance(payload.get("update"), dict) else {}
                    err_reason = str(
                        payload.get("reason")
                        or payload.get("error")
                        or update_dict.get("error")
                        or "Scheduled task failed"
                    )
                    await self.repo.update_run(
                        run.id,
                        status=ScheduleRunStatus.FAILED,
                        outcome="failed",
                        error=err_reason,
                        finished_at=now,
                    )
                    if sched is not None:
                        failures = sched.consecutive_failures + 1
                        if failures <= sched.retry_policy.max_retries:
                            retry_at = now + timedelta(seconds=sched.retry_policy.backoff_seconds)
                            meta = dict(sched.metadata or {})
                            meta["pending_retry_attempt"] = failures + 1
                            await self.repo.update_schedule_fields(
                                sched.id,
                                fields={
                                    "consecutive_failures": failures,
                                    "next_run_at": retry_at,
                                    "status": ScheduleStatus.ACTIVE.value,
                                    "enabled": True,
                                    "last_outcome": f"retry_scheduled:{failures}",
                                    "last_error": err_reason,
                                    "metadata_json": __import__("json").dumps(meta),
                                },
                            )
                        else:
                            new_status = (
                                ScheduleStatus.FAILED.value
                                if sched.schedule_kind in {ScheduleKind.ONCE, ScheduleKind.REMINDER}
                                else ScheduleStatus.ACTIVE.value
                            )
                            await self.repo.update_schedule_fields(
                                sched.id,
                                fields={
                                    "consecutive_failures": failures,
                                    "status": new_status,
                                    "enabled": new_status == ScheduleStatus.ACTIVE.value,
                                    "last_outcome": "retries_exhausted",
                                    "last_error": err_reason,
                                },
                            )
                            if sched.retry_policy.notify_on_failure:
                                self._emit(
                                    EventType.SCHEDULE_FAILED,
                                    account_id=sched.account_id,
                                    schedule_id=sched.id,
                                    task_id=event.task_id,
                                    payload={
                                        "reason": err_reason,
                                        "attempts": failures,
                                        "notify": True,
                                    },
                                )
                else:
                    await self.repo.update_run(
                        run.id,
                        status=ScheduleRunStatus.SKIPPED,
                        outcome="task_cancelled",
                        finished_at=now,
                    )

        # 2. Task-level dependency triggers
        if event.task_id is not None and effective_status == "completed":
            dep_tasks = await self.repo.list_dependent_schedules(depends_on_task_id=str(event.task_id))
            now = utcnow_naive()
            for dep in dep_tasks:
                ev_account = payload.get("account_id")
                if ev_account is not None and str(ev_account) != str(dep.account_id):
                    continue
                await self._dispatch_schedule(
                    dep,
                    slot_time=now,
                    now_utc=now,
                    idempotency_key=f"dep-task:{dep.id}:{event.task_id}",
                )

        # 3. Conditional Sunday-owned event triggers
        event_schedules = await self.repo.list_event_schedules(ev_name)
        if event_schedules:
            now = utcnow_naive()
            ev_key = str(payload.get("event_id") or event.task_id or event.timestamp.isoformat())
            for sched in event_schedules:
                ev_account = payload.get("account_id")
                if ev_account is not None and str(ev_account) != str(sched.account_id):
                    continue
                if sched.trigger_filter:
                    if not all(payload.get(k) == v for k, v in sched.trigger_filter.items()):
                        continue
                await self._dispatch_schedule(
                    sched,
                    slot_time=now,
                    now_utc=now,
                    idempotency_key=f"event:{sched.id}:{ev_name}:{ev_key}",
                )
