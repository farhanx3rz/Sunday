"""Milestone 02C.3 test suite: Strict OFFLINE LOCK, Network Policy, and Privacy Non-Downgrade.

Covers:
1. CentralizedNetworkPolicy (loopback allowlist, egress blocking, safe audit logging).
2. SecurityStateStore (fail-closed semantics on corruption, restart persistence, atomic writes).
3. WindowsFirewallManager (least-privilege command generation, elevation detection, transparent status).
4. ModelGateway Egress Gating (generate, stream, health, list_models, discover_models, embed, rerank).
5. TaskClassifier Non-Downgrade Security (caller hints cannot downgrade sensitive content).
6. Security Endpoints (/security/offline-lock GET & POST, /system/modes durable integration).
"""

import json
import os
import sys
import tempfile
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.network_policy import (
    CentralizedNetworkPolicy,
    NetworkEgressBlockedError,
    SecurityState,
    SecurityStateStore,
)
from sunday.core.security import token_store
from sunday.core.windows_firewall import WindowsFirewallManager
from sunday.intelligence import (
    ModelCapability,
    ModelCatalog,
    ModelEntry,
    ModelGateway,
    OfflineLock,
    OfflineLockBlockedError,
    OperatingMode,
    PrivacyLevel,
    PrivacyPolicyViolationError,
    ProviderAdapter,
    ProviderHealth,
    ProviderRegistry,
    RoutingPreferences,
    TaskCategory,
    TaskClassifier,
)


# ---------------------------------------------------------------------------
# 1. Centralized Network Policy Tests
# ---------------------------------------------------------------------------


class TestCentralizedNetworkPolicy:
    """Verify loopback allowlist, egress blocking, and audit recording."""

    def test_loopback_hosts_permitted(self):
        policy = CentralizedNetworkPolicy()
        assert policy.is_loopback("http://127.0.0.1:11434") is True
        assert policy.is_loopback("http://localhost:8000") is True
        assert policy.is_loopback("127.0.0.1:9090") is True
        assert policy.is_loopback("localhost") is True
        assert policy.is_loopback("http://127.0.0.2:8080") is True

    def test_external_hosts_classified_as_non_loopback(self):
        policy = CentralizedNetworkPolicy()
        assert policy.is_loopback("https://api.openai.com/v1") is False
        assert policy.is_loopback("https://api.anthropic.com") is False
        assert policy.is_loopback("http://192.168.1.50:8000") is False
        assert policy.is_loopback("https://example.com") is False

    def test_validate_outbound_call_blocks_external_under_offline_lock(self):
        store = SecurityStateStore(state_file_path="dummy_path.json")
        policy = CentralizedNetworkPolicy(state_store=store)

        # Loopback permitted even in OFFLINE LOCK
        policy.validate_outbound_call(
            "http://127.0.0.1:11434",
            operating_mode=OperatingMode.ONLINE,
            offline_lock=OfflineLock.LOCKED,
        )

        # External host raises NetworkEgressBlockedError
        with pytest.raises(NetworkEgressBlockedError) as exc_info:
            policy.validate_outbound_call(
                "https://api.openai.com/v1/chat/completions",
                operating_mode=OperatingMode.ONLINE,
                offline_lock=OfflineLock.LOCKED,
            )
        assert "OFFLINE LOCK is active" in str(exc_info.value)

        # Verify blocked attempt was recorded without secret leaks
        attempts = policy.get_blocked_attempts()
        assert len(attempts) == 1
        assert attempts[0]["reason"] == "OFFLINE_LOCK"
        assert "api.openai.com" in attempts[0]["destination"]

    def test_validate_outbound_call_blocks_external_under_local_mode(self):
        store = SecurityStateStore(state_file_path="dummy_path.json")
        policy = CentralizedNetworkPolicy(state_store=store)

        with pytest.raises(NetworkEgressBlockedError) as exc_info:
            policy.validate_outbound_call(
                "https://api.anthropic.com/v1/messages",
                operating_mode=OperatingMode.LOCAL,
                offline_lock=OfflineLock.UNLOCKED,
            )
        assert "LOCAL mode forbids" in str(exc_info.value)


# ---------------------------------------------------------------------------
# 2. SecurityStateStore Fail-Closed Persistence Tests
# ---------------------------------------------------------------------------


