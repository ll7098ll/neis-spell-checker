"""Synthetic offline review workflow. Never probe Hancom or personal settings."""

import socket
from dataclasses import replace
from pathlib import Path

import pytest

from saenggibu_checker.models import (
    CellRecord, CheckOptions, CheckResult, LocalRuleIssue, OfficerRecord,
    ParagraphSegment, RuleSeverity, ScanResult, SpacingPolicy, SpellIssue, StitchedParagraph,
)
from saenggibu_checker.settings import AppSettings


@pytest.fixture
def gui(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Unexpected external call")

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(socket, "socket", blocked)
    from saenggibu_checker import gui

    monkeypatch.setattr(gui, "load_app_settings", AppSettings.defaults)
    monkeypatch.setattr(gui, "save_app_settings", blocked)
    monkeypatch.setattr(gui, "cleanup_stale_scan_temps", lambda: 0)
    monkeypatch.setattr(gui, "cleanup_scan_temp", lambda _: None)
    monkeypatch.setattr(gui, "create_best_engine", blocked)
    monkeypatch.setattr(gui, "detect_hancom_installation", lambda: {})
    app = gui.QApplication.instance() or gui.QApplication([])
    yield gui
    app.processEvents()


@pytest.fixture
def window(gui):
    w = gui.MainWindow()
    yield w
    w.close()


def sample(path: Path, classroom="1"):
    scan = ScanResult(
        path, path.with_name("work.hwpx"), "dummy", "13", SpacingPolicy.SCHOOL_RELAXED,
        engine_mode="로컬 정밀 모드", school_level="elementary", warnings=["맞춤법 검사 일부 생략"],
        inspection_scope=["봉사 서술 제외"],
    )
    for n in (1, 2):
        raw = "국어: 🙂 앞말 뒤말 앞말"
        key = f"1/{classroom}/{n}"
        rec = CellRecord(
            f"학생 {n}", raw, student_name="동명", student_key=key, student_no=str(n),
            class_no=classroom, grade="1", field_key=f"f{n}", column_role="교과학습발달상황",
        )
        scan.records.append(rec)
        seg = ParagraphSegment(rec, "S", n, raw, 0, 0, len(raw))
        scan.staged_paragraphs.append(StitchedParagraph(raw, [seg], [], rec, rec.location))
        scan.local_rule_issues.append(LocalRuleIssue(
            "중복 표현", rec.location, "앞말", raw, "대조", selected=True, section_name="S", para_uid=n,
            orig_para_text=raw, char_start=len(raw) - 2, char_end=len(raw), student_key=key, field_key=rec.field_key,
            rule_id="dup-peer-sent", group_id="same", issue_id=f"R{n}", basis="학급 내 비교", severity=RuleSeverity.LOW,
        ))
        scan.spell_issues.append(SpellIssue(
            n, "뒤말", ["변경"], "변경", "조사", "보완", raw, section_name="S",
            para_uid=n, char_start=raw.index("뒤말"), char_end=raw.index("뒤말") + 2,
            student_key=key, field_key=rec.field_key, issue_id=f"S{n}", staged_para_text=raw,
        ))
        scan.officer_records.append(OfficerRecord("동명", rec.location, "학급회장", "기간", student_key=key))
    return scan


def test_exact_preview_duplicate_filter_and_shared_decisions(window, tmp_path):
    a = sample(tmp_path / "1" / "반.hwpx")
    b = sample(tmp_path / "2" / "반.hwpx", "2")
    window._on_all_scanned([a, b], [])
    students, groups = window.student_view, window.duplicate_view
    assert students.roster.count() == 4 and groups.roster.count() == 2
    assert groups.compare.count() == 2
    assert "학급 내 비교" in groups.detail.toPlainText()
    assert "맞춤법 검사 일부 생략" in window._scope and "봉사 서술 제외" in window._scope
    assert "국어" in students.source.toPlainText()
    selection = groups.source.extraSelections()[-1]
    cursor = selection.cursor
    assert cursor.selectedText() == "앞말"
    # The emoji contributes two Qt UTF-16 units. Only the second occurrence is selected.
    raw = groups.source.toPlainText()
    assert cursor.selectionStart() == len(raw[:raw.rindex("앞말")].encode("utf-16-le")) // 2
    groups.apply.click()
    assert not a.local_rule_issues[0].selected
    assert not window.rule_table.cellWidget(0, 0).checkbox.isChecked()
    window.rule_table.cellWidget(0, 0).checkbox.click()
    assert groups.apply.isChecked()
    window.flt_class.setCurrentIndex(window.flt_class.findData("1학년 1반"))
    window.flt_area.setCurrentIndex(window.flt_area.findData("국어"))
    window.review_search.setText("2")
    assert students.roster.count() == groups.roster.count() == 1
    assert window.review_table.rowCount() == window.rule_table.rowCount() == 1
    assert "화면 밖 선택 6건" in window.visible_lbl.text()
    groups.group_done.click()
    assert window._index.reviewed == {id(a.local_rule_issues[1])}
    assert all(issue.selected for issue in a.local_rule_issues)
    window._reset_filters()
    window._bulk_set_visible_rules(False)
    window.review_search.setText("2")
    groups.group_mark.click()
    assert [it.selected for it in a.local_rule_issues + b.local_rule_issues] == [False, True, False, False]
    window._reset_filters()
    window.flt_status.setCurrentIndex(window.flt_status.findData("done"))
    assert groups.current() is a.local_rule_issues[1] and window.review_table.rowCount() == 0
    window._reset_filters()
    window.review_search.setText("1")
    assert window.officer_table.rowCount() == 2
    window.review_table.selectRow(0)
    window._ignore_selected_word_for_session()
    assert [it.selected for it in a.spell_issues + b.spell_issues] == [False, True, True, True]


def test_preview_conflict_never_changes_review_decisions(window, tmp_path):
    scan = sample(tmp_path / "반.hwpx")
    scan.spell_issues.append(replace(scan.spell_issues[0], issue_id="S3", selected_replacement="다른 교정"))
    window._on_all_scanned([scan], [])
    window.review_search.setText("2")
    before = [replace(i) for i in scan.spell_issues + scan.local_rule_issues]
    lines, warnings = window._preview_apply()
    assert "교정 1 · 메모 2 · 충돌 등 보류 2" in lines[0] and "화면 밖 선택 3" in lines[0]
    assert len(warnings) == 2 and all("겹칩니다" in w for w in warnings)
    assert before == scan.spell_issues + scan.local_rule_issues


def test_large_hidden_tables_use_current_filter_and_shared_decisions(window, gui, tmp_path):
    scan = sample(tmp_path / "대량.hwpx")
    scan.spell_issues.extend(
        replace(scan.spell_issues[0], issue_id=f"extra{i}") for i in range(gui.DEFER_TABLE_ROWS)
    )
    window._on_all_scanned([scan], [])
    tables = (window.review_table, window.rule_table, window.officer_table)
    assert all(t.rowCount() == 0 for t in tables)
    assert len(window._visible_ids) == len(scan.spell_issues) + 2
    window.student_view.apply.click()
    window.review_views.setCurrentIndex(1)
    window.duplicate_view.apply.click()
    assert not scan.spell_issues[0].selected and not scan.local_rule_issues[0].selected
    assert all(t.rowCount() == 0 for t in tables)
    _, spells, rules, officers = next(window._review_exports("visible"))
    assert (len(spells), len(rules), len(officers)) == (len(scan.spell_issues), 2, 2)
    _, spells, rules, officers = next(window._review_exports("selected"))
    assert (len(spells), len(rules), len(officers)) == (len(scan.spell_issues) - 1, 1, 0)

    # A narrow filter renders immediately. Removing it must invalidate those
    # cells even if Qt has not yet destroyed the previous checkbox widgets.
    window.review_search.setText("2")
    assert all(t.rowCount() == 1 for t in tables)
    old_cells = [t.cellWidget(0, 0) for t in tables[:2]]
    assert all(cell.checkbox.isChecked() for cell in old_cells)
    window.review_search.clear()
    assert all(t.rowCount() == 0 for t in tables)
    window.review_views.setCurrentIndex(2)
    assert [t.rowCount() for t in tables] == [len(scan.spell_issues), 2, 2]
    for cell in old_cells:
        cell.toggled_row.emit(0, True)
    gui.QApplication.processEvents()
    assert not scan.spell_issues[0].selected and not scan.local_rule_issues[0].selected
    assert not any(t.cellWidget(0, 0).checkbox.isChecked() for t in tables[:2])
    window.review_table.cellWidget(0, 0).checkbox.click()
    assert scan.spell_issues[0].selected
    assert window.student_view.apply.isChecked()


def test_deferred_tables_do_not_cross_sessions(window, gui, tmp_path, monkeypatch):
    monkeypatch.setattr(gui, "DEFER_TABLE_ROWS", 5)
    old = sample(tmp_path / "이전.hwpx")
    window._on_all_scanned([old], [])
    window.review_views.setCurrentIndex(2)
    assert window.review_table.rowCount() == 2
    window.tabs.setCurrentIndex(2)
    window._refresh_all()
    assert window.review_table.rowCount() == 0
    window.tabs.setCurrentIndex(1)
    assert window.review_table.rowCount() == 2
    window.review_views.setCurrentIndex(0)
    window.review_search.setText("동명")
    assert window.review_table.rowCount() == 0
    monkeypatch.setattr(gui.QMessageBox, "question", lambda *_: gui.QMessageBox.StandardButton.Yes)
    window._finish_session()
    assert not window._visible_ids and not list(window._review_exports("visible"))
    window.review_views.setCurrentIndex(2)
    gui.QApplication.processEvents()
    assert all(t.rowCount() == 0 for t in (window.review_table, window.rule_table, window.officer_table))
    new = sample(tmp_path / "새문서.hwpx", "2")
    window._on_all_scanned([new], [])
    assert window.review_table.rowCount() == 0 and not window.review_search.text()
    window.review_views.setCurrentIndex(2)
    gui.QApplication.processEvents()
    assert window.review_table.item(0, 1).text() == new.source_path.name
    window.review_table.cellWidget(0, 0).checkbox.click()
    assert not new.spell_issues[0].selected and old.spell_issues[0].selected


def test_stitched_highlight_and_status_filter(window, tmp_path):
    scan = sample(tmp_path / "반.hwpx")
    left, right = "🙂 앞", "말 뒤말"
    rec = scan.records[0]
    segs = [
        ParagraphSegment(rec, "S", 1, left, 0, 0, len(left)),
        ParagraphSegment(rec, "S", 3, right, 0, len(left), len(left) + len(right)),
    ]
    scan.staged_paragraphs[0] = StitchedParagraph(left + right, segs, [""], rec, rec.location)
    spell = scan.spell_issues[0]
    spell.original_word = "앞말"
    spell.segment_targets = [
        dict(section_name="S", para_uid=1, char_start=2, char_end=3, fragment_text="앞", orig_para_text=left),
        dict(section_name="S", para_uid=3, char_start=0, char_end=1, fragment_text="말", orig_para_text=right),
    ]
    window._on_all_scanned([scan], [])
    selections = window.student_view.source.extraSelections()
    assert [s.cursor.selectedText() for s in selections] == ["앞", "말"]
    assert "앞│말" in window.student_view.source.toPlainText()
    cell = window.review_table.cellWidget(0, 0)
    window.student_view.apply.click()
    assert cell is window.review_table.cellWidget(0, 0) and not cell.checkbox.isChecked()
    window.student_view.apply.click()
    window.flt_status.setCurrentIndex(window.flt_status.findData("selected"))
    window.student_view.apply.click()
    assert window.review_table.rowCount() == 1 and not spell.selected


def test_forced_line_break_preserves_one_paragraph_and_subject_filters(window, tmp_path):
    from saenggibu_checker.table_stitcher import stitch_table_records

    scan = sample(tmp_path / "교과.hwpx")
    text = "국어: 이야기를 잘 읽음.\n수학: 자릿값을 설명함."
    rec = replace(
        scan.records[0], text=text, section_name="S", paragraphs=[text],
        raw_paragraphs=[text], para_uids=[1],
    )
    name = replace(rec, text="동명", field_key="name", column_role="항목 성명", is_system_cell=True)
    number = replace(name, text="1", field_key="number", column_role="학 번")
    document = stitch_table_records([number, name, rec])
    scan.records = document.logical_records
    scan.staged_paragraphs = document.staged_paragraphs
    assert len(scan.staged_paragraphs) == 2
    scan.local_rule_issues.clear()
    scan.officer_records.clear()
    scan.spell_issues = [
        replace(
            scan.spell_issues[0], original_word=word, char_start=text.index(word),
            char_end=text.index(word) + len(word), staged_para_text=text.replace("\n", " "),
        ) for word in ("읽음", "설명함")
    ]
    window._on_all_scanned([scan], [])
    view = window.student_view
    assert view.source.toPlainText().count(text) == 1
    for role in ("항목 성명", "학 번"):
        assert role not in view.source.toPlainText() and window.flt_area.findData(role) == -1
    for subject, word in (("국어", "읽음"), ("수학", "설명함")):
        window.flt_area.setCurrentIndex(window.flt_area.findData(subject))
        assert [i.original_word for i in view.items] == [word]
        marks = view.source.extraSelections()
        assert [m.cursor.selectedText() for m in marks] == [word]


def test_settings_profile_and_locked_items(gui, window, tmp_path):
    cfg = AppSettings(
        school_year=2026, school_level="elementary", year_end=True, check_attendance=True,
        check_extended_duplicates=True, check_byte_limit=False, check_duplicates=True,
        custom_char_limits={"cc": 123},
    )
    dlg = gui.SetupRulesDialog(cfg)
    result = dlg._collect_settings()
    dlg.close()
    assert result.review_options() == cfg.review_options()
    assert not result.check_byte_limit and result.check_duplicates
    window._settings = result
    window._refresh_rules_summary()
    options = window._collect_options()
    assert options.school_level == "elementary" and options.year_end
    assert options.check_attendance and options.custom_char_limits == {"cc": 123}
    scan = sample(tmp_path / "반.hwpx")
    scan.local_rule_issues[0].review_only = True
    scan.spell_issues[0].review_only = True
    scan.spell_issues[0].apply_reason = "위치 미확정"
    window._on_all_scanned([scan], [])
    assert not window.student_view.apply.isEnabled()
    assert "위치 미확정" in window.student_view.detail.toPlainText()
    window._bulk_set_visible_rules(True)
    window._bulk_set_visible_checked(True)
    assert not scan.local_rule_issues[0].selected and not scan.spell_issues[0].selected
    assert not window.rule_table.cellWidget(0, 0).checkbox.isEnabled()
    assert not window.review_table.cellWidget(0, 0).checkbox.isEnabled()


def test_cancel_and_end_session_clear_private_rows(window, tmp_path):
    scan = sample(tmp_path / "반.hwpx")
    scan.cancelled = True
    window._on_all_scanned([scan], [])
    assert "중단" in window.partial_banner.text()
    assert not window.btn_apply.isEnabled()
    window.review_search.setText("동명")
    window._clear_review()
    assert not window._scans and not window._scope and not window.review_search.text()
    for view in (window.student_view, window.duplicate_view):
        assert not view.items and view.roster.count() == 0
        assert "동명" not in view.source.toPlainText()
    assert not window.duplicate_view.second.toPlainText()


def test_apply_worker_honors_cancel_without_launching_hancom(gui, monkeypatch, tmp_path):
    worker = gui.ApplyWorkerThread([sample(tmp_path / f"{i}.hwpx") for i in range(2)], CheckOptions())
    calls = []
    failures = []

    def apply(scan, *, options, progress_cb, cancel_event):
        calls.append(scan.source_path)
        assert cancel_event is worker.cancel_event
        worker.request_cancel()
        raise InterruptedError("취소")

    monkeypatch.setattr(gui, "apply_scan_result", apply)
    worker.file_failed.connect(lambda i, _, msg: failures.append((i, msg)))
    worker.run()
    assert calls == [tmp_path / "0.hwpx"]
    assert failures == [(0, "취소됨"), (1, "취소됨")]


def test_partial_result_and_failed_row_isolation(gui, window, tmp_path, monkeypatch):
    src = tmp_path / "input.hwpx"
    output = tmp_path / "output.hwpx"
    src.write_bytes(b"original")
    output.write_bytes(b"marked")
    scan = sample(src)
    window._on_all_scanned([scan], [])
    result = CheckResult(src, output, warnings=["엑셀 리포트 생성 실패"])
    window.result_table.setRowCount(2)
    window._on_apply_file_done(0, result)
    window._on_apply_file_failed(1, "other.hwpx", "원본 변경")
    window._on_all_applied([result], 1, "")
    window.result_table.selectRow(0)
    assert window.btn_open_hwpx.isEnabled() and "엑셀" in window.result_detail.toPlainText()
    window.result_table.selectRow(1)
    assert window._selected_result() is None and not window.btn_open_hwpx.isEnabled()
    assert not window.btn_open_dir.isEnabled() and "원본 변경" in window.result_detail.toPlainText()
    monkeypatch.setattr(gui.QFileDialog, "getSaveFileName", lambda *_: (str(src), ""))
    warnings = []
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *args: warnings.append(args[1]))
    window._save_results_to_folder_or_file()
    assert warnings == ["원본 보호"] and src.read_bytes() == b"original"


