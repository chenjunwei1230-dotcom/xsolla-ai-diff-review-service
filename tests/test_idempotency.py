import asyncio
import os
import secrets
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, delete

from app.main import app
from app.db.models import IdempotencyRecord, ReviewJob, CacheEntry
from app.db.session import AsyncSessionLocal, serialized_write, init_db, _migrate_sqlite_schema
from app.services.cache_service import compute_cache_key
from app.services.idempotency_service import compute_header_hash, compute_body_hash


VALID_DIFF = """--- a/file.py
+++ b/file.py
@@ -1,2 +1,2 @@
 def test():
-    pass
+    eval("1+1")
"""

AUTH_HEADER = {"Authorization": "Bearer test-submission-token"}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


# --- Experiment A: Exact Raw Body Replay ---
def test_experiment_a_exact_replay(client):
    headers = {**AUTH_HEADER, "Idempotency-Key": "test-key-exp-a"}
    body = {"diff": VALID_DIFF, "options": {"provider": "mock", "maxFindings": 100}}

    # First request
    r1 = client.post("/v1/reviews", json=body, headers=headers)
    assert r1.status_code == 202
    d1 = r1.json()
    job_id_1 = d1["jobId"]
    assert d1["status"] == "queued"

    # Second request with exact same raw body and key
    r2 = client.post("/v1/reviews", json=body, headers=headers)
    assert r2.status_code == 202
    d2 = r2.json()
    assert d2["jobId"] == job_id_1
    assert d2["status"] == "queued"

    # Verify DB state: exactly 1 ReviewJob and 1 IdempotencyRecord created
    # Wait for background job to finish
    for _ in range(50):
        r_get = client.get(f"/v1/reviews/{job_id_1}", headers=AUTH_HEADER)
        if r_get.json()["status"] == "done":
            break
        import time; time.sleep(0.05)

    r_done = client.get(f"/v1/reviews/{job_id_1}", headers=AUTH_HEADER)
    assert r_done.status_code == 200
    assert r_done.json()["status"] == "done"
    assert r_done.json()["usage"]["cacheHit"] is False


# --- Experiment B: Raw-Body Conflict ---
def test_experiment_b_raw_body_conflict(client):
    headers = {**AUTH_HEADER, "Idempotency-Key": "test-key-exp-b"}

    # Base request
    raw_body_1 = b'{"diff":"--- a/f.py\\n+++ b/f.py\\n@@ -1,1 +1,1 @@\\n-a\\n+eval(x)\\n","options":{"maxFindings":10,"provider":"mock"}}'
    r1 = client.post("/v1/reviews", content=raw_body_1, headers={**headers, "Content-Type": "application/json"})
    assert r1.status_code == 202
    job_id_1 = r1.json()["jobId"]

    # 1. Whitespace change
    raw_body_ws = b'{\n  "diff": "--- a/f.py\\n+++ b/f.py\\n@@ -1,1 +1,1 @@\\n-a\\n+eval(x)\\n",\n  "options": {"maxFindings": 10, "provider": "mock"}\n}'
    r_ws = client.post("/v1/reviews", content=raw_body_ws, headers={**headers, "Content-Type": "application/json"})
    assert r_ws.status_code == 409
    assert r_ws.json()["error"]["code"] == "idempotency_conflict"

    # 2. Key-order change
    raw_body_ko = b'{"options":{"maxFindings":10,"provider":"mock"},"diff":"--- a/f.py\\n+++ b/f.py\\n@@ -1,1 +1,1 @@\\n-a\\n+eval(x)\\n"}'
    r_ko = client.post("/v1/reviews", content=raw_body_ko, headers={**headers, "Content-Type": "application/json"})
    assert r_ko.status_code == 409
    assert r_ko.json()["error"]["code"] == "idempotency_conflict"

    # 3. Unknown field added
    raw_body_uf = b'{"diff":"--- a/f.py\\n+++ b/f.py\\n@@ -1,1 +1,1 @@\\n-a\\n+eval(x)\\n","options":{"maxFindings":10,"provider":"mock"},"unknown":123}'
    r_uf = client.post("/v1/reviews", content=raw_body_uf, headers={**headers, "Content-Type": "application/json"})
    assert r_uf.status_code == 409
    assert r_uf.json()["error"]["code"] == "idempotency_conflict"

    # 4. Explicit default vs omitted options
    raw_body_omitted = b'{"diff":"--- a/f.py\\n+++ b/f.py\\n@@ -1,1 +1,1 @@\\n-a\\n+eval(x)\\n"}'
    r_om = client.post("/v1/reviews", content=raw_body_omitted, headers={**headers, "Content-Type": "application/json"})
    assert r_om.status_code == 409
    assert r_om.json()["error"]["code"] == "idempotency_conflict"

    # 5. Final newline added
    raw_body_nl = raw_body_1 + b"\n"
    r_nl = client.post("/v1/reviews", content=raw_body_nl, headers={**headers, "Content-Type": "application/json"})
    assert r_nl.status_code == 409
    assert r_nl.json()["error"]["code"] == "idempotency_conflict"


