"""Overview navigation and source-specific decisions using the offline GUI fixtures."""

from dataclasses import replace

from test_gui_review import gui, sample, window


def test_inline_context_is_the_verified_sentence_not_another_occurrence(window, tmp_path):
    scan = sample(tmp_path / "반.hwpx")
    raw = "먼저 앞말을 확인함. 나중에 앞말을 적음. 다음 문장도 읽음."
    rec, paragraph, rule = scan.records[0], scan.staged_paragraphs[0], scan.local_rule_issues[0]
    rec.text = paragraph.virtual_text = paragraph.segments[0].orig_para_text = raw
    paragraph.segments[0].virtual_end = len(raw)
    rule.char_start = raw.rindex("앞말")
    rule.char_end = rule.char_start + 2
    typo = scan.spell_issues[0]
    typo.context = "정확한 위치가 없는 문맥"
    window._on_all_scanned([scan], [])
    model = window.checklist.model
    assert model.lines[model.positions[id(rule)]].excerpt == ("나중에 ", "앞말", "을 적음.")
    missing = model.lines[model.positions[id(typo)]]
    assert missing.excerpt == ("", "", typo.context)
    assert missing.reason == typo.help_text and missing.cells[4] == typo.selected_replacement


def test_drafts_are_shared_across_views_and_cleared_at_session_end(window, gui, tmp_path):
    left, right = [sample(tmp_path / folder / "반.hwpx") for folder in ("가", "나")]
    first, other = left.spell_issues[0], right.spell_issues[0]
    window._on_all_scanned([left, right], [])
    window.show()
    gui.QApplication.processEvents()
    box, student = window.checklist, window.student_view
    box.reveal(first)
    box.replacement.setEditText("첫 초안")
    box.reveal(other)
    assert box.has_drafts() and not box.pending_edit()
    box.reveal(first)
    assert box.replacement.currentText() == "첫 초안"
    box.open_student.click()
    assert student.current() is first and student.replacement.currentText() == "첫 초안"
    student.replacement.setEditText("같은 항목의 새 초안")
    window.review_views.setCurrentWidget(box)
    assert box.pending_edit() and box.replacement.currentText() == "같은 항목의 새 초안"
    assert first.selected_replacement == other.selected_replacement == "변경"
    box.save.click()
    assert not student.drafts and not box.has_drafts()
    assert first.selected_replacement == "같은 항목의 새 초안" and other.selected_replacement == "변경"
    box.replacement.setEditText("미저장")
    window._clear_review()
    assert not box.has_drafts() and not box.replacement.currentText()


def test_overview_follows_pending_items_without_changing_selection(window, gui, tmp_path):
    from PySide6.QtTest import QTest

    scan = sample(tmp_path / "확인.hwpx")
    first, other = scan.spell_issues
    other.selected = False
    window._on_all_scanned([scan], [])
    window.show()
    gui.QApplication.processEvents()
    box = window.checklist
    window.flt_status.setCurrentIndex(window.flt_status.findData("todo"))
    box.table.setFocus()
    QTest.keyClick(box.table, gui.Qt.Key.Key_F6)
    QTest.qWait(200)
    assert box._item is other and not first.reviewed
    QTest.keyClick(box.table, gui.Qt.Key.Key_Return, gui.Qt.KeyboardModifier.ControlModifier)
    QTest.qWait(200)
    assert other.reviewed and not other.selected
    assert box._item is scan.local_rule_issues[1] and not box._item.reviewed
    box.compare.click()
    assert window.duplicate_view.current() is scan.local_rule_issues[1]


def test_switching_views_preserves_scrolled_row_and_adapts_to_window(window, gui, tmp_path):
    scan = sample(tmp_path / "화면.hwpx")
    scan.spell_issues.extend(replace(scan.spell_issues[0], issue_id=f"S{i}") for i in range(3, 42))
    window._on_all_scanned([scan], [])
    window.resize(1220, 840)
    window.show()
    gui.QApplication.processEvents()
    box = window.checklist
    assert box.split.orientation() == gui.Qt.Orientation.Horizontal
    target = scan.spell_issues[-4]
    box.reveal(target)
    scroll = box.table.verticalScrollBar().value()
    assert scroll > 0
    box.open_student.click()
    assert window.student_view.current() is target
    window.student_view.focus_issue(scan.spell_issues[0])
    window.review_views.setCurrentWidget(box)
    gui.QApplication.processEvents()
    assert box.table.verticalScrollBar().value() == scroll and box._item is target
    window.resize(940, 680)
    gui.QApplication.processEvents()
    assert box.split.orientation() == gui.Qt.Orientation.Vertical
    assert box.table.horizontalScrollBar().maximum() == 0