def test_mixed_file_queues_never_apply_read_only(gui, monkeypatch, tmp_path):
    files = [tmp_path / name for name in ("a.xlsx", "b.PDF", "c.hwpx")]
    for path in [*files, tmp_path / "~$open.xlsx", tmp_path / "c_검토목록.xlsx", tmp_path / "c_수정표시.hwpx"]:
        path.touch()
    assert gui._collect_hwp_paths([tmp_path]) == files
    scans = []
    calls = []
    engine = gui.LocalOnlyEngine()

    def create(_):
        calls.append("한글 검사")
        return engine

    def scan(source_path, **kwargs):
        calls.append(kwargs["engine"] is engine)
        item = sample(source_path)
        if source_path != files[2]:
            item.read_only_reason = "검토 전용"
        return item

    def apply(doc, **kwargs):
        calls.append(doc.source_path)
        return CheckResult(doc.source_path, tmp_path / "result.hwpx")

    monkeypatch.setattr(gui, "create_best_engine", create)
    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    monkeypatch.setattr(gui, "apply_scan_result", apply)
    worker = gui.ScanWorkerThread(files, CheckOptions())
    worker.all_scanned.connect(lambda success, _: scans.extend(success))
    worker.run()
    assert calls == [False, False, "한글 검사", True]
    writer = gui.ApplyWorkerThread(scans, CheckOptions())
    ignored = []
    writer.file_readonly.connect(lambda i, reason: ignored.append(i))
    writer.run()
    assert ignored == [0, 1] and calls[4:] == [files[2]]


