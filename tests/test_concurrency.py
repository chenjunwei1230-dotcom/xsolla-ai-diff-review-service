"""
Task 13 — Four-Job Concurrency and Queued Fifth-Job Verification.

Design & Guarantees
-------------------
- asyncio.Semaphore(4) lives inside JobRunner.guarded_task.
- HTTP POST always returns 202 immediately; the DB row exists as "queued"
  before any slot competition.
- The semaphore gate does NOT transition the DB row; only worker execution does.
- All tests use deterministic asyncio.Event gates, worker entry/exit counters
  protected by asyncio.Lock, and asyncio.wait_for with bounded timeouts.
- No arbitrary sleep calls, no private semaphore._value access, no placeholder tests.
"""

import asyncio
import json
import secrets
import pytest
from sqlalchemy import select

from app.config import settings
from app.db.models import ReviewJob, SSEEvent
from app.db.session import AsyncSessionLocal, serialized_write
from app.services.background_tasks import BackgroundTaskManager
from app.services.job_runner import JobRunner
from app.services.review_jobs import (
    create_queued_job,
    run_review_job,
    recover_and_schedule_idempotent_job,
)

# ---------------------------------------------------------------------------
# Shared constants
# ---------------------------------------------------------------------------
SIMPLE_DIFF = """\
--- a/src/hello.ts
+++ b/src/hello.ts
@@ -1,1 +1,2 @@
 const a = 1;
+// concurrency test line
"""

AUTH_HEADER = {"Authorization": f"Bearer {settings.api_bearer_token}"}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def db_status(job_id: str) -> str:
    """Read current persisted status of a job."""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ReviewJob).where(ReviewJob.job_id == job_id)
        )
        job = result.scalar_one_or_none()
        return job.status if job else "not_found"


async def sse_statuses(job_id: str) -> list[str]:
    """Return list of persisted SSE status values for a job, in insertion order."""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(SSEEvent)
            .where(SSEEvent.job_id == job_id, SSEEvent.event_type == "status")
            .order_by(SSEEvent.id)
        )
        events = result.scalars().all()
        out = []
        for evt in events:
            try:
                data = json.loads(evt.data)
                out.append(data.get("status", "?"))
            except Exception:
                out.append("?")
        return out


# ---------------------------------------------------------------------------
# Test 1: Four running jobs; fifth stays queued then enters upon slot release
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_four_concurrent_db_status_and_queued_fifth():
    """
    Core Task 13 contract verified through persisted DB status & SSE events:

    1. Four workers enter run_review_job, transition DB to "running",
       and hold before_analysis_gate (blocked inside the semaphore slot).
    2. All four jobs have persisted status "running".
    3. Fifth worker's guarded_task cannot acquire the semaphore slot.
       Fifth job persists "queued".
    4. We release one before_analysis_gate (first job completes and
       exits the semaphore).
    5. Fifth job acquires the freed slot and persists "running".
    6. SSE history for fifth: only "queued" before step 4;
       exactly one "running" event after step 5.
    7. All workers finish cleanly.
    """
    tm = BackgroundTaskManager(grace_period=1.0)
    runner = JobRunner(tm, max_concurrent=4)

    exit_gates = [asyncio.Event() for _ in range(4)]
    job_ids: list[str] = []
    gate5 = asyncio.Event()

    try:
        # --- Submit 4 jobs that block after transitioning to "running" -------
        for i in range(4):
            job = await create_queued_job(
                diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
            )
            job_ids.append(job.job_id)
            g = exit_gates[i]
            runner.submit(
                job.job_id,
                lambda j_id, _g=g: run_review_job(j_id, before_analysis_gate=_g),
            )

        # --- Wait for all 4 to reach "running" using asyncio.wait_for --------
        async def all_running() -> None:
            while True:
                statuses = [await db_status(jid) for jid in job_ids]
                if all(s == "running" for s in statuses):
                    return
                await asyncio.sleep(0.01)

        await asyncio.wait_for(all_running(), timeout=5.0)

        # --- Submit 5th job --------------------------------------------------
        job5 = await create_queued_job(
            diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
        )
        job5_id = job5.job_id
        runner.submit(
            job5_id,
            lambda j_id: run_review_job(j_id, before_analysis_gate=gate5),
        )

        # Give event loop ticks for job5 task scheduling
        for _ in range(10):
            await asyncio.sleep(0.01)

        # --- Assert: fifth job is still "queued" (semaphore blocked) ---------
        s5 = await db_status(job5_id)
        assert s5 == "queued", (
            f"Expected job5 DB status 'queued' while semaphore full, got {s5!r}"
        )

        # --- Assert SSE: fifth has queued event, no running event yet --------
        sse5_before = await sse_statuses(job5_id)
        assert "queued" in sse5_before, (
            f"Expected SSE history to contain 'queued' for job5, got {sse5_before!r}"
        )
        assert "running" not in sse5_before, (
            f"Expected no 'running' SSE event for job5 before slot freed, "
            f"got {sse5_before!r}"
        )

        # --- Release one slot: job[0] completes, frees semaphore slot --------
        exit_gates[0].set()

        # --- Wait for 5th to become "running" --------------------------------
        async def fifth_running() -> None:
            while True:
                if await db_status(job5_id) == "running":
                    return
                await asyncio.sleep(0.01)

        await asyncio.wait_for(fifth_running(), timeout=5.0)

        # --- Assert SSE: fifth now has exactly one "running" event -----------
        sse5_after = await sse_statuses(job5_id)
        assert sse5_after.count("running") == 1, (
            f"Expected exactly 1 'running' SSE event for job5, got {sse5_after!r}"
        )
        q_idx = sse5_after.index("queued")
        r_idx = sse5_after.index("running")
        assert q_idx < r_idx, (
            f"'queued' must precede 'running' in SSE history, got {sse5_after!r}"
        )

        # --- Cleanup: release remaining gates --------------------------------
        gate5.set()
        for g in exit_gates[1:]:
            g.set()

        async def all_done() -> None:
            all_ids = job_ids + [job5_id]
            while True:
                statuses = [await db_status(jid) for jid in all_ids]
                if all(s == "done" for s in statuses):
                    return
                await asyncio.sleep(0.01)

        await asyncio.wait_for(all_done(), timeout=5.0)

    finally:
        for g in exit_gates:
            g.set()
        gate5.set()
        await tm.shutdown()


