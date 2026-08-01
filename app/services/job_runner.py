"""
Job runner: wraps BackgroundTaskManager with an asyncio.Semaphore(4) concurrency gate.

The semaphore is acquired inside the asyncio task after it starts (not before
submit_task returns) so the HTTP response returns "202 queued" immediately.
The semaphore slot is released in the implicit ``async with`` finally block on
success, failure, or cancellation — no slot can be leaked.

Design choices
--------------
- The semaphore lives in JobRunner (not BackgroundTaskManager) to keep
  concurrency enforcement separate from task lifecycle management.
- submit() is intentionally synchronous so the HTTP handler never awaits it.
- running_count is a read-only operational diagnostic; tests must verify
  behaviour (job DB status, SSE events, worker entry/exit events) rather than
  polling this counter.
"""

import asyncio
from typing import Any, Callable, Awaitable


class JobRunner:
    """
    Wraps a BackgroundTaskManager with a concurrency semaphore.

    - submit() schedules a task via task_manager.submit_task().
    - The semaphore gate is INSIDE the wrapper coroutine, so the HTTP handler
      returns 202 queued immediately and the job waits for a slot asynchronously.
    - Slots are always released on exit (success, exception, cancellation).
    - Each create_app() instance receives its own JobRunner and semaphore.
    """

    def __init__(self, task_manager: Any, max_concurrent: int = 4) -> None:
        self._task_manager = task_manager
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self.max_concurrent = max_concurrent
        self._running: int = 0
        self._lock = asyncio.Lock()

    @property
    def running_count(self) -> int:
        """Number of tasks currently holding a semaphore slot (operational diagnostic)."""
        return self._running

    def submit(
        self,
        job_id: str,
        task_func: Callable[[str], Awaitable[None]],
    ) -> asyncio.Task:
        """
        Schedules job_id for execution behind the semaphore gate.

        Returns the asyncio.Task immediately (the task is created but may await
        the semaphore before calling task_func).
        """
        runner = self

        async def guarded_task(j_id: str) -> None:
            async with runner._semaphore:
                async with runner._lock:
                    runner._running += 1
                try:
                    await task_func(j_id)
                finally:
                    async with runner._lock:
                        runner._running -= 1

        return self._task_manager.submit_task(job_id, guarded_task)