def test_read_only_export_respects_class_and_number(window, gui, tmp_path, monkeypatch):
    from openpyxl import load_workbook
    from saenggibu_checker.security import sha256_file

    docs = [sample(tmp_path / "A.xlsx"), sample(tmp_path / "B.pdf", "2")]
    for scan in docs:
        scan.source_path.write_bytes(b"source")
        scan.source_sha256 = sha256_file(scan.source_path)
        scan.read_only_reason = "검토 전용"
    window._on_all_scanned(docs, [])
    assert not window.btn_apply.isEnabled() and window.btn_export_review.isEnabled()
    window.flt_class.setCurrentIndex(window.flt_class.findData("1학년 2반"))
    window.review_search.setText("2")
    assert list(window._review_exports("selected")) == []
    assert len(list(window._review_exports("all"))) == 2
    selection = list(window._review_exports("visible"))
    assert len(selection) == 1
    assert all(len(values) == 1 and values[0].student_key == "1/2/2" for values in selection[0][1:])
    monkeypatch.setattr(gui.QInputDialog, "getItem", lambda *args: (args[3][0], True))
    monkeypatch.setattr(gui.QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    monkeypatch.setattr(gui.QMessageBox, "information", lambda *_: None)
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *args: pytest.fail(str(args[2])))
    window._export_review()
    report = load_workbook(tmp_path / "B_검토목록.xlsx")
    assert report.worksheets[1].max_row == 2
    assert report.worksheets[1].cell(2, 10).value == "1/2/2"
    report.close()
    assert not (tmp_path / "A_검토목록.xlsx").exists()


def test_queue_change_invalidates_every_output_and_restores_only_retained_sources(window, gui, tmp_path):
    a, b, c = [tmp_path / f"{letter}.hwpx" for letter in "ABC"]
    for p in (a, b, c):
        p.touch()
    window._add_files([a, b])
    old = [sample(a), sample(b, "2")]
    window._on_all_scanned(old, [])
    window.student_view.apply.click()
    window.student_view.done.click()
    assert old[0].spell_issues[0].reviewed
    old[0].spell_issues[0].selected_replacement = "직접 교정"
    old[1].spell_issues[0].selected = False
    window.result_table.setRowCount(1)
    result = CheckResult(a, tmp_path / "output.hwpx")
    window._on_apply_file_done(0, result)
    window._on_all_applied([result], 0, "")
    window.tabs.setCurrentIndex(0)
    window._add_files([a])  # Duplicate paths cannot invalidate a review.
    assert len(window._scans) == 2
    window.file_list.item(1).setSelected(True)
    window._remove_selected()
    assert window._files == [a] and not window._scans
    assert not window._last_results and not window._row_results and window.result_table.rowCount() == 0
    assert not window.btn_apply.isEnabled() and not window.btn_export_review.isEnabled()
    assert all(not list(window._review_exports(scope)) for scope in ("visible", "selected", "done", "all"))
    assert window._preview_apply() == ([], [])
    window._add_files([b])
    new = [sample(a), sample(b, "2")]
    window._on_all_scanned(new, [])
    restored = new[0].spell_issues[0]
    assert restored.reviewed and not restored.selected and restored.selected_replacement == "직접 교정"
    assert id(restored) in window._index.reviewed
    assert new[1].spell_issues[0].selected and not new[1].spell_issues[0].reviewed
    window._add_files([c])
    assert not window._scans and not list(window._review_exports("all"))
    window._on_all_scanned([sample(a), sample(b), sample(c)], [])
    window._clear_files()
    assert not window._files and not window._scans and not window._scope
    assert not window.btn_apply.isEnabled() and not window.btn_export_review.isEnabled()
    window._add_files([a])
    fresh = sample(a)
    window._on_all_scanned([fresh], [])
    assert not fresh.spell_issues[0].reviewed and fresh.spell_issues[0].selected