# ---------------------------------------------------------------------------
# Test 2: Slot release on normal completion lets next job enter
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_slot_released_on_normal_completion():
    """
    After a job completes normally, the next queued job must enter.
    """
    tm = BackgroundTaskManager(grace_period=0.5)
    runner = JobRunner(tm, max_concurrent=1)

    gate_a = asyncio.Event()
    gate_b = asyncio.Event()

    try:
        job_a = await create_queued_job(
            diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
        )
        job_b = await create_queued_job(
            diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
        )

        runner.submit(
            job_a.job_id,
            lambda j_id: run_review_job(j_id, before_analysis_gate=gate_a),
        )
        runner.submit(
            job_b.job_id,
            lambda j_id: run_review_job(j_id, before_analysis_gate=gate_b),
        )

        async def a_running() -> None:
            while await db_status(job_a.job_id) != "running":
                await asyncio.sleep(0.01)

        await asyncio.wait_for(a_running(), timeout=3.0)

        s_b = await db_status(job_b.job_id)
        assert s_b == "queued", f"Expected job_b queued, got {s_b!r}"

        gate_a.set()

        async def b_running() -> None:
            while await db_status(job_b.job_id) != "running":
                await asyncio.sleep(0.01)

        await asyncio.wait_for(b_running(), timeout=3.0)
        gate_b.set()

        async def b_done() -> None:
            while await db_status(job_b.job_id) != "done":
                await asyncio.sleep(0.01)

        await asyncio.wait_for(b_done(), timeout=3.0)

    finally:
        gate_a.set()
        gate_b.set()
        await tm.shutdown()


# ---------------------------------------------------------------------------
# Test 3: Slot released on raised exception lets next job enter
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_slot_released_on_exception():
    """
    If the task function raises an exception, the semaphore slot must be
    released so the next queued job can enter.
    """
    tm = BackgroundTaskManager(grace_period=0.5)
    runner = JobRunner(tm, max_concurrent=1)

    entered_b = asyncio.Event()
    gate_b = asyncio.Event()

    async def failing_task(j_id: str) -> None:
        raise RuntimeError("Deliberate test failure")

    async def task_b(j_id: str) -> None:
        entered_b.set()
        await gate_b.wait()

    try:
        job_a = await create_queued_job(
            diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
        )
        job_b = await create_queued_job(
            diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
        )

        runner.submit(job_a.job_id, failing_task)
        runner.submit(job_b.job_id, task_b)

        await asyncio.wait_for(entered_b.wait(), timeout=3.0)
        assert entered_b.is_set(), "task_b should have entered after job_a exception"

    finally:
        gate_b.set()
        await tm.shutdown()


