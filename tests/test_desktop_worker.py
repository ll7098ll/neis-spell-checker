"""Exercise the private desktop protocol without launching any application."""
from threading import Event
from types import SimpleNamespace
import sys

import pytest

from saenggibu_checker import desktop_worker as worker
from saenggibu_checker.models import CellRecord, SpellIssue


def test_staging_probe_is_never_part_of_user_findings():
    row = CellRecord("A", "맟춤법이 틀렷습니다.")
    args = dict(staged_entries=[(row, row.text)], chunk_dup_ranks=[0], chunk_offset=13)
    def scan(**kw):
        assert len(kw["staged_entries"]) == len(kw["chunk_dup_ranks"]) == 2
        assert kw["staged_entries"][1][0] is not row
        return [SpellIssue(1, "맟춤법이", [], "", "", "", "", staged_para_idx=n)
                for n in (13, 14)], [], False

    findings, warnings, cancelled = worker._verified_scan(
        SimpleNamespace(scan_staged_entries=scan), args, None, Event()
    )
    assert [f.staged_para_idx for f in findings] == [13]
    assert len(args["staged_entries"]) == len(args["chunk_dup_ranks"]) == 1
    assert not warnings and not cancelled


def test_context_never_rebinds_prior_students_findings():
    row = CellRecord("target", "체육활동에 참여함.")
    args = dict(staged_entries=[(row, row.text)], chunk_dup_ranks=[4], chunk_offset=10,
                context_lines=["체육 활동을 함.", "체육 활동에 참여함."],
                stitched_slice=["original coordinates"])

    def scan(**kw):
        assert kw["chunk_offset"] == 8
        assert kw["stitched_slice"] == [None, None, "original coordinates"]
        assert kw["chunk_dup_ranks"] == [0, 0, 4, 0]
        return [
            SpellIssue(i, token, [], "", "", "", "", staged_para_idx=i)
            for i, token in ((8, "활동을"), (9, "활동에"), (10, "체육활동에"), (11, "틀렷습니다"))
        ], [], False

    hits, warnings, _ = worker._verified_scan(SimpleNamespace(scan_staged_entries=scan), args, None, Event())
    assert not warnings and [(f.staged_para_idx, f.original_word) for f in hits] == [(10, "체육활동에")]
    assert args["stitched_slice"] == ["original coordinates"]


@pytest.mark.parametrize("cancelled", [True, False])
def test_silent_early_exit_does_not_masquerade_as_no_errors(cancelled):
    args = dict(staged_entries=[(CellRecord("a", "본문"), "본문")], chunk_dup_ranks=[0], chunk_offset=0)
    engine = SimpleNamespace(scan_staged_entries=lambda **kw: ([], [], cancelled))
    issues, warnings, stopped = worker._verified_scan(engine, args, None, Event())
    assert not issues and stopped == cancelled
    assert bool(warnings) == (not cancelled)


def test_wrong_desktop_or_pid_cannot_start_a_scan(monkeypatch):
    monkeypatch.setitem(sys.modules, "win32process",
                        SimpleNamespace(GetWindowThreadProcessId=lambda h: (7, 101)))
    monkeypatch.setattr(worker, "_desktop_name", lambda tid: "workspace-7")
    with pytest.raises(worker.WorkerUnavailable):
        worker._verify_window(100, "Default", 101)
    with pytest.raises(worker.WorkerUnavailable):
        worker._verify_window(100, "workspace-7", 110)
    worker._verify_window(100, "workspace-7", 101)


def test_frozen_entrypoint_has_no_user_data_on_command_line(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    argv, environment = worker._command("desk", 34, "com")
    assert argv == [sys.executable, worker.ENTRY, "desk", "34", "com"]
    assert environment is None


def test_cancellation_reaches_worker_without_keyboard_input():
    channel = SimpleNamespace()
    sent = []
    cancel = Event()
    replies = iter([("progress", 32, "검사"), ("done", ([], [], True))])
    channel.send_bytes = lambda b: sent.append(worker.scan_wire.decode(b))
    channel.recv_bytes = lambda: worker.scan_wire.encode(next(replies))
    channel.poll = lambda delay: True
    proc = worker.DesktopWorker("nocom")
    proc.channel, proc.healthy = channel, True
    assert proc.scan({}, lambda *a: cancel.set(), cancel) == ([], [], True)
    assert sent == [("scan", {}), ("cancel",)]
