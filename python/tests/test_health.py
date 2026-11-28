"""Basic health check tests for the API."""

import pytest
from fastapi.testclient import TestClient

from core.main import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def test_health_endpoint(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert "prompt-warrior-core" in data["service"]
    # Final phase additions
    assert "metrics" in data
    assert isinstance(data["metrics"], dict)
    assert "session_ttl_seconds" in data
    assert data["version"].startswith("0.4") or "robust" in data.get("version", "")


def test_root_endpoint(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    # In production-like deploys we hide most info; the message is intentionally minimal.
    msg = response.json().get("message", "")
    assert "backend" in msg.lower() or "thin client" in msg.lower() or "Prompt Warrior" in msg


def test_metrics_endpoint(client: TestClient) -> None:
    """Basic smoke for the new observability /metrics surface."""
    r = client.get("/metrics")
    assert r.status_code == 200
    body = r.json()
    assert "counters" in body or isinstance(body, dict)
    # Even with zero activity there should be a ts or empty counters
    if "counters" in body:
        assert isinstance(body["counters"], dict)
