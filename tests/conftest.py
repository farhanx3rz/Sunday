import os
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


@pytest.fixture(autouse=True)
def clean_security_state():
    """Ensure tests run in clean UNLOCKED state and don't poison subsequent suites via disk/settings state."""
    from sunday.core import config as config_mod
    from sunday.core.windows_firewall import SocketInterceptor

    yield
    # Clean up disk file after each test so state doesn't persist across test files
    state_file = os.path.join(os.getcwd(), "sunday_security_state.json")
    if os.path.exists(state_file):
        try:
            os.remove(state_file)
        except Exception:
            pass
    # Reset settings & in-memory state cleanly
    os.environ.pop("SUNDAY_AUTONOMY_MODE", None)
    config_mod.reset_settings()
    config_mod.settings.offline_lock = "unlocked"
    app_mod = sys.modules.get("sunday.api.app")
    if app_mod is not None:
        app_mod.settings = config_mod.settings
    if SocketInterceptor._installed:
        SocketInterceptor.set_active(False)

