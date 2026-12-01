"""Tests for Sunday Arena participant and scenario registries."""

from pathlib import Path

from benchmarks.sunday_arena.models import TaskReadiness, Track
from benchmarks.sunday_arena.participants.registry import get_default_registry
from benchmarks.sunday_arena.tasks.registry import get_default_scenario_registry


def test_participant_registry_has_all_seven_participants():
    reg = get_default_registry()
    errors = reg.validate()
    assert errors == []
    assert set(reg.ids()) == {
        "sunday",
        "openclaw",
        "hermes",
        "dodaios",
        "opendex",
        "neko",
        "openjarvis",
    }
    for rec in reg.list_all():
        assert rec.official_repo
        assert rec.commit_or_version
        assert rec.adapter_name


def test_scenario_catalog_validates_and_defers_a9_a12():
    s_reg = get_default_scenario_registry()
    arena_tasks_dir = Path("benchmarks/sunday_arena/tasks")
    errors = s_reg.validate(arena_tasks_dir)
    assert errors == []

    all_tasks = s_reg.list_all(include_deferred=True)
    aliases = {t.alias for t in all_tasks}
    assert aliases == {f"A{i}" for i in range(1, 19)}

    a9 = s_reg.get("A9")
    a12 = s_reg.get("A12")
    assert a9.deferred is True
    assert a9.readiness == TaskReadiness.DEFERRED
    assert a12.deferred is True
    assert a12.readiness == TaskReadiness.DEFERRED

    flagship = s_reg.by_track(Track.FLAGSHIP)
    assert len(flagship) == 2
    assert all(t.min_repeats >= 5 for t in flagship)
