import pytest
from app.providers.base import BaseProvider
from app.providers.mock import MockProvider
from app.providers.models import Finding
from app.services.diff_parser import ParsedDiff, parse_unified_diff
from app.services.finding_finalizer import DEFAULT_MAX_FINDINGS, finalize_findings


def _make_finding(
    rule_id: str = "MOCK-001",
    path: str = "src/index.js",
    line: int = 1,
    severity: str = "critical",
    category: str = "security",
    title: str = "eval usage",
    evidence: str = "eval('code')",
) -> Finding:
    return Finding(
        id=f"{rule_id}:{path}:{line}",
        ruleId=rule_id,
        path=path,
        line=line,
        severity=severity,  # type: ignore
        category=category,  # type: ignore
        title=title,
        evidence=evidence,
    )


def test_1_empty_input_returns_empty_list():
    result = finalize_findings([])
    assert result == []
    assert isinstance(result, list)


def test_2_single_finding_preserved_exactly():
    f = _make_finding()
    input_list = [f]
    result = finalize_findings(input_list)
    assert len(result) == 1
    assert result is not input_list
    assert result[0] == f


def test_3_findings_sort_by_path_lexicographically():
    f1 = _make_finding(path="z.py")
    f2 = _make_finding(path="a.py")
    f3 = _make_finding(path="m.py")
    result = finalize_findings([f1, f2, f3])
    paths = [f.path for f in result]
    assert paths == ["a.py", "m.py", "z.py"]


def test_4_path_ordering_case_sensitive():
    f1 = _make_finding(path="app.py")
    f2 = _make_finding(path="App.py")
    result = finalize_findings([f1, f2])
    # In ASCII / Unicode code point ordering, 'A' (65) < 'a' (97)
    paths = [f.path for f in result]
    assert paths == ["App.py", "app.py"]


def test_5_same_path_sorts_by_numeric_line_ascending():
    f1 = _make_finding(path="f.py", line=50)
    f2 = _make_finding(path="f.py", line=3)
    f3 = _make_finding(path="f.py", line=12)
    result = finalize_findings([f1, f2, f3])
    lines = [f.line for f in result]
    assert lines == [3, 12, 50]


def test_6_line_2_sorts_before_line_10():
    f10 = _make_finding(path="file.py", line=10)
    f2 = _make_finding(path="file.py", line=2)
    result = finalize_findings([f10, f2])
    lines = [f.line for f in result]
    assert lines == [2, 10]
    assert lines != [10, 2]


def test_7_same_path_and_line_sorts_by_rule_id_lexicographically():
    f1 = _make_finding(rule_id="MOCK-008", path="f.py", line=1)
    f2 = _make_finding(rule_id="MOCK-001", path="f.py", line=1)
    f3 = _make_finding(rule_id="MOCK-004", path="f.py", line=1)
    result = finalize_findings([f1, f2, f3])
    rule_ids = [f.ruleId for f in result]
    assert rule_ids == ["MOCK-001", "MOCK-004", "MOCK-008"]


def test_8_input_discovery_order_does_not_control_final_order():
    f_last = _make_finding(path="a.py", line=1, rule_id="MOCK-001")
    f_mid = _make_finding(path="b.py", line=5, rule_id="MOCK-002")
    f_first = _make_finding(path="c.py", line=10, rule_id="MOCK-003")

    result1 = finalize_findings([f_first, f_mid, f_last])
    result2 = finalize_findings([f_last, f_first, f_mid])

    assert [f.id for f in result1] == ["MOCK-001:a.py:1", "MOCK-002:b.py:5", "MOCK-003:c.py:10"]
    assert [f.id for f in result1] == [f.id for f in result2]


def test_9_duplicate_identical_ids_collapse_to_one():
    f1 = _make_finding(rule_id="MOCK-001", path="app.py", line=5)
    f2 = _make_finding(rule_id="MOCK-001", path="app.py", line=5)
    result = finalize_findings([f1, f2])
    assert len(result) == 1
    assert result[0].id == "MOCK-001:app.py:5"


