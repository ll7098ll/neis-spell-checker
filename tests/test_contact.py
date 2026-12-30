"""Contact actions use test doubles for desktop services and the clipboard."""
from types import SimpleNamespace

import pytest

from test_gui_review import gui, window
from saenggibu_checker import __version__


def _button(parent, caption):
    from PySide6.QtWidgets import QPushButton

    found, = [b for b in parent.findChildren(QPushButton)
              if caption in (b.text(), b.accessibleName())]
    return found


@pytest.mark.parametrize("name,action,address", [
    ("이메일", "메일 쓰기", "ll7098ll@bonggokcho.com"),
    ("GitHub 공개 문의", "이슈 열기", "https://github.com/ll7098ll/neis-spell-checker/issues"),
    ("GitHub 프로필", "프로필 열기", "https://github.com/ll7098ll"),
])
def test_contact_destinations_are_static_and_opt_in(window, gui, monkeypatch, name, action, address):
    from saenggibu_checker import contact

    opened, copied = [], []
    monkeypatch.setattr(contact.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
    monkeypatch.setattr(contact.QApplication, "clipboard", lambda: SimpleNamespace(setText=copied.append))
    dialog = contact.ContactDialog(window)
    dialog.show()
    gui.QApplication.processEvents()
    try:
        labels = [label.text() for label in dialog.findChildren(gui.QLabel)]
        assert address in labels and any(__version__ in label for label in labels)
        assert not opened and not copied
        _button(dialog, f"{name} 주소 복사").click()
        assert copied == [address] and not opened
        _button(dialog, action).click()
        assert opened == [("mailto:" if name == "이메일" else "") + address]
        assert copied == [address]
    finally:
        dialog.close()


def test_unavailable_mail_handler_offers_copy(window, monkeypatch):
    from saenggibu_checker import contact

    monkeypatch.setattr(contact.QDesktopServices, "openUrl", lambda _: False)
    dialog = contact.ContactDialog(window)
    _button(dialog, "메일 쓰기").click()
    assert "열 수 없습니다" in dialog.status.text()
    assert "복사" in dialog.status.text()
    dialog.close()


def test_access_from_header_and_help(window, gui, monkeypatch):
    visited = []

    def inspect(dialog):
        if isinstance(dialog, gui.ContactDialog):
            visited.append("contact")
        else:
            visited.append("help")
            body = dialog.findChild(gui.QTextBrowser).toPlainText()
            assert "ll7098ll@bonggokcho.com" in body and "https://github.com/ll7098ll" in body
            _button(dialog, "문의").click()
        return gui.QDialog.DialogCode.Accepted

    monkeypatch.setattr(gui.QDialog, "exec", inspect)
    window.contact_button.click()
    window.help_button.click()
    assert visited == ["contact", "help", "contact"]


def test_contact_fits_next_to_finish_at_all_widths(window, gui, tmp_path):
    source = tmp_path / "sample.hwpx"
    source.touch()
    window._add_files([source])
    window.show()
    for width in (940, 1040, 1150, 1220):
        window.resize(width, 680)
        gui.QApplication.processEvents()
        buttons = [*window.steps, window.env_lbl, window.btn_settings,
                   window.help_button, window.contact_button, window.btn_finish]
        assert all(b.isVisible() and b.width() >= b.minimumSizeHint().width() for b in buttons)
        assert all(a.geometry().right() < b.x() for a, b in zip(buttons, buttons[1:]))
        assert window.contact_button.text() == "문의" and not window.contact_button.icon().isNull()
        assert window.help_button.shortcut().toString() == "F1"
        assert window.btn_finish.geometry().right() < window.width()
