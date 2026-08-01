import asyncio
import logging
from typing import Callable, Awaitable

logger = logging.getLogger(__name__)


class JobExecutionRegistry:
    """
    Tracks per-job active execution reservations to guarantee only one worker
    processes any given ReviewJob job_id.
    """

    def __init__(self):
        self._reserved_jobs: set[str] = set()
        self._lock = asyncio.Lock()

    async def reserve_job(self, job_id: str) -> bool:
        """Briefly acquires lock to reserve a job_id for execution."""
        async with self._lock:
            if job_id in self._reserved_jobs:
                return False
            self._reserved_jobs.add(job_id)
            return True

    async def release_job(self, job_id: str) -> None:
        """Briefly acquires lock to release a job_id reservation."""
        async with self._lock:
            self._reserved_jobs.discard(job_id)

    async def is_job_active(self, job_id: str) -> bool:
        """Briefly acquires lock to check if job_id is currently reserved."""
        async with self._lock:
            return job_id in self._reserved_jobs

    def clear(self) -> None:
        self._reserved_jobs.clear()


class BackgroundTaskManager:
    """
    Manages active background asyncio tasks for review job processing.
    Retains strong task references, handles graceful shutdown with grace period and cancellation await.
    """

    def __init__(self, grace_period: float = 5.0):
        self._tasks: set[asyncio.Task] = set()
        self._is_shutting_down: bool = False
        self._grace_period: float = grace_period
        self.execution_registry = JobExecutionRegistry()

    @property
    def is_shutting_down(self) -> bool:
        return self._is_shutting_down

    @property
    def active_count(self) -> int:
        return len(self._tasks)

    async def reserve_job(self, job_id: str) -> bool:
        return await self.execution_registry.reserve_job(job_id)

    async def release_job(self, job_id: str) -> None:
        await self.execution_registry.release_job(job_id)

    async def is_job_active(self, job_id: str) -> bool:
        return await self.execution_registry.is_job_active(job_id)

    def submit_task(self, job_id: str, task_func: Callable[[str], Awaitable[None]]) -> asyncio.Task:
        if self._is_shutting_down:
            raise RuntimeError("Task manager is shutting down; cannot accept new tasks.")

        async def wrapped_task(j_id: str) -> None:
            try:
                await task_func(j_id)
            finally:
                await self.execution_registry.release_job(j_id)

        task = asyncio.create_task(wrapped_task(job_id), name=f"review_job_{job_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def shutdown(self) -> None:
        self._is_shutting_down = True
        if not self._tasks:
            self.execution_registry.clear()
            return

        tasks_to_wait = list(self._tasks)
        done, pending = await asyncio.wait(tasks_to_wait, timeout=self._grace_period)

        if pending:
            curr_loop = None
            try:
                curr_loop = asyncio.get_running_loop()
            except RuntimeError:
                pass
            for task in pending:
                task.cancel()
                if curr_loop and task.get_loop() == curr_loop:
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass

        self._tasks.clear()
        self.execution_registry.clear()
