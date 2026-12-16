import os
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("SUNDAY_SECRET_KEY", "pytest-worker-ephemeral-secret-key-0123456789")


@pytest.fixture(scope="session", autouse=True)
def isolate_worker_disk_state(tmp_path_factory: pytest.TempPathFactory):
    """Isolate disk-backed state files per pytest process/worker to prevent parallel collisions."""
    worker_dir = tmp_path_factory.mktemp("sunday_worker_state")
    env_defaults = {
        "SUNDAY_TOKEN_DB_URL": f"sqlite+aiosqlite:///{(worker_dir / 'sunday_tokens.db').as_posix()}",
        "SUNDAY_AUTONOMY_DB": str(worker_dir / "autonomy_trust.db"),
        "SUNDAY_SKILL_LEARNING_DB": str(worker_dir / "sunday_skill_learning.db"),
        "SUNDAY_CHANNELS_DB": str(worker_dir / "sunday_channels.db"),
        "SUNDAY_CREDENTIALS_FILE": str(worker_dir / "provider_credentials.enc"),
        "SUNDAY_AUTH_PASSWORD_FILE": str(worker_dir / "auth_password.json"),
        "SUNDAY_LEARNED_SHORTCUTS_FILE": str(worker_dir / "learned_shortcuts.json"),
        "SUNDAY_DEBUG_RENDERS_DIR": str(worker_dir / "debug_renders"),
    }
    for key, val in env_defaults.items():
        os.environ.setdefault(key, val)
    if not os.environ.get("SUNDAY_SECRET_KEY"):
        os.environ["SUNDAY_SECRET_KEY"] = "pytest-worker-ephemeral-secret-key-0123456789"
    try:
        from sunday.core.network_policy import network_policy

        network_policy.state_store.state_file_path = str(worker_dir / "sunday_security_state.json")
    except Exception:
        pass
    yield worker_dir


@pytest.fixture(autouse=True)
def clean_security_state():
    """Ensure tests run in clean UNLOCKED state and don't poison subsequent suites via disk/settings state."""
    from sunday.core import config as config_mod
    from sunday.core.network_policy import network_policy
    from sunday.core.windows_firewall import SocketInterceptor

    yield
    # Clean up worker-scoped and cwd security state files after each test
    for state_file in (
        getattr(network_policy.state_store, "state_file_path", ""),
        os.path.join(os.getcwd(), "sunday_security_state.json"),
    ):
        if state_file and os.path.exists(state_file):
            try:
                os.remove(state_file)
            except Exception:
                pass
    # Reset settings & in-memory state cleanly (without wiping module-scoped dependency_overrides)
    os.environ.pop("SUNDAY_AUTONOMY_MODE", None)
    config_mod.reset_settings()
    config_mod.settings.offline_lock = "unlocked"
    app_mod = sys.modules.get("sunday.api.app")
    if app_mod is not None:
        app_mod.settings = config_mod.settings
    fast_actor_mod = sys.modules.get("sunday.desktop.fast_actor")
    if fast_actor_mod is not None:
        with fast_actor_mod._PREWARM_LOCK:
            fast_actor_mod._PREWARM_CACHE = None
            fast_actor_mod._PREWARM_INFLIGHT = None
    if SocketInterceptor._installed:
        SocketInterceptor.set_active(False)

