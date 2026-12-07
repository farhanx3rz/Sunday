from __future__ import annotations

from sunday.desktop.take_back_guard import UserTakeBackGuard


def test_take_back_guard_aborts_on_mouse_deviation_or_escape():
    reasons = []
    guard = UserTakeBackGuard(deviation_threshold_px=18.0)
    guard.begin_session(expected_pos=(500, 500), on_take_back=lambda r: reasons.append(r))

    # Within threshold -> continues cleanly
    assert guard.check_interrupted(current_pos=(508, 505), escape_pressed=False) is False

    # User yanks mouse >18px away -> instant take-back
    assert guard.check_interrupted(current_pos=(620, 500), escape_pressed=False) is True
    assert guard.took_back is True
    assert reasons and "cursor_moved" in reasons[0]

    # Escape key test
    reasons2 = []
    guard.begin_session(expected_pos=(200, 200), on_take_back=lambda r: reasons2.append(r))
    assert guard.check_interrupted(current_pos=(200, 200), escape_pressed=True) is True
    assert reasons2 == ["escape_pressed"]
