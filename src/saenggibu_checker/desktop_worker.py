"""Run Hancom on a non-interactive Windows desktop owned by one local worker.

Only the worker and its COM server use that desktop. Never switch the user's
desktop or attempt to activate/deactivate their applications. The data channel
is a pair of local pipe handles, not a file or a listening service.
"""
from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import uuid

from . import scan_wire

ENTRY = "--neis-spell-worker"
_PREFIX = "NEISSpell-"
_creation_lock = threading.Lock()
_scan_lock = threading.Lock()
_next_start = 0.0


def _wait_start_slot(cancel):
    # Some releases contend for their spell dictionary during simultaneous
    # initialization, returning an immediate empty completion on one desktop.
    global _next_start
    with _scan_lock:
        delay = _next_start - time.monotonic()
        if delay > 0:
            if cancel is None:
                time.sleep(delay)
            elif cancel.wait(delay):
                return False
        _next_start = time.monotonic() + 0.8
        return True


def _verified_scan(engine, request, progress, cancel):
    """Use an extra paragraph in the disposable staging text to detect early exits."""
    from .models import CellRecord
    # Never insert in a user's file. The extra paragraph has no HWPX coordinates,
    # isn't passed to local checks, and is stripped before results leave this process.
    sample = "맟춤법이 틀렷습니다."
    extended = request.copy()
    rows = request["staged_entries"]
    first = request["chunk_offset"]
    marker = first + len(rows)
    prefix = [(CellRecord("", text), text) for text in extended.pop("context_lines", ())]
    extended["staged_entries"] = [*prefix, *rows, (CellRecord("", sample), sample)]
    extended["chunk_offset"] = first - len(prefix)
    extended["chunk_dup_ranks"] = [*([0] * len(prefix)), *request["chunk_dup_ranks"], 0]
    if extended.get("stitched_slice") is not None:
        extended["stitched_slice"] = [None] * len(prefix) + extended["stitched_slice"]
    issues, warnings, cancelled = engine.scan_staged_entries(
        **extended, progress_cb=progress, cancel_event=cancel,
    )
    complete = any(i.staged_para_idx == marker and i.original_word and i.original_word in sample for i in issues)
    if not complete and not cancelled:
        warnings.append("한글이 마지막 검사 문단까지 도달했는지 확인하지 못했습니다.")
    if not cancelled and any(not first - len(prefix) <= i.staged_para_idx <= marker for i in issues):
        warnings.append("한글이 반환한 문단 위치를 확인하지 못했습니다.")
    return [i for i in issues if first <= i.staged_para_idx < marker], warnings, cancelled


class WorkerUnavailable(RuntimeError):
    pass


def _desktop_name(thread_id: int) -> str:
    import win32service
    return win32service.GetUserObjectInformation(win32service.GetThreadDesktop(thread_id), 2)


def _verify_window(hwnd: int, desktop: str, pid: int) -> None:
    import win32process
    thread, process = win32process.GetWindowThreadProcessId(hwnd)
    if not pid or process != pid or _desktop_name(thread) != desktop:
        raise WorkerUnavailable("한글 전용 작업 공간을 확인하지 못했습니다.")


def _command(name: str, handle: int, role: str):
    argv = [sys.executable]
    env = None
    if not getattr(sys, "frozen", False):
        argv.extend(["-B", "-m", "saenggibu_checker.desktop_worker"])
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1]) + os.pathsep + env.get("PYTHONPATH", "")
    return [*argv, ENTRY, name, str(handle), role], env


