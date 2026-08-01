import asyncio
import json
import os
import tempfile
import pytest
from typing import Optional
from fastapi import FastAPI
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, delete

from app.api.auth import AuthenticationMiddleware
from app.api.streams import router as streams_router
from app.main import app
from app.config import settings
from app.db.models import ReviewJob, SSEEvent, FindingRecord
from app.db.session import AsyncSessionLocal, serialized_write, init_db
from app.services.sse_service import (
    ApplicationShutdownError,
    SseEventCoordinator,
    SubscriptionToken,
    extract_last_event_id_from_scope,
    serialize_event_data,
)

VALID_AUTH_HEADER = {"Authorization": f"Bearer {settings.api_bearer_token}"}

SAMPLE_DIFF = """--- a/src/index.ts
+++ b/src/index.ts
@@ -1,3 +1,3 @@
 function test() {
-  console.log("old");
+  eval("code");
 }
"""


class AsgiStreamTestClient:
    """
    Lightweight, unbuffered ASGI streaming harness.
    Directly invokes target_app(scope, receive, send), capturing http.response.start
    and individual http.response.body messages incrementally as they are sent.
    Supports sending real http.disconnect messages.
    """
    def __init__(self, target_app):
        self.target_app = target_app
        self.status_code: Optional[int] = None
        self.headers: dict[str, str] = {}
        self.chunks: list[bytes] = []
        self._chunk_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.response_started = asyncio.Event()
        self.disconnected = False
        self._receive_queue: asyncio.Queue = asyncio.Queue()
        self._task: Optional[asyncio.Task] = None

    async def start_stream(self, path: str, headers: Optional[dict] = None) -> None:
        raw_headers = []
        if headers:
            for k, v in headers.items():
                raw_headers.append((k.lower().encode("latin1"), v.encode("latin1")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": raw_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "state": {},
        }

        await self._receive_queue.put({"type": "http.request", "body": b"", "more_body": False})

        async def _receive():
            return await self._receive_queue.get()

        async def _send(message):
            m_type = message["type"]
            if m_type == "http.response.start":
                self.status_code = message["status"]
                self.headers = {k.decode("latin1"): v.decode("latin1") for k, v in message.get("headers", [])}
                self.response_started.set()
            elif m_type == "http.response.body":
                body = message.get("body", b"")
                if body:
                    self.chunks.append(body)
                    await self._chunk_queue.put(body)

        self._task = asyncio.create_task(self.target_app(scope, _receive, _send))

    async def send_disconnect(self) -> None:
        self.disconnected = True
        await self._receive_queue.put({"type": "http.disconnect"})

    async def wait_for_started(self, timeout: float = 2.0) -> None:
        await asyncio.wait_for(self.response_started.wait(), timeout=timeout)

    async def wait_for_chunk(self, timeout: float = 2.0) -> bytes:
        return await asyncio.wait_for(self._chunk_queue.get(), timeout=timeout)

    async def wait_for_completion(self, timeout: float = 2.0) -> None:
        if self._task:
            await asyncio.wait_for(self._task, timeout=timeout)


def _make_test_app(task_mgr, cache_coord, sse_coord):
    test_app = FastAPI()
    test_app.add_middleware(AuthenticationMiddleware)
    test_app.include_router(streams_router)
    test_app.state.task_manager = task_mgr
    test_app.state.cache_coordinator = cache_coord
    test_app.state.sse_coordinator = sse_coord
    return test_app


@pytest.mark.asyncio
async def test_sse_endpoint_requires_authentication():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await ac.get("/v1/reviews/job-123/stream")
        assert response.status_code == 401
        data = response.json()
        assert data["error"]["code"] == "unauthorized"

        response_bad_token = await ac.get(
            "/v1/reviews/job-123/stream",
            headers={"Authorization": "Bearer wrong-token"}
        )
        assert response_bad_token.status_code == 401
        assert response_bad_token.json()["error"]["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_sse_endpoint_unknown_job_404():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await ac.get("/v1/reviews/non-existent-job/stream", headers=VALID_AUTH_HEADER)
        assert response.status_code == 404
        data = response.json()
        assert data["error"]["code"] == "not_found"
        assert data["error"]["message"] == "Job not found"


@pytest.mark.asyncio
async def test_sse_stream_exact_success_sequence():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        post_res = await ac.post("/v1/reviews", json={"diff": SAMPLE_DIFF}, headers=VALID_AUTH_HEADER)
        assert post_res.status_code == 202
        job_id = post_res.json()["jobId"]

        stream_res = await ac.get(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)
        assert stream_res.status_code == 200
        assert stream_res.headers["content-type"].startswith("text/event-stream")

        content = stream_res.text
        blocks = [b.strip() for b in content.strip().split("\n\n") if b.strip()]

        events = []
        for block in blocks:
            lines = block.split("\n")
            evt_type = None
            data_str = None
            for line in lines:
                if line.startswith("event: "):
                    evt_type = line[7:]
                elif line.startswith("data: "):
                    data_str = line[6:]
            events.append((evt_type, data_str))

        assert len(events) >= 4
        assert events[0] == ("status", '{"status":"queued"}')
        assert events[1] == ("status", '{"status":"running"}')
        assert events[-2] == ("status", '{"status":"done"}')
        assert events[-1][0] == "done"
        assert '"total":1' in events[-1][1]


@pytest.mark.asyncio
async def test_failed_sse_event_format():
    job_id = "failed-job-test-1"
    async with serialized_write() as session:
        job = ReviewJob(
            job_id=job_id,
            status="failed",
            provider="mock",
            max_findings=100,
            diff_text=SAMPLE_DIFF,
            failure_error_code="internal",
            failure_message="Test failure",
        )
        session.add(job)
        session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"queued"}'))
        session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"running"}'))
        session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"failed"}'))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.get(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)
        assert res.status_code == 200
        text = res.text
        assert 'event: status\ndata: {"status":"failed"}' in text
        assert "event: error" not in text


