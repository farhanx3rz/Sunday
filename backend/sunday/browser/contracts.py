"""Phase 4 (Milestone 02G) Browser Automation schemas and contracts."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator


class BrowserPersistenceMode(str, Enum):
    EPHEMERAL = "ephemeral"
    TASK_SCOPED = "task_scoped"
    PERSISTENT_USER = "persistent_user"


class LocatorStrategy(str, Enum):
    ROLE = "role"
    LABEL = "label"
    PLACEHOLDER = "placeholder"
    TEXT = "text"
    TEST_ID = "test_id"
    ARIA_REF = "aria_ref"
    CSS = "css"
    COORDINATES = "coordinates"


class NavigationAction(str, Enum):
    GOTO = "goto"
    BACK = "back"
    FORWARD = "forward"
    RELOAD = "reload"


class ScrollDirection(str, Enum):
    UP = "up"
    DOWN = "down"
    LEFT = "left"
    RIGHT = "right"
    TOP = "top"
    BOTTOM = "bottom"


class BrowserLocator(BaseModel):
    """Semantic-first locator specification (Strategy preference: role/label -> aria -> css -> coordinates)."""

    model_config = ConfigDict(extra="forbid")

    strategy: LocatorStrategy = LocatorStrategy.ROLE
    role: Optional[str] = Field(default=None, max_length=64)
    name: Optional[str] = Field(default=None, max_length=256)
    value: Optional[str] = Field(default=None, max_length=512)
    exact: bool = False
    nth: int = Field(default=0, ge=0, le=1000)
    x: Optional[float] = Field(default=None, ge=0.0)
    y: Optional[float] = Field(default=None, ge=0.0)

    @model_validator(mode="before")
    @classmethod
    def _coerce_string_locator(cls, raw: Any) -> Any:
        if isinstance(raw, str):
            val = raw.strip()
            if not val:
                return raw
            return {"strategy": "css", "value": val[:512]}
        return raw


class ExpectedBrowserState(BaseModel):
    """Expected observable transition after a browser action (Stagehand-inspired observe-act-verify)."""

    model_config = ConfigDict(extra="forbid")

    url_contains: Optional[str] = Field(default=None, max_length=512)
    title_contains: Optional[str] = Field(default=None, max_length=256)
    text_visible: Optional[str] = Field(default=None, max_length=512)
    field_value: Optional[str] = Field(default=None, max_length=2048)
    element_checked: Optional[bool] = None
    upload_filename: Optional[str] = Field(default=None, max_length=256)


class ObservedPageState(BaseModel):
    """Authoritative environment observation returned from the PC worker browser session."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    tab_id: str
    url: str
    title: str
    dom_revision_hash: str
    observed_at: str
    interactive_count: int = 0
    untrusted_warnings: List[str] = Field(default_factory=list)


class BrowserElementMatch(BaseModel):
    """Structured descriptor of a visible interactive DOM element."""

    model_config = ConfigDict(extra="forbid")

    element_index: int
    aria_ref: str
    role: str = ""
    name: str = ""
    tag: str = ""
    input_type: str = ""
    bbox: Optional[Dict[str, float]] = None
    is_visible: bool = True
    is_enabled: bool = True
    is_sensitive_input: bool = False
    in_viewport: bool = True


class BrowserTabInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tab_id: str
    url: str
    title: str
    active: bool = False


class QuarantinedDownloadInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggested_filename: str
    staging_path: str
    size_bytes: int
    mime_type: str
    sha256: str
    safe_for_document_tools: bool
    warnings: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 14 Blueprint Section 4C Browser Tool Contracts (extra="forbid")
# ---------------------------------------------------------------------------


class BrowserOpenUrlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., min_length=1, max_length=4096)
    session_id: str = Field(default="default", min_length=1, max_length=128)
    persistence_mode: BrowserPersistenceMode = BrowserPersistenceMode.EPHEMERAL
    profile_name: Optional[str] = Field(default=None, max_length=128)
    allowed_domains: List[str] = Field(default_factory=list, max_length=64)
    allowed_internal_hosts: List[str] = Field(default_factory=list, max_length=64)
    allow_local_files: bool = False
    new_tab: bool = False
    timeout_ms: int = Field(default=15000, ge=500, le=60000)


class BrowserOpenUrlOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: ObservedPageState
    status_code: Optional[int] = None
    redirect_chain: List[str] = Field(default_factory=list)
    tabs: List[BrowserTabInfo] = Field(default_factory=list)
    site_adapter: Optional[Dict[str, Any]] = None
    handoff: Optional[Dict[str, Any]] = None
    trust_level: Literal["untrusted_web_content"] = "untrusted_web_content"
    is_authority: bool = False


class BrowserNavigateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: NavigationAction = NavigationAction.GOTO
    url: Optional[str] = Field(default=None, max_length=4096)
    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    allowed_domains: List[str] = Field(default_factory=list, max_length=64)
    allowed_internal_hosts: List[str] = Field(default_factory=list, max_length=64)
    allow_local_files: bool = False
    timeout_ms: int = Field(default=15000, ge=500, le=60000)


class BrowserNavigateOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    state: ObservedPageState
    status_code: Optional[int] = None
    redirect_chain: List[str] = Field(default_factory=list)
    site_adapter: Optional[Dict[str, Any]] = None
    handoff: Optional[Dict[str, Any]] = None
    trust_level: Literal["untrusted_web_content"] = "untrusted_web_content"
    is_authority: bool = False


class BrowserPageSummaryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    max_text_chars: int = Field(default=8000, ge=100, le=50000)
    max_elements: int = Field(default=80, ge=1, le=300)


class BrowserPageSummaryOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: ObservedPageState
    visible_text: str
    headings: List[str] = Field(default_factory=list)
    interactive_elements: List[BrowserElementMatch] = Field(default_factory=list)
    compact_elements: List[str] = Field(default_factory=list)
    hidden_injection_warnings: List[str] = Field(default_factory=list)
    handoff: Optional[Dict[str, Any]] = None
    trust_level: Literal["untrusted_web_content"] = "untrusted_web_content"
    is_authority: bool = False


class BrowserAccessibilityTreeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    max_nodes: int = Field(default=200, ge=1, le=1000)


class BrowserAccessibilityTreeOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: ObservedPageState
    aria_snapshot: str
    nodes: List[Dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False
    trust_level: Literal["untrusted_web_content"] = "untrusted_web_content"
    is_authority: bool = False


class BrowserFindElementInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    locator: BrowserLocator
    max_matches: int = Field(default=10, ge=1, le=50)


class BrowserFindElementOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: ObservedPageState
    found: bool
    match_count: int
    matches: List[BrowserElementMatch] = Field(default_factory=list)


class BrowserClickInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    locator: BrowserLocator
    expected_state_hash: Optional[str] = Field(default=None, max_length=64)
    expected_state: Optional[ExpectedBrowserState] = None
    is_submit_or_external: bool = False
    is_login_or_account_action: bool = False
    timeout_ms: int = Field(default=10000, ge=500, le=60000)


class BrowserClickOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clicked: bool
    strategy_used: str
    pre_state_hash: str
    state: ObservedPageState
    verified: bool
    verification_details: str = ""
    tabs: List[BrowserTabInfo] = Field(default_factory=list)
    recovered_via: Optional[str] = None
    site_adapter: Optional[Dict[str, Any]] = None
    handoff: Optional[Dict[str, Any]] = None


class BrowserFillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    locator: BrowserLocator
    value: str = Field(..., max_length=32768)
    clear_first: bool = True
    submit: bool = False
    is_sensitive_field: bool = False
    is_login_or_account_action: bool = False
    expected_state_hash: Optional[str] = Field(default=None, max_length=64)
    timeout_ms: int = Field(default=10000, ge=500, le=60000)


class BrowserFillOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filled: bool
    strategy_used: str
    verified_value_length: int
    value_matches: bool
    masked: bool
    redacted_value: str
    state: ObservedPageState
    verified: bool
    handoff: Optional[Dict[str, Any]] = None


class BrowserSelectOptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    locator: BrowserLocator
    value: Optional[str] = Field(default=None, max_length=512)
    label: Optional[str] = Field(default=None, max_length=512)
    index: Optional[int] = Field(default=None, ge=0, le=10000)
    expected_state_hash: Optional[str] = Field(default=None, max_length=64)
    timeout_ms: int = Field(default=10000, ge=500, le=60000)


class BrowserSelectOptionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selected: bool
    selected_values: List[str] = Field(default_factory=list)
    state: ObservedPageState
    verified: bool


class BrowserScrollInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    direction: ScrollDirection = ScrollDirection.DOWN
    amount_px: int = Field(default=600, ge=0, le=20000)
    locator: Optional[BrowserLocator] = None


class BrowserScrollOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scrolled: bool
    scroll_x: int
    scroll_y: int
    state: ObservedPageState


class BrowserSwitchTabInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    tab_index: Optional[int] = Field(default=None, ge=0, le=200)
    title_contains: Optional[str] = Field(default=None, max_length=256)
    url_contains: Optional[str] = Field(default=None, max_length=512)
    close_current: bool = False


class BrowserSwitchTabOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    switched: bool
    active_tab_id: str
    tabs: List[BrowserTabInfo] = Field(default_factory=list)
    state: ObservedPageState


class BrowserDownloadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    locator: BrowserLocator
    max_bytes: int = Field(default=25 * 1024 * 1024, ge=1, le=200 * 1024 * 1024)
    allowed_extensions: List[str] = Field(default_factory=list, max_length=64)
    timeout_ms: int = Field(default=20000, ge=500, le=60000)


class BrowserDownloadOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    downloaded: bool
    download: QuarantinedDownloadInfo
    state: ObservedPageState
    verified: bool


class BrowserUploadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    locator: BrowserLocator
    file_path: str = Field(..., min_length=1, max_length=1024)
    expected_state_hash: Optional[str] = Field(default=None, max_length=64)
    timeout_ms: int = Field(default=10000, ge=500, le=60000)


class BrowserUploadOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uploaded: bool
    bound_file_path: str
    uploaded_filename: str
    state: ObservedPageState
    verified: bool


class BrowserScreenshotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    full_page: bool = False
    locator: Optional[BrowserLocator] = None


class BrowserScreenshotOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_id: str
    local_path: str
    width: int
    height: int
    device_pixel_ratio: float
    image_sha256: str
    captured_at: str
    state: ObservedPageState


class BrowserExtractDataInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=128)
    tab_id: Optional[str] = Field(default=None, max_length=128)
    mode: Literal["tables", "links", "headings", "fields", "all"] = "all"
    field_selectors: Dict[str, str] = Field(default_factory=dict, max_length=32)
    max_items: int = Field(default=100, ge=1, le=2000)
    max_pages: int = Field(default=1, ge=1, le=60)


class BrowserExtractDataOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: ObservedPageState
    source_url: str
    extracted_at: str
    tables: List[List[List[str]]] = Field(default_factory=list)
    links: List[Dict[str, str]] = Field(default_factory=list)
    headings: List[Dict[str, str]] = Field(default_factory=list)
    fields: Dict[str, str] = Field(default_factory=dict)
    items: List[Dict[str, Any]] = Field(default_factory=list)
    pagination: Optional[Dict[str, Any]] = None
    pages_crawled: int = 1
    trust_level: Literal["untrusted_web_content"] = "untrusted_web_content"
    is_authority: bool = False
    untrusted_warnings: List[str] = Field(default_factory=list)
