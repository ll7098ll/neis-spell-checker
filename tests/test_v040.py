"""End-to-end checks for configurable spelling, private cues and filtered reports."""
from dataclasses import replace

import pytest
from openpyxl import Workbook, load_workbook

from saenggibu_checker import cli, pipeline
from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues
from saenggibu_checker.models import (
    CellRecord, CheckOptions, IssueAction, IssueKind, LocalRuleIssue, ScanResult, SpacingPolicy, SpellIssue,
)
from saenggibu_checker.private_checks import private_findings
from saenggibu_checker.reporter import export_combined_report, export_review_report
from saenggibu_checker.review_panel import overlapping_findings
from saenggibu_checker.rule_settings_ui import parse_corrections, rule_rows
from saenggibu_checker.security import sha256_file
from saenggibu_checker.settings import AppSettings
from saenggibu_checker.whitelist import WhitelistMatcher


def candidates(text, existing=None, **kwargs):
    cell = CellRecord("합성", text, column_role="행동특성 및 종합의견")
    return detect_local_korean_grammar_issues([cell], existing or [], 0, **kwargs)


@pytest.mark.parametrize("word,fixed", [
    ("꼭지점을", "꼭짓점을"), ("설겆이와", "설거지와"), ("등교길에", "등굣길에"),
    ("배드민튼을", "배드민턴을"), ("컨텐츠를", "콘텐츠를"), ("되요", "돼요"),
    ("준비됬음", "준비됐음"), ("깨닳음", "깨달음"), ("안되요", "안 돼요"),
])
def test_inflection(word, fixed):
    items = candidates(f"여기 {word}.")
    assert [(i.original_word, i.selected_replacement, i.selected) for i in items] == [(word, fixed, True)]


def test_school_pairs_boundaries_priority_and_whitelist():
    pairs = parse_corrections("학습일찌 = 학습일지\n컨텐츠 -> 자료\nA+B → 덧셈")
    items = candidates("학습일찌를 씀. 컨텐츠로 발표함. A+B. 지역활동. 학습일찌개.", school_corrections=pairs)
    assert [(i.rule_id, i.selected_replacement) for i in items] == [
        ("typo-user", "학습일지를"), ("typo-user", "자료로"), ("typo-user", "덧셈"),
    ]
    assert not candidates("학습일찌. 컨텐츠를.", school_corrections=pairs,
                          whitelist=WhitelistMatcher(student_names=["학습일찌"], custom_words=["컨텐츠"]))
    assert not candidates("학습일찌. 되요. 역활.", school_corrections=pairs, disabled_rules=["typo", "typo-user"])
    with pytest.raises(ValueError):
        parse_corrections("A=B\nA=C")


def test_uncertain_spelling_visible_and_unchecked():
    items = candidates("문안함. 할수있음. 모듬. 이끔.")
    assert len(items) == 4 and all(i.kind == IssueKind.REVIEW_SPELLING and not i.selected for i in items)
    assert items[1].selected_replacement == "할 수 있음"
    assert not candidates("지역활동. 역할을 맡아 발표함. 할수록 수학에 흥미를 느낌. 최댓값과 꼭짓점을 찾음.")


def spell(**fields):
    s = SpellIssue(1, "되요", [], "", "권고", "", "", kind=IssueKind.STYLE_ADVISORY,
                   selected=False, staged_para_idx=0, char_start=0, char_end=2, issue_id="S1",
                   student_key="1/2/3", field_key="a", section_name="section0", para_uid=2)
    return replace(s, **fields)


def test_same_hancom_span_is_promoted_once():
    earlier = spell()
    assert not candidates("되요.", [earlier])
    assert earlier.kind == IssueKind.TYPO and earlier.selected_replacement == "돼요"
    for item in (spell(action=IssueAction.WHITELIST_SKIPPED), spell(char_end=3), spell(original_word="다름")):
        assert not candidates("되요.", [item])
        assert item.kind == IssueKind.STYLE_ADVISORY
    other = spell()
    assert not candidates("되요.", [other], disabled_rules=["typo"])
    assert other.kind == IssueKind.STYLE_ADVISORY


