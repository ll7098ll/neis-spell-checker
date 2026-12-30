"""Standalone Windows GUI executable entrypoint (single-file portable app)."""

from __future__ import annotations

import os
import sys


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] == "--neis-spell-worker":
        from saenggibu_checker.desktop_worker import worker_entry
        return worker_entry(args)
    if args and args[0] == "--self-test-gui":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from saenggibu_checker.gui import MainWindow, configure_desktop

        app = QApplication(sys.argv)
        configure_desktop(app)
        win = MainWindow(skip_initial_setup=True)
        # Exercise real layout and painting, even on a Windows desktop in use.
        win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        win.show()
        app.processEvents()
        rendered = not win.grab().isNull() and not win.windowIcon().isNull()
        win.close()
        app.processEvents()
        return 0 if rendered else 1

    from saenggibu_checker.gui import main as gui_main

    return gui_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