def test_rescan_requires_same_hash_and_unique_exact_coordinates(window, tmp_path):
    files = [tmp_path / f"{n}.hwpx" for n in range(5)]
    window._files = files
    before = [sample(path) for path in files]
    window._on_all_scanned(before, [])
    window._bulk_set_visible_checked(False)
    for scan in before:
        item = scan.spell_issues[0]
        item.selected_replacement = "수정한 표현"
        window._index.set_reviewed(item, True)
    window._clear_review(keep_decisions=True)
    after = [sample(path) for path in files]
    after[0].source_sha256 = "modified"
    after[1].spell_issues[0].char_start += 1
    after[2].spell_issues.append(replace(after[2].spell_issues[0]))
    after[3].spell_issues[0].student_key = "다른 학생"
    after[4].spell_issues[0].issue_id = "새 번호"
    window._on_all_scanned(after, [])
    for scan in after[:4]:
        assert scan.spell_issues[0].selected and not scan.spell_issues[0].reviewed
        assert scan.spell_issues[0].selected_replacement == "변경"
    same = after[4].spell_issues[0]
    assert same.reviewed and not same.selected and same.selected_replacement == "수정한 표현"


def test_filter_combinations_statistics_and_merged_export(window, gui, tmp_path, monkeypatch):
    from saenggibu_checker import reporter

    scans = [sample(tmp_path / "A.hwpx"), sample(tmp_path / "B.xlsx", "2")]
    for scan in scans:
        scan.local_rule_issues[0].severity = RuleSeverity.HIGH
        scan.local_rule_issues[1].severity = RuleSeverity.MEDIUM
        scan.records.append(replace(scan.records[0], student_key="extra", student_no="3", field_key="blank"))
    window._on_all_scanned(scans, [])
    assert window.student_view.roster.count() == 6
    window.only_findings.click()
    assert window.student_view.roster.count() == 4
    window.flt_severity.actions_by_key[RuleSeverity.HIGH.value].trigger()
    assert window.student_view.roster.count() == 2
    window.flt_severity.actions_by_key[RuleSeverity.MEDIUM.value].trigger()
    assert window.student_view.roster.count() == 4
    assert not window._review_rows and len(window._visible_rule_rows) == 4
    window.duplicate_view.group_done.click()
    assert all(it.reviewed for it in scans[0].local_rule_issues)
    window.review_views.setCurrentWidget(window.review_stats)
    text = window.review_stats.toPlainText()
    assert "지적 4건" in text and "확인 완료 2건" in text and "지적 학생 4명" in text
    window.review_search.setText("1")
    assert "지적 2건" in window.review_stats.toPlainText()
    saved = []
    monkeypatch.setattr(reporter, "export_combined_report", lambda docs, path: saved.extend(docs) or path)
    monkeypatch.setattr(gui.QInputDialog, "getItem", lambda *args: (args[3][0], True))
    monkeypatch.setattr(gui.QFileDialog, "getSaveFileName", lambda *_: (str(tmp_path / "combined.xlsx"), ""))
    monkeypatch.setattr(gui.QMessageBox, "information", lambda *_: None)
    window._export_review(combined=True)
    assert len(saved) == 2
    for scan, spell, rules, officers in saved:
        assert not spell and not officers and rules == scan.local_rule_issues[:1]
    window._reset_filters()
    assert not window.flt_severity.currentData() and not window.only_findings.isChecked()


def test_attendance_summary_and_redacted_print(window, tmp_path):
    from saenggibu_checker.review_output import print_list_html

    scan = sample(tmp_path / "A.hwpx")
    for n, (role, val) in enumerate((("수업일수", "180"), ("지각", "0"), ("결석", "1 0 2"), ("조퇴", ""))):
        scan.records.append(replace(
            scan.records[0], field_key=f"att{n}", column_role=role, text=val, is_system_cell=True, col_index=n,
            field_state="present" if val else "empty",
        ))
    scan.local_rule_issues[0].rule_id = "sv-test"
    scan.local_rule_issues[0].recommendation = "인쇄 제외"
    scan.local_rule_issues[1].recommendation = "형식 <확인>"
    scan.spell_issues[0].context = "집행 정지"
    scan.spell_issues[0].selected_replacement = "연관 표현"
    window._on_all_scanned([scan], [])
    text = window.student_view.source.toPlainText()
    assert "수업일수 180 · 결석 3 · 지각 0 · 조퇴 — · 결과 —" in text
    html = print_list_html(list(window._review_exports("visible")))
    assert "인쇄 제외" not in html and "집행 정지" not in html and "연관 표현" not in html
    assert "형식 &lt;확인&gt;" in html and "내용 생략" in html and "동명" not in html
    scan.spell_issues[0].context = "평범한 별도 지적"
    scan.spell_issues[0].selected_replacement = "같은 필드"
    scan.spell_issues[1].context = "집행 정지"
    scan.spell_issues[1].selected_replacement = "연관 지적"
    window.flt_severity.actions_by_key["spell"].trigger()
    filtered = print_list_html(list(window._review_exports("visible")))
    assert "같은 필드" not in filtered and "연관 지적" not in filtered
    assert filtered.count("내용 생략") == 2


def test_local_only_never_starts_hancom_or_converts_hwp(gui, tmp_path, monkeypatch):
    files = [tmp_path / name for name in ("a.XLSM", "b.hwpx", "c.hwp")]
    for f in files:
        f.touch()
    assert gui._collect_hwp_paths([tmp_path]) == files
    scanned = []
    failures = []

    def scan(source_path, *, engine, **kwargs):
        assert isinstance(engine, gui.LocalOnlyEngine)
        scanned.append(source_path)
        return sample(source_path)

    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    worker = gui.ScanWorkerThread(files, CheckOptions(), local_only=True)
    worker.all_scanned.connect(lambda _, errors: failures.extend(errors))
    worker.run()
    assert scanned == files[:2]
    assert len(failures) == 1 and "로컬 전용" in failures[0][1]


def test_detailed_options_validation_and_review_spelling(gui, window, monkeypatch, tmp_path):
    dlg = gui.SetupRulesDialog(AppSettings.defaults())
    tab = dlg.detail_tab
    tab.pairs.setPlainText("중복 = 첫째\n중복 = 둘째")
    warnings = []
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    dlg._on_save()
    assert warnings and "2번째 줄" in warnings[0] and dlg.tabs.currentWidget() is tab
    tab.pairs.setPlainText("학습일찌 → 학습일지")
    tab.days.setValue(180)
    tab.private.setChecked(True)
    tab.orgs.setPlainText("예시 기관")
    window._settings = dlg._collect_settings()
    options = window._collect_options()
    assert options.min_school_days == 180 and options.check_private_records
    assert options.school_corrections == {"학습일찌": "학습일지"}
    assert options.allowed_organizations == ["예시 기관"]
    dlg.close()
    scan = sample(tmp_path / "예시.pdf")
    scan.records[0].section_name = "pdf/page1/table"
    scan.records[0].location = "PDF 1쪽 표 1행"
    issue = scan.spell_issues[0]
    issue.kind = gui.IssueKind.REVIEW_SPELLING
    issue.selected = False
    window._on_all_scanned([scan], [])
    assert "1학년 1반" in window.student_view.heading.text()
    assert not issue.selected and len(window._review_rows) == 2
    window.flt_kind_combo.setCurrentIndex(window.flt_kind_combo.findData(issue.kind.value))
    assert [entry[-1] for entry in window._review_rows] == [issue]


