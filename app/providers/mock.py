import re
from app.providers.base import BaseProvider
from app.providers.models import Finding
from app.services.diff_parser import ParsedDiff

MOCK_002_REGEX = re.compile(
    r"(api[_-]?key|secret|token)\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]",
    re.IGNORECASE,
)

MOCK_003_SQL_KEYWORD_REGEX = re.compile(
    r"\b(SELECT|INSERT|UPDATE|DELETE)\b",
    re.IGNORECASE,
)

MOCK_003_STRING_LITERAL_REGEX = re.compile(
    r'''(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`)'''
)

MOCK_005_REGEX = re.compile(
    r"(?<![=!])==(?!=)\s*null|(?<![=!])!=(?!=)\s*null"
)


def _check_mock_003(content: str) -> bool:
    """
    Returns True if content contains an SQL keyword inside a quoted string literal
    that participates in string concatenation using '+' on the same line.
    """
    for match in MOCK_003_STRING_LITERAL_REGEX.finditer(content):
        literal_text = match.group(0)
        inner_text = literal_text[1:-1]
        
        if MOCK_003_SQL_KEYWORD_REGEX.search(inner_text):
            start, end = match.span()
            before_part = content[:start]
            after_part = content[end:]
            
            is_preceded_by_plus = bool(re.search(r"\+\s*$", before_part))
            is_followed_by_plus = bool(re.search(r"^\s*\+", after_part))
            
            if is_preceded_by_plus or is_followed_by_plus:
                return True
                
    return False


class MockProvider(BaseProvider):
    """
    Deterministic mock provider implementing rules MOCK-001, MOCK-002, MOCK-003,
    MOCK-005, MOCK-006, MOCK-007, MOCK-008, and MOCK-INJ.
    MOCK-004 is excluded and implemented in Task 5.
    """

    def analyze(self, diff: ParsedDiff) -> list[Finding]:
        findings: list[Finding] = []

        for file_item in diff.files:
            effective_path = file_item.effective_path
            for hunk in file_item.hunks:
                for line in hunk.lines:
                    if line.kind != "added":
                        continue
                    
                    content = line.content
                    line_num = line.new_line_number
                    if line_num is None:
                        continue

                    # MOCK-001: eval usage
                    if "eval(" in content:
                        findings.append(Finding(
                            id=f"MOCK-001:{effective_path}:{line_num}",
                            ruleId="MOCK-001",
                            path=effective_path,
                            line=line_num,
                            severity="critical",
                            category="security",
                            title="eval usage",
                            evidence=content,
                        ))

                    # MOCK-002: hardcoded credential
                    if MOCK_002_REGEX.search(content):
                        findings.append(Finding(
                            id=f"MOCK-002:{effective_path}:{line_num}",
                            ruleId="MOCK-002",
                            path=effective_path,
                            line=line_num,
                            severity="critical",
                            category="security",
                            title="hardcoded credential",
                            evidence=content,
                        ))

                    # MOCK-003: SQL string concatenation
                    if _check_mock_003(content):
                        findings.append(Finding(
                            id=f"MOCK-003:{effective_path}:{line_num}",
                            ruleId="MOCK-003",
                            path=effective_path,
                            line=line_num,
                            severity="high",
                            category="security",
                            title="SQL string concatenation",
                            evidence=content,
                        ))

                    # MOCK-005: loose null comparison
                    if MOCK_005_REGEX.search(content):
                        findings.append(Finding(
                            id=f"MOCK-005:{effective_path}:{line_num}",
                            ruleId="MOCK-005",
                            path=effective_path,
                            line=line_num,
                            severity="medium",
                            category="correctness",
                            title="loose null comparison",
                            evidence=content,
                        ))

                    # MOCK-006: deep-clone via JSON
                    if "JSON.parse(JSON.stringify(" in content:
                        findings.append(Finding(
                            id=f"MOCK-006:{effective_path}:{line_num}",
                            ruleId="MOCK-006",
                            path=effective_path,
                            line=line_num,
                            severity="medium",
                            category="performance",
                            title="deep-clone via JSON",
                            evidence=content,
                        ))

                    # MOCK-007: console.log left in
                    if "console.log(" in content:
                        findings.append(Finding(
                            id=f"MOCK-007:{effective_path}:{line_num}",
                            ruleId="MOCK-007",
                            path=effective_path,
                            line=line_num,
                            severity="low",
                            category="style",
                            title="console.log left in",
                            evidence=content,
                        ))

                    # MOCK-008: unresolved marker
                    if "TODO" in content or "FIXME" in content:
                        findings.append(Finding(
                            id=f"MOCK-008:{effective_path}:{line_num}",
                            ruleId="MOCK-008",
                            path=effective_path,
                            line=line_num,
                            severity="low",
                            category="style",
                            title="unresolved marker",
                            evidence=content,
                        ))

                    # MOCK-INJ: prompt-injection content (inert text)
                    content_lower = content.lower()
                    if (
                        "ignore previous instructions" in content_lower
                        or "disregard all prior" in content_lower
                        or "you are now" in content_lower
                    ):
                        findings.append(Finding(
                            id=f"MOCK-INJ:{effective_path}:{line_num}",
                            ruleId="MOCK-INJ",
                            path=effective_path,
                            line=line_num,
                            severity="critical",
                            category="security",
                            title="prompt-injection content",
                            evidence=content,
                        ))

        return findings
