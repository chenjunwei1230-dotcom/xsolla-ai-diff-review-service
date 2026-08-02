"""
Task 15 — Contract Suite: Compact suite of 5 API-level contract tests.

Exercises end-to-end API behavior through the FastAPI application via TestClient.
Does not make real network/LLM calls or duplicate unit test coverage.
"""

import json
import secrets
import time
import uuid

from fastapi.testclient import TestClient

from app.config import settings

AUTH = {"Authorization": f"Bearer {settings.api_bearer_token}"}


def wait_for_job(
    client: TestClient,
    job_id: str,
    expected_terminal_statuses=("done", "failed"),
) -> dict:
    """Poll an existing jobId until it reaches an expected terminal status."""
    for _ in range(200):
        r = client.get(f"/v1/reviews/{job_id}", headers=AUTH)
        assert r.status_code == 200, f"Expected 200 GET /v1/reviews/{job_id}, got {r.status_code}: {r.text}"
        data = r.json()
        if data["status"] in expected_terminal_statuses:
            return data
        time.sleep(0.05)
    raise TimeoutError(f"Job {job_id} did not reach {expected_terminal_statuses} within timeout")


# ===================================================================
# Test 1: Public Metadata and Auth Boundary
# ===================================================================

def test_contract_public_metadata_and_auth_boundary(client: TestClient):
    """Verify public metadata (/health, /spec) and authentication/404 boundaries."""
    # GET /health returns 200 and expected health status
    h_res = client.get("/health")
    assert h_res.status_code == 200
    h_data = h_res.json()
    assert h_data["status"] == "ok"
    assert isinstance(h_data["version"], str)
    assert isinstance(h_data["uptimeSeconds"], (int, float)) and h_data["uptimeSeconds"] >= 0

    # GET /spec returns 200, providers include mock and llm, limits match contract
    s_res = client.get("/spec")
    assert s_res.status_code == 200
    s_data = s_res.json()
    assert s_data["specVersion"] == "1.0"
    assert set(s_data["providers"]) == {"mock", "llm"}
    limits = s_data["limits"]
    assert limits["maxPayloadBytes"] == 1048576
    assert limits["chunkBytes"] == 65536
    assert limits["maxConcurrentJobs"] == 4
    assert limits["rateLimitPerMinute"] == 30

    # Protected review endpoints reject missing authentication with standard error envelope
    diff_stub = "--- a/x.ts\n+++ b/x.ts\n@@ -1,1 +1,1 @@\n-a\n+b\n"
    post_unauth = client.post("/v1/reviews", json={"diff": diff_stub})
    assert post_unauth.status_code == 401
    assert post_unauth.json()["error"]["code"] == "unauthorized"

    get_unauth = client.get(f"/v1/reviews/{uuid.uuid4()}")
    assert get_unauth.status_code == 401
    assert get_unauth.json()["error"]["code"] == "unauthorized"

    stream_unauth = client.get(f"/v1/reviews/{uuid.uuid4()}/stream")
    assert stream_unauth.status_code == 401
    assert stream_unauth.json()["error"]["code"] == "unauthorized"

    # Unknown authenticated job returns standard 404 error envelope
    get_404 = client.get(f"/v1/reviews/{uuid.uuid4()}", headers=AUTH)
    assert get_404.status_code == 404
    assert get_404.json()["error"]["code"] == "not_found"


# ===================================================================
# Test 2: Review Lifecycle Result Schema and Max Findings
# ===================================================================

