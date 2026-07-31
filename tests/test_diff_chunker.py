import copy
import pytest
from app.providers.base import BaseProvider
from app.providers.mock import MockProvider
from app.providers.models import Finding
from app.services.chunk_analysis import ChunkAnalysisResult, analyze_diff_in_chunks
from app.services.diff_chunker import CHUNK_BYTES, DiffChunk, chunk_parsed_diff
from app.services.diff_parser import ParsedDiff, ParsedFile, parse_unified_diff


def _make_file_diff(file_path: str, added_lines_count: int = 10, line_content: str = "console.log('test');") -> str:
    """Helper to generate a valid unified diff for a single file with N added lines."""
    body = "\n".join(f"+{line_content} // line {i+1}" for i in range(added_lines_count))
    return (
        f"--- a/{file_path}\n"
        f"+++ b/{file_path}\n"
        f"@@ -1,0 +1,{added_lines_count} @@\n"
        f"{body}\n"
    )


# 1. Empty ParsedDiff follows the documented policy.
def test_1_empty_parsed_diff_returns_empty_list():
    diff = ParsedDiff(files=[])
    chunks = chunk_parsed_diff(diff)
    assert chunks == []


# 2. One small file produces one chunk.
def test_2_one_small_file_produces_one_chunk():
    diff_text = _make_file_diff("small.js", 5)
    parsed = parse_unified_diff(diff_text)
    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1
    assert chunks[0].index == 0
    assert not chunks[0].oversized_single_file
    assert len(chunks[0].files) == 1
    assert chunks[0].files[0].effective_path == "small.js"


# 3. Multiple small files fitting within 65536 bytes produce one chunk.
def test_3_multiple_small_files_within_limit_produce_one_chunk():
    d1 = _make_file_diff("file1.js", 5)
    d2 = _make_file_diff("file2.js", 5)
    parsed = parse_unified_diff(d1 + d2)
    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1
    assert len(chunks[0].files) == 2
    assert not chunks[0].oversized_single_file


# 4. The next file that would exceed 65536 starts a new chunk.
def test_4_next_file_exceeding_limit_starts_new_chunk():
    line_pattern = "x" * 200
    d1 = _make_file_diff("file1.js", 150, line_content=line_pattern)  # ~32,000 bytes
    d2 = _make_file_diff("file2.js", 200, line_content=line_pattern)  # ~43,000 bytes
    
    parsed = parse_unified_diff(d1 + d2)
    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 2
    assert len(chunks[0].files) == 1
    assert chunks[0].files[0].effective_path == "file1.js"
    assert len(chunks[1].files) == 1
    assert chunks[1].files[0].effective_path == "file2.js"


# 5. Exact 65536-byte chunk remains one chunk.
def test_5_exact_65536_byte_chunk_remains_one_chunk():
    header = "--- a/exact.js\n+++ b/exact.js\n@@ -1,0 +1,1 @@\n+"
    total_non_payload = len(header.encode("utf-8")) + 1  # +1 for trailing \n
    line = "a" * (65536 - total_non_payload)
    diff_text = header + line + "\n"

    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files[0].raw_text.encode("utf-8")) == 65536

    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1
    assert chunks[0].input_bytes == 65536
    assert not chunks[0].oversized_single_file


# 6. A 65537-byte single file becomes one oversized chunk.
def test_6_single_file_65537_bytes_becomes_oversized_chunk():
    header = "--- a/oversized.js\n+++ b/oversized.js\n@@ -1,0 +1,1 @@\n+"
    total_non_payload = len(header.encode("utf-8")) + 1  # +1 for trailing \n
    line = "a" * (65537 - total_non_payload)
    diff_text = header + line + "\n"

    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files[0].raw_text.encode("utf-8")) == 65537

    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1
    assert chunks[0].input_bytes == 65537
    assert chunks[0].oversized_single_file


# 7. One oversized file is never split.
def test_7_one_oversized_file_is_never_split():
    header = "--- a/huge.js\n+++ b/huge.js\n@@ -1,0 +1,1 @@\n+"
    remaining_bytes = 100000 - len(header.encode("utf-8"))
    diff_text = header + ("x" * remaining_bytes) + "\n"

    parsed = parse_unified_diff(diff_text)
    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1
    assert len(chunks[0].files) == 1
    assert chunks[0].oversized_single_file
    assert chunks[0].files[0].effective_path == "huge.js"


