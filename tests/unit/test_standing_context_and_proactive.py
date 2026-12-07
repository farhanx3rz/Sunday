from __future__ import annotations

from sunday.memory.standing_context import (
    CompanionContextBridge,
    LearnedHowToStore,
    StandingContextLedger,
)
from sunday.proactive.service import ProactiveCoordinator


def test_standing_context_ledger_deduplicates_identical_blocks():
    ledger = StandingContextLedger()
    assert ledger.needs_carrying("c1", "user_memory", "Farhan builds Sunday") is True
    assert ledger.needs_carrying("c1", "user_memory", "Farhan builds Sunday") is False
    assert ledger.needs_carrying("c1", "user_memory", "Farhan builds Sunday v2") is True
    ledger.forget("c1")
    assert ledger.needs_carrying("c1", "user_memory", "Farhan builds Sunday v2") is True


def test_companion_context_bridge_and_learned_howtos():
    bridge = CompanionContextBridge(max_turns_per_account=4)
    bridge.record_turn("acc1", "explain this trace", "it is a null pointer in main.py", window_title="VS Code")
    ctx = bridge.format_recent_context("acc1")
    assert "<RECENT_COMPANION_CONTEXT>" in ctx
    assert "explain this trace" in ctx

    store = LearnedHowToStore()
    store.record("PR reviews", "Always list security issues first.", tags=["git", "review"])
    prompt_sec = store.format_prompt_section("do a git review on my PR")
    assert "<LEARNED_HOW_TOS>" in prompt_sec
    assert "PR reviews" in prompt_sec


def test_proactive_coordinator_morning_deck():
    coord = ProactiveCoordinator()
    changed = coord.record_foreground_app("acc1", "Code.exe", "Sunday")
    assert changed is not None and changed["changed"] is True
    assert coord.record_foreground_app("acc1", "Code.exe", "Sunday") is None

    card = coord.generate_morning_brief(
        "acc1",
        user_profile={"active_projects": {"Sunday": {"value": True}}},
        recent_turns=[{"user": "build notch UI"}],
        scheduled_items=[{"name": "Daily sync"}],
    )
    deck = coord.get_deck("acc1", scheduled_items=[{"name": "Daily sync"}])
    assert len(deck["cards"]) == 1
    assert "1 scheduled routine(s)" in deck["cards"][0]["summary"]

    accepted = coord.accept_card("acc1", card.id)
    assert accepted is not None and accepted["accepted"] is True
    assert coord.dismiss_card("acc1", card.id) is True
    assert coord.get_deck("acc1")["cards"] == []


def test_proactive_brief_includes_foreground_and_skips_overlay_titles():
    from sunday.desktop.fast_actor import _SKIP_WINDOW_TITLES

    for overlay_title in ("sunday orb", "sunday notch", "sunday canvas", "sunday arc dock", "sunday point ring"):
        assert overlay_title in _SKIP_WINDOW_TITLES

    coord = ProactiveCoordinator()
    live_card = coord.generate_morning_brief(
        "acc1",
        foreground_app="Antigravity IDE",
        foreground_title="app.py - Sunday",
    )
    assert live_card.title == "Live Screen Brief"
    assert "Antigravity IDE" in live_card.summary

