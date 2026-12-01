"""Security audit logging for Sunday.

Structured logging of security-relevant events without exposing sensitive data.
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional

audit_logger = logging.getLogger("sunday.audit")

_SENSITIVE_FIELD_EXACT = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "authorization",
        "cookie",
        "cookies",
        "private_key",
        "credential",
        "credentials",
        "client_secret",
    }
)
_SENSITIVE_FIELD_SUFFIXES = (
    "_password",
    "_passwd",
    "_secret",
    "_api_key",
    "_apikey",
    "_access_token",
    "_refresh_token",
    "_private_key",
)
_BASE64_KEY_NAMES = frozenset({"base64_png", "cropped_image_b64", "image_base64", "screenshot_b64"})


def redact_secrets(value: Optional[str]) -> Optional[str]:
    """Redact sensitive tokens and API keys from logs or persisted text."""
    if not value:
        return value

    # Redact Bearer tokens (exact single token)
    if value.startswith("Bearer ") and len(value) > 15 and " " not in value[7:]:
        token_part = value[7:]
        if len(token_part) > 12:
            return "Bearer " + token_part[:8] + "..." + token_part[-4:]
        return "Bearer ***REDACTED***"

    # Redact standalone exact API tokens across common providers
    if " " not in value and (
        ((value.startswith("sk-") or value.startswith("xai-")) and len(value) >= 20)
        or (value.startswith("AIza") and len(value) >= 24)
        or (value.startswith(("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_")) and len(value) >= 20)
        or (value.startswith("AKIA") and len(value) == 20)
        or (re.fullmatch(r"xox[baprs]-[A-Za-z0-9-]{10,}", value) is not None)
        or (re.fullmatch(r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", value) is not None)
    ):
        return value[:11] + "..." + value[-4:] if (value.startswith(("sk-", "xai-")) and len(value) > 15) else "***REDACTED***"

    # Short isolated values that might be secret names/tokens
    if len(value) < 20 and ("key" in value.lower() or "secret" in value.lower() or "token" in value.lower()) and " " not in value:
        return "***REDACTED***"

    # Redact generic isolated tokens
    if "token" in value.lower() and len(value) >= 20 and " " not in value:
        return value[:8] + "..." + value[-4:] if len(value) > 12 else "***REDACTED***"

    # Redact embedded tokens/secrets inside free text
    result = value
    result = re.sub(r"Bearer\s+[A-Za-z0-9_\-\.]{8,}", "Bearer ***REDACTED***", result)
    result = re.sub(r"(?:sk|xai)-[A-Za-z0-9_\-\.]{6,}", "***REDACTED***", result)
    result = re.sub(r"\bAIza[A-Za-z0-9_-]{20,}", "***REDACTED***", result)
    result = re.sub(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}", "***REDACTED***", result)
    result = re.sub(r"\bgithub_pat_[A-Za-z0-9_]{20,}", "***REDACTED***", result)
    result = re.sub(r"\bAKIA[0-9A-Z]{16}\b", "***REDACTED***", result)
    result = re.sub(r"\bxox[baprs]-[A-Za-z0-9-]{10,}", "***REDACTED***", result)
    result = re.sub(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", "***REDACTED***", result)
    result = re.sub(r"(api_key|secret|password|token)\s*=\s*[A-Za-z0-9_\-\.]+", r"\1=***REDACTED***", result, flags=re.IGNORECASE)

    return result


def _is_sensitive_key(key: str) -> bool:
    kl = str(key).strip().lower()
    return kl in _SENSITIVE_FIELD_EXACT or kl.endswith(_SENSITIVE_FIELD_SUFFIXES)


def _looks_like_password_target(spec: Any) -> bool:
    if spec is None:
        return False
    text = json.dumps(spec, sort_keys=True, default=str).lower() if not isinstance(spec, str) else spec.lower()
    return any(tok in text for tok in ("password", "passwd", "secret", "token", "pin"))


def sanitize_sensitive_payload(
    payload: Any,
    *,
    tool_id: Optional[str] = None,
    redact_base64: bool = True,
    max_str_chars: int = 8000,
) -> Any:
    """Recursively redact secrets, password-field values, and oversized image base64 blobs."""
    if payload is None or isinstance(payload, (bool, int, float)):
        return payload

    if isinstance(payload, str):
        if redact_base64 and payload.startswith("data:image/") and ";base64," in payload:
            return f"<redacted_base64:{len(payload)}_chars>"
        cleaned = redact_secrets(payload) or ""
        if max_str_chars > 0 and len(cleaned) > max_str_chars:
            return f"{cleaned[:max_str_chars]}... [truncated:{len(cleaned)}_chars]"
        return cleaned

    if isinstance(payload, dict):
        raw_tid = (
            payload.get("tool_id")
            or payload.get("tool")
            or payload.get("tool_name")
            or payload.get("action")
        )
        effective_tool_id = str(raw_tid).strip() if isinstance(raw_tid, str) and raw_tid.strip() else tool_id
        is_browser_fill_secret = (
            effective_tool_id == "browser.fill"
            and (
                bool(payload.get("masked"))
                or bool(payload.get("is_login_or_account_action"))
                or _looks_like_password_target(payload.get("locator"))
            )
        )
        is_desktop_fill_secret = effective_tool_id == "desktop.fill_control" and (
            _looks_like_password_target(payload.get("selector"))
            or _looks_like_password_target(payload.get("control"))
        )
        out: Dict[Any, Any] = {}
        for k, v in payload.items():
            k_str = str(k)
            k_lower = k_str.strip().lower()
            if _is_sensitive_key(k_str):
                out[k] = "***REDACTED***" if v not in (None, "") else v
                continue
            if is_browser_fill_secret and k_lower == "value" and v not in (None, ""):
                out[k] = "***REDACTED***"
                continue
            if is_desktop_fill_secret and k_lower == "text" and v not in (None, ""):
                out[k] = "***REDACTED***"
                continue
            if redact_base64 and isinstance(v, str) and (
                k_lower in _BASE64_KEY_NAMES
                or (("b64" in k_lower or "base64" in k_lower or "image" in k_lower) and len(v) > 2048)
            ):
                out[k] = f"<redacted_base64:{len(v)}_chars>" if v else v
                continue
            out[k] = sanitize_sensitive_payload(
                v,
                tool_id=effective_tool_id,
                redact_base64=redact_base64,
                max_str_chars=max_str_chars,
            )
        return out

    if isinstance(payload, (list, tuple)):
        return [
            sanitize_sensitive_payload(
                item,
                tool_id=tool_id,
                redact_base64=redact_base64,
                max_str_chars=max_str_chars,
            )
            for item in payload
        ]

    return redact_secrets(str(payload))


class AuditEventType(str, Enum):
    """Types of security audit events."""

    AUTH_SUCCESS = "auth.success"
    AUTH_FAILURE = "auth.failure"
    TOKEN_INVALID = "token.invalid"
    TOKEN_EXPIRED = "token.expired"
    TOKEN_REVOKED = "token.revoked"
    TOKEN_ROTATED = "token.rotated"
    TOKEN_GENERATED = "token.generated"
    UNAUTHORIZED_REQUEST = "request.unauthorized"
    WS_AUTH_FAILURE = "ws.auth_failure"
    WS_REJECTED = "ws.rejected"
    WS_MESSAGE_INVALID = "ws.message_invalid"
    WS_MESSAGE_TOO_LARGE = "ws.message_too_large"
    ORIGIN_REJECTED = "origin.rejected"
    CORS_VIOLATION = "cors.violation"
    CONFIG_CHANGED = "config.changed"
    SECRET_ACCESSED = "secret.accessed"


@dataclass
class AuditEvent:
    """Structured audit event."""

    event_type: AuditEventType
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    actor: Optional[str] = None
    target: Optional[str] = None
    action: str = ""
    outcome: str = ""
    details: Dict[str, Any] = field(default_factory=dict)
    request_id: Optional[str] = None
    client_ip: Optional[str] = None
    user_agent: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for logging."""
        return {
            "event_type": self.event_type.value,
            "timestamp": self.timestamp.isoformat(),
            "actor": self.actor,
            "target": self.target,
            "action": self.action,
            "outcome": self.outcome,
            "details": self._redact_details(self.details),
            "request_id": self.request_id,
            "client_ip": self.client_ip,
            "user_agent": self.user_agent,
        }

    def _redact_details(self, details: Dict[str, Any]) -> Dict[str, Any]:
        """Redact sensitive values from details."""
        redacted = {}
        for key, value in details.items():
            if isinstance(value, str):
                redacted[key] = redact_secrets(value)
            elif isinstance(value, dict):
                redacted[key] = self._redact_details(value)
            elif isinstance(value, list):
                redacted[key] = [
                    redact_secrets(item) if isinstance(item, str) else item for item in value
                ]
            else:
                redacted[key] = value
        return redacted

    def log(self) -> None:
        """Log the audit event as structured JSON."""
        audit_logger.info(json.dumps(self.to_dict()))


