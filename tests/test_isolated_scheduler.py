"""Exercise the isolated scheduler with synthetic records and in-process workers."""
from collections import Counter
from dataclasses import replace
from pathlib import Path
import sys
from threading import Barrier, Event, Lock
from types import SimpleNamespace

import pytest

from saenggibu_checker import desktop_worker, f8_snapshot, isolated_hancom as scheduler
from saenggibu_checker.models import (
    CellRecord, CheckOptions, IssueAction, ParagraphSegment, SpellIssue, StitchedParagraph,
)
from saenggibu_checker.scan_partition import partition
from saenggibu_checker.whitelist import WhitelistMatcher


def document(size=48):
    rows, staged = [], []
    for i in range(size):
        # Two repeated paragraphs with interleaved occurrence ranks across all cuts.
        text = "웬지 " + "가" * 430 + "갑을"[i % 2] + "."
        record = CellRecord(str(i), text, student_key=f"1/1/{i}", field_key=f"field-{i}")
        rows.append((record, text))
        staged.append(StitchedParagraph(text, [], [], record, record.location))
    return rows, staged


@pytest.fixture
def desk(monkeypatch):
    state = SimpleNamespace(
        workers=[], scans=[], pids={}, versions={}, unavailable=set(), on_start=None, on_scan=None,
        options=CheckOptions(check_korean_grammar_local=False, check_punctuation_integrity=False),
        whitelist=WhitelistMatcher(), capacity=3,
    )
    lock = Lock()

    class FakeWorker:
        def __init__(self, role="com"):
            assert role == "com"
            with lock:
                self.number = len(state.workers)
                state.workers.append(self)
            self.hwp_pid = state.pids.get(self.number, self.number + 101)
            self.version = state.versions.get(self.number, "13.0.0")
            self.healthy = False
            self.closed = 0

        def start(self):
            if state.on_start:
                state.on_start(self)
            if self.number in state.unavailable:
                self.close()
                raise scheduler.WorkerUnavailable("synthetic startup failure")
            self.healthy = True
            return self

        def close(self):
            self.healthy = False
            self.closed += 1

        def scan(self, payload, progress, cancel):
            assert self.healthy and not self.closed
            start = payload["chunk_offset"]
            end = start + len(payload["staged_entries"])
            with lock:
                state.scans.append((self.number, start, end, payload))
            if progress:
                progress(40, "")
                progress(32, "")
            hits = [
                SpellIssue(
                    index=local + 1, original_word="웬지", suggestions=["왠지"],
                    selected_replacement="왠지", category="", help_text="", context=text,
                    staged_para_idx=start + local, staged_para_text=text,
                    staged_para_dup_rank=payload["chunk_dup_ranks"][local],
                    char_start=0, char_end=2, student_key=rec.student_key, field_key=rec.field_key,
                )
                for local, (rec, text) in enumerate(payload["staged_entries"])
            ]
            if state.on_scan:
                result = state.on_scan(self, start, end, hits, cancel)
                if result is not None:
                    return result
            return hits, [], False

    # Even a regression to the inherited COM path must never open a real window.
    def no_com(*args, **kwargs):
        pytest.fail("controller attempted to start COM")

    monkeypatch.setattr(scheduler.HancomSpellEngine, "start", no_com)
    monkeypatch.setattr(scheduler, "DesktopWorker", FakeWorker)
    state.real_capacity = scheduler._capacity
    monkeypatch.setattr(scheduler, "_capacity", lambda rows: state.capacity)
    return state


