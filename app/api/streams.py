import asyncio
import logging
from typing import AsyncGenerator
from fastapi import APIRouter, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.db.models import ReviewJob, SSEEvent
from app.db import session as db_session
from app.errors import InternalError, InvalidJsonError, NotFoundError
from app.services.sse_service import (
    ApplicationShutdownError,
    SseEventCoordinator,
    extract_last_event_id_from_scope,
    format_sse_frame,
    is_terminal_event,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/reviews", tags=["streams"])


async def _empty_generator() -> AsyncGenerator[str, None]:
    if False:
        yield ""


@router.get("/{job_id}/stream", status_code=status.HTTP_200_OK)
async def get_job_stream(job_id: str, request: Request) -> StreamingResponse:
    """
    GET /v1/reviews/{jobId}/stream endpoint.
    Performs pre-stream cursor validation, job existence check, and terminal state validation,
    then returns an SSE StreamingResponse.
    """
    # 1. Parse Last-Event-ID from raw ASGI headers
    last_event_id, err = extract_last_event_id_from_scope(request.scope)
    if err == "duplicate":
        raise InvalidJsonError("Duplicate Last-Event-ID header")
    if err in ("empty", "invalid"):
        raise InvalidJsonError("Invalid Last-Event-ID header value")

    # 2. Check job existence in SQLite
    async with db_session.AsyncSessionLocal() as session:
        res = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
        job = res.scalar_one_or_none()
        if not job:
            raise NotFoundError("Job not found")

        # 3. Validate positive Last-Event-ID cursor before StreamingResponse
        if last_event_id > 0:
            res_cursor = await session.execute(select(SSEEvent).where(SSEEvent.id == last_event_id))
            cursor_evt = res_cursor.scalar_one_or_none()
            if not cursor_evt:
                raise InvalidJsonError("Last-Event-ID does not exist")
            if cursor_evt.job_id != job_id:
                raise InvalidJsonError("Last-Event-ID belongs to another job")

        # 4. Validate terminal job integrity & pre-acknowledged cursor before streaming
        if job.status in ("done", "failed"):
            res_all = await session.execute(
                select(SSEEvent).where(SSEEvent.job_id == job_id).order_by(SSEEvent.id.asc())
            )
            all_evts = res_all.scalars().all()
            term_evts = [e for e in all_evts if is_terminal_event(e)]

            if len(term_evts) != 1 or not all_evts or all_evts[-1].id != term_evts[0].id:
                raise InternalError("Corrupt job terminal state")

            term_evt = term_evts[0]
            if job.status == "done" and term_evt.event_type != "done":
                raise InternalError("Corrupt job terminal state")
            if job.status == "failed":
                if term_evt.event_type != "status" or '"failed"' not in term_evt.data:
                    raise InternalError("Corrupt job terminal state")

            if last_event_id == term_evt.id:
                # Terminal event already acknowledged by client cursor: return immediately closed stream
                return StreamingResponse(
                    _empty_generator(),
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "Connection": "keep-alive",
                        "X-Accel-Buffering": "no",
                    },
                )

    # 5. Obtain SseEventCoordinator from app.state
    coordinator: SseEventCoordinator = getattr(request.app.state, "sse_coordinator", None)
    if coordinator is None or coordinator.is_shutdown:
        coordinator = SseEventCoordinator()
        request.app.state.sse_coordinator = coordinator

    async def generate_sse_stream() -> AsyncGenerator[str, None]:
        token, observed_gen = await coordinator.subscribe(job_id)
        last_seen_id = last_event_id
        try:
            while True:
                # Query new events committed strictly after last_seen_id
                async with db_session.AsyncSessionLocal() as session:
                    res_events = await session.execute(
                        select(SSEEvent)
                        .where(SSEEvent.job_id == job_id, SSEEvent.id > last_seen_id)
                        .order_by(SSEEvent.id.asc())
                    )
                    events = res_events.scalars().all()

                is_terminal = False
                for evt in events:
                    last_seen_id = evt.id
                    yield format_sse_frame(evt.id, evt.event_type, evt.data)
                    if is_terminal_event(evt):
                        is_terminal = True

                if is_terminal:
                    break

                # Inspect durable terminal job state from DB after EVERY batch
                async with db_session.AsyncSessionLocal() as session:
                    res_j = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
                    j = res_j.scalar_one_or_none()
                    if j and j.status in ("done", "failed"):
                        res_all = await session.execute(
                            select(SSEEvent).where(SSEEvent.job_id == job_id).order_by(SSEEvent.id.asc())
                        )
                        all_evts = res_all.scalars().all()
                        term_evts = [e for e in all_evts if is_terminal_event(e)]
                        if len(term_evts) != 1 or not all_evts or all_evts[-1].id != term_evts[0].id:
                            raise InternalError("Corrupt job terminal state")
                        if term_evts[0].id <= last_seen_id:
                            break

                # Check generation gap before waiting
                if token.channel.generation != observed_gen:
                    observed_gen = token.channel.generation
                    continue

                # Event-driven wait: wait on condition notification or shutdown
                try:
                    observed_gen = await coordinator.wait_for_change(token, observed_gen)
                except ApplicationShutdownError:
                    break
        finally:
            await coordinator.unsubscribe(token)

    return StreamingResponse(
        generate_sse_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
