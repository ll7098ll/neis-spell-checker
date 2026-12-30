"""Offscreen, synthetic-only worker and review tests. Never launch Hancom."""

import threading
from pathlib import Path

import pytest

from saenggibu_checker.models import CheckResult, IssueKind, ScanResult, SpacingPolicy, SpellIssue
from saenggibu_checker.settings import AppSettings


@pytest.fixture
def ui(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from saenggibu_checker import gui

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected environment, settings or document access")

    for name in ("detect_hancom_installation", "create_best_engine", "save_app_settings",
                 "scan_document_pipeline", "apply_scan_result"):
        monkeypatch.setattr(gui, name, forbidden)
    for name in ("warning", "critical", "information"):
        monkeypatch.setattr(gui.QMessageBox, name, forbidden)
    monkeypatch.setattr(gui, "load_app_settings", AppSettings.defaults)
    monkeypatch.setattr(gui, "cleanup_stale_scan_temps", lambda: 0)
    monkeypatch.setattr(gui, "cleanup_scan_temp", lambda _: None)
    app = gui.QApplication.instance() or gui.QApplication([])
    window = gui.MainWindow()
    yield gui, window, app
    if window._busy():
        window._shutdown()
    window.close()
    app.processEvents()


def _sample(path):
    return ScanResult(path, path.with_name("copy.hwpx"), "dummy", "13", SpacingPolicy.SCHOOL_RELAXED)


def _finish(worker, app):
    assert worker.wait(5000)
    app.processEvents()


def test_mode_guidance_and_local_hwp_preserves_review(ui, tmp_path):
    _, window, _app = ui
    assert not window.chk_local_only.isChecked()
    assert "백그라운드" in window.engine_hint.text()
    hwp = tmp_path / "old.hwp"
    hwp.touch()
    window._add_files([hwp])
    assert window.btn_scan.isEnabled()
    previous = _sample(hwp)
    window._on_all_scanned([previous], [])
    window.chk_local_only.setChecked(True)
    assert not window.btn_scan.isEnabled()
    assert "HWP 1개" in window.engine_hint.text()
    window._start_scan(confirmed=True)
    assert window._scans == [previous]
    window.chk_local_only.setChecked(False)
    assert window.btn_scan.isEnabled()
    window._clear_files()
    pdf = tmp_path / "new.pdf"
    pdf.touch()
    window._add_files([pdf])
    assert "한글 실행 없이" in window.engine_hint.text()


def test_help_and_duplicate_defaults_respect_saved_opt_out(ui, monkeypatch):
    gui, window, _ = ui
    captured = []

    def inspect(dialog):
        captured.append(dialog.findChild(gui.QTextBrowser).toPlainText())
        return gui.QDialog.DialogCode.Accepted

    monkeypatch.setattr(gui.QDialog, "exec", inspect)
    window._show_help()
    assert "현재 결과로 검토" in captured[0] and "표기 확인" in captured[0]
    assert "먼저 보기" in captured[0] and "한글 중단" in captured[0]
    assert "4명 이상" in captured[0] and "꺼 두었다면" in captured[0]
    settings = AppSettings.defaults()
    dialog = gui.SetupRulesDialog(settings)
    check = dialog.optional_rules["check_extended_duplicates"]
    assert check.isChecked() and "4명 이상" in check.text()
    settings.check_extended_duplicates = False
    dialog._load_into_fields(settings)
    assert not check.isChecked() and not dialog._collect_settings().check_extended_duplicates
    dialog.close()


def test_queued_completion_blocks_duplicate_start_and_queue_mutation(ui, monkeypatch, tmp_path):
    gui, window, app = ui
    path = tmp_path / "one.hwpx"
    path.touch()
    window._add_files([path])
    window.chk_local_only.setChecked(True)
    calls = []

    def scan(source_path, engine, **kwargs):
        assert isinstance(engine, gui.LocalOnlyEngine)
        calls.append(source_path)
        return _sample(source_path)

    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    window._start_scan()
    original = window._scan_worker
    assert original.wait(5000)
    # Native execution has stopped but the queued finished event is still pending.
    window._start_scan(confirmed=True)
    window._clear_files()
    assert window._scan_worker is original and window._files == [path]
    app.processEvents()
    assert not window._busy() and calls == [path] and len(window._scans) == 1
    assert window.btn_scan.isEnabled()
    window._start_scan(confirmed=True)
    _finish(window._scan_worker, app)
    assert calls == [path, path] and not window._busy()


@pytest.mark.parametrize("close", [False, True])
def test_stop_or_close_during_scan_discards_late_progress(ui, monkeypatch, tmp_path, close):
    gui, window, app = ui
    files = [tmp_path / f"{i}.hwpx" for i in range(2)]
    for path in files:
        path.touch()
    window._add_files(files)
    window.chk_local_only.setChecked(True)
    started = threading.Event()
    calls, cleaned = [], []

    def scan(source_path, cancel_event, progress_cb, **kwargs):
        calls.append(source_path)
        started.set()
        assert cancel_event.wait(5)
        progress_cb(100, "late progress")
        return _sample(source_path)

    monkeypatch.setattr(gui, "cleanup_scan_temp", lambda s: cleaned.append(s.source_path))
    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    window._start_scan()
    worker = window._scan_worker
    assert started.wait(5)
    if close:
        assert not window.close()
    else:
        window._stop_scan()
    _finish(worker, app)
    assert not window._busy() and 1 <= len(calls) <= 2 and len(calls) == len(set(calls))
    assert set(calls) <= set(files)
    assert "late progress" not in window.status_lbl.text()
    if close:
        assert sorted(cleaned) == sorted(calls) and not window._scans
    else:
        assert window._batch_cancelled and not window.btn_apply.isEnabled()
        assert window.btn_scan.isEnabled() and not window.btn_export_review.isEnabled()


def test_failed_scan_shows_inline_details_without_modal_dialog(ui, monkeypatch, tmp_path):
    gui, window, app = ui
    file = tmp_path / "failed.pdf"
    file.touch()
    window._add_files([file])

    def fail(**kwargs):
        raise ValueError("판독 실패")

    monkeypatch.setattr(gui, "scan_document_pipeline", fail)
    window._start_scan()
    _finish(window._scan_worker, app)
    assert not window.btn_failure_details.isHidden() and "판독 실패" in window._scope
    window._clear_files()
    assert window.btn_failure_details.isHidden() and not window._scope


def test_cancel_while_engine_starts_closes_once_and_skips_document(ui, monkeypatch, tmp_path):
    gui, window, app = ui
    file = tmp_path / "sample.hwp"
    file.touch()
    window._add_files([file])
    entered, release = threading.Event(), threading.Event()
    calls = []

    class Engine:
        def close(self):
            calls.append("closed")

    def engine(options):
        assert options.stealth_background
        entered.set()
        assert release.wait(5)
        return Engine()

    monkeypatch.setattr(gui, "create_best_engine", engine)
    monkeypatch.setattr(gui, "scan_document_pipeline", lambda **kwargs: calls.append("scan"))
    window._start_scan()
    assert entered.wait(5)
    window._stop_scan()
    release.set()
    _finish(window._scan_worker, app)
    assert calls == ["closed"] and window._batch_cancelled
    assert not window._busy() and window.btn_scan.isEnabled()


def test_application_quit_cleans_pending_result_once(ui, monkeypatch, tmp_path):
    gui, window, app = ui
    file = tmp_path / "sample.xlsx"
    file.touch()
    window._add_files([file])
    cleaned = []
    monkeypatch.setattr(gui, "cleanup_scan_temp", lambda s: cleaned.append(s.source_path))
    monkeypatch.setattr(gui, "scan_document_pipeline", lambda **kwargs: _sample(file))
    window._start_scan()
    assert window._scan_worker.wait(5000)
    window._shutdown()
    app.processEvents()
    assert cleaned == [file] and not window._scans and not window._busy()


def test_apply_uses_one_worker_preserves_first_row_and_blocks_scan(ui, monkeypatch, tmp_path):
    gui, window, app = ui
    files = [tmp_path / f"{i}.hwpx" for i in range(2)]
    for path in files:
        path.touch()
    window._add_files(files)
    window._on_all_scanned([_sample(p) for p in files], [])
    monkeypatch.setattr(window, "_confirm_apply", lambda: True)
    calls = []

    def save(scan, **kwargs):
        calls.append(scan.source_path)
        return CheckResult(scan.source_path, tmp_path / "output.hwpx")

    monkeypatch.setattr(gui, "apply_scan_result", save)
    window._start_apply()
    worker = window._apply_worker
    window._start_apply()
    window._start_scan(confirmed=True)
    assert window._apply_worker is worker and window._scan_worker is None
    _finish(worker, app)
    assert not window._busy() and calls == files
    assert len(window._last_results) == 2 and window.result_table.currentRow() == 0


def test_close_during_save_waits_for_writer_before_cleanup(ui, monkeypatch, tmp_path):
    gui, window, app = ui
    file = tmp_path / "sample.hwpx"
    file.touch()
    window._add_files([file])
    window._on_all_scanned([_sample(file)], [])
    entered = threading.Event()
    events = []

    def save(scan, cancel_event, **kwargs):
        entered.set()
        assert cancel_event.wait(5)
        events.append("writer stopped")
        raise InterruptedError("stop")

    monkeypatch.setattr(gui, "cleanup_scan_temp", lambda _: events.append("cleanup"))
    monkeypatch.setattr(gui, "apply_scan_result", save)
    monkeypatch.setattr(window, "_confirm_apply", lambda: True)
    window._start_apply()
    worker = window._apply_worker
    assert entered.wait(5)
    assert not window.close()
    _finish(worker, app)
    assert events == ["writer stopped", "cleanup"] and not window._busy()


def test_candidate_only_filter_and_bulk_selection_are_independent(ui):
    _, window, _ = ui
    scan = _sample(Path("sample.hwpx"))
    for i, kind in enumerate([IssueKind.REVIEW_SPELLING, IssueKind.TYPO]):
        scan.spell_issues.append(SpellIssue(
            i, "예시", ["후보"], "후보", "표기", "대조", "예시", student_key="1/1/1",
            selected=False, kind=kind, issue_id=f"S{i}",
        ))
    window._on_all_scanned([scan], [])
    candidate, typo = scan.spell_issues
    assert window.kpi_review_val.text() == "1건" and window.kpi_typo_val.text() == "1건"
    window._bulk_set_visible_checked(True)
    assert typo.selected and not candidate.selected
    window.flt_severity.actions_by_key["candidate"].trigger()
    assert [row[-1] for row in window._review_rows] == [candidate]
    assert "개별 선택" in window.student_view.detail.toPlainText()
    assert window.review_table.item(0, 4).background().color().name() == "#fffbeb"
    window.student_view.apply.click()
    window._bulk_set_visible_checked(True)
    assert candidate.selected and window.review_table.cellWidget(0, 0).checkbox.isChecked()
    window.review_views.setCurrentIndex(3)
    assert "표기 확인 1건" in window.review_stats.toPlainText()
    window._bulk_set_visible_checked(False)
    assert not candidate.selected and typo.selected


def _preview_setup(ui, tmp_path, monkeypatch):
    gui, window, _ = ui
    path = tmp_path / "sample.hwpx"
    path.write_bytes(b"synthetic")
    window._add_files([path])
    preview, full = _sample(path), _sample(path)
    for scan, name in ((preview, "local"), (full, "full")):
        scan.source_sha256 = gui.sha256_file(path)
        scan.working_hwpx_path = tmp_path / f"{name}.hwpx"
        scan.engine_mode = name
    preview.spell_issues.append(SpellIssue(
        1, "예시", ["후보"], "후보", "표기", "대조", "합성 예시", student_key="1/1/1",
        selected=False, kind=IssueKind.REVIEW_SPELLING, issue_id="S1",
    ))
    cleaned = []
    monkeypatch.setattr(gui, "cleanup_scan_temp", lambda scan: cleaned.append(scan.engine_mode))
    return preview, full, cleaned


class _FakeHancom:
    def close(self):
        pass


class _SnapshotEngine(_FakeHancom):
    def __init__(self):
        self.capture_f8 = False
        self.previous_f8 = None
        self.f8_snapshot = object()
        self.f8_total = 3
        self.reused_slices = 0


def test_change_only_rescan_requires_explicit_button_and_discards_previous_state(ui, monkeypatch, tmp_path):
    gui, window, app = ui
    src = tmp_path / "example.HWPX"
    src.write_bytes(b"synthetic")
    window._add_files([src])
    engines, received, local_runs = [], [], []
    button = "전체 재점검"

    def create(_):
        engines.append(_SnapshotEngine())
        return engines[-1]

    def scan(source_path, engine, **kwargs):
        result = _sample(source_path)
        if isinstance(engine, gui.LocalOnlyEngine):
            local_runs.append(source_path)
        else:
            assert engine.capture_f8
            received.append(engine.previous_f8)
            engine.reused_slices = 2 if engine.previous_f8 is not None else 0
        return result

    def choose(box):
        buttons = {b.text(): b for b in box.buttons()}
        assert {"전체 재점검", "변경 구간 재점검"} <= buttons.keys()
        assert box.defaultButton() is not buttons["변경 구간 재점검"]
        assert all(text in box.informativeText() for text in ("문맥", "로컬 검사", "한글 설정", "전체 재점검"))
        return buttons[button]

    monkeypatch.setattr(gui, "IsolatedHancomEngine", _SnapshotEngine)
    monkeypatch.setattr(gui, "create_best_engine", create)
    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    monkeypatch.setattr(gui.QMessageBox, "exec", lambda box: 0)
    monkeypatch.setattr(gui.QMessageBox, "clickedButton", choose)
    window._start_scan()
    _finish(window._scan_worker, app)
    first = window._scans[0]
    assert received == [None] and first.f8_snapshot is engines[0].f8_snapshot
    window._start_scan()
    _finish(window._scan_worker, app)
    assert received == [None, None] and first.f8_snapshot is None
    assert "이전 결과 사용" not in window.partial_banner.text()
    second = window._scans[0]
    button = "변경 구간 재점검"
    window._start_scan()
    _finish(window._scan_worker, app)
    latest = window._scans[0]
    assert received == [None, None, engines[1].f8_snapshot]
    assert second.f8_snapshot is None and latest.f8_snapshot is engines[2].f8_snapshot
    assert local_runs == [src] * 3
    assert "한글 3구간 중 2구간 이전 결과 사용" in window.partial_banner.text()
    extra = tmp_path / "other.pdf"
    extra.touch()
    window._add_files([extra])
    assert not window._scans and latest.f8_snapshot is None and window._available_f8() is None


@pytest.mark.parametrize("block", ["warning", "cancelled", "requested", "late"])
def test_snapshot_blocked_on_warning_or_cancellation(ui, monkeypatch, tmp_path, block):
    gui, window, app = ui
    path = tmp_path / "sample.hwpx"
    path.touch()
    window._add_files([path])
    engine = _SnapshotEngine()

    def scan(source_path, engine, cancel_event, **kwargs):
        result = _sample(source_path)
        if isinstance(engine, _SnapshotEngine):
            if block == "warning":
                result.warnings.append("partial result")
            if block == "cancelled":
                result.cancelled = True
            if block == "requested":
                cancel_event.set()
        return result

    monkeypatch.setattr(gui, "IsolatedHancomEngine", _SnapshotEngine)
    monkeypatch.setattr(gui, "create_best_engine", lambda _: engine)
    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    window._start_scan()
    worker = window._scan_worker
    if block == "late":
        assert worker.wait(5000)
        window._stop_scan()
    _finish(worker, app)
    assert engine.capture_f8 and window._scans[0].f8_snapshot is None
    assert window._available_f8() is None


@pytest.mark.parametrize("reason", ["path", "format", "local", "batch", "missing", "warning", "cancelled"])
def test_ineligible_sources_never_offer_reuse(ui, monkeypatch, tmp_path, reason):
    gui, window, _ = ui
    path = tmp_path / ("sample.hwp" if reason == "format" else "sample.hwpx")
    path.touch()
    window._add_files([path])
    if reason == "batch":
        other = tmp_path / "other.hwpx"
        other.touch()
        window._add_files([other])
    scan = _sample(tmp_path / "different.hwpx" if reason == "path" else path)
    scan.f8_snapshot = None if reason == "missing" else object()
    window._on_all_scanned([scan], [])
    window.chk_local_only.setChecked(reason == "local")
    if reason == "warning":
        scan.warnings.append("warning")
    scan.cancelled = reason == "cancelled"
    options = []
    monkeypatch.setattr(gui.QMessageBox, "exec", lambda box: options.extend(b.text() for b in box.buttons()))
    window._offer_rescan()
    assert "전체 재점검" in options and "변경 구간 재점검" not in options
    assert not window._busy()


def test_adopt_local_immediately_while_com_is_starting(ui, monkeypatch, tmp_path):
    gui, window, app = ui
    preview, _, cleaned = _preview_setup(ui, tmp_path, monkeypatch)
    ready, release = threading.Event(), threading.Event()
    calls = []

    def scan(engine, options, cancel_event, **kwargs):
        assert isinstance(engine, gui.LocalOnlyEngine)
        assert options is not window._scan_worker.options
        assert cancel_event is not window._scan_worker.cancel_event
        calls.append("local")
        return preview

    def start(options):
        ready.set()
        assert release.wait(5)
        return _FakeHancom()

    monkeypatch.setattr(gui, "create_best_engine", start)
    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    window._start_scan()
    worker = window._scan_worker
    try:
        assert ready.wait(5)
        from PySide6.QtTest import QTest
        for _ in range(100):
            QTest.qWait(10)
            if not window.preview_card.isHidden():
                break
        assert "표기 확인 1건" in window.preview_summary.text()
        window.btn_use_preview.click()
        assert window.tabs.currentIndex() == 1 and window._scans == [preview]
        assert window._busy() and not window.btn_scan.isEnabled() and not window.btn_apply.isEnabled()
        window.student_view.apply.click()
        assert preview.spell_issues[0].selected
    finally:
        release.set()
    _finish(worker, app)
    assert calls == ["local"] and cleaned == []
    assert preview.spell_issues[0].selected and window.btn_apply.isEnabled()
    assert not window._batch_cancelled and window.btn_scan.isEnabled()
    window._clear_files()
    assert cleaned == ["local"]


@pytest.mark.parametrize("size", [(940, 680), (1220, 840), (1600, 1120)])
def test_format_badges_keep_text_height_during_preview(ui, monkeypatch, tmp_path, size):
    gui, window, app = ui
    preview, _, _ = _preview_setup(ui, tmp_path, monkeypatch)
    window.resize(*size)
    window.show()
    app.processEvents()
    formats = {"HWPX", "HWP", "XLSX · XLSM · PDF"}
    badges = {w.text(): w for w in window.file_list.parentWidget().findChildren(gui.QLabel)
              if w.text() in formats}
    assert badges.keys() == formats
    heights = {key: badge.height() for key, badge in badges.items()}
    # Pause between the local preview and Hancom completion, using the real signal.
    monkeypatch.setattr(gui.ScanWorkerThread, "start", lambda _: None)
    window._start_scan()
    worker = window._scan_worker
    monkeypatch.setattr(worker, "isRunning", lambda: True)
    try:
        worker.preview_ready.emit(preview)
        for expanded in (False, True, False):
            window.btn_preview_details.setChecked(expanded)
            app.processEvents()
            assert window.preview_card.isVisible()
            assert window.preview_details.isVisible() == expanded
            assert {key: badge.height() for key, badge in badges.items()} == heights
            assert all(badge.height() == badge.sizeHint().height() for badge in badges.values())
            assert window.file_list.isVisible() != expanded
    finally:
        window._scan_worker = None
        window._hide_preview()
        window._set_busy(False, active_tab=0)


@pytest.mark.parametrize("choice", ["wait", "local", "changed", "stop", "error"])
def test_preview_default_handoff_fallback_and_cleanup(ui, monkeypatch, tmp_path, choice):
    gui, window, app = ui
    preview, full, cleaned = _preview_setup(ui, tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def scan(engine, **kwargs):
        if isinstance(engine, gui.LocalOnlyEngine):
            calls.append("local")
            return preview
        calls.append("full")
        entered.set()
        assert release.wait(5)
        if choice in ("error", "changed"):
            raise RuntimeError("한글 오류")
        return full

    monkeypatch.setattr(gui, "create_best_engine", lambda _: _FakeHancom())
    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    window._start_scan()
    worker = window._scan_worker
    try:
        assert entered.wait(5)
        app.processEvents()
        assert not window.preview_card.isHidden()
        assert window.preview_details.isHidden() and not window.preview_details.toPlainText()
        assert "한글 중단" in window.btn_use_preview.text()
        window.btn_preview_details.click()
        assert window.preview_details.isReadOnly() and not window.preview_details.isWindow()
        assert not window.preview_details.isHidden() and window.input_options.isHidden()
        assert all(word in window.preview_details.toPlainText()
                   for word in ("표기 확인", "1/1/1", "합성 예시", "후보"))
        assert not worker.cancel_event.is_set() and not preview.spell_issues[0].selected
        assert not window._scans and not window.btn_apply.isEnabled()
        window.btn_preview_details.click()
        assert window.preview_details.isHidden() and not window.preview_details.toPlainText()
        window.btn_preview_details.click()
        if choice == "changed":
            preview.source_path.write_bytes(b"changed")
            window.btn_use_preview.click()
            assert not window._scans and "원본이 변경" in window.preview_summary.text()
        if choice == "local":
            window.btn_use_preview.click()
            assert window._scans == [preview] and worker.cancel_event.is_set()
            window.student_view.done.click()
        if choice == "stop":
            window._stop_scan()
    finally:
        release.set()
    _finish(worker, app)
    assert calls == ["local", "full"] and window.preview_card.isHidden()
    assert not window.preview_summary.text() and not window.preview_summary.toolTip()
    assert window._preview_scan is None and window.preview_details.isHidden()
    assert not window.preview_details.toPlainText() and not window.input_options.isHidden()
    if choice == "changed":
        assert not window._scans and cleaned == ["local"] and "원본이 변경" in window._scope
    elif choice == "local":
        assert window._scans == [preview] and cleaned == ["full"] and preview.spell_issues[0].reviewed
    elif choice == "error":
        assert window._scans == [preview] and cleaned == [] and "한글 오류" in window._scope
    else:
        assert cleaned == ["local"] and window._scans == [full]
        assert window._batch_cancelled is (choice == "stop")
    if choice in ("wait", "local"):
        saved = []
        monkeypatch.setattr(window, "_confirm_apply", lambda: True)

        def write(scan, **kwargs):
            saved.append(scan)
            return CheckResult(scan.source_path, tmp_path / "out.hwpx")

        monkeypatch.setattr(gui, "apply_scan_result", write)
        window._start_apply()
        _finish(window._apply_worker, app)
        assert saved == [full if choice == "wait" else preview]
        assert len(window._last_results) == 1


@pytest.mark.parametrize("fail_start", [False, True])
def test_automatic_local_fallback_runs_local_scan_once(ui, monkeypatch, tmp_path, fail_start):
    gui, window, app = ui
    preview, _, cleaned = _preview_setup(ui, tmp_path, monkeypatch)
    calls = []
    def start(_):
        if fail_start:
            raise RuntimeError("한글 준비 실패")
        return gui.LocalOnlyEngine()

    monkeypatch.setattr(gui, "create_best_engine", start)
    monkeypatch.setattr(gui, "scan_document_pipeline", lambda **kwargs: calls.append("scan") or preview)
    window._start_scan()
    _finish(window._scan_worker, app)
    assert calls == ["scan"] and cleaned == [] and window._scans == [preview]
    assert ("한글 준비 실패" in window._scope) is fail_start


def test_stop_during_parallel_start_cancels_local_worker_and_discards_copy(ui, monkeypatch, tmp_path):
    gui, window, app = ui
    preview, _, cleaned = _preview_setup(ui, tmp_path, monkeypatch)
    entered = threading.Event()

    def scan(cancel_event, **kwargs):
        entered.set()
        assert cancel_event.wait(5)
        return preview

    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    monkeypatch.setattr(gui, "create_best_engine", lambda _: _FakeHancom())
    window._start_scan()
    assert entered.wait(5)
    window._stop_scan()
    _finish(window._scan_worker, app)
    assert cleaned == ["local"] and not window._scans and window._batch_cancelled
    assert window.preview_card.isHidden() and window.btn_scan.isEnabled()


def test_mixed_batch_overlaps_local_with_one_engine_and_keeps_file_order(ui, tmp_path, monkeypatch):
    gui, window, app = ui
    files = [tmp_path / f"{n}.{ext}" for n, ext in enumerate(("pdf", "hwpx", "xlsx", "pdf", "hwp", "xlsm"))]
    for path in files:
        path.touch()
    window._add_files(files)
    started = threading.Barrier(3)
    calls, engine_threads, pdf_threads, progress = [], [], [], []

    class Engine:
        def close(self):
            engine_threads.append(threading.get_ident())

    def engine(opts):
        engine_threads.append(threading.get_ident())
        return Engine()

    def scan(source_path, engine, progress_cb, **kwargs):
        calls.append(source_path)
        if source_path.suffix == ".pdf":
            pdf_threads.append(threading.get_ident())
        if source_path.suffix in (".hwpx", ".hwp"):
            assert isinstance(engine, Engine)
            engine_threads.append(threading.get_ident())
        else:
            assert isinstance(engine, gui.LocalOnlyEngine)
        if source_path in files[:3]:
            started.wait(4)
        progress_cb(80, "점검")
        progress_cb(25, "점검")
        if source_path in (files[2], files[4]):
            raise ValueError("실패")
        return _sample(source_path)

    monkeypatch.setattr(gui, "create_best_engine", engine)
    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    worker = gui.ScanWorkerThread(files, window._collect_options(), parallel=True)
    worker.progress_changed.connect(lambda n, msg: progress.append(n))
    worker.start()
    _finish(worker, app)
    scans, errors = worker.outcome
    assert sorted(calls) == files
    assert [s.source_path for s in scans] == [files[i] for i in (0, 1, 3, 5)]
    assert [Path(f) for f, err in errors] == [files[2], files[4]]
    assert len(engine_threads) == 4 and len(set(engine_threads)) == 1
    assert len(set(pdf_threads)) == 1 and pdf_threads[0] != engine_threads[0]
    assert progress == sorted(progress) and progress[-1] == 100


def test_local_only_hwpx_batch_does_not_touch_hancom(ui, tmp_path, monkeypatch):
    gui, window, app = ui
    files = [tmp_path / f"{n}.hwpx" for n in range(5)]
    for path in files:
        path.touch()
    window._add_files(files)
    window.chk_local_only.setChecked(True)
    start = threading.Barrier(2)
    calls = []

    def scan(source_path, engine, **kwargs):
        assert isinstance(engine, gui.LocalOnlyEngine)
        calls.append(source_path)
        if source_path in files[:2]:
            start.wait(4)
        return _sample(source_path)

    monkeypatch.setattr(gui, "scan_document_pipeline", scan)
    window._start_scan()
    _finish(window._scan_worker, app)
    assert sorted(calls) == files
    assert [s.source_path for s in window._scans] == files


def test_shared_kiwi_native_calls_are_serialized():
    from concurrent.futures import ThreadPoolExecutor
    from saenggibu_checker.korean_checker import _SharedKiwi

    entered, release = threading.Event(), threading.Event()
    second = threading.Event()

    class Analyzer:
        def analyze(self, text):
            entered.set()
            assert release.wait(3)
            return text

        def tokenize(self, text):
            second.set()
            return text

    shared = _SharedKiwi(Analyzer())
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(shared.analyze, "A")
        assert entered.wait(3)
        last = pool.submit(shared.tokenize, "B")
        try:
            assert not second.wait(0.05)
        finally:
            release.set()
        assert first.result() == "A" and last.result() == "B"
