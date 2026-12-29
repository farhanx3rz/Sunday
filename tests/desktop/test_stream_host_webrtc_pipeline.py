"""End-to-end tests for vendored TailRemote SundayStreamHost + WebSocket signaling proxy."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.responses import HTMLResponse
from starlette.staticfiles import StaticFiles
import uvicorn

worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(worker_root) not in sys.path:
    sys.path.insert(0, str(worker_root))

from sunday.api import runtime as api_runtime
from sunday.api.app import app as fastapi_app
from sunday.core.network_policy import OfflineLock, network_policy
from sunday.core.security import token_store
from sunday.db.models import Base
from sunday.devices.repository import SqlDeviceRepository
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.main import WorkerRuntime
from sunday_worker.stream_host import StreamHostSupervisor, find_stream_host_binary, stop_stream_host_supervisor
from sunday_worker.transport import WorkerTransport

_requires_stream_host = pytest.mark.skipif(
    sys.platform != "win32" or find_stream_host_binary() is None,
    reason="Requires Windows and built sunday_stream_host.exe",
)


def _sample_browser_sdp_offer() -> str:
    return (
        "v=0\r\n"
        "o=- 4611731400430051336 2 IN IP4 127.0.0.1\r\n"
        "s=-\r\n"
        "t=0 0\r\n"
        "a=group:BUNDLE 0 1\r\n"
        "a=extmap-allow-mixed\r\n"
        "a=msid-semantic: WMS\r\n"
        "m=video 9 UDP/TLS/RTP/SAVPF 96 98\r\n"
        "c=IN IP4 0.0.0.0\r\n"
        "a=rtcp:9 IN IP4 0.0.0.0\r\n"
        "a=ice-ufrag:testufrag1234\r\n"
        "a=ice-pwd:testpassword1234567890abcd\r\n"
        "a=ice-options:trickle\r\n"
        "a=fingerprint:sha-256 00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF\r\n"
        "a=setup:actpass\r\n"
        "a=mid:0\r\n"
        "a=recvonly\r\n"
        "a=rtcp-mux\r\n"
        "a=rtcp-rsize\r\n"
        "a=rtpmap:96 H265/90000\r\n"
        "a=rtcp-fb:96 nack\r\n"
        "a=rtcp-fb:96 nack pli\r\n"
        "a=rtpmap:98 H264/90000\r\n"
        "a=rtcp-fb:98 nack\r\n"
        "a=rtcp-fb:98 nack pli\r\n"
        "a=fmtp:98 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f\r\n"
        "m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"
        "c=IN IP4 0.0.0.0\r\n"
        "a=ice-ufrag:testufrag1234\r\n"
        "a=ice-pwd:testpassword1234567890abcd\r\n"
        "a=fingerprint:sha-256 00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF\r\n"
        "a=setup:actpass\r\n"
        "a=mid:1\r\n"
        "a=sctp-port:5000\r\n"
        "a=max-message-size:262144\r\n"
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only SundayStreamHost")
@_requires_stream_host
def test_stream_host_direct_stdio_webrtc_offer_answer_and_eof_exit():
    exe = find_stream_host_binary()
    assert exe is not None and exe.is_file(), "sunday_stream_host.exe must be built first"

    sup = StreamHostSupervisor()
    try:
        ok, code, status_data, err = sup.request("status", {})
        assert ok is True, err
        assert code == 200
        assert status_data["platform"] == "windows"
        assert len(status_data["displays"]) >= 1
        assert "H264" in status_data["codecs"]
        assert "127.0.0.1" in status_data["hostIps"]

        ok_o, code_o, offer_data, err_o = sup.request(
            "offer",
            {
                "sdp": _sample_browser_sdp_offer(),
                "displayID": status_data["displays"][0]["id"],
                "fps": 120,
                "maxBitrateMbps": 25,
                "audio": False,
            },
        )
        assert ok_o is True, err_o
        assert code_o == 200
        sid = offer_data["sessionID"]
        sdp_ans = offer_data["sdp"]
        assert "v=0" in sdp_ans
        assert "m=video" in sdp_ans
        assert "a=fingerprint:sha-256" in sdp_ans
        assert "a=candidate:" in sdp_ans

        ok_d, code_d, diag_data, err_d = sup.request("session_diag", {"sessionId": sid})
        assert ok_d is True, err_d
        assert code_d == 200
        assert diag_data["id"] == sid

        ok_u, code_u, upd_data, err_u = sup.request(
            "session_update",
            {"sessionId": sid, "fps": 60, "updateBitrate": True, "maxBitrateMbps": 15},
        )
        assert ok_u is True, err_u
        assert code_u == 200
        assert upd_data["updated"] is True

        ok_c, code_c, close_data, err_c = sup.request("session_close", {"sessionId": sid})
        assert ok_c is True, err_c
        assert close_data["closed"] is True
    finally:
        sup.stop()
        assert sup.is_running() is False

    # Verify stdin EOF exits process cleanly with no orphan
    proc = subprocess.Popen(
        [str(exe)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert proc.stdin is not None
    proc.stdin.close()
    rc = proc.wait(timeout=3.0)
    assert rc == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only end-to-end WebSocket stream test")
@pytest.mark.asyncio
@_requires_stream_host
async def test_live_websocket_signaling_proxy_and_offline_lock_kill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="stream e2e test")
    stop_stream_host_supervisor()

    token_store._tokens.clear()
    desktop_token = token_store.generate_token("stream_e2e_desktop", scope="desktop")
    other_token = token_store.generate_token("stream_e2e_other", scope="desktop")

    db_path = tmp_path / "stream_e2e.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    repo = SqlDeviceRepository(session_factory)
    monkeypatch.setattr(api_runtime, "get_device_repository", lambda: repo)
    monkeypatch.setattr(api_runtime, "_ensure_local_worker_bound_to_account", lambda _acc: asyncio.sleep(0))

    # Start real uvicorn server on ephemeral loopback port
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    server = uvicorn.Server(config)
    srv_task = asyncio.create_task(server.serve())
    for _ in range(300):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started

    transport = None
    runner = None
    try:
        base_http = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=base_http, timeout=15.0) as client:
            # 1. Enroll a real device under desktop_token
            r_chal = await client.post(
                "/devices/pairing-challenges",
                headers={"Authorization": f"Bearer {desktop_token}"},
            )
            assert r_chal.status_code == 200
            chal = r_chal.json()

            r_enr = await client.post(
                "/devices/enroll",
                headers={"Authorization": f"Bearer {desktop_token}"},
                json={"challenge_id": chal["challenge_id"], "challenge": chal["challenge"], "name": "Stream-E2E-PC"},
            )
            assert r_enr.status_code == 200
            enr = r_enr.json()
            dev_id = enr["device_id"]

            # 2. Connect real WorkerRuntime over real WebSocket /devices/connect
            wcfg = WorkerConfig(
                cloud_url=f"ws://127.0.0.1:{port}/devices/connect",
                device_id=dev_id,
                credential_epoch=enr["credential_epoch"],
                cache_path=tmp_path / "cache.enc",
                approved_roots=(str(tmp_path),),
            )
            runtime_worker = WorkerRuntime(
                wcfg,
                cache=EncryptedResultCache(Fernet.generate_key(), maximum=16),
                approved_roots=[str(tmp_path)],
            )
            assert "stream.webrtc_120fps" in runtime_worker.advertised_capabilities()

            transport = WorkerTransport(
                wcfg,
                credential=enr["credential"],
                on_message=runtime_worker.handle_message,
                offline_locked=lambda: False,
                on_connected=runtime_worker.on_connected,
            )
            runner = asyncio.create_task(transport.run())

            # Wait until backend sees device online
            for _ in range(40):
                r_devs = await client.get("/devices", headers={"Authorization": f"Bearer {desktop_token}"})
                devs = r_devs.json().get("devices", [])
                if any(d["id"] == dev_id and d["online"] for d in devs):
                    break
                await asyncio.sleep(0.05)

            # 3. Auth checks: unauthenticated -> 401, wrong account -> 404
            r_unauth = await client.get(f"/devices/{dev_id}/stream/api/status")
            assert r_unauth.status_code == 401
            r_wrong = await client.get(
                f"/devices/{dev_id}/stream/api/status",
                headers={"Authorization": f"Bearer {other_token}"},
            )
            assert r_wrong.status_code == 404

            # 4. Real WebSocket proxied signaling: status -> offer -> diag -> delete -> stop
            t0 = time.perf_counter()
            r_st = await client.get(
                f"/devices/{dev_id}/stream/api/status",
                headers={"Authorization": f"Bearer {desktop_token}"},
            )
            status_ms = (time.perf_counter() - t0) * 1000.0
            assert r_st.status_code == 200, r_st.text
            st_json = r_st.json()
            assert st_json["platform"] == "windows"
            assert len(st_json["displays"]) >= 1

            t1 = time.perf_counter()
            r_off = await client.post(
                f"/devices/{dev_id}/stream/api/offer",
                headers={"Authorization": f"Bearer {desktop_token}"},
                json={
                    "sdp": _sample_browser_sdp_offer(),
                    "displayID": st_json["displays"][0]["id"],
                    "fps": 120,
                    "audio": False,
                },
            )
            offer_ms = (time.perf_counter() - t1) * 1000.0
            assert r_off.status_code == 200, r_off.text
            off_json = r_off.json()
            sid = off_json["sessionID"]
            assert "m=video" in off_json["sdp"]
            assert "a=candidate:" in off_json["sdp"]

            r_diag = await client.get(
                f"/devices/{dev_id}/stream/api/sessions/{sid}",
                headers={"Authorization": f"Bearer {desktop_token}"},
            )
            assert r_diag.status_code == 200

            r_del = await client.delete(
                f"/devices/{dev_id}/stream/api/sessions/{sid}",
                headers={"Authorization": f"Bearer {desktop_token}"},
            )
            assert r_del.status_code == 200

            # 5. OFFLINE LOCK kills sunday_stream_host.exe and blocks signaling
            from sunday_worker.stream_host import get_stream_host_supervisor

            assert get_stream_host_supervisor().is_running() is True
            monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "on")
            network_policy.state_store.save(OfflineLock.LOCKED, reason="stream lock test")
            # Force stat cache refresh
            r_locked = await client.get(
                f"/devices/{dev_id}/stream/api/status",
                headers={"Authorization": f"Bearer {desktop_token}"},
            )
            assert r_locked.status_code == 403
            assert get_stream_host_supervisor().is_running() is False

            print(f"\n[STREAM E2E] status_ws_ms={status_ms:.2f} offer_ws_ms={offer_ms:.2f} hevc={st_json['hevcSupported']}")
    finally:
        monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="cleanup")
        stop_stream_host_supervisor()
        if transport is not None:
            transport.stop()
        if runner is not None:
            runner.cancel()
            try:
                await runner
            except BaseException:
                pass
        server.should_exit = True
        try:
            await asyncio.wait_for(srv_task, timeout=5.0)
        except BaseException:
            srv_task.cancel()
        await engine.dispose()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live browser WebRTC test")
@pytest.mark.asyncio
@_requires_stream_host
async def test_real_browser_webrtc_video_and_datachannel_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Full real-browser (MS Edge) -> FastAPI -> /devices/connect WS -> pc-worker -> sunday_stream_host.exe WebRTC video."""
    from cryptography.fernet import Fernet
    from playwright.async_api import async_playwright

    viewer_dir = Path(__file__).resolve().parents[2] / "apps" / "desktop" / "public" / "stream-viewer"
    assert (viewer_dir / "index.html").is_file()

    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="live webrtc browser e2e")
    stop_stream_host_supervisor()

    token_store._tokens.clear()
    desktop_token = token_store.generate_token("webrtc_browser_desktop", scope="desktop")

    db_path = tmp_path / "webrtc_browser_e2e.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    repo = SqlDeviceRepository(session_factory)
    monkeypatch.setattr(api_runtime, "get_device_repository", lambda: repo)
    monkeypatch.setattr(api_runtime, "_ensure_local_worker_bound_to_account", lambda _acc: asyncio.sleep(0))

    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    base_http = f"http://127.0.0.1:{port}"
    from sunday.core import security as sunday_security

    monkeypatch.setattr(
        sunday_security.settings,
        "cors_allowed_origins",
        [*list(sunday_security.settings.cors_allowed_origins), base_http],
    )
    monkeypatch.setattr(
        api_runtime.settings,
        "cors_allowed_origins",
        [*list(api_runtime.settings.cors_allowed_origins), base_http],
    )
    static_app = StaticFiles(directory=str(viewer_dir), html=True)
    holder: dict[str, str] = {"device_id": ""}

    async def asgi_wrapper(scope, receive, send):
        if scope["type"] == "http":
            path = scope.get("path", "")
            if path == "/test-host":
                dev_id = holder["device_id"]
                html = f"""<!doctype html>
<html>
<body style="margin:0;background:#000">
  <iframe id="viewer" src="/stream-viewer/index.html?sunday=1" style="width:1280px;height:720px;border:0"></iframe>
  <script>
    const frame = document.getElementById('viewer');
    function sendCfg() {{
      frame.contentWindow.postMessage({{
        type: 'sunday.stream.config',
        apiBase: '{base_http}/devices/{dev_id}/stream',
        token: '{desktop_token}'
      }}, '*');
    }}
    window.addEventListener('message', (ev) => {{
      if (ev.data && ev.data.type === 'sunday.stream.ready') sendCfg();
    }});
    frame.addEventListener('load', sendCfg);
  </script>
</body>
</html>"""
                resp = HTMLResponse(html)
                await resp(scope, receive, send)
                return
            if path.startswith("/stream-viewer"):
                sub_scope = dict(scope)
                sub_scope["path"] = path[len("/stream-viewer") :] or "/"
                sub_scope["raw_path"] = sub_scope["path"].encode("utf-8")
                await static_app(sub_scope, receive, send)
                return
        await fastapi_app(scope, receive, send)

    config = uvicorn.Config(asgi_wrapper, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    server = uvicorn.Server(config)
    srv_task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started

    transport = None
    runner = None
    try:
        async with httpx.AsyncClient(base_url=base_http, timeout=15.0) as client:
            r_chal = await client.post("/devices/pairing-challenges", headers={"Authorization": f"Bearer {desktop_token}"})
            assert r_chal.status_code == 200
            chal = r_chal.json()
            r_enr = await client.post(
                "/devices/enroll",
                headers={"Authorization": f"Bearer {desktop_token}"},
                json={"challenge_id": chal["challenge_id"], "challenge": chal["challenge"], "name": "Live-WebRTC-PC"},
            )
            assert r_enr.status_code == 200
            enr = r_enr.json()
            dev_id = enr["device_id"]
            holder["device_id"] = dev_id

            wcfg = WorkerConfig(
                cloud_url=f"ws://127.0.0.1:{port}/devices/connect",
                device_id=dev_id,
                credential_epoch=enr["credential_epoch"],
                cache_path=tmp_path / "cache.enc",
                approved_roots=(str(tmp_path),),
            )
            runtime_worker = WorkerRuntime(
                wcfg,
                cache=EncryptedResultCache(Fernet.generate_key(), maximum=16),
                approved_roots=[str(tmp_path)],
            )
            transport = WorkerTransport(
                wcfg,
                credential=enr["credential"],
                on_message=runtime_worker.handle_message,
                offline_locked=lambda: False,
                on_connected=runtime_worker.on_connected,
            )
            runner = asyncio.create_task(transport.run())

            for _ in range(40):
                r_devs = await client.get("/devices", headers={"Authorization": f"Bearer {desktop_token}"})
                if any(d["id"] == dev_id and d["online"] for d in r_devs.json().get("devices", [])):
                    break
                await asyncio.sleep(0.05)

            page_errors: list[str] = []
            failed_api: list[str] = []

            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    channel="msedge",
                    headless=True,
                    args=["--autoplay-policy=no-user-gesture-required"],
                )
                try:
                    page = await browser.new_page(viewport={"width": 1280, "height": 720})
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.on(
                        "response",
                        lambda resp: failed_api.append(f"{resp.status} {resp.url}")
                        if "/stream/api/" in resp.url and resp.status >= 400
                        else None,
                    )

                    t_nav = time.perf_counter()
                    await page.goto(f"{base_http}/test-host")

                    # Wait for iframe's <video id="screen"> to receive and decode live WebRTC video
                    frame_loc = page.frame_locator("#viewer")
                    video_ready = False
                    for _ in range(150):
                        metrics = await frame_loc.locator("#screen").evaluate(
                            """(v) => ({
                                w: v.videoWidth || 0,
                                h: v.videoHeight || 0,
                                rs: v.readyState || 0,
                                q: v.getVideoPlaybackQuality ? {
                                    total: v.getVideoPlaybackQuality().totalVideoFrames,
                                    dropped: v.getVideoPlaybackQuality().droppedVideoFrames
                                } : null
                            })"""
                        )
                        if metrics["w"] >= 640 and metrics["h"] >= 360 and metrics["rs"] >= 2:
                            video_ready = True
                            break
                        await asyncio.sleep(0.1)

                    ttff_ms = (time.perf_counter() - t_nav) * 1000.0
                    if not video_ready:
                        r_dbg = await client.get(
                            f"/devices/{dev_id}/stream/api/status",
                            headers={"Authorization": f"Bearer {desktop_token}"},
                        )
                        conn_txt = await frame_loc.locator("#connection").inner_text()
                        raise AssertionError(
                            f"WebRTC video did not decode in Edge; metrics={metrics} "
                            f"conn_overlay={conn_txt!r} host_status={r_dbg.json()} "
                            f"page_errors={page_errors}, failed_api={failed_api}"
                        )

                    # Move mouse over viewer to exercise WebRTC DataChannel input -> SendInput, and collect 1.5s of frames
                    for step in range(6):
                        await page.mouse.move(320 + step * 40, 240 + step * 20)
                        await asyncio.sleep(0.25)

                    final_metrics = await frame_loc.locator("#screen").evaluate(
                        """(v) => ({
                            w: v.videoWidth || 0,
                            h: v.videoHeight || 0,
                            rs: v.readyState || 0,
                            q: v.getVideoPlaybackQuality ? {
                                total: v.getVideoPlaybackQuality().totalVideoFrames,
                                dropped: v.getVideoPlaybackQuality().droppedVideoFrames
                            } : null
                        })"""
                    )

                    # Query host-side session diagnostics over Sunday's WebSocket WHILE browser stream is live
                    r_st = await client.get(
                        f"/devices/{dev_id}/stream/api/status",
                        headers={"Authorization": f"Bearer {desktop_token}"},
                    )
                    assert r_st.status_code == 200
                    st = r_st.json()
                    assert len(st.get("sessions") or []) >= 1, f"Expected active stream session in status: {st}"
                    hs = st["sessions"][0]
                finally:
                    await browser.close()

            assert page_errors == [], f"Browser page errors: {page_errors}"
            assert failed_api == [], f"Failed stream API calls: {failed_api}"
            assert final_metrics["w"] >= 640 and final_metrics["h"] >= 360
            assert final_metrics["q"] is not None and final_metrics["q"]["total"] >= 1
            assert hs["framesEncoded"] >= 1
            assert hs["connectionState"] == "connected" or hs["iceState"] == "connected"
            assert hs.get("encoder")
            assert hs.get("capture")

            print(
                f"\n[LIVE WEBRTC E2E] ttff_ms={ttff_ms:.1f} "
                f"browser_res={final_metrics['w']}x{final_metrics['h']} "
                f"decoded_frames={final_metrics['q']['total']} dropped={final_metrics['q']['dropped']} "
                f"host_frames_encoded={hs['framesEncoded']} fps_target={hs['fps']} "
                f"encoder={hs.get('encoder')} capture={hs.get('capture')} "
                f"color={hs.get('colorConvert')} conn={hs.get('connectionState')} ice={hs.get('iceState')}"
            )

            # Stop stream and verify clean shutdown
            r_stop = await client.post(
                f"/devices/{dev_id}/stream/stop",
                headers={"Authorization": f"Bearer {desktop_token}"},
            )
            assert r_stop.status_code == 200
            from sunday_worker.stream_host import get_stream_host_supervisor

            assert get_stream_host_supervisor().is_running() is False
    finally:
        monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="cleanup")
        stop_stream_host_supervisor()
        if transport is not None:
            transport.stop()
        if runner is not None:
            runner.cancel()
            try:
                await runner
            except BaseException:
                pass
        server.should_exit = True
        try:
            await asyncio.wait_for(srv_task, timeout=5.0)
        except BaseException:
            srv_task.cancel()
        await engine.dispose()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only SundayStreamHost")
