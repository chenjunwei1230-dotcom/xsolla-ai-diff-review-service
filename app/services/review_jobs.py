import asyncio
import logging
import uuid
from typing import Any, Optional
from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.db.models import FindingRecord, ReviewJob, SSEEvent
from app.db import session as db_session
from app.db.session import serialized_write
from app.errors import InvalidDiffError as AppInvalidDiffError
from app.providers import get_provider
from app.providers.llm import LLMProviderError
from app.providers.mock import MockProvider
from app.services.background_tasks import BackgroundTaskManager
from app.services.chunk_analysis import analyze_diff_in_chunks
from app.services.diff_parser import InvalidDiffError as ParserInvalidDiffError, parse_unified_diff
from app.services.job_runner import JobRunner
from app.services.sse_service import serialize_event_data

logger = logging.getLogger(__name__)


async def create_queued_job(diff_text: str, provider: str, max_findings: int) -> ReviewJob:
    """
    Synchronously validates diff parseability and commits a queued ReviewJob record to SQLite.
    Raises InvalidDiffError if the diff is invalid before any database row is created.
    """
    # Synchronous pre-commit parse check
    try:
        parse_unified_diff(diff_text)
    except ParserInvalidDiffError as exc:
        raise AppInvalidDiffError(str(exc))

    job_id = str(uuid.uuid4())
    job = ReviewJob(
        job_id=job_id,
        status="queued",
        provider=provider,
        max_findings=max_findings,
        diff_text=diff_text,
    )

    async with serialized_write() as session:
        session.add(job)
        session.add(
            SSEEvent(
                job_id=job_id,
                event_type="status",
                data=serialize_event_data({"status": "queued"}),
            )
        )

    return job