def assert_full(result, size):
    items, warnings, cancelled = result
    assert not warnings and not cancelled
    assert [x.staged_para_idx for x in items] == list(range(size))
    assert [x.staged_para_dup_rank for x in items] == [i // 2 for i in range(size)]
    assert [x.field_key for x in items] == [f"field-{i}" for i in range(size)]
    assert all(x.selected_replacement == "왠지" for x in items)


def test_ready_workers_scan_while_the_slowest_desktop_is_still_starting(desk):
    rows, staged = document()
    started = [Event() for _ in range(3)]
    progress = []

    def open_desktop(worker):
        # Worker 1 cannot finish opening until 2 has already started scanning.
        # Worker 2 in turn cannot open until the original worker is scanning.
        if worker.number:
            predecessor = 2 if worker.number == 1 else 0
            if not started[predecessor].wait(5):
                pytest.fail("scheduler waited for all desktops before dispatch")

    def scan(worker, *args):
        started[worker.number].set()
        if worker.number == 0:
            assert started[1].wait(5), "first scan did not overlap delayed starts"

    desk.on_start, desk.on_scan = open_desktop, scan
    with scheduler.IsolatedHancomEngine() as engine:
        result = engine.scan_staged_entries(
            rows, desk.options, desk.whitelist, stitched_slice=staged,
            progress_cb=lambda pct, _: progress.append(pct),
        )
        assert_full(result, len(rows))
        assert [n for n, *_ in desk.scans] == [0, 2, 1]
        assert progress == sorted(progress)
        for (_, a, b, payload), part in zip(desk.scans, partition(rows, 3), strict=True):
            assert (a, b) == (part.first, part.end)
            assert payload["stitched_slice"] == staged[a:b]
            assert payload["chunk_dup_ranks"] == [i // 2 for i in range(a, b)]
    assert all(w.closed == 1 for w in desk.workers)


@pytest.mark.parametrize("failure", ["unavailable", "duplicate-pid", "wrong-version"])
def test_late_start_failure_reassigns_only_unclaimed_interval(desk, failure):
    rows, staged = document()
    desk.capacity = 2
    first_scan = Event()
    if failure == "unavailable":
        desk.unavailable.add(1)
    elif failure == "duplicate-pid":
        desk.pids[1] = 101
    else:
        desk.versions[1] = "incompatible"

    def open_desktop(worker):
        if worker.number and not first_scan.wait(5):
            pytest.fail("first interval was not dispatched during startup")

    desk.on_start = open_desktop
    desk.on_scan = lambda *args: first_scan.set()
    with scheduler.IsolatedHancomEngine() as engine:
        result = engine.scan_staged_entries(rows, desk.options, desk.whitelist, stitched_slice=staged)
        assert_full(result, len(rows))
        assert engine.all_tracked_pids() == {101}
        assert desk.workers[1].closed == 1
        assert [(w, a, b) for w, a, b, _ in desk.scans] == [
            (0, part.first, part.end) for part in partition(rows, 2)
        ]
    assert all(w.closed == 1 for w in desk.workers)


@pytest.mark.parametrize("late_failure", [False, True])
def test_cancel_during_start_does_not_scan_late_desktop_or_retry(desk, late_failure):
    rows, _ = document()
    desk.capacity = 2
    cancel, launching = Event(), Event()
    if late_failure:
        desk.unavailable.add(1)

    def open_desktop(worker):
        if worker.number:
            launching.set()
            if worker.start_cancel is not cancel or not cancel.wait(5):
                pytest.fail("late desktop did not observe the scan cancellation")
            # Model a startup racing the cancellation, either ready or failed.

    def interrupt(worker, start, end, hits, event):
        assert launching.wait(5)
        event.set()
        return hits[:1], ["incomplete"], True

    desk.on_start, desk.on_scan = open_desktop, interrupt
    with scheduler.IsolatedHancomEngine() as engine:
        assert engine.scan_staged_entries(
            rows, desk.options, desk.whitelist, cancel_event=cancel,
        ) == ([], [], True)
        assert len(desk.scans) == 1 and desk.scans[0][0] == 0
    assert len(desk.workers) == 2 and all(w.closed == 1 for w in desk.workers)


def test_progress_exception_reaps_late_worker_before_return(desk):
    rows, _ = document()
    desk.capacity = 2
    launching, release = Event(), Event()

    def open_desktop(worker):
        if worker.number:
            launching.set()
            if not release.wait(5):
                pytest.fail("pending desktop never released")

    def progress(pct, _):
        if pct == 21:
            assert launching.wait(5)
            release.set()
            raise RuntimeError("synthetic progress callback failure")

    desk.on_start = open_desktop
    with scheduler.IsolatedHancomEngine() as engine:
        with pytest.raises(RuntimeError, match="synthetic progress"):
            engine.scan_staged_entries(rows, desk.options, desk.whitelist, progress_cb=progress)
        assert not desk.scans and desk.workers[1].closed == 1
        assert engine.all_tracked_pids() == {101}
    assert all(w.closed == 1 for w in desk.workers)


def test_whole_document_parallel_coverage_and_reuse(desk):
    rows, staged = document()
    barrier = Barrier(3, timeout=5)

    def synchronize(*args):
        barrier.wait()

    desk.on_scan = synchronize
    progress = []
    with scheduler.IsolatedHancomEngine() as engine:
        result = engine.scan_document(
            Path("synthetic.hwpx"), desk.options, desk.whitelist, [rec for rec, _ in rows],
            stitched_paragraphs=staged, progress_cb=lambda p, msg: progress.append(p),
        )
        assert_full(result, len(rows))
        assert engine.all_tracked_pids() == {101, 102, 103}
        assert progress == sorted(progress)
        assert sorted((a, b) for _, a, b, _ in desk.scans) == [
            (p.first, p.end) for p in partition(rows, 3)
        ]
        for _, a, b, payload in desk.scans:
            assert payload["staged_entries"] == rows[a:b]
            assert payload["stitched_slice"] == staged[a:b]
            assert payload["chunk_dup_ranks"] == [i // 2 for i in range(a, b)]
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist), len(rows))
        assert len(desk.workers) == 3 and len(desk.scans) == 6
    engine.close()
    assert not engine.all_tracked_pids()
    assert all(w.closed == 1 for w in desk.workers)


@pytest.mark.parametrize("defect", ["missing", "replacement", "outside", "persistent-warning"])
def test_untrustworthy_boundaries_discard_all_partial_results(desk, defect):
    rows, _ = document()

    def simulate(worker, start, end, hits, cancel):
        if not start:
            if end != len(rows):
                hits[0].selected_replacement = "discard this partial result"
            return
        if end == len(rows):
            return
        if defect == "missing":
            hits.pop(0)
        elif defect == "replacement":
            hits[0].selected_replacement = "다른 제안"
        elif defect == "outside":
            hits[0].staged_para_idx = -1
        else:
            return hits, ["incomplete"], False

    desk.on_scan = simulate
    with scheduler.IsolatedHancomEngine() as engine:
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist), len(rows))
    assert [(a, b) for _, a, b, _ in desk.scans].count((0, len(rows))) == 1
    assert desk.scans[-1][1:3] == (0, len(rows))