@pytest.mark.asyncio
async def test_last_event_id_ascii_only_parsing():
    assert extract_last_event_id_from_scope({"headers": []}) == (0, None)
    assert extract_last_event_id_from_scope({"headers": [(b"last-event-id", b"123")]}) == (123, None)
    assert extract_last_event_id_from_scope({"headers": [(b"last-event-id", b"0")]}) == (0, None)
    assert extract_last_event_id_from_scope({"headers": [(b"last-event-id", b"12"), (b"last-event-id", b"34")]}) == (None, "duplicate")
    assert extract_last_event_id_from_scope({"headers": [(b"last-event-id", b"")]}) == (None, "empty")
    assert extract_last_event_id_from_scope({"headers": [(b"last-event-id", b" 123 ")]}) == (None, "invalid")
    assert extract_last_event_id_from_scope({"headers": [(b"last-event-id", b"+123")]}) == (None, "invalid")
    assert extract_last_event_id_from_scope({"headers": [(b"last-event-id", b"-5")]}) == (None, "invalid")
    assert extract_last_event_id_from_scope({"headers": [(b"last-event-id", b"abc")]}) == (None, "invalid")
    assert extract_last_event_id_from_scope({"headers": [(b"last-event-id", b"99999999999999999999999999")]}) == (None, "invalid")


@pytest.mark.asyncio
async def test_last_event_id_header_validation_responses():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res_neg = await ac.get(
            "/v1/reviews/job-1/stream",
            headers={**VALID_AUTH_HEADER, "Last-Event-ID": "-1"}
        )
        assert res_neg.status_code == 400
        assert res_neg.json()["error"]["code"] == "invalid_json"

        res_space = await ac.get(
            "/v1/reviews/job-1/stream",
            headers={**VALID_AUTH_HEADER, "Last-Event-ID": " 10 "}
        )
        assert res_space.status_code == 400
        assert res_space.json()["error"]["code"] == "invalid_json"