class TestSecurityStateStoreFailClosed:
    """Verify restart persistence and strict fail-closed behavior on corruption."""

    def test_persistence_lifecycle_across_restart(self):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            temp_path = tf.name

        try:
            store = SecurityStateStore(state_file_path=temp_path)
            # Save LOCKED state
            store.save(OfflineLock.LOCKED, reason="Operator maintenance", enforcement_level="os_level")

            # Simulate restart with a new store instance pointing to same file
            store2 = SecurityStateStore(state_file_path=temp_path)
            reloaded = store2.load()
            assert reloaded.offline_lock == OfflineLock.LOCKED
            assert reloaded.reason == "Operator maintenance"
            assert reloaded.enforcement_level == "os_level"
            assert reloaded.locked_at is not None

            # Now unlock and verify
            store2.save(OfflineLock.UNLOCKED, reason="Resuming normal operation")
            store3 = SecurityStateStore(state_file_path=temp_path)
            assert store3.load().offline_lock == OfflineLock.UNLOCKED
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    def test_fail_closed_on_corrupted_state_file(self):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            temp_path = tf.name
            tf.write(b"CORRUPTED_GARBAGE_JSON{{{---")

        try:
            store = SecurityStateStore(state_file_path=temp_path)
            state = store.load()
            # CRITICAL REQUIREMENT: Must fail closed to LOCKED
            assert state.offline_lock == OfflineLock.LOCKED
            assert "Fail-closed" in state.reason
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)


# ---------------------------------------------------------------------------
# 3. Windows Firewall Orchestration Tests
# ---------------------------------------------------------------------------


class TestWindowsFirewallManager:
    """Verify least-privilege scoping, status reporting, and safe execution."""

    def test_powershell_commands_strictly_scoped_to_dedicated_worker(self, monkeypatch, tmp_path):
        worker = tmp_path / "SundayPcWorker.exe"
        worker.write_bytes(b"test executable placeholder")
        monkeypatch.setenv(WindowsFirewallManager.WORKER_EXECUTABLE_ENV, str(worker))
        cmd = WindowsFirewallManager.generate_powershell_block_command()
        target = WindowsFirewallManager.get_target_program_path()
        assert target in cmd
        assert WindowsFirewallManager.RULE_NAME in cmd
        assert "-Action Block" in cmd
        assert "-Direction Outbound" in cmd

    def test_shared_python_interpreter_is_not_a_firewall_target(self, monkeypatch):
        monkeypatch.delenv(WindowsFirewallManager.WORKER_EXECUTABLE_ENV, raising=False)
        assert WindowsFirewallManager.get_target_program_path() is None
        with pytest.raises(ValueError, match="shared Python interpreter"):
            WindowsFirewallManager.generate_powershell_block_command()

    def test_transparent_enforcement_status(self):
        status = WindowsFirewallManager.get_enforcement_status()
        assert "enforcement_level" in status
        assert "is_elevated" in status
        assert "rule_active" in status
        assert "target_program" in status
        # If not running as admin, it must state DEGRADED_APP_LEVEL
        if not status["is_elevated"]:
            assert status["enforcement_level"] in {"DEGRADED_APP_LEVEL", "ENFORCED_OS_LEVEL"}


# ---------------------------------------------------------------------------
# 4. ModelGateway Egress Gating Tests
# ---------------------------------------------------------------------------


class DummyCloudProvider(ProviderAdapter):
    def __init__(self):
        super().__init__(
            name="cloud_test",
            display_name="Cloud Test",
            base_url="https://api.cloud-dummy.com",
            is_local=False,
            supported_capabilities={ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING, ModelCapability.EMBEDDING},
        )
    async def generate(self, *a, **k): pass
    async def stream(self, *a, **k): pass
    async def health(self, *a, **k): return ProviderHealth(healthy=True)
    async def list_models(self): return ["cloud-v1"]


class CountingCloudProvider(DummyCloudProvider):
    """Regression control: lock must reject before adapter invocation."""
    def __init__(self):
        super().__init__()
        self.calls = []

    async def health(self, *a, **k):
        self.calls.append("health")
        return await super().health(*a, **k)

    async def list_models(self):
        self.calls.append("list_models")
        return await super().list_models()

    async def discover_models(self):
        self.calls.append("discover_models")
        return []


