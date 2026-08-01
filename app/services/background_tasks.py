import asyncio
import logging
from typing import Callable, Awaitable

logger = logging.getLogger(__name__)


class BackgroundTaskManager:
    """
    Manages active background asyncio tasks for review job processing.
    Retains strong task references, handles graceful shutdown with grace period and cancellation await.
    """

    def __init__(self, grace_period: float = 5.0):
        self._tasks: set[asyncio.Task] = set()
        self._is_shutting_down: bool = False
        self._grace_period: float = grace_period

    @property
    def is_shutting_down(self) -> bool:
        return self._is_shutting_down

    @property
    def active_count(self) -> int:
        return len(self._tasks)

    def submit_task(self, job_id: str, task_func: Callable[[str], Awaitable[None]]) -> asyncio.Task:
        if self._is_shutting_down:
            raise RuntimeError("Task manager is shutting down; cannot accept new tasks.")

        task = asyncio.create_task(task_func(job_id), name=f"review_job_{job_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def shutdown(self) -> None:
        self._is_shutting_down = True
        if not self._tasks:
            return

        tasks_to_wait = list(self._tasks)
        done, pending = await asyncio.wait(tasks_to_wait, timeout=self._grace_period)

        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        self._tasks.clear()
