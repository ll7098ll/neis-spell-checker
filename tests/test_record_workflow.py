"""Cross-module tests on synthetic documents. Never launch Hancom here."""
from collections import Counter
import threading
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from openpyxl import load_workbook

from saenggibu_checker import pipeline as pl
from saenggibu_checker import cli, settings
from saenggibu_checker.hwpx_parser import parse_hwpx_structure
from saenggibu_checker.models import CellRecord, CheckOptions, MarkMode
from saenggibu_checker.nocom_engine import match_context_to_staged_paragraph
from saenggibu_checker.record_checks import check_structured_records
from saenggibu_checker.reporter import export_review_report
from saenggibu_checker.table_stitcher import stitch_table_records

NS = "http://www.hancom.co.kr/hwpml/2011/paragraph"


def document(tmp_path, *tables):
    path = tmp_path / "demo.hwpx"
    xml = [f'<section xmlns:hp="{NS}">']
    for table in tables:
        xml.append('<hp:p><hp:run><hp:tbl>')
        for i, row in enumerate(table):
            xml.append('<hp:tr>')
            for j, value in enumerate(row):
                xml.append(f'<hp:tc><hp:cellAddr colAddr="{j}" rowAddr="{i}"/><hp:subList>'
                           f'<hp:p><hp:run><hp:t>{escape(value)}</hp:t></hp:run></hp:p></hp:subList></hp:tc>')
            xml.append('</hp:tr>')
        xml.append('</hp:tbl></hp:run></hp:p>')
    xml.append('</section>')
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/header.xml", '<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head"><hh:refList/></hh:head>')
        archive.writestr("Contents/section0.xml", "".join(xml).encode("utf8"))
    return path


@pytest.fixture
def scan(tmp_path, monkeypatch):
    monkeypatch.setattr(pl, "load_app_settings", settings.AppSettings.defaults)
    monkeypatch.setattr(pl, "detect_hancom_user_dictionaries", lambda: {})
    src = document(tmp_path, [["1학년 1반"]], [["번호", "성명", "행동특성 및 종합의견"],
                                          ["1", "가나다", "     보고서을 준비함. 보고서을 정리함."]])
    opts = CheckOptions(school_level="elementary", output_dir=tmp_path)
    result = pl.scan_document_pipeline(src, opts, engine=pl.LocalOnlyEngine())
    try:
        yield result
    finally:
        pl.cleanup_scan_temp(result)


def test_student_key_continuations_and_conflicts(tmp_path):
    header = ["번호", "성명", "특기사항"]
    src = document(tmp_path, [["1학년 1반"]],
                   [header, ["1", "가나다", "친구들과 함"], ["", "", "께 협"], ["", "", "력함."]],
                   [["1학년 2반"]], [header, ["1", "가나다", "발표함."], ["2", "", "이전 학생 아님."]])
    records, _ = parse_hwpx_structure(src)
    doc = stitch_table_records(records)
    assert doc.stitched_cell_count == 2
    assert doc.staged_paragraphs[0].virtual_text == "친구들과 함께 협력함."
    assert [sp.primary_record.student_key for sp in doc.staged_paragraphs] == ["1/1/1", "1/2/1", "1/2/2"]
    assert doc.staged_paragraphs[-1].primary_record.field_state == "uncertain"


def test_header_is_not_a_keyword_in_first_student_or_singleton(tmp_path):
    src = document(tmp_path, [["성명", "특기사항"], ["가나다", "진로 탐색에 관심을 보임."]],
                   [["한 칸짜리 표도 글을 읽어야 함."]])
    records, _ = parse_hwpx_structure(src)
    assert len(stitch_table_records(records).staged_paragraphs) == 2


def test_different_table_shape_with_same_column_count(tmp_path):
    src = document(tmp_path, [["번호", "성명", "특기사항"], ["1", "가나다", "협력함."]],
                   [["모둠명", "구성표", "다음 주 계획."]])
    records, _ = parse_hwpx_structure(src)
    assert not any(r.student_key for r in records if r.table_index == 2)


