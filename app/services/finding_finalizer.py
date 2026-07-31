from typing import Iterable
from app.providers.models import Finding

DEFAULT_MAX_FINDINGS: int = 100


def finalize_findings(
    findings: Iterable[Finding],
    max_findings: int = DEFAULT_MAX_FINDINGS,
) -> list[Finding]:
    """
    Deduplicates findings by exact Finding.id equality, sorts them deterministically
    by (path, line, ruleId), validates max_findings, and truncates the resulting list.

    - Path ordering: lexicographic ascending (case-sensitive Unicode code points).
    - Line ordering: numeric ascending.
    - Rule ID ordering: lexicographic ascending (case-sensitive Unicode code points).
    - Deduplication: keeps the first encountered Finding object for duplicate IDs.
    - Full scan guarantee: does not affect provider scan logic.
    - max_findings=0 returns an empty list [].
    - Invalid max_findings types or negative values raise TypeError or ValueError.
    - Does not mutate input findings list or Finding objects.
    """
    if isinstance(max_findings, bool):
        raise TypeError("max_findings cannot be a boolean.")
    if not isinstance(max_findings, int):
        raise TypeError(f"max_findings must be an integer, got {type(max_findings).__name__}.")
    if max_findings < 0:
        raise ValueError(f"max_findings must be non-negative, got {max_findings}.")

    seen_ids: set[str] = set()
    unique_findings: list[Finding] = []
    for f in findings:
        if f.id not in seen_ids:
            seen_ids.add(f.id)
            unique_findings.append(f)

    sorted_findings = sorted(
        unique_findings,
        key=lambda f: (f.path, f.line, f.ruleId),
    )

    if max_findings == 0:
        return []

    return sorted_findings[:max_findings]