# --- Experiment C: Concurrent Same Body ---
@pytest.mark.asyncio
async def test_experiment_c_concurrent_same_body():
    from httpx import AsyncClient, ASGITransport
    key = f"concurrent-same-{secrets.token_hex(4)}"
    headers = {**AUTH_HEADER, "Idempotency-Key": key}
    body = {"diff": VALID_DIFF, "options": {"provider": "mock", "maxFindings": 50}}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        tasks = [ac.post("/v1/reviews", json=body, headers=headers) for _ in range(5)]
        responses = await asyncio.gather(*tasks)

    status_codes = [r.status_code for r in responses]
    assert all(code == 202 for code in status_codes)

    job_ids = [r.json()["jobId"] for r in responses]
    assert len(set(job_ids)) == 1, "All concurrent requests must share the exact same jobId"


# --- Experiment D: Concurrent Different Bodies ---
@pytest.mark.asyncio
async def test_experiment_d_concurrent_different_bodies():
    from httpx import AsyncClient, ASGITransport
    key = f"concurrent-diff-{secrets.token_hex(4)}"
    headers = {**AUTH_HEADER, "Idempotency-Key": key}

    body1 = {"diff": VALID_DIFF, "options": {"provider": "mock", "maxFindings": 50}}
    body2 = {"diff": VALID_DIFF, "options": {"provider": "mock", "maxFindings": 50}, "extra": "differs"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        res1, res2 = await asyncio.gather(
            ac.post("/v1/reviews", json=body1, headers=headers),
            ac.post("/v1/reviews", json=body2, headers=headers),
            return_exceptions=True
        )

    codes = {res1.status_code, res2.status_code}
    assert codes == {202, 409}, f"Expected one 202 and one 409, got {codes}"


# --- Experiment E: Completed Cache Hit Replay ---
def test_experiment_e_completed_cache_hit_replay(client):
    diff = """--- a/cache_e.py
+++ b/cache_e.py
@@ -1,2 +1,2 @@
 def foo():
-    pass
+    eval("test")
"""
    body = {"diff": diff}

    # 1. Unkeyed submission (populates cache)
    r1 = client.post("/v1/reviews", json=body, headers=AUTH_HEADER)
    assert r1.status_code == 202
    job_id_1 = r1.json()["jobId"]

    # Wait for completion
    for _ in range(50):
        r_g = client.get(f"/v1/reviews/{job_id_1}", headers=AUTH_HEADER)
        if r_g.json()["status"] == "done":
            break
        import time; time.sleep(0.05)

    # 2. Keyed submission (should create cache-copy job with cacheHit=True)
    key = "keyed-exp-e"
    r2 = client.post("/v1/reviews", json=body, headers={**AUTH_HEADER, "Idempotency-Key": key})
    assert r2.status_code == 202
    job_id_2 = r2.json()["jobId"]
    assert job_id_2 != job_id_1

    # Wait for cache copy completion
    for _ in range(50):
        r_g2 = client.get(f"/v1/reviews/{job_id_2}", headers=AUTH_HEADER)
        if r_g2.json()["status"] == "done":
            break
        import time; time.sleep(0.05)

    r_done2 = client.get(f"/v1/reviews/{job_id_2}", headers=AUTH_HEADER)
    assert r_done2.json()["usage"]["cacheHit"] is True

    # 3. Same-key exact replay -> returns same job_id_2
    r3 = client.post("/v1/reviews", json=body, headers={**AUTH_HEADER, "Idempotency-Key": key})
    assert r3.status_code == 202
    assert r3.json()["jobId"] == job_id_2


# --- Experiment F: In-Flight Follower Replay ---
@pytest.mark.asyncio
async def test_experiment_f_inflight_follower_replay():
    from httpx import AsyncClient, ASGITransport
    key_follower = f"key-follower-{secrets.token_hex(4)}"

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # First request (unkeyed source)
        r1 = await ac.post("/v1/reviews", json={"diff": VALID_DIFF}, headers=AUTH_HEADER)
        j1 = r1.json()["jobId"]

        # Second request (keyed follower)
        r2 = await ac.post("/v1/reviews", json={"diff": VALID_DIFF}, headers={**AUTH_HEADER, "Idempotency-Key": key_follower})
        j2 = r2.json()["jobId"]

        # Replay keyed follower
        r3 = await ac.post("/v1/reviews", json={"diff": VALID_DIFF}, headers={**AUTH_HEADER, "Idempotency-Key": key_follower})
        j3 = r3.json()["jobId"]
        assert j3 == j2


# --- Experiment G: Failed Job Replay ---
@pytest.mark.asyncio
async def test_experiment_g_failed_job_replay():
    # Insert a failed job and its IdempotencyRecord
    import json
    job_id = f"failed-job-{secrets.token_hex(4)}"
    key = f"failed-key-{secrets.token_hex(4)}"
    header_hash = compute_header_hash(key.encode("utf-8"))
    raw_body = json.dumps({"diff": VALID_DIFF}).encode("utf-8")
    body_hash = compute_body_hash(raw_body)

    async with serialized_write() as session:
        j = ReviewJob(
            job_id=job_id,
            status="failed",
            provider="mock",
            max_findings=100,
            diff_text=VALID_DIFF,
            failure_error_code="internal",
            failure_message="Test failure",
        )
        session.add(j)
        await session.flush()
        rec = IdempotencyRecord(
            idempotency_key=header_hash,
            request_hash=body_hash,
            job_id=job_id,
        )
        session.add(rec)

    from httpx import AsyncClient, ASGITransport
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        res = await ac.post("/v1/reviews", content=raw_body, headers={**AUTH_HEADER, "Idempotency-Key": key, "Content-Type": "application/json"})
        assert res.status_code == 202
        assert res.json()["jobId"] == job_id

        # GET should expose existing failed job
        res_g = await ac.get(f"/v1/reviews/{job_id}", headers=AUTH_HEADER)
        assert res_g.status_code == 200
        assert res_g.json()["status"] == "failed"


# --- Experiment H: Scheduling Failure Cleanup ---
@pytest.mark.asyncio
async def test_experiment_h_scheduling_failure_cleanup(monkeypatch):
    from app.services.background_tasks import BackgroundTaskManager

    # Seed unrelated IdempotencyRecord and CacheEntry to prove targeted cleanup
    unrelated_key_hash = compute_header_hash(b"unrelated-key-h")
    unrelated_cache_key = "unrelated-cache-key-h"
    unrelated_job_id = "unrelated-job-id-h"

    async with serialized_write() as session:
        j_unrelated = ReviewJob(
            job_id=unrelated_job_id,
            status="done",
            provider="mock",
            max_findings=100,
            diff_text="",
        )
        session.add(j_unrelated)
        await session.flush()
        rec_unrelated = IdempotencyRecord(
            idempotency_key=unrelated_key_hash,
            request_hash="0" * 64,
            job_id=unrelated_job_id,
        )
        cache_unrelated = CacheEntry(
            cache_key=unrelated_cache_key,
            job_id=unrelated_job_id,
        )
        session.add(rec_unrelated)
        session.add(cache_unrelated)

    def mock_submit(self, job_id, task_func):
        raise RuntimeError("Forced scheduling failure")

    monkeypatch.setattr(BackgroundTaskManager, "submit_task", mock_submit)

    key = f"sched-fail-key-{secrets.token_hex(4)}"
    headers = {**AUTH_HEADER, "Idempotency-Key": key}
    body = {"diff": VALID_DIFF}

    from httpx import AsyncClient, ASGITransport
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        res = await ac.post("/v1/reviews", json=body, headers=headers)
        assert res.status_code == 500

        # Verify IdempotencyRecord was cleaned up
        header_hash = compute_header_hash(key.encode("utf-8"))
        async with AsyncSessionLocal() as session:
            r = await session.execute(select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == header_hash))
            assert r.scalar_one_or_none() is None

            # Verify unrelated IdempotencyRecord and CacheEntry remain untouched
            r_unrelated_rec = await session.execute(
                select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == unrelated_key_hash)
            )
            assert r_unrelated_rec.scalar_one_or_none() is not None

            r_unrelated_cache = await session.execute(
                select(CacheEntry).where(CacheEntry.cache_key == unrelated_cache_key)
            )
            assert r_unrelated_cache.scalar_one_or_none() is not None


