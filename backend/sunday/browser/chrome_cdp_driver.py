"""Permission-Broker and Network-Policy governed CDP driver for the user's signed-in Chrome."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
import urllib.parse
import urllib.request

from sunday.browser.network_guard import BrowserNetworkGuard
import logging
logger = logging.getLogger(__name__)


class ChromeCdpError(RuntimeError):
    """Raised when Chrome CDP action fails or is blocked by policy."""


class ChromeCdpDriver:
    """Controls background tabs inside the user's real signed-in Chrome via DevTools Protocol."""

    MAX_BATCH_SIZE = 20

    def __init__(self, *, port: int = 9222, timeout: float = 1.5) -> None:
        self.port = int(port)
        self.timeout = float(timeout)
        self._task_tabs: Dict[str, List[str]] = {}

    @staticmethod
    def assert_network_allowed(
        *,
        operating_mode: str = "auto",
        offline_lock: Optional[str] = None,
    ) -> None:
        """Enforce Sunday's OFFLINE LOCK and LOCAL operating mode guardrails."""
        if BrowserNetworkGuard.is_offline_locked() or str(offline_lock or "").lower() == "locked":
            raise PermissionError("chrome_cdp_blocked_by_network_policy: offline_lock is active")
        if str(operating_mode or "").lower() == "local":
            raise PermissionError("chrome_cdp_blocked_by_network_policy: LOCAL mode blocks external Chrome browsing")

    @staticmethod
    def validate_batch_steps(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Validate a batched browser action list (up to 20 actions)."""
        if not isinstance(steps, list) or not steps:
            raise ValueError("batch steps must be a non-empty list")
        if len(steps) > ChromeCdpDriver.MAX_BATCH_SIZE:
            raise ValueError(f"batch exceeds max {ChromeCdpDriver.MAX_BATCH_SIZE} steps")
        allowed_ops = {"click_ref", "type_ref", "click_at", "extract_js", "wait_for", "screenshot"}
        normalized: List[Dict[str, Any]] = []
        for idx, step in enumerate(steps):
            if not isinstance(step, dict):
                raise ValueError(f"batch step {idx} must be an object")
            op = str(step.get("op") or "").strip().lower()
            if op not in allowed_ops:
                raise ValueError(f"unsupported Chrome CDP batch op: {op!r}")
            normalized.append({**step, "op": op})
        return normalized

    def list_tabs(self) -> List[Dict[str, Any]]:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list", timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(data, list):
                return [t for t in data if isinstance(t, dict) and t.get("type") == "page"]
        except Exception as exc:
            logger.debug("Ignored error in list_tabs: %s", exc)
        return []

    def open_task_tab(
        self,
        url: str,
        *,
        task_id: str = "default",
        operating_mode: str = "auto",
        offline_lock: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.assert_network_allowed(operating_mode=operating_mode, offline_lock=offline_lock)
        clean_url = (url or "").strip()
        if not clean_url.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        encoded = urllib.parse.quote(clean_url, safe=":/?&=#%+~,-_")
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/json/new?{encoded}", method="PUT")
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                tab = json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception as exc:
            raise ChromeCdpError(f"Unable to open tab via Chrome CDP port {self.port}: {exc}") from exc

        tid = str(tab.get("id") or "")
        if tid:
            self._task_tabs.setdefault(task_id, []).append(tid)
        return {"tab_id": tid, "url": tab.get("url", clean_url), "task_id": task_id}

    def close_task_tabs(self, task_id: str) -> int:
        closed = 0
        for tid in self._task_tabs.pop(task_id, []):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/close/{tid}", timeout=self.timeout):
                    closed += 1
            except Exception:
                continue
        return closed

    async def snapshot_dom_refs(
        self,
        tab_id: str,
        *,
        query: Optional[str] = None,
        limit: int = 80,
        operating_mode: str = "auto",
        offline_lock: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.assert_network_allowed(operating_mode=operating_mode, offline_lock=offline_lock)
        tabs = self.list_tabs()
        target = next((t for t in tabs if str(t.get("id")) == str(tab_id)), None)
        if not target or not target.get("webSocketDebuggerUrl"):
            raise ChromeCdpError(f"Tab {tab_id} not found on CDP port {self.port}")

        q_json = json.dumps((query or "").strip().lower())
        js = f"""(() => {{
            const q = {q_json};
            const out = [];
            const els = document.querySelectorAll('a,button,input,textarea,select,[role="button"],[role="link"],[tabindex]');
            let idx = 0;
            for (const el of els) {{
                const r = el.getBoundingClientRect();
                if (r.width < 2 || r.height < 2) continue;
                const txt = (el.innerText || el.value || el.getAttribute('aria-label') || el.placeholder || '').trim().slice(0, 80);
                if (q && !txt.toLowerCase().includes(q)) continue;
                const ref = 'r' + (++idx);
                el.setAttribute('data-sunday-ref', ref);
                out.push({{ ref, tag: el.tagName.toLowerCase(), text: txt, x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2), w: Math.round(r.width), h: Math.round(r.height) }});
                if (out.length >= {int(limit)}) break;
            }}
            return {{ url: location.href, title: document.title, refs: out }};
        }})()"""

        res = await self._eval_cdp(str(target["webSocketDebuggerUrl"]), js)
        return res if isinstance(res, dict) else {"refs": []}

    async def execute_batch(
        self,
        tab_id: str,
        steps: List[Dict[str, Any]],
        *,
        operating_mode: str = "auto",
        offline_lock: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.assert_network_allowed(operating_mode=operating_mode, offline_lock=offline_lock)
        validated = self.validate_batch_steps(steps)
        tabs = self.list_tabs()
        target = next((t for t in tabs if str(t.get("id")) == str(tab_id)), None)
        if not target or not target.get("webSocketDebuggerUrl"):
            raise ChromeCdpError(f"Tab {tab_id} not found on CDP port {self.port}")

        ws_url = str(target["webSocketDebuggerUrl"])
        results: List[Dict[str, Any]] = []
        for step in validated:
            op = step["op"]
            if op == "click_ref":
                ref = json.dumps(str(step.get("ref") or ""))
                val = await self._eval_cdp(
                    ws_url,
                    f"(() => {{ const el = document.querySelector('[data-sunday-ref=' + {ref} + ']'); if (!el) return {{ok:false}}; el.click(); return {{ok:true}}; }})()",
                )
                results.append({"op": op, "result": val})
            elif op == "type_ref":
                ref = json.dumps(str(step.get("ref") or ""))
                txt = json.dumps(str(step.get("text") or ""))
                val = await self._eval_cdp(
                    ws_url,
                    f"(() => {{ const el = document.querySelector('[data-sunday-ref=' + {ref} + ']'); if (!el) return {{ok:false}}; el.focus(); el.value = {txt}; el.dispatchEvent(new Event('input', {{bubbles:true}})); return {{ok:true}}; }})()",
                )
                results.append({"op": op, "result": val})
            elif op == "extract_js":
                code = str(step.get("code") or "document.title")
                val = await self._eval_cdp(ws_url, code)
                results.append({"op": op, "result": val})
            elif op == "wait_for":
                import asyncio

                ms = min(5000, max(50, int(step.get("ms") or 300)))
                await asyncio.sleep(ms / 1000.0)
                results.append({"op": op, "waited_ms": ms})
            elif op == "click_at":
                x = float(step.get("x", 0))
                y = float(step.get("y", 0))
                await self._send_cdp(ws_url, "Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
                await self._send_cdp(ws_url, "Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
                results.append({"op": op, "x": x, "y": y})
            elif op == "screenshot":
                shot = await self._send_cdp(ws_url, "Page.captureScreenshot", {"format": "jpeg", "quality": 70})
                results.append({"op": op, "data_base64": (shot or {}).get("data", "")})
        return {"tab_id": tab_id, "steps_executed": len(results), "results": results}

    async def _send_cdp(self, ws_url: str, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        import websockets

        async with websockets.connect(ws_url, open_timeout=self.timeout) as ws:
            await ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            raw = await ws.recv()
            msg = json.loads(raw)
            return msg.get("result")

    async def _eval_cdp(self, ws_url: str, expression: str) -> Any:
        res = await self._send_cdp(
            ws_url,
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        return ((res or {}).get("result") or {}).get("value")


_CDP_DRIVER: Optional[ChromeCdpDriver] = None


def get_chrome_cdp_driver() -> ChromeCdpDriver:
    global _CDP_DRIVER
    if _CDP_DRIVER is None:
        _CDP_DRIVER = ChromeCdpDriver()
    return _CDP_DRIVER
