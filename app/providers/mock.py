import re
from typing import Optional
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


def _is_char_in_string_or_comment(content: str, target_pos: int) -> bool:
    """Check if character position `target_pos` in `content` is inside a string or comment."""
    i = 0
    n = min(len(content), target_pos)
    in_string = None
    in_single_comment = False
    in_block_comment = False

    while i < n:
        ch = content[i]
        if in_string:
            if ch == '\\':
                i += 2
                continue
            elif ch == in_string:
                in_string = None
            i += 1
            continue

        if in_single_comment:
            i += 1
            continue

        if in_block_comment:
            if ch == '*' and i + 1 < n and content[i + 1] == '/':
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if ch == '/' and i + 1 < n and content[i + 1] == '/':
            in_single_comment = True
            i += 2
            continue

        if ch == '/' and i + 1 < n and content[i + 1] == '*':
            in_block_comment = True
            i += 2
            continue

        if ch in ('"', "'", '`'):
            in_string = ch
            i += 1
            continue

        i += 1

    return bool(in_string or in_single_comment or in_block_comment)


def _is_valid_catch_keyword(content: str, match: re.Match) -> bool:
    """
    Validates whether a matched 'catch' token in `content` is a standalone JS/TS catch keyword,
    excluding property access (.catch, ?.catch), identifiers, object keys ({ catch: ... }),
    assignment targets, and method declarations (catch() {}).
    """
    start_pos = match.start()
    end_pos = match.end()

    # 1. Check preceding context on the same line
    prefix = content[:start_pos].rstrip()
    if prefix:
        if prefix.endswith(".") or prefix.endswith("?.") or prefix.endswith("?"):
            return False
        if re.search(r"[\w\$]$", prefix):
            return False
        if re.search(r"\b(const|let|var|function|get|set|async|type|interface|class|enum)\s*$", prefix):
            return False

    # 2. Check succeeding context on the same line
    suffix = content[end_pos:].lstrip()
    if suffix:
        if suffix.startswith(":"):
            return False
        if suffix.startswith("="):
            return False

    return True


def _advance_line(new_file_lines: list, line_idx: int) -> Optional[int]:
    """
    Advances line_idx by 1 if and only if the next line exists and its
    new_line_number is exactly contiguous with the current line's new_line_number.
    Returns the new line_idx if contiguous, or None if non-contiguous or out of bounds.
    """
    next_idx = line_idx + 1
    if next_idx >= len(new_file_lines):
        return None

    curr_line = new_file_lines[line_idx]
    next_line = new_file_lines[next_idx]

    if (
        curr_line.new_line_number is None
        or next_line.new_line_number is None
        or next_line.new_line_number != curr_line.new_line_number + 1
    ):
        return None

    return next_idx