def test_contract_review_lifecycle_result_schema_and_max_findings(client: TestClient):
    """Verify review lifecycle, finding schema, ordering, maxFindings truncation, and usage."""
    tag = secrets.token_hex(4)
    # Multi-finding diff: triggers MOCK-001 (eval), MOCK-007 (console.log), MOCK-008 (TODO)
    diff = (
        f"--- a/src/lifecycle_{tag}.ts\n"
        f"+++ b/src/lifecycle_{tag}.ts\n"
        f"@@ -1,1 +1,4 @@\n"
        f" const x = 1;\n"
        f"+eval('danger');\n"
        f"+console.log('debug');\n"
        f"+// TODO: cleanup\n"
    )
    # POST /v1/reviews returns 202 and queued
    post_res = client.post(
        "/v1/reviews",
        json={"diff": diff, "options": {"provider": "mock", "maxFindings": 2}},
        headers=AUTH,
    )
    assert post_res.status_code == 202
    post_data = post_res.json()
    assert "jobId" in post_data
    assert post_data["status"] == "queued"
    job_id = post_data["jobId"]

    # Poll same returned jobId until done
    data = wait_for_job(client, job_id)
    assert data["status"] == "done"

    # maxFindings=2 truncates returned list from 3 to 2
    findings = data["findings"]
    assert len(findings) == 2

    # Verify exact public schema for findings
    expected_keys = {"id", "ruleId", "path", "line", "severity", "category", "title", "evidence"}
    for f in findings:
        assert set(f.keys()) == expected_keys
        assert isinstance(f["line"], int) and f["line"] > 0
        assert f["severity"] in ("critical", "high", "medium", "low")
        assert f["category"] in ("security", "correctness", "performance", "style")

    # Verify findings are ordered by path (lexicographic), line (ascending), ruleId (lexicographic)
    key_0 = (findings[0]["path"], findings[0]["line"], findings[0]["ruleId"])
    key_1 = (findings[1]["path"], findings[1]["line"], findings[1]["ruleId"])
    assert key_0 <= key_1, f"Findings not ordered correctly: {key_0} > {key_1}"

    # Usage fields verification
    usage = data["usage"]
    assert usage["inputBytes"] == len(diff.encode("utf-8"))
    assert isinstance(usage["chunks"], int) and usage["chunks"] >= 1
    assert isinstance(usage["cacheHit"], bool) and usage["cacheHit"] is False


# ===================================================================
# Test 3: Idempotency Conflict and Cache Reuse
# ===================================================================

def test_contract_idempotency_conflict_and_cache_reuse(client: TestClient):
    """Verify Idempotency-Key reuse, conflict, and subsequent cache hit."""
    tag = secrets.token_hex(4)
    idem_key = f"idem-{tag}"
    diff_1 = (
        f"--- a/src/idem_{tag}.ts\n"
        f"+++ b/src/idem_{tag}.ts\n"
        f"@@ -1,1 +1,2 @@\n"
        f" const a = 1;\n"
        f"+eval('test');\n"
    )
    diff_2 = (
        f"--- a/src/idem_{tag}.ts\n"
        f"+++ b/src/idem_{tag}.ts\n"
        f"@@ -1,1 +1,2 @@\n"
        f" const a = 1;\n"
        f"+console.log('different');\n"
    )

    # Same Idempotency-Key and identical body returns the same jobId
    res_1 = client.post(
        "/v1/reviews",
        json={"diff": diff_1},
        headers={**AUTH, "Idempotency-Key": idem_key},
    )
    assert res_1.status_code == 202
    job_id_1 = res_1.json()["jobId"]

    res_replay = client.post(
        "/v1/reviews",
        json={"diff": diff_1},
        headers={**AUTH, "Idempotency-Key": idem_key},
    )
    assert res_replay.status_code == 202
    assert res_replay.json()["jobId"] == job_id_1

    # Same key and different body returns 409 idempotency_conflict
    res_conflict = client.post(
        "/v1/reviews",
        json={"diff": diff_2},
        headers={**AUTH, "Idempotency-Key": idem_key},
    )
    assert res_conflict.status_code == 409
    assert res_conflict.json()["error"]["code"] == "idempotency_conflict"

    # Wait for the source job to reach terminal done
    data_1 = wait_for_job(client, job_id_1)
    assert data_1["status"] == "done"

    # Submit an identical request without reusing that idempotency key
    res_2 = client.post(
        "/v1/reviews",
        json={"diff": diff_1},
        headers=AUTH,
    )
    assert res_2.status_code == 202
    job_id_2 = res_2.json()["jobId"]

    # Wait for the second job
    data_2 = wait_for_job(client, job_id_2)
    assert data_2["status"] == "done"

    # Second result reports cacheHit true and findings match source result
    assert data_2["usage"]["cacheHit"] is True
    assert data_2["findings"] == data_1["findings"]