def test_mixed_drop_discloses_skipped_files(window, tmp_path):
    rows = [tmp_path / "supported.xlsm", tmp_path / "other.doc"]
    for path in rows:
        path.touch()
    window._add_files(rows)
    assert window._files == [rows[0]]
    assert "형식 1개 제외" in window.status_lbl.text()
    window._add_files([rows[0]])
    assert "이미 추가" in window.status_lbl.text()


def test_filtered_combined_workbook_with_actual_gui_selection(window, tmp_path):
    from openpyxl import load_workbook
    from saenggibu_checker.reporter import export_combined_report
    from saenggibu_checker.security import sha256_file

    scan = sample(tmp_path / "demo.hwpx")
    scan.source_path.write_bytes(b"sample")
    scan.source_sha256 = sha256_file(scan.source_path)
    window._on_all_scanned([scan], [])
    window._index.set_reviewed(scan.spell_issues[0], True)
    docs = list(window._review_exports("done"))
    path = export_combined_report(docs, tmp_path / "review.xlsx")
    wb = load_workbook(path)
    entries = list(wb["통합 검토 목록"].values)
    assert len(entries) == 2 and entries[1][10] == "예"
    assert entries[1][4] == scan.spell_issues[0].issue_id
    wb.close()


def test_student_focus_uses_exact_visible_object_and_keeps_decisions_separate(window, tmp_path):
    first, second = [sample(tmp_path / folder / "동일.hwpx") for folder in ("A", "B")]
    window._on_all_scanned([first, second], [])
    panel = window.student_view
    issue = second.spell_issues[1]
    assert issue == first.spell_issues[1] and issue is not first.spell_issues[1]
    assert panel.focus_issue(issue)
    assert panel.current() is issue and panel.key == (second.source_path, issue.student_key)
    assert str(second.source_path) in panel.filename.toolTip()
    assert not panel.focus_issue(replace(issue)) and panel.current() is issue
    panel.apply.click()
    assert panel.current() is issue and not issue.selected and not issue.reviewed
    panel.done.click()
    assert panel.current() is issue and issue.reviewed and not issue.selected
    assert panel.done.isChecked() and not panel.apply.isChecked()
    assert window._index.reviewed == {id(issue)}
    assert first.spell_issues[1].selected and not first.spell_issues[1].reviewed
    window.review_search.setText("2")
    assert panel.current() is issue and panel.roster.count() == 2
    assert not panel.focus_issue(second.spell_issues[0])
    assert panel.current() is issue
    panel.done.click()
    assert not issue.reviewed and not issue.selected
    assert not window._index.reviewed


def test_student_next_open_and_advance_wrap_without_changing_document_selection(window, tmp_path):
    scan = sample(tmp_path / "next.hwpx")
    a, b = scan.spell_issues
    c, d = scan.local_rule_issues
    a.selected = d.selected = False
    c.reviewed = True
    window._on_all_scanned([scan], [])
    panel = window.student_view
    assert panel.current() is a
    panel.next_open.click()
    assert panel.current() is b and window._index.reviewed == {id(c)}
    panel.advance.click()
    assert panel.current() is d and b.reviewed and b.selected
    panel.next_open.click()
    assert panel.current() is a and not d.reviewed
    panel.advance.click()
    assert panel.current() is d and a.reviewed and not a.selected
    assert not panel.next_open.isEnabled() and panel.advance.isEnabled()
    panel.advance.click()
    assert panel.current() is d and panel.done.isChecked()
    assert not panel.next_open.isEnabled() and not panel.advance.isEnabled()
    assert window._index.reviewed == {id(a), id(b), id(c), id(d)}
    assert [it.selected for it in (a, b, c, d)] == [False, True, True, False]


def test_student_todo_advance_survives_item_student_and_last_row_removal(window, tmp_path):
    scan = sample(tmp_path / "pending.hwpx")
    window._on_all_scanned([scan], [])
    panel = window.student_view
    window.flt_status.setCurrentIndex(window.flt_status.findData("todo"))
    for spell, rule in zip(scan.spell_issues, scan.local_rule_issues):
        assert panel.current() is spell
        panel.advance.click()
        assert panel.current() is rule and spell.reviewed and spell.selected
        assert id(spell) not in window._visible_ids
        panel.advance.click()
        assert rule.reviewed and rule.selected and id(rule) not in window._visible_ids
        assert (scan.source_path, rule.student_key) not in panel.entries
    assert not panel.entries and panel.current() is None and not panel.source.targets
    assert not panel.advance.isEnabled() and not panel.next_open.isEnabled()
    assert not panel.source.toPlainText() and not panel.detail.toPlainText()
    assert not list(window._review_exports("visible"))
    _, spells, rules, _ = next(window._review_exports("selected"))
    assert spells == scan.spell_issues and rules == scan.local_rule_issues


def test_student_duplicate_button_and_source_activation_stay_in_same_file(window, tmp_path):
    first, second = [sample(tmp_path / folder / "반.hwpx") for folder in ("A", "B")]
    window._on_all_scanned([first, second], [])
    student, groups = window.student_view, window.duplicate_view
    spell, rule = second.spell_issues[1], second.local_rule_issues[1]
    assert student.focus_issue(spell)
    assert student.compare_button.isHidden()
    target = next(item for _, _, item in student.source.targets if item is rule)
    student.source.activated.emit(target)
    assert student.current() is rule and not student.compare_button.isHidden()
    assert student.edit_button.isHidden()
    student.compare_button.click()
    assert window.review_views.currentWidget() is groups and groups.current() is rule
    assert groups.key == (second.source_path, rule.group_id)
    assert groups.items[groups.compare.currentIndex()] is second.local_rule_issues[0]
    groups.apply.click()
    assert student.current() is rule and not student.apply.isChecked() and not rule.selected
    assert first.local_rule_issues[1].selected and not first.local_rule_issues[1].reviewed
    window.review_search.setText("2")
    assert groups.compare.currentIndex() == -1 and "국어" not in groups.second.toPlainText()
    groups.group_done.click()
    assert window._index.reviewed == {id(rule)}
    assert student.done.isChecked() and not rule.selected


@pytest.mark.parametrize("is_rule,column", [(False, 2), (True, 4)])
def test_student_column_double_click_navigates_without_toggling(window, tmp_path, is_rule, column):
    a, b = [sample(tmp_path / folder / "반.hwpx") for folder in ("A", "B")]
    issue = (b.local_rule_issues if is_rule else b.spell_issues)[1]
    issue.selected = False
    window._on_all_scanned([a, b], [])
    window.review_search.setText("2")
    window.review_views.setCurrentIndex(2)
    table = window.rule_table if is_rule else window.review_table
    rows = window._visible_rule_rows if is_rule else window._review_rows
    row = next(i for i, entry in enumerate(rows) if entry[-1] is issue)
    assert "2번" in table.item(row, column).text()
    assert not table.cellWidget(row, 0).checkbox.isChecked()
    table.cellDoubleClicked.emit(row, column)
    assert window.review_views.currentWidget() is window.student_view
    assert window.student_view.current() is issue
    assert not issue.selected and not issue.reviewed
    assert not window.student_view.apply.isChecked()
    assert window.review_search.text() == "2"
    assert all(it.selected and not it.reviewed for it in a.spell_issues + a.local_rule_issues)