async def run_review_job(
    job_id: str,
    before_running_gate: Optional[asyncio.Event] = None,
    before_analysis_gate: Optional[asyncio.Event] = None,
    cache_coordinator: Optional[Any] = None,
    cache_key: Optional[str] = None,
    sse_coordinator: Optional[Any] = None,
) -> None:
    """
    Background worker that transitions job through queued -> running -> done or failed.
    Supports optional test-controlled gates before_running_gate and before_analysis_gate.
    """
    did_notify_running = False
    did_notify_done = False
    try:
        # Gate 1: Pause before transitioning to running if test gate is provided
        if before_running_gate is not None:
            await before_running_gate.wait()

        # Update status to running only if currently queued
        async with serialized_write() as session:
            result = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = result.scalar_one_or_none()
            if not job:
                return
            if job.status == "queued":
                job.status = "running"
                session.add(
                    SSEEvent(
                        job_id=job_id,
                        event_type="status",
                        data=serialize_event_data({"status": "running"}),
                    )
                )
                did_notify_running = True

        if did_notify_running and sse_coordinator is not None:
            await sse_coordinator.notify_job_event(job_id)

        # Gate 2: Pause before CPU analysis if test gate is provided
        if before_analysis_gate is not None:
            await before_analysis_gate.wait()

        # Fetch job parameters for analysis
        async with db_session.AsyncSessionLocal() as session:
            result = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = result.scalar_one_or_none()
            if not job:
                return
            diff_text = job.diff_text
            provider_type = job.provider
            max_findings = job.max_findings

        # CPU / LLM analysis phase (UNLOCKED - no db_write_lock held)
        parsed_diff = parse_unified_diff(diff_text)
        provider = get_provider(provider_type)

        if provider_type == "llm":
            chunk_res = await asyncio.to_thread(
                analyze_diff_in_chunks,
                parsed_diff=parsed_diff,
                provider=provider,
                max_findings=max_findings,
                chunk_bytes=settings.chunk_bytes,
            )
        else:
            chunk_res = analyze_diff_in_chunks(
                parsed_diff=parsed_diff,
                provider=provider,
                max_findings=max_findings,
                chunk_bytes=settings.chunk_bytes,
            )
        input_bytes = len(diff_text.encode("utf-8"))

        # Atomic completion persistence (LOCKED)
        async with serialized_write() as session:
            result = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = result.scalar_one_or_none()
            if not job or job.status in ("done", "failed"):
                return

            # Clear stale findings if any exist
            await session.execute(delete(FindingRecord).where(FindingRecord.job_id == job_id))

            # Add finalized findings and finding SSE events with explicit ordering_index
            for idx, f in enumerate(chunk_res.findings):
                finding_rec = FindingRecord(
                    finding_id=f.id,
                    job_id=job_id,
                    rule_id=f.ruleId,
                    path=f.path,
                    line=f.line,
                    severity=f.severity,
                    category=f.category,
                    title=f.title,
                    evidence=f.evidence,
                    ordering_index=idx,
                )
                session.add(finding_rec)
                session.add(
                    SSEEvent(
                        job_id=job_id,
                        event_type="finding",
                        data=serialize_event_data({
                            "id": f.id,
                            "ruleId": f.ruleId,
                            "path": f.path,
                            "line": f.line,
                            "severity": f.severity,
                            "category": f.category,
                            "title": f.title,
                            "evidence": f.evidence,
                        }),
                    )
                )

            # Status done transition event
            session.add(
                SSEEvent(
                    job_id=job_id,
                    event_type="status",
                    data=serialize_event_data({"status": "done"}),
                )
            )

            # Terminal done event
            session.add(
                SSEEvent(
                    job_id=job_id,
                    event_type="done",
                    data=serialize_event_data({
                        "total": len(chunk_res.findings),
                        "usage": {
                            "inputBytes": input_bytes,
                            "chunks": chunk_res.chunks_count,
                            "cacheHit": False,
                        },
                    }),
                )
            )

            job.status = "done"
            job.input_bytes = input_bytes
            job.chunk_count = chunk_res.chunks_count
            job.cache_hit = False
            did_notify_done = True

        if did_notify_done and sse_coordinator is not None:
            await sse_coordinator.notify_job_event(job_id)

        if cache_coordinator is not None and cache_key is not None:
            cache_coordinator.notify_key_done(cache_key, job_id)

        if cache_coordinator is not None and cache_key is not None:
            cache_coordinator.notify_key_done(cache_key, job_id)

    except asyncio.CancelledError:
        # Intentional application shutdown cancellation: re-raise cleanly
        logger.info(f"Review job {job_id} cancelled during application shutdown.")
        raise
    except Exception as exc:
        if isinstance(exc, LLMProviderError) or getattr(exc, "sanitized_message", None):
            logger.warning(
                "Review job %s failed because of an LLM provider error: %s",
                job_id,
                str(exc),
            )
        else:
            logger.exception("Unhandled exception during processing of job %s", job_id)
        did_notify_fail = False
        try:
            async with serialized_write() as session:
                result = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                job = result.scalar_one_or_none()
                if job and job.status not in ("done", "failed"):
                    job.status = "failed"
                    job.failure_error_code = "internal"
                    failure_msg = (
                        str(exc)
                        if (isinstance(exc, LLMProviderError) or getattr(exc, "sanitized_message", None))
                        else "Job processing failed due to internal error"
                    )
                    job.failure_message = failure_msg
                    session.add(
                        SSEEvent(
                            job_id=job_id,
                            event_type="status",
                            data=serialize_event_data({"status": "failed"}),
                        )
                    )
                    did_notify_fail = True
            if did_notify_fail and sse_coordinator is not None:
                await sse_coordinator.notify_job_event(job_id)
        except Exception:
            logger.exception(f"Failed to record failure status for job {job_id}")
    finally:
        if cache_coordinator is not None and cache_key is not None:
            cache_coordinator.notify_key_done(cache_key, job_id)


