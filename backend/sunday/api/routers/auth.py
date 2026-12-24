"""Authentication, pairing, password, 8-digit Quick PIN, and token lifecycle router."""
from __future__ import annotations

import hmac as _hmac
import ipaddress
import logging
import os
import re
import socket
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import SQLAlchemyError

from sunday.core.config import secret_settings
from sunday.core.security import (
    DatabaseAuthError,
    pairing_manager,
    password_auth_manager,
    pin_rate_limiter,
    require_auth,
    require_scope,
    validate_provisioning_request,
)
from sunday.api import runtime
from sunday.api.routers import devices as devices_router

logger = logging.getLogger("sunday.api.routers.auth")

router = APIRouter(tags=["auth"])


def _detect_local_lan_urls(port: Optional[int] = None) -> List[str]:
    """Discover private LAN IPv4 URLs for connecting phones on the same Wi-Fi."""
    if os.environ.get("SUNDAY_PROFILE", "").lower() == "cloud":
        return []
    resolved_port = int(port or getattr(runtime.settings, "api_port", 8000) or 8000)
    urls: List[str] = []
    seen: Set[str] = set()

    def _add_ip(candidate: str) -> None:
        try:
            addr = ipaddress.ip_address(candidate)
        except ValueError:
            return
        if addr.version != 4 or addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            return
        if addr.is_private:
            url = f"http://{candidate}:{resolved_port}"
            if url not in seen:
                seen.add(url)
                urls.append(url)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            _add_ip(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if info and info[4]:
                _add_ip(str(info[4][0]))
    except OSError:
        pass

    emu_url = f"http://10.0.2.2:{resolved_port}"
    if emu_url not in seen:
        seen.add(emu_url)
        urls.append(emu_url)
    return urls


@router.post("/auth/generate-pairing-code")
async def generate_pairing_code(request: Request) -> Dict[str, Any]:
    """Generate a one-time pairing code for first-time desktop provisioning."""
    validate_provisioning_request(request)
    ipc_secret = os.environ.get("SUNDAY_DESKTOP_IPC_SECRET", "").strip()
    prov_hdr = request.headers.get("x-sunday-provisioning-secret", "").strip()
    has_ipc_proof = bool(ipc_secret and prov_hdr and _hmac.compare_digest(ipc_secret, prov_hdr))

    authed_caller = False
    auth_hdr = request.headers.get("authorization", "").strip()
    if auth_hdr.startswith("Bearer ") or request.headers.get("x-api-key"):
        tok = auth_hdr[7:] if auth_hdr.startswith("Bearer ") else request.headers.get("x-api-key", "")
        rec = await runtime.token_store.validate_token_async(tok, client_ip=(request.client.host if request.client else None))
        if rec is None or str(getattr(rec, "scope", "") or "").lower() not in {"desktop", "admin"}:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Desktop or admin scope required")
        authed_caller = True

    already_provisioned = password_auth_manager.is_password_configured() or await runtime.token_store.has_active_token_async("desktop")
    if already_provisioned and not (authed_caller or has_ipc_proof):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Pairing code generation requires desktop authentication once provisioned",
        )

    try:
        code = await pairing_manager.generate()
    except (DatabaseAuthError, SQLAlchemyError, OSError, RuntimeError) as exc:
        logger.error("Failed to generate pairing code: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate pairing code",
        ) from exc

    runtime.logger.info(
        "============================================================\n"
        "  SUNDAY PAIRING CODE (expires in 5 minutes):\n"
        "  %s\n"
        "  Paste this into the desktop app > Get Token tab.\n"
        "============================================================",
        code,
    )

    if has_ipc_proof or authed_caller:
        return {
            "pairing_code": code,
            "expires_in_seconds": pairing_manager.DEFAULT_TTL_SECONDS,
            "message": "Use this code in the desktop app Get Token tab within 5 minutes.",
        }
    return {
        "pairing_code_printed": True,
        "expires_in_seconds": pairing_manager.DEFAULT_TTL_SECONDS,
        "message": "Pairing code printed to Sunday server console. Enter it in the desktop app within 5 minutes.",
    }


