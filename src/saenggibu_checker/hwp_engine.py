"""Ultra-fast 100% offline, stealth-background Hancom COM + Win32/UIA engine.

Key speed & accuracy architecture:
- Stage 1 (`scan_document`):
  1) Extracts ONLY teacher-authored narrative text into a lightweight table-free staging buffer.
  2) Runs Hancom's built-in `SpellingCheck` invisibly (up to two verified independent windows for large docs).
  3) Records exact `(staged_para_idx, staged_para_text, staged_para_dup_rank, char_start, char_end)`
     plus scans ALL continuous spaces (2+ spaces, tabs, full-width spaces).
- Stage 2 uses the shared XML writer with exact paragraph and range verification.
"""

from __future__ import annotations

import gc
import logging
import os
import re
import threading
import time
import zipfile
from pathlib import Path
from lxml import etree

from saenggibu_checker.hwp_compat import (
    SpellDialogAdapter,
    dismiss_popup_hwnd,
    make_window_stealth,
    post_alt_key,
    post_close_window,
    post_key,
    scan_hancom_windows,
    unhide_window,
)
from .quiet_hancom import current_window, quiet_spell_windows
from saenggibu_checker.hwpx_parser import strip_neis_system_lines
from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues
from saenggibu_checker.models import (
    CellRecord,
    CheckOptions,
    EngineMode,
    HancomCapabilities,
    HancomStatus,
    IssueAction,
    IssueKind,
    ProgressCallback,
    SpellIssue,
    StitchedParagraph,
)
from saenggibu_checker.security import (
    COM_PROGID_CANDIDATES,
    DEFAULT_MODULE_NAME,
    ensure_security_module,
    get_running_hwp_pids,
    parse_hancom_version_info,
)
from saenggibu_checker.spacing_filter import (
    classify_spell_issue,
    compute_para_dup_ranks,
    deduplicate_stage1_issues,
    default_selected_for_kind,
    detect_extra_obvious_spacing_issues,
    mark_document_repeated_terms,
    review_hancom_suggestions,
    match_neis_system_exclusion,
    sanitize_obvious_spacing_suggestions,
)
from saenggibu_checker.table_stitcher import resolve_issue_on_stitched_paragraph
from saenggibu_checker.whitelist import (
    WhitelistMatcher,
    normalize_hwp_preserve_spaces,
    normalize_hwp_token,
)

logger = logging.getLogger(__name__)

_ALT_SUFFIX_RE = re.compile(r"\s*ALT\+[A-Z]\s*$")
_SPAWN_LOCK = threading.Lock()


def _clean_alt_hint(text: str) -> str:
    if not text:
        return ""
    return normalize_hwp_token(_ALT_SUFFIX_RE.sub("", text).strip())


def _read_ctrl_text(ctrl) -> str:
    """Ultra-fast (~0.5ms) UIA text reader: Hancom WPF controls expose live text directly in .Name."""
    try:
        name = ctrl.Name
        if name and name.strip():
            return name.strip()
    except Exception:
        pass
    try:
        vp = ctrl.GetValuePattern()
        if vp and vp.Value:
            return str(vp.Value).strip()
    except Exception:
        pass
    try:
        tp = ctrl.GetTextPattern()
        if tp:
            txt = tp.DocumentRange.GetText(-1)
            if txt and txt.strip():
                return txt.strip()
    except Exception:
        pass
    return ""


def _make_window_stealth(hwnd: int) -> None:
    if not hwnd:
        return
    try:
        import win32con
        import win32gui

        if not win32gui.IsWindow(hwnd):
            return
        ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        new_ex = (
            (ex | win32con.WS_EX_LAYERED | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_TRANSPARENT | win32con.WS_EX_NOACTIVATE)
            & ~win32con.WS_EX_APPWINDOW
        )
        if new_ex != ex:
            win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, new_ex)
        win32gui.SetLayeredWindowAttributes(hwnd, 0, 0, win32con.LWA_ALPHA)
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_BOTTOM,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
        )
    except Exception:
        pass


def _post_alt_key(hwnd: int, letter: str) -> None:
    if not hwnd:
        return
    try:
        import win32con
        import win32gui

        vk = ord(letter.upper())
        ch = ord(letter.lower())
        lparam_down = (1 << 29) | 1
        lparam_up = lparam_down | (1 << 30) | (1 << 31)
        win32gui.PostMessage(hwnd, win32con.WM_SYSKEYDOWN, vk, lparam_down)
        win32gui.PostMessage(hwnd, win32con.WM_SYSCHAR, ch, lparam_down)
        win32gui.PostMessage(hwnd, win32con.WM_SYSKEYUP, vk, lparam_up)
    except Exception:
        pass


def _post_close_window(hwnd: int) -> None:
    if not hwnd:
        return
    try:
        import win32con
        import win32gui

        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    except Exception:
        pass


def _post_key(hwnd: int, vk: int) -> None:
    if not hwnd:
        return
    try:
        import win32con
        import win32gui

        win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, vk, 1)
        win32gui.PostMessage(hwnd, win32con.WM_KEYUP, vk, (1 << 30) | (1 << 31) | 1)
    except Exception:
        pass