def log_auth_success(
    token_name: str,
    request_id: Optional[str] = None,
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> None:
    """Log successful authentication."""
    event = AuditEvent(
        event_type=AuditEventType.AUTH_SUCCESS,
        actor=token_name,
        action="authenticate",
        outcome="success",
        details={"token_name": token_name},
        request_id=request_id,
        client_ip=client_ip,
        user_agent=user_agent,
    )
    event.log()


def log_auth_failure(
    reason: str,
    token_preview: Optional[str] = None,
    request_id: Optional[str] = None,
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> None:
    """Log failed authentication attempt."""
    event = AuditEvent(
        event_type=AuditEventType.AUTH_FAILURE,
        action="authenticate",
        outcome="failure",
        details={
            "reason": reason,
            "token_preview": redact_secrets(token_preview) if token_preview else None,
        },
        request_id=request_id,
        client_ip=client_ip,
        user_agent=user_agent,
    )
    event.log()


def log_token_invalid(
    token_preview: Optional[str] = None,
    request_id: Optional[str] = None,
    client_ip: Optional[str] = None,
) -> None:
    """Log invalid token attempt."""
    event = AuditEvent(
        event_type=AuditEventType.TOKEN_INVALID,
        action="validate_token",
        outcome="failure",
        details={"token_preview": redact_secrets(token_preview) if token_preview else None},
        request_id=request_id,
        client_ip=client_ip,
    )
    event.log()


def log_token_expired(
    token_name: Optional[str] = None,
    request_id: Optional[str] = None,
    client_ip: Optional[str] = None,
) -> None:
    """Log expired token attempt."""
    event = AuditEvent(
        event_type=AuditEventType.TOKEN_EXPIRED,
        actor=token_name,
        action="validate_token",
        outcome="failure",
        details={"token_name": token_name, "reason": "expired"},
        request_id=request_id,
        client_ip=client_ip,
    )
    event.log()


def log_token_revoked(
    token_name: str,
    request_id: Optional[str] = None,
) -> None:
    """Log token revocation."""
    event = AuditEvent(
        event_type=AuditEventType.TOKEN_REVOKED,
        actor=token_name,
        action="revoke_token",
        outcome="success",
        details={"token_name": token_name},
        request_id=request_id,
    )
    event.log()


def log_token_rotated(
    old_token_name: str,
    new_token_name: str,
    request_id: Optional[str] = None,
) -> None:
    """Log token rotation."""
    event = AuditEvent(
        event_type=AuditEventType.TOKEN_ROTATED,
        actor=old_token_name,
        action="rotate_token",
        outcome="success",
        details={"old_token_name": old_token_name, "new_token_name": new_token_name},
        request_id=request_id,
    )
    event.log()


def log_token_generated(
    token_name: str,
    expires_at: Optional[float] = None,
    request_id: Optional[str] = None,
) -> None:
    """Log token generation."""
    event = AuditEvent(
        event_type=AuditEventType.TOKEN_GENERATED,
        actor=token_name,
        action="generate_token",
        outcome="success",
        details={"token_name": token_name, "expires_at": expires_at},
        request_id=request_id,
    )
    event.log()


def log_unauthorized_request(
    path: str,
    method: str,
    request_id: Optional[str] = None,
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> None:
    """Log unauthorized API request."""
    event = AuditEvent(
        event_type=AuditEventType.UNAUTHORIZED_REQUEST,
        action=f"{method} {path}",
        outcome="rejected",
        details={"path": path, "method": method},
        request_id=request_id,
        client_ip=client_ip,
        user_agent=user_agent,
    )
    event.log()


def log_ws_auth_failure(
    reason: str,
    request_id: Optional[str] = None,
    client_ip: Optional[str] = None,
) -> None:
    """Log WebSocket authentication failure."""
    event = AuditEvent(
        event_type=AuditEventType.WS_AUTH_FAILURE,
        action="websocket_connect",
        outcome="rejected",
        details={"reason": reason},
        request_id=request_id,
        client_ip=client_ip,
    )
    event.log()


def log_ws_rejected(
    reason: str,
    request_id: Optional[str] = None,
    client_ip: Optional[str] = None,
) -> None:
    """Log WebSocket connection rejection."""
    event = AuditEvent(
        event_type=AuditEventType.WS_REJECTED,
        action="websocket_connect",
        outcome="rejected",
        details={"reason": reason},
        request_id=request_id,
        client_ip=client_ip,
    )
    event.log()


def log_ws_message_invalid(
    message_type: Optional[str] = None,
    request_id: Optional[str] = None,
) -> None:
    """Log invalid WebSocket message."""
    event = AuditEvent(
        event_type=AuditEventType.WS_MESSAGE_INVALID,
        action="websocket_message",
        outcome="rejected",
        details={"message_type": message_type},
        request_id=request_id,
    )
    event.log()


def log_ws_message_too_large(
    size: int,
    request_id: Optional[str] = None,
) -> None:
    """Log oversized WebSocket message."""
    event = AuditEvent(
        event_type=AuditEventType.WS_MESSAGE_TOO_LARGE,
        action="websocket_message",
        outcome="rejected",
        details={"size_bytes": size, "max_bytes": 1024 * 1024},
        request_id=request_id,
    )
    event.log()


def log_origin_rejected(
    origin: str,
    path: str,
    request_id: Optional[str] = None,
) -> None:
    """Log rejected origin."""
    event = AuditEvent(
        event_type=AuditEventType.ORIGIN_REJECTED,
        action="check_origin",
        outcome="rejected",
        details={"origin": origin, "path": path},
        request_id=request_id,
    )
    event.log()


def log_cors_violation(
    origin: str,
    path: str,
    request_id: Optional[str] = None,
) -> None:
    """Log CORS policy violation."""
    event = AuditEvent(
        event_type=AuditEventType.CORS_VIOLATION,
        action="cors_check",
        outcome="rejected",
        details={"origin": origin, "path": path},
        request_id=request_id,
    )
    event.log()


def log_config_changed(
    config_key: str,
    old_value: Optional[str] = None,
    new_value: Optional[str] = None,
    request_id: Optional[str] = None,
) -> None:
    """Log security configuration change."""
    event = AuditEvent(
        event_type=AuditEventType.CONFIG_CHANGED,
        action="modify_config",
        outcome="success",
        details={
            "config_key": config_key,
            "old_value": redact_secrets(old_value) if old_value else None,
            "new_value": redact_secrets(new_value) if new_value else None,
        },
        request_id=request_id,
    )
    event.log()


def log_secret_accessed(
    secret_name: str,
    action: str = "read",
    outcome: str = "success",
    request_id: Optional[str] = None,
) -> None:
    """Log secret access (without logging the secret value)."""
    event = AuditEvent(
        event_type=AuditEventType.SECRET_ACCESSED,
        action=action,
        outcome=outcome,
        details={"secret_name": secret_name},
        request_id=request_id,
    )
    event.log()


class AuditMiddleware:
    """ASGI middleware for automatic audit logging of requests."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start_time = time.time()
        raw_headers = scope.get("headers") or []
        if isinstance(raw_headers, dict):
            headers_map = {
                (k.lower() if isinstance(k, bytes) else str(k).lower().encode()): (
                    v if isinstance(v, bytes) else str(v).encode()
                )
                for k, v in raw_headers.items()
            }
        else:
            headers_map = {}
            for item in raw_headers:
                if isinstance(item, (tuple, list)) and len(item) >= 2:
                    k, v = item[0], item[1]
                    k_b = k.lower() if isinstance(k, bytes) else str(k).lower().encode()
                    v_b = v if isinstance(v, bytes) else str(v).encode()
                    headers_map[k_b] = v_b
        request_id = headers_map.get(b"x-request-id", b"").decode("utf-8", errors="replace")
        client = scope.get("client")
        client_ip = client[0] if isinstance(client, (tuple, list)) and len(client) > 0 else "unknown"
        user_agent = headers_map.get(b"user-agent", b"").decode("utf-8", errors="replace")
        method = scope.get("method", "")
        path = scope.get("path", "")

        # Track response status
        response_status = {"status": None}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                response_status["status"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration = time.time() - start_time
            status_code = response_status["status"]

            # Log security-relevant requests
            if path.startswith("/tasks") or path.startswith("/system/modes") or path == "/events":
                if status_code == 401:
                    log_unauthorized_request(path, method, request_id, client_ip, user_agent)
                elif status_code == 403:
                    log_cors_violation(
                        headers_map.get(b"origin", b"").decode("utf-8", errors="replace"),
                        path,
                        request_id,
                    )


def setup_audit_logging(log_level: int = logging.INFO, log_file: Optional[str] = None) -> None:
    """Configure audit logging.

    Args:
        log_level: Logging level for audit events.
        log_file: Optional file path for audit log output.
    """
    audit_logger.setLevel(log_level)
    audit_logger.propagate = False

    # Clear existing handlers
    audit_logger.handlers.clear()

    # Console handler
    console_handler = logging.StreamHandler()
    console_handler.setLevel(log_level)
    console_handler.setFormatter(logging.Formatter("%(message)s"))
    audit_logger.addHandler(console_handler)

    # File handler (optional)
    if log_file:
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(log_level)
        file_handler.setFormatter(logging.Formatter("%(message)s"))
        audit_logger.addHandler(file_handler)