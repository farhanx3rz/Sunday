"""Dedicated-thread Playwright Chromium lifecycle manager for the PC Device Worker."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import os
from pathlib import Path
import threading
from typing import Any, Callable, Optional, TypeVar

from sunday.browser.network_guard import BrowserNetworkGuard
from sunday.tools.contracts import ToolError

T = TypeVar("T")


def discover_chromium_executable(*, headless: bool = True) -> Optional[str]:
    """Locate a pre-installed Chromium binary without triggering network downloads."""
    env_exe = os.environ.get("SUNDAY_CHROMIUM_EXECUTABLE", "").strip()
    if env_exe and Path(env_exe).is_file():
        return env_exe

    ms_playwright = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    if ms_playwright.is_dir():
        full_chrome = sorted(ms_playwright.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True)
        if full_chrome:
            return str(full_chrome[0])
        if headless:
            shells = sorted(
                ms_playwright.glob("chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"),
                reverse=True,
            )
            if shells:
                return str(shells[0])
    return None


class PlaywrightBrowserManager:
    """Thread-affine manager owning a single Playwright Chromium process on the PC worker."""

    def __init__(self, *, headless: Optional[bool] = None) -> None:
        if headless is None:
            headless = os.environ.get("SUNDAY_BROWSER_HEADLESS", "1").lower() not in {"0", "false", "no"}
        self.headless = headless
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sunday-pw")
        self._lock = threading.Lock()
        self._pw_cm: Any = None
        self._playwright: Any = None
        self._browser: Any = None
        self._closed = False

    def run(self, fn: Callable[[], T]) -> T:
        """Execute a synchronous Playwright operation on the Playwright-affine worker thread."""
        if self._closed:
            raise ToolError("browser_closed", "PlaywrightBrowserManager has been closed")
        fut: Future[T] = self._executor.submit(fn)
        return fut.result()

    def ensure_playwright(self) -> Any:
        """Start Playwright on the affine thread if not yet started."""
        if self._playwright is None:
            from playwright.sync_api import sync_playwright

            self._pw_cm = sync_playwright()
            self._playwright = self._pw_cm.start()
        return self._playwright

    def ensure_browser(self) -> Any:
        """Launch or reuse the headless/headed Chromium browser instance."""
        if BrowserNetworkGuard.is_offline_locked():
            # Note: navigation checks also enforce per-URL OFFLINE LOCK; refusing new browser launch
            # when offline-locked ensures child browser processes cannot make external connections.
            raise ToolError(
                "offline_lock_blocked",
                "OFFLINE LOCK prevents launching browser runtime for external web operations",
            )
        pw = self.ensure_playwright()
        if self._browser is not None:
            try:
                if self._browser.is_connected():
                    return self._browser
            except Exception:
                self._browser = None

        default_exe = pw.chromium.executable_path
        exe_path = default_exe if default_exe and Path(default_exe).is_file() else discover_chromium_executable(headless=self.headless)
        launch_kwargs: dict[str, Any] = {
            "headless": self.headless,
            "args": [
                "--disable-background-networking",
                "--disable-sync",
                "--no-first-run",
                "--disable-default-apps",
                "--disable-component-update",
                "--disable-domain-reliability",
                "--disable-client-side-phishing-detection",
                "--no-pings",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--metrics-recording-only",
            ],
        }
        if exe_path:
            launch_kwargs["executable_path"] = exe_path
        self._browser = pw.chromium.launch(**launch_kwargs)
        return self._browser

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True

        def _shutdown() -> None:
            try:
                if self._browser is not None:
                    self._browser.close()
            except Exception:
                pass
            finally:
                self._browser = None
            try:
                if self._pw_cm is not None:
                    self._pw_cm.__exit__(None, None, None)
            except Exception:
                pass
            finally:
                self._pw_cm = None
                self._playwright = None

        try:
            self._executor.submit(_shutdown).result(timeout=10.0)
        except Exception:
            pass
        self._executor.shutdown(wait=False)