def _find_spell_and_popup_hwnds_fast(target_pid: int | None) -> tuple[int, int, str]:
    """Ultra-fast (~0.2ms) Win32 EnumWindows search supporting both HwndWrapper and DialogImpl."""
    import win32gui
    import win32process

    spell_hwnd = 0
    popup_hwnd = 0
    popup_title = ""

    def cb(hwnd, _):
        nonlocal spell_hwnd, popup_hwnd, popup_title
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if target_pid is not None:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid != target_pid:
                    return True
            cls = win32gui.GetClassName(hwnd) or ""
            title = win32gui.GetWindowText(hwnd) or ""
            if cls == "FrameWindowImpl" or not title:
                return True
            if "맞춤법 검사/교정" in title:
                spell_hwnd = hwnd
            elif any(k in title for k in ("맞춤법 검사기", "끝까지", "끝냈", "틀린 곳", "알림", "확인", "한글")):
                popup_hwnd = hwnd
                popup_title = title
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        pass
    return spell_hwnd, popup_hwnd, popup_title


def _cache_spell_dialog_controls(spell_win) -> dict[str, object]:
    """Walk the UIA tree of the spellcheck dialog ONCE and cache child control references."""
    docs: list[object] = []
    edits: list[object] = []
    lists: list[object] = []
    btns: dict[str, object] = {}

    def walk(node, depth: int = 0) -> None:
        if depth > 6:
            return
        try:
            ct = node.ControlTypeName
            if ct == "DocumentControl":
                docs.append(node)
            elif ct == "EditControl":
                edits.append(node)
            elif ct == "ListControl":
                lists.append(node)
            elif ct == "ButtonControl":
                key = (node.Name or node.AutomationId or f"btn_{len(btns)}").strip()
                btns[key] = node
            for ch in node.GetChildren():
                walk(ch, depth + 1)
        except Exception:
            pass

    walk(spell_win)
    start_btn = next((b for k, b in btns.items() if k.startswith("시작")), None)
    return {
        "doc0": docs[0] if len(docs) >= 1 else None,
        "doc1": docs[1] if len(docs) >= 2 else None,
        "edit0": edits[0] if len(edits) >= 1 else None,
        "edit1": edits[1] if len(edits) >= 2 else None,
        "list0": lists[0] if len(lists) >= 1 else None,
        "start_btn": start_btn,
    }


def _read_cached_fields(
    cache: dict[str, object],
    read_help: bool = True,
    read_list: bool = False,
) -> tuple[str, str, list[str], str, str]:
    """Read cached controls via fast .Name lookup (~2ms total); only enumerate ListControl when needed."""
    doc0 = cache.get("doc0")
    doc1 = cache.get("doc1")
    edit0 = cache.get("edit0")
    edit1 = cache.get("edit1")
    list0 = cache.get("list0")

    context = normalize_hwp_token(_read_ctrl_text(doc0)) if doc0 is not None else ""
    first_edit = _clean_alt_hint(_read_ctrl_text(edit0)) if edit0 is not None else ""
    category = _clean_alt_hint(_read_ctrl_text(edit1)) if edit1 is not None else ""
    help_text = normalize_hwp_token(_read_ctrl_text(doc1)) if (read_help and doc1 is not None) else ""

    suggestions: list[str] = []
    if read_list and list0 is not None:
        try:
            for li in list0.GetChildren():
                if li.ControlTypeName == "ListItemControl":
                    val = _read_ctrl_text(li)
                    if val:
                        suggestions.append(normalize_hwp_token(val))
        except Exception:
            pass
    if first_edit and not suggestions:
        suggestions.append(first_edit)
    return context, help_text, suggestions, category, first_edit