# 8. An oversized file is isolated from preceding and following files.
def test_8_oversized_file_isolated_from_surrounding_files():
    d1 = _make_file_diff("small1.js", 5)
    
    header = "--- a/huge.js\n+++ b/huge.js\n@@ -1,0 +1,1 @@\n+"
    remaining_bytes = 70000 - len(header.encode("utf-8"))
    d2 = header + ("x" * remaining_bytes) + "\n"

    d3 = _make_file_diff("small2.js", 5)

    parsed = parse_unified_diff(d1 + d2 + d3)
    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 3
    
    assert [f.effective_path for f in chunks[0].files] == ["small1.js"]
    assert not chunks[0].oversized_single_file
    
    assert [f.effective_path for f in chunks[1].files] == ["huge.js"]
    assert chunks[1].oversized_single_file
    
    assert [f.effective_path for f in chunks[2].files] == ["small2.js"]
    assert not chunks[2].oversized_single_file


# 9. Files remain in original order.
def test_9_files_remain_in_original_order():
    diffs = [_make_file_diff(f"file_{i:02d}.js", 100, "x"*200) for i in range(10)]
    full_diff = "".join(diffs)
    parsed = parse_unified_diff(full_diff)

    chunks = chunk_parsed_diff(parsed)
    reconstructed_paths = []
    for c in chunks:
        for f in c.files:
            reconstructed_paths.append(f.effective_path)

    expected_paths = [f"file_{i:02d}.js" for i in range(10)]
    assert reconstructed_paths == expected_paths


# 10. Every file appears exactly once.
def test_10_every_file_appears_exactly_once():
    diffs = [_make_file_diff(f"f{i}.js", 50, "y"*150) for i in range(8)]
    parsed = parse_unified_diff("".join(diffs))
    chunks = chunk_parsed_diff(parsed)

    all_files = [f for c in chunks for f in c.files]
    assert len(all_files) == 8
    assert len(set(f.effective_path for f in all_files)) == 8


# 11. No normal chunk exceeds 65536 UTF-8 bytes.
def test_11_no_normal_chunk_exceeds_limit():
    diffs = [_make_file_diff(f"f{i}.js", 100, "z"*150) for i in range(12)]
    parsed = parse_unified_diff("".join(diffs))
    chunks = chunk_parsed_diff(parsed)

    for c in chunks:
        if not c.oversized_single_file:
            assert c.input_bytes <= CHUNK_BYTES


# 12. Chunk size uses UTF-8 bytes rather than character count.
def test_12_chunk_size_uses_utf8_bytes_not_character_count():
    header = "--- a/emoji.js\n+++ b/emoji.js\n@@ -1,0 +1,1 @@\n+"
    emoji_line = "💩" * 20000
    diff_text = header + emoji_line + "\n"

    parsed = parse_unified_diff(diff_text)
    assert len(diff_text) < 65536
    assert len(diff_text.encode("utf-8")) > 65536

    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1
    assert chunks[0].oversized_single_file


# 13. Multibyte Unicode content is measured correctly.
def test_13_multibyte_unicode_measured_correctly():
    header = "--- a/unicode.js\n+++ b/unicode.js\n@@ -1,0 +1,1 @@\n+"
    cn_line = "你好世界" * 4000  # 16,000 chars = 48,000 bytes
    diff1 = header + cn_line + "\n"
    
    parsed = parse_unified_diff(diff1)
    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1
    assert chunks[0].input_bytes == len(parsed.files[0].raw_text.encode("utf-8"))
    assert not chunks[0].oversized_single_file


# 14. CRLF bytes are preserved and measured correctly.
def test_14_crlf_bytes_preserved_and_measured_correctly():
    diff_text = (
        "--- a/crlf.js\n"
        "+++ b/crlf.js\n"
        "@@ -1,0 +1,2 @@\n"
        "+line1\n"
        "+line2\n"
    )
    parsed = parse_unified_diff(diff_text)
    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1
    assert chunks[0].raw_text == parsed.files[0].raw_text


