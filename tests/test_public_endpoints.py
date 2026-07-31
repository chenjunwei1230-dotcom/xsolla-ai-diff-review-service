import re
import time
import pytest
from fastapi.testclient import TestClient


def test_health_returns_200_and_required_keys(client: TestClient):
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert "version" in data
    assert "uptimeSeconds" in data
    assert data["status"] == "ok"


def test_health_exact_keys_only(client: TestClient):
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert set(data.keys()) == {"status", "version", "uptimeSeconds"}


def test_health_version_is_semver(client: TestClient):
    response = client.get("/health")
    data = response.json()
    semver_regex = r"^\d+\.\d+\.\d+$"
    assert re.match(semver_regex, data["version"]) is not None
    assert data["version"] == "1.0.0"


def test_health_uptime_numeric_and_non_negative(client: TestClient):
    response = client.get("/health")
    data = response.json()
    assert isinstance(data["uptimeSeconds"], (int, float))
    assert data["uptimeSeconds"] >= 0.0


def test_health_uptime_monotonic_increase(client: TestClient):
    res1 = client.get("/health").json()
    time.sleep(0.02)
    res2 = client.get("/health").json()
    assert res2["uptimeSeconds"] > res1["uptimeSeconds"]


def test_spec_returns_200_and_exact_declaration(client: TestClient):
    response = client.get("/spec")
    assert response.status_code == 200
    data = response.json()
    expected = {
        "specVersion": "1.0",
        "providers": ["mock", "llm"],
        "limits": {
            "maxPayloadBytes": 1048576,
            "chunkBytes": 65536,
            "maxConcurrentJobs": 4,
            "rateLimitPerMinute": 30
        }
    }
    assert data == expected


def test_spec_exact_keys_only(client: TestClient):
    response = client.get("/spec")
    data = response.json()
    assert set(data.keys()) == {"specVersion", "providers", "limits"}
    assert set(data["limits"].keys()) == {
        "maxPayloadBytes",
        "chunkBytes",
        "maxConcurrentJobs",
        "rateLimitPerMinute"
    }


def test_public_endpoints_unauthenticated(client: TestClient):
    # Unauthenticated
    res1 = client.get("/health")
    assert res1.status_code == 200

    res2 = client.get("/spec")
    assert res2.status_code == 200

    # With Authorization header present, public endpoints still return 200
    res3 = client.get("/health", headers={"Authorization": "Bearer anytoken"})
    assert res3.status_code == 200

    res4 = client.get("/spec", headers={"Authorization": "Bearer anytoken"})
    assert res4.status_code == 200


def test_standard_error_envelope_representative(client: TestClient):
    from app.errors import create_error_response
    res = create_error_response(400, "invalid_json", "Test error message")
    import json
    data = json.loads(res.body)
    assert res.status_code == 400
    assert data == {
        "error": {
            "code": "invalid_json",
            "message": "Test error message"
        }
    }
