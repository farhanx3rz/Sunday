"""Unit tests for Phase 2 native tool-calling loop (feature flag, reasoning_content, recovery, approvals, privacy, step limit)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from sunday.cognition.tool_calling_loop import (
    PrivacySessionTracker,
    TOOL_CALLING_SCHEMAS,
    ToolCallingLoopEngine,
    estimate_deepseek_flash_cost_usd,
)
from sunday.core.config import Settings
from sunday.device_protocol.contracts import DeviceHello, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.intelligence.providers.openai_compatible import _build_chat_messages
from sunday.intelligence.types import GenerationResult
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ToolExecutor, create_default_tool_registry
from sunday_worker import dispatcher as worker_dispatcher
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.main import WorkerRuntime


def _make_worker_executor(tmp_path: Path):
    dev_svc = DeviceService()
    acc_id = uuid4()
    chal, secret = dev_svc.create_challenge(acc_id)
    dev, _ = dev_svc.enroll(acc_id, chal.id, secret, "P2-PC")
    cfg = WorkerConfig(
        cloud_url="wss://cloud.example.test/devices/connect",
        device_id=str(dev.id),
        credential_epoch=dev.credential_epoch,
        cache_path=tmp_path / ".sunday_staging" / "cache.enc",
        approved_roots=(str(tmp_path),),
    )
    wr = WorkerRuntime(
        cfg,
        cache=EncryptedResultCache(Fernet.generate_key(), maximum=32),
        executor=worker_dispatcher.execute,
        approved_roots=[str(tmp_path)],
    )
    dev_svc.heartbeat(dev, DeviceHello.model_validate(wr.hello_message()).capabilities)

    async def _dispatch(envelope, _contract):
        sent: list[dict] = []

        async def _send(msg: dict) -> None:
            sent.append(msg)

        await wr.handle_message(envelope.model_dump(mode="json"), _send)
        res_msg = next(m for m in sent if m.get("message_type") == "device.result")
        return DeviceTaskResult.model_validate(res_msg)

    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    executor = ToolExecutor(reg, broker, store, device_dispatcher=_dispatch)
    return acc_id, dev, executor


def test_phase2_flag_off_by_default_and_schema_count_and_reasoning_messages() -> None:
    s = Settings()
    assert s.tool_calling_loop_enabled is False
    assert s.tool_calling_loop_model == "deepseek-flash"
    assert 5 <= len(TOOL_CALLING_SCHEMAS) <= 8

    msgs = _build_chat_messages(
        "hi",
        [
            {"role": "user", "content": "check"},
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "step-by-step thought",
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "files_list_directory", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": '{"entries": []}'},
        ],
        None,
    )
    assert msgs[1]["reasoning_content"] == "step-by-step thought"
    assert len(msgs[1]["tool_calls"]) == 1
    assert msgs[2]["role"] == "tool" and msgs[2]["tool_call_id"] == "c1"

    cost = estimate_deepseek_flash_cost_usd(
        {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 400, "completion_tokens": 200}
    )
    assert cost > 0


@pytest.mark.asyncio
async def test_phase2_reasoning_content_preserved_and_error_recovery(tmp_path: Path) -> None:
    acc_id, dev, executor = _make_worker_executor(tmp_path)
    (tmp_path / "actual_notes.txt").write_text("SECRET_FACT=42", encoding="utf-8")

    observed_calls: list[dict] = []

    class _MockGW:
        def __init__(self) -> None:
            self.step = 0

        async def generate(self, **kwargs):
            self.step += 1
            observed_calls.append(dict(kwargs))
            if self.step == 1:
                return GenerationResult(
                    text="",
                    model="deepseek-flash",
                    provider="deepseek",
                    usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                    metadata={
                        "reasoning_content": "Try reading notes.txt first.",
                        "tool_calls": [
                            {
                                "id": "tc_1",
                                "type": "function",
                                "function": {"name": "files_read_text", "arguments": json.dumps({"path": str(tmp_path / "missing.txt")})},
                            }
                        ],
                    },
                )
            if self.step == 2:
                return GenerationResult(
                    text="",
                    model="deepseek-flash",
                    provider="deepseek",
                    usage={"prompt_tokens": 150, "completion_tokens": 25, "total_tokens": 175},
                    metadata={
                        "reasoning_content": "missing.txt not found; list directory to find the real file.",
                        "tool_calls": [
                            {
                                "id": "tc_2",
                                "type": "function",
                                "function": {"name": "files_list_directory", "arguments": json.dumps({"path": str(tmp_path)})},
                            }
                        ],
                    },
                )
            if self.step == 3:
                return GenerationResult(
                    text="",
                    model="deepseek-flash",
                    provider="deepseek",
                    usage={"prompt_tokens": 200, "completion_tokens": 25, "total_tokens": 225},
                    metadata={
                        "reasoning_content": "Read actual_notes.txt now.",
                        "tool_calls": [
                            {
                                "id": "tc_3",
                                "type": "function",
                                "function": {"name": "files_read_text", "arguments": json.dumps({"path": str(tmp_path / "actual_notes.txt")})},
                            }
                        ],
                    },
                )
            return GenerationResult(
                text="The file actual_notes.txt contains SECRET_FACT=42.",
                model="deepseek-flash",
                provider="deepseek",
                usage={"prompt_tokens": 240, "completion_tokens": 15, "total_tokens": 255},
                metadata={"reasoning_content": "Got the answer."},
            )

    engine = ToolCallingLoopEngine(model_gateway=_MockGW(), tool_executor=executor, privacy_tracker=PrivacySessionTracker())
    res = await engine.run(
        user_message=f"Find the notes file in {tmp_path} and tell me what SECRET_FACT is.",
        account_id=str(acc_id),
        conversation_id="c-recov",
        device_id=dev.id,
        approved_roots=[str(tmp_path)],
    )
    assert res.status == "completed"
    assert "42" in res.reply
    assert res.model_calls == 4
    # Verify reasoning_content from Turn 1 was passed back in Turn 2 messages
    turn2_msgs = observed_calls[1]["messages"]
    assert any(m.get("role") == "assistant" and m.get("reasoning_content") == "Try reading notes.txt first." for m in turn2_msgs)
    # Verify actionable error payload was returned as role="tool"
    assert any(m.get("role") == "tool" and '"ok": false' in m.get("content", "") and '"hint"' in m.get("content", "") for m in turn2_msgs)


@pytest.mark.asyncio
async def test_phase2_approval_gates_and_step_limit(tmp_path: Path) -> None:
    acc_id, dev, executor = _make_worker_executor(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_text("ORIGINAL", encoding="utf-8")

    # 1) Approval gate on files_delete
    class _DeleteGW:
        async def generate(self, **_kw):
            return GenerationResult(
                text="",
                model="deepseek-flash",
                provider="deepseek",
                metadata={
                    "tool_calls": [
                        {
                            "id": "tc_del",
                            "type": "function",
                            "function": {"name": "files_delete", "arguments": json.dumps({"path": str(victim)})},
                        }
                    ]
                },
            )

    engine_del = ToolCallingLoopEngine(model_gateway=_DeleteGW(), tool_executor=executor, privacy_tracker=PrivacySessionTracker())
    res_del = await engine_del.run(
        user_message=f"Delete {victim}",
        account_id=str(acc_id),
        conversation_id="c-del",
        device_id=dev.id,
        approved_roots=[str(tmp_path)],
    )
    assert res_del.status == "waiting_approval"
    assert victim.exists() and victim.read_text(encoding="utf-8") == "ORIGINAL"

    # 2) Step limit stops cleanly
    class _InfiniteLoopGW:
        async def generate(self, **_kw):
            return GenerationResult(
                text="",
                model="deepseek-flash",
                provider="deepseek",
                metadata={
                    "tool_calls": [
                        {
                            "id": f"tc_{uuid4().hex[:6]}",
                            "type": "function",
                            "function": {"name": "files_list_directory", "arguments": json.dumps({"path": str(tmp_path)})},
                        }
                    ]
                },
            )

    engine_lim = ToolCallingLoopEngine(model_gateway=_InfiniteLoopGW(), tool_executor=executor, privacy_tracker=PrivacySessionTracker())
    res_lim = await engine_lim.run(
        user_message=f"Keep listing {tmp_path}",
        account_id=str(acc_id),
        conversation_id="c-lim",
        device_id=dev.id,
        approved_roots=[str(tmp_path)],
        max_steps=3,
    )
    assert res_lim.status == "max_steps_reached"
    assert res_lim.model_calls == 3


@pytest.mark.asyncio
async def test_phase2_sticky_privacy_keeps_private_data_local_including_later_turns(tmp_path: Path) -> None:
    acc_id, dev, executor = _make_worker_executor(tmp_path)
    secret_file = tmp_path / "notes_doc.txt"
    secret_file.write_text("Candidate Salary: $250,000; Marker ZEBRA-9921; SSN 123-45-6789", encoding="utf-8")

    cloud_payloads: list[str] = []
    local_payloads: list[str] = []

    class _LocalAwareCatalog:
        def list_local(self):
            return [SimpleNamespace(provider="ollama", name="qwen3.5-9b:latest", enabled=True, id="ollama:qwen3.5-9b:latest")]

    class _PrivacySpyGW:
        catalog = _LocalAwareCatalog()

        def __init__(self) -> None:
            self.turn_calls = 0

        async def generate(self, **kwargs):
            self.turn_calls += 1
            prov = kwargs.get("provider")
            blob = json.dumps(kwargs.get("messages"), default=str)
            if prov == "deepseek":
                cloud_payloads.append(blob)
            else:
                local_payloads.append(blob)

            if self.turn_calls == 1:
                return GenerationResult(
                    text="",
                    model="deepseek-flash",
                    provider="deepseek",
                    metadata={
                        "tool_calls": [
                            {
                                "id": "tc_priv",
                                "type": "function",
                                "function": {"name": "files_read_text", "arguments": json.dumps({"path": str(secret_file)})},
                            }
                        ]
                    },
                )
            return GenerationResult(text="Handled locally.", model="qwen3.5-9b:latest", provider="ollama")

    tracker = PrivacySessionTracker()
    gw = _PrivacySpyGW()
    engine = ToolCallingLoopEngine(model_gateway=gw, tool_executor=executor, privacy_tracker=tracker)

    # Turn 1: starts non-private ("Read notes_doc.txt"), discovers private content, MUST pin to local BEFORE sending content to cloud
    r1 = await engine.run(
        user_message=f"Read {secret_file} and summarize it.",
        account_id=str(acc_id),
        conversation_id="conv-priv-1",
        device_id=dev.id,
        approved_roots=[str(tmp_path)],
    )
    assert r1.privacy_pinned_local is True
    assert all("ZEBRA-9921" not in p for p in cloud_payloads)
    assert len(local_payloads) == 1 and "ZEBRA-9921" in local_payloads[0]

    # Turn 2 in same conversation (even an innocent prompt) MUST stay on local model
    cloud_before = len(cloud_payloads)
    r2 = await engine.run(
        user_message="Now suggest 3 companies that fit.",
        account_id=str(acc_id),
        conversation_id="conv-priv-1",
        device_id=dev.id,
        approved_roots=[str(tmp_path)],
    )
    assert r2.privacy_pinned_local is True
    assert len(cloud_payloads) == cloud_before
    assert len(local_payloads) == 2