async def run_cache_copy_job(
    job_id: str,
    source_job_id: str,
    sse_coordinator: Optional[Any] = None,
) -> None:
    """
    Lightweight background worker for completed cache hits.
    Reads source job's findings and usage without invoking MockProvider/LLM,
    copies FindingRecord rows for new job_id, sets status="done", cache_hit=True.
    Emits finding and done SSE events for the new job_id.
    """
    did_notify_running = False
    did_notify_done = False
    did_notify_fail = False
    try:
        # 1. Update follower status to running if queued
        async with serialized_write() as session:
            res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = res.scalar_one_or_none()
            if not job:
                return
            if job.status == "queued":
                job.status = "running"
                session.add(
                    SSEEvent(
                        job_id=job_id,
                        event_type="status",
                        data=serialize_event_data({"status": "running"}),
                    )
                )
                did_notify_running = True

        if did_notify_running and sse_coordinator is not None:
            await sse_coordinator.notify_job_event(job_id)

        # 2. Fetch source job and findings (UNLOCKED read)
        async with db_session.AsyncSessionLocal() as session:
            res_source = await session.execute(
                select(ReviewJob).options(selectinload(ReviewJob.findings)).where(ReviewJob.job_id == source_job_id)
            )
            source_job = res_source.scalar_one_or_none()
            if not source_job or source_job.status != "done":
                async with serialized_write() as s_fail:
                    res_f = await s_fail.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                    j_f = res_f.scalar_one_or_none()
                    if j_f and j_f.status not in ("done", "failed"):
                        j_f.status = "failed"
                        j_f.failure_error_code = "internal"
                        j_f.failure_message = "Job processing failed due to internal error"
                        s_fail.add(
                            SSEEvent(
                                job_id=job_id,
                                event_type="status",
                                data=serialize_event_data({"status": "failed"}),
                            )
                        )
                        did_notify_fail = True
                if did_notify_fail and sse_coordinator is not None:
                    await sse_coordinator.notify_job_event(job_id)
                return

            sorted_source_findings = sorted(source_job.findings, key=lambda f: f.ordering_index)
            input_bytes = source_job.input_bytes
            chunk_count = source_job.chunk_count

        # 3. Copy findings & set done (LOCKED write)
        async with serialized_write() as session:
            res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = res.scalar_one_or_none()
            if not job or job.status in ("done", "failed"):
                return

            await session.execute(delete(FindingRecord).where(FindingRecord.job_id == job_id))

            for idx, sf in enumerate(sorted_source_findings):
                session.add(
                    FindingRecord(
                        finding_id=sf.finding_id,
                        job_id=job_id,
                        rule_id=sf.rule_id,
                        path=sf.path,
                        line=sf.line,
                        severity=sf.severity,
                        category=sf.category,
                        title=sf.title,
                        evidence=sf.evidence,
                        ordering_index=idx,
                    )
                )
                session.add(
                    SSEEvent(
                        job_id=job_id,
                        event_type="finding",
                        data=serialize_event_data({
                            "id": sf.finding_id,
                            "ruleId": sf.rule_id,
                            "path": sf.path,
                            "line": sf.line,
                            "severity": sf.severity,
                            "category": sf.category,
                            "title": sf.title,
                            "evidence": sf.evidence,
                        }),
                    )
                )

            # Status done transition event
            session.add(
                SSEEvent(
                    job_id=job_id,
                    event_type="status",
                    data=serialize_event_data({"status": "done"}),
                )
            )

            session.add(
                SSEEvent(
                    job_id=job_id,
                    event_type="done",
                    data=serialize_event_data({
                        "total": len(sorted_source_findings),
                        "usage": {
                            "inputBytes": input_bytes,
                            "chunks": chunk_count,
                            "cacheHit": True,
                        },
                    }),
                )
            )

            job.status = "done"
            job.input_bytes = input_bytes
            job.chunk_count = chunk_count
            job.cache_hit = True
            did_notify_done = True

        if did_notify_done and sse_coordinator is not None:
            await sse_coordinator.notify_job_event(job_id)

    except asyncio.CancelledError:
        logger.info(f"Cache copy job {job_id} cancelled during application shutdown.")
        raise
    except Exception as exc:
        logger.exception(f"Unhandled exception during cache copy of job {job_id}: {exc}")
        did_notify_fail = False
        try:
            async with serialized_write() as session:
                res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                job = res.scalar_one_or_none()
                if job and job.status not in ("done", "failed"):
                    job.status = "failed"
                    job.failure_error_code = "internal"
                    job.failure_message = "Job processing failed due to internal error"
                    session.add(
                        SSEEvent(
                            job_id=job_id,
                            event_type="status",
                            data=serialize_event_data({"status": "failed"}),
                        )
                    )
                    did_notify_fail = True
            if did_notify_fail and sse_coordinator is not None:
                await sse_coordinator.notify_job_event(job_id)
        except Exception:
            logger.exception(f"Failed to record failure status for cache copy job {job_id}")


