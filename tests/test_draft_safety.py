"""Uncommitted replacement text belongs to the current review session."""

import pytest

from test_gui_review import gui, sample, window


@pytest.fixture
def drafts(window, tmp_path):
    path = tmp_path / "원본.hwpx"
    path.touch()
    window._add_files([path])
    scan = sample(path)
    window._on_all_scanned([scan], [])
    window.checklist.replacement.setEditText("검토 중")
    window.review_search.setText("2")
    assert window.student_view.drafts == {id(scan.spell_issues[0]): "검토 중"}
    return scan


@pytest.fixture
def prompts(gui, monkeypatch):
    messages = []
    buttons = gui.QMessageBox.StandardButton

    def question(parent, title, text, choices, default):
        assert default == buttons.No
        messages.append(text)
        return buttons.No if len(messages) == 1 else buttons.Yes

    monkeypatch.setattr(gui.QMessageBox, "question", question)
    return messages


@pytest.mark.parametrize("action", ["add", "remove", "clear", "finish"])
def test_queue_changes_confirm_before_mutation_once(window, drafts, prompts, tmp_path, action):
    window.steps[0].click()
    window.file_list.setCurrentRow(0)
    window.out_dir_edit.setText(str(tmp_path))
    paths = [tmp_path / "추가.hwpx", tmp_path / "추가2.hwpx"]
    for path in paths:
        path.touch()
    window._add_files([drafts.source_path])
    assert not prompts
    change = {
        "add": lambda: window._add_files([drafts.source_path, *paths]),
        "remove": window.btn_remove_files.click,
        "clear": window.btn_clear_files.click,
        "finish": window.btn_finish.click,
    }[action]
    change()
    assert len(prompts) == 1 and "저장하지 않은 교정어 1건" in prompts[0]
    assert window._files == [drafts.source_path] and window.file_list.count() == 1
    assert window.out_dir_edit.text() == str(tmp_path)
    assert window.student_view.drafts == {id(drafts.spell_issues[0]): "검토 중"}
    change()
    assert len(prompts) == 2 and not window.student_view.drafts
    assert window._files == ([drafts.source_path, *paths] if action == "add" else [])
    assert window.file_list.count() == len(window._files)
    assert not window._scans


def test_close_can_be_cancelled_and_saved_draft_needs_no_confirmation(window, drafts, prompts):
    window.show()
    try:
        assert not window.close() and window.isVisible()
        assert len(prompts) == 1 and "저장하지 않은 교정어 1건" in prompts[0]
        window.review_search.clear()
        window.checklist.reveal(drafts.spell_issues[0])
        assert window.checklist.replacement.currentText() == "검토 중"
        window.checklist.save.click()
        assert drafts.spell_issues[0].selected_replacement == "검토 중"
        assert window.close() and len(prompts) == 1
    finally:
        window.hide()


def test_close_with_draft_requires_explicit_confirmation(window, drafts, prompts):
    window.show()
    try:
        assert not window.close()
        assert window.close() and len(prompts) == 2
        assert not window.isVisible() and not window._scans
    finally:
        window.hide()


def test_rescan_and_save_explain_unsaved_values(window, gui, drafts, monkeypatch):
    messages = []
    monkeypatch.setattr(gui.QMessageBox, "exec", lambda box: messages.append(box.text()))
    window._offer_rescan()
    assert len(messages) == 1
    assert "저장하지 않은 교정어 1건" in messages[0] and "저장한 교정어" in messages[0]

    def inspect(dialog):
        text = " ".join(label.text() for label in dialog.findChildren(gui.QLabel))
        assert "저장하지 않은 교정어 1건" in text and "편집 전 값" in text
        return gui.QDialog.DialogCode.Rejected

    monkeypatch.setattr(gui.SavePreviewDialog, "exec", inspect)
    assert not window._confirm_apply()
    assert drafts.spell_issues[0].selected_replacement == "변경"
    assert window.student_view.drafts == {id(drafts.spell_issues[0]): "검토 중"}