@pytest.mark.parametrize("failure", ["warning", "disconnect"])
def test_failed_interval_only_is_retried_by_a_healthy_worker(desk, failure):
    rows, staged = document()
    parts = partition(rows, 3)
    failed = parts[1]

    def fail_once(worker, start, end, hits, cancel):
        if worker.number == 1:
            if failure == "warning":
                return hits[:1], ["incomplete"], False
            worker.healthy = False
            raise scheduler.WorkerUnavailable("synthetic disconnection")

    desk.on_scan = fail_once
    with scheduler.IsolatedHancomEngine() as engine:
        result = engine.scan_staged_entries(rows, desk.options, desk.whitelist, stitched_slice=staged)
        assert_full(result, len(rows))
    assert Counter((a, b) for _, a, b, _ in desk.scans) == Counter(
        (p.first, p.end) for p in [*parts, failed]
    )
    worker, start, end, payload = desk.scans[-1]
    assert worker != 1
    assert payload["stitched_slice"] == staged[start:end]
    assert payload["chunk_dup_ranks"] == [i // 2 for i in range(start, end)]


@pytest.mark.parametrize("when", ["before", "during", "worker", "retry"])
def test_cancel_never_triggers_automatic_full_retry(desk, when):
    rows, _ = document()
    cancel = Event()
    if when == "before":
        cancel.set()

    def stop(worker, start, end, hits, event):
        assert event is cancel
        if when == "during":
            event.set()
        elif when == "worker" and worker.number == 1:
            return hits[:1], ["partial"], True
        elif when == "retry" and start > 0 and end < len(rows):
            if worker.number == 1:
                return [], ["retry"], False
            event.set()
            return [], [], True

    desk.on_scan = stop
    with scheduler.IsolatedHancomEngine() as engine:
        assert engine.scan_staged_entries(rows, desk.options, desk.whitelist, cancel_event=cancel) == ([], [], True)
    assert not any(a == 0 and b == len(rows) for _, a, b, _ in desk.scans)
    if when == "before":
        assert not desk.scans and len(desk.workers) == 1


def test_incompatible_workers_are_closed_and_remaining_worker_scans_everything(desk):
    desk.capacity = 4
    desk.pids[1] = 101
    desk.versions[2] = "older"
    desk.unavailable.add(3)
    rows, _ = document()
    with scheduler.IsolatedHancomEngine() as engine:
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist), len(rows))
        assert engine.all_tracked_pids() == {101}
        assert all(w.closed == 1 for w in desk.workers[1:])
    assert [(i, a, b) for i, a, b, _ in desk.scans] == [(0, 0, len(rows))]