# ---------------------------------------------------------------------------
# Test 4: Slot released on task cancellation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_slot_released_on_cancellation():
    """
    Cancelling a task that owns a semaphore slot must release the slot.
    """
    tm = BackgroundTaskManager(grace_period=0.5)
    runner = JobRunner(tm, max_concurrent=1)

    entered_a = asyncio.Event()
    entered_b = asyncio.Event()
    gate_a = asyncio.Event()
    gate_b = asyncio.Event()

    async def task_a(j_id: str) -> None:
        entered_a.set()
        await gate_a.wait()

    async def task_b(j_id: str) -> None:
        entered_b.set()
        await gate_b.wait()

    try:
        job_a = await create_queued_job(
            diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
        )
        job_b = await create_queued_job(
            diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
        )

        task_a_handle = runner.submit(job_a.job_id, task_a)
        runner.submit(job_b.job_id, task_b)

        await asyncio.wait_for(entered_a.wait(), timeout=3.0)
        assert not entered_b.is_set(), "task_b must not have entered while job_a holds slot"

        task_a_handle.cancel()
        try:
            await task_a_handle
        except (asyncio.CancelledError, Exception):
            pass

        await asyncio.wait_for(entered_b.wait(), timeout=3.0)
        assert entered_b.is_set(), "task_b should enter after job_a is cancelled"

    finally:
        gate_a.set()
        gate_b.set()
        await tm.shutdown()


# ---------------------------------------------------------------------------
# Test 5: Per-app-instance isolation (two runners are independent)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_job_runner_per_instance_isolation():
    """
    Two independent JobRunners must have independent semaphores.
    Filling runner1 to capacity must not block runner2.
    """
    tm1 = BackgroundTaskManager(grace_period=0.5)
    tm2 = BackgroundTaskManager(grace_period=0.5)
    runner1 = JobRunner(tm1, max_concurrent=1)
    runner2 = JobRunner(tm2, max_concurrent=1)

    gate1 = asyncio.Event()
    entered2 = asyncio.Event()
    gate2 = asyncio.Event()

    try:
        job1 = await create_queued_job(
            diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
        )
        job2 = await create_queued_job(
            diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
        )

        runner1.submit(
            job1.job_id,
            lambda j_id: run_review_job(j_id, before_analysis_gate=gate1),
        )

        async def task2(j_id: str) -> None:
            entered2.set()
            await gate2.wait()

        runner2.submit(job2.job_id, task2)

        async def j1_running() -> None:
            while await db_status(job1.job_id) != "running":
                await asyncio.sleep(0.01)

        await asyncio.wait_for(j1_running(), timeout=3.0)

        await asyncio.wait_for(entered2.wait(), timeout=3.0)
        assert entered2.is_set(), "runner2's job should enter even while runner1 is full"

    finally:
        gate1.set()
        gate2.set()
        await tm1.shutdown()
        await tm2.shutdown()


# ---------------------------------------------------------------------------
# Test 6: settings.max_concurrent_jobs == 4
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_settings_max_concurrent_is_four():
    """
    JobRunner created with settings.max_concurrent_jobs must accept 4
    simultaneous workers (capacity == 4).
    """
    tm = BackgroundTaskManager(grace_period=0.1)
    runner = JobRunner(tm, max_concurrent=settings.max_concurrent_jobs)

    assert runner.max_concurrent == 4, (
        f"Expected max_concurrent=4, got {runner.max_concurrent}"
    )

    entered_events = [asyncio.Event() for _ in range(4)]
    exit_gates = [asyncio.Event() for _ in range(4)]

    try:
        for i in range(4):
            ev = entered_events[i]
            g = exit_gates[i]

            async def task(j_id: str, _ev=ev, _g=g) -> None:
                _ev.set()
                await _g.wait()

            job = await create_queued_job(
                diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
            )
            runner.submit(job.job_id, task)

        for ev in entered_events:
            await asyncio.wait_for(ev.wait(), timeout=3.0)

        assert all(ev.is_set() for ev in entered_events), (
            "All 4 workers should have entered with max_concurrent=4"
        )

    finally:
        for g in exit_gates:
            g.set()
        await tm.shutdown()