def test_10_duplicate_ids_removed_before_max_findings_truncation():
    f1_a = _make_finding(rule_id="MOCK-001", path="app.py", line=1)
    f1_b = _make_finding(rule_id="MOCK-001", path="app.py", line=1)
    f2 = _make_finding(rule_id="MOCK-002", path="app.py", line=2)

    # 3 items input (with 1 duplicate). max_findings=2 should yield both unique items, not truncate f2
    result = finalize_findings([f1_a, f1_b, f2], max_findings=2)
    assert len(result) == 2
    assert [f.id for f in result] == ["MOCK-001:app.py:1", "MOCK-002:app.py:2"]


def test_11_conflicting_duplicate_ids_preserve_first_encountered():
    f_first = _make_finding(rule_id="MOCK-001", path="app.py", line=1, title="First Title")
    f_second = _make_finding(rule_id="MOCK-001", path="app.py", line=1, title="Second Title Conflict")

    result = finalize_findings([f_first, f_second])
    assert len(result) == 1
    assert result[0].title == "First Title"


def test_12_max_findings_defaults_to_100():
    findings = [_make_finding(line=i) for i in range(1, 150)]
    result = finalize_findings(findings)
    assert len(result) == DEFAULT_MAX_FINDINGS
    assert len(result) == 100


def test_13_max_findings_smaller_than_result_count_truncates_after_sorting():
    f1 = _make_finding(path="c.py", line=1)
    f2 = _make_finding(path="a.py", line=1)
    f3 = _make_finding(path="b.py", line=1)

    result = finalize_findings([f1, f2, f3], max_findings=2)
    assert len(result) == 2
    assert [f.path for f in result] == ["a.py", "b.py"]


def test_14_max_findings_equal_to_result_count_returns_all():
    f1 = _make_finding(path="a.py")
    f2 = _make_finding(path="b.py")
    result = finalize_findings([f1, f2], max_findings=2)
    assert len(result) == 2


def test_15_max_findings_larger_than_result_count_returns_all():
    f1 = _make_finding(path="a.py")
    f2 = _make_finding(path="b.py")
    result = finalize_findings([f1, f2], max_findings=50)
    assert len(result) == 2


def test_16_max_findings_zero_returns_empty_list():
    f1 = _make_finding(path="a.py")
    f2 = _make_finding(path="b.py")
    result = finalize_findings([f1, f2], max_findings=0)
    assert result == []


def test_17_negative_max_findings_rejected():
    f = _make_finding()
    with pytest.raises(ValueError, match="non-negative"):
        finalize_findings([f], max_findings=-1)


def test_18_bool_max_findings_rejected():
    f = _make_finding()
    with pytest.raises(TypeError, match="cannot be a boolean"):
        finalize_findings([f], max_findings=True)  # type: ignore

    with pytest.raises(TypeError, match="cannot be a boolean"):
        finalize_findings([f], max_findings=False)  # type: ignore


def test_19_non_integer_max_findings_rejected():
    f = _make_finding()
    with pytest.raises(TypeError, match="must be an integer"):
        finalize_findings([f], max_findings="100")  # type: ignore

    with pytest.raises(TypeError, match="must be an integer"):
        finalize_findings([f], max_findings=100.5)  # type: ignore

    with pytest.raises(TypeError, match="must be an integer"):
        finalize_findings([f], max_findings=None)  # type: ignore


def test_20_input_list_and_finding_objects_not_mutated():
    f1 = _make_finding(path="b.py", line=2)
    f2 = _make_finding(path="a.py", line=1)
    original_list = [f1, f2]
    original_f1_path = f1.path

    result = finalize_findings(original_list)

    # Input list order unchanged
    assert original_list[0] is f1
    assert original_list[1] is f2
    assert f1.path == original_f1_path

    # Output list is a new list instance
    assert result is not original_list
    assert result[0] is f2
    assert result[1] is f1


def test_21_repeated_calls_produce_identical_fields_and_order():
    findings = [
        _make_finding(path="z.py", line=10),
        _make_finding(path="a.py", line=1),
        _make_finding(path="a.py", line=1),  # duplicate
        _make_finding(path="a.py", line=2),
    ]

    res1 = finalize_findings(findings, max_findings=2)
    res2 = finalize_findings(findings, max_findings=2)

    assert res1 == res2
    assert [f.id for f in res1] == [f.id for f in res2]