@_requires_stream_host
def test_stream_host_stun_srflx_candidate_discovery():
    """Verify sunday_stream_host.exe probes stunServer and emits a typ srflx candidate in the SDP answer."""
    import socket
    import struct
    import zlib

    stun_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    stun_sock.bind(("127.0.0.1", 0))
    stun_sock.settimeout(3.0)
    stun_port = stun_sock.getsockname()[1]

    stop_ev = threading.Event()

    def _stun_responder():
        magic = 0x2112A442
        mapped_ip = socket.inet_aton("203.0.113.42")
        mapped_port = 54321
        while not stop_ev.is_set():
            try:
                data, addr = stun_sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 20:
                continue
            msg_type, _msg_len, cookie = struct.unpack("!HHI", data[:8])
            if msg_type != 0x0001 or cookie != magic:
                continue
            tx_id = data[8:20]
            xport = mapped_port ^ (magic >> 16)
            xip = struct.unpack("!I", mapped_ip)[0] ^ magic
            attr = struct.pack("!HHBBHI", 0x0020, 8, 0, 1, xport, xip)
            hdr = struct.pack("!HHI", 0x0101, len(attr), magic) + tx_id
            stun_sock.sendto(hdr + attr, addr)

    t = threading.Thread(target=_stun_responder, daemon=True)
    t.start()
    sup = StreamHostSupervisor()
    try:
        ok, _code, st, err = sup.request("status", {})
        assert ok is True, err
        ok_o, code_o, offer_data, err_o = sup.request(
            "offer",
            {
                "sdp": _sample_browser_sdp_offer(),
                "displayID": st["displays"][0]["id"],
                "fps": 60,
                "audio": False,
                "stunServer": {"host": "127.0.0.1", "port": stun_port},
            },
        )
        assert ok_o is True, err_o
        assert code_o == 200
        assert "a=candidate:srflx1 1 udp 1694498815 203.0.113.42 54321 typ srflx" in offer_data["sdp"]
    finally:
        sup.stop()
        stop_ev.set()
        stun_sock.close()
        t.join(timeout=2.0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only TURN + AI tool test")
@pytest.mark.asyncio
@_requires_stream_host
async def test_turn_credentials_and_ai_stream_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify ephemeral coturn HMAC-SHA1 credentials and AI ToolRegistry stream.{status,start,stop}."""
    import base64
    import hashlib
    import hmac
    import socket
    from cryptography.fernet import Fernet
    from sunday.tools import ToolContext, ToolExecutor, create_default_tool_registry
    from sunday.security import ApprovalStore, PermissionBroker

    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    monkeypatch.setenv("SUNDAY_TURN_HOST", "turn.example.com")
    monkeypatch.setenv("SUNDAY_TURN_PORT", "3478")
    monkeypatch.setenv("SUNDAY_TURN_SECRET", "unit-test-turn-secret")
    monkeypatch.setenv("SUNDAY_TURN_TTL_SECONDS", "600")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="turn+ai tool test")
    stop_stream_host_supervisor()

    token_store._tokens.clear()
    desktop_token = token_store.generate_token("turn_ai_desktop", scope="desktop")

    db_path = tmp_path / "turn_ai.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    repo = SqlDeviceRepository(session_factory)
    monkeypatch.setattr(api_runtime, "get_device_repository", lambda: repo)
    monkeypatch.setattr(api_runtime, "_ensure_local_worker_bound_to_account", lambda _acc: asyncio.sleep(0))

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    server = uvicorn.Server(config)
    srv_task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started

    transport = None
    runner = None
    try:
        base_http = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=base_http, timeout=15.0) as client:
            r_chal = await client.post("/devices/pairing-challenges", headers={"Authorization": f"Bearer {desktop_token}"})
            chal = r_chal.json()
            r_enr = await client.post(
                "/devices/enroll",
                headers={"Authorization": f"Bearer {desktop_token}"},
                json={"challenge_id": chal["challenge_id"], "challenge": chal["challenge"], "name": "AI-Stream-PC"},
            )
            enr = r_enr.json()
            dev_id = enr["device_id"]

            wcfg = WorkerConfig(
                cloud_url=f"ws://127.0.0.1:{port}/devices/connect",
                device_id=dev_id,
                credential_epoch=enr["credential_epoch"],
                cache_path=tmp_path / "cache.enc",
                approved_roots=(str(tmp_path),),
            )
            runtime_worker = WorkerRuntime(
                wcfg,
                cache=EncryptedResultCache(Fernet.generate_key(), maximum=16),
                approved_roots=[str(tmp_path)],
            )
            transport = WorkerTransport(
                wcfg,
                credential=enr["credential"],
                on_message=runtime_worker.handle_message,
                offline_locked=lambda: False,
                on_connected=runtime_worker.on_connected,
            )
            runner = asyncio.create_task(transport.run())

            for _ in range(40):
                r_devs = await client.get("/devices", headers={"Authorization": f"Bearer {desktop_token}"})
                if any(d["id"] == dev_id and d["online"] for d in r_devs.json().get("devices", [])):
                    break
                await asyncio.sleep(0.05)

            # 1. Verify TURN iceServers in /stream/api/status
            r_st = await client.get(
                f"/devices/{dev_id}/stream/api/status",
                headers={"Authorization": f"Bearer {desktop_token}"},
            )
            assert r_st.status_code == 200
            st_json = r_st.json()
            assert st_json["turnEnabled"] is True
            ice_servers = st_json["iceServers"]
            assert len(ice_servers) == 2
            assert ice_servers[0]["urls"] == ["stun:turn.example.com:3478"]
            turn_entry = ice_servers[1]
            assert "turn:turn.example.com:3478?transport=udp" in turn_entry["urls"]
            assert "turn:turn.example.com:3478?transport=tcp" in turn_entry["urls"]
            expected_cred = base64.b64encode(
                hmac.new(b"unit-test-turn-secret", turn_entry["username"].encode("utf-8"), hashlib.sha1).digest()
            ).decode("ascii")
            assert turn_entry["credential"] == expected_cred

            # 2. Verify AI ToolRegistry stream.{status,start,stop} via ToolExecutor
            from sunday.cognition.schemas import ActionProposal

            reg = create_default_tool_registry()
            for tid in ("stream.status", "stream.start", "stream.stop"):
                assert reg.get(tid) is not None, f"{tid} missing from ToolRegistry"

            store = ApprovalStore()
            broker = PermissionBroker(reg, store)
            executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)

            # Derive the same account_id UUID used by desktop_token
            from sunday.core.security import token_store as ts_mod

            auth_rec = ts_mod.validate_token(desktop_token)
            acct_id = str(api_runtime._account_id(auth_rec))
            tid = uuid4()

            res_start = await executor.execute(
                ActionProposal(tool_id="stream.start", arguments={}),
                task_id=tid,
                step_id="step-1",
                account_id=acct_id,
                owner_id=acct_id,
                operating_mode="online",
            )
            assert res_start.success is True, res_start.error
            assert res_start.output["started"] is True
            assert res_start.output["turn_enabled"] is True
            assert len(res_start.output["displays"]) >= 1

            res_status = await executor.execute(
                ActionProposal(tool_id="stream.status", arguments={}),
                task_id=tid,
                step_id="step-2",
                account_id=acct_id,
                owner_id=acct_id,
                operating_mode="online",
            )
            assert res_status.success is True, res_status.error
            assert res_status.output["running"] is True
            assert res_status.output["device_id"] == dev_id

            res_stop = await executor.execute(
                ActionProposal(tool_id="stream.stop", arguments={}),
                task_id=tid,
                step_id="step-3",
                account_id=acct_id,
                owner_id=acct_id,
                operating_mode="online",
            )
            assert res_stop.success is True, res_stop.error
            assert res_stop.output["stopped"] is True
            from sunday_worker.stream_host import get_stream_host_supervisor

            assert get_stream_host_supervisor().is_running() is False
    finally:
        monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="cleanup")
        stop_stream_host_supervisor()
        if transport is not None:
            transport.stop()
        if runner is not None:
            runner.cancel()
            try:
                await runner
            except BaseException:
                pass
        server.should_exit = True
        try:
            await asyncio.wait_for(srv_task, timeout=5.0)
        except BaseException:
            srv_task.cancel()
        await engine.dispose()
