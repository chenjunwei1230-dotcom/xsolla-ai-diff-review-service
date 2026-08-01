import time
import pytest
from httpx import AsyncClient, ASGITransport

from app.main import app
from app.config import settings
from app.core.rate_limiter import SlidingWindowRateLimiter
from app.db.models import ReviewJob, SSEEvent
from app.db.session import serialized_write

VALID_AUTH_HEADER = {"Authorization": f"Bearer {settings.api_bearer_token}"}
SAMPLE_DIFF = """--- a/src/index.ts
+++ b/src/index.ts
@@ -1,3 +1,3 @@
 function test() {
-  console.log("old");
+  eval("code");
 }
"""


@pytest.fixture(autouse=True)
async def reset_rate_limiter():
    """Resets the rate limiter timestamps before each test."""
    limiter = getattr(app.state, "rate_limiter", None)
    if limiter:
        await limiter.reset()
    yield
    if limiter:
        await limiter.reset()


@pytest.mark.asyncio
async def test_post_reviews_rate_limiting_boundary_30_allowed_31st_429():
    """
    Genuine boundary test:
    - Verifies the first 30 authenticated POST requests are accepted (HTTP 202).
    - Verifies the 31st authenticated POST request returns HTTP 429 rate_limited error envelope.
    """
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        for i in range(30):
            res = await ac.post("/v1/reviews", json={"diff": SAMPLE_DIFF}, headers=VALID_AUTH_HEADER)
            assert res.status_code == 202, f"Request {i+1} failed with status {res.status_code}"
            assert "jobId" in res.json()

        # 31st request should be rate limited (429)
        res31 = await ac.post("/v1/reviews", json={"diff": SAMPLE_DIFF}, headers=VALID_AUTH_HEADER)
        assert res31.status_code == 429
        data = res31.json()
        assert "error" in data
        assert data["error"]["code"] == "rate_limited"
        assert isinstance(data["error"]["message"], str)
        assert len(data["error"]["message"]) > 0


@pytest.mark.asyncio
async def test_retry_after_header_formatting():
    """
    Asserts that HTTP 429 response contains a valid integer Retry-After header >= 1.
    Directly primes rate limiter timestamps to avoid creating unnecessary background review jobs.
    """
    limiter = getattr(app.state, "rate_limiter", None)
    assert limiter is not None
    now = time.monotonic()
    limiter.timestamps = [now] * 30

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.post("/v1/reviews", json={"diff": SAMPLE_DIFF}, headers=VALID_AUTH_HEADER)
        assert res.status_code == 429
        assert "retry-after" in res.headers

        retry_after_val = res.headers["retry-after"]
        assert retry_after_val.isdigit(), f"Retry-After header '{retry_after_val}' is not an integer string"
        retry_after_int = int(retry_after_val)
        assert retry_after_int >= 1, f"Retry-After value {retry_after_int} must be >= 1"


@pytest.mark.asyncio
async def test_sliding_window_expiration_with_fake_clock():
    """
    Verifies sliding-window expiration deterministically using a fake monotonic clock without sleep(60):
    - Fill 30 available slots at time T = 100.0.
    - Confirm the 31st request is denied and Retry-After is calculated as integer >= 1 (60).
    - Advance fake time to just before 60s boundary (T = 159.9) and confirm request remains denied (Retry-After == 1).
    - Advance beyond 60s boundary (T = 160.1) and confirm a new slot is allowed.
    """
    fake_now = 100.0

    def fake_clock() -> float:
        return fake_now

    limiter = SlidingWindowRateLimiter(max_requests=30, window_seconds=60.0, time_func=fake_clock)

    # Fill 30 available slots at T = 100.0
    for i in range(30):
        allowed, retry_after = await limiter.check_rate_limit()
        assert allowed is True, f"Request {i+1} should be permitted at time {fake_now}"
        assert retry_after is None

    # 31st request at T = 100.0 should be denied
    allowed, retry_after = await limiter.check_rate_limit()
    assert allowed is False
    assert retry_after == 60

    # Advance fake time to T = 159.9 (just before expiration)
    fake_now = 159.9
    allowed, retry_after = await limiter.check_rate_limit()
    assert allowed is False
    assert retry_after == 1

    # Advance fake time to T = 160.1 (beyond 60s boundary)
    fake_now = 160.1
    allowed, retry_after = await limiter.check_rate_limit()
    assert allowed is True
    assert retry_after is None


