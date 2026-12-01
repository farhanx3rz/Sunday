"""Integration tests for Sunday Self-Awareness, Capability Discovery & Dynamic Self-Model."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from sunday.cognition.capability_registry import (
    CapabilityRegistry,
    CapabilitySpec,
    CapabilityStatus,
)
from sunday.cognition.introspection import IntrospectionEngine
from sunday.cognition.self_model import SelfModelGenerator
from sunday.core.health_monitor import SystemHealthMonitor
from sunday.tools.registry import create_default_tool_registry


def test_startup_discovery_and_dynamic_registration_without_editing_self_model():
    reg = CapabilityRegistry()
    hm = SystemHealthMonitor()
    tool_reg = create_default_tool_registry()

    discovered = reg.discover_builtin_capabilities(tool_registry=tool_reg)
    ids = {c.id for c in discovered}
    assert "conversation.core" in ids
    assert "reasoning.cognitive_brain" in ids
    assert "memory.long_term" in ids
    assert "system.core_tools" in ids
    assert "browser.automation" in ids
    assert "desktop.automation" in ids
    assert "vision.perception" in ids

    # Dynamically register a hypothetical future Phase 10 capability without editing self_model.py
    reg.register(
        {
            "id": "automation.custom_future_scheduler",
            "name": "Proactive Scheduler",
            "description": "Schedule approved recurring tasks.",
            "category": "automation",
            "version": "1.0.0",
            "provider": "sunday.automation",
            "tools": ["automation.create_schedule"],
            "dependencies": ["postgresql"],
            "permissions": ["scheduler_access"],
            "requires_approval": True,
            "offline_supported": True,
        }
    )

    hm.record_passive_signal("local_inference", healthy=True, detail="Ollama ready")
    hm.record_passive_signal("postgresql", healthy=True, detail="PostgreSQL ready")
    hm.record_passive_signal("pc_worker", healthy=True, detail="PC worker ready")
    hm.record_passive_signal("browser_runtime", healthy=True, detail="Chromium ready")
    hm.record_passive_signal("windows_uia", healthy=True, detail="UIA ready")
    hm.record_passive_signal("vision_runtime", healthy=True, detail="RapidOCR ready")
    sm = SelfModelGenerator(reg, hm).generate(operating_mode="online", offline_lock="unlocked")

    browser_cap = next(c for c in sm.capabilities if c.id == "browser.automation")
    assert browser_cap.operational is True
    desktop_cap = next(c for c in sm.capabilities if c.id == "desktop.automation")
    assert desktop_cap.operational is True
    vision_cap = next(c for c in sm.capabilities if c.id == "vision.perception")
    assert vision_cap.operational is True
    sched_cap = next(c for c in sm.capabilities if c.id == "automation.custom_future_scheduler")
    assert sched_cap.operational is True

    # Offline Lock blocks cloud/non-offline capabilities immediately
    sm_locked = SelfModelGenerator(reg, hm).generate(operating_mode="online", offline_lock="locked")
    browser_locked = next(c for c in sm_locked.capabilities if c.id == "browser.automation")
    assert browser_locked.operational is False
    assert "Blocked by Offline Lock" in browser_locked.limitations


def test_dependency_failure_recovery_and_worker_disconnect():
    reg = CapabilityRegistry()
    hm = SystemHealthMonitor()
    reg.discover_builtin_capabilities(tool_registry=create_default_tool_registry())
    reg.register(
        {
            "id": "pc.automation",
            "name": "PC Automation",
            "description": "Control paired PC worker.",
            "category": "pc_automation",
            "version": "1.0.0",
            "provider": "sunday.devices",
            "dependencies": ["pc_worker"],
            "offline_supported": True,
        },
        allow_update=True,
    )

    hm.record_passive_signal("pc_worker", healthy=False, detail="Worker disconnected")
    sm = SelfModelGenerator(reg, hm).generate()
    pc_cap = next(c for c in sm.capabilities if c.id == "pc.automation")
    assert pc_cap.operational is False
    assert pc_cap.status == CapabilityStatus.UNAVAILABLE.value

    # Worker reconnects -> operational again
    hm.record_passive_signal("pc_worker", healthy=True, detail="1 worker online")
    sm2 = SelfModelGenerator(reg, hm).generate()
    pc_cap2 = next(c for c in sm2.capabilities if c.id == "pc.automation")
    assert pc_cap2.operational is True
    assert pc_cap2.status == CapabilityStatus.OPERATIONAL.value


def test_duplicate_and_invalid_manifests_rejected_and_removal_tracked():
    reg = CapabilityRegistry()
    reg.register(
        {
            "id": "communication.email",
            "name": "Email Integration",
            "description": "Send approved emails.",
            "category": "communication",
            "version": "1.0.0",
            "provider": "sunday.email",
        }
    )

    with pytest.raises(ValueError, match="already registered"):
        reg.register(
            {
                "id": "communication.email",
                "name": "Duplicate",
                "description": "Duplicate capability",
                "provider": "sunday.email",
            }
        )

    with pytest.raises(ValidationError):
        reg.register({"id": "Invalid Id With Spaces", "name": "Bad", "description": "Bad", "provider": "x"})

    assert reg.unregister("communication.email") is True
    hist = reg.get_change_history()
    assert hist[0].event == "capability.removed"
    assert hist[1].event == "capability.registered"


def test_introspection_engine_answers_accurately():
    reg = CapabilityRegistry()
    hm = SystemHealthMonitor()
    reg.discover_builtin_capabilities(tool_registry=create_default_tool_registry())
    hm.record_passive_signal("local_inference", healthy=True, detail="qwen3.5-9b:latest")
    hm.record_passive_signal("postgresql", healthy=True, detail="Connected")
    hm.record_passive_signal("memory", healthy=True, detail="Operational")
    hm.record_passive_signal("pc_worker", healthy=False, detail="No worker online")

    sm = SelfModelGenerator(reg, hm).generate(operating_mode="local", offline_lock="locked")
    engine = IntrospectionEngine(reg)

    offline_ans = engine.answer("Can you operate offline?", self_model=sm)
    assert "locked" in offline_ans["answer"].lower()
    assert "Operational offline capabilities" in offline_ans["answer"]

    pc_ans = engine.answer("Can you control my PC?", self_model=sm)
    assert "unavailable" in pc_ans["answer"].lower()

    hist_ans = engine.answer("What capabilities have you gained?", self_model=sm)
    assert "capability.registered" in hist_ans["answer"]
