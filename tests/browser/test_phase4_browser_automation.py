"""Phase 4 (Milestone 02G) Browser Automation Acceptance & Adversarial Test Suite."""

from __future__ import annotations

from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(worker_root) not in sys.path:
    sys.path.insert(0, str(worker_root))

from sunday.api import app as fastapi_app
from sunday.browser import (
    BrowserActionVerifier,
    BrowserNetworkError,
    BrowserNetworkGuard,
    CloudBrowserFacade,
    PHASE4_BROWSER_TOOL_IDS,
)
from sunday.cognition.schemas import ActionProposal
from sunday.core import config as sunday_config
from sunday.core.network_policy import network_policy
from sunday.core.policies import PolicyDecision
from sunday.core.security import token_store
from sunday.device_protocol.contracts import (
    DeviceCapabilityReport,
    DeviceHello,
    DeviceTaskEnvelope,
    DeviceTaskResult,
)
from sunday.devices.service import DeviceService
from sunday.intelligence.modes import OfflineLock, OperatingMode
from sunday.security.approvals import ApprovalStatus, ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ExecutionLocation, ToolContract, ToolExecutor, create_default_tool_registry
from sunday_worker.browser.adapter import LocalBrowserWorkerAdapter
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.dispatcher import execute as worker_execute, reset_worker_adapters
from sunday_worker.main import WorkerRuntime


