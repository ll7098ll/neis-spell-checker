"""Student and class views use the same in-memory draft and review state."""

from dataclasses import replace

from test_gui_review import gui, sample, window


def test_cross_view_drafts_are_separate_from_saved_decisions(gui, window, tmp_path):
    scan = sample(tmp_path / "학생.hwpx")
    first, other = scan.spell_issues
    first.selected = False
    window._on_all_scanned([scan], [])
    window.show()
    gui.QApplication.processEvents()
    overview, student = window.checklist, window.student_view
    overview.replacement.setEditText("목록에서 작성")
    window.student_link.click()
    assert student.replacement.currentText() == "목록에서 작성"
    student.replacement.setEditText("학생별 초안")
    student.done.click()
    assert not first.selected and first.reviewed and first.selected_replacement == "변경"
    assert student.focus_issue(other)
    assert student.replacement.currentText() == other.selected_replacement
    student.replacement.setEditText("")
    assert student.focus_issue(first)
    student.back.click()
    assert overview.replacement.currentText() == "학생별 초안"
    window.student_link.click()
    student.save.click()
    assert first.selected and first.reviewed and first.selected_replacement == "학생별 초안"
    assert overview.replacement.currentText() == "학생별 초안"
    assert student.focus_issue(other) and student.replacement.currentText() == ""
    student.discard.click()
    assert not student.has_drafts() and not overview.has_drafts()
    assert student.replacement.currentText() == other.selected_replacement
    student.replacement.setEditText("저장하지 않은 교정어")
    window._clear_review()
    assert not student.has_drafts() and not student.replacement.currentText()


def test_student_width_and_comparison_use_same_highlighted_text(gui, window, tmp_path):
    from saenggibu_checker.review_widgets import PRIORITIES

    scan = sample(tmp_path / "비교.hwpx")
    window._on_all_scanned([scan], [])
    window.resize(940, 680)
    window.show()
    window.student_link.click()
    gui.QApplication.processEvents()
    student, groups = window.student_view, window.duplicate_view
    assert not student.roster.isVisible() and student.toggle_roster.isVisible()
    student.toggle_roster.click()
    assert student.roster.isVisible()
    assert student.focus_issue(scan.local_rule_issues[1])
    selected = student.source.extraSelections()[-1]
    assert selected.cursor.selectedText() == "앞말"
    assert selected.format.fontUnderline()
    assert selected.format.foreground().color().name().upper() == PRIORITIES[2][0]
    student.compare_button.click()
    gui.QApplication.processEvents()
    assert groups.pair.orientation() == gui.Qt.Orientation.Vertical
    window.resize(1220, 840)
    gui.QApplication.processEvents()
    assert groups.pair.orientation() == gui.Qt.Orientation.Horizontal
    for editor in (groups.source, groups.second):
        assert editor.extraSelections()[-1].cursor.selectedText() == "앞말"
        assert editor.extraSelections()[-1].format.fontUnderline()
    window.student_link.click()
    gui.QApplication.processEvents()
    assert student.roster.isVisible() and not student.toggle_roster.isVisible()
    assert student.current() is scan.local_rule_issues[1]


def test_overlapping_source_click_chooses_exact_item(gui, window, tmp_path):
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest

    scan = sample(tmp_path / "위치.hwpx")
    original = scan.spell_issues[0]
    second = replace(original, issue_id="other", selected=False)
    scan.spell_issues.append(second)
    window._on_all_scanned([scan], [])
    window.show()
    window.student_link.click()
    gui.QApplication.processEvents()
    student = window.student_view
    reader = student.source
    cursor = QTextCursor(reader.document())
    start = next(a for a, _, item in reader.targets if item is original)
    cursor.setPosition(start + 1)
    QTest.mouseClick(reader.viewport(), gui.Qt.MouseButton.LeftButton, pos=reader.cursorRect(cursor).center())
    menu = reader._chooser
    assert len(menu.actions()) == 2
    next(a for a in menu.actions() if "other" in a.text()).trigger()
    assert student.current() is second and not second.selected and not second.reviewed
    assert original.selected and not original.reviewed
    window._clear_review()
    assert not reader.targets and not reader.labels and reader._chooser is None
