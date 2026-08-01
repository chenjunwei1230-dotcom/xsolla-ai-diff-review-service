import json
from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from app.config import settings
from app.errors import (
    InternalError,
    InvalidDiffError,
    InvalidJsonError,
    NotFoundError,
    PayloadTooLargeError,
    RateLimitedError,
)
from app.services.background_tasks import BackgroundTaskManager
from app.services.cache_coordinator import CacheCoordinator
from app.services.cache_service import compute_cache_key, get_or_create_cache_ownership
from app.services.diff_parser import InvalidDiffError as ParserInvalidDiffError, parse_unified_diff
from app.services.review_jobs import (
    create_queued_job,
    get_job_by_id,
    run_cache_copy_job,
    run_cache_follower_job,
    run_review_job,
    submit_job_to_manager,
)

class NonStandardJsonConstantError(ValueError):
    pass


def _reject_json_constant(value: str):
    raise NonStandardJsonConstantError(f"Non-standard JSON constant '{value}' is not allowed")


router = APIRouter(prefix="/v1/reviews", tags=["reviews"])


@router.post("", status_code=status.HTTP_202_ACCEPTED)
@router.post("/", status_code=status.HTTP_202_ACCEPTED, include_in_schema=False)
async def submit_review(request: Request) -> JSONResponse:
    """
    POST /v1/reviews endpoint.
    Measures raw HTTP request body size, decodes JSON, strictly validates fields,
    synchronously checks diff parseability, performs cache lookup / creation,
    commits queued ReviewJob, schedules background worker,
    and returns HTTP 202 {"jobId": "...", "status": "queued"}.
    """
    # 0. Rate limiting enforcement for POST /v1/reviews
    rate_limiter = getattr(request.app.state, "rate_limiter", None)
    if rate_limiter:
        allowed, retry_after = await rate_limiter.check_rate_limit()
        if not allowed:
            raise RateLimitedError(retry_after=retry_after)

    # 1. Read raw request body bytes exactly once
    body_bytes = await request.body()

    # 2. Raw body payload size enforcement (1 MiB = 1048576 bytes)
    if len(body_bytes) > settings.max_payload_bytes:
        raise PayloadTooLargeError(
            f"Request payload exceeds maximum allowed size of {settings.max_payload_bytes} bytes"
        )

    # 3. JSON Decoding (strictly rejecting NaN / Infinity constants)
    try:
        decoded_body = body_bytes.decode("utf-8")
        data = json.loads(decoded_body, parse_constant=_reject_json_constant)
    except Exception:
        raise InvalidJsonError("Malformed JSON payload")

    # 4. Root JSON Object Check
    if not isinstance(data, dict):
        raise InvalidJsonError("JSON payload must be an object")

    # 5. Extract and Validate 'diff' Field
    if "diff" not in data or data["diff"] is None:
        raise InvalidDiffError("Missing required 'diff' field")

    diff_val = data["diff"]
    if not isinstance(diff_val, str) or not diff_val.strip():
        raise InvalidDiffError("Field 'diff' must be a non-empty string")

    # 6. Extract and Validate 'options' Field
    provider = "mock"
    max_findings = 100

    if "options" not in data:
        options_val = {}
    else:
        options_val = data["options"]
        if not isinstance(options_val, dict):
            raise InvalidDiffError("Field 'options' must be an object")

    if "provider" in options_val:
        prov_val = options_val["provider"]
        if prov_val is None or not isinstance(prov_val, str) or prov_val not in ("mock", "llm"):
            raise InvalidDiffError("Field 'options.provider' must be 'mock' or 'llm'")
        provider = prov_val

    if "maxFindings" in options_val:
        mf_val = options_val["maxFindings"]
        if isinstance(mf_val, bool) or not isinstance(mf_val, int) or mf_val < 0:
            raise InvalidDiffError("Field 'options.maxFindings' must be a non-negative integer")
        max_findings = mf_val

    # 7. Synchronous pre-commit parse check
    try:
        parse_unified_diff(diff_val)
    except ParserInvalidDiffError as exc:
        raise InvalidDiffError(str(exc))

    # 8. Extract raw Idempotency-Key header AFTER body and diff validation
    from app.services.idempotency_service import (
        compute_header_hash,
        extract_raw_idempotency_header,
        submit_review_job_with_race_retry,
    )
    from app.services.review_jobs import recover_and_schedule_idempotent_job
    from sqlalchemy import delete, select
    from app.db.models import CacheEntry, IdempotencyRecord, ReviewJob, SSEEvent
    from app.db.session import serialized_write
    from app.services.sse_service import serialize_event_data

    header_bytes, header_err = extract_raw_idempotency_header(request.scope)
    if header_err == "duplicate":
        raise InvalidDiffError("Duplicate Idempotency-Key headers are not allowed")
    if header_err == "empty":
        raise InvalidDiffError("Idempotency-Key header value cannot be empty or whitespace-only")

    # 9. Retrieve BackgroundTaskManager, JobRunner & CacheCoordinator
    task_manager: BackgroundTaskManager = getattr(request.app.state, "task_manager", None)
    if task_manager is None or task_manager.is_shutting_down:
        task_manager = BackgroundTaskManager()
        request.app.state.task_manager = task_manager

    from app.services.job_runner import JobRunner
    from app.config import settings as _settings
    job_runner: JobRunner = getattr(request.app.state, "job_runner", None)
    if job_runner is None:
        job_runner = JobRunner(task_manager, max_concurrent=_settings.max_concurrent_jobs)
        request.app.state.job_runner = job_runner

    cache_coordinator: Optional[CacheCoordinator] = getattr(request.app.state, "cache_coordinator", None)

    # 10. Atomic combined idempotency & cache submission
    job, hit_type, source_job_id = await submit_review_job_with_race_retry(
        header_bytes=header_bytes,
        body_bytes=body_bytes,
        diff_text=diff_val,
        provider=provider,
        max_findings=max_findings,
        cache_coordinator=cache_coordinator,
        task_manager=task_manager,
    )

    cache_key = compute_cache_key(diff_val, provider=provider, max_findings=max_findings)

    # 11. Schedule background worker or recover idempotent job
    from app.services.sse_service import SseEventCoordinator
    sse_coordinator: SseEventCoordinator = getattr(request.app.state, "sse_coordinator", None)
    if sse_coordinator is None or sse_coordinator.is_shutdown:
        sse_coordinator = SseEventCoordinator()
        request.app.state.sse_coordinator = sse_coordinator

    if hit_type != "idempotency_replay":
        if sse_coordinator:
            await sse_coordinator.notify_job_event(job.job_id)

        try:
            if hit_type == "miss":
                job_runner.submit(
                    job.job_id,
                    lambda j_id: run_review_job(
                        j_id,
                        cache_coordinator=cache_coordinator,
                        cache_key=cache_key,
                        sse_coordinator=sse_coordinator,
                    ),
                )
            elif hit_type == "completed_hit":
                job_runner.submit(
                    job.job_id,
                    lambda j_id: run_cache_copy_job(
                        j_id,
                        source_job_id,
                        sse_coordinator=sse_coordinator,
                    ),
                )
            else:  # hit_type == "in_flight_hit"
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
        except Exception:
            # Conditional scheduling-failure cleanup: strictly scoped to this failed job
            await task_manager.release_job(job.job_id)
            if cache_coordinator:
                cache_coordinator.notify_key_done(cache_key, job.job_id)

            header_hash = compute_header_hash(header_bytes) if header_bytes else None
            try:
                async with serialized_write() as session:
                    if header_hash:
                        await session.execute(
                            delete(IdempotencyRecord).where(
                                IdempotencyRecord.idempotency_key == header_hash,
                                IdempotencyRecord.job_id == job.job_id,
                            )
                        )
                    if hit_type == "miss":
                        await session.execute(
                            delete(CacheEntry).where(
                                CacheEntry.cache_key == cache_key,
                                CacheEntry.job_id == job.job_id,
                            )
                        )
                    res_j = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job.job_id))
                    j_fail = res_j.scalar_one_or_none()
                    if j_fail and j_fail.status not in ("done", "failed"):
                        j_fail.status = "failed"
                        j_fail.failure_error_code = "internal"
                        j_fail.failure_message = "Task scheduling failed"
                        session.add(SSEEvent(
                            job_id=job.job_id,
                            event_type="status",
                            data=serialize_event_data({"status": "failed"}),
                        ))
                if sse_coordinator:
                    await sse_coordinator.notify_job_event(job.job_id)
            except Exception:
                pass
            raise InternalError("Failed to schedule background review task")
    else:
        # Replay case: if queued or running after process restart without an active worker task
        if job.status in ("queued", "running") and not await task_manager.is_job_active(job.job_id):
            await recover_and_schedule_idempotent_job(
                job=job,
                task_manager=task_manager,
                cache_coordinator=cache_coordinator,
                cache_key=cache_key,
                sse_coordinator=sse_coordinator,
                job_runner=job_runner,
            )


    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "jobId": job.job_id,
            "status": "queued",
        },
    )


@router.get("/{job_id}", status_code=status.HTTP_200_OK)
async def get_review(job_id: str) -> JSONResponse:
    """
    GET /v1/reviews/{jobId} endpoint.
    Retrieves job status and findings/usage if complete. Returns HTTP 404 for unknown job_id.
    """
    job_data = await get_job_by_id(job_id)
    if not job_data:
        raise NotFoundError("Job not found")

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=job_data,
    )