def test_preserves_decomposed_and_leading_space_offsets(tmp_path):
    text = "     가나다와 친구. ㅂㅗ고서을 정리함."
    src = document(tmp_path, [[text]])
    doc = stitch_table_records(parse_hwpx_structure(src)[0])
    para = doc.staged_paragraphs[0]
    assert para.virtual_text == "가나다와 친구. 보고서을 정리함."
    seg = para.segments[0]
    a = para.virtual_text.index("보고서을")
    positions = seg.source_range(a, a + 4)
    assert text[slice(*positions)] == "ㅂㅗ고서을"
    assert seg.virtual_range(*positions) == (a, a + 4)


def test_context_only_is_never_a_write_target(scan):
    p = scan.staged_paragraphs
    for word in ("없는단어", "", "보고서을"):
        assert match_context_to_staged_paragraph(p, p[0].virtual_text, word, 0, 0)[1:3] == (-1, -1)
    i = p[0].virtual_text.rindex("보고서을")
    assert match_context_to_staged_paragraph(p, "보고서을 정리함.", "보고서을", 0, 0)[1:3] == (i, i + 4)


def test_session_isolation_and_atomic_report(scan):
    assert scan.working_hwpx_path.is_file()
    pl.cleanup_stale_scan_temps()
    assert scan.working_hwpx_path.is_file()
    path = scan.source_path.with_name("demo_수정표시_리포트.xlsx")
    path.write_bytes(b"keep")
    result = pl.apply_scan_result(scan)
    assert path.read_bytes() == b"keep"
    assert result.xlsx_report_path != path
    assert result.count_track_changed == 2
    assert result.source_integrity_ok
    assert all(x.student_key == "1/1/1" for x in result.spell_issues)
    new_path = export_review_report(scan, path, scan.spell_issues[:1], [], [])
    wb = load_workbook(new_path, read_only=True)
    assert wb["맞춤법 오탈자"].max_row == 2
    assert wb["맞춤법 오탈자"]["I2"].value == scan.spell_issues[0].issue_id
    assert wb["생기부 기재요령 점검"].max_row == 1
    wb.close()


@pytest.mark.parametrize("original", [True, False])
def test_refuse_changes_after_scan(scan, original):
    path = scan.source_path if original else scan.working_hwpx_path
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="변경"):
        pl.apply_scan_result(scan)
    assert not list(scan.source_path.parent.glob("*_수정표시*"))


def test_cancel_or_invalid_output_never_published(scan, monkeypatch):
    event = threading.Event()
    with pytest.raises(InterruptedError):
        pl.apply_scan_result(scan, cancel_event=event, progress_cb=lambda pct, msg: event.set())
    monkeypatch.setattr(pl, "verify_hwpx_integrity_fast", lambda p: False)
    with pytest.raises(ValueError, match="검증"):
        pl.apply_scan_result(scan)
    assert not list(scan.source_path.parent.glob("*_수정표시*"))


@pytest.mark.parametrize("cause", ["cancel", "change"])
def test_report_stage_is_still_private(scan, monkeypatch, cause):
    event = threading.Event()
    original = pl.generate_xlsx_report
    before = [x.action for x in scan.spell_issues]

    def interrupted(*args, **kwargs):
        path = original(*args, **kwargs)
        assert path.exists()
        if cause == "cancel":
            event.set()
        else:
            scan.source_path.write_bytes(b"edited by teacher")
        return path

    monkeypatch.setattr(pl, "generate_xlsx_report", interrupted)
    with pytest.raises(InterruptedError if cause == "cancel" else ValueError):
        pl.apply_scan_result(scan, cancel_event=event)
    assert not list(scan.source_path.parent.glob("*_수정표시*"))
    assert [x.action for x in scan.spell_issues] == before


def test_concurrent_publish_uses_correct_report_path(scan, monkeypatch):
    claim = pl._claim_output
    occupied = scan.source_path.with_name("demo_수정표시.hwpx")

    def competing_claim(temp, target):
        if target == occupied:
            occupied.write_bytes(b"other session")
        claim(temp, target)

    monkeypatch.setattr(pl, "_claim_output", competing_claim)
    result = pl.apply_scan_result(scan)
    assert occupied.read_bytes() == b"other session"
    assert result.output_hwpx_path.name == "demo_수정표시_2.hwpx"
    wb = load_workbook(result.xlsx_report_path, read_only=True)
    assert wb["요약"]["B3"].value == str(result.output_hwpx_path)
    wb.close()


