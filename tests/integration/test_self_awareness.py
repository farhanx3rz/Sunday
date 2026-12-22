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


def test_full_feature_discovery_host_awareness_and_prompt_wiring():
    from sunday.api.app import _conversation_prompt
    from sunday.core.system_profile import HostSystemProfile

    reg = CapabilityRegistry()
    hm = SystemHealthMonitor()
    tool_reg = create_default_tool_registry()
    all_tools = tool_reg.list_tools(include_disabled=True)
    assert len(all_tools) >= 96

    discovered = reg.discover_builtin_capabilities(tool_registry=tool_reg)
    ids = {c.id for c in discovered}
    for expected_id in (
        "system.host_awareness",
        "companion.screen_teaching",
        "coding.orchestrator",
        "channels.messaging",
        "proactive.morning_deck",
        "autonomy.governance",
        "voice.cloud_tts",
    ):
        assert expected_id in ids, f"Missing expected built-in capability: {expected_id}"

    hm.record_passive_signal("local_inference", healthy=True, detail="qwen3.5-9b:latest")
    hm.record_passive_signal("postgresql", healthy=True, detail="Connected")
    hm.record_passive_signal("memory", healthy=True, detail="Operational")
    hm.record_passive_signal("voice_cloud_tts", healthy=False, detail="API key not configured")

    fake_profile = HostSystemProfile(
        os_name="Windows",
        os_release="11",
        architecture="AMD64",
        hostname="WORKSTATION",
        python_version="3.12.0",
        cpu_name="AMD Ryzen 9 7950X",
        cpu_cores_physical=16,
        cpu_cores_logical=32,
        ram_total_gb=64.0,
        ram_available_gb=48.5,
        ram_used_percent=24.2,
        installed_coding_clis=["Antigravity CLI (antigravity)"],
    ).model_dump(mode="json")

    sm = SelfModelGenerator(reg, hm).generate(
        operating_mode="local",
        offline_lock="unlocked",
        system_profile=fake_profile,
    )
    assert sm.system_profile["cpu_name"] == "AMD Ryzen 9 7950X"
    compact_block = sm.compact_awareness_block()
    assert "AMD Ryzen 9 7950X" in compact_block
    assert "Operational features" in compact_block

    engine = IntrospectionEngine(reg)
    assert IntrospectionEngine.is_introspection_query("What GPU and RAM do I have?")
    assert IntrospectionEngine.is_introspection_query("Can you draw on my screen?")
    assert IntrospectionEngine.is_introspection_query("Do you have a coding orchestrator?")
    assert IntrospectionEngine.is_introspection_query("What messaging channels do you support?")

    hw_ans = engine.answer("What are my system specs?", self_model=sm)
    assert hw_ans["category"] == "system_hardware"
    assert "AMD Ryzen 9 7950X" in hw_ans["answer"]
    assert "48.5 GB available / 64.0 GB total" in hw_ans["answer"]

    draw_ans = engine.answer("Can you draw on my screen?", self_model=sm)
    assert draw_ans["category"] == "companion"
    assert "Hyperaware Screen Companion" in draw_ans["answer"]

    coding_ans = engine.answer("Do you have a coding orchestrator?", self_model=sm)
    assert coding_ans["category"] == "coding"
    assert "Antigravity CLI" in coding_ans["answer"]

    chan_ans = engine.answer("What messaging channels do you support?", self_model=sm)
    assert chan_ans["category"] == "channels"
    assert "24 messaging channel adapters" in chan_ans["answer"]

    prompt = _conversation_prompt(
        [],
        "Hi Sunday",
        system_awareness_summary=compact_block,
    )
    assert "[Live System & Feature Awareness" in prompt
    assert "AMD Ryzen 9 7950X" in prompt
