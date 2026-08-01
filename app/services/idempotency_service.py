import hashlib
import logging
import secrets
from typing import Any, Optional, Tuple
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.exc import IntegrityError

from app.db.models import IdempotencyRecord, ReviewJob
from app.db.session import AsyncSession, serialized_write
from app.errors import IdempotencyConflictError, InternalError
from app.services.cache_service import compute_cache_key, get_or_create_cache_ownership_tx

logger = logging.getLogger(__name__)


def extract_raw_idempotency_header(scope: dict) -> Tuple[Optional[bytes], Optional[str]]:
    """
    Extracts raw Idempotency-Key bytes directly from ASGI request scope['headers'].
    Returns:
    - (val_bytes, None): valid single header bytes.
    - (None, None): absent header (normal non-idempotent submission).
    - (None, "duplicate"): duplicate header present (rejected as invalid_diff).
    - (None, "empty"): empty or whitespace-only header (rejected as invalid_diff).
    """
    headers = scope.get("headers", [])
    raw_matches = [val for name, val in headers if name.lower() == b"idempotency-key"]

    if not raw_matches:
        return None, None

    if len(raw_matches) > 1:
        return None, "duplicate"

    val_bytes = raw_matches[0]
    if not val_bytes or not val_bytes.strip():
        return None, "empty"

    return val_bytes, None


def compute_header_hash(raw_header_bytes: bytes) -> str:
    """Computes SHA-256 hex digest over exact raw header bytes."""
    return hashlib.sha256(raw_header_bytes).hexdigest()


def compute_body_hash(raw_body_bytes: bytes) -> str:
    """Computes SHA-256 hex digest over exact raw HTTP request body bytes."""
    return hashlib.sha256(raw_body_bytes).hexdigest()


async def submit_review_job_atomic(
    session: AsyncSession,
    header_bytes: Optional[bytes],
    body_bytes: bytes,
    diff_text: str,
    provider: str,
    max_findings: int,
    cache_coordinator: Optional[Any] = None,
) -> Tuple[ReviewJob, str, str]:
    """
    Executes atomic submission under one existing AsyncSession transaction:
    1. Checks IdempotencyRecord if header_bytes present.
    2. Serves replay or conflict if existing.
    3. Performs cache lookup/creation via get_or_create_cache_ownership_tx.
    4. Inserts IdempotencyRecord for new job.
    """
    header_hash = compute_header_hash(header_bytes) if header_bytes else None
    body_hash = compute_body_hash(body_bytes)

    if header_hash is not None:
        res_rec = await session.execute(
            select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == header_hash)
        )
        existing_rec = res_rec.scalar_one_or_none()
        if existing_rec:
            if secrets.compare_digest(existing_rec.request_hash, body_hash):
                res_job = await session.execute(
                    select(ReviewJob).where(ReviewJob.job_id == existing_rec.job_id)
                )
                job = res_job.scalar_one_or_none()
                if not job:
                    raise InternalError("Corrupt idempotency record reference")
                return job, "idempotency_replay", job.job_id
            else:
                raise IdempotencyConflictError("Idempotency key reused with a different request payload")

    # Perform Task 9 cache lookup/creation using the same session
    cache_key = compute_cache_key(diff_text, provider=provider, max_findings=max_findings)
    job, hit_type, source_job_id = await get_or_create_cache_ownership_tx(
        session=session,
        cache_key=cache_key,
        diff_text=diff_text,
        provider=provider,
        max_findings=max_findings,
        cache_coordinator=cache_coordinator,
    )

    if header_hash is not None:
        rec = IdempotencyRecord(
            idempotency_key=header_hash,
            request_hash=body_hash,
            job_id=job.job_id,
        )
        session.add(rec)

    return job, hit_type, source_job_id


async def submit_review_job_with_race_retry(
    header_bytes: Optional[bytes],
    body_bytes: bytes,
    diff_text: str,
    provider: str,
    max_findings: int,
    cache_coordinator: Optional[Any] = None,
    task_manager: Optional[Any] = None,
) -> Tuple[ReviewJob, str, str]:
    """
    Wrapper around submit_review_job_atomic with serialized_write() lock and IntegrityError race recovery.
    Reserves job in JobExecutionRegistry inside transaction after job object is obtained.
    """
    attempted_job_id: Optional[str] = None
    cache_key = compute_cache_key(diff_text, provider=provider, max_findings=max_findings)

    try:
        async with serialized_write() as session:
            job, hit_type, source_job_id = await submit_review_job_atomic(
                session=session,
                header_bytes=header_bytes,
                body_bytes=body_bytes,
                diff_text=diff_text,
                provider=provider,
                max_findings=max_findings,
                cache_coordinator=cache_coordinator,
            )
            attempted_job_id = job.job_id
            # Reserve in execution registry before transaction releases lock
            if task_manager is not None and hit_type != "idempotency_replay":
                await task_manager.reserve_job(job.job_id)
            return job, hit_type, source_job_id

    except IntegrityError as exc:
        logger.warning(f"IntegrityError during idempotency submission: {exc}")
        # Rollback cleanup of in-memory registrations for attempted job
        if attempted_job_id and task_manager:
            await task_manager.release_job(attempted_job_id)
        if attempted_job_id and cache_coordinator:
            cache_coordinator.unregister_owner(cache_key, attempted_job_id)

        # Fresh transaction race recovery
        if header_bytes is not None:
            header_hash = compute_header_hash(header_bytes)
            body_hash = compute_body_hash(body_bytes)
            async with serialized_write() as session:
                res_rec = await session.execute(
                    select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == header_hash)
                )
                winning_rec = res_rec.scalar_one_or_none()
                if winning_rec:
                    if secrets.compare_digest(winning_rec.request_hash, body_hash):
                        res_job = await session.execute(
                            select(ReviewJob).where(ReviewJob.job_id == winning_rec.job_id)
                        )
                        winning_job = res_job.scalar_one_or_none()
                        if winning_job:
                            return winning_job, "idempotency_replay", winning_job.job_id
                        raise InternalError("Corrupt idempotency record reference")
                    else:
                        raise IdempotencyConflictError("Idempotency key reused with a different request payload")

        raise InternalError("Database write error during review submission")
    except Exception:
        if attempted_job_id and task_manager:
            await task_manager.release_job(attempted_job_id)
        if attempted_job_id and cache_coordinator:
            cache_coordinator.unregister_owner(cache_key, attempted_job_id)
        raise
