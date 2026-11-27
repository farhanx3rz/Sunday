"""Phase 10 (Milestone 02M) Scheduler & Proactive Tasks package."""

from sunday.automation.heartbeat import HeartbeatEvaluator, format_background_artifact_card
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
)
from sunday.automation.recurrence import compute_next_run, next_cron_occurrence, resolve_system_timezone, validate_timezone
from sunday.automation.registry import register_scheduler_tools
from sunday.automation.repository import SqlScheduleRepository
from sunday.automation.scheduler import CloudSchedulerService

__all__ = [
    "CloudSchedulerService",
    "HeartbeatEvaluator",
    "MisfirePolicy",
    "OfflineDevicePolicy",
    "RetryPolicy",
    "ScheduleCreate",
    "ScheduleKind",
    "ScheduleRecord",
    "ScheduleRunRecord",
    "ScheduleRunStatus",
    "ScheduleStatus",
    "ScheduleUpdate",
    "SqlScheduleRepository",
    "compute_next_run",
    "compute_schedule_proposal_hash",
    "format_background_artifact_card",
    "next_cron_occurrence",
    "register_scheduler_tools",
    "resolve_system_timezone",
    "validate_timezone",
]