def test_profile_round_trip_and_legacy_defaults():
    cfg = AppSettings.from_dict({"version": 4, "check_attendance": True})
    assert cfg.check_attendance and not cfg.check_private_records and not cfg.check_paste_traces
    assert not cfg.school_corrections and not cfg.min_school_days
    cfg.school_corrections = {"오타": "수정"}
    cfg.disabled_rules = ["dup-self", "fm-space2"]
    cfg.allowed_organizations = ["우리박물관"]
    cfg.min_school_days = 190
    cfg.check_private_records = True
    assert AppSettings.from_dict(cfg.to_dict()).review_options() == cfg.review_options()
    assert {"typo-user", "att-days", "sv-stay", "ban-ai", "ban-lang"} <= rule_rows().keys()
    invalid = AppSettings.from_dict({"min_school_days": 370, "check_private_records": "false"})
    assert not invalid.min_school_days and not invalid.check_private_records


def test_private_records_guard_and_date():
    note = CellRecord("위치", "당뇨 치료", student_key="1/1/1", field_key="n", grade="1",
                      column_role="출결상황 특기사항")
    action = replace(note, text="학교폭력 조치사항 집행정지", field_key="b", column_role="행동특성 및 종합의견")
    opts = CheckOptions(school_level="elementary")
    assert not private_findings([note, action], opts)
    opts.check_private_records = True
    items = private_findings([note, note, action], opts)
    assert {i.rule_id for i in items} == {"att-disease", "sv-place", "sv-stay"} and len(items) == 3
    assert all(i.review_only and not i.selected and not i.matched_text and not i.context for i in items)
    assert not private_findings([replace(note, field_state="uncertain")], opts)
    assert not private_findings([note], replace(opts, school_level="high"))
    assert not private_findings([action], replace(opts, school_year=2025))
    date = replace(action, grade="5", text="학교폭력 조치사항(2026.02.30.)")
    assert private_findings([date], opts)[0].rule_id == "sv-date"
    assert not private_findings([replace(date, text="학교폭력 조치사항(2026.02.28.)")], opts)


def make_scan(path):
    path.write_bytes(b"sample")
    return ScanResult(path, path, sha256_file(path), "local", SpacingPolicy.SCHOOL_RELAXED)


def test_reports_separate_states_filter_and_protect_sensitive_fields(tmp_path):
    one, two = make_scan(tmp_path / "a.hwpx"), make_scan(tmp_path / "b.hwpx")
    one.records = [CellRecord("위치", "당뇨 병력", field_key="a")]
    first = spell(reviewed=True, selected=False, help_text="같은필드원문")
    item = LocalRuleIssue("표기", "위치", "=1+2", "문맥", "내용", rule_id="test", student_key="1/2/3",
                          selected=True, field_key="b", group_id="G1")
    one.local_rule_issues = [item, replace(item, matched_text="제외된행", field_key="c")]
    one.spell_issues = [first]
    single = export_review_report(one, tmp_path / "single.xlsx", [first], [item], [])
    batch = [(one, [first], [item], []), (two, [], [item, item], [])]
    joined = export_combined_report(batch, single)
    assert joined != single
    for path in (joined, single):
        wb = load_workbook(path)
        data = " ".join(str(c.value) for ws in wb for row in ws for c in row)
        assert not any(t in data for t in ["당뇨", "같은필드원문", "제외된행"])
        assert "개별 확인" in data and "'=1+2" in data
        assert not any(c.data_type == "f" for ws in wb for row in ws for c in row)
        if path == joined:
            rows = list(wb["통합 검토 목록"].values)
            assert rows[1][10:12] == ("예", "아니요") and rows[2][10:12] == ("아니요", "예")
            assert rows[2][13] != rows[3][13]
            assert ("test", 2, 2, 2, 3, 0, 3) in list(wb["규칙별 통계"].values)
        else:
            assert list(wb["맞춤법 오탈자"].values)[1][11:13] == ("예", "아니요")
            assert list(wb["생기부 기재요령 점검"].values)[1][15:17] == ("아니요", "예")
        wb.close()
    two.source_path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="변경"):
        export_combined_report(batch, tmp_path / "failed.xlsx")
    assert not (tmp_path / "failed.xlsx").exists()