def test_22_findings_from_multiple_files_and_hunks_finalize_correctly():
    diff_text = (
        "--- a/src/z.js\n"
        "+++ b/src/z.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+console.log('z');\n"
        "--- a/src/a.js\n"
        "+++ b/src/a.js\n"
        "@@ -10,0 +10,1 @@\n"
        "+// TODO: fix hunk 1\n"
        "@@ -20,0 +20,1 @@\n"
        "+eval('code');\n"
    )
    parsed = parse_unified_diff(diff_text)
    provider = MockProvider()
    raw_findings = provider.analyze(parsed)

    finalized = finalize_findings(raw_findings, max_findings=10)
    assert len(finalized) == 3
    assert finalized[0].path == "src/a.js"
    assert finalized[0].line == 10
    assert finalized[0].ruleId == "MOCK-008"

    assert finalized[1].path == "src/a.js"
    assert finalized[1].line == 20
    assert finalized[1].ruleId == "MOCK-001"

    assert finalized[2].path == "src/z.js"
    assert finalized[2].line == 1
    assert finalized[2].ruleId == "MOCK-007"


def test_23_mock_004_and_other_rules_on_same_line_remain_separate():
    diff_text = (
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+catch (e) {} // TODO: fix this\n"
    )
    parsed = parse_unified_diff(diff_text)
    provider = MockProvider()
    raw_findings = provider.analyze(parsed)

    finalized = finalize_findings(raw_findings)
    assert len(finalized) == 2
    # Sorted by ruleId: MOCK-004 before MOCK-008
    assert finalized[0].ruleId == "MOCK-004"
    assert finalized[0].id == "MOCK-004:app.js:1"
    assert finalized[1].ruleId == "MOCK-008"
    assert finalized[1].id == "MOCK-008:app.js:1"


def test_24_late_provider_finding_moves_to_front_after_sorting_before_truncation():
    # Discovery order: b.py line 10, c.py line 5, a.py line 1
    f_b = _make_finding(path="b.py", line=10)
    f_c = _make_finding(path="c.py", line=5)
    f_a = _make_finding(path="a.py", line=1)  # Late in discovery order

    # max_findings=1 must return f_a ("a.py:1") because sorting happens BEFORE truncation
    result = finalize_findings([f_b, f_c, f_a], max_findings=1)
    assert len(result) == 1
    assert result[0].path == "a.py"
    assert result[0].line == 1


class SpyProvider(BaseProvider):
    def __init__(self, inner_provider: BaseProvider):
        self.inner_provider = inner_provider
        self.scanned_files_count = 0
        self.scanned_lines_count = 0

    def analyze(self, diff: ParsedDiff) -> list[Finding]:
        self.scanned_files_count = len(diff.files)
        for f in diff.files:
            for hunk in f.hunks:
                self.scanned_lines_count += len(hunk.lines)
        return self.inner_provider.analyze(diff)


def test_25_spy_provider_proves_full_provider_scan_completes_before_truncation():
    diff_text = (
        "--- a/file1.js\n"
        "+++ b/file1.js\n"
        "@@ -1,0 +1,2 @@\n"
        "+console.log('1');\n"
        "+console.log('2');\n"
        "--- a/file2.js\n"
        "+++ b/file2.js\n"
        "@@ -1,0 +1,2 @@\n"
        "+eval('x');\n"
        "+// TODO: check\n"
    )
    parsed = parse_unified_diff(diff_text)
    mock = MockProvider()
    spy = SpyProvider(mock)

    # Complete provider scan happens first
    raw_findings = spy.analyze(parsed)
    assert spy.scanned_files_count == 2
    assert spy.scanned_lines_count == 4
    assert len(raw_findings) == 4

    # max_findings=1 truncates ONLY at the finalization layer
    finalized = finalize_findings(raw_findings, max_findings=1)
    assert len(finalized) == 1

    # Provider scanning stats remain completely untouched by max_findings
    assert spy.scanned_files_count == 2
    assert spy.scanned_lines_count == 4
