"""Cloud-side post-action verification for Phase 5 Windows Desktop Automation."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


class DesktopActionVerifier:
    """Validates interactive session, target-window binding, focus preservation, and state evidence."""

    @staticmethod
    def verify_result(tool_id: str, output: Dict[str, Any], *, expected_hwnd: int | None = None) -> Tuple[bool, List[str]]:
        issues: List[str] = []
        if output.get("focus_lost") is True:
            issues.append(f"{tool_id}: unexpected focus change aborted action")

        state = output.get("state")
        if tool_id not in {"desktop.list_processes", "desktop.list_windows", "desktop.capture_screenshot"}:
            if not isinstance(state, dict) or not state.get("state_hash"):
                issues.append(f"{tool_id}: missing observed desktop state snapshot")
            else:
                if state.get("interactive_session") is False or state.get("session_id") == 0:
                    issues.append(f"{tool_id}: executed outside interactive user session")
                win = state.get("window") or {}
                if expected_hwnd is not None and win.get("hwnd") != expected_hwnd:
                    issues.append(
                        f"{tool_id}: bound hwnd mismatch (expected {expected_hwnd}, got {win.get('hwnd')})"
                    )

        if tool_id == "desktop.fill_control":
            if output.get("masked") and output.get("redacted_value") not in {"***", "[REDACTED]"}:
                issues.append("desktop.fill_control: sensitive text was not masked")
            if not output.get("verified", False):
                issues.append("desktop.fill_control: post-fill control value check failed")

        if tool_id == "desktop.click_control":
            if output.get("method_used") == "coordinates":
                issues.append("desktop.click_control: coordinate fallback used (check accessibility coverage)")

        return len(issues) == 0, issues

    @staticmethod
    def verify_post_action_value(
        expected_value: str,
        observed_state: Dict[str, Any],
        *,
        control_alias: str | None = None,
    ) -> Tuple[bool, str]:
        """Verify an observed desktop UIA/control state contains the expected value after an action."""
        blob = " ".join(
            str(observed_state.get(k) or "")
            for k in ("value", "text", "cell_value", "formula_bar", "active_text", "title")
        )
        if expected_value and expected_value in blob:
            label = control_alias or "control"
            return True, f"Verified '{expected_value}' in {label} post-action state"
        return False, f"Expected value '{expected_value}' not found in post-action state"

    @staticmethod
    def verify_office_document_roundtrip(path: str, expected_tokens: List[str]) -> Tuple[bool, List[str]]:
        """Reopen an Office/spreadsheet output artifact and confirm expected tokens persisted."""
        from pathlib import Path

        p = Path(path)
        if not p.exists() or not p.is_file():
            return False, [f"Office artifact missing: {p}"]
        raw = p.read_bytes()
        text = raw.decode("utf-8", errors="ignore")
        missing = [tok for tok in expected_tokens if tok not in text]
        return len(missing) == 0, [f"Missing expected token: {m}" for m in missing]
