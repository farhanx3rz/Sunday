"""Tests for Sunday's 24-channel messaging gateway, DM pairing approval flow, and OfflineLock (Pillar 2)."""

from __future__ import annotations

import hashlib
import importlib

from fastapi.testclient import TestClient

from sunday.channels import ChannelGateway
from sunday.core.security import require_auth, token_store
from sunday.intelligence.modes import OfflineLock


def test_24_channels_dm_pairing_and_hash_approvals() -> None:
    gw = ChannelGateway(pairing_ttl_seconds=60.0)
    channels = gw.list_channels()
    assert len(channels) == 24
    ids = {c["channel_id"] for c in channels}
    for expected in ("telegram", "discord", "slack", "whatsapp", "signal", "imessage", "teams", "matrix", "nostr", "email_imap", "sms_twilio", "twitch"):
        assert expected in ids

    # Unknown sender triggers fail-closed DM pairing code issuance
    inbound = gw.handle_inbound("signal", {"source": "+15550001234", "text": "hello sunday"})
    assert inbound["accepted"] is False
    assert inbound["error"] == "sender_not_allowlisted"
    code = inbound["pairing_code"]
    assert len(code) == 6
    assert len(gw.list_pending_pairings("signal")) == 1

    # Approving the pairing code allowlists the sender
    approved = gw.approve_pairing("signal", code, "acct-1")
    assert approved["approved"] is True
    assert gw.list_pending_pairings("signal") == []

    # Subsequent inbound message succeeds and parses hash-bound approval command
    prop_hash = hashlib.sha256(b"proposal-1").hexdigest()
    accepted = gw.handle_inbound("signal", {"source": "+15550001234", "text": f"approve apr-1 {prop_hash}"})
    assert accepted["accepted"] is True
    assert accepted["account_id"] == "acct-1"
    assert accepted["approval_command"]["decision"] == "approve"

    verdict = gw.verify_and_decide_approval(
        channel_id="signal",
        sender_id="+15550001234",
        approval_id="apr-1",
        proposal_hash=prop_hash,
        expected_proposal_hash=prop_hash,
        decision="approve",
    )
    assert verdict["ok"] is True

    # OfflineLock blocks outbound delivery
    blocked = gw.send_outbound("matrix", "!room:org", "hi", offline_lock=OfflineLock.LOCKED)
    assert blocked == {"sent": False, "error": "offline_lock_blocked"}

    sent = gw.send_outbound("matrix", "!room:org", "hi", offline_lock=OfflineLock.UNLOCKED)
    assert sent["sent"] is True
    assert len(gw.list_outbound()) == 1


def test_channels_rest_endpoints() -> None:
    app_mod = importlib.import_module("sunday.api.app")
    desktop_tok = token_store.generate_token("ch-owner", scope="desktop")
    auth_hdr = {"Authorization": f"Bearer {desktop_tok}"}
    old = app_mod.app.dependency_overrides.get(require_auth)
    app_mod.app.dependency_overrides[require_auth] = lambda: {"sub": "ch-owner", "account_id": "ch-owner", "scope": "desktop"}
    try:
        with TestClient(app_mod.app) as client:
            r = client.get("/channels", headers=auth_hdr)
            assert r.status_code == 200
            assert len(r.json()["channels"]) == 24

            cfg = client.post("/channels/discord/configure", json={"enabled": True}, headers=auth_hdr)
            assert cfg.status_code == 200
            assert cfg.json()["configured"] is True

            cfg_nostr = client.post(
                "/channels/nostr/configure",
                json={"enabled": True, "webhook_secret": "nostr-test-secret"},
                headers=auth_hdr,
            )
            assert cfg_nostr.status_code == 200

            hook = client.post(
                "/channels/nostr/webhook",
                json={"pubkey": "npub1xyz", "content": "ping"},
                headers={"X-Webhook-Secret": "nostr-test-secret"},
            )
            assert hook.status_code == 403
            code = hook.json()["detail"]["pairing_code"]

            pairings = client.get("/channels/pairings", headers=auth_hdr)
            assert pairings.status_code == 200
            assert any(p["code"] == code for p in pairings.json()["pairings"])

            dec = client.post("/channels/nostr/pairings/approve", json={"pairing_code": code}, headers=auth_hdr)
            assert dec.status_code == 200
            assert dec.json()["approved"] is True

            hook2 = client.post(
                "/channels/nostr/webhook",
                json={"pubkey": "npub1xyz", "content": "ping again"},
                headers={"X-Webhook-Secret": "nostr-test-secret"},
            )
            assert hook2.status_code == 200
            assert hook2.json()["accepted"] is True
    finally:
        if old is None:
            app_mod.app.dependency_overrides.pop(require_auth, None)
        else:
            app_mod.app.dependency_overrides[require_auth] = old