async def run_cache_follower_job(
    job_id: str,
    source_job_id: str,
    cache_key: str,
    cache_coordinator: Optional[Any] = None,
    sse_coordinator: Optional[Any] = None,
) -> None:
    """
    Background worker for in-flight cache duplicate requests.
    Awaits in-flight source job completion (using CacheCoordinator or DB status polling),
    then copies findings and sets status="done", cache_hit=True.
    """
    did_notify_running = False
    did_notify_fail = False
    try:
        # Update follower status to running
        async with serialized_write() as session:
            res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
            job = res.scalar_one_or_none()
            if not job:
                return
            if job.status == "queued":
                job.status = "running"
                session.add(
                    SSEEvent(
                        job_id=job_id,
                        event_type="status",
                        data=serialize_event_data({"status": "running"}),
                    )
                )
                did_notify_running = True

        if did_notify_running and sse_coordinator is not None:
            await sse_coordinator.notify_job_event(job_id)

        # Wait for source completion via CacheCoordinator if available
        if cache_coordinator is not None:
            await cache_coordinator.wait_for_key(cache_key, timeout=30.0)

        # Poll source job status from DB in case event loop restarted or event timed out
        source_job_status = None
        for _ in range(50):
            async with db_session.AsyncSessionLocal() as session:
                res_source = await session.execute(
                    select(ReviewJob).where(ReviewJob.job_id == source_job_id)
                )
                sj = res_source.scalar_one_or_none()
                if sj and sj.status in ("done", "failed"):
                    source_job_status = sj.status
                    break
            await asyncio.sleep(0.02)

        if source_job_status == "done":
            await run_cache_copy_job(job_id, source_job_id, sse_coordinator=sse_coordinator)
        else:
            # Source job failed or timed out: mark follower failed
            async with serialized_write() as session:
                res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                job = res.scalar_one_or_none()
                if job and job.status not in ("done", "failed"):
                    job.status = "failed"
                    job.failure_error_code = "internal"
                    job.failure_message = "Job processing failed due to internal error"
                    session.add(
                        SSEEvent(
                            job_id=job_id,
                            event_type="status",
                            data=serialize_event_data({"status": "failed"}),
                        )
                    )
                    did_notify_fail = True
            if did_notify_fail and sse_coordinator is not None:
                await sse_coordinator.notify_job_event(job_id)

    except asyncio.CancelledError:
        logger.info(f"Cache follower job {job_id} cancelled during application shutdown.")
        raise
    except Exception as exc:
        logger.exception(f"Unhandled exception during cache follower job {job_id}: {exc}")
        did_notify_fail = False
        try:
            async with serialized_write() as session:
                res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                job = res.scalar_one_or_none()
                if job and job.status not in ("done", "failed"):
                    job.status = "failed"
                    job.failure_error_code = "internal"
                    job.failure_message = "Job processing failed due to internal error"
                    session.add(
                        SSEEvent(
                            job_id=job_id,
                            event_type="status",
                            data=serialize_event_data({"status": "failed"}),
                        )
                    )
                    did_notify_fail = True
            if did_notify_fail and sse_coordinator is not None:
                await sse_coordinator.notify_job_event(job_id)
        except Exception:
            logger.exception(f"Failed to record failure status for follower job {job_id}")


