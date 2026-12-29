"""Phase 5 (Milestone 02H) Windows Desktop Automation schemas and contracts."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class AutomationBackend(str, Enum):
    AUTO = "auto"
    UIA = "uia"
    WIN32 = "win32"


class ControlScrollDirection(str, Enum):
    UP = "up"
    DOWN = "down"
    LEFT = "left"
    RIGHT = "right"


class DialogAction(str, Enum):
    INSPECT = "inspect"
    OPEN_FILE = "open_file"
    SAVE_FILE = "save_file"
    CLICK_BUTTON = "click_button"
    CANCEL = "cancel"


class WindowRect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


class ProcessInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pid: int
    name: str
    exe_path: str = ""
    username: str = ""
    is_elevated: Optional[bool] = None
    memory_mb: float = 0.0


class WindowIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    title: str
    class_name: str
    pid: int
    process_name: str
    process_path: str = ""
    is_visible: bool = True
    is_enabled: bool = True
    is_foreground: bool = False
    is_elevated: bool = False
    rect: WindowRect
    backend: str = "uia"
    binding_token: str = ""


class ControlSelector(BaseModel):
    """Semantic-first Windows control selector (UIA automation_id / name / control_type before coords)."""

    model_config = ConfigDict(extra="forbid")

    automation_id: Optional[str] = Field(default=None, max_length=256)
    name: Optional[str] = Field(default=None, max_length=512)
    control_type: Optional[str] = Field(default=None, max_length=64)
    class_name: Optional[str] = Field(default=None, max_length=128)
    index: int = Field(default=0, ge=0, le=1000)
    fallback_x: Optional[int] = Field(default=None)
    fallback_y: Optional[int] = Field(default=None)


class ControlInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    control_index: int
    automation_id: str = ""
    name: str = ""
    control_type: str = ""
    class_name: str = ""
    is_enabled: bool = True
    is_visible: bool = True
    is_password: bool = False
    has_keyboard_focus: bool = False
    value_preview: str = ""
    rect: Optional[WindowRect] = None


class TextFocusInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available: bool = False
    is_editable_text: bool = False
    is_writable: bool = False
    is_password: bool = False
    control_type: str = ""
    automation_id: str = ""
    name: str = ""
    rect: Optional[WindowRect] = None
    source: str = "none"


class PointTargetInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["desktop", "explorer_folder", "app", "none"] = "none"
    hit_hwnd: int = 0
    root_hwnd: int = 0
    pid: int = 0
    process_name: str = ""
    class_name: str = ""
    title: str = ""
    folder_path: Optional[str] = None


class DesktopStateSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window: WindowIdentity
    foreground_hwnd: int
    session_id: Optional[int] = None
    interactive_session: bool = True
    control_count: int = 0
    state_hash: str
    observed_at: str
    active_dialog_title: Optional[str] = None
    cursor_shape: str = "default"
    secure_desktop_active: bool = False
    text_focus: Optional[TextFocusInfo] = None


class AppProfileSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app_id: str
    process_names: List[str]
    preferred_backend: str
    compatibility: Literal["profiled", "generic_uia_best_effort"]
    notes: str = ""


# ---------------------------------------------------------------------------
# 12 Phase 5 Windows Desktop Automation Tool Contracts (extra="forbid")
# ---------------------------------------------------------------------------


class ListProcessesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name_filter: Optional[str] = Field(default=None, max_length=128)
    limit: int = Field(default=100, ge=1, le=500)


class ListProcessesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    processes: List[ProcessInfo] = Field(default_factory=list)
    total_count: int


class ListWindowsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title_contains: Optional[str] = Field(default=None, max_length=256)
    process_name: Optional[str] = Field(default=None, max_length=128)
    include_invisible: bool = False
    limit: int = Field(default=100, ge=1, le=500)


class ListWindowsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: Optional[int] = None
    interactive_session: bool = True
    foreground_hwnd: int = 0
    windows: List[WindowIdentity] = Field(default_factory=list)
    total_count: int


class InspectWindowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: Optional[int] = None
    title_contains: Optional[str] = Field(default=None, max_length=256)
    process_name: Optional[str] = Field(default=None, max_length=128)
    backend: AutomationBackend = AutomationBackend.AUTO
    max_depth: int = Field(default=5, ge=1, le=12)
    max_controls: int = Field(default=120, ge=1, le=400)


class InspectWindowOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window: WindowIdentity
    app_profile: AppProfileSummary
    controls: List[ControlInfo] = Field(default_factory=list)
    compact_controls: List[str] = Field(default_factory=list)
    state: DesktopStateSnapshot


class FocusWindowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    expected_title_contains: Optional[str] = Field(default=None, max_length=256)
    binding_token: Optional[str] = Field(default=None, max_length=64)


class FocusWindowOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    focused: bool
    focus_lost: bool = False
    window: WindowIdentity
    compact_controls: List[str] = Field(default_factory=list)
    state: DesktopStateSnapshot


class ReadControlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    selector: ControlSelector
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    binding_token: Optional[str] = Field(default=None, max_length=64)
    backend: AutomationBackend = AutomationBackend.AUTO
    fast_mode: bool = False


class ReadControlOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    control: ControlInfo
    text_value: str
    window: WindowIdentity
    compact_controls: List[str] = Field(default_factory=list)
    state: DesktopStateSnapshot


class ClickControlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    selector: ControlSelector
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    expected_title_contains: Optional[str] = Field(default=None, max_length=256)
    binding_token: Optional[str] = Field(default=None, max_length=64)
    backend: AutomationBackend = AutomationBackend.AUTO
    fast_mode: bool = False
    allow_coordinate_fallback: bool = False
    is_external_or_destructive: bool = False
    double_click: bool = False


class ClickControlOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clicked: bool
    method_used: str
    focus_lost: bool = False
    pre_state_hash: str
    compact_controls: List[str] = Field(default_factory=list)
    state: DesktopStateSnapshot
    state_changed: bool
    verified: bool


class FillControlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    selector: ControlSelector
    text: str = Field(..., max_length=32768)
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    expected_title_contains: Optional[str] = Field(default=None, max_length=256)
    binding_token: Optional[str] = Field(default=None, max_length=64)
    backend: AutomationBackend = AutomationBackend.AUTO
    fast_mode: bool = False
    is_sensitive_input: bool = False
    verified_field: bool = False
    is_external_or_destructive: bool = False
    fast_mode: bool = False


class FillControlOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filled: bool
    method_used: str
    focus_lost: bool = False
    verified_length: int
    masked: bool
    redacted_value: str
    compact_controls: List[str] = Field(default_factory=list)
    state: DesktopStateSnapshot
    verified: bool


class SendKeysInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    binding_token: str = Field(..., min_length=8, max_length=64)
    keys: str = Field(..., min_length=1, max_length=512)
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    expected_title_contains: Optional[str] = Field(default=None, max_length=256)
    is_shortcut: bool = True
    verified_field: bool = False
    fast_mode: bool = False


class SendKeysOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sent: bool
    focus_lost: bool = False
    window: WindowIdentity
    compact_controls: List[str] = Field(default_factory=list)
    state: DesktopStateSnapshot
    verified: bool


class ScrollControlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    selector: Optional[ControlSelector] = None
    direction: ControlScrollDirection = ControlScrollDirection.DOWN
    amount: int = Field(default=3, ge=1, le=50)
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    binding_token: Optional[str] = Field(default=None, max_length=64)
    backend: AutomationBackend = AutomationBackend.AUTO
    fast_mode: bool = False


class ScrollControlOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scrolled: bool
    direction: str
    compact_controls: List[str] = Field(default_factory=list)
    state: DesktopStateSnapshot


class HandleDialogInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    action: DialogAction = DialogAction.INSPECT
    file_path: Optional[str] = Field(default=None, max_length=1024)
    button_name: Optional[str] = Field(default=None, max_length=128)
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    binding_token: Optional[str] = Field(default=None, max_length=64)
    is_external_or_destructive: bool = False


class HandleDialogOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handled: bool
    dialog_title: str
    dialog_hwnd: int
    action: str
    available_buttons: List[str] = Field(default_factory=list)
    bound_file_path: Optional[str] = None
    compact_controls: List[str] = Field(default_factory=list)
    state: DesktopStateSnapshot


class DesktopScreenshotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: Optional[int] = None
    include_full_desktop: bool = False


class DesktopScreenshotOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_id: str
    local_path: str
    hwnd: Optional[int] = None
    width: int
    height: int
    dpi_scale: float
    image_sha256: str
    captured_at: str
    cursor_shape: str = "default"
    capture_backend: str = "mss"


class ObserveDesktopStateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    binding_token: Optional[str] = Field(default=None, max_length=64)
    backend: AutomationBackend = AutomationBackend.AUTO
    fast_mode: bool = False


class ObserveDesktopStateOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    compact_controls: List[str] = Field(default_factory=list)
    state: DesktopStateSnapshot
    controls: List[ControlInfo] = Field(default_factory=list)


class LaunchAppInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app: str = Field(..., min_length=1, max_length=512)
    args: List[str] = Field(default_factory=list, max_length=32)
    cwd: Optional[str] = Field(default=None, max_length=512)
    wait_for_window_seconds: float = Field(default=5.0, ge=0.0, le=30.0)
    expected_title_contains: Optional[str] = Field(default=None, max_length=256)


class LaunchAppOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    launched: bool
    pid: int
    process_name: str
    executable: str
    hwnd: Optional[int] = None
    window: Optional[WindowIdentity] = None
    binding_token: Optional[str] = None
    state: Optional[DesktopStateSnapshot] = None
