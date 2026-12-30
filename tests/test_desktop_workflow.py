"""Exercise the user-facing navigation with synthetic school records."""

from dataclasses import replace

from test_gui_review import gui, sample, window
from test_record_workflow import document

from saenggibu_checker.models import IssueKind
from saenggibu_checker.review_guidance import explanation, guidance


def test_overview_default_and_toolbar_keep_selection_and_filter(window, gui, tmp_path):
    scan = sample(tmp_path / "반.hwpx")
    window._on_all_scanned([scan], [])
    window.show()
    gui.QApplication.processEvents()
    assert window.steps[1].isChecked() and window.overview_link.isChecked()
    assert window.review_views.currentWidget() is window.checklist
    window.review_search.setText("2")
    window.student_link.click()
    assert window.student_view.current() is scan.spell_issues[1]
    window.student_view.back.click()
    assert window.review_views.currentWidget() is window.checklist
    assert window.review_search.text() == "2"
    assert window.checklist._item is scan.spell_issues[1]
    window.more_filters.click()
    assert window.filter_card.isVisible()
    window.flt_type.setCurrentIndex(window.flt_type.findData("rules"))
    assert window._visible_ids == {id(scan.local_rule_issues[1])}
    assert not window._review_rows and not window._visible_officers
    window.flt_type.setCurrentIndex(window.flt_type.findData("spelling"))
    assert window._visible_ids == {id(scan.spell_issues[1])}
    window.pending_only.click()
    assert window.flt_status.currentData() == "todo"
    window.checklist.done.click()
    assert not window._visible_ids
    assert window.show_selected.isVisible()
    window.show_selected.click()
    assert window.flt_status.currentData() == "selected"
    assert len(window._visible_ids) == 4
    assert not window.show_selected.isVisible()
    window.clear_filters.click()
    assert window.flt_status.currentData() == "" and window.clear_filters.isChecked()
    window.steps[0].click()
    assert window.tabs.currentIndex() == 0
    window._set_busy(True, 0)
    window.steps[1].click()
    assert not window.steps[1].isEnabled() and window.tabs.currentIndex() == 0
    window._set_busy(False, 0)
    window.steps[1].click()
    assert window.tabs.currentIndex() == 1 and window.overview_link.isChecked()


def test_bulk_undo_affects_only_previous_scope_and_never_uses_stale_data(window, tmp_path):
    scan = sample(tmp_path / "반.hwpx")
    a, b = scan.spell_issues
    b.kind = IssueKind.REVIEW_SPELLING
    a.selected = b.selected = False
    window._on_all_scanned([scan], [])
    menu = window.tools_button.menu()
    menu.aboutToShow.emit()
    window.select_action.trigger()
    assert a.selected and not b.selected
    window.review_search.setText("2")
    menu.aboutToShow.emit()
    assert window.undo_action.isEnabled()
    window.undo_action.trigger()
    assert not a.selected and not b.selected
    window.clear_filters.click()
    menu.aboutToShow.emit()
    window.select_action.trigger()
    assert a.selected
    window._clear_review()
    assert not window._bulk_undo
    menu.aboutToShow.emit()
    assert not window.undo_action.isEnabled() and not window.select_action.isEnabled()


def test_save_preview_keeps_original_choices_and_discloses_pending_edits(window, gui, tmp_path, monkeypatch):
    scan = sample(tmp_path / "반.hwpx")
    window._on_all_scanned([scan], [])
    window.checklist.replacement.setEditText("미저장 입력")
    window.review_search.setText("2")
    before = [replace(i) for i in (*scan.spell_issues, *scan.local_rule_issues)]
    def inspect(dialog):
        texts = " ".join(label.text() for label in dialog.findChildren(gui.QLabel))
        assert "저장하지 않은 교정어 1건" in texts and "화면 밖 선택 2건" in texts
        assert "교정 2 · 메모 2" in dialog.findChild(gui.QPlainTextEdit).toPlainText()
        return gui.QDialog.DialogCode.Rejected

    monkeypatch.setattr(gui.SavePreviewDialog, "exec", inspect)
    assert not window._confirm_apply()
    assert before == scan.spell_issues + scan.local_rule_issues


def test_science_subject_and_matched_dictionary_explanation(window, tmp_path):
    scan = sample(tmp_path / "반.hwpx")
    issue = scan.spell_issues[0]
    issue.original_word = "갯수를"
    issue.suggestions = ["개수를"]
    issue.selected_replacement = "개수를"
    issue.help_text = "기본 표기 목록에 따른 제안입니다."
    window._on_all_scanned([scan], [])
    window._index.subject_for_issue[id(issue)] = "과학"
    guide = guidance(window._index, issue)
    assert guide.area == "교과학습발달상황 · 과학"
    assert "사이시옷" in explanation(issue, guide)
    issue.selected_replacement = "수를"
    assert explanation(issue, guidance(window._index, issue)) == issue.help_text