async def recover_and_schedule_idempotent_job(
    job: ReviewJob,
    task_manager: BackgroundTaskManager,
    job_runner: JobRunner,
    cache_coordinator: Optional[Any] = None,
    cache_key: Optional[str] = None,
    sse_coordinator: Optional[Any] = None,
) -> None:
    """
    Recovers queued/running idempotent jobs after application restart without an active worker task:
    - Checks job.source_job_id to determine durable role.
    - If source_job_id IS NULL: verifies CacheEntry, registers owner in coordinator, and schedules run_review_job via job_runner.
    - If source_job_id IS NOT NULL: verifies source job in DB.
      - If source is done & valid: schedules run_cache_copy_job via job_runner.
      - If source is queued/running: schedules run_cache_follower_job via job_runner.
      - If source is failed/missing/corrupt: marks job failed with internal error code. NEVER promotes follower to source!
    - If role cannot be proven: marks job failed with internal error code.
    """
    if await task_manager.is_job_active(job.job_id):
        return

    reserved = await task_manager.reserve_job(job.job_id)
    if not reserved:
        return

    if cache_key is None and job.diff_text:
        from app.services.cache_service import compute_cache_key
        cache_key = compute_cache_key(job.diff_text, provider=job.provider, max_findings=job.max_findings)

    # 1. Source Job Recovery (source_job_id IS NULL)
    if job.source_job_id is None:
        async with db_session.AsyncSessionLocal() as session:
            from app.db.models import CacheEntry
            res_c = await session.execute(select(CacheEntry).where(CacheEntry.cache_key == cache_key))
            c_entry = res_c.scalar_one_or_none()

        if c_entry and c_entry.job_id == job.job_id:
            # Proven source job
            if cache_coordinator and cache_key:
                cache_coordinator.register_owner(cache_key, job.job_id)
            job_runner.submit(
                job.job_id,
                lambda j_id: run_review_job(
                    j_id,
                    cache_coordinator=cache_coordinator,
                    cache_key=cache_key,
                    sse_coordinator=sse_coordinator,
                ),
            )
            return
        elif not c_entry:
            # Re-create missing CacheEntry pointing to job as owner
            async with serialized_write() as session:
                from app.db.models import CacheEntry
                new_entry = CacheEntry(
                    cache_key=cache_key,
                    job_id=job.job_id,
                    findings_json="[]",
                    input_bytes=0,
                    chunk_count=0,
                )
                session.add(new_entry)
            if cache_coordinator and cache_key:
                cache_coordinator.register_owner(cache_key, job.job_id)
            job_runner.submit(
                job.job_id,
                lambda j_id: run_review_job(
                    j_id,
                    cache_coordinator=cache_coordinator,
                    cache_key=cache_key,
                    sse_coordinator=sse_coordinator,
                ),
            )
            return
        else:
            # CacheEntry points to another job, but source_job_id is NULL -> role unresolvable!
            await task_manager.release_job(job.job_id)
            did_notify_fail = False
            async with serialized_write() as session:
                res_j = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job.job_id))
                j_f = res_j.scalar_one_or_none()
                if j_f and j_f.status not in ("done", "failed"):
                    j_f.status = "failed"
                    j_f.failure_error_code = "internal"
                    j_f.failure_message = "Corrupt or unresolvable job role"
                    session.add(
                        SSEEvent(
                            job_id=job.job_id,
                            event_type="status",
                            data=serialize_event_data({"status": "failed"}),
                        )
                    )
                    did_notify_fail = True
            if did_notify_fail and sse_coordinator is not None:
                await sse_coordinator.notify_job_event(job.job_id)
            return

    # 2. Cache Copy / Follower Recovery (source_job_id IS NOT NULL)
    source_job_id = job.source_job_id
    async with db_session.AsyncSessionLocal() as session:
        res_s = await session.execute(select(ReviewJob).where(ReviewJob.job_id == source_job_id))
        source_job = res_s.scalar_one_or_none()

    if not source_job or source_job.status == "failed":
        await task_manager.release_job(job.job_id)
        did_notify_fail = False
        async with serialized_write() as session:
            res_j = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job.job_id))
            j_f = res_j.scalar_one_or_none()
            if j_f and j_f.status not in ("done", "failed"):
                j_f.status = "failed"
                j_f.failure_error_code = "internal"
                j_f.failure_message = "Job processing failed due to internal error"
                session.add(
                    SSEEvent(
                        job_id=job.job_id,
                        event_type="status",
                        data=serialize_event_data({"status": "failed"}),
                    )
                )
                did_notify_fail = True
        if did_notify_fail and sse_coordinator is not None:
            await sse_coordinator.notify_job_event(job.job_id)
        return

    if source_job.status == "done":
        job_runner.submit(
            job.job_id,
            lambda j_id: run_cache_copy_job(
                j_id,
                source_job_id,
                sse_coordinator=sse_coordinator,
            ),
        )
    else:  # source_job.status in ("queued", "running")
        # Ensure source job is active or recovered
        if not await task_manager.is_job_active(source_job.job_id):
            await recover_and_schedule_idempotent_job(
                job=source_job,
                task_manager=task_manager,
                job_runner=job_runner,
                cache_coordinator=cache_coordinator,
                cache_key=cache_key,
                sse_coordinator=sse_coordinator,
            )
        job_runner.submit(
            job.job_id,
            lambda j_id: run_cache_follower_job(
                j_id,
                source_job_id=source_job_id,
                cache_key=cache_key,
                cache_coordinator=cache_coordinator,
                sse_coordinator=sse_coordinator,
            ),
        )