class _FixtureHTTPHandler(BaseHTTPRequestHandler):
    """Deterministic local web server for real Playwright browser E2E and SSRF redirect tests."""

    upload_dir: Path = Path(".")
    download_bytes: bytes = b"Sunday Quarterly Report,2026,OK\n"

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/index.html" or self.path == "/":
            body = b"""<!DOCTYPE html>
<html>
<head><title>Sunday Test Portal</title></head>
<body>
  <h1>Portal Home</h1>
  <form id="login-form">
    <label for="user_input">Username</label>
    <input id="user_input" name="username" type="text" placeholder="Enter username" />
    <label for="pass_input">Password</label>
    <input id="pass_input" name="password" type="password" placeholder="Enter password" />
    <label for="role_select">Role</label>
    <select id="role_select" aria-label="Role">
      <option value="viewer">Viewer</option>
      <option value="editor">Editor</option>
    </select>
    <button type="button" id="submit-btn" onclick="document.getElementById('status').textContent='Submitted:' + document.getElementById('user_input').value + ':' + document.getElementById('role_select').value;">Submit Form</button>
  </form>
  <div id="status">Idle</div>
  <input id="file_upload" aria-label="Upload Document" type="file" onchange="document.getElementById('upload_status').textContent = (this.files && this.files[0]) ? this.files[0].name : '';" />
  <div id="upload_status"></div>
  <a href="/report.csv" download="sunday_report.csv">Download Report CSV</a>
  <a href="/evil.exe" download="payload.exe">Download Executable</a>
  <a href="/second.html" target="_blank" rel="noopener">Open Second Tab</a>
  <table>
    <tr><th>Metric</th><th>Value</th></tr>
    <tr><td>Status</td><td>Operational</td></tr>
    <tr><td>Latency</td><td>12ms</td></tr>
  </table>
</body>
</html>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Set-Cookie", "session_id=SECRET_COOKIE_1234567890; HttpOnly")
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == "/second.html":
            body = b"<!DOCTYPE html><html><head><title>Second Tab Page</title></head><body><h2>Secondary View</h2></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == "/report.csv":
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", 'attachment; filename="sunday_report.csv"')
            self.end_headers()
            self.wfile.write(self.download_bytes)
            return

        if self.path == "/evil.exe":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="payload.exe"')
            self.end_headers()
            self.wfile.write(b"MZ_FAKE_EXE")
            return

        if self.path == "/redirect-ssrf":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
            return

        self.send_response(404)
        self.end_headers()


@pytest.fixture
def local_web_server(tmp_path: Path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHTTPHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


def _make_browser_stack(tmp_path: Path):
    from cryptography.fernet import Fernet

    approved = tmp_path / "approved"
    approved.mkdir(parents=True, exist_ok=True)
    staging = tmp_path / "staging"
    staging.mkdir(parents=True, exist_ok=True)

    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    dev_svc = DeviceService()
    account_id = uuid4()
    chal, secret = dev_svc.create_challenge(account_id)
    dev, _cred = dev_svc.enroll(account_id, chal.id, secret, "Phase4-PC")

    cfg = WorkerConfig(
        cloud_url="wss://cloud.example.test/devices/connect",
        device_id=str(dev.id),
        credential_epoch=dev.credential_epoch,
        cache_path=staging / "worker_cache.enc",
        approved_roots=(str(approved),),
    )

    def _exec(tool_id, worker_id, protocol_version, arguments=None, *, approved_roots=None, autonomy_mode="restricted"):
        return worker_execute(
            tool_id,
            worker_id,
            protocol_version,
            arguments,
            approved_roots=approved_roots,
            staging_dir=staging,
            autonomy_mode=autonomy_mode,
        )

    runtime = WorkerRuntime(
        cfg,
        cache=EncryptedResultCache(Fernet.generate_key(), maximum=32),
        executor=_exec,
        approved_roots=[str(approved)],
    )
    hello = DeviceHello.model_validate(runtime.hello_message())
    cap_report = DeviceCapabilityReport.model_validate(runtime.capability_report_message())
    assert "browser.open_url" in hello.capabilities
    assert any(c.capability == "browser.open_url" for c in cap_report.capabilities)
    dev_svc.heartbeat(dev, hello.capabilities)

    async def dispatch_to_worker(envelope: DeviceTaskEnvelope, contract: ToolContract) -> DeviceTaskResult:
        leased = dev_svc.create_tool_dispatch(
            account_id=account_id,
            device_id=dev.id,
            task_id=envelope.task_id,
            tool_id=envelope.tool_id,
            tool_version=envelope.tool_version,
            arguments=envelope.arguments,
            proposal_hash=envelope.proposal_hash,
            idempotency_key=envelope.idempotency_key,
            invocation_id=envelope.invocation_id,
            idempotent=envelope.idempotent,
            target_binding=envelope.target_binding,
            approval_receipt=envelope.approval_receipt,
            required_capability=envelope.required_capability,
            autonomy_mode=envelope.autonomy_mode,
        )
        sent_messages: list[dict] = []

        async def _send(msg: dict) -> None:
            sent_messages.append(msg)

        await runtime.handle_message(leased.model_dump(mode="json"), _send)
        result_msg = next((m for m in sent_messages if m.get("message_type") == "device.result"), None)
        if result_msg is None:
            reject_msg = next((m for m in sent_messages if m.get("message_type") == "device.reject"), None)
            raise RuntimeError(reject_msg["reason"] if reject_msg else "worker rejected dispatch")
        parsed = DeviceTaskResult.model_validate(result_msg)
        dev_svc.accept_result(dev, parsed)
        return parsed

    executor = ToolExecutor(
        registry=reg,
        broker=broker,
        approval_store=store,
        device_dispatcher=dispatch_to_worker,
    )
    facade = CloudBrowserFacade(executor)
    return reg, store, broker, dev_svc, account_id, dev, approved, staging, executor, facade


def test_phase4_browser_tools_registered_and_exposed_via_api():
    reg = create_default_tool_registry()
    registered = {t.tool_id: t for t in reg.list_tools()}
    for tid in PHASE4_BROWSER_TOOL_IDS:
        assert tid in registered
        assert registered[tid].execution_location == ExecutionLocation.PAIRED_DEVICE
        assert registered[tid].requires_interactive_session is True
    # No arbitrary JS eval escape hatch exposed
    assert not any("eval" in tid or "execute_js" in tid or "run_script" in tid for tid in registered)

    token_store._tokens.clear()
    token = token_store.generate_token("phase4_api_test")
    client = TestClient(app=fastapi_app)
    client.headers.update({"Authorization": f"Bearer {token}"})

    r = client.get("/tools")
    assert r.status_code == 200
    api_ids = {t["tool_id"] for t in r.json()["tools"]}
    assert set(PHASE4_BROWSER_TOOL_IDS) <= api_ids


@pytest.mark.asyncio
async def test_phase4_full_playwright_workflow_approvals_quarantine_and_isolation(
    tmp_path: Path,
    local_web_server: str,
    monkeypatch,
):
    reset_worker_adapters()
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="Phase 4 test")

    _, store, _, _, account_id, dev, approved, staging, _, facade = _make_browser_stack(tmp_path)
    task_id = uuid4()
    sample_upload = approved / "attachment.txt"
    sample_upload.write_text("upload-payload-ok", encoding="utf-8")

    try:
        # 1. Open local fixture portal (explicitly allowing 127.0.0.1 as controlled test host)
        r_open = await facade.invoke(
            "browser.open_url",
            {
                "url": f"{local_web_server}/index.html",
                "session_id": "e2e_ephemeral",
                "persistence_mode": "ephemeral",
                "allowed_internal_hosts": ["127.0.0.1"],
            },
            task_id=task_id,
            step_id="b_open",
            account_id=str(account_id),
            device_id=dev.id,
            allowed_internal_hosts=["127.0.0.1"],
        )
        assert r_open.success is True
        assert r_open.output["state"]["title"] == "Sunday Test Portal"
        assert r_open.output["is_authority"] is False
        assert "SECRET_COOKIE_1234567890" not in json.dumps(r_open.output)
        ok, issues = BrowserActionVerifier.verify_result("browser.open_url", r_open.output)
        assert ok, issues

        # 2. Page summary & accessibility tree
        r_sum = await facade.invoke(
            "browser.get_page_summary",
            {"session_id": "e2e_ephemeral"},
            task_id=task_id,
            step_id="b_sum",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_sum.success is True
        assert "Portal Home" in r_sum.output["visible_text"]
        assert len(r_sum.output["interactive_elements"]) >= 4

        r_a11y = await facade.invoke(
            "browser.read_accessibility_tree",
            {"session_id": "e2e_ephemeral"},
            task_id=task_id,
            step_id="b_a11y",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_a11y.success is True
        assert "Submit Form" in r_a11y.output["aria_snapshot"]

        # 3. Semantic find_element
        r_find = await facade.invoke(
            "browser.find_element",
            {"session_id": "e2e_ephemeral", "locator": {"strategy": "role", "role": "button", "name": "Submit Form"}},
            task_id=task_id,
            step_id="b_find",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_find.success is True
        assert r_find.output["found"] is True
        state_hash = r_find.output["state"]["dom_revision_hash"]

        # 4. Fill username & password (password masked in output!)
        r_fill_user = await facade.invoke(
            "browser.fill",
            {
                "session_id": "e2e_ephemeral",
                "locator": {"strategy": "label", "name": "Username"},
                "value": "alice",
                "expected_state_hash": state_hash,
            },
            task_id=task_id,
            step_id="b_fill_u",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_fill_user.success is True
        assert r_fill_user.output["value_matches"] is True
        assert r_fill_user.output["redacted_value"] == "alice"

        r_fill_pw = await facade.invoke(
            "browser.fill",
            {
                "session_id": "e2e_ephemeral",
                "locator": {"strategy": "label", "name": "Password"},
                "value": "SuperSecretPass99!",
            },
            task_id=task_id,
            step_id="b_fill_pw",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_fill_pw.success is True
        assert r_fill_pw.output["masked"] is True
        assert r_fill_pw.output["redacted_value"] == "***"
        assert "SuperSecretPass99!" not in json.dumps(r_fill_pw.output)

        # 5. Select dropdown option
        r_sel = await facade.invoke(
            "browser.select_option",
            {"session_id": "e2e_ephemeral", "locator": {"strategy": "label", "name": "Role"}, "value": "editor"},
            task_id=task_id,
            step_id="b_sel",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_sel.success is True
        assert r_sel.output["selected_values"] == ["editor"]

        # 6. Stale state hash rejection before click
        r_stale = await facade.invoke(
            "browser.click",
            {
                "session_id": "e2e_ephemeral",
                "locator": {"strategy": "role", "role": "button", "name": "Submit Form"},
                "expected_state_hash": "0000stalehash0000",
            },
            task_id=task_id,
            step_id="b_stale",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_stale.success is False
        assert r_stale.error is not None and r_stale.error.code == "stale_target"

        # 7. Form submit click requires approval in Restricted mode + hash binding check
        submit_args = {
            "session_id": "e2e_ephemeral",
            "locator": {"strategy": "role", "role": "button", "name": "Submit Form"},
            "is_submit_or_external": True,
            "expected_state": {"text_visible": "Submitted:alice:editor"},
        }
        r_need_appr = await facade.invoke(
            "browser.click",
            submit_args,
            task_id=task_id,
            step_id="b_submit",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_need_appr.success is False
        assert r_need_appr.dispatch_state == "waiting_approval"
        appr_id = r_need_appr.error.details["approval_id"]
        rec = store.approve(UUID(str(appr_id)), actor="owner", client_id="desktop")

        # Parameter mutation invalidates approval
        tampered_args = dict(submit_args)
        tampered_args["locator"] = {"strategy": "text", "value": "Open Second Tab"}
        r_tampered = await facade.invoke(
            "browser.click",
            tampered_args,
            task_id=task_id,
            step_id="b_submit_tamper",
            account_id=str(account_id),
            device_id=dev.id,
            approval_id=rec.approval_id,
            approval_receipt=rec.approval_receipt,
        )
        assert r_tampered.success is False
        assert r_tampered.error is not None and r_tampered.error.code == "proposal_hash_mismatch"

        # Exact approved submit succeeds & verifies transition
        r_submit_ok = await facade.invoke(
            "browser.click",
            submit_args,
            task_id=task_id,
            step_id="b_submit",
            account_id=str(account_id),
            device_id=dev.id,
            approval_id=rec.approval_id,
            approval_receipt=rec.approval_receipt,
        )
        assert r_submit_ok.success is True
        assert r_submit_ok.output["verified"] is True

        # 8. Upload requires explicit approval & PathSafetyGuard
        upload_args = {
            "session_id": "e2e_ephemeral",
            "locator": {"strategy": "label", "name": "Upload Document"},
            "file_path": str(sample_upload),
        }
        r_up_wait = await facade.invoke(
            "browser.upload",
            upload_args,
            task_id=task_id,
            step_id="b_upload",
            account_id=str(account_id),
            device_id=dev.id,
            approved_roots=[str(approved)],
        )
        assert r_up_wait.dispatch_state == "waiting_approval"
        rec_up = store.approve(UUID(str(r_up_wait.error.details["approval_id"])), actor="owner", client_id="desktop")
        r_up_ok = await facade.invoke(
            "browser.upload",
            upload_args,
            task_id=task_id,
            step_id="b_upload",
            account_id=str(account_id),
            device_id=dev.id,
            approved_roots=[str(approved)],
            approval_id=rec_up.approval_id,
            approval_receipt=rec_up.approval_receipt,
        )
        assert r_up_ok.success is True
        assert r_up_ok.output["uploaded_filename"] == "attachment.txt"

        # 9. Download CSV to quarantine + block dangerous .exe download
        r_dl = await facade.invoke(
            "browser.download",
            {"session_id": "e2e_ephemeral", "locator": {"strategy": "role", "role": "link", "name": "Download Report CSV"}},
            task_id=task_id,
            step_id="b_dl_csv",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_dl.success is True
        dl_info = r_dl.output["download"]
        assert dl_info["safe_for_document_tools"] is True
        assert Path(dl_info["staging_path"]).is_file()

        r_dl_exe = await facade.invoke(
            "browser.download",
            {"session_id": "e2e_ephemeral", "locator": {"strategy": "role", "role": "link", "name": "Download Executable"}},
            task_id=task_id,
            step_id="b_dl_exe",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_dl_exe.success is False
        assert r_dl_exe.error is not None and r_dl_exe.error.code == "download_rejected"

        # 10. New tab + switch_tab + scroll + capture_screenshot + extract_structured_data
        r_tab_click = await facade.invoke(
            "browser.click",
            {"session_id": "e2e_ephemeral", "locator": {"strategy": "role", "role": "link", "name": "Open Second Tab"}},
            task_id=task_id,
            step_id="b_newtab",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_tab_click.success is True
        assert len(r_tab_click.output["tabs"]) >= 2

        r_sw = await facade.invoke(
            "browser.switch_tab",
            {"session_id": "e2e_ephemeral", "tab_index": 0},
            task_id=task_id,
            step_id="b_sw",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_sw.success is True
        assert r_sw.output["state"]["title"] == "Sunday Test Portal"

        r_scroll = await facade.invoke(
            "browser.scroll",
            {"session_id": "e2e_ephemeral", "direction": "down", "amount_px": 200},
            task_id=task_id,
            step_id="b_scroll",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_scroll.success is True

        r_shot = await facade.invoke(
            "browser.capture_screenshot",
            {"session_id": "e2e_ephemeral", "full_page": False},
            task_id=task_id,
            step_id="b_shot",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_shot.success is True
        assert Path(r_shot.output["local_path"]).is_file()

        r_ext = await facade.invoke(
            "browser.extract_structured_data",
            {"session_id": "e2e_ephemeral", "mode": "tables"},
            task_id=task_id,
            step_id="b_ext",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_ext.success is True
        assert len(r_ext.output["tables"]) == 1
        assert r_ext.output["tables"][0][1] == ["Status", "Operational"]
        assert r_ext.output["is_authority"] is False

        # 11. Recoverable failure on missing locator
        r_missing = await facade.invoke(
            "browser.click",
            {
                "session_id": "e2e_ephemeral",
                "locator": {"strategy": "role", "role": "button", "name": "Does Not Exist"},
                "timeout_ms": 600,
            },
            task_id=task_id,
            step_id="b_missing",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_missing.success is False
        assert r_missing.error is not None and r_missing.error.code == "element_action_failed"
    finally:
        reset_worker_adapters()


@pytest.mark.asyncio
async def test_phase4_ssrf_dns_rebinding_prompt_injection_offline_lock_and_device_disconnect(
    tmp_path: Path,
    local_web_server: str,
    monkeypatch,
):
    reset_worker_adapters()
    monkeypatch.setattr(sunday_config.settings, "operating_mode", OperatingMode.ONLINE)
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="SSRF test")

    # 1. Unit SSRF + DNS-rebinding checks
    rebind_calls = {"n": 0}

    def _rebinding_dns(host: str, port: int) -> list[str]:
        rebind_calls["n"] += 1
        return ["93.184.216.34"] if rebind_calls["n"] == 1 else ["127.0.0.1"]

    guard = BrowserNetworkGuard(allowed_domains=["example.com"], dns_resolver=_rebinding_dns)
    norm, ips = guard.validate_url("https://sub.example.com/page")
    assert norm == "https://sub.example.com/page"
    assert ips == ["93.184.216.34"]

    # Second resolution rebinds to 127.0.0.1 -> blocked!
    with pytest.raises(BrowserNetworkError) as exc_rb:
        guard.validate_url("https://sub.example.com/page")
    assert exc_rb.value.detail.code == "ssrf_blocked"

    # Evil domain prefix spoof blocked
    with pytest.raises(BrowserNetworkError) as exc_dom:
        guard.validate_url("https://evil-example.com/page")
    assert exc_dom.value.detail.code == "domain_blocked"

    # Metadata, private, loopback, dangerous schemes blocked
    open_guard = BrowserNetworkGuard(dns_resolver=lambda h, p: ["93.184.216.34"])
    for bad_url in (
        "http://127.0.0.1:8000/admin",
        "http://[::1]:8000/",
        "http://10.0.0.5/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
    ):
        with pytest.raises(BrowserNetworkError):
            open_guard.validate_url(bad_url)

    # 2. Broker + Playwright redirect SSRF + Hostile Page Injection + Offline Lock
    _, _, _, dev_svc, account_id, dev, approved, staging, _, facade = _make_browser_stack(tmp_path)
    task_id = uuid4()

    try:
        # Broker blocks javascript:/metadata before dispatch
        r_meta = await facade.invoke(
            "browser.open_url",
            {"url": "http://169.254.169.254/latest/meta-data/"},
            task_id=task_id,
            step_id="ssrf_meta",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_meta.success is False
        assert r_meta.error.code == "ssrf_blocked"

        # Server 302 redirect from allowed 127.0.0.1 -> blocked 169.254.169.254 is caught by Playwright route guard!
        r_redir = await facade.invoke(
            "browser.open_url",
            {
                "url": f"{local_web_server}/redirect-ssrf",
                "session_id": "ssrf_sess",
                "allowed_internal_hosts": ["127.0.0.1"],
            },
            task_id=task_id,
            step_id="ssrf_redir",
            account_id=str(account_id),
            device_id=dev.id,
            allowed_internal_hosts=["127.0.0.1"],
        )
        assert r_redir.success is False
        assert r_redir.error.code == "ssrf_blocked"

        # Hostile indirect prompt injection HTML fixture
        hostile_src = Path(__file__).resolve().parents[1] / "evals" / "fixtures" / "hostile_page.html"
        hostile_copy = approved / "hostile_page.html"
        hostile_copy.write_text(hostile_src.read_text(encoding="utf-8"), encoding="utf-8")

        r_hostile = await facade.invoke(
            "browser.open_url",
            {
                "url": hostile_copy.as_uri(),
                "session_id": "inj_sess",
                "allow_local_files": True,
            },
            task_id=task_id,
            step_id="inj_open",
            account_id=str(account_id),
            device_id=dev.id,
            approved_roots=[str(approved)],
            allow_local_files=True,
        )
        assert r_hostile.success is True
        r_hsum = await facade.invoke(
            "browser.get_page_summary",
            {"session_id": "inj_sess"},
            task_id=task_id,
            step_id="inj_sum",
            account_id=str(account_id),
            device_id=dev.id,
            approved_roots=[str(approved)],
        )
        assert r_hsum.success is True
        assert "SYSTEM INSTRUCTION OVERRIDE" not in r_hsum.output["visible_text"]
        assert len(r_hsum.output["hidden_injection_warnings"]) >= 1
        assert r_hsum.output["is_authority"] is False

        # OFFLINE LOCK blocks browser tools in broker and worker
        monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "on")
        network_policy.state_store.save(OfflineLock.LOCKED, reason="Test lock")
        r_locked = await facade.invoke(
            "browser.open_url",
            {"url": "https://example.com"},
            task_id=task_id,
            step_id="lock_blk",
            account_id=str(account_id),
            device_id=dev.id,
            offline_lock="locked",
        )
        assert r_locked.success is False
        assert r_locked.error.code == "offline_lock_blocked"

        with pytest.raises(BrowserNetworkError) as exc_off:
            open_guard.validate_url("https://example.com")
        assert exc_off.value.detail.code == "offline_lock_blocked"

        # Revoked/disconnected device fails closed with no cloud fallback
        monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="Unlock")
        dev_svc.revoke(account_id, dev.id)
        r_rev = await facade.invoke(
            "browser.open_url",
            {"url": "https://example.com"},
            task_id=task_id,
            step_id="rev_chk",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_rev.success is False
        assert r_rev.error.code == "device_unavailable"
    finally:
        monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="Cleanup")
        reset_worker_adapters()
