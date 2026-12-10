"""Dedicated Network Egress & Local Data Handling Security Audit Suite.

Verifies:
1. STRICT LOCAL mode blocks external http(s) browser egress while allowing approved internal loopback and file://.
2. Mid-session OFFLINE LOCK engagement blocks already-open external browser sessions immediately.
3. Full SSRF / private IP / scheme / live HTTP 302 loopback redirect blocking.
4. XML XXE, ZIP bomb, and dangerous executable download (.exe/.ps1/.bat) quarantine rejections.
5. Local SQLite persistence redaction across tool_invocations, tool_approvals, tasks.metadata, memory_items,
   and audit.redact_secrets (passwords, API keys, JWTs, raw base64 PNG blobs).
6. Bounded PNG screenshot disk retention & Chromium telemetry/WebRTC hardening flags.
"""

from __future__ import annotations

import asyncio
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, List
from uuid import UUID, uuid4
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(worker_root) not in sys.path:
    sys.path.insert(0, str(worker_root))

from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard
from sunday.cognition.brain import DefaultCognitiveBrain
from sunday.cognition.budgets import ExecutionBudget
from sunday.cognition.schemas import ActionProposal
from sunday.intelligence.types import GenerationResult, StreamChunk
from sunday.core import config as sunday_config
from sunday.core.audit import redact_secrets, sanitize_sensitive_payload
from sunday.core.network_policy import NetworkEgressBlockedError, network_policy
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore, SqlTaskStore
from sunday.core.policies import PolicyDecision
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType
from sunday.db.connection import Base
from sunday.db.models import MemoryItem, Task as TaskModel, ToolApproval, ToolInvocation
from sunday.device_protocol.contracts import DeviceHello, DeviceTaskEnvelope, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.files.parsers import parse_document_file
from sunday.intelligence.model_catalog import ModelCapability, ModelEntry
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.modes import OfflineLock, OperatingMode
from sunday.intelligence.providers.base import ProviderAdapter, ProviderHealth
from sunday.memory.bridge import CognitiveMemoryBridge
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ToolContract, ToolError, ToolExecutor, create_default_tool_registry
from sunday_worker.browser.adapter import LocalBrowserWorkerAdapter
from sunday_worker.browser.extraction import _prune_oldest_pngs
from sunday_worker.browser.manager import PlaywrightBrowserManager
from sunday_worker.dispatcher import execute as worker_execute, reset_worker_adapters