def _locate_in_para(para_text: str, word: str, approx_end_pos: int, para_id: int = 0) -> tuple[int, int, str]:
    """Locate exact (char_start, char_end, left_biased_anchor) of `word` inside single-line `para_text`."""
    if not para_text or not word:
        return -1, -1, word
    matches = [m.start() for m in re.finditer(re.escape(word), para_text)]
    if not matches:
        return -1, -1, word
    adj_end = max(0, approx_end_pos - (16 if para_id == 0 else 0))
    if len(matches) > 1:
        exact = [idx for idx in matches
                 if len(para_text[:idx + len(word)].encode("utf-16-le")) // 2 == adj_end]
        if len(exact) != 1:
            return -1, -1, word
        best_s = exact[0]
    else:
        best_s = matches[0]
    best_e = best_s + len(word)
    anchor_s = max(0, best_s - 8)
    anchor = para_text[anchor_s:best_e]
    return best_s, best_e, (anchor if word in anchor else word)


def verify_hwpx_integrity_fast(hwpx_path: Path) -> bool:
    try:
        if not hwpx_path.exists() or hwpx_path.stat().st_size == 0:
            return False
        with zipfile.ZipFile(hwpx_path, "r") as zf:
            names = set(zf.namelist())
            if "Contents/header.xml" not in names or "Contents/section0.xml" not in names:
                return False
            etree.fromstring(zf.read("Contents/header.xml"))
            for n in names:
                if re.match(r"^Contents/section\d+\.xml$", n, re.IGNORECASE):
                    etree.fromstring(zf.read(n))
        return True
    except Exception:
        return False


class HancomSpellEngine:
    """Reusable high-speed stealth-background Hancom COM + Win32/UIA controller (2010~2024 compatible)."""

    def __init__(self, stealth: bool = True) -> None:
        self._hwp = None
        self._spawned_pids: set[int] = set()
        self._child_pids: set[int] = set()
        self._pids_lock = threading.Lock()
        self._target_pid: int | None = None
        self._frame_hwnd = 0
        self._before_start = 0
        self._com_initialized = False
        self._stealth = stealth
        self.hwp_version: str = ""
        self._shared_instance = False
        self._manual_tc_state: bool = False
        self.capabilities = HancomCapabilities(
            status=HancomStatus.COM_READY,
            engine_mode=EngineMode.COM,
        )

    def all_tracked_pids(self) -> set[int]:
        with self._pids_lock:
            return set(self._spawned_pids) | set(self._child_pids)

    def _register_child_pids(self, pids: set[int]) -> None:
        with self._pids_lock:
            self._child_pids.update(pids)

    def _unregister_child_pids(self, pids: set[int]) -> None:
        with self._pids_lock:
            self._child_pids.difference_update(pids)

    def __enter__(self) -> "HancomSpellEngine":
        try:
            self.start(stealth=self._stealth)
        except Exception:
            self.close()
            raise
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _dispatch_hancom_com(self):
        """Try all Hancom ProgIDs (`HWPFrame.HwpObject`, `.2`, `.1`) via isolated DispatchEx."""
        import win32com.client as win32

        last_exc: Exception | None = None
        for prog_id in COM_PROGID_CANDIDATES:
            try:
                return win32.DispatchEx(prog_id), prog_id
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("한컴오피스 COM 객체를 생성할 수 없습니다.")

    def _probe_capabilities(self, prog_id: str, spawned_fresh_pid: bool) -> None:
        assert self._hwp is not None
        major, prod_label = parse_hancom_version_info(self.hwp_version)

        # Probe IsTrackChange safely (missing in Hancom 2014 / NEO / unpatched 2018 & 2020!)
        has_is_tc = False
        try:
            _ = bool(self._hwp.IsTrackChange)
            has_is_tc = True
        except Exception:
            has_is_tc = False

        # Track Change action (MenuExTrackChange) exists from 2014+ (major >= 9)
        supports_tc_action = has_is_tc or (major >= 9)
        supports_hwpx = major == 0 or major >= 9
        supports_multi = bool(spawned_fresh_pid) and (major == 0 or major >= 10)

        self.capabilities = HancomCapabilities(
            status=HancomStatus.COM_READY,
            engine_mode=EngineMode.COM,
            product_name=prod_label,
            version_raw=self.hwp_version,
            major_version=major,
            prog_id=prog_id,
            supports_is_track_change=has_is_tc,
            supports_track_change_action=supports_tc_action,
            supports_hwpx_io=supports_hwpx,
            supports_multi_instance=supports_multi,
            supports_field_memo=True,
            supports_markpen=True,
        )

    def start(self, stealth: bool = True) -> None:
        import pythoncom

        self._stealth = stealth
        if self._com_initialized:
            raise RuntimeError("이미 한글 검사를 준비했습니다.")
        pythoncom.CoInitialize()
        self._com_initialized = True
        ensure_security_module()

        spawned_fresh = False
        used_prog_id = "HWPFrame.HwpObject"
        with _SPAWN_LOCK:
            pre_pids = get_running_hwp_pids()
            import win32process

            self._before_start = current_window() if stealth else 0
            com, used_prog_id = self._dispatch_hancom_com()
            for _ in range(25):
                try:
                    hwnd = int(com.XHwpWindows.Item(0).WindowHandle)
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    if pid in pre_pids:
                        break
                    # A PID difference alone is not evidence that a process is ours.
                    if pid in get_running_hwp_pids() - pre_pids:
                        with self._pids_lock:
                            self._spawned_pids = {pid}
                        self._target_pid = pid
                        self._hwp = com
                        self._frame_hwnd = hwnd
                        spawned_fresh = True
                        break
                except Exception:
                    pass
                time.sleep(0.04)
            if not spawned_fresh:
                raise RuntimeError("한글 전용 창을 확인하지 못해 기존 문서를 보호하려고 자동화를 중단했습니다.")

        self._check_private_frame()
        if stealth:
            try:
                self._hwp.XHwpWindows.Item(0).Visible = False
            except Exception:
                pass

        try:
            self._hwp.RegisterModule("FilePathCheckDLL", DEFAULT_MODULE_NAME)
        except Exception as exc:
            logger.warning("RegisterModule failed: %s", exc)

        try:
            self.hwp_version = str(self._hwp.Version)
        except Exception:
            self.hwp_version = "unknown"

        self._probe_capabilities(used_prog_id, spawned_fresh)

        if not stealth:
            try:
                self._hwp.XHwpWindows.Item(0).Visible = True
            except Exception:
                pass

    def _open_with_security_guard(self, file_path: Path, fmt: str = "") -> bool:
        """Open file via COM while watching for hidden security-approval popups in stealth mode."""
        assert self._hwp is not None
        stop_ev = threading.Event()

        def _watch_sec() -> None:
            while not stop_ev.wait(0.25):
                ws = scan_hancom_windows(self._target_pid)
                if ws.security_popup_hwnd:
                    unhide_window(ws.security_popup_hwnd)

        watcher = threading.Thread(target=_watch_sec, daemon=True) if self._stealth else None
        if watcher is not None:
            watcher.start()
        try:
            resolved = str(file_path.resolve())
            ok = bool(self._hwp.Open(resolved, fmt, "forceopen:true"))
            if not ok and fmt:
                # Older Hancom builds occasionally reject explicit 'HWPX' arg -> retry auto-detect
                ok = bool(self._hwp.Open(resolved, "", "forceopen:true"))
            return ok
        finally:
            stop_ev.set()

    def close(self) -> None:
        import pythoncom

        hwp = self._hwp
        self._hwp = None
        quitting_pid = None
        if hwp is not None and self._target_pid in self._spawned_pids:
            try:
                # A user may have opened a new tab since the scan started.
                if (hwp.XHwpDocuments.Count <= 1 and hwp.XHwpWindows.Count == 1
                        and int(hwp.XHwpWindows.Item(0).WindowHandle) == self._frame_hwnd):
                    hwp.Quit()
                    quitting_pid = self._target_pid
            except Exception:
                logger.warning("한글 전용 창 종료 상태를 확인할 수 없습니다.")
            del hwp
            gc.collect()
        with self._pids_lock:
            self._spawned_pids.clear()
            self._child_pids.clear()
        self._target_pid = None

        self._frame_hwnd = 0
        self._before_start = 0
        if self._com_initialized:
            self._com_initialized = False
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

        # COM returns before the background worker has finished shutting down.
        # Observe it for a bounded interval. Never terminate a process by PID.
        if quitting_pid is not None:
            deadline = time.monotonic() + 4.0
            while quitting_pid in get_running_hwp_pids() and time.monotonic() < deadline:
                time.sleep(0.1)

    def _check_private_frame(self) -> None:
        hwp = self._hwp
        if (hwp is None or self._target_pid not in self._spawned_pids
                or hwp.XHwpWindows.Count != 1 or hwp.XHwpDocuments.Count != 1
                or int(hwp.XHwpWindows.Item(0).WindowHandle) != self._frame_hwnd):
            raise RuntimeError("한글 전용 창의 문서 구성이 바뀌어 기존 문서를 보호하려고 중단했습니다.")

    def _clear_staging_document(self) -> None:
        self._check_private_frame()
        self._hwp.Clear(1)

    def convert_hwp_to_hwpx(self, src_hwp: Path, dst_hwpx: Path) -> None:
        assert self._hwp is not None
        self._clear_staging_document()
        ok = self._open_with_security_guard(src_hwp, "")
        if not ok:
            raise RuntimeError(f"한글에서 파일을 열 수 없습니다: {src_hwp}")
        dst_hwpx.parent.mkdir(parents=True, exist_ok=True)
        self._check_private_frame()
        saved = self._hwp.SaveAs(str(dst_hwpx.resolve()), "HWPX", "")
        self._clear_staging_document()
        if not saved or not dst_hwpx.exists():
            raise RuntimeError(
                f"HWPX 변환 저장 실패 ({self.capabilities.product_name} {self.hwp_version}): {dst_hwpx}. "
                "구버전 한글(2010 등)은 HWPX 저장을 지원하지 않을 수 있습니다."
            )

    def _set_track_change(self, enable: bool) -> bool:
        """Version-safe Track Changes toggle (never crashes on Hancom 2014 / NEO / unpatched 2018-2020!)."""
        assert self._hwp is not None
        if self.capabilities.supports_is_track_change:
            try:
                current = bool(self._hwp.IsTrackChange)
                if current != enable:
                    self._hwp.HAction.Run("MenuExTrackChange")
                self._manual_tc_state = bool(self._hwp.IsTrackChange)
                return self._manual_tc_state
            except Exception:
                self.capabilities.supports_is_track_change = False

        if self.capabilities.supports_track_change_action:
            if self._manual_tc_state != enable:
                try:
                    if not self._hwp.HAction.Run("MenuExTrackChange"):
                        return False
                    self._manual_tc_state = enable
                except Exception:
                    self.capabilities.supports_track_change_action = False
                    return False
            return self._manual_tc_state
        return False

    def _insert_text(self, text: str) -> None:
        assert self._hwp is not None
        act = self._hwp.CreateAction("InsertText")
        pset = act.CreateSet()
        pset.SetItem("Text", text)
        if not act.Execute(pset):
            raise RuntimeError("한글에서 검사 문단을 입력하지 못했습니다.")

    def _safe_saveblock(self) -> str:
        assert self._hwp is not None
        try:
            val = self._hwp.GetTextFile("TEXT", "saveblock")
            return str(val or "")
        except Exception:
            return ""

    def _safe_get_pos(self) -> tuple[int, int, int]:
        assert self._hwp is not None
        try:
            pos = self._hwp.GetPos()
            return (int(pos[0]), int(pos[1]), int(pos[2]))
        except Exception:
            return (0, 0, 0)

    def _dismiss_popup_hwnd(self, pop_hwnd: int, pop_title: str) -> None:
        dismiss_popup_hwnd(pop_hwnd, pop_title, stealth=self._stealth)

    def _wait_state_advance_fast(
        self,
        prev_pos: tuple[int, int, int],
        prev_block: str,
        timeout_sec: float,
    ) -> tuple[int, str]:
        """Ultra-fast 8ms COM.GetPos polling; checks Win32 EnumWindows popup only if pos hasn't moved."""
        t0 = time.time()
        deadline = t0 + min(timeout_sec, 3.0)
        time.sleep(0.008)
        checks = 0
        while time.time() < deadline:
            cur_pos = self._safe_get_pos()
            if cur_pos != prev_pos:
                return 0, ""
            cur_block = self._safe_saveblock()
            if cur_block != prev_block:
                return 0, ""
            checks += 1
            if checks >= 3 and checks % 3 == 0:
                ws = scan_hancom_windows(self._target_pid)
                if ws.popup_hwnd:
                    if self._stealth:
                        make_window_stealth(ws.popup_hwnd)
                    return ws.popup_hwnd, ws.popup_title
            time.sleep(0.008)
        return 0, ""

    def scan_staged_entries(
        self,
        staged_entries: list[tuple[CellRecord, str]],
        options: CheckOptions,
        whitelist: WhitelistMatcher,
        progress_cb: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        chunk_offset: int = 0,
        chunk_dup_ranks: list[int] | None = None,
        stitched_slice: list[StitchedParagraph] | None = None,
    ) -> tuple[list[SpellIssue], list[str], bool]:
        """Scan an explicit slice of `(CellRecord, clean_line)` paragraphs using version-agnostic UIA adapter."""
        import uiautomation as auto
        import win32con
        import win32gui

        assert self._hwp is not None
        issues: list[SpellIssue] = []
        warnings: list[str] = []
        was_cancelled = False

        def emit(pct: int, msg: str) -> None:
            if progress_cb:
                progress_cb(pct, msg)

        if not staged_entries:
            return issues, warnings, False

        dup_ranks = chunk_dup_ranks if chunk_dup_ranks is not None else compute_para_dup_ranks(staged_entries)

        if cancel_event is not None and cancel_event.is_set():
            return [], [], True
        with quiet_spell_windows(
            self._target_pid, self._frame_hwnd,
            enabled=self._stealth and self._target_pid in self._spawned_pids,
            previous=self._before_start,
        ):
            self._clear_staging_document()
            self._set_track_change(False)

            staged_text = "\r\n".join(ln for _, ln in staged_entries)
            loaded = self._hwp.SetTextFile(staged_text, "TEXT", "")
            if not loaded:
                self._insert_text(staged_text)

            self._hwp.HAction.Run("MoveDocBegin")
            self._hwp.HAction.Run("SpellingCheck")

            dlg_hwnd = 0
            main_hwnd = 0
            pop_hwnd = 0
            pop_title = ""
            wait_deadline = time.time() + options.step_timeout_sec
            while time.time() < wait_deadline:
                if cancel_event is not None and cancel_event.is_set():
                    return [], [], True
                ws = scan_hancom_windows(self._target_pid)
                if ws.main_hwnd:
                    main_hwnd = ws.main_hwnd
                if ws.spell_hwnd or ws.popup_hwnd:
                    dlg_hwnd = ws.spell_hwnd
                    pop_hwnd = ws.popup_hwnd
                    pop_title = ws.popup_title
                    break
                time.sleep(0.025)

            if pop_hwnd and not dlg_hwnd:
                self._dismiss_popup_hwnd(pop_hwnd, pop_title)
                self._clear_staging_document()
                return issues, warnings, False

            if self._stealth and dlg_hwnd:
                make_window_stealth(dlg_hwnd)

            auto.InitializeUIAutomationInCurrentThread()
            try:
                adapter = SpellDialogAdapter.attach(dlg_hwnd, main_hwnd)
                if adapter is None:
                    warnings.append("맞춤법 검사 대화상자(또는 작업창)를 찾지 못했습니다.")
                    self._clear_staging_document()
                    return issues, warnings, False

                if adapter.needs_start():
                    init_pos = self._safe_get_pos()
                    init_blk = self._safe_saveblock()
                    transitioned = False
                    for attempt in range(5):
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        if attempt < 3:
                            adapter.trigger_start()
                        elif attempt == 3:
                            post_key(adapter.hwnd, win32con.VK_RETURN)
                        else:
                            post_alt_key(adapter.hwnd, adapter.start_mnemonic)
                        deadline_s = time.time() + 1.8
                        while time.time() < deadline_s:
                            if cancel_event is not None and cancel_event.is_set():
                                break
                            ws = scan_hancom_windows(self._target_pid)
                            if ws.popup_hwnd:
                                pop_hwnd, pop_title = ws.popup_hwnd, ws.popup_title
                                transitioned = True
                                break
                            if self._safe_saveblock() != init_blk or self._safe_get_pos() != init_pos:
                                transitioned = True
                                break
                            if not adapter.needs_start():
                                transitioned = True
                                break
                            time.sleep(0.02)
                        if transitioned:
                            break

                issue_idx = 0
                last_signature: tuple | None = None
                same_sig_total = 0
                seen_signatures: set[tuple[tuple[int, int, int], str]] = set()
                max_para_seen = -1

                for _step in range(1, options.max_steps + 1):
                    if cancel_event is not None and cancel_event.is_set():
                        was_cancelled = True
                        warnings.append("사용자 요청으로 분석이 중단되었습니다.")
                        break

                    if not pop_hwnd:
                        ws = scan_hancom_windows(self._target_pid)
                        pop_hwnd, pop_title = ws.popup_hwnd, ws.popup_title
                    if pop_hwnd:
                        self._dismiss_popup_hwnd(pop_hwnd, pop_title)
                        adapter.trigger_close()
                        time.sleep(0.05)
                        break

                    if not adapter.is_docked_pane and not win32gui.IsWindow(adapter.hwnd):
                        break

                    raw_saveblock = self._safe_saveblock()
                    norm_word = normalize_hwp_token(raw_saveblock)
                    cur_pos = self._safe_get_pos()

                    cur_sig = (cur_pos, norm_word)
                    if cur_sig == last_signature:
                        same_sig_total += 1
                        if same_sig_total <= 3:
                            adapter.trigger_skip()
                            pop_hwnd, pop_title = self._wait_state_advance_fast(cur_pos, raw_saveblock, 1.0)
                            continue
                        if adapter.is_start_ready_again():
                            adapter.trigger_close()
                            break
                        warnings.append(f"동일 위치 정체 Watchdog 탈출({norm_word!r} @ {cur_pos})")
                        break

                    if cur_sig in seen_signatures or (max_para_seen >= 0 and cur_pos[1] < max_para_seen - 2):
                        adapter.trigger_close()
                        time.sleep(0.05)
                        break

                    same_sig_total = 0
                    last_signature = cur_sig
                    seen_signatures.add(cur_sig)
                    if cur_pos[1] > max_para_seen:
                        max_para_seen = cur_pos[1]

                    para_id = cur_pos[1]
                    global_para_idx = chunk_offset + para_id if 0 <= para_id < len(staged_entries) else -1
                    st_para = (
                        stitched_slice[para_id]
                        if (stitched_slice is not None and 0 <= para_id < len(stitched_slice))
                        else None
                    )
                    if 0 <= para_id < len(staged_entries):
                        matched_rec, para_text = staged_entries[para_id]
                        para_dup_rank = dup_ranks[para_id]
                    else:
                        matched_rec, para_text, para_dup_rank = None, "", 0

                    student_hint = (
                        st_para.location_label
                        if st_para is not None
                        else (matched_rec.location if matched_rec is not None else "")
                    )
                    context, help_text, suggestions, category, _, wrong_hint = adapter.read_fields(
                        read_help=True, read_list=False
                    )
                    display_word = norm_word or wrong_hint or (context.split()[0] if context else "")

                    if suggestions and display_word == suggestions[0]:
                        adapter.trigger_skip()
                        pop_hwnd, pop_title = self._wait_state_advance_fast(cur_pos, raw_saveblock, options.step_timeout_sec)
                        continue

                    char_s, char_e, anchor = _locate_in_para(para_text, display_word, cur_pos[2], para_id=para_id)

                    is_neis_sys, neis_reason = match_neis_system_exclusion(
                        display_word,
                        context or para_text,
                        matched_rec,
                        para_text=para_text,
                        char_start=char_s,
                        char_end=char_e,
                        exclude_volunteer=options.exclude_volunteer_all,
                        exclude_club_names=options.exclude_club_names,
                    )
                    is_wl, wl_reason = (
                        (True, neis_reason)
                        if is_neis_sys
                        else whitelist.match(
                            display_word,
                            suggestions=suggestions,
                            dynamic_club_names=(matched_rec.club_names if matched_rec is not None else None),
                        )
                    )

                    if is_wl:
                        issue_idx += 1
                        raw_item = SpellIssue(
                            index=issue_idx,
                            original_word=display_word,
                            suggestions=suggestions,
                            selected_replacement="",
                            category="자동 제외",
                            help_text="",
                            context=context or para_text[:80],
                            action=IssueAction.WHITELIST_SKIPPED,
                            kind=IssueKind.TYPO,
                            selected=False,
                            raw_saveblock=raw_saveblock,
                            context_anchor=anchor,
                            staged_para_idx=global_para_idx,
                            staged_para_text=para_text,
                            staged_para_dup_rank=para_dup_rank,
                            char_start=char_s,
                            char_end=char_e,
                            hwp_pos=(0, 0, 0),
                            student_hint=student_hint,
                            whitelist_reason=wl_reason,
                            source_detector="한글 맞춤법",
                        )
                        resolved = resolve_issue_on_stitched_paragraph(raw_item, st_para) if st_para is not None else raw_item
                        if resolved is not None:
                            issues.append(resolved)
                    else:
                        kind = classify_spell_issue(
                            display_word,
                            suggestions,
                            category,
                            help_text,
                            para_text=para_text,
                            matched_record=matched_rec,
                        )
                        default_checked = default_selected_for_kind(kind, options.spacing_policy)
                        if default_checked and kind == IssueKind.TYPO:
                            _, _, full_suggs, _, _, _ = adapter.read_fields(read_help=False, read_list=True)
                            if full_suggs:
                                suggestions = full_suggs
                        suggestions = sanitize_obvious_spacing_suggestions(
                            display_word, suggestions, kind, options.spacing_policy
                        )
                        issue_idx += 1
                        raw_item = SpellIssue(
                            index=issue_idx,
                            original_word=display_word,
                            suggestions=suggestions,
                            selected_replacement=suggestions[0] if suggestions else "",
                            category=category or kind.value,
                            help_text=help_text,
                            context=context or para_text[:80],
                            action=IssueAction.PENDING,
                            kind=kind,
                            selected=default_checked,
                            raw_saveblock=raw_saveblock,
                            context_anchor=anchor,
                            staged_para_idx=global_para_idx,
                            staged_para_text=para_text,
                            staged_para_dup_rank=para_dup_rank,
                            char_start=char_s,
                            char_end=char_e,
                            hwp_pos=(0, 0, 0),
                            student_hint=student_hint,
                            whitelist_reason="",
                            source_detector="한글 맞춤법",
                        )
                        resolved = resolve_issue_on_stitched_paragraph(raw_item, st_para) if st_para is not None else raw_item
                        if resolved is not None:
                            issues.append(resolved)

                    if issue_idx % 4 == 1:
                        pct = 24 + int(65 * (para_id + 1) / max(1, len(staged_entries)))
                        emit(min(89, pct), f"고속 백그라운드 분석 중 ({para_id + 1}/{len(staged_entries)} 문단 · {len(issues)}건)")

                    adapter.trigger_skip()
                    pop_hwnd, pop_title = self._wait_state_advance_fast(cur_pos, raw_saveblock, options.step_timeout_sec)

                else:
                    warnings.append("한글 맞춤법 검사 횟수 한도에 도달하여 일부 문단을 확인하지 못했습니다.")

                ws_left = scan_hancom_windows(self._target_pid)
                if ws_left.popup_hwnd:
                    self._dismiss_popup_hwnd(ws_left.popup_hwnd, ws_left.popup_title)
                if not adapter.is_docked_pane and win32gui.IsWindow(adapter.hwnd):
                    adapter.trigger_close()
                    time.sleep(0.05)
            finally:
                try:
                    auto.UninitializeUIAutomationInCurrentThread()
                except Exception:
                    pass
                self._clear_staging_document()

            return issues, warnings, was_cancelled

    def scan_document(
        self,
        hwpx_path: Path,
        options: CheckOptions,
        whitelist: WhitelistMatcher,
        cell_records: list[CellRecord],
        progress_cb: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        stitched_paragraphs: list[StitchedParagraph] | None = None,
    ) -> tuple[list[SpellIssue], list[str], bool]:
        """Stage 1 (Table-Free Staging Scan — auto-parallelizes safely when Hancom version supports multi-instance)."""
        from concurrent.futures import ThreadPoolExecutor

        def emit(pct: int, msg: str) -> None:
            if progress_cb:
                progress_cb(pct, msg)

        if stitched_paragraphs is not None:
            staged_entries: list[tuple[CellRecord, str]] = [
                (sp.primary_record, sp.virtual_text) for sp in stitched_paragraphs
            ]
        else:
            staged_entries = []
            for rec in cell_records:
                if rec.is_system_cell:
                    continue
                cleaned = strip_neis_system_lines(
                    rec.text,
                    exclude_volunteer=options.exclude_volunteer_all,
                    exclude_club_names=options.exclude_club_names,
                    column_role=rec.column_role,
                )
                if not cleaned:
                    continue
                for line in cleaned.splitlines():
                    ln = line.strip()
                    if ln:
                        staged_entries.append((rec, ln))

        if not staged_entries:
            emit(95, "검사할 서술형 본문 문장이 없습니다.")
            return [], [], False

        all_dup_ranks = compute_para_dup_ranks(staged_entries)
        total_chars = sum(len(ln) for _, ln in staged_entries)
        count = len(staged_entries)
        # A second DispatchEx may return the very same window, even from a
        # separate client process. Do not split until it proves independent.
        parallel = (
            self.capabilities.supports_multi_instance and not self._shared_instance
            and count >= 24 and total_chars >= 8000 and (os.cpu_count() or 2) >= 2
        )

        def stopped() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        def scan_slice(eng, first, end, cb):
            if stopped():
                return [], [], True
            return eng.scan_staged_entries(
                staged_entries=staged_entries[first:end], options=options,
                whitelist=whitelist, progress_cb=cb, cancel_event=cancel_event,
                chunk_offset=first, chunk_dup_ranks=all_dup_ranks[first:end],
                stitched_slice=stitched_paragraphs[first:end] if stitched_paragraphs is not None else None,
            )

        def whole_document():
            emit(20, f"한글에서 서술 문단 {count}개를 백그라운드로 검사합니다.")
            return scan_slice(self, 0, count, progress_cb)

        if not parallel:
            issues, warnings, was_cancelled = whole_document()
        else:
            from concurrent.futures import Future

            emit(20, "한글 전용 창에서 병렬 검사가 가능한지 확인합니다.")
            # Give both halves a paragraph of context across the boundary.
            split = 0
            chars = 0
            while split < count - 1 and chars * 2 < total_chars:
                chars += len(staged_entries[split][1])
                split += 1
            ready = Future()
            progress_lock = threading.Lock()
            pcts = [20, 20]

            def note(index, pct):
                with progress_lock:
                    pcts[index] = max(pcts[index], pct)
                    emit(min(89, sum(pcts) // 2), f"한글 문단 병렬 검사 중 · {count}개 문단")

            def secondary():
                try:
                    with HancomSpellEngine(stealth=self._stealth) as other:
                        pids = other.all_tracked_pids()
                        if (not other._target_pid or other._target_pid not in pids
                                or other._target_pid == self._target_pid):
                            return None
                        self._register_child_pids(pids)
                        try:
                            ready.set_result(True)
                            result = scan_slice(other, split - 1, count, lambda p, _: note(1, p))
                            note(1, 89)
                            return result
                        finally:
                            self._unregister_child_pids(pids)
                except Exception:
                    logger.info("한글 보조 창에서 검사를 마치지 못했습니다.")
                    return None
                finally:
                    if not ready.done():
                        ready.set_result(False)

            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="hancom-review") as pool:
                task = pool.submit(secondary)
                if not ready.result():
                    # Keep the entire original sequence on single-instance builds.
                    self._shared_instance = True
                    issues, warnings, was_cancelled = whole_document()
                else:
                    left, warnings, was_cancelled = scan_slice(
                        self, 0, split + 1, lambda p, _: note(0, p)
                    )
                    note(0, 89)
                    right = task.result()
                    if (right is None or right[1]) and not (was_cancelled or stopped()):
                        self._shared_instance = True
                        emit(85, "한글 전용 창에서 나머지 문단을 다시 확인합니다.")
                        right = scan_slice(self, split - 1, count, None)
                    tail, warn_tail, cancelled_tail = right or ([], [], True)
                    # Retain the global coordinates and order, omitting the context
                    # paragraph contributed by the other half.
                    issues = [item for item in left if item.staged_para_idx < split]
                    issues.extend(item for item in tail if item.staged_para_idx >= split)
                    warnings.extend(warn_tail)
                    was_cancelled = was_cancelled or cancelled_tail or stopped()
        if not was_cancelled:
            emit(91, "본문 연속 공백 · 조사 호응 · 로컬 문법 보완 전수 검사 중...")
            issues = deduplicate_stage1_issues(issues)
            extra_spacing = detect_extra_obvious_spacing_issues(
                cell_records,
                issues,
                start_index=len(issues),
                staged_entries=staged_entries if stitched_paragraphs is None else None,
                stitched_paragraphs=stitched_paragraphs,
                exclude_volunteer=options.exclude_volunteer_all,
                disabled_rules=options.disabled_rules,
                exclude_club_names=options.exclude_club_names,
            )
            issues.extend(extra_spacing)
            if options.check_korean_grammar_local or options.check_punctuation_integrity:
                local_grammar = detect_local_korean_grammar_issues(
                    cell_records,
                    issues,
                    start_index=len(issues),
                    stitched_paragraphs=stitched_paragraphs,
                    whitelist=whitelist,
                    school_corrections=options.school_corrections,
                    disabled_rules=options.disabled_rules,
                    enable_grammar_checks=options.check_korean_grammar_local,
                    enable_punctuation_checks=options.check_punctuation_integrity,
                )
                issues.extend(local_grammar)
            issues = deduplicate_stage1_issues(issues)
            review_hancom_suggestions(issues)
            mark_document_repeated_terms(issues, options.spacing_policy)

        return issues, warnings, was_cancelled

    def apply_selected_issues(
        self,
        working_hwpx: Path,
        issues: list[SpellIssue],
        options: CheckOptions,
        progress_cb: ProgressCallback | None = None,
    ) -> list[str]:
        """Use the same verified HWPX coordinates as the local and compatibility engines."""
        from saenggibu_checker.hwpx_writer import apply_review_to_hwpx_xml

        return apply_review_to_hwpx_xml(working_hwpx, issues, [], options, progress_cb=progress_cb)

    def verify_roundtrip_open(self, hwpx_path: Path) -> bool:
        return verify_hwpx_integrity_fast(hwpx_path)
