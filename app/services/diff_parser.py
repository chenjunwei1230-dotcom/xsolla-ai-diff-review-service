import re
from dataclasses import dataclass, field
from typing import Literal, Optional


class InvalidDiffError(Exception):
    """Raised when unified diff text is empty, malformed, or unparseable."""
    pass


LineKind = Literal["context", "added", "removed", "metadata"]


@dataclass
class ParsedLine:
    kind: LineKind
    content: str
    raw_line: str
    old_line_number: Optional[int]
    new_line_number: Optional[int]


@dataclass
class ParsedHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    header_text: str
    lines: list[ParsedLine] = field(default_factory=list)


@dataclass
class ParsedFile:
    old_path: str
    new_path: str
    effective_path: str
    hunks: list[ParsedHunk] = field(default_factory=list)
    raw_text: str = ""


@dataclass
class ParsedDiff:
    files: list[ParsedFile] = field(default_factory=list)


HUNK_HEADER_REGEX = re.compile(
    r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@"
)


def _parse_path_header(line: str, prefix: str) -> str:
    """
    Extract file path from a '--- <path>' or '+++ <path>' header line.
    Strips trailing timestamps and optional tabs.
    """
    path_part = line[len(prefix):].strip()
    if not path_part:
        return ""
    
    # If path is tab-separated from timestamp, take the first part
    if "\t" in path_part:
        path_part = path_part.split("\t")[0].strip()
    
    # Strip quotes if present
    if path_part.startswith('"') and path_part.endswith('"') and len(path_part) >= 2:
        path_part = path_part[1:-1]
        
    return path_part


def _strip_file_prefix(path: str) -> str:
    """Strip leading 'a/' or 'b/' prefix from unified diff file path."""
    if path == "/dev/null":
        return "/dev/null"
    if path.startswith("b/"):
        return path[2:]
    if path.startswith("a/"):
        return path[2:]
    return path