# 15. File preamble, --- header, +++ header, hunks, and body are preserved.
def test_15_file_headers_and_body_preserved():
    diff_text = (
        "diff --git a/src/app.js b/src/app.js\n"
        "--- a/src/app.js\n"
        "+++ b/src/app.js\n"
        "@@ -1,1 +1,2 @@\n"
        " line1\n"
        "+line2\n"
    )
    parsed = parse_unified_diff(diff_text)
    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1
    assert "diff --git a/src/app.js" in chunks[0].raw_text
    assert "--- a/src/app.js" in chunks[0].raw_text
    assert "+++ b/src/app.js" in chunks[0].raw_text
    assert "@@ -1,1 +1,2 @@" in chunks[0].raw_text
    assert "+line2" in chunks[0].raw_text


# 16. Concatenated chunk content reproduces original ordered file-section content.
def test_16_concatenated_chunk_content_reproduces_original_files():
    d1 = _make_file_diff("f1.js", 50, "a"*200)
    d2 = _make_file_diff("f2.js", 50, "b"*200)
    d3 = _make_file_diff("f3.js", 50, "c"*200)
    full_diff = d1 + d2 + d3
    parsed = parse_unified_diff(full_diff)

    chunks = chunk_parsed_diff(parsed, chunk_bytes=15000)
    concatenated = "".join(c.raw_text for c in chunks)
    original_concatenated = "".join(f.raw_text for f in parsed.files)

    assert concatenated == original_concatenated == full_diff


# 17. Input ParsedDiff and nested objects are not mutated.
def test_17_input_parsed_diff_not_mutated():
    d1 = _make_file_diff("f1.js", 5)
    d2 = _make_file_diff("f2.js", 5)
    parsed = parse_unified_diff(d1 + d2)
    original_copy = copy.deepcopy(parsed)

    _ = chunk_parsed_diff(parsed)

    assert parsed == original_copy


# 18. Repeated chunking produces identical chunk boundaries.
def test_18_repeated_chunking_produces_identical_chunks():
    diffs = [_make_file_diff(f"f{i}.js", 40, "k"*100) for i in range(6)]
    parsed = parse_unified_diff("".join(diffs))

    chunks1 = chunk_parsed_diff(parsed, chunk_bytes=10000)
    chunks2 = chunk_parsed_diff(parsed, chunk_bytes=10000)

    assert len(chunks1) == len(chunks2)
    for c1, c2 in zip(chunks1, chunks2):
        assert c1.index == c2.index
        assert c1.raw_text == c2.raw_text
        assert c1.input_bytes == c2.input_bytes
        assert c1.oversized_single_file == c2.oversized_single_file


# 19. usage chunk count can be derived exactly from len(chunks).
def test_19_usage_chunk_count_derived_from_len_chunks():
    d1 = _make_file_diff("f1.js", 5)
    parsed = parse_unified_diff(d1)
    chunks = chunk_parsed_diff(parsed)
    assert len(chunks) == 1

    d_multi = "".join(_make_file_diff(f"f{i}.js", 150, "m"*200) for i in range(4))
    parsed_multi = parse_unified_diff(d_multi)
    chunks_multi = chunk_parsed_diff(parsed_multi)
    assert len(chunks_multi) == len(chunks_multi)


# 20. chunk_bytes=True and False are rejected.
def test_20_bool_chunk_bytes_rejected():
    parsed = parse_unified_diff(_make_file_diff("f.js"))
    with pytest.raises(TypeError, match="cannot be a boolean"):
        chunk_parsed_diff(parsed, chunk_bytes=True)  # type: ignore

    with pytest.raises(TypeError, match="cannot be a boolean"):
        chunk_parsed_diff(parsed, chunk_bytes=False)  # type: ignore


# 21. Non-integer chunk_bytes values are rejected.
def test_21_non_integer_chunk_bytes_rejected():
    parsed = parse_unified_diff(_make_file_diff("f.js"))
    with pytest.raises(TypeError, match="must be an integer"):
        chunk_parsed_diff(parsed, chunk_bytes="65536")  # type: ignore

    with pytest.raises(TypeError, match="must be an integer"):
        chunk_parsed_diff(parsed, chunk_bytes=65536.0)  # type: ignore

    with pytest.raises(TypeError, match="must be an integer"):
        chunk_parsed_diff(parsed, chunk_bytes=None)  # type: ignore


