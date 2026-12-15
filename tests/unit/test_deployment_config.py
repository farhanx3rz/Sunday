"""Deployment configuration, production validation, CSP, and readiness tests."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.config import SecretSettings, Settings, validate_production_config


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_cloud_deployment_files_hardened():
    dockerfile = (REPO_ROOT / "deploy" / "cloud" / "Dockerfile").read_text(encoding="utf-8")
    assert "USER sunday" in dockerfile
    assert "/health/ready" in dockerfile
    assert "alembic" in dockerfile and "upgrade head" in dockerfile
    assert "SUNDAY_PROFILE=cloud" in dockerfile

    compose = (REPO_ROOT / "deploy" / "cloud" / "docker-compose.production.yml").read_text(encoding="utf-8")
    assert "SUNDAY_PROFILE: cloud" in compose
    assert "SUNDAY_ENV: production" in compose
    assert "SUNDAY_ENFORCE_HTTPS" in compose
    assert "condition: service_healthy" in compose
    assert "pg_isready" in compose


def test_desktop_tauri_csp_allows_production_https_and_wss_without_unsafe_eval():
    conf = json.loads((REPO_ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    csp = conf["app"]["security"]["csp"]
    assert "http://127.0.0.1:*" in csp
    assert "ws://127.0.0.1:*" in csp
    assert "ipc:" in csp
    assert "connect-src 'self' http://127.0.0.1:* http://localhost:* ws://127.0.0.1:* ws://localhost:* ipc:" in csp
    assert "unsafe-eval" not in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp


def test_gitignore_excludes_secrets_databases_and_worker_dist():
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in ("sunday_provider_credentials.enc", "sunday_security_state.json", "sunday_tokens.db", "*.db", "*.enc", "apps/pc-worker/dist/"):
        assert pattern in gitignore


def test_validate_production_config_rejects_dev_defaults(monkeypatch):
    monkeypatch.setenv("SUNDAY_ENV", "production")
    monkeypatch.setenv("SUNDAY_PROFILE", "cloud")
    s = Settings(cors_allowed_origins=["*"])
    sec = SecretSettings(secret_key="dev-secret-change-in-production")
    issues = validate_production_config(s, sec, strict=False)
    assert len(issues) >= 2

    good_s = Settings(cors_allowed_origins=["https://app.sunday.example"], debug=False, database_url="postgresql+asyncpg://app:strongpass@db:5432/sunday")
    good_sec = SecretSettings(secret_key="a" * 40)
    assert validate_production_config(good_s, good_sec, strict=True) == []


def test_health_ready_endpoint():
    client = TestClient(app)
    resp = client.get("/health/ready")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ready"
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
