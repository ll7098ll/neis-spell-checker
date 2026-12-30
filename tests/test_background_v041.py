"""Regression checks for unattended Hancom scans, without launching Hancom."""
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event, get_ident
from types import SimpleNamespace

import pytest

from saenggibu_checker import hwp_engine as he, quiet_hancom as quiet
from saenggibu_checker.models import (
    CellRecord, CheckOptions, IssueKind, SpellIssue, StitchedParagraph,
)
from saenggibu_checker.settings import AppSettings
from saenggibu_checker.spacing_filter import review_hancom_suggestions


def _issue(before, after, **kwargs):
    return SpellIssue(1, before, [after], after, "", "", "", **kwargs)


def test_only_confirmed_corrections_and_true_whitespace_stay_checked():
    wrong = _issue("띄어쓰기를 지키려", "띄어쓰기를 시키려")
    style = _issue("함께 활동함", "함께 활동을 함", source_detector="한글 맞춤법(호환)")
    confirmed = _issue("틀렷습니다", "틀렸습니다", rule_id="typo")
    spacing = _issue("두  칸", "두 칸", kind=IssueKind.OBVIOUS_SPACING)
    local = _issue("밭에서", "밭에서만", source_detector="로컬 문법·조사 검사")
    review_hancom_suggestions([wrong, style, confirmed, spacing, local])
    assert not wrong.selected and wrong.kind is IssueKind.REVIEW_SPELLING
    assert wrong.suggestions == ["띄어쓰기를 시키려"]
    assert not style.selected and style.kind is IssueKind.STYLE_ADVISORY
    assert all(item.selected for item in (confirmed, spacing, local))


def test_extended_and_near_comparisons_are_independent():
    assert AppSettings.defaults().check_extended_duplicates
    assert not AppSettings.defaults().check_near_duplicates
    old = AppSettings.from_dict({"version": 5, "check_extended_duplicates": False})
    assert not old.check_extended_duplicates and not old.check_near_duplicates
    old.check_near_duplicates = True
    saved = AppSettings.from_dict(old.to_dict())
    assert not saved.check_extended_duplicates and saved.check_near_duplicates


def test_focus_guard_ignores_external_windows_security_prompts_and_user_changes(monkeypatch):
    requested, hidden = [], []
    state = SimpleNamespace(active=9, switch=False)
    titles = {1: "한글", 2: "맞춤법 검사/교정", 3: "맞춤법 접근 허용", 4: "보안 모듈",
              5: "다른 도구", 8: "맞춤법 검사", 9: "편집기"}
    def enum(callback, arg):
        for hwnd in titles:
            callback(hwnd, arg)
        if state.switch:
            state.active = 8

    gui = SimpleNamespace(
        GetForegroundWindow=lambda: state.active, EnumWindows=enum,
        GetWindowText=titles.get, IsWindowVisible=lambda h: True,
        IsWindow=lambda h: h in titles, GetWindowRect=lambda h: (-32000,) * 4,
        SetForegroundWindow=requested.append,
    )
    process = SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, 21 if h < 8 else 64))
    monkeypatch.setattr(quiet, "make_window_stealth", hidden.append)
    monitor = quiet._SpellWindows(21, 1, gui, process)
    monitor.poll()
    assert hidden == [1, 2]
    state.active = 3
    monitor.poll()
    assert not requested
    state.active = 2
    monitor.poll()
    monitor.poll()
    assert requested == [9]
    monkeypatch.setattr(quiet, "_active_pids", {21, 64})
    state.active = 8
    monitor.poll()
    assert monitor.previous == 9
    state.active = 2
    monitor.poll()
    assert requested == [9]
    monkeypatch.setattr(quiet, "_active_pids", {21})
    state.active = 9
    monitor.poll()
    state.active, state.switch = 2, True
    monitor.poll()
    assert requested == [9]


def test_additional_document_cannot_be_cleared_or_closed():
    touched = []
    eng = he.HancomSpellEngine()
    eng._target_pid, eng._spawned_pids = 8, {8}
    eng._hwp = SimpleNamespace(
        XHwpWindows=SimpleNamespace(Count=1), XHwpDocuments=SimpleNamespace(Count=2),
        Clear=lambda flag: touched.append(flag), Quit=lambda: touched.append("quit"),
    )
    with pytest.raises(RuntimeError):
        eng._clear_staging_document()
    eng.close()
    eng.close()
    assert not touched