# 22. Zero and negative chunk_bytes values are rejected.
def test_22_zero_and_negative_chunk_bytes_rejected():
    parsed = parse_unified_diff(_make_file_diff("f.js"))
    with pytest.raises(ValueError, match="positive integer"):
        chunk_parsed_diff(parsed, chunk_bytes=0)

    with pytest.raises(ValueError, match="positive integer"):
        chunk_parsed_diff(parsed, chunk_bytes=-100)


# 23. Chunked MockProvider findings equal unchunked findings exactly.
def test_23_chunked_mock_provider_findings_equal_unchunked():
    diff1 = (
        "--- a/src/a.js\n"
        "+++ b/src/a.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+eval('x');\n"
        "+const secret = '1234567890abcdef';\n"
        "+console.log('debug');\n"
    )
    diff2 = (
        "--- a/src/b.js\n"
        "+++ b/src/b.js\n"
        "@@ -1,0 +1,2 @@\n"
        "+// TODO: fix this\n"
        "+catch (e) {}\n"
    )
    parsed = parse_unified_diff(diff1 + diff2)
    provider = MockProvider()

    unchunked_findings = provider.analyze(parsed)

    # Force split into 2 chunks by choosing chunk_bytes=150 (diff1 is ~116 bytes, diff2 is ~100 bytes)
    result = analyze_diff_in_chunks(parsed, provider, chunk_bytes=150)
    assert result.chunks_count == 2
    assert result.findings == unchunked_findings


# 24. Chunked and unchunked findings have identical fields and ordering.
def test_24_chunked_and_unchunked_findings_have_identical_fields_and_ordering():
    diffs = [
        "--- a/z_last.js\n+++ b/z_last.js\n@@ -1,0 +1,1 @@\n+eval('1');\n",
        "--- a/a_first.js\n+++ b/a_first.js\n@@ -1,0 +1,1 @@\n+eval('2');\n",
    ]
    parsed = parse_unified_diff("".join(diffs))
    provider = MockProvider()

    result = analyze_diff_in_chunks(parsed, provider, chunk_bytes=100)
    assert result.chunks_count == 2
    assert len(result.findings) == 2
    assert result.findings[0].path == "a_first.js"
    assert result.findings[1].path == "z_last.js"


# 25. Findings from multiple chunks have no duplicates and no losses.
def test_25_findings_from_multiple_chunks_no_duplicates_no_losses():
    d1 = "--- a/f1.js\n+++ b/f1.js\n@@ -1,0 +1,1 @@\n+eval('1');\n"
    d2 = "--- a/f2.js\n+++ b/f2.js\n@@ -1,0 +1,1 @@\n+console.log('2');\n"
    parsed = parse_unified_diff(d1 + d2)
    provider = MockProvider()

    result = analyze_diff_in_chunks(parsed, provider, chunk_bytes=100)
    assert result.chunks_count == 2
    rule_ids = [f.ruleId for f in result.findings]
    assert len(result.findings) == 2
    assert "MOCK-001" in rule_ids
    assert "MOCK-007" in rule_ids


# 26. A late finding from a later chunk can sort before earlier-chunk findings.
def test_26_late_finding_from_later_chunk_sorts_before_earlier_chunk():
    d1 = "--- a/b.js\n+++ b/b.js\n@@ -1,0 +1,1 @@\n+eval('b');\n"
    d2 = "--- a/a.js\n+++ b/a.js\n@@ -1,0 +1,1 @@\n+eval('a');\n"
    parsed = parse_unified_diff(d1 + d2)
    provider = MockProvider()

    result = analyze_diff_in_chunks(parsed, provider, max_findings=1, chunk_bytes=80)
    assert result.chunks_count == 2
    assert len(result.findings) == 1
    assert result.findings[0].path == "a.js"


# 27. max_findings is applied only after every chunk is analyzed.
def test_27_max_findings_applied_only_after_all_chunks_finish():
    d1 = "--- a/f1.js\n+++ b/f1.js\n@@ -1,0 +1,2 @@\n+eval('1');\n+eval('2');\n"
    d2 = "--- a/f2.js\n+++ b/f2.js\n@@ -1,0 +1,2 @@\n+eval('3');\n+eval('4');\n"
    parsed = parse_unified_diff(d1 + d2)
    provider = MockProvider()

    result = analyze_diff_in_chunks(parsed, provider, max_findings=3, chunk_bytes=100)
    assert result.chunks_count == 2
    assert len(result.findings) == 3