@router.post("/auth/redeem-pairing-code")
async def redeem_pairing_code(payload: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """Redeem a one-time pairing code and receive a new API token."""
    validate_provisioning_request(request)

    code = payload.get("pairing_code", "").strip()
    if not code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="pairing_code is required",
        )

    raw_password = str(payload.get("password") or "").strip()
    if raw_password and len(raw_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 8 characters long.",
        )

    device_id = payload.get("device_id")
    device_name = payload.get("device_name", "Sunday Desktop")
    client_ip = request.client.host if request.client else "127.0.0.1"
    request_id = request.headers.get("x-request-id")

    new_token = await pairing_manager.redeem(
        code=code,
        client_ip=client_ip,
        device_id=device_id,
        device_name=device_name,
        request_id=request_id,
    )

    if raw_password:
        password_auth_manager.set_password(raw_password)
        from sunday.core.security import auth_rate_limiter
        auth_rate_limiter.record_success(client_ip)

    new_acc = await devices_router._account_id_for_plaintext_token(new_token)
    if new_acc is not None:
        try:
            await devices_router._bind_verified_local_worker_to_account(new_acc, client_host=client_ip)
        except (DatabaseAuthError, SQLAlchemyError, OSError, ValueError, RuntimeError) as bind_exc:
            logger.warning("Local worker bind on pairing redeem skipped: %s", bind_exc)

    try:
        from sunday.voice import voice_session_manager

        voice_session_manager.mark_desktop_authenticated()
    except (ImportError, AttributeError, RuntimeError, OSError) as exc:
        logger.warning("Voice session auth mark skipped: %s", exc)

    return {
        "token": new_token,
        "device_id": device_id,
        "device_name": device_name,
        "password_configured": password_auth_manager.is_password_configured(),
        "message": "Token issued. Store it securely — it cannot be retrieved again.",
    }


@router.post("/auth/validate")
async def validate_token_endpoint(
    payload: Dict[str, Any],
    request: Request,
) -> Dict[str, Any]:
    """Validate an existing API token without consuming a resource.

    Returns token metadata on success. Used by the frontend Connect flow to
    confirm a token is live before persisting it to Windows Credential Manager.
    Also accepts the configured Sunday password (or active 8-digit Quick PIN) so
    returning users do not need to re-pair on every startup.
    """
    token = payload.get("token", "").strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="token is required",
        )

    from sunday.core.security import auth_rate_limiter, DatabaseAuthError
    client_ip = request.client.host if request.client else None
    request_id = request.headers.get("x-request-id")

    auth_rate_limiter.check_rate_limit(client_ip)

    try:
        record = await runtime.token_store.validate_token_async(
            token, request_id=request_id, client_ip=client_ip
        )
    except DatabaseAuthError as exc:
        logger.critical("Token validation DB failure: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Authentication service unavailable",
        ) from exc

    if record is None:
        looks_like_pin = len(re.sub(r"[\s-]+", "", token)) == 8 and re.sub(r"[\s-]+", "", token).isdigit()
        if looks_like_pin:
            pin_rate_limiter.check_rate_limit(client_ip)
        matched_pin = password_auth_manager.redeem_quick_pin(token)
        if looks_like_pin and not matched_pin:
            pin_rate_limiter.record_failure(client_ip, request_id=request_id)
        elif matched_pin:
            pin_rate_limiter.record_success(client_ip)
        matched_pw = (
            (not matched_pin)
            and password_auth_manager.is_password_configured()
            and password_auth_manager.verify_password(token)
        )
        if matched_pin or matched_pw:
            is_loopback = client_ip in {"127.0.0.1", "::1", "localhost", "testclient"}
            grant_desktop = bool(matched_pw and is_loopback)
            issued_scope = "desktop" if grant_desktop else "mobile"
            issued_name = "desktop" if grant_desktop else "mobile"
            ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None
            issued_token = await runtime.token_store.generate_token_async(
                name=issued_name,
                ttl_seconds=ttl_seconds,
                scope=issued_scope,
                client_identity=client_ip,
                request_id=request_id,
            )
            auth_rate_limiter.record_success(client_ip)
            if grant_desktop:
                new_acc = await devices_router._account_id_for_plaintext_token(issued_token)
                if new_acc is not None:
                    try:
                        await devices_router._bind_verified_local_worker_to_account(new_acc, client_host=client_ip)
                    except (DatabaseAuthError, SQLAlchemyError, OSError, ValueError, RuntimeError) as bind_exc:
                        logger.warning("Local worker bind on password validate skipped: %s", bind_exc)
                try:
                    from sunday.voice import voice_session_manager

                    voice_session_manager.mark_desktop_authenticated()
                except (ImportError, AttributeError, RuntimeError, OSError) as exc:
                    logger.warning("Voice session auth mark skipped: %s", exc)
            return {
                "valid": True,
                "token": issued_token,
                "name": issued_name,
                "scope": issued_scope,
                "auth_method": "quick_pin" if matched_pin else "password",
                "password_configured": True,
            }

        auth_rate_limiter.record_failure(client_ip, request_id=request_id)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    auth_rate_limiter.record_success(client_ip)
    if record.scope == "desktop" and client_ip in {"127.0.0.1", "::1", "localhost", "testclient"}:
        try:
            await devices_router._bind_verified_local_worker_to_account(runtime._account_id(record), client_host=client_ip)
        except (DatabaseAuthError, SQLAlchemyError, OSError, ValueError, RuntimeError) as bind_exc:
            logger.warning("Local worker bind on validate skipped: %s", bind_exc)
        try:
            from sunday.voice import voice_session_manager

            voice_session_manager.mark_desktop_authenticated()
        except (ImportError, AttributeError, RuntimeError, OSError) as exc:
            logger.warning("Voice session auth mark skipped: %s", exc)
    return {
        "valid": True,
        "name": record.name,
        "scope": record.scope,
        "created_at": record.created_at,
        "expires_at": record.expires_at,
        "last_used_at": record.last_used_at,
    }


