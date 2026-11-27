"""Unit tests for operating modes and offline lock."""

from sunday.core.config import Settings, reset_settings, settings
from sunday.intelligence.modes import ModeConfig, ModeEnforcer, OfflineLock, OperatingMode


def test_local_mode_blocks_cloud():
    config = ModeConfig(mode=OperatingMode.LOCAL, offline_lock=OfflineLock.UNLOCKED)
    enforcer = ModeEnforcer(config)
    assert enforcer.provider_allowed("ollama") is True
    assert enforcer.provider_allowed("openai_compatible") is False


def test_online_mode_allows_configured():
    config = ModeConfig(
        mode=OperatingMode.ONLINE,
        offline_lock=OfflineLock.UNLOCKED,
        allowed_providers={"ollama", "openai_compatible"},
    )
    enforcer = ModeEnforcer(config)
    assert enforcer.provider_allowed("openai_compatible") is True


def test_offline_lock_blocks_cloud():
    config = ModeConfig(
        mode=OperatingMode.AUTO,
        offline_lock=OfflineLock.LOCKED,
        allowed_providers={"ollama", "openai_compatible"},
    )
    enforcer = ModeEnforcer(config)
    assert enforcer.provider_allowed("ollama") is True
    assert enforcer.provider_allowed("openai_compatible") is False
    assert enforcer.external_communication_allowed() is False


def test_offline_lock_allows_loopback():
    config = ModeConfig(mode=OperatingMode.LOCAL, offline_lock=OfflineLock.LOCKED)
    enforcer = ModeEnforcer(config)
    assert enforcer.host_allowed("127.0.0.1") is True
    assert enforcer.host_allowed("localhost") is True
    assert enforcer.host_allowed("example.com") is False


def test_can_use_cloud_local():
    config = ModeConfig(mode=OperatingMode.LOCAL, offline_lock=OfflineLock.UNLOCKED)
    enforcer = ModeEnforcer(config)
    assert enforcer.can_use_cloud() is False


def test_can_use_cloud_online_unlocked():
    config = ModeConfig(mode=OperatingMode.ONLINE, offline_lock=OfflineLock.UNLOCKED)
    enforcer = ModeEnforcer(config)
    assert enforcer.can_use_cloud() is True


def test_settings_defaults_local():
    reset_settings()
    s = Settings()
    assert s.operating_mode == "local"
    assert s.offline_lock == "unlocked"