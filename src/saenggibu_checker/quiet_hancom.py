"""Keep a dedicated Hancom spell dialog from disturbing the user's desktop."""
from __future__ import annotations

import threading
from contextlib import contextmanager

from .hwp_compat import SPELL_DIALOG_TITLES, SECURITY_POPUP_KEYWORDS, make_window_stealth


# Separate automation windows must never hand desktop focus to each other.
_active_pids: set[int] = set()
_pid_lock = threading.Lock()


def _is_automation(pid: int) -> bool:
    with _pid_lock:
        return pid in _active_pids


def _spell_caption(title: str) -> bool:
    return (any(title.startswith(s) for s in SPELL_DIALOG_TITLES)
            and not any(s in title for s in SECURITY_POPUP_KEYWORDS))


def current_window() -> int:
    try:
        import win32gui
        return win32gui.GetForegroundWindow() or 0
    except Exception:
        return 0


class _SpellWindows:
    """Only handle the known automation frame and its spellchecker dialogs."""

    def __init__(self, pid: int, frame: int, gui, process, previous: int = 0):
        self.pid, self.frame, self.gui, self.process = pid, frame, gui, process
        self.previous = previous
        self.prepared: set[int] = set()
        self.restored = 0
        self.retry = None

    def owner(self, hwnd):
        return self.process.GetWindowThreadProcessId(hwnd)[1] if hwnd else 0

    def poll(self):
        gui = self.gui
        current = gui.GetForegroundWindow()
        current_pid = self.owner(current)
        if current and current_pid != self.pid and not _is_automation(current_pid):
            self.previous = current
        seen: set[int] = set()

        def inspect(hwnd, _):
            try:
                if self.owner(hwnd) != self.pid:
                    return True
                if hwnd != self.frame and not _spell_caption(gui.GetWindowText(hwnd) or ""):
                    return True
                seen.add(hwnd)
                if hwnd not in self.prepared or (
                    gui.IsWindowVisible(hwnd) and gui.GetWindowRect(hwnd)[2] > -16000
                ):
                    make_window_stealth(hwnd)
            except Exception:
                pass  # a short-lived dialog may have just closed
            return True

        gui.EnumWindows(inspect, None)
        self.prepared = seen
        # Never activate an arbitrary window. Only undo focus taken by our
        # own spell dialog if the user hasn't already switched elsewhere.
        if current not in seen:
            self.restored = 0
        elif (self.previous and self.restored != current
              and gui.IsWindow(self.previous) and gui.IsWindowVisible(self.previous)
              and self.owner(self.previous) != self.pid and not _is_automation(self.owner(self.previous))
              and self.owner(current) == self.pid and gui.GetForegroundWindow() == current):
            self.restored = current
            try:
                gui.SetForegroundWindow(self.previous)
            except Exception:
                # A background process may not be allowed to activate a window.
                # Restore only the exact preceding window, at most once per change.
                if self.retry is not None:
                    self.retry(current, self.previous, self.owner(self.previous))

    def restore(self, current, previous, previous_pid, stop):
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            target = auto.ControlFromHandle(previous)
            gui = self.gui
            if (target and target.NativeWindowHandle == previous
                    and not stop.is_set() and self.previous == previous
                    and current in self.prepared and self.owner(current) == self.pid
                    and self.owner(previous) == previous_pid and not _is_automation(previous_pid)
                    and gui.IsWindowVisible(previous)
                    and not gui.IsIconic(previous) and gui.GetForegroundWindow() == current):
                target.SetFocus()


@contextmanager
def quiet_spell_windows(pid: int | None, frame: int, *, enabled: bool, previous: int = 0):
    """Observe only during spelling, never while opening or approving files."""
    if not enabled or not pid:
        yield
        return
    with _pid_lock:
        _active_pids.add(pid)
    try:
        with _monitor_dialogs(pid, frame, previous):
            yield
    finally:
        with _pid_lock:
            _active_pids.discard(pid)


@contextmanager
def _monitor_dialogs(pid: int, frame: int, previous: int):
    import win32gui
    import win32process
    monitor = _SpellWindows(pid, frame, win32gui, win32process, previous)
    ready, stop = threading.Event(), threading.Event()

    # The accessibility provider may take a moment to respond. Keep monitoring
    # new dialogs independently, without queuing stale focus changes.
    pending = threading.Event()
    request = None

    def retry(hwnd, previous, previous_pid):
        nonlocal request
        request = (hwnd, previous, previous_pid)
        pending.set()

    def restore():
        while True:
            pending.wait()
            pending.clear()
            if stop.is_set():
                return
            try:
                monitor.restore(*request, stop)
            except Exception:
                pass

    monitor.retry = retry
    focus = threading.Thread(target=restore, name="HancomReturnFocus", daemon=True)
    focus.start()

    def run():
        turns = 0
        while not stop.is_set():
            try:
                monitor.poll()
            except Exception:
                pass
            ready.set()
            turns += 1
            stop.wait(0.004 if turns < 200 else 0.025)

    watcher = threading.Thread(target=run, name="HancomSpellWindows", daemon=True)
    watcher.start()
    try:
        ready.wait(0.2)
        yield
    finally:
        stop.set()
        pending.set()
        watcher.join(timeout=1.0)
        focus.join(timeout=0.3)
