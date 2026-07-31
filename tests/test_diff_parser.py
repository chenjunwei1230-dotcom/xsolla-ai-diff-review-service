import pytest
from app.services.diff_parser import (
    InvalidDiffError,
    ParsedDiff,
    ParsedFile,
    ParsedHunk,
    ParsedLine,
    parse_unified_diff,
)


def test_parse_single_file_single_hunk():
    diff_text = (
        "--- a/src/db.ts\n"
        "+++ b/src/db.ts\n"
        "@@ -10,2 +10,3 @@\n"
        " const a = 1;\n"
        "-const b = 2;\n"
        "+const b = 3;\n"
        "+const c = 4;\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files) == 1
    file0 = parsed.files[0]
    assert file0.old_path == "a/src/db.ts"
    assert file0.new_path == "b/src/db.ts"
    assert file0.effective_path == "src/db.ts"
    assert len(file0.hunks) == 1
    hunk0 = file0.hunks[0]
    assert hunk0.old_start == 10
    assert hunk0.old_count == 2
    assert hunk0.new_start == 10
    assert hunk0.new_count == 3
    assert len(hunk0.lines) == 4


def test_added_lines_new_file_line_numbers():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,2 +1,4 @@\n"
        " def main():\n"
        "+    x = 10\n"
        "+    y = 20\n"
        "     return x\n"
    )
    parsed = parse_unified_diff(diff_text)
    lines = parsed.files[0].hunks[0].lines
    
    added_lines = [l for l in lines if l.kind == "added"]
    assert len(added_lines) == 2
    assert added_lines[0].new_line_number == 2
    assert added_lines[0].content == "    x = 10"
    assert added_lines[0].old_line_number is None
    
    assert added_lines[1].new_line_number == 3
    assert added_lines[1].content == "    y = 20"
    assert added_lines[1].old_line_number is None


def test_removed_lines_do_not_advance_new_line_number():
    diff_text = (
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -5,4 +5,2 @@\n"
        " line1\n"
        "-line2_removed\n"
        "-line3_removed\n"
        " line4\n"
    )
    parsed = parse_unified_diff(diff_text)
    lines = parsed.files[0].hunks[0].lines
    
    removed = [l for l in lines if l.kind == "removed"]
    assert len(removed) == 2
    assert removed[0].old_line_number == 6
    assert removed[0].new_line_number is None
    
    assert removed[1].old_line_number == 7
    assert removed[1].new_line_number is None
    
    last_context = lines[-1]
    assert last_context.kind == "context"
    assert last_context.old_line_number == 8
    assert last_context.new_line_number == 6


def test_context_lines_advance_both_line_numbers():
    diff_text = (
        "--- a/index.js\n"
        "+++ b/index.js\n"
        "@@ -100,3 +200,3 @@\n"
        " c1\n"
        " c2\n"
        " c3\n"
    )
    parsed = parse_unified_diff(diff_text)
    lines = parsed.files[0].hunks[0].lines
    assert len(lines) == 3
    assert lines[0].old_line_number == 100
    assert lines[0].new_line_number == 200
    assert lines[1].old_line_number == 101
    assert lines[1].new_line_number == 201
    assert lines[2].old_line_number == 102
    assert lines[2].new_line_number == 202


def test_multiple_hunks_reset_counters_correctly():
    diff_text = (
        "--- a/src/math.py\n"
        "+++ b/src/math.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def add(a, b):\n"
        "+    # added docstring\n"
        "     return a + b\n"
        "@@ -50,2 +51,3 @@\n"
        " def sub(a, b):\n"
        "+    # added docstring 2\n"
        "     return a - b\n"
    )
    parsed = parse_unified_diff(diff_text)
    hunks = parsed.files[0].hunks
    assert len(hunks) == 2
    
    added_hunk1 = [l for l in hunks[0].lines if l.kind == "added"][0]
    assert added_hunk1.new_line_number == 2
    
    added_hunk2 = [l for l in hunks[1].lines if l.kind == "added"][0]
    assert added_hunk2.new_line_number == 52


