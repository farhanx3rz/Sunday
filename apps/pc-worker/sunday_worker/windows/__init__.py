"""PC Device Worker Phase 5 Windows Desktop UIA/Win32 Runtime."""

from .application_profiles import ApplicationProfile, resolve_application_profile
from .desktop import LocalWindowsDesktopAdapter
from .focus import FocusGuard
from .processes import is_process_elevated, list_processes
from .uia import BackendFactory, BackendStrategy
from .windows import Win32WindowDriver, compute_binding_token, verify_window_binding

__all__ = [
    "ApplicationProfile",
    "BackendFactory",
    "BackendStrategy",
    "FocusGuard",
    "LocalWindowsDesktopAdapter",
    "Win32WindowDriver",
    "compute_binding_token",
    "is_process_elevated",
    "list_processes",
    "resolve_application_profile",
    "verify_window_binding",
]
