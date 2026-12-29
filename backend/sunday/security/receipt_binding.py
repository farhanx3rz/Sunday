"""Action- and target-bound one-time approval receipt helpers for worker enforcement."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from sunday.tools.contracts import ToolError


def _norm_path(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        return os.path.normcase(os.path.abspath(str(Path(s).resolve(strict=False))))
    except (OSError, ValueError, TypeError):
        return os.path.normcase(s)


def canonical_approval_target(tool_id: str, arguments: Optional[Dict[str, Any]]) -> str:
    """Derive a canonical target identifier for binding an approval receipt to a specific action and target."""
    tid = str(tool_id or "").strip()
    args = dict(arguments or {})
    if args.get("_resolved_target"):
        return _norm_path(args["_resolved_target"])
    if tid in {"files.copy", "files.move"}:
        return _norm_path(args.get("destination_path") or args.get("destination") or args.get("dest") or args.get("path"))
    if tid == "files.generate_document":
        return _norm_path(args.get("output_path") or args.get("path"))
    if tid == "files.rename":
        p = str(args.get("path") or "").strip()
        nn = str(args.get("new_name") or "").strip()
        if p and nn:
            try:
                return _norm_path(Path(p).parent / nn)
            except (OSError, ValueError, TypeError):
                pass
        return _norm_path(p)
    if tid in {"files.write", "files.edit", "files.delete", "files.trash", "files.delete_directory", "files.apply_patch"}:
        return _norm_path(args.get("path"))
    if tid in {"system.run_command", "terminal.run", "terminal.write"}:
        cmd = str(args.get("command") or args.get("data") or args.get("text") or "").strip()
        cwd = _norm_path(args.get("cwd"))
        return f"{cwd}::{cmd}"
    return _norm_path(args.get("path") or args.get("url") or args.get("target") or "")


def compute_action_target_scope(tool_id: str, arguments: Optional[Dict[str, Any]]) -> str:
    """Return a 24-hex-char binding tag tying tool_id + canonical target together."""
    payload = {
        "tool_id": str(tool_id or "").strip(),
        "target": canonical_approval_target(tool_id, arguments),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def build_bound_receipt(base_receipt_or_hex: str, *, tool_id: str, arguments: Optional[Dict[str, Any]]) -> str:
    """Embed the action+target binding tag into an approval receipt string."""
    scope = compute_action_target_scope(tool_id, arguments)
    base = str(base_receipt_or_hex or "").strip()
    if "_b_" in base:
        base = base.split("_b_", 1)[0]
    return f"{base}_b_{scope}"


def parse_receipt_scope(receipt: str) -> Optional[str]:
    """Extract the 24-char action+target scope tag from a bound receipt if present."""
    raw = str(receipt or "").strip()
    if "_b_" not in raw:
        return None
    tail = raw.rsplit("_b_", 1)[1].strip().lower()
    if len(tail) == 24 and all(ch in "0123456789abcdef" for ch in tail):
        return tail
    return None


class WorkerReceiptGuard:
    """Thread-safe one-time-use & action/target scope verifier for worker-side approval receipts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._consumed: set[str] = set()

    def reset(self) -> None:
        with self._lock:
            self._consumed.clear()

    def verify_and_consume(
        self,
        receipt: Any,
        *,
        tool_id: str,
        arguments: Optional[Dict[str, Any]] = None,
        missing_code: str = "overwrite_approval_required",
        missing_message: str = "Explicit user approval receipt is required",
    ) -> None:
        rcpt = str(receipt or "").strip()
        if not rcpt:
            raise ToolError(missing_code, missing_message, retryable=False)

        with self._lock:
            if rcpt in self._consumed:
                raise ToolError(
                    "approval_receipt_reused",
                    "Approval receipt has already been consumed (one-time use only)",
                    retryable=False,
                )

            embedded_scope = parse_receipt_scope(rcpt)
            if embedded_scope is not None:
                expected_scope = compute_action_target_scope(tool_id, arguments)
                if not hmac.compare_digest(embedded_scope, expected_scope):
                    raise ToolError(
                        "approval_scope_mismatch",
                        f"Approval receipt is not bound to action '{tool_id}' and its target",
                        retryable=False,
                    )

            self._consumed.add(rcpt)


worker_receipt_guard = WorkerReceiptGuard()


def reset_worker_receipt_guard() -> None:
    worker_receipt_guard.reset()