def _scan_catch_block(new_file_lines: list, start_line_idx: int, catch_end_pos: int) -> bool:
    """
    Scans from catch_end_pos in new_file_lines[start_line_idx] to see if it forms an empty catch block.
    Enforces new_line_number continuity across physical lines.
    Returns True if an empty catch block is found.
    """
    line_idx = start_line_idx
    char_pos = catch_end_pos
    num_lines = len(new_file_lines)

    in_string = None
    in_single_comment = False
    in_block_comment = False

    # 1. Skip whitespace / comments after 'catch' to locate optional '(' or '{'
    found_brace = False

    while line_idx < num_lines:
        content = new_file_lines[line_idx].content
        n = len(content)

        while char_pos < n:
            ch = content[char_pos]

            if in_string:
                if ch == '\\':
                    char_pos += 2
                    continue
                elif ch == in_string:
                    in_string = None
                char_pos += 1
                continue

            if in_single_comment:
                char_pos += 1
                continue

            if in_block_comment:
                if ch == '*' and char_pos + 1 < n and content[char_pos + 1] == '/':
                    in_block_comment = False
                    char_pos += 2
                else:
                    char_pos += 1
                continue

            if ch == '/' and char_pos + 1 < n and content[char_pos + 1] == '/':
                in_single_comment = True
                char_pos += 2
                continue

            if ch == '/' and char_pos + 1 < n and content[char_pos + 1] == '*':
                in_block_comment = True
                char_pos += 2
                continue

            if ch.isspace():
                char_pos += 1
                continue

            if ch == '(':
                # Parse parameter clause (...) balancing parens
                char_pos += 1
                paren_depth = 1
                param_chars = []

                while True:
                    content = new_file_lines[line_idx].content
                    n = len(content)
                    while char_pos < n:
                        pch = content[char_pos]
                        if in_string:
                            if pch == '\\':
                                char_pos += 2
                                continue
                            elif pch == in_string:
                                in_string = None
                            char_pos += 1
                            continue
                        if in_single_comment:
                            char_pos += 1
                            continue
                        if in_block_comment:
                            if pch == '*' and char_pos + 1 < n and content[char_pos + 1] == '/':
                                in_block_comment = False
                                char_pos += 2
                            else:
                                char_pos += 1
                            continue
                        if pch == '/' and char_pos + 1 < n and content[char_pos + 1] == '/':
                            in_single_comment = True
                            char_pos += 2
                            continue
                        if pch == '/' and char_pos + 1 < n and content[char_pos + 1] == '*':
                            in_block_comment = True
                            char_pos += 2
                            continue
                        if pch in ('"', "'", '`'):
                            in_string = pch
                            char_pos += 1
                            continue
                        if pch == '(':
                            paren_depth += 1
                            param_chars.append(pch)
                            char_pos += 1
                            continue
                        if pch == ')':
                            paren_depth -= 1
                            if paren_depth == 0:
                                char_pos += 1
                                break
                            param_chars.append(pch)
                            char_pos += 1
                            continue

                        param_chars.append(pch)
                        char_pos += 1

                    if paren_depth == 0:
                        break

                    next_idx = _advance_line(new_file_lines, line_idx)
                    if next_idx is None:
                        return False
                    line_idx = next_idx
                    char_pos = 0
                    in_single_comment = False

                if paren_depth != 0:
                    return False

                param_text = "".join(param_chars).strip()
                if not param_text:
                    # Empty parens catch() is a method call/declaration, not a catch clause
                    return False
                if "=>" in param_text or "function" in param_text:
                    # Arrow function or callback function inside promise.catch(...)
                    return False

                continue

            if ch == '{':
                found_brace = True
                char_pos += 1
                break

            # Character before '{' other than whitespace, comment, or '(' is invalid
            return False

        if found_brace:
            break

        next_idx = _advance_line(new_file_lines, line_idx)
        if next_idx is None:
            return False
        line_idx = next_idx
        char_pos = 0
        in_single_comment = False

    if not found_brace:
        return False

    # 2. Inside the catch block (brace_depth = 1) starting at (line_idx, char_pos)
    brace_depth = 1
    has_code_tokens = False

    while True:
        content = new_file_lines[line_idx].content
        n = len(content)

        while char_pos < n:
            ch = content[char_pos]

            if in_string:
                if ch == '\\':
                    char_pos += 2
                    continue
                elif ch == in_string:
                    in_string = None
                has_code_tokens = True
                char_pos += 1
                continue

            if in_single_comment:
                char_pos += 1
                continue

            if in_block_comment:
                if ch == '*' and char_pos + 1 < n and content[char_pos + 1] == '/':
                    in_block_comment = False
                    char_pos += 2
                else:
                    char_pos += 1
                continue

            if ch == '/' and char_pos + 1 < n and content[char_pos + 1] == '/':
                in_single_comment = True
                char_pos += 2
                continue

            if ch == '/' and char_pos + 1 < n and content[char_pos + 1] == '*':
                in_block_comment = True
                char_pos += 2
                continue

            if ch in ('"', "'", '`'):
                in_string = ch
                has_code_tokens = True
                char_pos += 1
                continue

            if ch == '{':
                brace_depth += 1
                has_code_tokens = True
                char_pos += 1
                continue

            if ch == '}':
                brace_depth -= 1
                if brace_depth == 0:
                    return not has_code_tokens
                char_pos += 1
                continue

            if ch.isspace():
                char_pos += 1
                continue

            has_code_tokens = True
            char_pos += 1

        next_idx = _advance_line(new_file_lines, line_idx)
        if next_idx is None:
            return False
        line_idx = next_idx
        char_pos = 0
        in_single_comment = False

    return False


def _check_empty_catch_line(new_file_lines: list, line_idx: int) -> bool:
    """Check if an added line at line_idx contains an empty catch block."""
    line = new_file_lines[line_idx]
    if line.kind != "added":
        return False

    content = line.content
    for match in re.finditer(r"\bcatch\b", content):
        start_pos = match.start()
        if not _is_char_in_string_or_comment(content, start_pos):
            if _is_valid_catch_keyword(content, match):
                if _scan_catch_block(new_file_lines, line_idx, match.end()):
                    return True
    return False


class MockProvider(BaseProvider):
    """
    Deterministic mock provider implementing rules MOCK-001, MOCK-002, MOCK-003,
    MOCK-004, MOCK-005, MOCK-006, MOCK-007, MOCK-008, and MOCK-INJ.
    """

    def analyze(self, diff: ParsedDiff) -> list[Finding]:
        findings: list[Finding] = []

        for file_item in diff.files:
            effective_path = file_item.effective_path

            # Reconstruct sequence of new-file lines (added + context)
            new_file_lines = []
            for hunk in file_item.hunks:
                for line in hunk.lines:
                    if line.kind in ("added", "context"):
                        new_file_lines.append(line)

            # Evaluate rules
            for idx, line in enumerate(new_file_lines):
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

                # MOCK-004: swallowed exception (empty catch block)
                if "catch" in content and _check_empty_catch_line(new_file_lines, idx):
                    findings.append(Finding(
                        id=f"MOCK-004:{effective_path}:{line_num}",
                        ruleId="MOCK-004",
                        path=effective_path,
                        line=line_num,
                        severity="high",
                        category="correctness",
                        title="swallowed exception",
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