@pytest.mark.asyncio
async def test_cross_job_and_unknown_last_event_id_rejected():
    job_1 = "job-cross-1"
    job_2 = "job-cross-2"
    evt_id_1 = None

    async with serialized_write() as session:
        j1 = ReviewJob(job_id=job_1, status="done", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF)
        j2 = ReviewJob(job_id=job_2, status="done", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF)
        session.add(j1)
        session.add(j2)
        e1 = SSEEvent(job_id=job_1, event_type="done", data='{"total":0,"usage":{"inputBytes":0,"chunks":1,"cacheHit":false}}')
        session.add(e1)

    async with AsyncSessionLocal() as session:
        res = await session.execute(select(SSEEvent).where(SSEEvent.job_id == job_1))
        evt_id_1 = res.scalar_one().id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res_cross = await ac.get(
            f"/v1/reviews/{job_2}/stream",
            headers={**VALID_AUTH_HEADER, "Last-Event-ID": str(evt_id_1)}
        )
        assert res_cross.status_code == 400
        assert res_cross.json()["error"]["code"] == "invalid_json"

        res_unknown = await ac.get(
            f"/v1/reviews/{job_1}/stream",
            headers={**VALID_AUTH_HEADER, "Last-Event-ID": "9999999"}
        )
        assert res_unknown.status_code == 400
        assert res_unknown.json()["error"]["code"] == "invalid_json"


@pytest.mark.asyncio
async def test_terminal_integrity_and_acknowledged_cursor():
    job_id = "job-term-ack-1"
    term_evt_id = None

    async with serialized_write() as session:
        j = ReviewJob(job_id=job_id, status="done", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF)
        session.add(j)
        session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"done"}'))
        e = SSEEvent(job_id=job_id, event_type="done", data='{"total":0,"usage":{"inputBytes":0,"chunks":1,"cacheHit":false}}')
        session.add(e)

    async with AsyncSessionLocal() as session:
        res = await session.execute(select(SSEEvent).where(SSEEvent.job_id == job_id, SSEEvent.event_type == "done"))
        term_evt_id = res.scalar_one().id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res = await ac.get(
            f"/v1/reviews/{job_id}/stream",
            headers={**VALID_AUTH_HEADER, "Last-Event-ID": str(term_evt_id)}
        )
        assert res.status_code == 200
        assert res.text == ""


@pytest.mark.asyncio
async def test_terminal_corruption_cases_http_preflight():
    # Preflight tests for all 7 corrupt history cases returning HTTP 500 internal envelope

    # Case 1: Terminal event missing
    j1 = "c-1"
    async with serialized_write() as session:
        session.add(ReviewJob(job_id=j1, status="done", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF))
        session.add(SSEEvent(job_id=j1, event_type="status", data='{"status":"running"}'))

    # Case 2: Duplicate done events
    j2 = "c-2"
    async with serialized_write() as session:
        session.add(ReviewJob(job_id=j2, status="done", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF))
        session.add(SSEEvent(job_id=j2, event_type="done", data='{"total":0,"usage":{}}'))
        session.add(SSEEvent(job_id=j2, event_type="done", data='{"total":0,"usage":{}}'))

    # Case 3: Duplicate failed events
    j3 = "c-3"
    async with serialized_write() as session:
        session.add(ReviewJob(job_id=j3, status="failed", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF))
        session.add(SSEEvent(job_id=j3, event_type="status", data='{"status":"failed"}'))
        session.add(SSEEvent(job_id=j3, event_type="status", data='{"status":"failed"}'))

    # Case 4: Both done and failed terminal events
    j4 = "c-4"
    async with serialized_write() as session:
        session.add(ReviewJob(job_id=j4, status="done", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF))
        session.add(SSEEvent(job_id=j4, event_type="status", data='{"status":"failed"}'))
        session.add(SSEEvent(job_id=j4, event_type="done", data='{"total":0,"usage":{}}'))

    # Case 5: Done job with only failed terminal
    j5 = "c-5"
    async with serialized_write() as session:
        session.add(ReviewJob(job_id=j5, status="done", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF))
        session.add(SSEEvent(job_id=j5, event_type="status", data='{"status":"failed"}'))

    # Case 6: Failed job with only done terminal
    j6 = "c-6"
    async with serialized_write() as session:
        session.add(ReviewJob(job_id=j6, status="failed", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF))
        session.add(SSEEvent(job_id=j6, event_type="done", data='{"total":0,"usage":{}}'))

    # Case 7: Event after valid terminal event
    j7 = "c-7"
    async with serialized_write() as session:
        session.add(ReviewJob(job_id=j7, status="done", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF))
        session.add(SSEEvent(job_id=j7, event_type="done", data='{"total":0,"usage":{}}'))
        session.add(SSEEvent(job_id=j7, event_type="status", data='{"status":"running"}'))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        for corrupt_id in (j1, j2, j3, j4, j5, j6, j7):
            res = await ac.get(f"/v1/reviews/{corrupt_id}/stream", headers=VALID_AUTH_HEADER)
            assert res.status_code == 500
            assert res.json()["error"]["code"] == "internal"


