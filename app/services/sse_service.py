import asyncio
import json
import logging
from typing import Any, Dict, Optional, Tuple

from app.db.models import SSEEvent
from app.errors import InvalidJsonError

logger = logging.getLogger(__name__)

ALLOWLISTED_EVENT_TYPES = {"status", "finding", "done"}
MAX_SQLITE_INT = 9223372036854775807


class ApplicationShutdownError(Exception):
    """Raised when coordinator is shutting down while waiting."""
    pass


def serialize_event_data(payload: Dict[str, Any]) -> str:
    """
    Deterministically serializes payload to compact single-line JSON.
    Rejects NaN / Infinity, escapes newlines/control characters, guarantees UTF-8 safety.
    """
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def format_sse_frame(event_id: int, event_type: str, data: str) -> str:
    """
    Formats a validated event ID, event type, and serialized JSON string into an SSE wire frame.
    """
    if event_type not in ALLOWLISTED_EVENT_TYPES:
        raise ValueError(f"Event type '{event_type}' is not allowlisted")
    return f"id: {event_id}\nevent: {event_type}\ndata: {data}\n\n"


def is_terminal_event(evt: SSEEvent) -> bool:
    """
    Evaluates whether an SSEEvent represents a job's terminal event.
    Terminal events are:
    1. event_type == "done"
    2. event_type == "status" with data payload exactly {"status":"failed"}
    """
    if evt.event_type == "done":
        return True
    if evt.event_type == "status":
        try:
            data = json.loads(evt.data)
            return data.get("status") == "failed"
        except Exception:
            return False
    return False


def extract_last_event_id_from_scope(scope: dict) -> Tuple[Optional[int], Optional[str]]:
    """
    Parses Last-Event-ID from raw ASGI scope['headers'].
    Accepts ONLY one non-empty value containing strictly ASCII digit bytes 0x30-0x39 ('0'-'9').
    Rejects: duplicate headers, empty value, whitespace, '+', '-', non-ASCII, overflow.
    Returns:
    - (parsed_int, None): valid cursor (0 if header omitted)
    - (None, "duplicate"): multiple Last-Event-ID headers present
    - (None, "empty"): header present but empty
    - (None, "invalid"): invalid characters, whitespace, sign, or overflow
    """
    headers = scope.get("headers", [])
    raw_matches = [val for name, val in headers if name.lower() == b"last-event-id"]

    if not raw_matches:
        return 0, None

    if len(raw_matches) > 1:
        return None, "duplicate"

    val_bytes = raw_matches[0]
    if not val_bytes:
        return None, "empty"

    # Strict ASCII byte check (0x30='0' to 0x39='9')
    for b in val_bytes:
        if b < 0x30 or b > 0x39:
            return None, "invalid"

    try:
        val_str = val_bytes.decode("ascii")
        parsed_int = int(val_str)
        if parsed_int > MAX_SQLITE_INT:
            return None, "invalid"
        return parsed_int, None
    except Exception:
        return None, "invalid"


class SubscriptionToken:
    """
    Unique subscription token binding job_id, specific JobStreamChannel instance, and token ID.
    """
    def __init__(self, job_id: str, channel: "JobStreamChannel", token_id: int):
        self.job_id = job_id
        self.channel = channel
        self.token_id = token_id


class JobStreamChannel:
    """
    Per-job stream notification channel protecting condition, generation, and subscriber count.
    """

    def __init__(self, job_id: str):
        self.job_id: str = job_id
        self.condition = asyncio.Condition()
        self.generation: int = 0
        self.subscriber_count: int = 0


class SseEventCoordinator:
    """
    Application-owned single-flight versioned event coordinator.
    Manages per-job generation counters and asyncio.Condition notifications on app.state.
    """

    def __init__(self):
        self._channels: dict[str, JobStreamChannel] = {}
        self._lock = asyncio.Lock()
        self._shutdown: bool = False
        self._token_counter: int = 0

    @property
    def is_shutdown(self) -> bool:
        return self._shutdown

    async def subscribe(self, job_id: str) -> Tuple[SubscriptionToken, int]:
        """
        Subscribes a client to job_id notifications.
        Rejects if coordinator is shutting down.
        """
        async with self._lock:
            if self._shutdown:
                raise ApplicationShutdownError("Coordinator is shut down; cannot accept subscriptions.")
            if job_id not in self._channels:
                self._channels[job_id] = JobStreamChannel(job_id=job_id)
            channel = self._channels[job_id]
            channel.subscriber_count += 1
            self._token_counter += 1
            token = SubscriptionToken(job_id=job_id, channel=channel, token_id=self._token_counter)
            return token, channel.generation

    async def unsubscribe(self, token: Optional[SubscriptionToken]) -> None:
        """
        Safely unsubscribes a client from job_id notifications using exact token channel identity.
        Safe to call during or after shutdown.
        """
        if token is None:
            return
        async with self._lock:
            channel = token.channel
            channel.subscriber_count = max(0, channel.subscriber_count - 1)
            # Remove from map ONLY IF current map entry is the EXACT same channel instance and has 0 subscribers
            if channel.subscriber_count == 0 and self._channels.get(token.job_id) is channel and not self._shutdown:
                self._channels.pop(token.job_id, None)

    async def notify_job_event(self, job_id: str) -> None:
        """
        Wakes all subscribers waiting on job_id notifications by incrementing generation.
        Safe to call if no subscribers are currently listening.
        """
        async with self._lock:
            if self._shutdown:
                return
            channel = self._channels.get(job_id)
            if channel is not None:
                async with channel.condition:
                    channel.generation += 1
                    channel.condition.notify_all()

    async def wait_for_change(self, token_or_channel: Any, observed_gen: int) -> int:
        """
        Waits until channel.generation exceeds observed_gen or shutdown occurs.
        Accepts SubscriptionToken or JobStreamChannel for backward compatibility.
        No periodic timeout polling is used.
        """
        channel = token_or_channel.channel if hasattr(token_or_channel, "channel") else token_or_channel
        async with channel.condition:
            while channel.generation == observed_gen and not self._shutdown:
                await channel.condition.wait()
            if self._shutdown:
                raise ApplicationShutdownError("Coordinator is shutting down.")
            return channel.generation

    async def clear(self) -> None:
        """
        Shuts down coordinator, wakes all active condition waiters, and clears channels.
        """
        async with self._lock:
            self._shutdown = True
            for channel in list(self._channels.values()):
                async with channel.condition:
                    channel.condition.notify_all()
            self._channels.clear()
