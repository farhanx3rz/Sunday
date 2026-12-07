"""Unit tests for Host System & Runtime Profiler."""

from __future__ import annotations

import pytest

from sunday.core.system_profile import (
    GpuInfo,
    HostSystemProfile,
    SystemProfiler,
    get_system_profiler,
    reset_system_profiler,
)


def test_system_profiler_collects_valid_host_profile():
    profiler = SystemProfiler(static_ttl_seconds=300.0, dynamic_ttl_seconds=15.0)
    profile = profiler.get_profile()

    assert isinstance(profile, HostSystemProfile)
    assert profile.os_name
    assert profile.python_version
    assert profile.cpu_cores_logical >= 1
    assert profile.ram_total_gb > 0
    assert len(profile.disks) >= 1
    assert "python" in profile.installed_runtimes

    compact = profile.compact_summary()
    assert "Host:" in compact
    assert "GPU:" in compact

    detailed = profile.detailed_summary()
    assert "**OS:**" in detailed
    assert "**CPU:**" in detailed
    assert "**Memory (RAM):**" in detailed


def test_system_profiler_caching_and_force_refresh():
    profiler = SystemProfiler(static_ttl_seconds=300.0, dynamic_ttl_seconds=15.0)
    p1 = profiler.get_profile()
    p2 = profiler.get_profile()
    assert p1 is p2

    p3 = profiler.get_profile(force_refresh=True)
    assert p3 is not p1


def test_system_profiler_nvidia_fallback_when_missing(monkeypatch: pytest.MonkeyPatch):
    import sunday.core.system_profile as sp_mod

    monkeypatch.setattr(sp_mod, "_probe_nvidia_gpus", lambda: [])
    monkeypatch.setattr(
        sp_mod,
        "_probe_windows_cim_gpus",
        lambda: [GpuInfo(name="Integrated Mock GPU", vram_total_mb=512)],
    )
    monkeypatch.setattr(sp_mod.shutil, "which", lambda name: None if name == "nvidia-smi" else f"/usr/bin/{name}")

    profiler = SystemProfiler(static_ttl_seconds=300.0, dynamic_ttl_seconds=15.0)
    prof = profiler.get_profile(force_refresh=True)
    assert len(prof.gpus) == 1
    assert prof.gpus[0].name == "Integrated Mock GPU"
    assert prof.gpus[0].vram_total_mb == 512


def test_system_profiler_merges_device_environments():
    profiler = SystemProfiler()
    dev_env = {
        "dev-1": {
            "os_name": "windows",
            "user_home": r"C:\Users\Test",
            "desktop": r"C:\Users\Test\Desktop",
            "drives": ["C:\\"],
        }
    }
    prof = profiler.get_profile(device_environments=dev_env)
    assert "dev-1" in prof.paired_devices
    assert prof.paired_devices["dev-1"]["user_home"] == r"C:\Users\Test"


def test_system_profiler_singleton_reset():
    reset_system_profiler()
    p1 = get_system_profiler()
    p2 = get_system_profiler()
    assert p1 is p2
    reset_system_profiler()
    p3 = get_system_profiler()
    assert p3 is not p1