@pytest.mark.asyncio
async def test_incremental_sse_delivery_single_client():
    gate = asyncio.Event()
    job_id = "inc-single-job-1"

    async with serialized_write() as session:
        j = ReviewJob(job_id=job_id, status="queued", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF)
        session.add(j)
        session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"queued"}'))

    async def _worker():
        await gate.wait()
        async with serialized_write() as session:
            res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = res.scalar_one()
            job.status = "running"
            session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"running"}'))
            session.add(SSEEvent(job_id=job_id, event_type="finding", data='{"id":"F-1"}'))
        await app.state.sse_coordinator.notify_job_event(job_id)

        await asyncio.sleep(0.05)
        async with serialized_write() as session:
            res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = res.scalar_one()
            job.status = "done"
            session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"done"}'))
            session.add(SSEEvent(job_id=job_id, event_type="done", data='{"total":1,"usage":{"inputBytes":10,"chunks":1,"cacheHit":false}}'))
        await app.state.sse_coordinator.notify_job_event(job_id)

    worker_task = asyncio.create_task(_worker())

    client = AsgiStreamTestClient(app)
    await client.start_stream(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)

    await client.wait_for_started()
    assert client.status_code == 200
    assert client.headers["content-type"].startswith("text/event-stream")

    chunk1 = await client.wait_for_chunk()
    assert b'{"status":"queued"}' in chunk1

    # Verify review job is NOT terminal while gate is still locked
    async with AsyncSessionLocal() as session:
        res_j = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
        assert res_j.scalar_one().status == "queued"

    # Release worker gate
    gate.set()

    # Receive future incremental chunks
    chunk2 = await client.wait_for_chunk()
    assert b'{"status":"running"}' in chunk2 or b'{"id":"F-1"}' in chunk2

    await client.wait_for_completion()
    all_content = b"".join(client.chunks).decode("utf-8")
    assert "event: done" in all_content
    assert '"total":1' in all_content

    await worker_task


@pytest.mark.asyncio
async def test_incremental_sse_delivery_two_clients():
    gate = asyncio.Event()
    job_id = "inc-two-clients-job-1"

    async with serialized_write() as session:
        j = ReviewJob(job_id=job_id, status="queued", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF)
        session.add(j)
        session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"queued"}'))

    async def _worker():
        await gate.wait()
        async with serialized_write() as session:
            res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = res.scalar_one()
            job.status = "done"
            session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"done"}'))
            session.add(SSEEvent(job_id=job_id, event_type="done", data='{"total":0,"usage":{"inputBytes":0,"chunks":1,"cacheHit":false}}'))
        await app.state.sse_coordinator.notify_job_event(job_id)

    worker_task = asyncio.create_task(_worker())

    client1 = AsgiStreamTestClient(app)
    client2 = AsgiStreamTestClient(app)

    await client1.start_stream(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)
    await client2.start_stream(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)

    await client1.wait_for_started()
    await client2.wait_for_started()

    # Verify coordinator subscriber count is exactly 2
    coord = app.state.sse_coordinator
    chan = coord._channels.get(job_id)
    assert chan is not None
    assert chan.subscriber_count == 2

    # Release worker gate
    gate.set()

    await client1.wait_for_completion()
    await client2.wait_for_completion()

    text1 = b"".join(client1.chunks).decode("utf-8")
    text2 = b"".join(client2.chunks).decode("utf-8")
    assert text1 == text2
    assert "event: done" in text1

    # Verify subscriber state is removed after both streams close
    assert job_id not in coord._channels

    await worker_task