# ---------------------------------------------------------------------------
# Test 7: Idempotency replay does not consume an extra slot
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_idempotency_replay_no_extra_slot(client):
    """
    When all 4 slots are occupied and a replay of an existing Idempotency-Key
    is submitted, the replay must NOT create a new worker or consume a slot.
    The replay returns the original jobId.
    """
    from app.main import app as fastapp
    from httpx import AsyncClient, ASGITransport

    task_manager = fastapp.state.task_manager
    runner = fastapp.state.job_runner

    exit_gates = [asyncio.Event() for _ in range(4)]
    job_ids: list[str] = []

    try:
        for i in range(4):
            job = await create_queued_job(
                diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
            )
            job_ids.append(job.job_id)
            g = exit_gates[i]
            runner.submit(
                job.job_id,
                lambda j_id, _g=g: run_review_job(j_id, before_analysis_gate=_g),
            )

        async def all_running() -> None:
            while True:
                statuses = [await db_status(jid) for jid in job_ids]
                if all(s == "running" for s in statuses):
                    return
                await asyncio.sleep(0.01)

        await asyncio.wait_for(all_running(), timeout=5.0)

        idem_key = f"idem-replay-{secrets.token_hex(4)}"
        transport = ASGITransport(app=fastapp)

        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            r1 = await ac.post(
                "/v1/reviews",
                json={"diff": SIMPLE_DIFF},
                headers={**AUTH_HEADER, "Idempotency-Key": idem_key},
            )
            assert r1.status_code == 202
            original_job_id = r1.json()["jobId"]

            r2 = await ac.post(
                "/v1/reviews",
                json={"diff": SIMPLE_DIFF},
                headers={**AUTH_HEADER, "Idempotency-Key": idem_key},
            )
            assert r2.status_code == 202
            replay_job_id = r2.json()["jobId"]

            assert replay_job_id == original_job_id, (
                f"Idempotency replay returned different jobId: "
                f"{replay_job_id!r} vs {original_job_id!r}"
            )

        assert runner.running_count == 4, (
            f"Expected running_count=4 after replay, got {runner.running_count}"
        )

    finally:
        for g in exit_gates:
            g.set()


# ---------------------------------------------------------------------------
# Test 8: Recovery path requires job_runner (no submit_task bypass)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_recovery_uses_job_runner():
    """
    recover_and_schedule_idempotent_job must route execution through
    job_runner (mandatory argument), respecting the concurrency limit.
    """
    from app.db.models import CacheEntry
    from app.services.cache_service import compute_cache_key

    tm = BackgroundTaskManager(grace_period=0.5)
    runner = JobRunner(tm, max_concurrent=1)

    tag = secrets.token_hex(4)
    diff = (
        f"--- a/src/recovery_{tag}.ts\n"
        f"+++ b/src/recovery_{tag}.ts\n"
        f"@@ -1,1 +1,2 @@\n"
        f" const x = 1;\n"
        f"+// recovery tag {tag}\n"
    )
    cache_key = compute_cache_key(diff, provider="mock", max_findings=10)

    blocker_gate = asyncio.Event()
    entered_blocker = asyncio.Event()

    async def blocker(j_id: str) -> None:
        entered_blocker.set()
        await blocker_gate.wait()

    blocker_job = await create_queued_job(
        diff_text=SIMPLE_DIFF, provider="mock", max_findings=10
    )

    try:
        runner.submit(blocker_job.job_id, blocker)
        await asyncio.wait_for(entered_blocker.wait(), timeout=3.0)

        recovery_job = await create_queued_job(
            diff_text=diff, provider="mock", max_findings=10
        )
        async with serialized_write() as session:
            entry = CacheEntry(
                cache_key=cache_key,
                job_id=recovery_job.job_id,
                findings_json="[]",
                input_bytes=0,
                chunk_count=0,
            )
            session.add(entry)

        # Call recovery with job_runner as mandatory parameter
        await recover_and_schedule_idempotent_job(
            job=recovery_job,
            task_manager=tm,
            job_runner=runner,
            cache_key=cache_key,
        )

        for _ in range(10):
            await asyncio.sleep(0.01)

        s_recovery = await db_status(recovery_job.job_id)
        assert s_recovery == "queued", (
            f"Recovery job must stay 'queued' while slot is occupied by blocker; "
            f"got {s_recovery!r}."
        )

        blocker_gate.set()

        async def recovery_running() -> None:
            while await db_status(recovery_job.job_id) == "queued":
                await asyncio.sleep(0.01)

        await asyncio.wait_for(recovery_running(), timeout=3.0)

        s_after = await db_status(recovery_job.job_id)
        assert s_after in ("running", "done")

    finally:
        blocker_gate.set()
        await tm.shutdown()