@router.post("/auth/logout")
async def logout_endpoint(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Lock the active desktop voice & UI session until the user re-authenticates."""
    try:
        from sunday.voice import voice_session_manager

        voice_session_manager.clear_desktop_authenticated()
    except (ImportError, AttributeError, RuntimeError, OSError) as exc:
        logger.warning("Voice session logout clear skipped: %s", exc)
    try:
        from sunday.desktop.fast_actor import get_host_wake_monitor

        get_host_wake_monitor().deactivate_listening()
    except (ImportError, AttributeError, RuntimeError, OSError) as exc:
        logger.warning("Host wake monitor deactivate skipped: %s", exc)
    return {"ok": True, "logged_out": True}


@router.get("/auth/password-status")
async def get_password_status() -> Dict[str, Any]:
    """Return non-secret password/PIN setup status and local LAN URL hints."""
    return {
        "password_configured": password_auth_manager.is_password_configured(),
        "quick_pin_active": password_auth_manager.has_active_quick_pin(),
        "lan_urls": _detect_local_lan_urls(runtime.settings.api_port),
    }


@router.post("/auth/login")
async def login_with_password_or_pin(
    payload: Dict[str, Any],
    request: Request,
) -> Dict[str, Any]:
    """Authenticate a client via Sunday password, 8-digit Quick PIN, or API token."""
    from sunday.core.security import DatabaseAuthError, auth_rate_limiter

    raw_secret = str(payload.get("password") or payload.get("pin") or payload.get("token") or "").strip()
    if not raw_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="password, pin, or token is required",
        )

    device_name = str(payload.get("device_name") or "Sunday Mobile").strip()[:80] or "Sunday Mobile"
    create_if_unset = bool(payload.get("create_if_unset", False))
    client_ip = request.client.host if request.client else None
    request_id = request.headers.get("x-request-id")

    auth_rate_limiter.check_rate_limit(client_ip)
    ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None

    async def _issue_mobile_session(auth_method: str, *, created_initial_password: bool = False) -> Dict[str, Any]:
        new_token = await runtime.token_store.generate_token_async(
            name=device_name,
            ttl_seconds=ttl_seconds,
            scope="mobile",
            client_identity=client_ip,
            request_id=request_id,
            device_name=device_name,
        )
        auth_rate_limiter.record_success(client_ip)
        new_acc = await devices_router._account_id_for_plaintext_token(new_token)
        if new_acc is not None and client_ip in {"127.0.0.1", "::1", "localhost", "testclient"}:
            try:
                await devices_router._bind_verified_local_worker_to_account(new_acc, client_host=client_ip)
            except (DatabaseAuthError, SQLAlchemyError, OSError, ValueError, RuntimeError) as bind_exc:
                logger.warning("Local worker bind on login skipped: %s", bind_exc)
        return {
            "valid": True,
            "token": new_token,
            "name": device_name,
            "scope": "mobile",
            "auth_method": auth_method,
            "password_configured": password_auth_manager.is_password_configured(),
            **({"created_initial_password": True} if created_initial_password else {}),
        }

    # 1. Single-use 8-digit Quick PIN
    looks_like_pin = len(re.sub(r"[\s-]+", "", raw_secret)) == 8 and re.sub(r"[\s-]+", "", raw_secret).isdigit()
    if looks_like_pin:
        pin_rate_limiter.check_rate_limit(client_ip)
    if password_auth_manager.redeem_quick_pin(raw_secret):
        pin_rate_limiter.record_success(client_ip)
        return await _issue_mobile_session("quick_pin")
    if looks_like_pin:
        pin_rate_limiter.record_failure(client_ip, request_id=request_id)

    # 2. Configured Sunday password
    if password_auth_manager.is_password_configured() and password_auth_manager.verify_password(raw_secret):
        return await _issue_mobile_session("password")

    # 3. Direct API token fallback
    try:
        record = await runtime.token_store.validate_token_async(
            raw_secret,
            request_id=request_id,
            client_ip=client_ip,
        )
    except DatabaseAuthError as exc:
        logger.critical("Login token DB failure: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Authentication service unavailable",
        ) from exc

    if record is not None:
        auth_rate_limiter.record_success(client_ip)
        if client_ip in {"127.0.0.1", "::1", "localhost", "testclient"}:
            try:
                await devices_router._bind_verified_local_worker_to_account(runtime._account_id(record), client_host=client_ip)
            except (DatabaseAuthError, SQLAlchemyError, OSError, ValueError, RuntimeError) as bind_exc:
                logger.warning("Local worker bind on login token skipped: %s", bind_exc)
        return {
            "valid": True,
            "token": raw_secret,
            "name": record.name,
            "scope": record.scope,
            "auth_method": "token",
            "password_configured": password_auth_manager.is_password_configured(),
        }

    # 4. First-time initial password setup on loopback only when explicitly requested
    if (
        not password_auth_manager.is_password_configured()
        and create_if_unset
        and len(raw_secret) >= 8
    ):
        validate_provisioning_request(request)
        password_auth_manager.set_password(raw_secret)
        return await _issue_mobile_session("password_setup", created_initial_password=True)

    auth_rate_limiter.record_failure(client_ip, request_id=request_id)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid password, 8-digit PIN, or token",
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.post("/auth/password")
async def update_sunday_password(
    payload: Dict[str, Any],
    request: Request,
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Set or update the owner's Sunday password from an authenticated desktop/admin session."""
    from sunday.core.security import auth_rate_limiter

    client_ip = request.client.host if request.client else None
    request_id = request.headers.get("x-request-id")
    auth_rate_limiter.check_rate_limit(client_ip)

    new_password = str(payload.get("new_password") or "").strip()
    if len(new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 8 characters long.",
        )
    if password_auth_manager.is_password_configured():
        current_password = str(payload.get("current_password") or "").strip()
        if not current_password or not password_auth_manager.verify_password(current_password):
            auth_rate_limiter.record_failure(client_ip, request_id=request_id)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Current password is required and must be correct.",
            )
    password_auth_manager.set_password(new_password)
    auth_rate_limiter.record_success(client_ip)
    return {
        "updated": True,
        "password_configured": True,
        "message": "Sunday password updated.",
    }


