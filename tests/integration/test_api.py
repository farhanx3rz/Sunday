"""Integration tests for the FastAPI API."""

import pytest
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.security import token_store


@pytest.fixture
def auth_client():
    """Create a test client with authentication."""
    token_store._tokens.clear()
    token_store._current_token_name = "default"
    token = token_store.generate_token("test_client")
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def test_health_endpoint():
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_system_status_endpoint(auth_client):
    response = auth_client.get("/system/status")
    assert response.status_code == 200
    data = response.json()
    assert "mode" in data
    assert "tasks" in data


def test_modes_get_and_put(auth_client):
    response = auth_client.get("/system/modes")
    assert response.status_code == 200
    assert response.json()["mode"] == "local"

    response = auth_client.put("/system/modes", json={"mode": "online"})
    assert response.status_code == 200
    assert response.json()["mode"] == "online"


def test_create_and_get_task(auth_client):
    response = auth_client.post("/tasks", json={"user_request": "test task", "task_type": "query"})
    assert response.status_code == 200
    data = response.json()
    assert data["user_request"] == "test task"
    assert data["status"] == "queued"
    task_id = data["id"]

    response = auth_client.get(f"/tasks/{task_id}")
    assert response.status_code == 200
    assert response.json()["id"] == task_id


def test_list_tasks(auth_client):
    response = auth_client.get("/tasks")
    assert response.status_code == 200
    assert "tasks" in response.json()


def test_cancel_task(auth_client):
    response = auth_client.post("/tasks", json={"user_request": "cancel me", "task_type": "query"})
    task_id = response.json()["id"]
    response = auth_client.post(f"/tasks/{task_id}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


def test_models_endpoint(auth_client):
    response = auth_client.get("/models")
    assert response.status_code == 200


def test_models_health_endpoint(auth_client):
    response = auth_client.get("/models/health")
    assert response.status_code == 200