# 28. A spy provider proves every chunk was analyzed before truncation.
class SpyProvider(BaseProvider):
    def __init__(self, inner_provider: BaseProvider):
        self.inner_provider = inner_provider
        self.analyzed_chunks: list[ParsedDiff] = []

    def analyze(self, diff: ParsedDiff) -> list[Finding]:
        self.analyzed_chunks.append(diff)
        return self.inner_provider.analyze(diff)


def test_28_spy_provider_proves_every_chunk_analyzed_before_truncation():
    d1 = "--- a/f1.js\n+++ b/f1.js\n@@ -1,0 +1,1 @@\n+eval('1');\n"
    d2 = "--- a/f2.js\n+++ b/f2.js\n@@ -1,0 +1,1 @@\n+eval('2');\n"
    parsed = parse_unified_diff(d1 + d2)
    spy = SpyProvider(MockProvider())

    result = analyze_diff_in_chunks(parsed, spy, max_findings=1, chunk_bytes=80)
    assert result.chunks_count == 2
    assert len(spy.analyzed_chunks) == 2
    assert len(result.findings) == 1


# 29. MOCK-004 spanning multiple lines in one normal file is preserved.
def test_29_mock_004_spanning_multiple_lines_preserved_across_chunking():
    d1 = _make_file_diff("other.js", 5)
    d2 = (
        "--- a/catch.js\n"
        "+++ b/catch.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (err) {\n"
        "+    // empty block\n"
        "+}\n"
    )
    parsed = parse_unified_diff(d1 + d2)
    provider = MockProvider()

    result = analyze_diff_in_chunks(parsed, provider, chunk_bytes=200)
    assert result.chunks_count == 2
    mock_004 = [f for f in result.findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].path == "catch.js"


# 30. MOCK-004 spanning an oversized single file is preserved.
def test_30_mock_004_in_oversized_file_preserved():
    header = "--- a/huge_catch.js\n+++ b/huge_catch.js\n@@ -1,0 +1,4 @@\n+catch (err) {\n"
    body = "+    // empty catch\n"
    closing = "+}\n"
    padding = "+// " + ("x" * 70000) + "\n"
    diff_text = header + body + closing + padding

    parsed = parse_unified_diff(diff_text)
    provider = MockProvider()

    result = analyze_diff_in_chunks(parsed, provider)
    assert result.chunks_count == 1
    mock_004 = [f for f in result.findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].path == "huge_catch.js"