def parse_unified_diff(diff_text: str) -> ParsedDiff:
    """
    Parses a unified diff string into structured ParsedDiff model.
    Raises InvalidDiffError if diff_text is empty, missing headers, or malformed.
    """
    if not diff_text or not isinstance(diff_text, str) or not diff_text.strip():
        raise InvalidDiffError("Diff payload is empty or whitespace-only.")

    lines = diff_text.replace("\r\n", "\n").split("\n")
    
    # Find all file header positions (lines starting with '--- ' followed eventually by '+++ ')
    # A valid file section requires '--- ' header, '+++ ' header, and at least one '@@ ' hunk header.
    parsed_files: list[ParsedFile] = []
    
    i = 0
    n = len(lines)
    section_start_index = 0
    
    while i < n:
        line = lines[i]
        
        # Look for file section starting with '--- '
        if line.startswith("--- "):
            old_path = _parse_path_header(line, "--- ")
            i += 1
            
            # Expect '+++ ' on next line (or after preamble lines)
            if i >= n or not lines[i].startswith("+++ "):
                raise InvalidDiffError(f"Missing expected '+++' header after '---' header at line {i}.")
            
            new_path = _parse_path_header(lines[i], "+++ ")
            i += 1
            
            if not old_path or not new_path:
                raise InvalidDiffError("File path in headers cannot be empty.")
                
            # Determine effective path
            if new_path == "/dev/null":
                effective_path = _strip_file_prefix(old_path)
            elif old_path == "/dev/null":
                effective_path = _strip_file_prefix(new_path)
            else:
                effective_path = _strip_file_prefix(new_path)
                
            parsed_file = ParsedFile(
                old_path=old_path,
                new_path=new_path,
                effective_path=effective_path,
                hunks=[]
            )
            
            # Collect raw lines for this file section (including attributable preamble lines)
            file_lines_raw = lines[section_start_index:i]
            
            # Read hunks for this file
            while i < n:
                curr_line = lines[i]
                
                # Next file section encountered (or next git preamble)
                if curr_line.startswith("--- ") or curr_line.startswith("diff --git ") or curr_line.startswith("diff "):
                    break
                
                # Check for hunk header
                if curr_line.startswith("@@ "):
                    match = HUNK_HEADER_REGEX.match(curr_line)
                    if not match:
                        raise InvalidDiffError(f"Malformed hunk header: {curr_line}")
                    
                    old_start = int(match.group(1))
                    old_count = int(match.group(2)) if match.group(2) is not None else 1
                    new_start = int(match.group(3))
                    new_count = int(match.group(4)) if match.group(4) is not None else 1
                    
                    hunk = ParsedHunk(
                        old_start=old_start,
                        old_count=old_count,
                        new_start=new_start,
                        new_count=new_count,
                        header_text=curr_line,
                        lines=[]
                    )
                    file_lines_raw.append(curr_line)
                    i += 1
                    
                    curr_old_line = old_start
                    curr_new_line = new_start
                    
                    # Read hunk body lines
                    while i < n:
                        hunk_line = lines[i]
                        
                        # Stop if next hunk header, next file header, or next git preamble
                        if (
                            hunk_line.startswith("@@ ")
                            or hunk_line.startswith("--- ")
                            or hunk_line.startswith("diff --git ")
                            or hunk_line.startswith("diff ")
                        ):
                            break
                        
                        # Process hunk body line
                        if hunk_line.startswith("+"):
                            hunk.lines.append(ParsedLine(
                                kind="added",
                                content=hunk_line[1:],
                                raw_line=hunk_line,
                                old_line_number=None,
                                new_line_number=curr_new_line
                            ))
                            curr_new_line += 1
                        elif hunk_line.startswith("-"):
                            hunk.lines.append(ParsedLine(
                                kind="removed",
                                content=hunk_line[1:],
                                raw_line=hunk_line,
                                old_line_number=curr_old_line,
                                new_line_number=None
                            ))
                            curr_old_line += 1
                        elif hunk_line.startswith(" "):
                            hunk.lines.append(ParsedLine(
                                kind="context",
                                content=hunk_line[1:],
                                raw_line=hunk_line,
                                old_line_number=curr_old_line,
                                new_line_number=curr_new_line
                            ))
                            curr_old_line += 1
                            curr_new_line += 1
                        elif hunk_line.startswith("\\"):
                            # Metadata line like "\ No newline at end of file"
                            hunk.lines.append(ParsedLine(
                                kind="metadata",
                                content=hunk_line,
                                raw_line=hunk_line,
                                old_line_number=None,
                                new_line_number=None
                            ))
                        elif hunk_line == "" and i == n - 1:
                            # Trailing empty line at end of diff payload
                            break
                        else:
                            raise InvalidDiffError(
                                f"Unparseable line in hunk body at line {i + 1}: '{hunk_line}'"
                            )
                        
                        file_lines_raw.append(hunk_line)
                        i += 1
                    
                    # Validate hunk body: must contain at least one processable line
                    processable_lines = [l for l in hunk.lines if l.kind in ("added", "removed", "context")]
                    if not processable_lines:
                        raise InvalidDiffError(f"Hunk header '{hunk.header_text}' has no processable body lines.")
                    
                    # Validate hunk line counts: consumed_old == old_count, consumed_new == new_count
                    consumed_old = sum(1 for l in hunk.lines if l.kind in ("context", "removed"))
                    consumed_new = sum(1 for l in hunk.lines if l.kind in ("context", "added"))
                    
                    if consumed_old != old_count or consumed_new != new_count:
                        raise InvalidDiffError(
                            f"Hunk count mismatch in header '{hunk.header_text}': "
                            f"expected old={old_count}, got {consumed_old}; "
                            f"expected new={new_count}, got {consumed_new}."
                        )

                    parsed_file.hunks.append(hunk)
                else:
                    # Skip preamble / git metadata lines (e.g. diff --git, index, etc.)
                    if curr_line.startswith("+++ "):
                        raise InvalidDiffError(f"Unexpected '+++' header without preceding '---' header at line {i + 1}.")
                    i += 1
            
            if not parsed_file.hunks:
                raise InvalidDiffError(f"No valid hunks found for file {effective_path}.")
                
            parsed_file.raw_text = "\n".join(file_lines_raw)
            parsed_files.append(parsed_file)
            section_start_index = i
        elif line.startswith("+++ "):
            raise InvalidDiffError(f"Unexpected '+++' header without preceding '---' header at line {i + 1}.")
        else:
            i += 1

    if not parsed_files:
        raise InvalidDiffError("Diff string contains no valid unified diff file sections.")

    return ParsedDiff(files=parsed_files)