@pytest.mark.parametrize("memory", [128, 1600, None])
def test_low_or_unavailable_physical_memory_uses_one_worker(desk, monkeypatch, memory):
    monkeypatch.setattr(scheduler, "_capacity", desk.real_capacity)
    monkeypatch.setattr(scheduler.os, "cpu_count", lambda: 16)
    monkeypatch.setitem(sys.modules, "win32api", SimpleNamespace(
        GlobalMemoryStatusEx=lambda: {} if memory is None else {"AvailPhys": memory * 1024**2},
    ))
    rows, _ = document(96)
    with scheduler.IsolatedHancomEngine() as engine:
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist), len(rows))
    assert len(desk.workers) == len(desk.scans) == 1


def test_explicit_outer_chunk_retains_offset_and_supplied_duplicate_ranks(desk):
    rows, staged = document()
    with scheduler.IsolatedHancomEngine() as engine:
        assert engine.scan_staged_entries([], desk.options, desk.whitelist) == ([], [], False)
        hits, warnings, cancelled = engine.scan_staged_entries(
            rows[7:], desk.options, desk.whitelist, chunk_offset=7,
            chunk_dup_ranks=[i // 2 for i in range(7, len(rows))], stitched_slice=staged[7:],
        )
    assert not warnings and not cancelled and len(desk.scans) == 1
    assert [h.staged_para_idx for h in hits] == list(range(7, len(rows)))
    assert [h.staged_para_dup_rank for h in hits] == [i // 2 for i in range(7, len(rows))]


def test_total_worker_loss_never_returns_incomplete_results_as_success(desk):
    rows, _ = document()

    def disconnect(worker, *args):
        worker.healthy = False
        raise scheduler.WorkerUnavailable("offline")

    desk.on_scan = disconnect
    with scheduler.IsolatedHancomEngine() as engine, pytest.raises(scheduler.WorkerUnavailable):
        engine.scan_staged_entries(rows, desk.options, desk.whitelist)
    assert all(w.closed == 1 for w in desk.workers)


@pytest.mark.parametrize("lost", [1, 3])
def test_next_document_replaces_stale_workers_and_shrinks_when_memory_falls(desk, lost):
    rows, _ = document()
    with scheduler.IsolatedHancomEngine() as engine:
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist), len(rows))
        stale = list(engine.workers[:lost])
        for worker in stale:
            worker.healthy = False
        desk.scans.clear()
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist), len(rows))
        assert len({n for n, _, _, _ in desk.scans}) == len(engine.all_tracked_pids()) == 3
        assert all(w.closed == 1 and w not in engine.workers for w in stale)
        assert all(w.healthy for w in engine.workers)
        assert len(desk.workers) == 3 + lost

        desk.capacity = 1
        desk.scans.clear()
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist), len(rows))
        assert len(engine.workers) == len(desk.scans) == 1
        assert sum(w.healthy for w in desk.workers) == 1

        desk.capacity = 3
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist), len(rows))
        assert len(engine.all_tracked_pids()) == 3
    assert all(w.closed == 1 for w in desk.workers)