@pytest.mark.asyncio
async def test_unauthenticated_request_fails_with_401_and_does_not_consume_rate_limit_slot():
    """
    Proves unauthenticated requests are rejected with 401 before rate limiter executes
    and do not consume rate limiting slots. Uses a spy limiter installed on app.state.rate_limiter.
    """
    class SpyRateLimiter(SlidingWindowRateLimiter):
        def __init__(self, target_limiter: SlidingWindowRateLimiter):
            super().__init__(max_requests=target_limiter.max_requests, window_seconds=target_limiter.window_seconds)
            self.check_count = 0

        async def check_rate_limit(self) -> tuple[bool, int | None]:
            self.check_count += 1
            return await super().check_rate_limit()

    original_limiter = getattr(app.state, "rate_limiter", None)
    spy_limiter = SpyRateLimiter(original_limiter or SlidingWindowRateLimiter())
    app.state.rate_limiter = spy_limiter

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            # 1. Unauthenticated request -> HTTP 401
            res_unauth = await ac.post("/v1/reviews", json={"diff": SAMPLE_DIFF})
            assert res_unauth.status_code == 401
            data = res_unauth.json()
            assert data["error"]["code"] == "unauthorized"

            # Assert rate limiter check method was NEVER called for 401 request
            assert spy_limiter.check_count == 0, "Rate limiter check_rate_limit should not be called for unauthenticated request"
            assert len(spy_limiter.timestamps) == 0, "Unauthenticated request should not consume rate limit slot"

            # 2. Authenticated request -> HTTP 202 and rate limiter IS called
            res_auth = await ac.post("/v1/reviews", json={"diff": SAMPLE_DIFF}, headers=VALID_AUTH_HEADER)
            assert res_auth.status_code == 202
            assert spy_limiter.check_count == 1
            assert len(spy_limiter.timestamps) == 1
    finally:
        app.state.rate_limiter = original_limiter


@pytest.mark.asyncio
async def test_get_endpoints_exempt_from_rate_limiting():
    """
    Asserts that all GET endpoints remain accessible even when POST rate limit is exhausted:
    - Seeding a finished/terminal job in DB so GET /v1/reviews/{job_id}/stream replays history and completes cleanly.
    - Directly priming the rate limiter to exhausted state.
    - Proving GET /v1/reviews/{jobId}, GET /v1/reviews/{jobId}/stream, GET /health, and GET /spec are not rate limited.
    """
    job_id = "test-rate-limit-exempt-job-1"

    # Seed a terminal job in SQLite
    async with serialized_write() as session:
        session.add(ReviewJob(
            job_id=job_id,
            status="done",
            provider="mock",
            max_findings=100,
            diff_text=SAMPLE_DIFF,
        ))
        session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"done"}'))
        session.add(SSEEvent(
            job_id=job_id,
            event_type="done",
            data='{"total":0,"usage":{"inputBytes":0,"chunks":1,"cacheHit":false}}',
        ))

    # Prime rate limiter to exhausted state (30 timestamps)
    limiter = getattr(app.state, "rate_limiter", None)
    assert limiter is not None
    now = time.monotonic()
    limiter.timestamps = [now] * 30

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # Confirm POST is rate limited (429)
        res_post = await ac.post("/v1/reviews", json={"diff": SAMPLE_DIFF}, headers=VALID_AUTH_HEADER)
        assert res_post.status_code == 429

        # GET /v1/reviews/{jobId} must NOT be rate limited
        res_get_job = await ac.get(f"/v1/reviews/{job_id}", headers=VALID_AUTH_HEADER)
        assert res_get_job.status_code == 200
        assert res_get_job.json()["status"] == "done"

        # GET /v1/reviews/{jobId}/stream on finished job must NOT be rate limited and must close cleanly
        res_get_stream = await ac.get(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)
        assert res_get_stream.status_code == 200
        assert res_get_stream.headers["content-type"].startswith("text/event-stream")
        assert "event: done" in res_get_stream.text

        # GET /health must NOT be rate limited
        res_health = await ac.get("/health")
        assert res_health.status_code == 200
        assert res_health.json()["status"] == "ok"

        # GET /spec must NOT be rate limited
        res_spec = await ac.get("/spec")
        assert res_spec.status_code == 200
        assert res_spec.json()["limits"]["rateLimitPerMinute"] == 30


@pytest.mark.asyncio
async def test_app_isolation_and_rate_limiter_independence():
    """
    Verifies that separate create_app() instances receive isolated SlidingWindowRateLimiter instances,
    preventing rate limiter state leakage between app instances or tests.
    """
    from app.main import create_app

    app_a = create_app()
    app_b = create_app()

    limiter_a = getattr(app_a.state, "rate_limiter", None)
    limiter_b = getattr(app_b.state, "rate_limiter", None)

    assert limiter_a is not None
    assert limiter_b is not None
    assert limiter_a is not limiter_b

    # Modify state of limiter_a
    limiter_a.timestamps = [time.monotonic()] * 30

    # Confirm limiter_b remains unpolluted
    assert len(limiter_a.timestamps) == 30
    assert len(limiter_b.timestamps) == 0