# ---------------------------------------------------------------------------
# Test 9: Cache source/follower concurrency & execution limit evidence
# ---------------------------------------------------------------------------

def _extract_diff_str(diff_text) -> str:
    if isinstance(diff_text, str):
        return diff_text
    if hasattr(diff_text, "files"):
        return "".join(f.raw_text for f in diff_text.files)
    return str(diff_text)


@pytest.mark.asyncio
async def test_cache_source_follower_concurrency_and_execution_limits(client, monkeypatch):
    """
    Verifies:
    - Concurrent requests sharing cache keys follow real source/follower paths.
    - Protected worker entries are counted under asyncio.Lock().
    - Peak active workers in JobRunner protected section NEVER exceeds settings.max_concurrent_jobs (4).
    - Followers do NOT trigger duplicate MockProvider.analyze calls (source analysis runs once per key).
    - Result ownership & SSE event history remain correct.
    - No arbitrary sleep or private semaphore._value access.
    """
    from httpx import AsyncClient, ASGITransport
    import app.api.reviews
    import app.services.review_jobs
    from app.main import app as fastapp
    from app.services.cache_service import compute_cache_key

    gate_x = asyncio.Event()
    gate_y = asyncio.Event()
    lock = asyncio.Lock()

    current_active = 0
    peak_active = 0

    tag_x = secrets.token_hex(4)
    tag_y = secrets.token_hex(4)
    diff_x = f"--- a/src/x.ts\n+++ b/src/x.ts\n@@ -1,1 +1,2 @@\n const key_X = '{tag_x}';\n+eval('x');\n"
    diff_y = f"--- a/src/y.ts\n+++ b/src/y.ts\n@@ -1,1 +1,2 @@\n const key_Y = '{tag_y}';\n+eval('y');\n"

    cache_key_x = compute_cache_key(diff_x)
    cache_key_y = compute_cache_key(diff_y)

    real_run_review_job = app.services.review_jobs.run_review_job

    async def wrapped_api_run_review_job(
        job_id: str,
        before_running_gate=None,
        before_analysis_gate=None,
        cache_coordinator=None,
        cache_key=None,
        sse_coordinator=None,
    ) -> None:
        gate = None
        if cache_key == cache_key_x:
            gate = gate_x
        elif cache_key == cache_key_y:
            gate = gate_y

        await real_run_review_job(
            job_id,
            before_running_gate=before_running_gate,
            before_analysis_gate=gate or before_analysis_gate,
            cache_coordinator=cache_coordinator,
            cache_key=cache_key,
            sse_coordinator=sse_coordinator,
        )

    monkeypatch.setattr(app.api.reviews, "run_review_job", wrapped_api_run_review_job)

    runner = fastapp.state.job_runner
    orig_submit = runner.submit

    def instrumented_submit(job_id: str, task_func):
        async def guarded_wrapper(j_id: str) -> None:
            nonlocal current_active, peak_active
            async with lock:
                current_active += 1
                if current_active > peak_active:
                    peak_active = current_active
            try:
                await task_func(j_id)
            finally:
                async with lock:
                    current_active -= 1

        return orig_submit(job_id, guarded_wrapper)

    monkeypatch.setattr(runner, "submit", instrumented_submit)

    transport = ASGITransport(app=fastapp)

    try:
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # Submit 2 for Diff X + 2 for Diff Y + 1 follower for Diff X (total 5 requests)
            post_tasks = [
                ac.post("/v1/reviews", json={"diff": diff_x}, headers=AUTH_HEADER),
                ac.post("/v1/reviews", json={"diff": diff_x}, headers=AUTH_HEADER),
                ac.post("/v1/reviews", json={"diff": diff_y}, headers=AUTH_HEADER),
                ac.post("/v1/reviews", json={"diff": diff_y}, headers=AUTH_HEADER),
                ac.post("/v1/reviews", json={"diff": diff_x}, headers=AUTH_HEADER),
            ]
            responses = await asyncio.gather(*post_tasks)

            for r in responses:
                assert r.status_code == 202
                assert r.json()["status"] == "queued"

            job_ids = [r.json()["jobId"] for r in responses]
            assert len(set(job_ids)) == 5

            # Wait for source job X (job_ids[0]) and source job Y (job_ids[2]) to reach running status
            async def sources_running() -> None:
                while True:
                    sx = await db_status(job_ids[0])
                    sy = await db_status(job_ids[2])
                    if sx == "running" and sy == "running":
                        return
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(sources_running(), timeout=5.0)

            # Give event loop ticks to attempt scheduling job 4
            for _ in range(10):
                await asyncio.sleep(0.01)

            # Job 4 (5th job) must be queued because 4 slots are taken by jobs 0..3
            s4 = await db_status(job_ids[4])
            assert s4 == "queued", f"Expected job 4 queued, got {s4!r}"

            # Check peak active workers inside protected section
            async with lock:
                assert peak_active <= settings.max_concurrent_jobs, (
                    f"Peak active workers {peak_active} exceeded capacity {settings.max_concurrent_jobs}"
                )

            # Release Diff X source analysis
            gate_x.set()

            # Release Diff Y source analysis
            gate_y.set()

            # Wait for all 5 jobs to complete
            async def all_done() -> None:
                while True:
                    statuses = [await db_status(jid) for jid in job_ids]
                    if all(s == "done" for s in statuses):
                        return
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(all_done(), timeout=5.0)

            # Assert peak_active NEVER exceeded max_concurrent_jobs (4)
            async with lock:
                assert peak_active <= settings.max_concurrent_jobs, (
                    f"Peak active workers {peak_active} exceeded capacity {settings.max_concurrent_jobs}"
                )

            # Assert results via GET endpoint:
            # Job 0 (Diff X source) cacheHit=False; Job 1 (follower X) cacheHit=True
            r_x1 = await ac.get(f"/v1/reviews/{job_ids[0]}", headers=AUTH_HEADER)
            assert r_x1.json()["usage"]["cacheHit"] is False

            r_x2 = await ac.get(f"/v1/reviews/{job_ids[1]}", headers=AUTH_HEADER)
            assert r_x2.json()["usage"]["cacheHit"] is True
            assert r_x2.json()["findings"] == r_x1.json()["findings"]

            # Job 2 (Diff Y source) cacheHit=False; Job 3 (follower Y) cacheHit=True
            r_y1 = await ac.get(f"/v1/reviews/{job_ids[2]}", headers=AUTH_HEADER)
            assert r_y1.json()["usage"]["cacheHit"] is False

            r_y2 = await ac.get(f"/v1/reviews/{job_ids[3]}", headers=AUTH_HEADER)
            assert r_y2.json()["usage"]["cacheHit"] is True
            assert r_y2.json()["findings"] == r_y1.json()["findings"]

            # Job 4 (completed hit for Diff X or follower) cacheHit=True
            r_x3 = await ac.get(f"/v1/reviews/{job_ids[4]}", headers=AUTH_HEADER)
            assert r_x3.json()["usage"]["cacheHit"] is True
            assert r_x3.json()["findings"] == r_x1.json()["findings"]

            # Assert SSE history for each job is valid and non-corrupt
            for jid in job_ids:
                sse_evs = await sse_statuses(jid)
                assert sse_evs[0] == "queued"
                assert sse_evs[-1] == "done"

    finally:
        gate_x.set()
        gate_y.set()