@pytest.mark.parametrize("full_retry", [False, True])
def test_disconnection_during_retry_advances_to_next_healthy_window(desk, full_retry):
    rows, _ = document()
    parts = partition(rows, 3)
    middle = parts[1].first, parts[1].end
    target = (0, len(rows)) if full_retry else middle
    attempts = []

    def fail_twice(worker, start, end, hits, cancel):
        interval = (start, end)
        if full_retry and interval == middle:
            hits.pop(0)  # boundary mismatch triggers a full, serial verification
        if interval != target:
            return
        attempts.append(worker.number)
        if len(attempts) <= (1 if full_retry else 2):
            worker.healthy = False
            raise scheduler.WorkerUnavailable("synthetic retry failure")

    desk.on_scan = fail_twice
    with scheduler.IsolatedHancomEngine() as engine:
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist), len(rows))
        assert len(set(attempts)) == len(attempts) == (2 if full_retry else 3)
        assert all(not desk.workers[n].healthy for n in attempts[:-1])
        assert desk.workers[attempts[-1]].healthy
    assert [scan[1:3] for scan in desk.scans[3:]] == [target, target]


def test_distant_spacing_context_survives_interval_retry_without_changing_offsets(desk):
    rows, staged = document()
    for i, text in [(1, "입체 도형을 살펴봄."), (46, "입체도형에서 규칙을 찾음.")]:
        rec, _ = rows[i]
        rec.text = staged[i].virtual_text = text
        rows[i] = rec, text
    tail = partition(rows, 3)[-1]
    attempts = []

    def warn_once(worker, start, end, hits, cancel):
        if start == tail.first:
            attempts.append(worker.number)
            if len(attempts) == 1:
                return [], ["incomplete"], False

    desk.on_scan = warn_once
    with scheduler.IsolatedHancomEngine() as engine:
        result, warnings, cancelled = engine.scan_staged_entries(
            rows, desk.options, desk.whitelist, stitched_slice=staged,
        )
    assert not warnings and not cancelled
    assert [item.staged_para_idx for item in result] == list(range(len(rows)))
    assert len(set(attempts)) == 2
    for _, a, b, payload in desk.scans:
        assert payload["context_lines"] == ([rows[1][1]] if a == tail.first else [])
        assert payload["staged_entries"] == rows[a:b]
        assert payload["stitched_slice"] == staged[a:b]


@pytest.mark.parametrize("status", ["complete", "missing", "wrong", "outside", "cancelled"])
def test_verified_scan_strips_context_and_completion_paragraphs(status):
    rows, staged = document(8)
    context = ["입체 도형을 살펴봄.", "일상 생활을 정리함."]
    offset = 5
    ranks = [3, 9, 12]
    payload = dict(staged_entries=rows[offset:], stitched_slice=staged[offset:],
                   chunk_offset=offset, chunk_dup_ranks=ranks.copy(), context_lines=context.copy())
    cancel = Event()

    def scan(**kw):
        assert "context_lines" not in kw and kw["cancel_event"] is cancel
        assert kw["chunk_offset"] == offset - len(context)
        assert kw["chunk_dup_ranks"] == [0, 0, *ranks, 0]
        assert [text for _, text in kw["staged_entries"][:-1]] == [
            *context, *(text for _, text in rows[offset:]),
        ]
        assert kw["stitched_slice"][:len(context)] == [None, None]
        assert kw["stitched_slice"][len(context):len(context) + len(ranks)] == staged[offset:]
        issues = [
            SpellIssue(index=k, original_word=text.split()[0], suggestions=[], selected_replacement="",
                       category="", help_text="", context="", staged_para_idx=k,
                       staged_para_dup_rank=rank)
            for k, ((_, text), rank) in enumerate(
                zip(kw["staged_entries"], kw["chunk_dup_ranks"], strict=True), kw["chunk_offset"],
            )
        ]
        if status in {"missing", "cancelled"}:
            issues.pop()
        if status == "wrong":
            issues[-1].original_word = "다른내용"
        if status == "outside":
            issues[0].staged_para_idx = -1
        return issues, [], status == "cancelled"

    result, warnings, stopped = desktop_worker._verified_scan(
        SimpleNamespace(scan_staged_entries=scan), payload, None, cancel,
    )
    assert [item.staged_para_idx for item in result] == [5, 6, 7]
    assert [item.staged_para_dup_rank for item in result] == ranks
    assert bool(warnings) == (status in {"missing", "wrong", "outside"})
    assert stopped == (status == "cancelled")
    assert payload == dict(staged_entries=rows[offset:], stitched_slice=staged[offset:],
                           chunk_offset=offset, chunk_dup_ranks=ranks, context_lines=context)