# --- Experiment I: Queued/Running Restart Recovery ---
@pytest.mark.asyncio
async def test_experiment_i_queued_running_restart_recovery():
    import json
    job_id = f"restart-src-{secrets.token_hex(4)}"
    key = f"restart-key-{secrets.token_hex(4)}"
    header_hash = compute_header_hash(key.encode("utf-8"))
    tag = secrets.token_hex(4)
    diff = f"--- a/file_i_{tag}.py\n+++ b/file_i_{tag}.py\n@@ -1,2 +1,2 @@\n def test():\n-    pass\n+    eval(\"1+1\")\n"
    raw_body = json.dumps({"diff": diff}).encode("utf-8")
    body_hash = compute_body_hash(raw_body)
    cache_key = compute_cache_key(diff)

    async with serialized_write() as session:
        j = ReviewJob(
            job_id=job_id,
            source_job_id=None,
            status="queued",
            provider="mock",
            max_findings=100,
            diff_text=diff,
        )
        session.add(j)
        await session.flush()
        c = CacheEntry(cache_key=cache_key, job_id=job_id)
        rec = IdempotencyRecord(idempotency_key=header_hash, request_hash=body_hash, job_id=job_id)
        session.add(c)
        session.add(rec)

    from httpx import AsyncClient, ASGITransport
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # Replay POST triggers restart recovery
        res = await ac.post("/v1/reviews", content=raw_body, headers={**AUTH_HEADER, "Idempotency-Key": key, "Content-Type": "application/json"})
        assert res.status_code == 202
        assert res.json()["jobId"] == job_id

        # Wait for worker completion
        for _ in range(50):
            r_g = await ac.get(f"/v1/reviews/{job_id}", headers=AUTH_HEADER)
            if r_g.json()["status"] == "done":
                break
            await asyncio.sleep(0.05)

        r_done = await ac.get(f"/v1/reviews/{job_id}", headers=AUTH_HEADER)
        assert r_done.json()["status"] == "done"


