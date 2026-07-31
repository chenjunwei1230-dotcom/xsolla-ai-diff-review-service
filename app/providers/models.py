from dataclasses import dataclass
from typing import Literal

SeverityType = Literal["critical", "high", "medium", "low"]
CategoryType = Literal["security", "correctness", "performance", "style"]


@dataclass
class Finding:
    id: str
    ruleId: str
    path: str
    line: int
    severity: SeverityType
    category: CategoryType
    title: str
    evidence: str