@pytest.fixture
def snapshot_desk(desk, monkeypatch):
    # Synthetic stamps only. Never enumerate or open a user's dictionaries.
    desk.stamp = b"synthetic-A"
    monkeypatch.setattr(f8_snapshot, "dictionary_stamp", lambda: desk.stamp)
    monkeypatch.setattr(scheduler, "dictionary_stamp", lambda: desk.stamp)
    yield desk
    assert all(worker.closed == 1 for worker in desk.workers)


def _run_snapshot(desk, rows, staged, previous=None, **kwargs):
    desk.scans.clear()
    with scheduler.IsolatedHancomEngine() as engine:
        engine.capture_f8 = True
        engine.previous_f8 = previous
        result = engine.scan_staged_entries(
            rows, desk.options, desk.whitelist, stitched_slice=staged, **kwargs,
        )
        assert engine.previous_f8 is None
        return engine, result


def _replace_text(rows, staged, index, text):
    record = rows[index][0]
    record.text = staged[index].virtual_text = text
    rows[index] = (record, text)


def test_incremental_identical_requests_replay_raw_findings_without_teacher_edits(snapshot_desk):
    desk = snapshot_desk
    rows, staged = document()
    cold, result = _run_snapshot(desk, rows, staged)
    assert_full(result, len(rows))
    assert cold.f8_snapshot is not None and cold.reused_slices == 0
    assert cold.f8_total == len(desk.scans) == 3
    original = result[0][0]
    original.selected = False
    original.reviewed = True
    original.selected_replacement = "교사가 바꾼 교정어"
    original.suggestions.clear()
    original.action = IssueAction.USER_SKIPPED
    original.segment_targets.append({"char_start": 999})

    # A fresh parse creates new Python objects with the same coordinate graph.
    rows, staged = document()
    warm, replay = _run_snapshot(desk, rows, staged, cold.f8_snapshot)
    assert not desk.scans and warm.reused_slices == warm.f8_total == 3
    assert warm.f8_snapshot.started == cold.f8_snapshot.started
    assert_full(replay, len(rows))
    restored = replay[0][0]
    assert restored is not original and restored.selected and not restored.reviewed
    assert restored.action == IssueAction.PENDING and restored.suggestions == ["왠지"]
    assert not restored.segment_targets
    restored.selected_replacement = "다시 변경"
    _, repeated = _run_snapshot(desk, rows, staged, warm.f8_snapshot)
    assert not desk.scans
    assert_full(repeated, len(rows))
    # A full run cannot consume previous results implicitly.
    fresh, again = _run_snapshot(desk, rows, staged)
    assert len(desk.scans) == 3 and not fresh.reused_slices
    assert_full(again, len(rows))


def test_incremental_uneven_paragraphs_use_same_plan_even_when_workers_start_immediately(
    snapshot_desk, monkeypatch,
):
    desk = snapshot_desk
    rows, staged = document()
    for i in range(len(rows)):
        _replace_text(rows, staged, i, "웬지 " + "가나다라 " * (60 + i % 6) + "차분함.")
    # Ensure launch latency cannot determine the validity of a matching request.
    original_wait = scheduler.wait
    monkeypatch.setattr(scheduler, "wait", lambda futures, timeout: original_wait(futures, timeout=5))
    cold, baseline = _run_snapshot(desk, rows, staged)
    assert len(desk.scans) == cold.f8_total == 3
    warm, actual = _run_snapshot(desk, rows, staged, cold.f8_snapshot)
    assert actual == baseline
    assert not desk.scans and warm.reused_slices == warm.f8_total == 3