def test_windows_and_qt_icons_and_small_window_header(window, gui, tmp_path):
    from pathlib import Path
    from PySide6.QtGui import QImageReader
    from saenggibu_checker.branding import ICON_SIZES, write_windows_icon

    brand = window.windowIcon()
    assert {s.width() for s in brand.availableSizes()} == set(ICON_SIZES)
    asset = Path(__file__).resolve().parents[1] / "assets" / "checker.ico"
    regenerated = tmp_path / "checker.ico"
    write_windows_icon(regenerated)
    for file in (asset, regenerated):
        reader = QImageReader(str(file))
        assert reader.imageCount() == len(ICON_SIZES)
        for i, size in enumerate(ICON_SIZES):
            assert reader.jumpToImage(i)
            frame = reader.read()
            assert frame.width() == frame.height() == size
            assert frame.pixelColor(0, 0).alpha() == 0 and frame.pixelColor(size // 2, size // 2).alpha() == 255

    window.resize(940, 680)
    window.show()
    gui.QApplication.processEvents()
    assert window.help_button.accessibleName() and not window.help_button.text()
    assert not window.btn_stop.isVisible()
    for key in (window.btn_settings, window.btn_scan, window.more_filters, window.btn_export_review,
                window.btn_apply, window.btn_open_hwpx, window.btn_save_zip):
        assert not key.icon().isNull()
    window._set_busy(True, 0)
    assert window.btn_stop.isVisible()
    window._set_busy(False, 0)
    window.resize(1220, 840)
    gui.QApplication.processEvents()
    assert window.help_button.text() == "사용 안내"


def test_korean_controls_and_rule_table_keep_readable_contrast(window, gui):
    from PySide6.QtGui import QPalette

    window.show()
    dialog = gui.SetupRulesDialog(window._settings, parent=window)
    dialog.tabs.setCurrentWidget(dialog.detail_tab)
    dialog.show()
    gui.QApplication.processEvents()
    try:
        for control in (window.btn_settings, window.btn_input_options, window.btn_scan):
            assert control.font().weight() in (500, 700)
        table = dialog.detail_tab.table
        assert table.isVisible() and table.alternatingRowColors()
        palette = table.palette()
        for role in (QPalette.ColorRole.Base, QPalette.ColorRole.AlternateBase):
            assert palette.color(role).lightness() - palette.color(QPalette.ColorRole.Text).lightness() > 130
        assert not window.steps[1].isEnabled() and not window.steps[2].isEnabled()
        assert not window.btn_scan.isEnabled() and not window.footer.isVisible()
    finally:
        dialog.close()


def test_compact_detail_prioritizes_explanation_and_current_student(window, gui, tmp_path):
    window.resize(940, 680)
    window._on_all_scanned([sample(tmp_path / "가상.hwpx")], [])
    window.show()
    window.more_filters.click()
    gui.QApplication.processEvents()
    box = window.checklist
    text = box.detail.toPlainText()
    assert text.index("확인 이유") < text.index("교과학습발달상황")
    assert box.detail.verticalScrollBar().value() == 0
    assert box.table.horizontalScrollBar().maximum() == 0
    assert window.steps[1].isEnabled() and not window.steps[2].isEnabled()


def test_local_review_through_copy_and_report(window, gui, tmp_path, monkeypatch):
    """Drive real workers and writers. Only the file picker and desktop services are isolated."""
    from zipfile import ZipFile
    from openpyxl import load_workbook
    from PySide6.QtTest import QTest
    from saenggibu_checker import pipeline
    from saenggibu_checker.settings import AppSettings

    monkeypatch.setattr(pipeline, "detect_hancom_user_dictionaries", lambda: {})
    monkeypatch.setattr(pipeline, "load_app_settings", AppSettings.defaults)
    monkeypatch.setattr(gui, "cleanup_scan_temp", pipeline.cleanup_scan_temp)
    source = document(tmp_path, [["5학년 2반"]], [
        ["번호", "성명", "교과학습발달상황"],
        ["7", "한서윤", "과학: 싹이 난 씨앗의 갯수를 표에 기록함. 모듬 친구들과 실험 결과를 비교함."],
        ["12", "이지후", "국어: 인물의 행동에 관한 자신의 생각을 뚜렷히 밝힘."],
    ])
    original = source.read_bytes()

    def wait_idle():
        for _ in range(1500):
            if not window._busy():
                return
            QTest.qWait(20)
        window._shutdown()
        raise AssertionError("Local workflow did not finish")

    window.show()
    window.drop_zone.files_dropped.emit([source])
    window.chk_local_only.click()
    window.btn_scan.click()
    wait_idle()
    assert window.overview_link.isChecked()
    box = window.checklist
    item = next(line.issue for line in box.model.lines if line.cells[3] == "모듬")
    box.reveal(item)
    box.open_student.click()
    student = window.student_view
    assert student.current() is item and not item.selected
    assert student.source.extraSelections()[-1].cursor.selectedText() == "모듬"
    student.save.click()
    assert item.selected
    student.back.click()
    window.review_search.setText("한서윤")
    estimates, warnings = window._save_estimates()
    assert not warnings and estimates[0].corrections == 3 and estimates[0].outside == 1
    monkeypatch.setattr(gui.SavePreviewDialog, "exec", lambda _: gui.QDialog.DialogCode.Accepted)
    window.btn_apply.click()
    wait_idle()
    assert window.steps[2].isChecked()
    assert window.btn_open_hwpx.isEnabled() and window.btn_open_xlsx.isEnabled()
    result, = window._last_results
    opened = []
    monkeypatch.setattr(window, "_safe_startfile", opened.append)
    window.btn_open_hwpx.click()
    assert opened == [result.output_hwpx_path] and opened[0] != source
    assert result.count_track_changed == 3 and window.result_counts[0].text() == "3건"
    assert result.output_hwpx_path != source and source.read_bytes() == original
    with ZipFile(result.output_hwpx_path) as archive:
        assert archive.testzip() is None
        xml = archive.read("Contents/section0.xml").decode("utf-8")
        assert xml.count("insertBegin") == xml.count("deleteBegin") == 3
        assert "모둠" in xml and "개수를" in xml and "뚜렷이" in xml
    workbook = load_workbook(result.xlsx_report_path, read_only=True)
    try:
        assert any("모둠" in row and "수정표시" in row for row in workbook["맞춤법 오탈자"].values)
    finally:
        workbook.close()