@pytest.mark.asyncio
async def test_real_asgi_disconnect_behavior():
    gate = asyncio.Event()
    job_id = "real-disc-job-1"

    async with serialized_write() as session:
        j = ReviewJob(job_id=job_id, status="queued", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF)
        session.add(j)
        session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"queued"}'))

    did_complete = False

    async def _worker():
        nonlocal did_complete
        await gate.wait()
        async with serialized_write() as session:
            res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = res.scalar_one()
            job.status = "done"
            session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"done"}'))
            session.add(SSEEvent(job_id=job_id, event_type="done", data='{"total":0,"usage":{"inputBytes":0,"chunks":1,"cacheHit":false}}'))
        did_complete = True

    worker_task = asyncio.create_task(_worker())

    client = AsgiStreamTestClient(app)
    await client.start_stream(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)
    await client.wait_for_started()

    coord = app.state.sse_coordinator
    assert coord._channels[job_id].subscriber_count == 1

    # Send real http.disconnect message
    await client.send_disconnect()
    await asyncio.sleep(0.05)

    # Verify subscriber count reaches 0 and channel is removed
    assert job_id not in coord._channels

    # Release worker gate: review task must NOT be cancelled!
    gate.set()
    await worker_task
    assert did_complete

    # Verify persisted SSE history remains complete and replayable
    async with AsyncSessionLocal() as session:
        res_j = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
        assert res_j.scalar_one().status == "done"
        res_e = await session.execute(select(SSEEvent).where(SSEEvent.job_id == job_id))
        assert len(res_e.scalars().all()) == 3


@pytest.mark.asyncio
async def test_full_application_restart_lifespan_integration():
    db_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    db_file.close()

    import app.db.session as db_sess_mod
    orig_engine = db_sess_mod.engine
    orig_session_factory = db_sess_mod.AsyncSessionLocal

    try:
        from app.main import create_app, lifespan
        from app.db.session import create_engine_and_session
        from app.services.review_jobs import recover_and_schedule_idempotent_job

        db_url = f"sqlite+aiosqlite:///{db_file.name}"
        job_id = "restart-app-job-1"

        # --- APP INSTANCE A ---
        engine_a, session_factory_a = create_engine_and_session(db_url)
        db_sess_mod.engine = engine_a
        db_sess_mod.AsyncSessionLocal = session_factory_a
        await init_db(engine_a)

        app_a = create_app()
        async with lifespan(app_a):
            async with session_factory_a() as session:
                async with session.begin():
                    j = ReviewJob(job_id=job_id, status="running", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF)
                    session.add(j)
                    session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"queued"}'))
                    session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"running"}'))

        await engine_a.dispose()
        engine_a = None

        # --- APP INSTANCE B ---
        engine_b, session_factory_b = create_engine_and_session(db_url)
        db_sess_mod.engine = engine_b
        db_sess_mod.AsyncSessionLocal = session_factory_b
        await init_db(engine_b)

        app_b = create_app()
        async with lifespan(app_b):
            sse_coord_b = app_b.state.sse_coordinator
            task_mgr_b = app_b.state.task_manager
            job_runner_b = app_b.state.job_runner
            cache_coord_b = app_b.state.cache_coordinator

            async with session_factory_b() as session:
                res_j = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                recovered_job = res_j.scalar_one()

            await recover_and_schedule_idempotent_job(
                job=recovered_job,
                task_manager=task_mgr_b,
                job_runner=job_runner_b,
                cache_coordinator=cache_coord_b,
                sse_coordinator=sse_coord_b,
            )

            for _ in range(50):
                async with session_factory_b() as session:
                    res_j2 = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                    j2 = res_j2.scalar_one()
                    if j2.status == "done":
                        break
                await asyncio.sleep(0.05)

            async with session_factory_b() as session:
                res_e = await session.execute(select(SSEEvent).where(SSEEvent.job_id == job_id).order_by(SSEEvent.id.asc()))
                events_b = res_e.scalars().all()
                event_types = [e.event_type for e in events_b]

                assert event_types.count("done") == 1
                running_statuses = [e for e in events_b if e.event_type == "status" and '"running"' in e.data]
                assert len(running_statuses) == 1
                queued_statuses = [e for e in events_b if e.event_type == "status" and '"queued"' in e.data]
                assert len(queued_statuses) == 1

            async with AsyncClient(transport=ASGITransport(app=app_b), base_url="http://test") as ac_b:
                res_stream_b = await ac_b.get(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)
                assert res_stream_b.status_code == 200
                assert "event: done" in res_stream_b.text

        await engine_b.dispose()
        engine_b = None

        # --- APP INSTANCE C ---
        engine_c, session_factory_c = create_engine_and_session(db_url)
        db_sess_mod.engine = engine_c
        db_sess_mod.AsyncSessionLocal = session_factory_c
        await init_db(engine_c)

        app_c = create_app()
        async with lifespan(app_c):
            async with AsyncClient(transport=ASGITransport(app=app_c), base_url="http://test") as ac_c:
                res_stream_c = await ac_c.get(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)
                assert res_stream_c.status_code == 200
                assert "event: done" in res_stream_c.text

        await engine_c.dispose()
        engine_c = None

    finally:
        if engine_a is not None:
            try:
                await engine_a.dispose()
            except Exception:
                pass
        if engine_b is not None:
            try:
                await engine_b.dispose()
            except Exception:
                pass
        if engine_c is not None:
            try:
                await engine_c.dispose()
            except Exception:
                pass
        db_sess_mod.engine = orig_engine
        db_sess_mod.AsyncSessionLocal = orig_session_factory
        try:
            if os.path.exists(db_file.name):
                os.unlink(db_file.name)
        except PermissionError:
            pass