def test_student_priority_toggle_and_urgent_only_have_distinct_scopes(window, gui, tmp_path):
    scan = sample(tmp_path / "order.hwpx")
    first, second = scan.spell_issues
    first.kind, first.selected = gui.IssueKind.REVIEW_SPELLING, False
    second.kind = gui.IssueKind.OBVIOUS_SPACING
    low, high = scan.local_rule_issues
    high.severity = RuleSeverity.HIGH
    window._on_all_scanned([scan], [])
    panel = window.student_view
    order = list(panel.entries)
    assert panel.focus_issue(low)
    panel.priority_order.click()
    assert list(panel.entries) == order[::-1] and panel.current() is low
    assert window._visible_ids == {id(first), id(second), id(low), id(high)}
    panel.priority_order.click()
    assert list(panel.entries) == order and panel.current() is low
    window.urgent_only.click()
    assert window._visible_ids == {id(second), id(high)}
    assert panel.roster.count() == 1 and not panel.focus_issue(low)
    assert all(not it.reviewed for it in (first, second, low, high))
    assert not first.selected and low.selected
    window.urgent_only.click()
    assert window._visible_ids == {id(first), id(second), id(low), id(high)}


def test_student_urgent_only_combines_with_todo_and_keeps_other_pending_items(window, tmp_path):
    scan = sample(tmp_path / "urgent.hwpx")
    old, pending = scan.spell_issues
    old.reviewed = True
    pending.selected = False
    window._on_all_scanned([scan], [])
    panel = window.student_view
    window.flt_status.setCurrentIndex(window.flt_status.findData("todo"))
    window.urgent_only.click()
    assert window._visible_ids == {id(pending)} and panel.current() is pending
    assert panel.roster.count() == 1 and not panel.next_open.isEnabled()
    assert not window.duplicate_view.entries and not window._visible_officers
    panel.advance.click()
    assert pending.reviewed and not pending.selected
    assert not panel.entries and not window._visible_ids and not panel.source.targets
    window.urgent_only.click()
    assert window._visible_ids == {id(it) for it in scan.local_rule_issues}
    assert panel.roster.count() == 2 and not panel.focus_issue(pending)
    window.flt_status.setCurrentIndex(window.flt_status.findData("done"))
    window.urgent_only.click()
    assert window._visible_ids == {id(old), id(pending)}
    window._reset_filters()
    assert not window.urgent_only.isChecked() and len(window._visible_ids) == 4


def test_student_priority_reorders_after_review_without_losing_current_item(window, tmp_path):
    scan = sample(tmp_path / "priority.hwpx")
    urgent = scan.local_rule_issues[1]
    urgent.severity = RuleSeverity.HIGH
    window._on_all_scanned([scan], [])
    panel = window.student_view
    original = list(panel.entries)
    panel.priority_order.click()
    assert list(panel.entries) == original[::-1]
    assert panel.focus_issue(urgent)
    panel.done.click()
    assert list(panel.entries) == original
    assert panel.current() is urgent and panel.done.isChecked() and urgent.selected
    panel.done.click()
    assert list(panel.entries) == original[::-1]
    assert panel.current() is urgent and not panel.done.isChecked()


def test_student_filters_and_session_end_discard_source_targets_and_old_detail(window, tmp_path):
    scan = sample(tmp_path / "old-review.hwpx")
    old = scan.spell_issues[0]
    old.help_text = "이전 회차 설명"
    window._on_all_scanned([scan], [])
    student = window.student_view
    assert student.focus_issue(old) and "이전 회차 설명" in student.detail.toPlainText()
    window.urgent_only.click()
    window.review_search.setText("999")
    assert not student.focus_issue(old)
    assert not student.items and not student.guides and not student.source.targets
    assert not student.filename.text() and not student.filename.toolTip()
    assert not student.detail.toPlainText() and not student.source.toPlainText()
    assert not student.source.extraSelections()
    assert not student.done.isEnabled() and not student.apply.isEnabled()
    window._reset_filters()
    assert not window.urgent_only.isChecked() and student.focus_issue(old)
    student.priority_order.click()
    window._clear_review()
    assert not student.entries and not student.source.targets and not student.filename.toolTip()
    assert not student.priority_order.isChecked()
    fresh = sample(tmp_path / "new-review.hwpx")
    window._on_all_scanned([fresh], [])
    student.source.activated.emit(old)
    assert student.current() is fresh.spell_issues[0] and not student.focus_issue(old)
    assert "이전 회차 설명" not in student.detail.toPlainText()
    assert "old-review.hwpx" not in student.filename.toolTip()


def test_class_checklist_opens_exact_file_and_follows_changes(window, tmp_path):
    scans = [sample(tmp_path / d / "교실.hwpx") for d in ("가", "나")]
    window._on_all_scanned(scans, [])
    checklist = window.checklist
    view = window.student_view
    window.review_views.setCurrentWidget(checklist)
    model = checklist.model
    assert model.rowCount() == 8 and model.columnCount() == 6
    assert model.lines[0].cells[0].startswith("파일 1")
    chosen = scans[1].spell_issues[0]
    row = next(i for i, line in enumerate(model.lines) if line.issue is chosen)
    assert model.index(row, 0).data().startswith("파일 2")
    assert model.index(row, 1).data().endswith("국어")
    assert model.index(row, 4).data() == chosen.selected_replacement
    checklist.table.activated.emit(model.index(row, 0))
    assert window.review_views.currentWidget() is view and view.current() is chosen
    view.done.click()
    view.apply.click()
    assert "확인 · 미선택" in model.index(row, 5).data()
    assert not scans[0].spell_issues[0].reviewed and scans[0].spell_issues[0].selected
    window.review_search.setText("국어")
    assert model.rowCount() == 8
    window.urgent_only.click()
    assert model.rowCount() == 4
    window.review_search.setText("해당 없음")
    assert model.rowCount() == 0 and not view.detail.toPlainText()
    window._clear_review()
    assert not model.lines and not view.guides


def test_clicking_the_second_source_occurrence_navigates_without_deciding(window, gui, tmp_path):
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest

    scan = sample(tmp_path / "강조.hwpx")
    window._on_all_scanned([scan], [])
    window.show()
    gui.QApplication.processEvents()
    view = window.student_view
    old = scan.spell_issues[0]
    other = scan.local_rule_issues[0]
    assert view.current() is old
    start = next(a for a, _, item in view.source.targets if item is other)
    cursor = QTextCursor(view.source.document())
    cursor.setPosition(start + 1)
    position = view.source.cursorRect(cursor).center()
    QTest.mouseClick(view.source.viewport(), gui.Qt.MouseButton.LeftButton, pos=position)
    assert view.current() is other and not other.reviewed and other.selected
    assert old.selected and not old.reviewed


def test_recommendation_uses_plain_untrusted_content_and_updates_edit(window, gui, tmp_path, monkeypatch):
    scan = sample(tmp_path / "표시.hwpx")
    item = scan.spell_issues[0]
    item.help_text = "교과 <권고> & 확인"
    item.selected_replacement = "<보기>"
    window._on_all_scanned([scan], [])
    view = window.student_view
    assert "교과 <권고> & 확인" in view.detail.toPlainText() and "<보기>" in view.detail.toPlainText()
    monkeypatch.setattr(gui.QInputDialog, "getText", lambda *a, **kw: ("고친 표현", True))
    view.edit_button.click()
    assert "고친 표현" in view.detail.toPlainText()
    assert "고친 표현" in view.findings.currentItem().text()
    assert window.checklist.model.index(0, 4).data() == "고친 표현"
    window.mode_combo.setCurrentIndex(window.mode_combo.findData(gui.MarkMode.HIGHLIGHT_MEMO.value))
    assert "형광펜과 메모" in view.detail.toPlainText()


