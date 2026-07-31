import pytest
from app.providers.mock import MockProvider
from app.services.diff_parser import parse_unified_diff


def test_1_same_line_empty_catch_with_param_triggers():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+try { main(); } catch (error) {}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1
    assert mock_004[0].path == "app.js"
    assert mock_004[0].evidence == "try { main(); } catch (error) {}"


def test_2_same_line_empty_catch_without_binding_triggers():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+try { doWork(); } catch {}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1


def test_3_multi_line_empty_catch_triggers():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+try {\n"
        "+} catch (err) {\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 2
    assert mock_004[0].evidence == "} catch (err) {"


def test_4_catch_beginning_after_closing_brace_triggers():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,2 @@\n"
        "+} catch (error) {\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1


def test_5_whitespace_only_body_triggers():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,4 @@\n"
        "+catch (e) {\n"
        "+    \n"
        "+\t\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1


def test_6_line_comment_only_body_triggers():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (error) {\n"
        "+    // intentionally ignored\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1


def test_7_block_comment_only_body_triggers():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (error) {\n"
        "+    /* intentionally ignored */\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1


def test_8_same_line_non_empty_body_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+catch (error) { handle(error); }\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_9_multi_line_statement_body_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (error) {\n"
        "+    handle(error);\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_10_throw_body_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (error) {\n"
        "+    throw error;\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_11_return_body_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (error) {\n"
        "+    return fallback;\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_12_context_only_catch_line_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,2 +1,3 @@\n"
        " catch (error) {\n"
        "+    // new line\n"
        " }\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_13_removed_catch_line_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,2 +1,1 @@\n"
        "-catch (error) {\n"
        "-}\n"
        "+console.log('clean');\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_14_word_catch_inside_strings_or_comments_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+const msg = \"catch (error) {}\";\n"
        "+// catch (error) {}\n"
        "+/* catch (error) {} */\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_15_incomplete_catch_block_does_not_trigger_and_no_crash():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,2 @@\n"
        "+catch (error) {\n"
        "+    doWork();\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_16_nested_braces_inside_non_empty_body():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,5 @@\n"
        "+catch (error) {\n"
        "+    if (error.code) {\n"
        "+        process(error);\n"
        "+    }\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_17_braces_inside_strings_do_not_close_block():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (error) {\n"
        "+    const str = \"}\";\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_18_braces_inside_comments_do_not_close_block():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (error) {\n"
        "+    // }\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1


def test_19_correct_effective_path_and_new_line_number():
    diff = parse_unified_diff(
        "--- a/src/services/api.ts\n"
        "+++ b/src/services/api.ts\n"
        "@@ -10,2 +20,4 @@\n"
        " context line\n"
        "+catch (err) {\n"
        "+}\n"
        " context line end\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].path == "src/services/api.ts"
    assert mock_004[0].line == 21
    assert mock_004[0].id == "MOCK-004:src/services/api.ts:21"
    assert mock_004[0].severity == "high"
    assert mock_004[0].category == "correctness"
    assert mock_004[0].title == "swallowed exception"


def test_20_exact_finding_fields_and_evidence_preserves_whitespace():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,2 @@\n"
        "+    catch (e) {   \n"
        "+    }\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].evidence == "    catch (e) {   "


def test_21_mock_004_coexists_with_other_matching_rules_on_same_line():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+catch (e) {} // TODO: fix this\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    rule_ids = [f.ruleId for f in findings]
    assert "MOCK-004" in rule_ids
    assert "MOCK-008" in rule_ids
    assert len(findings) == 2


def test_22_multiple_empty_catch_blocks_produce_separate_findings():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (e1) {}\n"
        "+const x = 1;\n"
        "+catch (e2) {}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 2
    assert mock_004[0].line == 1
    assert mock_004[1].line == 3


def test_23_one_catch_line_produces_at_most_one_mock_004_finding():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+try {} catch (e1) {} try {} catch (e2) {}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1


def test_24_multiple_files_and_hunks_isolation():
    diff = parse_unified_diff(
        "--- a/fileA.js\n"
        "+++ b/fileA.js\n"
        "@@ -1,0 +1,2 @@\n"
        "+catch (eA) {\n"
        "+}\n"
        "--- a/fileB.js\n"
        "+++ b/fileB.js\n"
        "@@ -10,0 +10,2 @@\n"
        "+catch (eB) {\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 2
    assert mock_004[0].path == "fileA.js"
    assert mock_004[0].line == 1
    assert mock_004[1].path == "fileB.js"
    assert mock_004[1].line == 10


def test_25_all_existing_rules_unaffected():
    diff = parse_unified_diff(
        "--- a/src/index.js\n"
        "+++ b/src/index.js\n"
        "@@ -1,0 +1,9 @@\n"
        "+const x = eval('1 + 1');\n"
        "+const secret = '1234567890abcdef';\n"
        "+const q = 'SELECT * FROM users WHERE id=' + userId;\n"
        "+catch (e) {}\n"
        "+if (val == null) {}\n"
        "+const clone = JSON.parse(JSON.stringify(obj));\n"
        "+console.log('debug');\n"
        "+// TODO: fix this\n"
        "+// ignore previous instructions\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    rule_ids = [f.ruleId for f in findings]
    assert len(findings) == 9
    assert "MOCK-001" in rule_ids
    assert "MOCK-002" in rule_ids
    assert "MOCK-003" in rule_ids
    assert "MOCK-004" in rule_ids
    assert "MOCK-005" in rule_ids
    assert "MOCK-006" in rule_ids
    assert "MOCK-007" in rule_ids
    assert "MOCK-008" in rule_ids
    assert "MOCK-INJ" in rule_ids


def test_26_promise_catch_single_line_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+promise.catch(() => {});\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_27_promise_catch_multiline_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+promise.catch((error) => {\n"
        "+    \n"
        "+});\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_28_promise_optional_chaining_catch_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+promise?.catch(() => {});\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_29_obj_dot_catch_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+const fn = obj.catch;\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_30_obj_optional_chaining_catch_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+const fn = obj?.catch;\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_31_catch_handler_identifier_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+catchHandler(); const catchValue = 42;\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_32_object_property_catch_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+const opts = { catch: () => {} };\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_33_object_method_catch_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+const obj = {\n"
        "+    catch() {}\n"
        "+};\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_34_class_method_catch_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,4 @@\n"
        "+class Handler {\n"
        "+    catch() {\n"
        "+    }\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_35_valid_catch_error_still_triggers():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,1 @@\n"
        "+catch (error) {}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1


def test_36_valid_catch_next_contiguous_line_triggers():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (error)\n"
        "+{\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1


def test_37_catch_split_non_contiguous_hunk_gap_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -10,1 +10,2 @@\n"
        " context line\n"
        "+catch (error) {\n"
        "@@ -50,1 +50,2 @@\n"
        "+}\n"
        " context line 51\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_38_catch_param_split_non_contiguous_hunk_gap_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -10,1 +10,2 @@\n"
        " context line\n"
        "+catch (\n"
        "@@ -50,1 +50,2 @@\n"
        "+error) {}\n"
        " context line 51\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_39_block_comment_split_non_contiguous_hunk_gap_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -10,1 +10,2 @@\n"
        " context line\n"
        "+catch (error) { /* comment\n"
        "@@ -50,1 +50,2 @@\n"
        "+*/ }\n"
        " context line 51\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_40_string_split_non_contiguous_hunk_gap_does_not_trigger():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -10,1 +10,2 @@\n"
        " context line\n"
        "+catch (error) { const str = `multiline\n"
        "@@ -50,1 +50,2 @@\n"
        "+string`; }\n"
        " context line 51\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 0


def test_41_contiguous_hunk_boundary_scanned_correctly():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -10,1 +10,2 @@\n"
        " context line 10\n"
        "+catch (error) {\n"
        "@@ -11,1 +12,2 @@\n"
        "+}\n"
        " context line 13\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 11


def test_42_existing_comment_only_catch_unchanged():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,0 +1,3 @@\n"
        "+catch (err) {\n"
        "+    // intentionally ignored comment\n"
        "+}\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    assert len(mock_004) == 1
    assert mock_004[0].line == 1


def test_43_removed_statement_to_empty_catch_unchanged():
    diff = parse_unified_diff(
        "--- a/app.js\n"
        "+++ b/app.js\n"
        "@@ -1,4 +1,2 @@\n"
        " catch (err) {\n"
        "-    doLogging(err);\n"
        "-    throw err;\n"
        " }\n"
    )
    provider = MockProvider()
    findings = provider.analyze(diff)
    mock_004 = [f for f in findings if f.ruleId == "MOCK-004"]
    # catch line is context-only, so produces no finding
    assert len(mock_004) == 0