@pytest.mark.asyncio
async def test_failed_job_restart_replay():
    db_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    db_file.close()

    import app.db.session as db_sess_mod
    orig_engine = db_sess_mod.engine
    orig_session_factory = db_sess_mod.AsyncSessionLocal

    engine_a = None
    engine_b = None

    try:
        from app.main import create_app, lifespan
        from app.db.session import create_engine_and_session

        db_url = f"sqlite+aiosqlite:///{db_file.name}"
        job_id = "restart-failed-job-1"

        engine_a, session_factory_a = create_engine_and_session(db_url)
        db_sess_mod.engine = engine_a
        db_sess_mod.AsyncSessionLocal = session_factory_a
        await init_db(engine_a)

        app_a = create_app()
        async with lifespan(app_a):
            async with session_factory_a() as session:
                async with session.begin():
                    j = ReviewJob(job_id=job_id, status="failed", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF, failure_error_code="internal", failure_message="Err")
                    session.add(j)
                    session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"queued"}'))
                    session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"running"}'))
                    session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"failed"}'))

        await engine_a.dispose()
        engine_a = None

        # Re-open with App B
        engine_b, session_factory_b = create_engine_and_session(db_url)
        db_sess_mod.engine = engine_b
        db_sess_mod.AsyncSessionLocal = session_factory_b
        await init_db(engine_b)

        app_b = create_app()
        async with lifespan(app_b):
            async with AsyncClient(transport=ASGITransport(app=app_b), base_url="http://test") as ac_b:
                res = await ac_b.get(f"/v1/reviews/{job_id}/stream", headers=VALID_AUTH_HEADER)
                assert res.status_code == 200
                assert 'event: status\ndata: {"status":"failed"}' in res.text
                assert res.text.count('"failed"') == 1

        await engine_b.dispose()
        engine_b = None

    finally:
        if engine_a is not None:
            try:
                await engine_a.dispose()
            except Exception:
                pass
        if engine_b is not None:
            try:
                await engine_b.dispose()
            except Exception:
                pass
        db_sess_mod.engine = orig_engine
        db_sess_mod.AsyncSessionLocal = orig_session_factory
        try:
            if os.path.exists(db_file.name):
                os.unlink(db_file.name)
        except PermissionError:
            pass



@pytest.mark.asyncio
async def test_replay_to_wait_race_prevention():
    coord = SseEventCoordinator()
    job_id = "race-test-job-1"

    token, observed_gen = await coord.subscribe(job_id)
    await coord.notify_job_event(job_id)

    assert token.channel.generation != observed_gen
    new_gen = token.channel.generation
    assert new_gen == 1

    await coord.unsubscribe(token)


@pytest.mark.asyncio
async def test_client_disconnect_and_coordinator_shutdown():
    coord = SseEventCoordinator()
    job_id = "shutdown-test-job-1"

    token, gen = await coord.subscribe(job_id)
    assert token.channel.subscriber_count == 1

    await coord.clear()
    assert coord.is_shutdown

    await coord.unsubscribe(token)

    with pytest.raises(ApplicationShutdownError):
        await coord.subscribe(job_id)