@pytest.mark.parametrize("mode", ["shared", "isolated", "failed", "cancelled"])
def test_parallel_ownership_retry_order_and_boundary_context(monkeypatch, mode):
    main = he.HancomSpellEngine()
    main._target_pid, main._spawned_pids = 3, {3}
    main.capabilities = replace(main.capabilities, supports_multi_instance=True)
    monkeypatch.setattr(he.os, "cpu_count", lambda: 4)
    text = "가" * 340
    rec = CellRecord("시험", text)
    paragraphs = [StitchedParagraph(text, [], [], rec, str(i)) for i in range(24)]
    calls = []
    cancel = Event()
    barrier = Barrier(2, timeout=5)
    parent_thread = get_ident()

    def start(obj, stealth):
        if mode == "shared":
            raise RuntimeError("기존 창")
        obj._target_pid, obj._spawned_pids = 4, {4}
    def scan(obj, **kw):
        start = kw["chunk_offset"]
        size = len(kw["staged_entries"])
        calls.append((obj._target_pid, start, size))
        assert kw["chunk_dup_ranks"] == list(range(start, start + size))
        assert [s.location_label for s in kw["stitched_slice"]] == [str(i) for i in range(start, start + size)]
        assert (get_ident() == parent_thread) == (obj is main)
        if mode != "shared" and (obj is not main or start == 0):
            barrier.wait()
        if obj is not main:
            if mode == "failed":
                raise RuntimeError("검사 실패")
            if mode == "cancelled":
                cancel.set()
                return [], [], True
        return [_issue("가", "나", staged_para_idx=i, char_start=0, char_end=1)
                for i in range(start, start + size)], [], False

    monkeypatch.setattr(he.HancomSpellEngine, "start", start)
    monkeypatch.setattr(he.HancomSpellEngine, "close", lambda obj: None)
    monkeypatch.setattr(he.HancomSpellEngine, "scan_staged_entries", scan)
    monkeypatch.setattr(he, "detect_extra_obvious_spacing_issues", lambda *a, **kw: [])
    opts = CheckOptions(check_korean_grammar_local=False, check_punctuation_integrity=False)
    found, warnings, stopped = main.scan_document(
        Path("sample.hwpx"), opts, None, [rec], stitched_paragraphs=paragraphs, cancel_event=cancel
    )
    assert not warnings and main.all_tracked_pids() == {3}
    assert stopped == (mode == "cancelled")
    if not stopped:
        assert [i.staged_para_idx for i in found] == list(range(24))
    if mode == "shared":
        assert calls == [(3, 0, 24)]
    else:
        assert (3, 0, 13) in calls and (4, 11, 13) in calls
        assert ((3, 11, 13) in calls) == (mode == "failed")


def test_rules_overlap_hancom_without_moving_com_to_a_pool(monkeypatch, tmp_path):
    from saenggibu_checker import pipeline as pl

    src = tmp_path / "example.hwpx"
    src.write_bytes(b"mock")
    barrier = Barrier(2, timeout=5)
    owner = get_ident()
    engine = he.HancomSpellEngine()

    def local(*a, **kw):
        assert get_ident() != owner
        barrier.wait()
        return [], []

    def hancom(**kw):
        assert get_ident() == owner
        barrier.wait()
        return [], [], False

    monkeypatch.setattr(pl, "has_existing_track_changes", lambda _: False)
    monkeypatch.setattr(pl, "parse_hwpx_structure", lambda *a, **kw: ([], []))
    monkeypatch.setattr(pl, "run_comprehensive_review_rules", local)
    monkeypatch.setattr(engine, "scan_document", hancom)
    scan = pl.scan_document_pipeline(src, engine=engine)
    try:
        assert not scan.cancelled
        assert scan.source_sha256 == scan.working_sha256
    finally:
        pl.cleanup_scan_temp(scan)


def test_nocom_does_not_launch_in_a_user_session(monkeypatch, tmp_path):
    from saenggibu_checker import nocom_engine as nc

    exe = tmp_path / "Hwp.exe"
    exe.touch()
    monkeypatch.setattr(nc, "get_running_hwp_pids", lambda: {33})
    monkeypatch.setattr(nc.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected launch"))
    rec = CellRecord("시험", "한 줄.")
    para = StitchedParagraph(rec.text, [], [], rec, rec.location)
    opts = CheckOptions(check_korean_grammar_local=False, check_punctuation_integrity=False)
    engine = nc.NoComHancomEngine(exe)
    _, warnings, cancelled = engine.scan_stitched_document([para], [rec], opts, None)
    assert not cancelled and any("기존 한글" in text for text in warnings)


def test_pending_focus_return_expires_when_the_user_switches(monkeypatch):
    import uiautomation as auto
    from contextlib import nullcontext

    switched = []
    state = SimpleNamespace(active=2)
    gui = SimpleNamespace(
        GetForegroundWindow=lambda: state.active, IsIconic=lambda h: False,
        IsWindowVisible=lambda h: True,
    )
    process = SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, 21 if h == 2 else 64))
    monitor = quiet._SpellWindows(21, 1, gui, process, previous=9)
    monitor.prepared = {2}
    monkeypatch.setattr(auto, "UIAutomationInitializerInThread", nullcontext)
    monkeypatch.setattr(auto, "ControlFromHandle", lambda h: SimpleNamespace(
        NativeWindowHandle=h, SetFocus=lambda: switched.append(h)
    ))
    stop = Event()
    monitor.restore(2, 9, 64, stop)
    state.active = 10
    monitor.restore(2, 9, 64, stop)
    state.active = 2
    stop.set()
    monitor.restore(2, 9, 64, stop)
    assert switched == [9]
