"""Canonical SQL repository for Phase 10 schedules and idempotent run claims."""

from __future__ import annotations

from datetime import datetime
import json
from typing import Any, Dict, List, Optional
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.automation.models import (
    MisfirePolicy,
    OfflineDevicePolicy,
    RetryPolicy,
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
from sunday.db.models import Schedule, ScheduleRun


def _to_schedule_record(row: Schedule) -> ScheduleRecord:
    try:
        trigger_filter = json.loads(row.trigger_filter_json or "{}")
    except Exception:
        trigger_filter = {}
    try:
        retry_raw = json.loads(row.retry_policy_json or "{}")
        retry_policy = RetryPolicy.model_validate(retry_raw)
    except Exception:
        retry_policy = RetryPolicy()
    try:
        meta = json.loads(row.metadata_json or "{}")
    except Exception:
        meta = {}

    return ScheduleRecord(
        id=str(row.id),
        account_id=str(row.account_id),
        owner_id=str(row.owner_id),
        name=row.name,
        description=row.description,
        schedule_kind=ScheduleKind(row.schedule_kind),
        user_request=row.user_request,
        task_type=row.task_type,
        skill_id=row.skill_id,
        target_device_id=row.target_device_id,
        timezone=row.timezone,
        schedule_rule=row.schedule_rule,
        recurrence_rule=row.recurrence_rule,
        trigger_event_type=row.trigger_event_type,
        trigger_filter=trigger_filter,
        depends_on_task_id=row.depends_on_task_id,
        depends_on_schedule_id=row.depends_on_schedule_id,
        enabled=bool(row.enabled),
        status=ScheduleStatus(row.status),
        next_run_at=row.next_run_at,
        last_run_at=row.last_run_at,
        last_outcome=row.last_outcome,
        last_error=row.last_error,
        retry_policy=retry_policy,
        misfire_policy=MisfirePolicy(row.misfire_policy),
        offline_device_policy=OfflineDevicePolicy(row.offline_device_policy),
        permission_policy_ref=row.permission_policy_ref,
        approval_expires_at=row.approval_expires_at,
        proposal_hash=row.proposal_hash,
        consecutive_failures=int(row.consecutive_failures or 0),
        metadata=meta,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_run_record(row: ScheduleRun) -> ScheduleRunRecord:
    return ScheduleRunRecord(
        id=str(row.id),
        schedule_id=str(row.schedule_id),
        account_id=str(row.account_id),
        idempotency_key=row.idempotency_key,
        scheduled_for=row.scheduled_for,
        attempt=int(row.attempt),
        status=ScheduleRunStatus(row.status),
        task_id=row.task_id,
        outcome=row.outcome,
        error=row.error,
        started_at=row.started_at,
        finished_at=row.finished_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlScheduleRepository:
    """Authoritative persistent store for cloud schedules and run deduplication."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def create_schedule(
        self,
        *,
        account_id: str,
        owner_id: str,
        payload: ScheduleCreate,
        resolved_timezone: str,
        next_run_at: Optional[datetime],
        proposal_hash: str,
    ) -> ScheduleRecord:
        sched_id = str(uuid.uuid4())
        status_val = ScheduleStatus.ACTIVE.value if payload.enabled else ScheduleStatus.PAUSED.value
        row = Schedule(
            id=sched_id,
            account_id=str(account_id),
            owner_id=str(owner_id),
            name=payload.name,
            description=payload.description,
            schedule_kind=payload.schedule_kind.value,
            user_request=payload.user_request,
            task_type=payload.task_type,
            skill_id=payload.skill_id,
            target_device_id=payload.target_device_id,
            timezone=resolved_timezone,
            schedule_rule=payload.schedule_rule,
            recurrence_rule=payload.recurrence_rule,
            trigger_event_type=payload.trigger_event_type,
            trigger_filter_json=json.dumps(payload.trigger_filter or {}),
            depends_on_task_id=payload.depends_on_task_id,
            depends_on_schedule_id=payload.depends_on_schedule_id,
            enabled=bool(payload.enabled),
            status=status_val,
            next_run_at=next_run_at,
            retry_policy_json=payload.retry_policy.model_dump_json(),
            misfire_policy=payload.misfire_policy.value,
            offline_device_policy=payload.offline_device_policy.value,
            permission_policy_ref=payload.permission_policy_ref,
            approval_expires_at=payload.approval_expires_at,
            proposal_hash=proposal_hash,
            consecutive_failures=0,
            metadata_json=json.dumps(payload.metadata or {}),
        )
        async with self.sessions() as session, session.begin():
            session.add(row)
            await session.flush()
            await session.refresh(row)
            return _to_schedule_record(row)

    async def get_schedule(self, account_id: str, schedule_id: str) -> Optional[ScheduleRecord]:
        async with self.sessions() as session:
            row = await session.scalar(
                select(Schedule).where(Schedule.id == str(schedule_id), Schedule.account_id == str(account_id))
            )
            return _to_schedule_record(row) if row is not None else None

    async def get_schedule_internal(self, schedule_id: str) -> Optional[ScheduleRecord]:
        async with self.sessions() as session:
            row = await session.scalar(select(Schedule).where(Schedule.id == str(schedule_id)))
            return _to_schedule_record(row) if row is not None else None

    async def list_schedules(
        self,
        account_id: str,
        *,
        status: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> List[ScheduleRecord]:
        async with self.sessions() as session:
            stmt = select(Schedule).where(Schedule.account_id == str(account_id))
            if status is not None:
                stmt = stmt.where(Schedule.status == status)
            if enabled is not None:
                stmt = stmt.where(Schedule.enabled == enabled)
            stmt = stmt.order_by(Schedule.created_at.desc())
            rows = (await session.scalars(stmt)).all()
            return [_to_schedule_record(r) for r in rows]

    async def list_due_schedules(self, now_utc: datetime) -> List[ScheduleRecord]:
        async with self.sessions() as session:
            stmt = (
                select(Schedule)
                .where(
                    Schedule.enabled.is_(True),
                    Schedule.status == ScheduleStatus.ACTIVE.value,
                    Schedule.next_run_at.is_not(None),
                    Schedule.next_run_at <= now_utc,
                )
                .order_by(Schedule.next_run_at.asc())
            )
            rows = (await session.scalars(stmt)).all()
            return [_to_schedule_record(r) for r in rows]

    async def list_event_schedules(self, event_type: str) -> List[ScheduleRecord]:
        async with self.sessions() as session:
            stmt = select(Schedule).where(
                Schedule.enabled.is_(True),
                Schedule.status == ScheduleStatus.ACTIVE.value,
                Schedule.schedule_kind == ScheduleKind.EVENT.value,
                Schedule.trigger_event_type == event_type,
            )
            rows = (await session.scalars(stmt)).all()
            return [_to_schedule_record(r) for r in rows]

    async def list_dependent_schedules(
        self,
        *,
        depends_on_task_id: Optional[str] = None,
        depends_on_schedule_id: Optional[str] = None,
    ) -> List[ScheduleRecord]:
        if not depends_on_task_id and not depends_on_schedule_id:
            return []
        async with self.sessions() as session:
            stmt = select(Schedule).where(
                Schedule.enabled.is_(True),
                Schedule.status == ScheduleStatus.ACTIVE.value,
                Schedule.schedule_kind == ScheduleKind.DEPENDENT.value,
            )
            if depends_on_task_id:
                stmt = stmt.where(Schedule.depends_on_task_id == str(depends_on_task_id))
            if depends_on_schedule_id:
                stmt = stmt.where(Schedule.depends_on_schedule_id == str(depends_on_schedule_id))
            rows = (await session.scalars(stmt)).all()
            return [_to_schedule_record(r) for r in rows]

    async def update_schedule_fields(
        self,
        schedule_id: str,
        *,
        account_id: Optional[str] = None,
        fields: Dict[str, Any],
    ) -> Optional[ScheduleRecord]:
        async with self.sessions() as session, session.begin():
            stmt = select(Schedule).where(Schedule.id == str(schedule_id))
            if account_id is not None:
                stmt = stmt.where(Schedule.account_id == str(account_id))
            row = await session.scalar(stmt)
            if row is None:
                return None
            for k, v in fields.items():
                setattr(row, k, v)
            row.updated_at = utcnow_naive()
            await session.flush()
            await session.refresh(row)
            return _to_schedule_record(row)

    async def apply_user_update(
        self,
        account_id: str,
        schedule_id: str,
        patch: ScheduleUpdate,
        *,
        recomputed_next_run: Optional[datetime],
        recompute_next: bool,
    ) -> Optional[ScheduleRecord]:
        async with self.sessions() as session, session.begin():
            row = await session.scalar(
                select(Schedule).where(Schedule.id == str(schedule_id), Schedule.account_id == str(account_id))
            )
            if row is None:
                return None
            if patch.name is not None:
                row.name = patch.name
            if patch.description is not None:
                row.description = patch.description
            if patch.user_request is not None:
                row.user_request = patch.user_request
            if patch.target_device_id is not None:
                row.target_device_id = patch.target_device_id
            if patch.timezone is not None:
                row.timezone = patch.timezone
            if patch.schedule_rule is not None:
                row.schedule_rule = patch.schedule_rule
            if patch.recurrence_rule is not None:
                row.recurrence_rule = patch.recurrence_rule
            if patch.retry_policy is not None:
                row.retry_policy_json = patch.retry_policy.model_dump_json()
            if patch.misfire_policy is not None:
                row.misfire_policy = patch.misfire_policy.value
            if patch.offline_device_policy is not None:
                row.offline_device_policy = patch.offline_device_policy.value
            if patch.permission_policy_ref is not None:
                row.permission_policy_ref = patch.permission_policy_ref
            if patch.approval_expires_at is not None:
                row.approval_expires_at = patch.approval_expires_at
            if patch.enabled is not None:
                row.enabled = patch.enabled
                if row.status not in {ScheduleStatus.CANCELLED.value, ScheduleStatus.COMPLETED.value}:
                    row.status = ScheduleStatus.ACTIVE.value if patch.enabled else ScheduleStatus.PAUSED.value
            if patch.reapprove:
                row.proposal_hash = compute_schedule_proposal_hash(
                    user_request=row.user_request,
                    task_type=row.task_type,
                    skill_id=row.skill_id,
                    target_device_id=row.target_device_id,
                    permission_policy_ref=row.permission_policy_ref,
                )
                if row.status == ScheduleStatus.WAITING_APPROVAL.value and row.enabled:
                    row.status = ScheduleStatus.ACTIVE.value
            if recompute_next:
                row.next_run_at = recomputed_next_run
            row.updated_at = utcnow_naive()
            await session.flush()
            await session.refresh(row)
            return _to_schedule_record(row)

    async def try_claim_run(
        self,
        *,
        schedule_id: str,
        account_id: str,
        idempotency_key: str,
        scheduled_for: datetime,
        attempt: int = 1,
        status: ScheduleRunStatus = ScheduleRunStatus.CLAIMED,
    ) -> Optional[ScheduleRunRecord]:
        """Atomically claim a scheduled slot; returns None if already claimed."""
        run = ScheduleRun(
            id=str(uuid.uuid4()),
            schedule_id=str(schedule_id),
            account_id=str(account_id),
            idempotency_key=idempotency_key,
            scheduled_for=scheduled_for,
            attempt=attempt,
            status=status.value,
            started_at=utcnow_naive(),
        )
        try:
            async with self.sessions() as session, session.begin():
                session.add(run)
                await session.flush()
                await session.refresh(run)
                return _to_run_record(run)
        except IntegrityError:
            return None

    async def update_run(
        self,
        run_id: str,
        *,
        status: Optional[ScheduleRunStatus] = None,
        task_id: Optional[str] = None,
        outcome: Optional[str] = None,
        error: Optional[str] = None,
        finished_at: Optional[datetime] = None,
    ) -> Optional[ScheduleRunRecord]:
        async with self.sessions() as session, session.begin():
            row = await session.scalar(select(ScheduleRun).where(ScheduleRun.id == str(run_id)))
            if row is None:
                return None
            if status is not None:
                row.status = status.value
            if task_id is not None:
                row.task_id = str(task_id)
            if outcome is not None:
                row.outcome = outcome
            if error is not None:
                row.error = error
            if finished_at is not None:
                row.finished_at = finished_at
            row.updated_at = utcnow_naive()
            await session.flush()
            await session.refresh(row)
            return _to_run_record(row)

    async def get_run_by_task_id(self, task_id: str) -> Optional[ScheduleRunRecord]:
        async with self.sessions() as session:
            row = await session.scalar(select(ScheduleRun).where(ScheduleRun.task_id == str(task_id)))
            return _to_run_record(row) if row is not None else None

    async def list_runs(self, account_id: str, schedule_id: str, limit: int = 50) -> List[ScheduleRunRecord]:
        async with self.sessions() as session:
            stmt = (
                select(ScheduleRun)
                .where(ScheduleRun.account_id == str(account_id), ScheduleRun.schedule_id == str(schedule_id))
                .order_by(ScheduleRun.created_at.desc())
                .limit(limit)
            )
            rows = (await session.scalars(stmt)).all()
            return [_to_run_record(r) for r in rows]