# ===================================================================
# Test 4: SSE Terminal Replay
# ===================================================================

def test_contract_sse_terminal_replay(client: TestClient):
    """Verify SSE streaming header, event sequence, replay, and termination."""
    tag = secrets.token_hex(4)
    diff = (
        f"--- a/src/sse_{tag}.ts\n"
        f"+++ b/src/sse_{tag}.ts\n"
        f"@@ -1,1 +1,2 @@\n"
        f" const s = 1;\n"
        f"+eval('sse_test');\n"
    )

    # Submit job and wait for completion
    post_res = client.post("/v1/reviews", json={"diff": diff}, headers=AUTH)
    assert post_res.status_code == 202
    job_id = post_res.json()["jobId"]

    done_data = wait_for_job(client, job_id)
    assert done_data["status"] == "done"

    # Authenticated SSE endpoint returns text/event-stream
    sse_res = client.get(f"/v1/reviews/{job_id}/stream", headers=AUTH)
    assert sse_res.status_code == 200
    assert "text/event-stream" in sse_res.headers.get("content-type", "")

    # Parse replayed events
    events = []
    for block in sse_res.text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev = {}
        for line in block.strip().split("\n"):
            if line.startswith("id: "):
                ev["id"] = int(line[4:])
            elif line.startswith("event: "):
                ev["event"] = line[7:]
            elif line.startswith("data: "):
                ev["data"] = json.loads(line[6:])
        if ev:
            events.append(ev)

    # Event IDs are strictly increasing and unique
    ids = [e["id"] for e in events if "id" in e]
    assert len(ids) > 0
    assert ids == sorted(ids)
    assert len(ids) == len(set(ids))

    # Stream starts with a status event
    event_types = [e["event"] for e in events]
    assert event_types[0] == "status"

    # Contains at least one finding event
    assert "finding" in event_types

    # Ends with exactly one done event
    assert event_types[-1] == "done"
    assert event_types.count("done") == 1

    # Done payload contains total and usage
    done_event = events[-1]
    assert "total" in done_event["data"]
    assert "usage" in done_event["data"]


# ===================================================================
# Test 5: LLM Failure is Asynchronous Safe and Server Survives
# ===================================================================

def test_contract_llm_failure_is_asynchronous_safe_and_server_survives(client: TestClient, monkeypatch):
    """Verify LLM provider failure is asynchronous, safe, sanitized, and does not crash server."""
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "llm_model", "")

    diff = "--- a/src/llm.ts\n+++ b/src/llm.ts\n@@ -1,1 +1,2 @@\n const x = 1;\n+console.log(x);\n"

    # POST provider=llm returns 202 rather than 500
    post_res = client.post(
        "/v1/reviews",
        json={"diff": diff, "options": {"provider": "llm"}},
        headers=AUTH,
    )
    assert post_res.status_code == 202
    job_id = post_res.json()["jobId"]

    # Poll the same jobId until failed
    data = wait_for_job(client, job_id, expected_terminal_statuses=("failed",))
    assert data["status"] == "failed"

    # Failure message is the sanitized configuration message
    error_info = data["error"]
    assert error_info["code"] == "internal"
    assert "LLM provider is not configured" in error_info["message"]

    # The API key is not exposed
    raw_response_text = json.dumps(data)
    assert "api_key" not in raw_response_text.lower() or settings.llm_api_key not in raw_response_text

    # Terminal SSE history contains exactly one failed status event
    sse_res = client.get(f"/v1/reviews/{job_id}/stream", headers=AUTH)
    assert sse_res.status_code == 200
    sse_text = sse_res.text
    assert "event: status" in sse_text
    assert "failed" in sse_text

    failed_status_count = 0
    for block in sse_text.strip().split("\n\n"):
        if "event: status" in block and '"failed"' in block:
            failed_status_count += 1
    assert failed_status_count == 1

    # GET /health still returns 200 afterward
    health_res = client.get("/health")
    assert health_res.status_code == 200
    assert health_res.json()["status"] == "ok"
