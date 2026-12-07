from __future__ import annotations

import pytest

from sunday.browser.chrome_cdp_driver import ChromeCdpDriver


def test_chrome_cdp_driver_enforces_local_and_offline_lock():
    with pytest.raises(PermissionError, match="LOCAL mode"):
        ChromeCdpDriver.assert_network_allowed(operating_mode="local", offline_lock="unlocked")

    with pytest.raises(PermissionError, match="offline_lock"):
        ChromeCdpDriver.assert_network_allowed(operating_mode="auto", offline_lock="locked")

    ChromeCdpDriver.assert_network_allowed(operating_mode="auto", offline_lock="unlocked")


def test_chrome_cdp_batch_validation():
    valid = ChromeCdpDriver.validate_batch_steps([
        {"op": "click_ref", "ref": "r1"},
        {"op": "type_ref", "ref": "r2", "text": "hello"},
        {"op": "wait_for", "ms": 200},
    ])
    assert len(valid) == 3

    with pytest.raises(ValueError, match="max 20"):
        ChromeCdpDriver.validate_batch_steps([{"op": "wait_for", "ms": 50}] * 21)

    with pytest.raises(ValueError, match="unsupported"):
        ChromeCdpDriver.validate_batch_steps([{"op": "rm_rf"}])
