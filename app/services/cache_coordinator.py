import asyncio
import logging
from typing import Optional

logger = logging.getLogger(__name__)


class CacheCoordinator:
    """
    Application-owned single-flight coordinator for in-flight review requests.
    Tracks active asyncio.Event objects per cache key and active source ownership mapping
    to allow follower jobs to wait for in-flight cache owner completion safely.
    """

    def __init__(self):
        self._events: dict[str, asyncio.Event] = {}
        self._active_owners: dict[str, str] = {}

    def register_owner(self, cache_key: str, source_job_id: str) -> None:
        """Register active source ownership for a cache key and ensure event exists."""
        self._active_owners[cache_key] = source_job_id
        if cache_key not in self._events:
            self._events[cache_key] = asyncio.Event()

    def unregister_owner(self, cache_key: str, source_job_id: Optional[str] = None) -> None:
        """Remove active source ownership mapping if matching."""
        if source_job_id is None or self._active_owners.get(cache_key) == source_job_id:
            self._active_owners.pop(cache_key, None)

    def is_owner_active(self, cache_key: str, source_job_id: str) -> bool:
        """Check if source job is currently registered as the active owner task for cache_key."""
        return self._active_owners.get(cache_key) == source_job_id

    def get_or_create_event(self, cache_key: str) -> asyncio.Event:
        if cache_key not in self._events:
            self._events[cache_key] = asyncio.Event()
        return self._events[cache_key]

    def notify_key_done(self, cache_key: str, source_job_id: Optional[str] = None) -> None:
        self.unregister_owner(cache_key, source_job_id)
        event = self._events.pop(cache_key, None)
        if event is not None:
            event.set()

    async def wait_for_key(self, cache_key: str, timeout: float = 30.0) -> bool:
        event = self._events.get(cache_key)
        if event is None:
            return True

        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            logger.warning(f"Timeout waiting for in-flight cache key {cache_key}")
            return False

    def clear(self) -> None:
        for event in self._events.values():
            event.set()
        self._events.clear()
        self._active_owners.clear()