def test_class_summary_distinguishes_no_match_and_unselected_and_read_only(window, tmp_path):
    scan = sample(tmp_path / "읽기.xlsx")
    scan.read_only_reason = "검토 전용"
    window._on_all_scanned([scan], [])
    assert all("검토 전용" in row.cells[5] for row in window.checklist.model.lines)
    window.review_search.setText("1")
    assert window.progress_count.text() == "확인 0 / 2건"
    window.student_view.advance.click()
    assert window.progress_count.text() == "확인 1 / 2건"
    window.review_search.setText("999")
    assert window.progress_count.text() == "확인 0 / 0건"
    assert not window.checklist.model.lines and not window.student_view.apply.isEnabled()


def test_confirmation_shortcut_survives_different_button_captions(window, gui, tmp_path):
    from PySide6.QtGui import QKeySequence

    scan = sample(tmp_path / "이동.hwpx")
    window._on_all_scanned([scan], [])
    v = window.student_view
    for _ in range(4):
        assert v.advance.shortcut() == QKeySequence("Ctrl+Return")
        assert v.advance.isEnabled()
        v.advance.click()
    assert not v.advance.isEnabled()
    v.done.click()
    assert v.advance.isEnabled() and v.advance.shortcut() == QKeySequence("Ctrl+Return")


def _checklist_row(checklist, issue):
    return next(i for i, line in enumerate(checklist.model.lines) if line.issue is issue)


def _show_checklist_issue(window, issue):
    checklist = window.checklist
    window.review_views.setCurrentWidget(checklist)
    checklist.table.selectRow(_checklist_row(checklist, issue))
    return checklist


def test_checklist_edit_targets_exact_file_and_student_and_keeps_original_highlight(window, tmp_path):
    first, second = [sample(tmp_path / d / "반.hwpx") for d in ("A", "B")]
    item = second.spell_issues[1]
    item.selected = first.spell_issues[1].selected = False
    assert item == first.spell_issues[1] and item is not first.spell_issues[1]
    window._on_all_scanned([first, second], [])
    box = _show_checklist_issue(window, item)
    row = _checklist_row(box, item)
    box.table.activated.emit(box.model.index(row, 4))
    assert window.review_views.currentWidget() is box
    assert box.source.isReadOnly() and box.replacement.isEditable()
    assert box.replacement.currentText() == item.selected_replacement
    source = box.source.toPlainText()
    highlight = box.source.extraSelections()[-1]
    cursor = highlight.cursor
    assert cursor.selectedText() == item.original_word
    assert cursor.selectionStart() == len(source[:source.index("뒤말")].encode("utf-16-le")) // 2
    box.replacement.setEditText("직접 교정")
    assert item.selected_replacement == "변경" and not item.selected
    box.save.click()
    assert item.selected_replacement == "직접 교정" and item.selected and not item.reviewed
    assert box.model.index(_checklist_row(box, item), 4).data() == "직접 교정"
    assert box.source.toPlainText() == source and box.apply.isChecked()
    assert first.spell_issues[1].selected_replacement == "변경" and not first.spell_issues[1].selected
    assert second.spell_issues[0].selected_replacement == "변경"
    assert window.review_views.currentWidget() is box
    box.table.activated.emit(box.model.index(_checklist_row(box, item), 0))
    assert window.student_view.current() is item and window.student_view.apply.isChecked()
    assert "직접 교정" in window.student_view.detail.toPlainText()


def test_checklist_status_checkbox_done_and_student_view_share_one_decision(window, gui, tmp_path):
    scan = sample(tmp_path / "확인.hwpx")
    target = scan.spell_issues[0]
    window._on_all_scanned([scan], [])
    box = _show_checklist_issue(window, target)
    role = gui.Qt.ItemDataRole.CheckStateRole
    checked = gui.Qt.CheckState.Checked
    unchecked = gui.Qt.CheckState.Unchecked

    def state_index():
        return box.model.index(_checklist_row(box, target), 5)

    assert state_index().data(role) in (checked, checked.value)
    box.apply.click()
    assert state_index().data(role) in (unchecked, unchecked.value)
    assert not target.selected and not target.reviewed and not window.student_view.apply.isChecked()
    box.done.click()
    assert target.reviewed and id(target) in window._index.reviewed and not target.selected
    assert window.student_view.done.isChecked() and not window.review_table.cellWidget(0, 0).checkbox.isChecked()
    assert box.model.setData(state_index(), checked.value, role)
    assert target.selected and target.reviewed and box.apply.isChecked() and box.done.isChecked()
    assert window.review_table.cellWidget(0, 0).checkbox.isChecked()
    window.review_views.setCurrentWidget(window.student_view)
    window.student_view.done.click()
    assert not target.reviewed and target.selected and not box.done.isChecked()
    assert not window._index.reviewed
    assert box.model.setData(state_index(), unchecked.value, role)
    assert not target.selected and not box.apply.isChecked()


def test_checklist_unsaved_replacement_does_not_follow_the_next_row(window, tmp_path):
    scan = sample(tmp_path / "미저장.hwpx")
    first, second = scan.spell_issues
    second.selected_replacement = "다음 제안"
    first.selected = second.selected = False
    window._on_all_scanned([scan], [])
    box = _show_checklist_issue(window, first)
    box.replacement.setEditText("미저장 교정")
    box.table.selectRow(_checklist_row(box, second))
    assert box.replacement.currentText() == "다음 제안"
    assert first.selected_replacement == "변경" and not first.selected
    box.replacement.setEditText("두 번째 교정")
    box.save.click()
    assert second.selected_replacement == "두 번째 교정" and second.selected
    assert first.selected_replacement == "변경" and not first.selected
    assert not first.reviewed and not second.reviewed


@pytest.mark.parametrize("kind,typed,expected", [
    ("REVIEW_SPELLING", "검토한 표현", "검토한 표현"),
    ("OBVIOUS_SPACING", " ", " "),
    ("OBVIOUS_SPACING", " 앞뒤 공백 ", " 앞뒤 공백 "),
    ("TYPO", "", ""),
])
def test_checklist_candidate_spacing_and_empty_memo(window, gui, tmp_path, kind, typed, expected):
    scan = sample(tmp_path / "교정.hwpx")
    item = scan.spell_issues[0]
    item.kind, item.selected = gui.IssueKind[kind], False
    item.suggestions = ["변경", "다른 제안"]
    window._on_all_scanned([scan], [])
    window.mode_combo.setCurrentIndex(window.mode_combo.findData(gui.MarkMode.HYBRID.value))
    box = _show_checklist_issue(window, item)
    assert not box.apply.isChecked() and box.replacement.findText("다른 제안") >= 0
    box.replacement.setEditText(typed)
    box.save.click()
    assert item.selected_replacement == expected and item.selected and not item.reviewed
    assert box.replacement.currentText() == expected
    assert ("형광펜+메모 0건" if expected else "형광펜+메모 1건") in window.review_count_lbl.text()
    assert item.kind == gui.IssueKind[kind]


