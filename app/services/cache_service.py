import hashlib
import uuid
from typing import Any, Optional, Tuple
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.db.models import CacheEntry, ReviewJob
from app.db.session import AsyncSessionLocal, serialized_write

CACHE_KEY_VERSION: str = "v1"


def compute_cache_key(diff_text: str, provider: str = "mock", max_findings: int = 100) -> str:
    """
    Computes a deterministic cryptographic SHA-256 cache key for an accepted review request.
    Uses length-prefixed binary composition to preserve exact diff string fidelity (CRLF, Unicode, trailing newlines).
    Resolves defaults so omitted options, empty options {}, and explicit defaults produce identical keys.
    """
    resolved_provider = provider if provider in ("mock", "llm") else "mock"
    resolved_max_findings = max_findings if (isinstance(max_findings, int) and not isinstance(max_findings, bool) and max_findings >= 0) else 100

    version_bytes = CACHE_KEY_VERSION.encode("utf-8")
    diff_utf8 = diff_text.encode("utf-8")
    provider_bytes = resolved_provider.encode("utf-8")
    mf_bytes = str(resolved_max_findings).encode("utf-8")

    payload = (
        version_bytes
        + b":"
        + len(diff_utf8).to_bytes(4, "big")
        + diff_utf8
        + b":"
        + provider_bytes
        + b":"
        + mf_bytes
    )
    return hashlib.sha256(payload).hexdigest()


def validate_completed_source_integrity(source_job: ReviewJob) -> bool:
    """
    Validates completed source job integrity before serving as cache hit:
    - Status must be 'done'
    - input_bytes must be a non-negative integer
    - chunk_count must be a positive integer
    - ordering_index values on findings must be valid non-negative, unique, non-boolean integers
    """
    if source_job.status != "done":
        return False
    if source_job.input_bytes is None or source_job.chunk_count is None:
        return False
    if isinstance(source_job.input_bytes, bool) or not isinstance(source_job.input_bytes, int) or source_job.input_bytes < 0:
        return False
    if isinstance(source_job.chunk_count, bool) or not isinstance(source_job.chunk_count, int) or source_job.chunk_count < 1:
        return False

    findings = source_job.findings
    if not findings:
        return True

    seen_indexes = set()
    for f in findings:
        idx = f.ordering_index
        if idx is None or isinstance(idx, bool) or not isinstance(idx, int):
            return False
        if idx < 0 or idx in seen_indexes:
            return False
        seen_indexes.add(idx)

    return True


async def get_or_create_cache_ownership(
    cache_key: str,
    diff_text: str,
    provider: str,
    max_findings: int,
    cache_coordinator: Optional[Any] = None,
) -> Tuple[ReviewJob, str, str]:
    """
    Under an atomic serialized write lock:
    - Checks for an existing CacheEntry.
    - If found and source job is 'done' with valid integrity: returns (new_job, 'completed_hit', source_job_id).
    - If found and source job is 'queued'/'running' AND active in coordinator: returns (new_job, 'in_flight_hit', source_job_id).
    - If found and source job is 'queued'/'running' BUT NOT active in coordinator (orphaned after restart):
      marks old source failed ("Job processing was interrupted"), repoints CacheEntry to new owner job,
      registers new owner in coordinator, and returns (new_owner_job, 'miss', new_owner_job_id).
    - If found but source job is 'failed', corrupt, or missing: clears stale entry.
    - If miss / repoint: creates owner ReviewJob and CacheEntry with legacy-compatible metadata
      (findings_json="[]", input_bytes=0, chunk_count=0), registers owner in coordinator,
      and returns (owner_job, 'miss', owner_job.job_id).
    """
    async with serialized_write() as session:
        res = await session.execute(
            select(CacheEntry).where(CacheEntry.cache_key == cache_key)
        )
        entry = res.scalar_one_or_none()

        if entry and entry.job_id:
            res_source = await session.execute(
                select(ReviewJob).options(selectinload(ReviewJob.findings)).where(ReviewJob.job_id == entry.job_id)
            )
            source_job = res_source.scalar_one_or_none()

            if source_job:
                if source_job.status == "done":
                    if validate_completed_source_integrity(source_job):
                        new_job_id = str(uuid.uuid4())
                        new_job = ReviewJob(
                            job_id=new_job_id,
                            status="queued",
                            provider=provider,
                            max_findings=max_findings,
                            diff_text=diff_text,
                        )
                        session.add(new_job)
                        return new_job, "completed_hit", source_job.job_id
                    else:
                        # Corrupt completed source: do not reuse, delete stale cache entry
                        await session.delete(entry)
                        entry = None

                elif source_job.status in ("queued", "running"):
                    is_active = (
                        cache_coordinator.is_owner_active(cache_key, source_job.job_id)
                        if cache_coordinator is not None
                        else True
                    )
                    if is_active:
                        new_job_id = str(uuid.uuid4())
                        new_job = ReviewJob(
                            job_id=new_job_id,
                            status="queued",
                            provider=provider,
                            max_findings=max_findings,
                            diff_text=diff_text,
                        )
                        session.add(new_job)
                        return new_job, "in_flight_hit", source_job.job_id
                    else:
                        # Orphaned queued/running source across restart: mark old source failed
                        source_job.status = "failed"
                        source_job.failure_error_code = "internal"
                        source_job.failure_message = "Job processing was interrupted"
                else:  # source_job.status == "failed"
                    await session.delete(entry)
                    entry = None
            else:
                # Missing source job
                await session.delete(entry)
                entry = None

        # Create new owner ReviewJob
        owner_job_id = str(uuid.uuid4())
        owner_job = ReviewJob(
            job_id=owner_job_id,
            status="queued",
            provider=provider,
            max_findings=max_findings,
            diff_text=diff_text,
        )
        session.add(owner_job)
        await session.flush()

        if entry:
            # Repoint existing entry to new owner with legacy-compatible placeholders
            entry.job_id = owner_job_id
            entry.findings_json = "[]"
            entry.input_bytes = 0
            entry.chunk_count = 0
        else:
            new_entry = CacheEntry(
                cache_key=cache_key,
                job_id=owner_job_id,
                findings_json="[]",
                input_bytes=0,
                chunk_count=0,
            )
            session.add(new_entry)

        # Synchronously register owner in CacheCoordinator before releasing write lock
        if cache_coordinator is not None:
            cache_coordinator.register_owner(cache_key, owner_job_id)

        return owner_job, "miss", owner_job_id