@router.post("/auth/change-password")
async def change_sunday_password(
    payload: Dict[str, Any],
    request: Request,
) -> Dict[str, Any]:
    """Verify current password and set a new Sunday password."""
    from sunday.core.security import auth_rate_limiter

    client_ip = request.client.host if request.client else None
    request_id = request.headers.get("x-request-id")
    auth_rate_limiter.check_rate_limit(client_ip)

    current_password = str(payload.get("current_password") or "").strip()
    new_password = str(payload.get("new_password") or "").strip()
    if len(new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be at least 8 characters long.",
        )

    if password_auth_manager.is_password_configured():
        matched = bool(current_password) and password_auth_manager.verify_password(current_password)
        if not matched:
            auth_rate_limiter.record_failure(client_ip, request_id=request_id)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Current password is incorrect.",
            )
    else:
        validate_provisioning_request(request)

    password_auth_manager.set_password(new_password)
    auth_rate_limiter.record_success(client_ip)
    return {
        "updated": True,
        "password_configured": True,
        "message": "Sunday password changed successfully.",
    }


@router.post("/auth/quick-pin")
async def create_quick_pin(
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Generate a temporary 8-digit Quick PIN (5m TTL, single-use) for phone login."""
    pin, ttl = password_auth_manager.generate_quick_pin()
    return {
        "pin": pin,
        "expires_in_seconds": ttl,
        "lan_urls": _detect_local_lan_urls(runtime.settings.api_port),
    }


@router.post("/auth/rotate")
async def rotate_token(
    payload: Dict[str, Any],
    request: Request,
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Rotate the authenticated token: revoke old, issue new."""
    request_id = request.headers.get("x-request-id")
    old_name = auth.name
    old_acc = runtime._account_id(auth)
    ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None

    try:
        new_token = await runtime.token_store.rotate_token_async(
            name=old_name,
            ttl_seconds=ttl_seconds,
            request_id=request_id,
            scope=getattr(auth, "scope", None),
        )
    except (DatabaseAuthError, SQLAlchemyError, OSError, RuntimeError) as exc:
        logger.error("Token rotation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Token rotation failed — your existing token remains valid.",
        ) from exc

    new_acc = await devices_router._account_id_for_plaintext_token(new_token)
    if new_acc is not None and str(new_acc) != str(old_acc):
        try:
            await devices_router._migrate_account_devices(old_acc, new_acc)
        except (DatabaseAuthError, SQLAlchemyError, OSError, ValueError, RuntimeError) as mig_exc:
            logger.warning("Device migration on token rotation skipped: %s", mig_exc)

    logger.info("Token rotated successfully for name=%s", old_name)
    return {
        "token": new_token,
        "name": old_name,
        "message": "Token rotated. Store the new token — the old one is now revoked.",
    }


@router.post("/auth/revoke")
async def revoke_token_endpoint(
    payload: Dict[str, Any],
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Revoke the currently authenticated token (logout / device removal)."""
    requested_name = str(payload.get("name") or auth.name).strip()
    caller_scope = str(getattr(auth, "scope", "") or "").lower()
    if requested_name != auth.name and caller_scope != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot revoke another client's token",
        )
    revoked = await runtime.token_store.revoke_token_async(requested_name)
    return {"revoked": revoked, "name": requested_name}


@router.get("/auth/devices")
async def list_devices(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """List token/device metadata scoped to the authenticated caller token."""
    tokens = await runtime.token_store.list_tokens_async()
    caller_name = getattr(auth, "name", None) or getattr(auth, "token_name", None)
    caller_id = getattr(auth, "id", None)
    items = list(tokens.values())
    if caller_name is not None or caller_id is not None:
        items = [
            d for d in items
            if (caller_name is not None and d.get("name") == caller_name)
            or (caller_id is not None and str(d.get("id")) == str(caller_id))
        ]
    return {"devices": items}
