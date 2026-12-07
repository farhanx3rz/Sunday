from __future__ import annotations

from sunday.desktop.guided_walkthrough import GuidedWalkthroughController


def test_guided_walkthrough_arms_prefetches_and_advances():
    ctrl = GuidedWalkthroughController()
    emitted = []
    prefetched = []

    res = ctrl.start_session(
        "s1",
        [
            {"label": "Open File", "rect": [100, 100, 80, 40], "instruction": "Click File"},
            {"label": "Click Save", "rect": [300, 200, 90, 40], "instruction": "Click Save"},
        ],
        emit_callback=lambda ev, data: emitted.append((ev, data)),
        prefetch_callback=lambda sid, step: prefetched.append((sid, step.label)),
    )
    assert res["active"] is True
    assert res["step_index"] == 0
    assert prefetched == [("s1", "Click Save")]
    assert emitted[-1][0] == "canvas.guided_step"

    # Far click does not advance
    miss = ctrl.check_step_completed("s1", click_point=(600, 600))
    assert miss["advanced"] is False

    # Click inside target advances to step 2
    hit = ctrl.check_step_completed("s1", click_point=(120, 115))
    assert hit["advanced"] is True
    assert hit["step_index"] == 1

    # Visual dHash change >= 8 finishes walkthrough
    fin = ctrl.check_step_completed("s1", dhash_delta=10)
    assert fin["advanced"] is True
    assert fin["completed"] is True
    assert emitted[-1][0] == "canvas.guided_complete"