@pytest.mark.parametrize("change", ["text", "location", "segment", "overlap", "rank"])
def test_incremental_rescans_only_intervals_covering_changed_input(snapshot_desk, change):
    desk = snapshot_desk
    rows, staged = document()
    index = partition(rows, 3)[1].start if change == "overlap" else 22
    # Keep the edited line unique to avoid changing subsequent duplicate ranks.
    _replace_text(rows, staged, index, rows[index][1].replace("갑", "병").replace("을", "병"))
    record, text = rows[index]
    seg = ParagraphSegment(record, "S", 12, text, 0, 0, len(text))
    staged[index].segments = [seg]
    cold, _ = _run_snapshot(desk, rows, staged)
    expected = [(a, b) for _, a, b, _ in desk.scans if a <= index < b]
    assert len(expected) == (2 if change == "overlap" else 1)
    args = {}
    if change in ("text", "overlap"):
        _replace_text(rows, staged, index, text.replace("병", "정"))
        seg.orig_para_text = record.text
    elif change == "location":
        record.location = "다른 위치"
    elif change == "segment":
        seg.para_uid += 1
    else:
        ranks = scheduler.compute_para_dup_ranks(rows)
        ranks[index] += 9
        args["chunk_dup_ranks"] = ranks
    warm, result = _run_snapshot(desk, rows, staged, cold.f8_snapshot, **args)
    assert sorted((a, b) for _, a, b, _ in desk.scans) == sorted(expected)
    assert warm.reused_slices == 3 - len(expected)
    assert warm.f8_snapshot.started == cold.f8_snapshot.started
    _, baseline = _run_snapshot(desk, rows, staged, **args)
    assert result == baseline


def test_incremental_changed_distant_spacing_context_invalidates_dependent_slice(snapshot_desk):
    desk = snapshot_desk
    rows, staged = document()
    _replace_text(rows, staged, 1, "입체 도형을 살펴봄.")
    _replace_text(rows, staged, 46, "입체도형에서 규칙을 찾음.")
    cold, _ = _run_snapshot(desk, rows, staged)
    first, _, last = partition(rows, 3)
    before = next(p for _, a, _, p in desk.scans if a == last.first)
    assert before["context_lines"] == [rows[1][1]]
    _replace_text(rows, staged, 1, "입체 도형을 그려봄.")
    warm, result = _run_snapshot(desk, rows, staged, cold.f8_snapshot)
    assert warm.reused_slices == 1
    assert sorted((a, b) for _, a, b, _ in desk.scans) == [(p.first, p.end) for p in (first, last)]
    after = next(p for _, a, _, p in desk.scans if a == last.first)
    assert before["staged_entries"] == after["staged_entries"]
    assert after["context_lines"] == [rows[1][1]]
    _, baseline = _run_snapshot(desk, rows, staged)
    assert result == baseline


@pytest.mark.parametrize("change", [
    "option", "whitelist", "version", "unknown-version", "dictionary",
    "unreadable-dictionary", "expired", "future", "single-worker",
])
def test_incremental_invalid_environment_runs_all_intervals(snapshot_desk, change):
    desk = snapshot_desk
    rows, staged = document()
    cold, _ = _run_snapshot(desk, rows, staged)
    previous = cold.f8_snapshot
    if change == "option":
        desk.options.school_corrections["합성"] = "변경"
    elif change == "whitelist":
        desk.whitelist.custom_words.add("추가어")
    elif change in ("version", "unknown-version"):
        version = "14.0.0" if change == "version" else "unknown"
        first = len(desk.workers)
        desk.versions.update({i: version for i in range(first, first + desk.capacity)})
    elif change == "dictionary":
        desk.stamp = b"synthetic-B"
    elif change == "unreadable-dictionary":
        desk.stamp = None
    elif change == "expired":
        previous = replace(previous, started=previous.started - 1800)
    elif change == "future":
        previous = replace(previous, started=previous.started + 3600)
    else:
        desk.capacity = 1
    warm, actual = _run_snapshot(desk, rows, staged, previous)
    assert_full(actual, len(rows))
    assert warm.reused_slices == 0 and len(desk.scans) == desk.capacity
    if change in ("unreadable-dictionary", "unknown-version", "single-worker"):
        assert warm.f8_snapshot is None
    else:
        assert warm.f8_snapshot is not None
        assert warm.f8_snapshot.version == warm.hwp_version and warm.f8_snapshot.stamp == desk.stamp