@pytest.mark.asyncio
async def test_coordinator_token_identity_channel_replacement():
    coord = SseEventCoordinator()
    job_id = "token-repl-job-1"

    token1, _ = await coord.subscribe(job_id)
    chan1 = token1.channel

    await coord.unsubscribe(token1)
    assert job_id not in coord._channels

    token2, _ = await coord.subscribe(job_id)
    chan2 = token2.channel
    assert chan1 is not chan2

    await coord.unsubscribe(token1)
    assert coord._channels.get(job_id) is chan2

    await coord.unsubscribe(token2)


@pytest.mark.asyncio
async def test_retry_and_rollback_atomicity():
    job_id = "rollback-test-job-1"

    async with serialized_write() as session:
        j = ReviewJob(job_id=job_id, status="queued", provider="mock", max_findings=100, diff_text=SAMPLE_DIFF)
        session.add(j)
        session.add(SSEEvent(job_id=job_id, event_type="status", data='{"status":"queued"}'))

    try:
        async with serialized_write() as session:
            res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = res.scalar_one()
            job.status = "running"
            session.add(FindingRecord(finding_id="F-1", job_id=job_id, rule_id="MOCK-001", path="a.ts", line=1, severity="high", category="security", title="t", evidence="e", ordering_index=0))
            session.add(SSEEvent(job_id=job_id, event_type="finding", data='{"id":"F-1"}'))
            raise RuntimeError("Forced transaction failure")
    except RuntimeError:
        pass

    async with AsyncSessionLocal() as session:
        res_f = await session.execute(select(FindingRecord).where(FindingRecord.job_id == job_id))
        assert len(res_f.scalars().all()) == 0
        res_e = await session.execute(select(SSEEvent).where(SSEEvent.job_id == job_id, SSEEvent.event_type == "finding"))
        assert len(res_e.scalars().all()) == 0

    from app.services.review_jobs import run_review_job
    await run_review_job(job_id)

    async with AsyncSessionLocal() as session:
        res_j = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
        assert res_j.scalar_one().status == "done"


@pytest.mark.asyncio
async def test_idempotency_replay_does_not_increment_coordinator_generation():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        coord = app.state.sse_coordinator

        res1 = await ac.post(
            "/v1/reviews",
            json={"diff": SAMPLE_DIFF},
            headers={**VALID_AUTH_HEADER, "Idempotency-Key": "idemp-key-sse-1"}
        )
        assert res1.status_code == 202
        job_id = res1.json()["jobId"]

        token, init_gen = await coord.subscribe(job_id)

        res2 = await ac.post(
            "/v1/reviews",
            json={"diff": SAMPLE_DIFF},
            headers={**VALID_AUTH_HEADER, "Idempotency-Key": "idemp-key-sse-1"}
        )
        assert res2.status_code == 202
        assert res2.json()["jobId"] == job_id

        assert token.channel.generation == init_gen
        await coord.unsubscribe(token)


@pytest.mark.asyncio
async def test_follower_owns_its_own_sse_history():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res1 = await ac.post("/v1/reviews", json={"diff": SAMPLE_DIFF}, headers=VALID_AUTH_HEADER)
        assert res1.status_code == 202
        job_1 = res1.json()["jobId"]

        for _ in range(50):
            g = await ac.get(f"/v1/reviews/{job_1}", headers=VALID_AUTH_HEADER)
            if g.json()["status"] == "done":
                break
            await asyncio.sleep(0.05)

        res2 = await ac.post("/v1/reviews", json={"diff": SAMPLE_DIFF}, headers=VALID_AUTH_HEADER)
        assert res2.status_code == 202
        job_2 = res2.json()["jobId"]
        assert job_2 != job_1

        for _ in range(50):
            g2 = await ac.get(f"/v1/reviews/{job_2}", headers=VALID_AUTH_HEADER)
            if g2.json()["status"] == "done":
                break
            await asyncio.sleep(0.05)

        stream_res = await ac.get(f"/v1/reviews/{job_2}/stream", headers=VALID_AUTH_HEADER)
        assert stream_res.status_code == 200

        async with AsyncSessionLocal() as session:
            res_evts = await session.execute(select(SSEEvent).where(SSEEvent.job_id == job_2))
            evts_2 = res_evts.scalars().all()
            assert len(evts_2) >= 4
            assert any(e.event_type == "done" and '"cacheHit":true' in e.data for e in evts_2)