def test_multiple_files_isolate_paths_and_counters():
    diff_text = (
        "--- a/file1.txt\n"
        "+++ b/file1.txt\n"
        "@@ -1,1 +1,2 @@\n"
        " f1 line1\n"
        "+f1 added\n"
        "--- a/file2.txt\n"
        "+++ b/file2.txt\n"
        "@@ -10,1 +10,2 @@\n"
        " f2 line1\n"
        "+f2 added\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files) == 2
    
    assert parsed.files[0].effective_path == "file1.txt"
    added1 = [l for l in parsed.files[0].hunks[0].lines if l.kind == "added"][0]
    assert added1.new_line_number == 2
    
    assert parsed.files[1].effective_path == "file2.txt"
    added2 = [l for l in parsed.files[1].hunks[0].lines if l.kind == "added"][0]
    assert added2.new_line_number == 11


def test_new_file_from_dev_null():
    diff_text = (
        "--- /dev/null\n"
        "+++ b/src/new_module.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+# New module\n"
        "+print('hello')\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files) == 1
    f = parsed.files[0]
    assert f.old_path == "/dev/null"
    assert f.new_path == "b/src/new_module.py"
    assert f.effective_path == "src/new_module.py"
    added = [l for l in f.hunks[0].lines if l.kind == "added"]
    assert len(added) == 2
    assert added[0].new_line_number == 1
    assert added[1].new_line_number == 2


def test_deleted_file_to_dev_null():
    diff_text = (
        "--- a/src/old_module.py\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-# Old module\n"
        "-print('bye')\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files) == 1
    f = parsed.files[0]
    assert f.old_path == "a/src/old_module.py"
    assert f.new_path == "/dev/null"
    assert f.effective_path == "src/old_module.py"
    removed = [l for l in f.hunks[0].lines if l.kind == "removed"]
    assert len(removed) == 2


def test_plus_plus_plus_header_excluded_from_added_lines():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,1 +1,2 @@\n"
        " line1\n"
        "+line2\n"
    )
    parsed = parse_unified_diff(diff_text)
    lines = parsed.files[0].hunks[0].lines
    for line in lines:
        assert not line.content.startswith("+++ ")


def test_no_newline_at_eof_metadata_line():
    diff_text = (
        "--- a/file.txt\n"
        "+++ b/file.txt\n"
        "@@ -1,1 +1,1 @@\n"
        "-line1\n"
        "\\ No newline at end of file\n"
        "+line1_mod\n"
        "\\ No newline at end of file\n"
    )
    parsed = parse_unified_diff(diff_text)
    lines = parsed.files[0].hunks[0].lines
    metadata_lines = [l for l in lines if l.kind == "metadata"]
    assert len(metadata_lines) == 2
    assert metadata_lines[0].old_line_number is None
    assert metadata_lines[0].new_line_number is None


def test_reject_empty_diff():
    with pytest.raises(InvalidDiffError):
        parse_unified_diff("")
    with pytest.raises(InvalidDiffError):
        parse_unified_diff("   \n   ")


def test_reject_random_text():
    with pytest.raises(InvalidDiffError):
        parse_unified_diff("Hello world! This is just random text.")


def test_reject_missing_minus_minus_minus_header():
    diff_text = (
        "+++ b/file.py\n"
        "@@ -1,1 +1,2 @@\n"
        " line1\n"
        "+line2\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_reject_missing_plus_plus_plus_header():
    diff_text = (
        "--- a/file.py\n"
        "@@ -1,1 +1,2 @@\n"
        " line1\n"
        "+line2\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_reject_invalid_hunk_header():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ invalid hunk header @@\n"
        "+line\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_paths_with_spaces_and_timestamps():
    diff_text = (
        "--- a/path with spaces/file.py\t2026-01-01 00:00:00.000000000 +0000\n"
        "+++ b/path with spaces/file.py\t2026-01-01 00:00:00.000000000 +0000\n"
        "@@ -1,1 +1,2 @@\n"
        " print('a')\n"
        "+print('b')\n"
    )
    parsed = parse_unified_diff(diff_text)
    f = parsed.files[0]
    assert f.effective_path == "path with spaces/file.py"


def test_verbatim_added_line_content():
    diff_text = (
        "--- a/test.py\n"
        "+++ b/test.py\n"
        "@@ -1,1 +1,2 @@\n"
        " x = 1\n"
        "+  const secret = '1234567890abcdef';  \n"
    )
    parsed = parse_unified_diff(diff_text)
    added = [l for l in parsed.files[0].hunks[0].lines if l.kind == "added"][0]
    assert added.content == "  const secret = '1234567890abcdef';  "
    assert added.raw_line == "+  const secret = '1234567890abcdef';  "


def test_hunk_header_followed_by_eof_rejected():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,1 +1,1 @@\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_hunk_header_followed_by_another_file_header_rejected():
    diff_text = (
        "--- a/file1.py\n"
        "+++ b/file1.py\n"
        "@@ -1,1 +1,1 @@\n"
        "--- a/file2.py\n"
        "+++ b/file2.py\n"
        "@@ -1,1 +1,1 @@\n"
        " line1\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_metadata_only_hunk_rejected():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,1 +1,1 @@\n"
        "\\ No newline at end of file\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_truncated_old_side_count_rejected():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,3 +1,1 @@\n"
        "-line1\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_truncated_new_side_count_rejected():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,1 +1,3 @@\n"
        "+line1\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_extra_old_side_lines_rejected():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-line1\n"
        "-line2\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_extra_new_side_lines_rejected():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,1 +1,1 @@\n"
        "+line1\n"
        "+line2\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_correct_explicit_counts_accepted():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -10,3 +20,4 @@\n"
        " ctx1\n"
        "-old1\n"
        "-old2\n"
        "+new1\n"
        "+new2\n"
        "+new3\n"
    )
    parsed = parse_unified_diff(diff_text)
    hunk = parsed.files[0].hunks[0]
    assert hunk.old_count == 3
    assert hunk.new_count == 4


def test_omitted_counts_imply_1_and_validated():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1 +1 @@\n"
        "-old1\n"
        "+new1\n"
    )
    parsed = parse_unified_diff(diff_text)
    hunk = parsed.files[0].hunks[0]
    assert hunk.old_count == 1
    assert hunk.new_count == 1


def test_valid_new_file_zero_count_range_accepted():
    diff_text = (
        "--- /dev/null\n"
        "+++ b/new.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+line1\n"
        "+line2\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files[0].hunks[0].lines) == 2


def test_valid_deleted_file_zero_count_range_accepted():
    diff_text = (
        "--- a/old.py\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-line1\n"
        "-line2\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files[0].hunks[0].lines) == 2


def test_multiple_valid_hunks_accepted():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,1 +1,2 @@\n"
        " line1\n"
        "+line2\n"
        "@@ -10,2 +11,1 @@\n"
        " line10\n"
        "-line11\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files[0].hunks) == 2


def test_one_malformed_hunk_among_multiple_hunks_rejects_complete_diff():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,1 +1,2 @@\n"
        " line1\n"
        "+line2\n"
        "@@ -10,5 +11,1 @@\n"
        " line10\n"
        "-line11\n"
    )
    with pytest.raises(InvalidDiffError):
        parse_unified_diff(diff_text)


def test_crlf_count_validation_matches_lf():
    diff_text_crlf = (
        "--- a/file.py\r\n"
        "+++ b/file.py\r\n"
        "@@ -1,1 +1,2 @@\r\n"
        " line1\r\n"
        "+line2\r\n"
    )
    parsed = parse_unified_diff(diff_text_crlf)
    assert len(parsed.files[0].hunks[0].lines) == 2


def test_blank_added_removed_context_lines_count_correctly():
    diff_text = (
        "--- a/file.py\n"
        "+++ b/file.py\n"
        "@@ -1,2 +1,2 @@\n"
        " \n"
        "-\n"
        "+\n"
    )
    parsed = parse_unified_diff(diff_text)
    hunk = parsed.files[0].hunks[0]
    assert len(hunk.lines) == 3


def test_multi_file_diff_parsed_file_raw_text_is_file_local():
    diff_text = (
        "diff --git a/file1.py b/file1.py\n"
        "--- a/file1.py\n"
        "+++ b/file1.py\n"
        "@@ -1,1 +1,2 @@\n"
        " line1\n"
        "+line2\n"
        "diff --git a/file2.py b/file2.py\n"
        "--- a/file2.py\n"
        "+++ b/file2.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-old\n"
        "+new\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files) == 2
    f1_raw = parsed.files[0].raw_text
    f2_raw = parsed.files[1].raw_text

    assert "file1.py" in f1_raw
    assert "file2.py" not in f1_raw

    assert "file2.py" in f2_raw
    assert "file1.py" not in f2_raw


def test_parser_preserves_complete_lf_diff_exactly():
    diff_text = (
        "--- a/file1.py\n"
        "+++ b/file1.py\n"
        "@@ -1,1 +1,2 @@\n"
        " line1\n"
        "+line2\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files) == 1
    assert parsed.files[0].raw_text == diff_text


def test_parser_preserves_complete_crlf_diff_exactly():
    diff_text = (
        "--- a/file1.py\r\n"
        "+++ b/file1.py\r\n"
        "@@ -1,1 +1,2 @@\r\n"
        " line1\r\n"
        "+line2\r\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files) == 1
    assert parsed.files[0].raw_text == diff_text


def test_parser_preserves_mixed_lf_and_crlf_line_endings_exactly():
    diff_text = (
        "--- a/file1.py\r\n"
        "+++ b/file1.py\n"
        "@@ -1,1 +1,2 @@\r\n"
        " line1\n"
        "+line2\r\n"
    )
    parsed = parse_unified_diff(diff_text)
    assert len(parsed.files) == 1
    assert parsed.files[0].raw_text == diff_text


def test_parser_preserves_final_trailing_newline():
    diff_text = "--- a/f.py\n+++ b/f.py\n@@ -0,0 +1,1 @@\n+line\n"
    parsed = parse_unified_diff(diff_text)
    assert parsed.files[0].raw_text.endswith("\n")
    assert parsed.files[0].raw_text == diff_text


def test_parser_preserves_absence_of_final_trailing_newline():
    diff_text = "--- a/f.py\n+++ b/f.py\n@@ -0,0 +1,1 @@\n+line"
    parsed = parse_unified_diff(diff_text)
    assert not parsed.files[0].raw_text.endswith("\n")
    assert parsed.files[0].raw_text == diff_text


def test_multi_file_partition_property():
    d1 = "diff --git a/f1.py b/f1.py\r\n--- a/f1.py\r\n+++ b/f1.py\r\n@@ -0,0 +1,1 @@\r\n+line1\r\n"
    d2 = "diff --git a/f2.py b/f2.py\n--- a/f2.py\n+++ b/f2.py\n@@ -0,0 +1,1 @@\n+line2\n"
    full_diff = d1 + d2
    parsed = parse_unified_diff(full_diff)
    assert len(parsed.files) == 2
    reconstructed = "".join(f.raw_text for f in parsed.files)
    assert reconstructed == full_diff


def test_git_preambles_attributed_exactly_once():
    d1 = "diff --git a/f1.py b/f1.py\nindex 123..456 100644\n--- a/f1.py\n+++ b/f1.py\n@@ -0,0 +1,1 @@\n+a\n"
    d2 = "diff --git a/f2.py b/f2.py\nindex 789..abc 100644\n--- a/f2.py\n+++ b/f2.py\n@@ -0,0 +1,1 @@\n+b\n"
    full_diff = d1 + d2
    parsed = parse_unified_diff(full_diff)
    assert parsed.files[0].raw_text == d1
    assert parsed.files[1].raw_text == d2


def test_parsed_line_raw_line_free_of_terminators():
    diff_crlf = "--- a/f.py\r\n+++ b/f.py\r\n@@ -0,0 +1,1 @@\r\n+const x = 1;\r\n"
    parsed = parse_unified_diff(diff_crlf)
    line = parsed.files[0].hunks[0].lines[0]
    assert line.raw_line == "+const x = 1;"
    assert not line.raw_line.endswith("\r")
    assert not line.raw_line.endswith("\n")
    assert line.content == "const x = 1;"