def test_report_only_failure_preserves_verified_document(scan, monkeypatch):
    def failure(*args, **kwargs):
        raise OSError("Excel unavailable")

    monkeypatch.setattr(pl, "generate_xlsx_report", failure)
    result = pl.apply_scan_result(scan)
    assert result.output_hwpx_path.exists() and result.source_integrity_ok
    assert result.xlsx_report_path is None
    assert any("Excel unavailable" in text for text in result.warnings)


def test_reapply_does_not_mutate_prior_report(scan):
    first = pl.apply_scan_result(scan)
    second = pl.apply_scan_result(scan, CheckOptions(mark_mode=MarkMode.HIGHLIGHT_MEMO))
    assert first.output_hwpx_path != second.output_hwpx_path
    assert first.count_track_changed == second.count_highlight_memo == 2
    assert first.count_highlight_memo == second.count_track_changed == 0


def field(role, text, col=0):
    return CellRecord(location="test", text=text, student_key="1/1/1", student_name="가나다",
                      column_role=role, col_index=col, field_key=f"key-{col}",
                      field_state="present" if text else "empty")


def att(values, note, end=True):
    opts = CheckOptions(school_level="elementary", year_end=end, check_attendance=True)
    records = [field(role, v) for role, v in zip(["결석 일수", "지각", "조퇴", "결과"], values)]
    records.append(field("출결 상황 · 특기사항", note))
    return {x.rule_id for x in check_structured_records(records, opts, [])}


def test_absent_numeric_data_is_not_zero():
    assert att(["", "0", "0", "0"], "") == set()
    assert att(["0"] * 4, "") == {"att-perfect-miss"}
    assert not att(["0"] * 4, "", False)
    assert att(["1", "0", "0", "0"], "개근") == {"att-perfect"}
    assert "att-len" not in att(["1"] * 4, "가" * 500)
    assert "att-len" in att(["1"] * 4, "가" * 501)


def test_volunteer_day_and_length_limits():
    opts = CheckOptions(school_level="elementary", check_volunteer_records=True)
    rows = [field("봉사활동 실적", "2026.05.01. 정리 (5시간)\n2026.05.01. 교육 (4시간)\n"
                   "2026.05.01.~2026.05.03. 합계 (9시간)\n" + "가" * 50 + " (1시간)\n" + "나" * 51 + " (1시간)")]
    warnings = []
    hits = check_structured_records(rows, opts, warnings)
    assert Counter(x.rule_id for x in hits) == {"vol-hours": 1, "vol-len": 1}
    assert all(x.review_only and not x.selected for x in hits)
    assert warnings
    opts.school_level = "middle"
    assert not check_structured_records(rows, opts, [])


def test_settings_migrate_and_cli_respects_saved_flags(tmp_path, monkeypatch):
    cfg = settings.AppSettings.from_dict({"version": 3, "merge_split_table_cells": False, "check_attendance": True,
                                         "custom_char_limits": {"beh": 555, "cc": -1}})
    assert cfg.school_year == 2026 and cfg.custom_char_limits == {"beh": 555}
    settings.save_app_settings(cfg, tmp_path)
    assert settings.load_app_settings(tmp_path).review_options() == cfg.review_options()
    monkeypatch.setattr(cli, "load_app_settings", lambda: cfg)
    seen = []
    def inspect_options(path, options, **kwargs):
        seen.append(options)
        raise RuntimeError("stop")
    monkeypatch.setattr(cli, "run_check_pipeline", inspect_options)
    assert cli.main(["check", "--local-only", "--school-level", "elementary", "demo.hwpx"]) == 1
    assert not seen[0].merge_split_table_cells and seen[0].check_attendance
    with pytest.raises(SystemExit):
        cli.main(["check", "--whitelist", str(tmp_path / "missing.txt"), "demo.hwpx"])
