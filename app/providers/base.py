from abc import ABC, abstractmethod
from app.providers.models import Finding
from app.services.diff_parser import ParsedDiff


class BaseProvider(ABC):
    @abstractmethod
    def analyze(self, diff: ParsedDiff) -> list[Finding]:
        """
        Analyzes a parsed diff and returns detected findings.
        Completely decoupled from HTTP routes, DB persistence, async jobs,
        caching, idempotency, SSE delivery, or file chunking.
        """
        pass
