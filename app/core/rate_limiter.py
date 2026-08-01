import asyncio
import math
import time
from typing import Callable, Optional


class SlidingWindowRateLimiter:
    """
    In-process sliding-window rate limiter for HTTP endpoints.
    Enforces a maximum number of requests within a rolling time window.
    """

    def __init__(
        self,
        max_requests: int = 30,
        window_seconds: float = 60.0,
        time_func: Optional[Callable[[], float]] = None,
    ):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.timestamps: list[float] = []
        self._lock = asyncio.Lock()
        self._time_func = time_func or time.monotonic

    async def check_rate_limit(self) -> tuple[bool, Optional[int]]:
        """
        Checks if a new request is allowed under the rate limit.
        Returns:
            (True, None) if the request is permitted.
            (False, retry_after_seconds) if the rate limit is exceeded.
        """
        async with self._lock:
            now = self._time_func()
            cutoff = now - self.window_seconds

            # Purge timestamps older than the rolling window
            self.timestamps = [ts for ts in self.timestamps if ts > cutoff]

            if len(self.timestamps) >= self.max_requests:
                # Calculate integer Retry-After header value (seconds remaining for the oldest request to drop off)
                oldest_ts = self.timestamps[0]
                seconds_until_expiry = self.window_seconds - (now - oldest_ts)
                retry_after = max(1, math.ceil(seconds_until_expiry))
                return False, retry_after

            # Record current request timestamp
            self.timestamps.append(now)
            return True, None

    async def reset(self) -> None:
        """Clears all recorded timestamps."""
        async with self._lock:
            self.timestamps.clear()
