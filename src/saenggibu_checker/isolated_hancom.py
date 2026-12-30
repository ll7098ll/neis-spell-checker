"""Use private Hancom processes for F8, keeping all document I/O in the caller."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed, wait
import os
import threading
import time

from .desktop_worker import DesktopWorker, WorkerUnavailable
from .hwp_engine import HancomSpellEngine
from .f8_snapshot import F8Snapshot, dictionary_stamp, request_key
from .nocom_engine import NoComHancomEngine
from .scan_partition import BoundaryMismatch, compact_plan, merge, partition
from .spacing_filter import compute_para_dup_ranks


def worker_count(entries, available_mb: int, processors: int) -> int:
    """Leave memory for the reviewer and other applications on school PCs."""
    length = sum(len(text) for _, text in entries)
    return max(1, min(6, processors - 2, (available_mb - 1200) // 650,
                      len(entries) // 12, length // 4200))


def _capacity(entries):
    import win32api
    try:
        available = win32api.GlobalMemoryStatusEx()["AvailPhys"] // (1024 * 1024)
    except Exception:
        return 1
    return worker_count(entries, available, os.cpu_count() or 1)


def _close_all(workers):
    if workers:
        with ThreadPoolExecutor(max_workers=len(workers)) as pool:
            list(pool.map(lambda worker: worker.close(), workers))


class IsolatedHancomEngine(HancomSpellEngine):
    """Reuse a pool across a batch. The controller never creates a live COM object."""

    def __init__(self):
        super().__init__(stealth=True)
        self.workers = []
        self.capture_f8 = False
        self.previous_f8 = self.f8_snapshot = None
        self.reused_slices = self.f8_total = 0

    def start(self, stealth=True):
        primary = DesktopWorker().start()
        self.workers.append(primary)
        self.hwp_version = primary.version

    def all_tracked_pids(self):
        return {w.hwp_pid for w in self.workers if w.hwp_pid}

    def close(self):
        workers, self.workers = self.workers, []
        _close_all(workers)

    def convert_hwp_to_hwpx(self, src_hwp, dst_hwpx):
        # Opening a legacy file can require the user's explicit approval.
        # Only staged plain text is ever supplied to a private COM desktop.
        with HancomSpellEngine(stealth=True) as converter:
            converter.convert_hwp_to_hwpx(src_hwp, dst_hwpx)

    def _resize(self, target):
        stale = [w for w in self.workers if not w.healthy]
        self.workers = [w for w in self.workers if w.healthy]
        _close_all(stale + self.workers[target:])
        self.workers = self.workers[:target]

    @staticmethod
    def _open_worker(cancel_event):
        if cancel_event is not None and cancel_event.is_set():
            return None
        try:
            worker = DesktopWorker()
            worker.start_cancel = cancel_event
            return worker.start()
        except Exception:
            return None

    def _accept(self, worker):
        if not worker:
            return False
        if worker.hwp_pid in self.all_tracked_pids() or worker.version != self.hwp_version:
            worker.close()
            return False
        self.workers.append(worker)
        return True

    def _prepare(self, pool, target, cancel_event):
        """Publish ready desktops immediately, leaving slow launches in flight."""
        self._resize(target)
        futures = [pool.submit(self._open_worker, cancel_event)
                   for _ in range(target - len(self.workers))]
        if not futures:
            return []
        # Resolve immediate failures before committing to partition boundaries.
        ready, pending = wait(futures, timeout=0.04)
        for future in futures:
            if future in ready:
                self._accept(future.result())
        return list(pending)

    def scan_staged_entries(
        self, staged_entries, options, whitelist, progress_cb=None, cancel_event=None,
        chunk_offset=0, chunk_dup_ranks=None, stitched_slice=None,
    ):
        def stopped():
            return cancel_event is not None and cancel_event.is_set()

        def emit(p, msg):
            if progress_cb and not stopped():
                progress_cb(p, msg)

        self.f8_snapshot = None
        self.reused_slices = self.f8_total = 0
        previous, self.previous_f8 = self.previous_f8, None
        if not staged_entries or stopped():
            return [], [], stopped()
        ranks = chunk_dup_ranks if chunk_dup_ranks is not None else compute_para_dup_ranks(staged_entries)
        target = _capacity(staged_entries) if chunk_offset == 0 else 1

        def payload(part, contexts):
            a, b = part.first, part.end
            return dict(
                staged_entries=staged_entries[a:b], options=options, whitelist=whitelist,
                chunk_offset=chunk_offset + a, chunk_dup_ranks=ranks[a:b],
                context_lines=contexts.get(a, []),
                stitched_slice=stitched_slice[a:b] if stitched_slice is not None else None,
            )

        started = time.monotonic()
        capture = self.capture_f8 and target > 1 and self.hwp_version not in ("", "unknown")
        stamp = dictionary_stamp() if capture else None
        saved = {}
        if stamp is not None and previous and previous.current(self.hwp_version, stamp):
            # Compute the normal cold-start plan first. Only exact matches to
            # requests we would send to F8 on this run may avoid a new worker.
            slices, contexts = compact_plan(staged_entries, target, startup_words=125)
            keys = [request_key(payload(part, contexts)) for part in slices]
            saved = previous.lookup(keys)
            if saved:
                started = previous.started  # a recheck never refreshes the original expiry
        needed = max(1, target - len(saved))
        if needed > 1:
            emit(20, "한글 병렬 검사를 위한 전용 작업 공간을 준비합니다.")
        with ThreadPoolExecutor(max_workers=needed, thread_name_prefix="hancom-start") as starters:
            pending = self._prepare(starters, needed, cancel_event)
            try:
                if stopped():
                    return [], [], True
                if not saved:
                    count = len(self.workers) + len(pending)
                    if not count:
                        raise WorkerUnavailable("검사에 사용할 독립 한글 창이 없습니다.")
                    slices, contexts = compact_plan(
                        staged_entries, count, startup_words=125 if pending or capture else 20,
                    )
                    keys = ([request_key(payload(part, contexts)) for part in slices]
                            if stamp is not None else [])
                requests = [payload(part, contexts) for part in slices]
                whole = payload(partition(staged_entries, 1)[0], {})
                self.f8_total = len(slices)
                msg = f"한글 맞춤법 검사 · {len(staged_entries)}문단 · {len(slices)}개 구간"
                if saved:
                    msg += f" · 동일한 {len(saved)}개 구간은 이전 결과 사용"
                emit(21, msg)
                return self._schedule(requests, whole, slices, pending, cancel_event, emit,
                                      saved, keys, stamp, started)
            finally:
                # Reap any worker whose launch completed during cancellation,
                # a planning failure, or a progress callback exception.
                for future in pending:
                    if not future.cancel():
                        late = future.result()
                        if late:
                            late.close()

    def _schedule(self, requests, whole, slices, pending, cancel_event, emit,
                  saved, keys, stamp, started):
        def stopped():
            return cancel_event is not None and cancel_event.is_set()

        if stopped():
            return [], [], True
        available = list(self.workers)
        count = len(slices)
        progress_lock = threading.Lock()
        percentages = [89 if i in saved else 21 for i in range(count)]

        def report(index, p):
            with progress_lock:
                percentages[index] = max(percentages[index], min(89, p))
                complete = percentages.count(89)
                emit(sum(percentages) // count, f"한글 맞춤법 검사 · {count}개 구간 중 {complete}개 완료")

        def retry(request, failed=None):
            candidates = sorted(available, key=lambda w: w is failed)
            for worker in candidates:
                if stopped():
                    return [], [], True
                if worker.healthy:
                    try:
                        return worker.scan(request, None, cancel_event)
                    except WorkerUnavailable:
                        continue
            raise WorkerUnavailable("한글 전용 연결이 끊겼습니다. 로컬 점검 결과를 확인하세요.")

        if count == 1 and available:
            result = available[0].scan(requests[0], emit, cancel_event)
            if result[1] and not (stopped() or result[2]):
                return retry(requests[0])
            return result

        def task(worker, i):
            try:
                return worker.scan(requests[i], lambda p, _: report(i, p), cancel_event)
            except WorkerUnavailable:
                return None
            finally:
                report(i, 89)

        results = [(saved[i], [], False) if i in saved else None for i in range(count)]
        assigned = {}
        todo = iter(i for i in range(count) if i not in saved)
        with ThreadPoolExecutor(max_workers=count, thread_name_prefix="hancom-scan") as pool:
            running = {}

            def assign(worker):
                i = next(todo, None)
                if i is not None and not stopped():
                    assigned[i] = worker
                    running[i] = pool.submit(task, worker, i)

            for worker in available:
                assign(worker)
            for future in as_completed(tuple(pending)):
                pending.remove(future)
                if self._accept(future.result()):
                    available.append(self.workers[-1])
                    assign(available[-1])
            for i, future in running.items():
                results[i] = future.result()
            # Late launch failures leave exact unassigned intervals to retry.
        if stopped() or any(r and r[2] for r in results):
            return [], [], True

        # Never silently drop a failed slice or trust a boundary mismatch.
        valid = [worker for worker in available if worker.healthy]
        if not valid:
            raise WorkerUnavailable("한글 검사가 중단됐습니다. 로컬 점검 결과를 확인하세요.")
        for i, result in enumerate(results):
            if result is None or result[1]:
                emit(89, f"한글 검사 {i + 1}구간을 다시 확인합니다.")
                results[i] = retry(requests[i], assigned.get(i))
                if stopped() or results[i][2]:
                    return [], [], True

        try:
            if any(r[1] for r in results):
                raise BoundaryMismatch("미완료 구간")
            batches = [r[0] for r in results]
            combined = merge(slices, batches)
            if stamp is not None and not stopped():
                if stamp == dictionary_stamp():
                    self.f8_snapshot = F8Snapshot.capture(self.hwp_version, stamp, started, keys, batches)
                    self.reused_slices = len(saved)
                elif saved:
                    raise BoundaryMismatch("검사 중 한글 사용자 사전이 바뀌었습니다.")
            if stopped():
                self.f8_snapshot = None
                self.reused_slices = 0
                return [], [], True
            return combined, [], False
        except BoundaryMismatch:
            emit(89, "구간별 검사 결과를 대조하기 위해 문서 전체를 원래 순서로 다시 검사합니다.")
            return retry(whole)


class IsolatedNoComEngine(NoComHancomEngine):
    """Never launch a compatibility window on the user's input desktop."""

    def scan_stitched_document(
        self, staged_paragraphs, cell_records, options, whitelist, progress_cb=None, cancel_event=None,
    ):
        if cancel_event and cancel_event.is_set():
            return [], [], True
        worker = DesktopWorker("nocom")
        try:
            worker.start()
            return worker.scan(dict(
                staged_paragraphs=staged_paragraphs, cell_records=cell_records,
                options=options, whitelist=whitelist,
            ), progress_cb, cancel_event)
        except Exception:
            warnings = ["한글을 별도 작업 공간에서 실행할 수 없어 로컬 검사만 진행했습니다."]
            return self._finish_scan(
                [], warnings, bool(cancel_event and cancel_event.is_set()),
                progress_cb or (lambda p, m: None), cell_records, staged_paragraphs, options, whitelist,
            )
        finally:
            worker.close()