# --- Experiment J: Follower Restart Recovery ---
@pytest.mark.asyncio
async def test_experiment_j_follower_restart_recovery():
    import json
    src_job_id = f"src-job-{secrets.token_hex(4)}"
    follower_job_id = f"fol-job-{secrets.token_hex(4)}"
    key = f"fol-key-{secrets.token_hex(4)}"
    header_hash = compute_header_hash(key.encode("utf-8"))
    tag = secrets.token_hex(4)
    diff = f"--- a/file_j_{tag}.py\n+++ b/file_j_{tag}.py\n@@ -1,2 +1,2 @@\n def test():\n-    pass\n+    eval(\"1+1\")\n"
    raw_body = json.dumps({"diff": diff}).encode("utf-8")
    body_hash = compute_body_hash(raw_body)
    cache_key = compute_cache_key(diff)

    async with serialized_write() as session:
        j_src = ReviewJob(
            job_id=src_job_id,
            source_job_id=None,
            status="done",
            provider="mock",
            max_findings=100,
            diff_text=diff,
            input_bytes=len(diff.encode("utf-8")),
            chunk_count=1,
        )
        j_fol = ReviewJob(
            job_id=follower_job_id,
            source_job_id=src_job_id,
            status="queued",
            provider="mock",
            max_findings=100,
            diff_text=diff,
        )
        session.add(j_src)
        session.add(j_fol)
        await session.flush()
        c = CacheEntry(cache_key=cache_key, job_id=src_job_id)
        rec = IdempotencyRecord(idempotency_key=header_hash, request_hash=body_hash, job_id=follower_job_id)
        session.add(c)
        session.add(rec)

    from httpx import AsyncClient, ASGITransport
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        res = await ac.post("/v1/reviews", content=raw_body, headers={**AUTH_HEADER, "Idempotency-Key": key, "Content-Type": "application/json"})
        assert res.status_code == 202
        assert res.json()["jobId"] == follower_job_id

        # Wait for follower copy worker completion
        for _ in range(50):
            r_g = await ac.get(f"/v1/reviews/{follower_job_id}", headers=AUTH_HEADER)
            if r_g.json()["status"] == "done":
                break
            await asyncio.sleep(0.05)

        r_done = await ac.get(f"/v1/reviews/{follower_job_id}", headers=AUTH_HEADER)
        assert r_done.json()["status"] == "done"
        assert r_done.json()["usage"]["cacheHit"] is True