@pytest.mark.parametrize("new_stamp", [None, b"synthetic-B"])
def test_incremental_dictionary_change_during_review_rechecks_entire_document(
    snapshot_desk, monkeypatch, new_stamp,
):
    desk = snapshot_desk
    rows, staged = document()
    cold, _ = _run_snapshot(desk, rows, staged)
    rows[22][0].location = "변경"
    stamps = iter((desk.stamp, new_stamp))
    monkeypatch.setattr(scheduler, "dictionary_stamp", lambda: next(stamps))
    engine, result = _run_snapshot(desk, rows, staged, cold.f8_snapshot)
    assert_full(result, len(rows))
    middle = partition(rows, 3)[1]
    assert [(a, b) for _, a, b, _ in desk.scans] == [(middle.first, middle.end), (0, len(rows))]
    assert not engine.reused_slices and engine.f8_snapshot is None


@pytest.mark.parametrize("fault", ["before", "during", "worker-cancel", "disconnected", "boundary", "warning"])
def test_incremental_unsafe_results_are_never_captured_or_silently_combined(snapshot_desk, fault):
    desk = snapshot_desk
    rows, staged = document()
    cold, _ = _run_snapshot(desk, rows, staged)
    # A fresh middle slice shares both its boundaries with replayed neighbours.
    rows[22][0].location = "변경"
    cancel = Event()
    if fault == "before":
        cancel.set()

    def interrupt(worker, start, end, hits, event):
        if start == 0 and end == len(rows):
            return
        if fault == "during":
            event.set()
        elif fault == "worker-cancel":
            return hits[:1], [], True
        elif fault == "disconnected":
            worker.healthy = False
            raise scheduler.WorkerUnavailable("connection lost")
        elif fault == "boundary":
            hits[0].selected_replacement = "이전 구간과 불일치"
            hits[2].selected_replacement = "폐기할 결과"
        elif fault == "warning":
            return hits[:1], ["incomplete"], False

    desk.scans.clear()
    desk.on_scan = interrupt
    with scheduler.IsolatedHancomEngine() as engine:
        engine.capture_f8 = True
        engine.previous_f8 = cold.f8_snapshot

        def rerun():
            return engine.scan_staged_entries(
                rows, desk.options, desk.whitelist, stitched_slice=staged, cancel_event=cancel,
            )

        if fault == "disconnected":
            with pytest.raises(scheduler.WorkerUnavailable):
                rerun()
        elif fault in ("boundary", "warning"):
            assert_full(rerun(), len(rows))
            assert desk.scans[-1][1:3] == (0, len(rows))
            assert len(desk.scans) == (2 if fault == "boundary" else 3)
        else:
            assert rerun() == ([], [], True)
            assert len(desk.scans) == (0 if fault == "before" else 1)
        assert engine.previous_f8 is None and engine.f8_snapshot is None
        assert not engine.reused_slices


def test_incremental_disabled_ignores_supplied_snapshot_and_never_reads_dictionary(snapshot_desk, monkeypatch):
    desk = snapshot_desk
    rows, staged = document()
    cold, _ = _run_snapshot(desk, rows, staged)
    desk.scans.clear()
    monkeypatch.setattr(scheduler, "dictionary_stamp", lambda: pytest.fail("unexpected dictionary access"))
    with scheduler.IsolatedHancomEngine() as engine:
        engine.previous_f8 = cold.f8_snapshot
        assert_full(engine.scan_staged_entries(rows, desk.options, desk.whitelist, stitched_slice=staged), len(rows))
        assert len(desk.scans) == 3 and not engine.reused_slices
        assert engine.previous_f8 is None and engine.f8_snapshot is None


def test_cancel_during_last_dictionary_check_drops_snapshot(snapshot_desk, monkeypatch):
    rows, staged = document()
    cold, _ = _run_snapshot(snapshot_desk, rows, staged)
    cancel = Event()
    calls = []

    def read_stamp():
        if calls:
            cancel.set()
        calls.append(True)
        return snapshot_desk.stamp

    monkeypatch.setattr(scheduler, "dictionary_stamp", read_stamp)
    engine, result = _run_snapshot(snapshot_desk, rows, staged, cold.f8_snapshot, cancel_event=cancel)
    assert result == ([], [], True)
    assert engine.f8_snapshot is None and engine.reused_slices == 0
