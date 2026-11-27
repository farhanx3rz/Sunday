"""Unit tests for Sunday Core task lifecycle."""

import pytest
import uuid
import asyncio

from sunday.core.events import EventType
from sunday.core.orchestrator import Orchestrator
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType


class AllowAllPolicy(ExecutionPolicy):
    def check_task(self, task_type, context=None):
        return ApprovalDecision(decision=PolicyDecision.ALLOW)

    def check_tool(self, tool_name, context=None):
        return ApprovalDecision(decision=PolicyDecision.ALLOW)

    def check_network(self, host):
        return ApprovalDecision(decision=PolicyDecision.ALLOW)


class DenyPolicy(ExecutionPolicy):
    def check_task(self, task_type, context=None):
        return ApprovalDecision(decision=PolicyDecision.DENY, reason="denied")

    def check_tool(self, tool_name, context=None):
        return ApprovalDecision(decision=PolicyDecision.ALLOW)

    def check_network(self, host):
        return ApprovalDecision(decision=PolicyDecision.ALLOW)


@pytest.mark.asyncio
async def test_create_and_list_task():
    oc = Orchestrator(policy=AllowAllPolicy())
    task = await oc.submit(TaskCreate(user_request="hello", task_type=TaskType.QUERY))
    assert task.status == TaskStatus.QUEUED
    tasks = await oc.list()
    assert any(t.id == task.id for t in tasks)
    fetched = await oc.get(task.id)
    assert fetched is not None
    assert fetched.user_request == "hello"


@pytest.mark.asyncio
async def test_task_status_transitions():
    oc = Orchestrator(policy=AllowAllPolicy())
    task = await oc.submit(TaskCreate(user_request="x", task_type=TaskType.QUERY))
    assert task.status == TaskStatus.QUEUED

    # Use worker with async handler manually
    from sunday.core.task_models import TaskStatus as TS
    await oc.task_manager.update_status(task.id, TS.RUNNING)
    task = await oc.get(task.id)
    assert task.status == TS.RUNNING


@pytest.mark.asyncio
async def test_cancel_task():
    oc = Orchestrator(policy=AllowAllPolicy())
    task = await oc.submit(TaskCreate(user_request="x", task_type=TaskType.QUERY))
    cancelled = await oc.cancel(task.id)
    assert cancelled.status == TaskStatus.CANCELLED


@pytest.mark.asyncio
async def test_pause_resume_task():
    oc = Orchestrator(policy=AllowAllPolicy())
    task = await oc.submit(TaskCreate(user_request="x", task_type=TaskType.QUERY))
    await oc.task_manager.update_status(task.id, TaskStatus.RUNNING)
    paused = await oc.pause(task.id)
    assert paused.status == TaskStatus.PAUSED
    resumed = await oc.resume(task.id)
    assert resumed.status == TaskStatus.RUNNING


@pytest.mark.asyncio
async def test_deny_policy_fails_task():
    oc = Orchestrator(policy=DenyPolicy())
    task = await oc.submit(TaskCreate(user_request="x", task_type=TaskType.QUERY))
    assert task.status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_waiting_approval():
    class ApprovalPolicy(ExecutionPolicy):
        def check_task(self, task_type, context=None):
            return ApprovalDecision(decision=PolicyDecision.REQUIRE_APPROVAL)

        def check_tool(self, tool_name, context=None):
            return ApprovalDecision(decision=PolicyDecision.ALLOW)

        def check_network(self, host):
            return ApprovalDecision(decision=PolicyDecision.ALLOW)

    oc = Orchestrator(policy=ApprovalPolicy())
    task = await oc.submit(TaskCreate(user_request="x", task_type=TaskType.QUERY))
    assert task.status == TaskStatus.WAITING_APPROVAL
    approved = await oc.approve(task.id)
    assert approved.status == TaskStatus.QUEUED


@pytest.mark.asyncio
async def test_event_emission():
    events = []
    oc = Orchestrator()
    oc.task_manager.publisher.subscribe(lambda e: events.append(e))
    task = await oc.submit(TaskCreate(user_request="x", task_type=TaskType.QUERY))
    types = [e.type for e in events]
    assert EventType.TASK_CREATED in types


@pytest.mark.asyncio
async def test_plan_created():
    oc = Orchestrator(policy=AllowAllPolicy())
    task = await oc.submit(TaskCreate(user_request="x", task_type=TaskType.QUERY))
    plan = oc.get_plan(task.id)
    assert plan is not None
    assert len(plan.steps) == 3