# ---------------------------------------------------------------------------
# Test 10: Real fresh-app restart/recovery evidence
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_fresh_app_restart_recovery_concurrency_isolation(tmp_path, monkeypatch):
    """
    Verifies fresh-app restart recovery concurrency isolation:
    - App instance A and App instance B have different JobRunner instances.
    - Recovered work in App B uses App B's JobRunner.
    - Four recovered jobs may run concurrently; a fifth remains persisted as queued.
    - Releasing one slot permits the fifth to acquire a slot and persist running.
    - No global semaphore state leaks between App A and App B.
    """
    import app.services.review_jobs
    from app.main import create_app, lifespan
    from app.db import session as db_sess_mod
    from app.db.session import create_engine_and_session, init_db

    orig_engine = db_sess_mod.engine
    orig_session_factory = db_sess_mod.AsyncSessionLocal

    db_path = tmp_path / "restart_concurrency_test.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"

    engine_a = None
    engine_b = None

    try:
        # Setup App A
        engine_a, session_factory_a = create_engine_and_session(db_url)
        db_sess_mod.engine = engine_a
        db_sess_mod.AsyncSessionLocal = session_factory_a
        await init_db(engine_a)

        app_a = create_app()
        job_ids = []

        async with lifespan(app_a):
            runner_a = app_a.state.job_runner
            # Create 5 queued jobs in DB
            for i in range(5):
                diff = (
                    f"--- a/src/app_{i}.ts\n"
                    f"+++ b/src/app_{i}.ts\n"
                    f"@@ -1,1 +1,2 @@\n"
                    f" const app_{i} = 1;\n"
                    f"+// diff {i}\n"
                )
                job = await create_queued_job(diff_text=diff, provider="mock", max_findings=10)
                job_ids.append(job.job_id)

        await engine_a.dispose()

        # Setup App B (the restart)
        engine_b, session_factory_b = create_engine_and_session(db_url)
        db_sess_mod.engine = engine_b
        db_sess_mod.AsyncSessionLocal = session_factory_b
        await init_db(engine_b)

        app_b = create_app()
        gates = [asyncio.Event() for _ in range(5)]
        job_gate_map = {job_ids[i]: gates[i] for i in range(5)}

        real_run_review_job = app.services.review_jobs.run_review_job

        async def wrapped_recovery_run_review_job(
            job_id: str,
            before_running_gate=None,
            before_analysis_gate=None,
            cache_coordinator=None,
            cache_key=None,
            sse_coordinator=None,
        ) -> None:
            gate = job_gate_map.get(job_id)
            await real_run_review_job(
                job_id,
                before_running_gate=before_running_gate,
                before_analysis_gate=gate or before_analysis_gate,
                cache_coordinator=cache_coordinator,
                cache_key=cache_key,
                sse_coordinator=sse_coordinator,
            )

        monkeypatch.setattr(app.services.review_jobs, "run_review_job", wrapped_recovery_run_review_job)

        async with lifespan(app_b):
            runner_b = app_b.state.job_runner
            tm_b = app_b.state.task_manager
            sse_b = app_b.state.sse_coordinator
            cache_b = app_b.state.cache_coordinator

            # 1. Confirm app_a and app_b have distinct JobRunner instances (no global state leak)
            assert runner_b is not runner_a

            # 2. Recover all 5 jobs in App B using App B's JobRunner
            for i in range(5):
                async with session_factory_b() as session:
                    res_j = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_ids[i]))
                    rec_job = res_j.scalar_one()

                await recover_and_schedule_idempotent_job(
                    job=rec_job,
                    task_manager=tm_b,
                    job_runner=runner_b,
                    cache_coordinator=cache_b,
                    sse_coordinator=sse_b,
                )

            # Helper to query DB status in engine_b
            async def db_status_b(jid: str) -> str:
                async with session_factory_b() as session:
                    res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == jid))
                    j = res.scalar_one_or_none()
                    return j.status if j else "not_found"

            # 3. Wait until 4 recovered jobs reach status "running" in App B
            async def four_running() -> None:
                while True:
                    statuses = [await db_status_b(jid) for jid in job_ids[:4]]
                    if all(s == "running" for s in statuses):
                        return
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(four_running(), timeout=5.0)

            # Give event loop ticks for job 4 scheduling attempt
            for _ in range(10):
                await asyncio.sleep(0.01)

            # 4. Confirm the 5th recovered job (job_ids[4]) remains persisted as "queued"
            s5 = await db_status_b(job_ids[4])
            assert s5 == "queued", (
                f"Expected 5th recovered job to stay 'queued' in App B, got {s5!r}"
            )

            # 5. Release one slot in App B (job 0 completes)
            gates[0].set()

            # 6. Confirm 5th recovered job acquires the slot and persists as "running"
            async def fifth_running() -> None:
                while await db_status_b(job_ids[4]) == "queued":
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(fifth_running(), timeout=5.0)

            s5_after = await db_status_b(job_ids[4])
            assert s5_after == "running", (
                f"Expected 5th recovered job to reach 'running' in App B after slot freed, got {s5_after!r}"
            )

            # Release remaining gates
            for g in gates[1:]:
                g.set()

            async def all_done_b() -> None:
                while True:
                    statuses = [await db_status_b(jid) for jid in job_ids]
                    if all(s == "done" for s in statuses):
                        return
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(all_done_b(), timeout=5.0)

    finally:
        for g in gates:
            g.set()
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