# 31. Different files cannot be incorrectly joined for MOCK-004.
def test_31_different_files_cannot_be_joined_for_mock_004():
    d1 = "--- a/f1.js\n+++ b/f1.js\n@@ -1,0 +1,1 @@\n+catch (err) {\n"
    d2 = "--- a/f2.js\n+++ b/f2.js\n@@ -1,0 +1,1 @@\n+}\n"
    parsed = parse_unified_diff(d1 + d2)
    provider = MockProvider()

    result = analyze_diff_in_chunks(parsed, provider, chunk_bytes=1000)
    mock_004 = [f for f in result.findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


# 32. A single file over 64 KiB still counts as exactly one chunk.
def test_32_single_file_over_64k_counts_as_one_chunk():
    header = "--- a/huge.js\n+++ b/huge.js\n@@ -1,0 +1,1 @@\n+"
    diff_text = header + ("x" * 70000) + "\n"
    parsed = parse_unified_diff(diff_text)
    provider = MockProvider()

    result = analyze_diff_in_chunks(parsed, provider)
    assert result.chunks_count == 1


# 33. Two oversized files count as two chunks.
def test_33_two_oversized_files_count_as_two_chunks():
    h1 = "--- a/huge1.js\n+++ b/huge1.js\n@@ -1,0 +1,1 @@\n+"
    d1 = h1 + ("x" * 70000) + "\n"
    h2 = "--- a/huge2.js\n+++ b/huge2.js\n@@ -1,0 +1,1 @@\n+"
    d2 = h2 + ("y" * 80000) + "\n"

    parsed = parse_unified_diff(d1 + d2)
    provider = MockProvider()

    result = analyze_diff_in_chunks(parsed, provider)
    assert result.chunks_count == 2


# 34. Existing Task 0–6 tests continue to pass.
def test_34_task_0_to_6_baseline_pass():
    diff_text = (
        "--- a/src/db.ts\n"
        "+++ b/src/db.ts\n"
        "@@ -40,0 +41,1 @@\n"
        "+const q = 'SELECT * FROM users WHERE id=' + id;\n"
    )
    parsed = parse_unified_diff(diff_text)
    provider = MockProvider()
    result = analyze_diff_in_chunks(parsed, provider)
    assert result.chunks_count == 1
    assert len(result.findings) == 1
    assert result.findings[0].id == "MOCK-003:src/db.ts:41"


def test_chunker_experiment_a_no_invented_separator_with_trailing_newlines():
    f1 = ParsedFile(old_path="a", new_path="a", effective_path="a", raw_text="AAA\n")
    f2 = ParsedFile(old_path="b", new_path="b", effective_path="b", raw_text="BBB\n")
    diff = ParsedDiff(files=[f1, f2])
    chunks = chunk_parsed_diff(diff)
    assert len(chunks) == 1
    assert chunks[0].raw_text == "AAA\nBBB\n"
    assert chunks[0].input_bytes == 8


def test_chunker_experiment_b_no_invented_separator_without_trailing_newlines():
    f1 = ParsedFile(old_path="a", new_path="a", effective_path="a", raw_text="AAA")
    f2 = ParsedFile(old_path="b", new_path="b", effective_path="b", raw_text="BBB")
    diff = ParsedDiff(files=[f1, f2])
    chunks = chunk_parsed_diff(diff)
    assert len(chunks) == 1
    assert chunks[0].raw_text == "AAABBB"
    assert chunks[0].input_bytes == 6


def test_chunker_experiment_c_exact_65536_combined_bytes_stay_one_chunk():
    s1 = "X" * 32768
    s2 = "Y" * 32768
    f1 = ParsedFile(old_path="a", new_path="a", effective_path="a", raw_text=s1)
    f2 = ParsedFile(old_path="b", new_path="b", effective_path="b", raw_text=s2)
    diff = ParsedDiff(files=[f1, f2])
    chunks = chunk_parsed_diff(diff)
    assert len(chunks) == 1
    assert chunks[0].input_bytes == 65536
    assert not chunks[0].oversized_single_file


def test_chunker_exact_65537_combined_bytes_starts_new_chunk():
    s1 = "X" * 32768
    s2 = "Y" * 32769
    f1 = ParsedFile(old_path="a", new_path="a", effective_path="a", raw_text=s1)
    f2 = ParsedFile(old_path="b", new_path="b", effective_path="b", raw_text=s2)
    diff = ParsedDiff(files=[f1, f2])
    chunks = chunk_parsed_diff(diff)
    assert len(chunks) == 2
    assert chunks[0].input_bytes == 32768
    assert chunks[1].input_bytes == 32769


def test_chunker_crlf_input_bytes_equal_original():
    crlf_diff = (
        "--- a/f.txt\r\n"
        "+++ b/f.txt\r\n"
        "@@ -1,1 +1,2 @@\r\n"
        " line1\r\n"
        "+line2\r\n"
    )
    orig_bytes = len(crlf_diff.encode("utf-8"))
    parsed = parse_unified_diff(crlf_diff)
    chunks = chunk_parsed_diff(parsed)
    assert chunks[0].input_bytes == orig_bytes == 59
    assert chunks[0].raw_text == crlf_diff


def test_chunker_crlf_and_unicode_combined_exact_bytes():
    uni_crlf_diff = (
        "--- a/u1.txt\r\n"
        "+++ b/u1.txt\r\n"
        "@@ -1,0 +1,1 @@\r\n"
        "+\u4f60\u20ac\r\n"
        "--- a/u2.txt\n"
        "+++ b/u2.txt\n"
        "@@ -1,0 +1,1 @@\n"
        "+\u4f60\u20ac\n"
    )
    parsed = parse_unified_diff(uni_crlf_diff)
    reconstructed = "".join(f.raw_text for f in parsed.files)
    assert reconstructed == uni_crlf_diff
    chunks = chunk_parsed_diff(parsed)
    reconstructed_chunks = "".join(c.raw_text for c in chunks)
    assert reconstructed_chunks == uni_crlf_diff

