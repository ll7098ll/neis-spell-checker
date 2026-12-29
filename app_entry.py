"""Standalone Windows GUI executable entrypoint (single-file portable app)."""

from __future__ import annotations

import os
import sys


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] == "--self-test-gui":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from saenggibu_checker.gui import MainWindow

        app = QApplication(sys.argv)
        win = MainWindow(skip_initial_setup=True)
        win.close()
        app.processEvents()
        return 0

    from saenggibu_checker.gui import main as gui_main

    return gui_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