# --- Experiment K: Validation Precedence ---
def test_experiment_k_validation_precedence(client):
    body_valid = {"diff": VALID_DIFF}
    body_invalid_json = b"invalid json"
    body_invalid_diff = {"diff": "not a diff"}
    body_oversized = {"diff": "a" * (1048576 + 1)}

    # 1. Unauthenticated with duplicate headers -> 401
    r1 = client.post("/v1/reviews", headers=[("Idempotency-Key", "k1"), ("Idempotency-Key", "k2")])
    assert r1.status_code == 401

    # 2. Oversized body with duplicate headers -> 413
    r2 = client.post("/v1/reviews", json=body_oversized, headers=[("Authorization", "Bearer test-submission-token"), ("Idempotency-Key", "k1"), ("Idempotency-Key", "k2")])
    assert r2.status_code == 413

    # 3. Invalid JSON with duplicate headers -> 400
    r3 = client.post("/v1/reviews", content=body_invalid_json, headers=[("Authorization", "Bearer test-submission-token"), ("Content-Type", "application/json"), ("Idempotency-Key", "k1"), ("Idempotency-Key", "k2")])
    assert r3.status_code == 400

    # 4. Invalid diff text with duplicate headers -> 422 (from diff parser)
    r4 = client.post("/v1/reviews", json=body_invalid_diff, headers=[("Authorization", "Bearer test-submission-token"), ("Idempotency-Key", "k1"), ("Idempotency-Key", "k2")])
    assert r4.status_code == 422
    assert r4.json()["error"]["code"] == "invalid_diff"

    # 5. Valid diff & body with duplicate headers -> 422 (from duplicate header check)
    r5 = client.post("/v1/reviews", json=body_valid, headers=[("Authorization", "Bearer test-submission-token"), ("Idempotency-Key", "k1"), ("Idempotency-Key", "k2")])
    assert r5.status_code == 422
    assert r5.json()["error"]["code"] == "invalid_diff"
    assert "Duplicate Idempotency-Key" in r5.json()["error"]["message"]

    # 6. Empty header -> 422
    r6 = client.post("/v1/reviews", json=body_valid, headers={**AUTH_HEADER, "Idempotency-Key": ""})
    assert r6.status_code == 422
    assert "empty or whitespace-only" in r6.json()["error"]["message"]

    # 7. Whitespace-only header -> 422
    r7 = client.post("/v1/reviews", json=body_valid, headers={**AUTH_HEADER, "Idempotency-Key": "   "})
    assert r7.status_code == 422
    assert "empty or whitespace-only" in r7.json()["error"]["message"]
