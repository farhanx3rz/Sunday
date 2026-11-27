"""Curated Windows application profiles for reliable backend selection and control hints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from sunday.desktop.contracts import AppProfileSummary


@dataclass(frozen=True)
class ApplicationProfile:
    app_id: str
    process_names: tuple[str, ...]
    preferred_backend: str  # "uia" | "win32"
    compatibility: str  # "profiled" | "generic_uia_best_effort"
    common_control_aliases: Dict[str, Dict[str, str]] = field(default_factory=dict)
    fallback_chain: tuple[str, ...] = ("uia", "win32", "keyboard", "visual_grounding")
    notes: str = ""

    def to_summary(self) -> AppProfileSummary:
        return AppProfileSummary(
            app_id=self.app_id,
            process_names=list(self.process_names),
            preferred_backend=self.preferred_backend,
            compatibility=(
                "profiled" if self.compatibility == "profiled" else "generic_uia_best_effort"
            ),
            notes=self.notes,
        )


DEFAULT_APPLICATION_PROFILES: tuple[ApplicationProfile, ...] = (
    ApplicationProfile(
        app_id="windows_explorer",
        process_names=("explorer.exe",),
        preferred_backend="uia",
        compatibility="profiled",
        common_control_aliases={
            "address_bar": {"control_type": "Edit", "name": "Address"},
            "search_box": {"control_type": "Edit", "name": "Search"},
        },
        notes="File Explorer uses modern Windows UIA; custom shell views may vary by OS build.",
    ),
    ApplicationProfile(
        app_id="notepad",
        process_names=("notepad.exe",),
        preferred_backend="uia",
        compatibility="profiled",
        common_control_aliases={
            "editor": {"control_type": "Document"},
            "edit_legacy": {"control_type": "Edit"},
        },
        notes="Windows 11 Notepad exposes RichEdit/Document via UIA; classic Notepad also supports Win32 Edit.",
    ),
    ApplicationProfile(
        app_id="chromium_browser",
        process_names=("msedge.exe", "chrome.exe"),
        preferred_backend="uia",
        compatibility="profiled",
        common_control_aliases={
            "address_bar": {"control_type": "Edit", "name": "Address and search bar"},
        },
        notes="Prefer Phase 4 browser.* Playwright tools for web DOM tasks; UIA supports browser chrome and native dialogs.",
    ),
    ApplicationProfile(
        app_id="vscode",
        process_names=("code.exe",),
        preferred_backend="uia",
        compatibility="profiled",
        common_control_aliases={
            "command_palette": {"shortcut": "Ctrl+Shift+P"},
            "quick_open": {"shortcut": "Ctrl+P"},
            "terminal_toggle": {"shortcut": "Ctrl+`"},
        },
        notes="Electron/Chromium UIA accessibility tree with keyboard palette & visual grounding fallback.",
    ),
    ApplicationProfile(
        app_id="windows_terminal",
        process_names=("windowsterminal.exe", "powershell.exe", "pwsh.exe", "cmd.exe"),
        preferred_backend="uia",
        compatibility="profiled",
        common_control_aliases={
            "terminal_input": {"control_type": "Document"},
            "new_tab": {"shortcut": "Ctrl+Shift+T"},
        },
        notes="Windows Terminal / PowerShell host supporting UIA text pattern + keyboard fallback.",
    ),
    ApplicationProfile(
        app_id="windows_dialog_host",
        process_names=("python.exe", "pythonw.exe", "tk", "calc.exe", "calculatorapp.exe"),
        preferred_backend="uia",
        compatibility="profiled",
        notes="Tkinter/Win32 and UWP standard controls work reliably via UIA with Win32 fallback.",
    ),
    ApplicationProfile(
        app_id="microsoft_office",
        process_names=("winword.exe", "excel.exe", "powerpnt.exe"),
        preferred_backend="uia",
        compatibility="profiled",
        common_control_aliases={
            "name_box": {"control_type": "Edit", "name": "Name Box"},
            "formula_bar": {"control_type": "Edit", "name": "Formula Bar"},
            "sheet_grid": {"control_type": "DataGrid"},
            "document_canvas": {"control_type": "Document"},
        },
        notes="Prefer files.parse_document/generate_document for bulk file I/O; UIA drives Name Box, Formula Bar, and Ribbon with post-action state check.",
    ),
)


def resolve_application_profile(process_name: str) -> ApplicationProfile:
    norm = (process_name or "").strip().lower()
    for profile in DEFAULT_APPLICATION_PROFILES:
        if norm in profile.process_names:
            return profile
    return ApplicationProfile(
        app_id="generic_windows_app",
        process_names=(norm,) if norm else (),
        preferred_backend="uia",
        compatibility="generic_uia_best_effort",
        notes="Unprofiled application: using UIA best-effort with Win32 fallback; custom-drawn controls may have limited accessibility.",
    )