class DesktopWorker:
    """One dedicated process. Send/receive is serialized by the scan scheduler."""

    def __init__(self, role="com"):
        self.role = role
        self.start_cancel = None
        self.name = _PREFIX + uuid.uuid4().hex
        self.channel = self.desktop = self.process = None
        self.hwp_pid = 0
        self.version = ""
        self.healthy = False

    def start(self):
        import win32service
        import win32process
        from multiprocessing.connection import Pipe

        # CREATEWINDOW, CREATEMENU, ENUMERATE, READOBJECTS, WRITEOBJECTS.
        # No DESKTOP_SWITCHDESKTOP permission is requested.
        self.desktop = win32service.CreateDesktop(self.name, 0, 0x00C7, None)
        try:
            self.channel, child = Pipe(duplex=True)
            with child, _creation_lock:
                info = win32process.STARTUPINFO()
                info.lpDesktop = self.name
                argv, env = _command(self.name, child.fileno(), self.role)
                os.set_handle_inheritable(child.fileno(), True)
                try:
                    self.process, thread, _, _ = win32process.CreateProcess(
                        sys.executable, subprocess.list2cmdline(argv), None, None, True,
                        subprocess.CREATE_NO_WINDOW, env, None, info,
                    )
                    thread.Close()
                finally:
                    os.set_handle_inheritable(child.fileno(), False)
            deadline = time.monotonic() + 50
            while not self.channel.poll(0.1):
                if self.start_cancel and self.start_cancel.is_set():
                    raise WorkerUnavailable("사용자가 한글 준비를 취소했습니다.")
                if time.monotonic() >= deadline:
                    raise WorkerUnavailable("한글 전용 작업 공간 준비 시간이 초과됐습니다.")
            packet = self._receive()
            if len(packet) != 4 or packet[0] != "ready" or packet[1] != self.name:
                raise WorkerUnavailable("한글 전용 작업 공간에 연결하지 못했습니다.")
            self.hwp_pid, self.version = packet[2:]
            if self.role == "com" and not self.hwp_pid:
                raise WorkerUnavailable("한글 전용 프로세스를 확인하지 못했습니다.")
            self.healthy = True
            return self
        except BaseException:
            self.close()
            raise

    def _send(self, packet):
        self.channel.send_bytes(scan_wire.encode(packet))

    def _receive(self):
        return scan_wire.decode(self.channel.recv_bytes())

    def scan(self, payload, progress, cancel):
        if not self.healthy:
            raise WorkerUnavailable("검사 연결이 종료됐습니다.")
        if cancel and cancel.is_set():
            return [], [], True
        try:
            if self.role == "com" and not _wait_start_slot(cancel):
                return [], [], True
            self._send(("scan", payload))
            cancelled_at = None
            last_update = time.monotonic()
            while True:
                now = time.monotonic()
                if cancel and cancel.is_set() and cancelled_at is None:
                    self._send(("cancel",))
                    cancelled_at = now
                if (cancelled_at is not None and now - cancelled_at > 20) or now - last_update > 180:
                    raise WorkerUnavailable("한글 맞춤법 검사가 응답하지 않습니다.")
                if not self.channel.poll(0.1):
                    continue
                packet = self._receive()
                last_update = time.monotonic()
                if packet[0] == "progress":
                    if progress:
                        progress(*packet[1:])
                elif packet[0] == "done":
                    return packet[1]
                else:
                    raise WorkerUnavailable("한글에서 검사 구간을 완료하지 못했습니다.")
        except Exception as exc:
            self.healthy = False
            raise WorkerUnavailable("한글 검사 연결을 확인하지 못했습니다.") from exc

    def close(self):
        self.healthy = False
        if self.channel is not None:
            try:
                self._send(("close",))
            except (OSError, EOFError):
                pass
            self.channel.close()
            self.channel = None
        if self.process is not None:
            import win32event
            outcome = win32event.WaitForSingleObject(self.process, 8000)
            if outcome == win32event.WAIT_TIMEOUT:
                # On cancellation the COM server can still be initializing.
                # Its input pipe is closed. Let it leave through the owned
                # engine context rather than terminating an unrelated Hwp.exe.
                import logging
                logging.getLogger(__name__).warning("한글 전용 작업 공간에서 종료를 기다리고 있습니다.")
                win32event.WaitForSingleObject(self.process, 15000)
            self.process.Close()
            self.process = None
        if self.desktop is not None:
            self.desktop.CloseDesktop()
            self.desktop = None


def _listen(channel, requests, cancel):
    try:
        while True:
            packet = scan_wire.decode(channel.recv_bytes())
            if packet[0] == "scan":
                cancel.clear()
                requests.put(packet[1])
            elif packet[0] == "cancel":
                cancel.set()
            else:
                return
    except (EOFError, OSError, ValueError):
        pass
    finally:
        cancel.set()
        requests.put(None)


def worker_entry(args: list[str]) -> int:
    import win32api
    from multiprocessing.connection import PipeConnection

    if len(args) != 4 or args[0] != ENTRY or args[3] not in ("com", "nocom"):
        return 2
    _, desktop, handle, role = args
    if not desktop.startswith(_PREFIX) or _desktop_name(win32api.GetCurrentThreadId()) != desktop:
        return 2
    # Do not propagate a communication handle to Hancom itself.
    os.set_handle_inheritable(int(handle), False)
    with PipeConnection(int(handle)) as channel:
        def send(*values):
            channel.send_bytes(scan_wire.encode(values))

        requests = queue.Queue()
        cancelled = threading.Event()
        listener = threading.Thread(target=_listen, args=(channel, requests, cancelled), daemon=True)
        listener.start()
        try:
            with ExitStack() as stack:
                if role == "com":
                    from .hwp_engine import HancomSpellEngine
                    engine = stack.enter_context(HancomSpellEngine())
                    _verify_window(engine._frame_hwnd, desktop, engine._target_pid)
                    # The desktop is already isolated. Never observe foreground
                    # changes or request focus on the interactive desktop.
                    engine._stealth = False
                    send("ready", desktop, engine._target_pid, engine.hwp_version)
                else:
                    from .security import detect_hancom_installation
                    from .nocom_engine import NoComHancomEngine
                    installation = detect_hancom_installation()
                    path = installation.get("exe_path")
                    if not path or not Path(path).is_file():
                        return 3
                    engine = stack.enter_context(NoComHancomEngine(path, stealth=True))
                    engine.private_desktop = desktop
                    send("ready", desktop, 0, engine.hwp_version)

                while True:
                    request = requests.get()
                    if request is None:
                        break
                    def report(p, msg):
                        send("progress", p, msg)

                    if role == "com":
                        result = _verified_scan(engine, request, report, cancelled)
                    else:
                        result = engine.scan_stitched_document(
                            **request, progress_cb=report, cancel_event=cancelled,
                        )
                    send("done", result)
        except Exception:
            try:
                send("failed")
            except (OSError, EOFError):
                pass
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(worker_entry(sys.argv[1:]))
