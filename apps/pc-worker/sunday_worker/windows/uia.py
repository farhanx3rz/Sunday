"""Windows UIA and Win32 backend strategy adapter.

Selectively adapts BackendFactory/BackendStrategy and control filtering patterns
from Microsoft UFO (MIT, commit eae3c0a8d168c47cb10df0652e293e092eda1078)
around pywinauto (BSD-3-Clause). Runs exclusively inside PC Device Worker.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from contextlib import contextmanager
import gc
import sys
import threading
from typing import Any, Dict, Iterator, List, Optional

_COM_THREAD_STATE = threading.local()
_COM_CALL_COUNTER = 0
_COM_GC_INTERVAL = 32

from sunday.desktop.contracts import ControlInfo, ControlSelector, WindowRect
from sunday.tools.contracts import ToolError

INTERACTIVE_UIA_CONTROL_TYPES = frozenset(
    {
        "Button",
        "CheckBox",
        "ComboBox",
        "DataItem",
        "Document",
        "Edit",
        "Hyperlink",
        "List",
        "ListItem",
        "Menu",
        "MenuBar",
        "MenuItem",
        "Pane",
        "RadioButton",
        "ScrollBar",
        "Slider",
        "Spinner",
        "SplitButton",
        "Tab",
        "TabItem",
        "Text",
        "ToolBar",
        "Tree",
        "TreeItem",
        "Window",
        "Dialog",
    }
)


@contextmanager
def com_initialized() -> Iterator[None]:
    """Safely initialize COM once per worker thread and collect COM wrappers before returning."""
    global _COM_CALL_COUNTER
    if sys.platform != "win32":
        yield
        return
    import comtypes

    if not getattr(_COM_THREAD_STATE, "initialized", False):
        try:
            comtypes.CoInitializeEx(getattr(comtypes, "COINIT_MULTITHREADED", 0))
        except OSError:
            pass
        _COM_THREAD_STATE.initialized = True
    failed = False
    try:
        yield
    except Exception:
        failed = True
        raise
    finally:
        _COM_CALL_COUNTER += 1
        if failed or (_COM_CALL_COUNTER % _COM_GC_INTERVAL == 0):
            gc.collect()


def _is_password_element(elem_info: Any, name: str, auto_id: str, class_name: str) -> bool:
    try:
        if hasattr(elem_info, "is_password") and bool(elem_info.is_password()):
            return True
    except Exception:
        pass
    try:
        props = getattr(elem_info, "element", None)
        if props is not None and hasattr(props, "CurrentIsPassword") and bool(props.CurrentIsPassword):
            return True
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import win32con
            import win32gui

            h = getattr(elem_info, "handle", None)
            if h:
                style = win32gui.GetWindowLong(int(h), win32con.GWL_STYLE)
                if style & 0x0020:  # ES_PASSWORD
                    return True
        except Exception:
            pass
    combined = f"{name} {auto_id} {class_name}".lower()
    return any(tok in combined for tok in ("password", "passcode", "pin_code", "secret_key"))


def _extract_rect(wrapper: Any) -> Optional[WindowRect]:
    try:
        r = wrapper.rectangle()
        return WindowRect(left=int(r.left), top=int(r.top), right=int(r.right), bottom=int(r.bottom))
    except Exception:
        return None


def wrapper_to_control_info(wrapper: Any, index: int, *, include_focus: bool = False) -> ControlInfo:
    info = getattr(wrapper, "element_info", None)
    auto_id = ""
    ctrl_type = ""
    name = ""
    cls_name = ""
    has_focus = False
    try:
        auto_id = str(getattr(info, "automation_id", "") or "")
    except Exception:
        pass
    try:
        ctrl_type = str(getattr(info, "control_type", "") or "")
    except Exception:
        pass
    try:
        uia_name = str(getattr(info, "name", "") or "")
        if uia_name:
            name = uia_name
        else:
            try:
                name = str(wrapper.window_text() or "")
            except Exception:
                name = ""
    except Exception:
        pass
    try:
        cls_name = str(getattr(info, "class_name", "") or "")
        if not cls_name:
            cls_name = str(wrapper.class_name() or "")
    except Exception:
        pass
    is_pw = _is_password_element(info, name, auto_id, cls_name)

    enabled = True
    visible = True
    try:
        enabled = bool(wrapper.is_enabled())
    except Exception:
        pass
    try:
        visible = bool(wrapper.is_visible())
    except Exception:
        pass
    if include_focus:
        try:
            has_focus = bool(wrapper.has_keyboard_focus())
        except Exception:
            pass

    preview = ""
    if is_pw:
        preview = "***"
    else:
        try:
            if (ctrl_type in {"Edit", "Document", "ComboBox", "Spinner", "Slider"} or not ctrl_type) and hasattr(wrapper, "get_value"):
                preview = str(wrapper.get_value() or "")[:120]
            if not preview and ctrl_type in {"Edit", "Document", "Text", ""} and hasattr(wrapper, "texts"):
                txts = [str(t) for t in (wrapper.texts() or []) if t]
                preview = " ".join(txts)[:120]
            if not preview and ctrl_type in {"Edit", "Document"}:
                try:
                    preview = str(wrapper.window_text() or "")[:120]
                except Exception:
                    pass
        except Exception:
            preview = name[:120]

    return ControlInfo(
        control_index=index,
        automation_id=auto_id[:160],
        name=name[:200],
        control_type=ctrl_type[:64],
        class_name=cls_name[:128],
        is_enabled=enabled,
        is_visible=visible,
        is_password=is_pw,
        has_keyboard_focus=has_focus,
        value_preview=preview,
        rect=_extract_rect(wrapper),
    )


class BackendStrategy(ABC):
    """UFO-inspired strategy contract separating UIA and Win32 backends."""

    backend_name: str

    @abstractmethod
    def attach_window(self, hwnd: int) -> Any:
        raise NotImplementedError

    @abstractmethod
    def inspect_controls(
        self,
        hwnd: int,
        *,
        max_depth: int = 5,
        max_controls: int = 120,
    ) -> List[tuple[Any, ControlInfo]]:
        raise NotImplementedError

    @abstractmethod
    def find_control(self, hwnd: int, selector: ControlSelector) -> tuple[Any, ControlInfo]:
        raise NotImplementedError


class PywinautoBackendStrategy(BackendStrategy):
    def __init__(self, backend_name: str) -> None:
        if backend_name not in {"uia", "win32"}:
            raise ValueError(f"Unsupported pywinauto backend: {backend_name}")
        self.backend_name = backend_name

    def attach_window(self, hwnd: int) -> Any:
        if sys.platform != "win32":
            raise ToolError("platform_unsupported", "pywinauto requires Windows")
        from pywinauto import Desktop

        win = Desktop(backend=self.backend_name).window(handle=int(hwnd))
        return win.wrapper_object()

    def inspect_controls(
        self,
        hwnd: int,
        *,
        max_depth: int = 5,
        max_controls: int = 120,
    ) -> List[tuple[Any, ControlInfo]]:
        root = self.attach_window(hwnd)
        results: List[tuple[Any, ControlInfo]] = []
        queue: List[tuple[Any, int]] = [(root, 0)]
        seen_ids: set[int] = set()

        while queue and len(results) < max_controls:
            node, depth = queue.pop(0)
            node_key = id(node)
            if node_key in seen_ids:
                continue
            seen_ids.add(node_key)

            if depth > 0:
                info = wrapper_to_control_info(node, len(results))
                if info.is_visible and (
                    self.backend_name == "win32"
                    or not info.control_type
                    or info.control_type in INTERACTIVE_UIA_CONTROL_TYPES
                    or info.automation_id
                    or info.name
                ):
                    results.append((node, info))
                    if len(results) >= max_controls:
                        break

            if depth < max_depth:
                try:
                    children = node.children()
                except Exception:
                    children = []
                for child in children:
                    queue.append((child, depth + 1))

        return results

    def find_control(self, hwnd: int, selector: ControlSelector) -> tuple[Any, ControlInfo]:
        root = self.attach_window(hwnd)
        matched: List[tuple[Any, ControlInfo]] = []
        queue: deque[tuple[Any, int]] = deque([(root, 0)])
        seen_ids: set[int] = set()
        visited = 0
        target_name = selector.name.strip().lower() if selector.name else None

        while queue and visited < 350:
            node, depth = queue.popleft()
            node_key = id(node)
            if node_key in seen_ids:
                continue
            seen_ids.add(node_key)
            visited += 1

            if depth > 0:
                elem_info = getattr(node, "element_info", None)
                matched_candidate = True
                if selector.automation_id:
                    try:
                        auto_id = str(getattr(elem_info, "automation_id", "") or "")
                    except Exception:
                        auto_id = ""
                    if auto_id != selector.automation_id:
                        matched_candidate = False

                if matched_candidate and selector.control_type:
                    try:
                        ctrl_type = str(getattr(elem_info, "control_type", "") or "")
                    except Exception:
                        ctrl_type = ""
                    if ctrl_type.lower() != selector.control_type.lower():
                        matched_candidate = False

                if matched_candidate and selector.class_name:
                    try:
                        cls_name = str(getattr(elem_info, "class_name", "") or "")
                        if not cls_name:
                            cls_name = str(node.class_name() or "")
                    except Exception:
                        cls_name = ""
                    if selector.class_name.lower() not in cls_name.lower():
                        matched_candidate = False

                if matched_candidate and target_name is not None:
                    try:
                        node_name = str(getattr(elem_info, "name", "") or "")
                        if not node_name:
                            node_name = str(node.window_text() or "")
                    except Exception:
                        node_name = ""
                    if target_name not in node_name.lower():
                        matched_candidate = False

                if matched_candidate:
                    try:
                        visible = bool(node.is_visible())
                    except Exception:
                        visible = True
                    if visible:
                        info = wrapper_to_control_info(node, len(matched), include_focus=False)
                        matched.append((node, info))
                        if len(matched) > selector.index:
                            return matched[selector.index]

            if depth < 8 and visited < 350:
                try:
                    children = node.children()
                except Exception:
                    children = []
                for child in children:
                    queue.append((child, depth + 1))

        raise ToolError(
            "control_not_found",
            f"No matching control on hwnd {hwnd} for selector {selector.model_dump(exclude_none=True)} via {self.backend_name}",
            retryable=True,
            details={"backend": self.backend_name, "hwnd": hwnd},
        )


class BackendFactory:
    """Factory creating UIA or Win32 pywinauto strategies."""

    @staticmethod
    def create_backend(backend: str) -> BackendStrategy:
        norm = (backend or "uia").strip().lower()
        if norm == "uia":
            return PywinautoBackendStrategy("uia")
        if norm == "win32":
            return PywinautoBackendStrategy("win32")
        raise ValueError(f"Unsupported backend: {backend}")