async def submit_job_to_manager(
    task_manager: BackgroundTaskManager,
    job_id: str,
    before_running_gate: Optional[asyncio.Event] = None,
    before_analysis_gate: Optional[asyncio.Event] = None,
    cache_coordinator: Optional[Any] = None,
    cache_key: Optional[str] = None,
) -> None:
    """
    TEST-ONLY HELPER: Submits a queued job directly to the BackgroundTaskManager,
    bypassing JobRunner and its concurrency semaphore.

    This is intentional — lifecycle tests (test_review_lifecycle.py, etc.) require
    fine-grained gate injection (before_running_gate, before_analysis_gate) that
    works independently of the concurrency limit. Production code must NOT call
    this function; use job_runner.submit() or _schedule_task() instead.

    If task scheduling fails, updates job to failed and re-raises error.
    """
    try:
        task_manager.submit_task(
            job_id,
            lambda j_id: run_review_job(
                j_id,
                before_running_gate=before_running_gate,
                before_analysis_gate=before_analysis_gate,
                cache_coordinator=cache_coordinator,
                cache_key=cache_key,
            ),
        )
    except Exception as exc:
        logger.exception(f"Scheduling failed for job {job_id}: {exc}")
        if cache_coordinator is not None and cache_key is not None:
            cache_coordinator.notify_key_done(cache_key, job_id)
        from sqlalchemy import delete
        from app.db.models import CacheEntry
        try:
            async with serialized_write() as session:
                if cache_key:
                    await session.execute(delete(CacheEntry).where(CacheEntry.cache_key == cache_key))
                result = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                job = result.scalar_one_or_none()
                if job:
                    job.status = "failed"
                    job.failure_error_code = "internal"
                    job.failure_message = "Task scheduling failed"
        except Exception:
            pass
        raise


async def get_job_by_id(job_id: str) -> Optional[dict[str, Any]]:
    """
    Fetches job details by job_id and formats the response dictionary per contract rules.
    Returns None if job_id does not exist.
    """
    async with db_session.AsyncSessionLocal() as session:
        result = await session.execute(
            select(ReviewJob)
            .options(selectinload(ReviewJob.findings))
            .where(ReviewJob.job_id == job_id)
        )
        job = result.scalar_one_or_none()
        if not job:
            return None

        if job.status in ("queued", "running"):
            return {
                "jobId": job.job_id,
                "status": job.status,
            }

        if job.status == "done":
            sorted_findings = sorted(job.findings, key=lambda f: f.ordering_index)
            return {
                "jobId": job.job_id,
                "status": "done",
                "findings": [
                    {
                        "id": f.finding_id,
                        "ruleId": f.rule_id,
                        "path": f.path,
                        "line": f.line,
                        "severity": f.severity,
                        "category": f.category,
                        "title": f.title,
                        "evidence": f.evidence,
                    }
                    for f in sorted_findings
                ],
                "usage": {
                    "inputBytes": job.input_bytes,
                    "chunks": job.chunk_count,
                    "cacheHit": job.cache_hit,
                },
            }

        # job.status == "failed"
        return {
            "jobId": job.job_id,
            "status": "failed",
            "error": {
                "code": job.failure_error_code or "internal",
                "message": job.failure_message or "Job processing failed",
            },
        }