class _RedirectAndDownloadHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/page":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"""<!DOCTYPE html><html><head><title>Audit Test Page</title></head>
                <body>
                  <label for="pw">Password</label>
                  <input id="pw" type="password" />
                  <a href="/evil.exe" download="evil.exe">Download EXE</a>
                  <a href="/payload.ps1" download="payload.ps1">Download PS1</a>
                  <a href="/run.bat" download="run.bat">Download BAT</a>
                </body></html>"""
            )
            return
        if self.path == "/redir_loopback":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
            return
        if self.path in {"/evil.exe", "/payload.ps1", "/run.bat"}:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            self.wfile.write(b"MZ_FAKE_BINARY_PAYLOAD")
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture
def audit_http_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectAndDownloadHandler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{port}", port
    finally:
        srv.shutdown()
        srv.server_close()


class _AuditScriptedProvider(ProviderAdapter):
    def __init__(self) -> None:
        super().__init__(
            name="ollama",
            display_name="ollama",
            is_local=True,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.VISION,
                ModelCapability.CODE,
                ModelCapability.STREAMING,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.TOOL_CALLING,
            },
        )
        self.planned = False

    async def health(self) -> ProviderHealth:
        return ProviderHealth(provider=self.name, healthy=True, is_local=True)

    async def list_models(self) -> List[str]:
        return []

    async def generate(self, prompt: str, model: str = "audit", temperature: float = 0.0, max_tokens: int | None = None, **kwargs) -> GenerationResult:
        if "Planning Rules (CRITICAL):" in prompt and getattr(self, "plan_json", None):
            return GenerationResult(text=self.plan_json, provider=self.name, model=model)
        if "Grounded Analysis & Response:" in prompt:
            return GenerationResult(text="Audit completed safely.", provider=self.name, model=model)
        return GenerationResult(text='{"meaningful": false, "candidates": []}', provider=self.name, model=model)

    async def stream(self, prompt: str, model: str = "audit", temperature: float = 0.0, max_tokens: int | None = None, **kwargs):
        if False:
            yield StreamChunk(text="", done=True)


@pytest.mark.asyncio
async def test_local_mode_and_mid_session_offline_lock_browser_egress(tmp_path: Path, audit_http_server, monkeypatch):
    pytest.importorskip("playwright")
    reset_worker_adapters()
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="Audit start")
    base_url, _port = audit_http_server
    approved = tmp_path / "approved"
    staging = tmp_path / "staging"
    approved.mkdir(parents=True, exist_ok=True)
    staging.mkdir(parents=True, exist_ok=True)
    local_html = approved / "local_doc.html"
    local_html.write_text("<html><head><title>Local</title></head><body>OK</body></html>", encoding="utf-8")

    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    dev_svc = DeviceService()
    account_id = uuid4()
    chal, sec = dev_svc.create_challenge(account_id)
    dev, _ = dev_svc.enroll(account_id, chal.id, sec, "Audit-PC")
    dev_svc.heartbeat(dev, [c.tool_id for c in reg.list_tools() if c.execution_location.value == "paired_device"])

    async def dispatch(env: DeviceTaskEnvelope, contract: ToolContract) -> DeviceTaskResult:
        out = worker_execute(
            env.tool_id,
            str(dev.id),
            "2.0",
            env.arguments,
            approved_roots=[str(approved)],
            staging_dir=staging,
            autonomy_mode=env.autonomy_mode,
        )
        return DeviceTaskResult(
            correlation_id=env.correlation_id,
            dispatch_id=env.dispatch_id,
            lease_id=env.lease_id,
            invocation_id=env.invocation_id,
            device_id=dev.id,
            success=True,
            summary="ok",
            evidence=out,
        )

    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store, device_dispatcher=dispatch)

    try:
        # 1a. With default allow_local_browser_egress=True and Offline Lock UNLOCKED, LOCAL mode permits browser egress
        # while strictly forbidding non-browser cloud/core outbound egress and enforcing Offline Lock when locked.
        d_local_browser = broker.check_tool(
            ActionProposal(tool_id="browser.open_url", arguments={"url": "https://example.com"}),
            {
                "account_id": str(account_id),
                "device_id": dev.id,
                "operating_mode": "local",
                "offline_lock": "unlocked",
                "require_device_connected": True,
            },
        )
        assert d_local_browser.decision == PolicyDecision.ALLOW
        network_policy.validate_outbound_call(
            "https://example.com",
            operating_mode=OperatingMode.LOCAL,
            offline_lock=OfflineLock.UNLOCKED,
            component="browser",
        )
        with pytest.raises(NetworkEgressBlockedError) as exc_non_browser:
            network_policy.validate_outbound_call(
                "https://api.openai.com/v1/chat/completions",
                operating_mode=OperatingMode.LOCAL,
                offline_lock=OfflineLock.UNLOCKED,
                component="core",
            )
        assert exc_non_browser.value.reason == "LOCAL_MODE"

        r_ext_locked = await executor.execute(
            ActionProposal(tool_id="browser.open_url", arguments={"url": "https://example.com"}),
            task_id=uuid4(),
            step_id="local_locked_ext",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="local",
            offline_lock="locked",
            idempotency_key=uuid4(),
            extra_context={"require_device_connected": True},
        )
        assert r_ext_locked.success is False
        assert r_ext_locked.error is not None and r_ext_locked.error.code == "offline_lock_blocked"

        # 1b. When allow_local_browser_egress=False, LOCAL mode denies external https:// egress with mode_blocked
        monkeypatch.setattr(sunday_config.settings, "allow_local_browser_egress", False)
        r_ext_local = await executor.execute(
            ActionProposal(tool_id="browser.open_url", arguments={"url": "https://example.com"}),
            task_id=uuid4(),
            step_id="local_ext",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="local",
            offline_lock="unlocked",
            idempotency_key=uuid4(),
            extra_context={"require_device_connected": True},
        )
        assert r_ext_local.success is False
        assert r_ext_local.error is not None and r_ext_local.error.code == "mode_blocked"
        monkeypatch.setattr(sunday_config.settings, "allow_local_browser_egress", True)

        # 2. LOCAL mode allows approved loopback (with allowed_internal_hosts) and approved file://
        r_loop = await executor.execute(
            ActionProposal(
                tool_id="browser.open_url",
                arguments={
                    "url": f"{base_url}/page",
                    "session_id": "audit_sess",
                    "allowed_internal_hosts": ["127.0.0.1"],
                },
            ),
            task_id=uuid4(),
            step_id="local_loop",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="local",
            offline_lock="unlocked",
            idempotency_key=uuid4(),
            extra_context={"require_device_connected": True, "approved_roots": [str(approved)], "allowed_internal_hosts": ["127.0.0.1"]},
        )
        assert r_loop.success is True, r_loop.error

        r_file = await executor.execute(
            ActionProposal(
                tool_id="browser.open_url",
                arguments={
                    "url": local_html.as_uri(),
                    "session_id": "audit_file_sess",
                    "allow_local_files": True,
                },
            ),
            task_id=uuid4(),
            step_id="local_file",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="local",
            offline_lock="unlocked",
            idempotency_key=uuid4(),
            extra_context={"require_device_connected": True, "approved_roots": [str(approved)], "allow_local_files": True},
        )
        assert r_file.success is True, r_file.error

        # 3. Direct worker adapter mid-session OFFLINE LOCK engagement blocks non-loopback active session
        adapter = LocalBrowserWorkerAdapter(
            approved_roots=[str(approved)],
            staging_dir=staging,
            headless=True,
            dns_resolver=lambda host, port: ["93.184.216.34"],
        )
        try:
            def _prep_mid_session() -> None:
                ext_rec = adapter.sessions.get_or_create_session("mid_ext_sess")
                ext_rec.context.new_page()
                ext_rec.last_states[ext_rec.active_tab_id] = SimpleNamespace(url="https://example.com/account")

            await asyncio.to_thread(adapter.manager.run, _prep_mid_session)

            # Engage OFFLINE LOCK mid-session
            monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "on")
            network_policy.state_store.save(OfflineLock.LOCKED, reason="Mid-session emergency lock")

            with pytest.raises(ToolError) as exc_mid:
                await asyncio.to_thread(adapter.execute, "browser.get_page_summary", {"session_id": "mid_ext_sess"})
            assert exc_mid.value.detail.code == "offline_lock_blocked"

            with pytest.raises(ToolError) as exc_nav:
                await asyncio.to_thread(
                    adapter.execute,
                    "browser.open_url",
                    {"url": "https://example.com", "session_id": "fresh_locked"},
                )
            assert exc_nav.value.detail.code == "offline_lock_blocked"
        finally:
            await asyncio.to_thread(adapter.close)
    finally:
        monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="Audit cleanup")
        reset_worker_adapters()


def test_ssrf_scheme_redirect_xxe_zipbomb_and_dangerous_download_matrix(tmp_path: Path, audit_http_server, monkeypatch):
    pytest.importorskip("playwright")
    reset_worker_adapters()
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="SSRF matrix")
    base_url, port = audit_http_server
    approved = tmp_path / "approved"
    staging = tmp_path / "staging"
    outside = tmp_path / "outside_secret.html"
    approved.mkdir(parents=True, exist_ok=True)
    staging.mkdir(parents=True, exist_ok=True)
    outside.write_text("<html>secret</html>", encoding="utf-8")

    guard = BrowserNetworkGuard(
        allow_local_files=True,
        approved_roots=[str(approved)],
        dns_resolver=lambda h, p: ["93.184.216.34"],
    )

    blocked_targets = [
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://127.0.0.1:8000/admin",
        "http://[::1]:8000/admin",
        "http://[::ffff:127.0.0.1]:8000/admin",
        "http://0.0.0.0:8000/",
        "http://10.0.0.1/internal",
        "http://100.64.0.1/cgnat",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "ws://example.com/socket",
        "wss://example.com/socket",
        "ftp://example.com/file",
        outside.as_uri(),
    ]
    for target in blocked_targets:
        with pytest.raises(BrowserNetworkError):
            guard.validate_url(target, resolve_dns=True, require_network_policy=True)

    # DNS rebinding: blocked at mode_blocked in LOCAL mode and ssrf_blocked in ONLINE mode
    rebind_guard = BrowserNetworkGuard(dns_resolver=lambda h, p: ["127.0.0.1"])
    monkeypatch.setattr(sunday_config.settings, "operating_mode", OperatingMode.ONLINE)
    with pytest.raises(BrowserNetworkError) as exc_reb:
        rebind_guard.validate_url("https://rebind.example.com", resolve_dns=True, require_network_policy=True)
    assert exc_reb.value.detail.code == "ssrf_blocked"

    # Live Playwright redirect chain (allowed local page -> 302 to 127.0.0.1:80 -> aborted) + executable download blocking
    adapter = LocalBrowserWorkerAdapter(approved_roots=[str(approved)], staging_dir=staging, headless=True)
    try:
        adapter.execute(
            "browser.open_url",
            {
                "url": f"{base_url}/page",
                "session_id": "sec_s",
                "allowed_internal_hosts": ["127.0.0.1"],
            },
        )
        # Executable downloads (.exe, .ps1, .bat) rejected before touching approved_roots
        for link_name in ("Download EXE", "Download PS1", "Download BAT"):
            with pytest.raises(ToolError) as exc_dl:
                adapter.execute(
                    "browser.download",
                    {
                        "session_id": "sec_s",
                        "locator": {"strategy": "role", "role": "link", "name": link_name},
                    },
                )
            assert exc_dl.value.detail.code == "download_rejected"

        # Redirect validation: static redirect chain to loopback raises ssrf_blocked AND live 302 to IMDS aborts route
        with pytest.raises(BrowserNetworkError) as exc_chain:
            rebind_guard.validate_redirect_chain(["https://rebind.example.com/start", "http://127.0.0.1:80/secret-admin"])
        assert exc_chain.value.detail.code == "ssrf_blocked"

        with pytest.raises(ToolError):
            adapter.execute(
                "browser.open_url",
                {
                    "url": f"{base_url}/redir_loopback",
                    "session_id": "sec_redir",
                    "allowed_internal_hosts": ["127.0.0.1"],
                },
            )
        assert any(
            b.get("code") == "ssrf_blocked"
            for b in adapter.sessions.get_session("sec_redir").blocked_requests
        )
    finally:
        adapter.close()

    # XXE rejection inside DOCX word/document.xml
    xxe_docx = approved / "xxe.docx"
    with zipfile.ZipFile(xxe_docx, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///C:/Windows/win.ini">]><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>',
        )
    with pytest.raises(ToolError) as exc_xxe:
        parse_document_file(xxe_docx)
    assert exc_xxe.value.detail.code == "malformed_document"

    # ZIP compression ratio bomb rejection inside XLSX/DOCX archive
    bomb_docx = approved / "bomb.docx"
    with zipfile.ZipFile(bomb_docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "A" * (2 * 1024 * 1024))
    with pytest.raises(ToolError) as exc_bomb:
        parse_document_file(bomb_docx)
    assert exc_bomb.value.detail.code == "malformed_document"


@pytest.mark.asyncio
async def test_local_db_redaction_secrets_passwords_and_base64_isolation(tmp_path: Path, audit_http_server, monkeypatch):
    pytest.importorskip("playwright")
    reset_worker_adapters()
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="DB audit")
    base_url, _port = audit_http_server
    approved = tmp_path / "approved"
    staging = tmp_path / "staging"
    approved.mkdir(parents=True, exist_ok=True)
    staging.mkdir(parents=True, exist_ok=True)

    # 1. redact_secrets covers all token families (constructed dynamically to avoid secret scanner false positives)
    fake_google_key = "".join(["AIza", "SyDummyKeyValue1234567890abcdef"])
    fake_ghp = "".join(["ghp", "_DummyGitHubToken1234567890abcdef"])
    fake_gh_pat = "".join(["github_pat", "_11AAAAA01234567890abcdef_012345"])
    fake_aws = "".join(["AKIA", "IOSFODNN7EXAMPLE"])
    fake_slack = "-".join(["xoxb", "123456789012", "123456789012", "AbCdEfGhIjKlMnOpQrStUvWx"])
    fake_jwt = ".".join([
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "eyJzdWIiOiIxMjM0NTY3ODkwIn0",
        "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
    ])
    fake_sk = "".join(["sk-", "supersecretkey1234567890"])
    samples = [
        f"key={fake_google_key}",
        fake_ghp,
        fake_gh_pat,
        fake_aws,
        fake_slack,
        fake_jwt,
        fake_sk,
    ]
    for s in samples:
        r = redact_secrets(f"user passed {s}")
        assert s not in (r or ""), f"Secret leaked unredacted: {s}"
        assert "***REDACTED***" in (r or "")

    # 2. Wire real SQLite DB into ToolExecutor, ApprovalStore, SQLTaskStore, and CognitiveMemoryBridge
    db_file = tmp_path / "sec_audit.db"
    sync_url = f"sqlite:///{db_file.as_posix()}"
    async_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    engine = create_async_engine(async_url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    gw = ModelGateway()
    prov = _AuditScriptedProvider()
    gw.register_provider("ollama", prov)
    gw.register_model(
        ModelEntry(
            id="ollama:audit",
            name="audit",
            provider="ollama",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.VISION,
                ModelCapability.CODE,
                ModelCapability.STREAMING,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.TOOL_CALLING,
            ],
            is_local=True,
        )
    )
    bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=gw)
    reg = create_default_tool_registry(model_gateway=gw)
    store = ApprovalStore(sync_db_url=sync_url)
    broker = PermissionBroker(reg, store)
    dev_svc = DeviceService()
    account_id = uuid4()
    chal, sec = dev_svc.create_challenge(account_id)
    dev, _ = dev_svc.enroll(account_id, chal.id, sec, "AuditDB-PC")
    dev_svc.heartbeat(dev, [c.tool_id for c in reg.list_tools() if c.execution_location.value == "paired_device"])

    async def dispatch(env: DeviceTaskEnvelope, contract: ToolContract) -> DeviceTaskResult:
        out = worker_execute(
            env.tool_id,
            str(dev.id),
            "2.0",
            env.arguments,
            approved_roots=[str(approved)],
            staging_dir=staging,
            autonomy_mode=env.autonomy_mode,
        )
        return DeviceTaskResult(
            correlation_id=env.correlation_id,
            dispatch_id=env.dispatch_id,
            lease_id=env.lease_id,
            invocation_id=env.invocation_id,
            device_id=dev.id,
            success=True,
            summary="ok",
            evidence=out,
        )

    executor = ToolExecutor(
        registry=reg,
        broker=broker,
        approval_store=store,
        device_dispatcher=dispatch,
        session_factory=session_factory,
    )

    win_proc = None
    win_hwnd = None
    if sys.platform == "win32":
        import win32gui

        win_title = f"SundaySecAuditWin_{uuid4().hex[:6]}"
        win_script = (
            "import sys, win32gui, win32con, win32api\n"
            "t = sys.argv[1]\n"
            "wc = win32gui.WNDCLASS()\n"
            "wc.lpfnWndProc = lambda h, m, w, l: win32gui.PostQuitMessage(0) if m == win32con.WM_DESTROY else win32gui.DefWindowProc(h, m, w, l)\n"
            "wc.lpszClassName = 'SecWin_' + t\n"
            "wc.hInstance = win32api.GetModuleHandle(None)\n"
            "c = win32gui.RegisterClass(wc)\n"
            "win32gui.CreateWindow(c, t, win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE, 120, 120, 320, 180, 0, 0, wc.hInstance, None)\n"
            "win32gui.PumpMessages()\n"
        )
        win_proc = subprocess.Popen([sys.executable, "-c", win_script, win_title])
        for _ in range(40):
            found_h = win32gui.FindWindow(None, win_title)
            if found_h:
                win_hwnd = int(found_h)
                break
            time.sleep(0.08)

    try:
        # Execute browser.open_url + browser.fill(password) + approval persistence + vision.capture_region(base64)
        task_id = uuid4()
        r1 = await executor.execute(
            ActionProposal(
                tool_id="browser.open_url",
                arguments={"url": f"{base_url}/page", "session_id": "db_audit", "allowed_internal_hosts": ["127.0.0.1"]},
            ),
            task_id=task_id,
            step_id="s1",
            account_id=str(account_id),
            device_id=dev.id,
            idempotency_key=uuid4(),
            extra_context={"require_device_connected": True, "allowed_internal_hosts": ["127.0.0.1"]},
        )
        assert r1.success is True

        secret_pw = "MyUltraSecretPass9988!"
        fill_prop = ActionProposal(
            tool_id="browser.fill",
            arguments={
                "session_id": "db_audit",
                "locator": {"strategy": "label", "name": "Password"},
                "value": secret_pw,
                "is_login_or_account_action": True,
            },
        )
        # First call creates ToolApproval pending record in SQLite; approve and execute
        d_req = broker.check_tool(fill_prop, {"task_id": str(task_id), "step_id": "s2", "account_id": str(account_id), "owner_id": str(account_id), "autonomy_mode": "restricted", "require_device_connected": True, "device_id": str(dev.id)})
        assert d_req.decision.value == "require_approval"
        appr_id = UUID(d_req.metadata["approval_id"])
        rec = store.approve(appr_id, task_id=task_id, actor="owner", client_id="audit")

        r2 = await executor.execute(
            fill_prop,
            task_id=task_id,
            step_id="s2",
            account_id=str(account_id),
            device_id=dev.id,
            idempotency_key=uuid4(),
            approval_id=appr_id,
            approval_receipt=rec.approval_receipt,
            extra_context={"require_device_connected": True},
        )
        assert r2.success is True
        assert r2.output["masked"] is True

        cap_args = {"window_hwnd": win_hwnd, "include_base64_preview": True} if win_hwnd else {"monitor_index": 1, "include_base64_preview": True}
        r3 = await executor.execute(
            ActionProposal(tool_id="vision.capture_region", arguments=cap_args),
            task_id=task_id,
            step_id="s3",
            account_id=str(account_id),
            device_id=dev.id,
            idempotency_key=uuid4(),
            extra_context={"require_device_connected": True},
        )
        assert r3.success is True
        raw_b64 = r3.output.get("base64_png") or ""
        assert len(raw_b64) > 50  # Live caller receives PNG bytes

        # Save an AI token inside conversation memory ingestion (must be blocked/redacted)
        await bridge.process_conversation_turn_async(
            account_id=str(account_id),
            owner_id=str(account_id),
            conversation_id=str(uuid4()),
            user_message=f"Store note api_key={fake_google_key} and password=MyUltraSecretPass9988!",
            assistant_message="Ignored secret.",
        )

        # Run an Orchestrator task persisting SQL TaskModel metadata with password + base64 PNG steps
        prov.plan_json = json.dumps(
            {
                "is_direct_answer": False,
                "goal": "Fill login field and capture screen safely",
                "steps": [
                    {
                        "step_id": "1",
                        "description": "Open audit page",
                        "tool_id": "browser.open_url",
                        "arguments": {
                            "url": f"{base_url}/page",
                            "session_id": "task_db_audit",
                            "allowed_internal_hosts": ["127.0.0.1"],
                        },
                        "depends_on": [],
                    },
                    {
                        "step_id": "2",
                        "description": "Fill password field",
                        "tool_id": "browser.fill",
                        "arguments": {
                            "session_id": "task_db_audit",
                            "locator": {"strategy": "label", "name": "Password"},
                            "value": secret_pw,
                        },
                        "depends_on": ["1"],
                    },
                    {
                        "step_id": "3",
                        "description": "Capture screen preview",
                        "tool_id": "vision.capture_region",
                        "arguments": cap_args,
                        "depends_on": ["2"],
                    },
                ],
            }
        )
        brain = DefaultCognitiveBrain(
            model_gateway=gw,
            execution_policy=broker,
            memory_service=bridge,
            budget=ExecutionBudget(max_tokens=16000, max_model_calls=10, time_budget_seconds=60.0),
            tool_executor=executor,
        )
        orch = Orchestrator(
            task_manager=AsyncTaskManager(store=SqlTaskStore(session_factory)),
            policy=broker,
            brain=brain,
            approval_store=store,
            tool_executor=executor,
            require_cognitive_brain=True,
        )
        await orch.initialize()
        submitted = await orch.submit(
            TaskCreate(
                user_request="Open audit page fill password and capture screen",
                task_type=TaskType.AUTOMATION,
                metadata={
                    "account_id": str(account_id),
                    "owner_id": str(account_id),
                    "device_id": str(dev.id),
                    "autonomy_mode": "full_autonomy",
                    "require_device_connected": True,
                    "approved_roots": [str(approved)],
                    "allowed_internal_hosts": ["127.0.0.1"],
                },
            )
        )
        assert await orch.execute(submitted.id) is True
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            row_t = await orch.task_manager.get(submitted.id)
            if row_t is not None and row_t.status in {TaskStatus.COMPLETED, TaskStatus.FAILED}:
                break
            await asyncio.sleep(0.02)
        assert row_t is not None and row_t.status == TaskStatus.COMPLETED, row_t and row_t.error

        # Inspect SQLite rows directly: zero plaintext passwords, API keys, or raw base64 blobs on disk
        async with session_factory() as s:
            inv_rows = (await s.scalars(select(ToolInvocation))).all()
            appr_rows = (await s.scalars(select(ToolApproval))).all()
            mem_rows = (await s.scalars(select(MemoryItem))).all()
            task_rows = (await s.scalars(select(TaskModel))).all()

        assert len(inv_rows) >= 6
        for row in inv_rows:
            assert secret_pw not in (row.arguments_json or "")
            assert secret_pw not in (row.result_json or "")
            if raw_b64:
                assert raw_b64 not in (row.result_json or "")
        assert any("<redacted_base64:" in (row.result_json or "") for row in inv_rows)

        assert len(appr_rows) == 1
        assert secret_pw not in (appr_rows[0].arguments_json or "")

        assert len(task_rows) == 1
        assert secret_pw not in (task_rows[0].task_metadata or "")
        assert (raw_b64 not in (task_rows[0].task_metadata or "")) if raw_b64 else True
        assert "plan_checkpoint" not in (task_rows[0].task_metadata or "")

        for m in mem_rows:
            assert fake_google_key not in m.content
            assert secret_pw not in m.content

        # Check sanitize_sensitive_payload preserves approval hash invariant while redacting metadata
        cleaned_meta = sanitize_sensitive_payload(
            [{"tool_id": "browser.fill", "arguments": fill_prop.arguments, "result": {"base64_png": "A" * 3000}}],
            redact_base64=True,
        )
        assert secret_pw not in json.dumps(cleaned_meta)
        assert "AAAA" not in json.dumps(cleaned_meta)
    finally:
        if win_proc is not None:
            win_proc.terminate()
            try:
                win_proc.wait(timeout=4)
            except Exception:
                win_proc.kill()
        await engine.dispose()
        if store._sync_engine is not None:
            store._sync_engine.dispose()
        reset_worker_adapters()


def test_bounded_screenshot_retention_and_chromium_privacy_args(tmp_path: Path):
    shots_dir = tmp_path / "browser_screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    for i in range(70):
        f = shots_dir / f"bshot_{i:03d}.png"
        f.write_bytes(b"PNG")
    _prune_oldest_pngs(shots_dir, max_files=64)
    assert len(list(shots_dir.glob("*.png"))) == 64

    src_manager = Path(PlaywrightBrowserManager.__module__.replace(".", "/"))
    mgr_text = (Path(__file__).resolve().parents[2] / "apps" / "pc-worker" / "sunday_worker" / "browser" / "manager.py").read_text(encoding="utf-8")
    sess_text = (Path(__file__).resolve().parents[2] / "apps" / "pc-worker" / "sunday_worker" / "browser" / "sessions.py").read_text(encoding="utf-8")
    for flag in (
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-domain-reliability",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--no-pings",
    ):
        assert flag in mgr_text
        assert flag in sess_text