@pytest.mark.parametrize("locked", ["file", "position", "rules-off"])
def test_checklist_review_only_still_allows_completion_but_never_writes(window, gui, tmp_path, locked):
    scan = sample(tmp_path / "읽기.hwpx")
    item = scan.local_rule_issues[0] if locked == "rules-off" else scan.spell_issues[0]
    if locked == "file":
        scan.read_only_reason = "검토 전용 자료"
    elif locked == "position":
        item.review_only = True
        item.apply_reason = "위치 미확정"
    else:
        scan.options_snapshot = CheckOptions(apply_selected_rule_issues=False)
    window._on_all_scanned([scan], [])
    box = _show_checklist_issue(window, item)
    assert not box.apply.isEnabled() and not box.apply.isChecked()
    assert not box.save.isEnabled() or box.save.isHidden()
    assert not box.replacement.isEnabled() or box.replacement.isHidden()
    status = box.model.index(_checklist_row(box, item), 5)
    assert not box.model.flags(status) & gui.Qt.ItemFlag.ItemIsUserCheckable
    assert not box.model.setData(status, gui.Qt.CheckState.Checked.value, gui.Qt.ItemDataRole.CheckStateRole)
    assert box.done.isEnabled()
    box.done.click()
    assert item.reviewed and not item.selected
    assert id(item) in window._index.reviewed


def test_checklist_rule_marks_only_the_exact_second_occurrence_and_cannot_edit_text(window, tmp_path):
    scan = sample(tmp_path / "규칙.hwpx")
    rule = scan.local_rule_issues[1]
    window._on_all_scanned([scan], [])
    box = _show_checklist_issue(window, rule)
    source = box.source.toPlainText()
    highlight = box.source.extraSelections()[-1]
    cursor = highlight.cursor
    assert cursor.selectedText() == "앞말"
    assert cursor.selectionStart() == len(source[:source.rindex("앞말")].encode("utf-16-le")) // 2
    assert not box.save.isEnabled() or box.save.isHidden()
    assert not box.replacement.isEnabled() or box.replacement.isHidden()
    assert box.apply.isEnabled() and box.apply.isChecked()
    box.apply.click()
    box.done.click()
    assert not rule.selected and rule.reviewed
    assert scan.local_rule_issues[0].selected and not scan.local_rule_issues[0].reviewed
    assert rule.matched_text == "앞말" and rule.recommendation == "대조"
    assert not window.rule_table.cellWidget(1, 0).checkbox.isChecked()


@pytest.mark.parametrize("status,control", [("selected", "apply"), ("todo", "done")])
def test_checklist_filtered_edit_removes_only_target_and_clears_last_row(window, tmp_path, status, control):
    scan = sample(tmp_path / "필터.hwpx")
    target = scan.spell_issues[1]
    window._on_all_scanned([scan], [])
    window.flt_status.setCurrentIndex(window.flt_status.findData(status))
    window.review_search.setText(target.issue_id)
    box = _show_checklist_issue(window, target)
    assert box.model.rowCount() == 1
    box.replacement.setEditText("화면에만 입력")
    getattr(box, control).click()
    assert target.selected == (status == "todo") and target.reviewed == (status == "todo")
    assert target.selected_replacement == "변경"
    assert not box.model.lines and not box.replacement.currentText()
    assert not box.source.toPlainText() and not box.source.extraSelections()
    assert not box.apply.isEnabled() and not box.done.isEnabled()
    window._reset_filters()
    assert box.model.rowCount() == 4 and box.replacement.currentText() != "화면에만 입력"
    assert scan.spell_issues[0].selected and not scan.spell_issues[0].reviewed
    window._clear_review()
    assert not box.model.lines and not box.source.toPlainText()
    assert not box.replacement.currentText() and not box.replacement.count()
    assert not box.apply.isEnabled() and not box.done.isEnabled()


def test_checklist_keyboard_and_clicks_preserve_only_the_current_draft(window, gui, tmp_path):
    from PySide6.QtTest import QTest

    scan = sample(tmp_path / "키보드.hwpx")
    first, second = scan.spell_issues
    window._on_all_scanned([scan], [])
    window.show()
    box = _show_checklist_issue(window, first)
    gui.QApplication.processEvents()
    box.table.setFocus()
    QTest.keyClick(box.table, gui.Qt.Key.Key_Down)
    assert box.replacement.currentText() == second.selected_replacement
    QTest.keyClick(box.table, gui.Qt.Key.Key_Space)
    assert not second.selected and first.selected
    idx = box.model.index(_checklist_row(box, second), 4)
    QTest.mouseClick(box.table.viewport(), gui.Qt.MouseButton.LeftButton, pos=box.table.visualRect(idx).center())
    QTest.mouseDClick(box.table.viewport(), gui.Qt.MouseButton.LeftButton, pos=box.table.visualRect(idx).center())
    assert box.replacement.hasFocus() and window.review_views.currentWidget() is box
    box.replacement.setEditText("입력한 교정어")
    assert box.pending_edit()
    box.done.click()
    assert box.pending_edit() and box.replacement.currentText() == "입력한 교정어"
    assert second.reviewed and not second.selected
    events = []
    box.replacement_saved.connect(lambda issue, text: events.append((id(issue), text)))
    QTest.keyClick(box.replacement, gui.Qt.Key.Key_Return)
    assert events == [(id(second), "입력한 교정어")]
    assert second.selected_replacement == "입력한 교정어" and second.selected
    assert not box.pending_edit() and window.review_views.currentWidget() is box
    box.replacement.setEditText("버릴 변경")
    QTest.keyClick(box.replacement, gui.Qt.Key.Key_Escape)
    assert not box.pending_edit() and box.replacement.currentText() == "입력한 교정어"
    box.previous.click()
    assert box.replacement.currentText() == first.selected_replacement
    box.next.click()
    window.review_views.setCurrentWidget(window.student_view)
    assert window.student_view.current() is second and window.student_view.done.isChecked()


def test_checklist_source_click_selects_matching_row_and_trusted_text_only(window, gui, tmp_path):
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest

    scan = sample(tmp_path / "원문.hwpx")
    source, rule = scan.spell_issues[0], scan.local_rule_issues[0]
    rule.recommendation = "원문 <대조> & 확인"
    window._on_all_scanned([scan], [])
    window.show()
    box = _show_checklist_issue(window, source)
    gui.QApplication.processEvents()
    offset = next(a for a, _, item in box.source.targets if item is rule)
    cursor = QTextCursor(box.source.document())
    cursor.setPosition(offset + 1)
    QTest.mouseClick(box.source.viewport(), gui.Qt.MouseButton.LeftButton, pos=box.source.cursorRect(cursor).center())
    assert window.review_views.currentWidget() is box
    assert box.model.lines[box.table.currentIndex().row()].issue is rule
    assert rule.recommendation in box.detail.toPlainText()
    assert not box.replacement.isEnabled() and not box.replacement.currentText()
    assert not source.reviewed and not rule.reviewed


def test_checklist_selected_filter_checkbox_moves_to_surviving_row(window, gui, tmp_path):
    scan = sample(tmp_path / "연속검토.hwpx")
    window._on_all_scanned([scan], [])
    window.flt_status.setCurrentIndex(window.flt_status.findData("selected"))
    item = scan.spell_issues[1]
    box = _show_checklist_issue(window, item)
    row = _checklist_row(box, item)
    following = box.model.lines[row + 1].issue
    assert box.model.setData(box.model.index(row, 5), gui.Qt.CheckState.Unchecked, gui.Qt.ItemDataRole.CheckStateRole)
    assert not item.selected and following.selected
    assert box.table.currentIndex().row() == row and box.model.lines[row].issue is following
    box.done.click()
    assert following.reviewed and not item.reviewed
    assert not box.replacement.isEnabled() and box.apply.isChecked()