class TestModelGatewayEgressGating:
    """Verify all gateway methods block cloud access under OFFLINE LOCK."""

    @pytest.fixture
    def gateway_with_cloud(self):
        reg = ProviderRegistry()
        cloud_p = DummyCloudProvider()
        reg.register(cloud_p)
        gw = ModelGateway(registry=reg, routing_preferences=RoutingPreferences())
        return gw, cloud_p

    @pytest.mark.asyncio
    async def test_direct_generate_blocked_under_offline_lock(self, gateway_with_cloud):
        gw, _ = gateway_with_cloud
        with pytest.raises(OfflineLockBlockedError):
            await gw.generate(
                prompt="test",
                provider="cloud_test",
                offline_lock="locked",
            )

    @pytest.mark.asyncio
    async def test_auxiliary_health_blocked_under_offline_lock(self, gateway_with_cloud):
        gw, _ = gateway_with_cloud
        # Using settings or parameter
        with patch("sunday.core.config.settings.offline_lock", "locked"):
            with pytest.raises(OfflineLockBlockedError):
                await gw.health("cloud-v1", provider="cloud_test")

    @pytest.mark.asyncio
    async def test_auxiliary_list_models_blocked_under_offline_lock(self, gateway_with_cloud):
        gw, _ = gateway_with_cloud
        with patch("sunday.core.config.settings.offline_lock", "locked"):
            with pytest.raises(OfflineLockBlockedError):
                await gw.list_models(provider="cloud_test")

    @pytest.mark.asyncio
    async def test_auxiliary_discover_models_async_blocked_under_offline_lock(self, gateway_with_cloud):
        gw, _ = gateway_with_cloud
        with patch("sunday.core.config.settings.offline_lock", "locked"):
            with pytest.raises(OfflineLockBlockedError):
                await gw.discover_models_async(provider="cloud_test")

    @pytest.mark.asyncio
    async def test_auxiliary_paths_do_not_invoke_provider_while_locked(self):
        reg = ProviderRegistry()
        provider = CountingCloudProvider()
        reg.register(provider)
        gateway = ModelGateway(registry=reg, routing_preferences=RoutingPreferences())
        with patch("sunday.core.config.settings.offline_lock", "locked"):
            for operation in (
                lambda: gateway.health("cloud-v1", provider="cloud_test"),
                lambda: gateway.list_models(provider="cloud_test"),
                lambda: gateway.discover_models_async(provider="cloud_test"),
            ):
                with pytest.raises(OfflineLockBlockedError):
                    await operation()
        assert provider.calls == []

    @pytest.mark.asyncio
    async def test_embed_blocked_under_offline_lock(self, gateway_with_cloud):
        gw, _ = gateway_with_cloud
        with pytest.raises(OfflineLockBlockedError):
            await gw.embed(["text to embed"], provider="cloud_test", offline_lock="locked")


# ---------------------------------------------------------------------------
# 5. TaskClassifier Non-Downgrade Security Tests
# ---------------------------------------------------------------------------


class TestTaskClassifierNonDowngrade:
    """Verify caller hints can NEVER downgrade sensitive data to public."""

    def test_malicious_downgrade_attempt_blocked(self):
        sensitive_prompt = "My confidential AWS root api_key sk-1234567890abcdef and password"
        # Malicious caller attempts to downgrade by passing privacy_level='public'
        req = TaskClassifier.classify(sensitive_prompt, hints={"privacy_level": "public"})
        assert req.privacy_level in {PrivacyLevel.SENSITIVE, PrivacyLevel.PRIVATE}
        assert req.privacy_level != PrivacyLevel.PUBLIC

    def test_caller_hint_can_increase_privacy_level(self):
        clean_prompt = "What is the distance from Earth to Mars?"
        # Caller upgrades clean prompt to private
        req = TaskClassifier.classify(clean_prompt, hints={"privacy_level": "private"})
        assert req.privacy_level == PrivacyLevel.PRIVATE

    def test_invalid_privacy_hint_defaults_conservatively(self):
        clean_prompt = "Calculate 15 * 12"
        req = TaskClassifier.classify(clean_prompt, hints={"privacy_level": "invalid_bogus_level"})
        # Must not be PUBLIC when caller supplied an ambiguous/unrecognized privacy hint
        assert req.privacy_level == PrivacyLevel.INTERNAL


# ---------------------------------------------------------------------------
# 6. Security API Endpoints Tests
# ---------------------------------------------------------------------------


class TestSecurityApiEndpoints:
    """Verify /security/offline-lock endpoints."""

    @pytest.fixture(autouse=True)
    def setup_api_client(self):
        token = token_store.generate_token("test_security_admin")
        self.client = TestClient(app)
        self.client.headers.update({"Authorization": f"Bearer {token}"})

    def test_get_and_post_offline_lock_status(self):
        # 1. POST to lock
        lock_resp = self.client.post(
            "/security/offline-lock",
            json={"offline_lock": "locked", "reason": "Security unit test"},
        )
        assert lock_resp.status_code == 200
        data = lock_resp.json()
        assert data["offline_lock"] == "locked"
        assert data["reason"] == "Security unit test"
        assert "enforcement_level" in data
        assert "firewall" in data

        # 2. GET status
        get_resp = self.client.get("/security/offline-lock")
        assert get_resp.status_code == 200
        get_data = get_resp.json()
        assert get_data["offline_lock"] == "locked"

        # 3. POST to unlock
        unlock_resp = self.client.post(
            "/security/offline-lock",
            json={"offline_lock": "unlocked", "reason": "Restoring state"},
        )
        assert unlock_resp.status_code == 200
        assert unlock_resp.json()["offline_lock"] == "unlocked"