def test_overlap_requires_shared_source_span_and_filter():
    current = spell()
    second = spell(segment_targets=[dict(section_name="section0", para_uid=2, char_start=1, char_end=3)])
    hidden = spell()
    visible = [current, second, spell(para_uid=3), spell(char_start=2, char_end=4)]
    assert list(overlapping_findings(current, [*visible, hidden], {id(i) for i in visible})) == [second]


def test_xlsm_cli_and_options(tmp_path, monkeypatch):
    src = tmp_path / "demo.xlsm"
    book = Workbook()
    book.active.append(["1학년 1반"])
    book.active.append(["번호", "재학생성명", "행동특성 및 종합의견", "수업일수", "결석일수", "특기사항"])
    book.active.append([1, "가봄빛", "학습일찌를 씀. 컨텐츠를 만듦.", 160, 1, "당뇨 치료"])
    book.save(src)
    original = sha256_file(src)
    cfg = AppSettings.defaults()
    cfg.school_corrections = {"학습일찌": "학습일지"}
    monkeypatch.setattr(cli, "load_app_settings", lambda: cfg)
    opts = CheckOptions(school_level="elementary", **cfg.review_options())
    scan = pipeline.scan_document_pipeline(src, opts, engine=pipeline.LocalOnlyEngine())
    try:
        assert scan.read_only_reason and {i.rule_id for i in scan.spell_issues} == {"typo-user", "typo"}
        assert all(i.review_only and not i.selected for i in scan.spell_issues)
    finally:
        pipeline.cleanup_scan_temp(scan)
    assert cli.main(["check", "--local-only", "--check-attendance", "--check-private-records",
                     "--min-school-days", "190", "--year-end", "--disable-rule", "typo", str(src)]) == 0
    assert sha256_file(src) == original
    wb = load_workbook(next(tmp_path.glob("*.xlsx")))
    assert [row[13] for row in list(wb["맞춤법 오탈자"].values)[1:]] == ["typo-user"]
    assert {"att-days", "개별 확인"} <= {row[14] for row in list(wb["생기부 기재요령 점검"].values)[1:]}
    wb.close()


def test_disable_individual_spacing_checks_and_protect_names():
    from saenggibu_checker.spacing_filter import detect_extra_obvious_spacing_issues

    cell = CellRecord("합성", "함께  읽고 발표함 .", column_role="행동특성 및 종합의견")
    hits = detect_extra_obvious_spacing_issues([cell], [], 0, disabled_rules=["fm-space2"])
    assert [i.rule_id for i in hits] == ["fm-space"]
    hits = detect_extra_obvious_spacing_issues([cell], [], 0, disabled_rules=["fm-space"])
    assert [i.rule_id for i in hits] == ["fm-space2"]
    assert not candidates("가봄빛 작품.", school_corrections={"가봄빛 작품": "교정"},
                          whitelist=WhitelistMatcher(student_names=["가봄빛"]))


def test_more_foreign_activity_context():
    from saenggibu_checker.review_rules import run_comprehensive_review_rules

    cell = CellRecord("합성", "외국에서 작품을 발표함.", column_role="행동특성 및 종합의견")
    settings = dict(school_level="elementary", school_year=2026)
    issues, _ = run_comprehensive_review_rules([cell], **settings)
    assert any(i.rule_id == "ban-abroad-w" for i in issues)
    issues, _ = run_comprehensive_review_rules([replace(cell, text="외국 문화에 대해 발표함.")], **settings)
    assert not any(i.rule_id.startswith("ban-abroad") for i in issues)
