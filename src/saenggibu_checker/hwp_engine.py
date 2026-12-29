"""Ultra-fast 100% offline, stealth-background Hancom COM + Win32/UIA engine.

Key speed & accuracy architecture:
- Stage 1 (`scan_document`):
  1) Extracts ONLY teacher-authored narrative text into a lightweight table-free staging buffer.
  2) Runs Hancom's built-in `SpellingCheck` invisibly (parallelized across up to 4 workers for large docs).
  3) Records exact `(staged_para_idx, staged_para_text, staged_para_dup_rank, char_start, char_end)`
     plus scans ALL continuous spaces (2+ spaces, tabs, full-width spaces).
- Stage 2 (`apply_selected_issues`):
  1) Opens the untouched output HWPX copy headlessly (`Visible=False`, zero F8 dialog!).
  2) Resolves each `staged_para_idx` 1:1 to its EXACT HWP `(list_id, para_id)` using full paragraph text
     and duplicate-paragraph rank — guaranteeing unchecked students with identical sentences are NEVER modified!
  3) Applies ONLY teacher-checked items right-to-left within each paragraph via native Track Changes
     or yellow MarkPen + Hancom Memo.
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
from saenggibu_checker.hwpx_parser import strip_neis_system_lines
from saenggibu_checker.hwpx_writer import apply_issues_to_hwpx_xml, plan_issue_apply_ops
from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues
from saenggibu_checker.models import (
    CellRecord,
    CheckOptions,
    EngineMode,
    HancomCapabilities,
    HancomStatus,
    IssueAction,
    IssueKind,
    MarkMode,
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
    terminate_pids,
)
from saenggibu_checker.spacing_filter import (
    classify_spell_issue,
    compute_para_dup_ranks,
    deduplicate_stage1_issues,
    default_selected_for_kind,
    detect_extra_obvious_spacing_issues,
    mark_document_repeated_terms,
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
    best_s = min(matches, key=lambda idx: abs((idx + len(word)) - adj_end))
    best_e = best_s + len(word)
    anchor_s = max(0, best_s - 8)
    anchor = para_text[anchor_s:best_e]
    return best_s, best_e, (anchor if word in anchor else word)


def _spans_overlap(a_s: int, a_e: int, b_s: int, b_e: int) -> bool:
    return a_s < b_e and a_e > b_s


def _record_applied_span(
    applied_map: dict[tuple[int, int], list[tuple[int, int]]],
    para_key: tuple[int, int],
    sel_start: int,
    sel_end: int,
    post_end: int,
) -> None:
    """Record a newly modified [sel_start, post_end) interval and shift downstream intervals by delta."""
    eff_end = max(post_end, sel_end)
    delta = eff_end - sel_end
    existing = applied_map.get(para_key, [])
    updated: list[tuple[int, int]] = []
    for s, e in existing:
        if s >= sel_end and delta != 0:
            updated.append((s + delta, e + delta))
        else:
            updated.append((s, e))
    updated.append((sel_start, eff_end))
    applied_map[para_key] = updated


def _overlaps_applied_span(
    applied_map: dict[tuple[int, int], list[tuple[int, int]]],
    para_key: tuple[int, int],
    cand_start: int,
    cand_end: int,
) -> tuple[bool, int]:
    """Return (overlaps, resume_pos) if [cand_start, cand_end) intersects any already-modified span."""
    spans = applied_map.get(para_key)
    if not spans:
        return False, cand_end
    hit = False
    resume = cand_end
    for s, e in spans:
        if _spans_overlap(cand_start, cand_end, s, e):
            hit = True
            if e > resume:
                resume = e
    return hit, resume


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
        self._stealth = stealth
        self.hwp_version: str = ""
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
        """Try all Hancom ProgIDs (`HWPFrame.HwpObject`, `.2`, `.1`) via DispatchEx then Dispatch."""
        import win32com.client as win32

        last_exc: Exception | None = None
        for prog_id in COM_PROGID_CANDIDATES:
            try:
                return win32.DispatchEx(prog_id), prog_id
            except Exception as exc:
                last_exc = exc
        for prog_id in COM_PROGID_CANDIDATES:
            try:
                return win32.Dispatch(prog_id), prog_id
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
        pythoncom.CoInitialize()
        ensure_security_module()

        spawned_fresh = False
        used_prog_id = "HWPFrame.HwpObject"
        with _SPAWN_LOCK:
            pre_pids = get_running_hwp_pids()
            self._hwp, used_prog_id = self._dispatch_hancom_com()
            for _ in range(25):
                post_pids = get_running_hwp_pids()
                diff = post_pids - pre_pids
                if diff:
                    with self._pids_lock:
                        self._spawned_pids = diff
                    self._target_pid = next(iter(diff), None)
                    spawned_fresh = True
                    break
                time.sleep(0.04)

        try:
            self._hwp.RegisterModule("FilePathCheckDLL", DEFAULT_MODULE_NAME)
        except Exception as exc:
            logger.warning("RegisterModule failed: %s", exc)

        try:
            self.hwp_version = str(self._hwp.Version)
        except Exception:
            self.hwp_version = "unknown"

        self._probe_capabilities(used_prog_id, spawned_fresh)

        try:
            self._hwp.XHwpWindows.Item(0).Visible = not stealth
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
        owned_pids = self.all_tracked_pids()
        quit_done = threading.Event()

        def _quit_watchdog() -> None:
            if not quit_done.wait(3.5) and owned_pids:
                terminate_pids(owned_pids)

        if owned_pids and hwp is not None:
            threading.Thread(target=_quit_watchdog, daemon=True).start()

        try:
            if hwp is not None:
                try:
                    hwp.Clear(1)
                except Exception:
                    pass
                try:
                    hwp.Quit()
                except Exception:
                    pass
                del hwp
                gc.collect()
        finally:
            quit_done.set()

        all_pids = self.all_tracked_pids()
        if all_pids:
            for _ in range(8):
                if not (all_pids & get_running_hwp_pids()):
                    break
                time.sleep(0.05)
            terminate_pids(all_pids)
            with self._pids_lock:
                self._spawned_pids.clear()
                self._child_pids.clear()
            self._target_pid = None

        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass

    def convert_hwp_to_hwpx(self, src_hwp: Path, dst_hwpx: Path) -> None:
        assert self._hwp is not None
        self._hwp.Clear(1)
        ok = self._open_with_security_guard(src_hwp, "")
        if not ok:
            raise RuntimeError(f"한글에서 파일을 열 수 없습니다: {src_hwp}")
        dst_hwpx.parent.mkdir(parents=True, exist_ok=True)
        saved = self._hwp.SaveAs(str(dst_hwpx.resolve()), "HWPX", "")
        self._hwp.Clear(1)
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
                    self._hwp.HAction.Run("MenuExTrackChange")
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
        act.Execute(pset)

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

    def _forward_find(self, needle: str) -> bool:
        assert self._hwp is not None
        pset = self._hwp.HParameterSet.HFindReplace
        self._hwp.HAction.GetDefault("ForwardFind", pset.HSet)
        pset.FindString = needle
        pset.IgnoreMessage = 1
        pset.Direction = 0
        return bool(self._hwp.HAction.Execute("ForwardFind", pset.HSet))

    def _read_current_para_text(self, list_id: int, para_id: int) -> str:
        """Read full normalized text of HWP paragraph `(list_id, para_id)` via MoveParaBegin+MoveSelParaEnd."""
        assert self._hwp is not None
        self._hwp.HAction.Run("Cancel")
        if not self._hwp.SetPos(list_id, para_id, 0):
            return ""
        self._hwp.HAction.Run("MoveParaBegin")
        self._hwp.HAction.Run("MoveSelParaEnd")
        txt = normalize_hwp_token(self._safe_saveblock().replace("\t", " "))
        self._hwp.HAction.Run("Cancel")
        return txt

    def _resolve_paragraph_hwp_coords(
        self,
        para_text: str,
        dup_rank: int,
    ) -> tuple[int, int] | None:
        """Resolve exact HWP `(list_id, para_id)` matching `para_text` at 0-based `dup_rank`.

        Prevents modifying the wrong student when multiple students share identical phrases/sentences
        and the teacher unchecks an earlier student while checking a later one!
        """
        assert self._hwp is not None
        clean_para = normalize_hwp_token(para_text)
        if not clean_para:
            return None

        # Choose a crisp single-line search key (up to 32 chars) from the paragraph
        key_len = min(32, len(clean_para))
        search_key = clean_para[:key_len]

        self._hwp.HAction.Run("Cancel")
        self._hwp.HAction.Run("MoveDocBegin")

        seen_hits: set[tuple[int, int, int]] = set()
        seen_paras: set[tuple[int, int]] = set()
        matched_rank = 0

        for _ in range(1200):
            if not self._forward_find(search_key):
                break
            p_list, p_para, p_end = self._safe_get_pos()
            hit_key = (p_list, p_para, p_end)
            if hit_key in seen_hits:
                break
            seen_hits.add(hit_key)

            para_key = (p_list, p_para)
            if para_key in seen_paras:
                self._hwp.HAction.Run("Cancel")
                self._hwp.SetPos(p_list, p_para, p_end)
                continue
            seen_paras.add(para_key)

            full_p_txt = self._read_current_para_text(p_list, p_para)
            # Exact match against full paragraph (or after stripping NEIS inline club prefix — never loose substring!)
            if full_p_txt == clean_para or strip_neis_system_lines(full_p_txt) == clean_para:
                if matched_rank == dup_rank:
                    return para_key
                matched_rank += 1

            self._hwp.HAction.Run("Cancel")
            self._hwp.SetPos(p_list, p_para, p_end)

        self._hwp.HAction.Run("Cancel")
        return None

    def _find_and_select_in_exact_para(
        self,
        target_para: tuple[int, int],
        word: str,
        target_occ_in_para: int,
        applied_hwp_spans: dict[tuple[int, int], list[tuple[int, int]]],
    ) -> tuple[int, int, int, int] | None:
        """Select the `target_occ_in_para`-th unmodified occurrence of `word` STRICTLY inside `target_para`.

        Because Stage 2 processes same-paragraph edits right-to-left (descending `char_start`),
        every occurrence at index <= `target_occ_in_para` sits strictly to the left of earlier edits!
        """
        assert self._hwp is not None
        if not word:
            return None
        target_norm = normalize_hwp_preserve_spaces(word)
        if not target_norm:
            return None

        t_list, t_para = target_para
        self._hwp.HAction.Run("Cancel")
        if not self._hwp.SetPos(t_list, t_para, 0):
            return None
        self._hwp.HAction.Run("MoveParaBegin")

        visited: set[tuple[int, int, int]] = set()
        valid_occ_seen = 0
        fallback_match: tuple[int, int, int, int] | None = None

        for _ in range(200):
            if not self._forward_find(word):
                break
            w_list, w_para, w_end = self._safe_get_pos()
            # STRICT boundary: stop immediately if ForwardFind left target_para!
            if (w_list, w_para) != target_para:
                break
            hit_key = (w_list, w_para, w_end)
            if hit_key in visited:
                break
            visited.add(hit_key)

            blk_norm = normalize_hwp_preserve_spaces(self._safe_saveblock())
            if blk_norm != target_norm:
                self._hwp.HAction.Run("Cancel")
                self._hwp.SetPos(w_list, w_para, w_end)
                continue

            w_start = max(0, w_end - len(word))
            overlaps, resume_pos = _overlaps_applied_span(applied_hwp_spans, target_para, w_start, w_end)
            if overlaps:
                self._hwp.HAction.Run("Cancel")
                self._hwp.SetPos(w_list, w_para, max(w_end, resume_pos))
                continue

            if valid_occ_seen == target_occ_in_para:
                return (w_list, w_para, w_start, w_end)
            fallback_match = (w_list, w_para, w_start, w_end)
            valid_occ_seen += 1
            self._hwp.HAction.Run("Cancel")
            self._hwp.SetPos(w_list, w_para, w_end)

        # If target_occ_in_para wasn't reached due to slight offset drift but we found a clean match in the SAME para:
        if fallback_match is not None and target_occ_in_para <= 0:
            fl, fp, fs, fe = fallback_match
            self._hwp.HAction.Run("Cancel")
            if self._hwp.SetPos(fl, fp, fs):
                self._hwp.HAction.Run("Select")
                self._hwp.SetPos(fl, fp, fe)
                if normalize_hwp_preserve_spaces(self._safe_saveblock()) == target_norm:
                    return fallback_match

        self._hwp.HAction.Run("Cancel")
        return None

    def _find_and_select_unmodified(
        self,
        word: str,
        anchor: str,
        applied_hwp_spans: dict[tuple[int, int], list[tuple[int, int]]],
        start_pos_hint: tuple[int, int, int] | None = None,
    ) -> tuple[int, int, int, int] | None:
        """Fallback document-wide locator when exact paragraph coords are unavailable."""
        assert self._hwp is not None
        if not word:
            return None

        target_norm = normalize_hwp_preserve_spaces(word)
        if not target_norm:
            return None

        def _reset_cursor() -> None:
            self._hwp.HAction.Run("Cancel")
            if start_pos_hint is not None:
                if not self._hwp.SetPos(start_pos_hint[0], start_pos_hint[1], start_pos_hint[2]):
                    self._hwp.HAction.Run("MoveDocBegin")
            else:
                self._hwp.HAction.Run("MoveDocBegin")

        def _try_subselect_word(list_id: int, para_id: int, word_start_est: int, word_end_est: int) -> tuple[int, int] | None:
            for delta in (0, -1, 1, -2, 2):
                s_try = max(0, word_start_est + delta)
                e_try = word_end_est + delta
                if s_try >= e_try:
                    continue
                self._hwp.HAction.Run("Cancel")
                if not self._hwp.SetPos(list_id, para_id, s_try):
                    continue
                self._hwp.HAction.Run("Select")
                self._hwp.SetPos(list_id, para_id, e_try)
                if normalize_hwp_preserve_spaces(self._safe_saveblock()) == target_norm:
                    return s_try, e_try
            return None

        clean_anchor = anchor.replace("\r", "").replace("\n", "") if anchor else ""
        if clean_anchor and len(clean_anchor) > len(word) and word in clean_anchor:
            _reset_cursor()
            visited_anchors: set[tuple[int, int, int]] = set()
            word_rel = (
                len(clean_anchor) - len(word)
                if clean_anchor.endswith(word)
                else clean_anchor.find(word)
            )
            for _ in range(400):
                if not self._forward_find(clean_anchor):
                    break
                a_list, a_para, a_end = self._safe_get_pos()
                hit_key = (a_list, a_para, a_end)
                if hit_key in visited_anchors:
                    break
                visited_anchors.add(hit_key)

                a_blk = normalize_hwp_preserve_spaces(self._safe_saveblock())
                if target_norm not in a_blk:
                    self._hwp.HAction.Run("Cancel")
                    self._hwp.SetPos(a_list, a_para, a_end)
                    continue

                anchor_start = max(0, a_end - len(clean_anchor))
                w_start_est = anchor_start + word_rel
                w_end_est = w_start_est + len(word)
                sub = _try_subselect_word(a_list, a_para, w_start_est, w_end_est)
                if sub is not None:
                    s_sel, e_sel = sub
                    overlaps, resume_pos = _overlaps_applied_span(
                        applied_hwp_spans, (a_list, a_para), s_sel, e_sel
                    )
                    if not overlaps:
                        return (a_list, a_para, s_sel, e_sel)
                    self._hwp.HAction.Run("Cancel")
                    self._hwp.SetPos(a_list, a_para, max(a_end, resume_pos))
                    continue

                self._hwp.HAction.Run("Cancel")
                self._hwp.SetPos(a_list, a_para, a_end)

        _reset_cursor()
        visited_words: set[tuple[int, int, int]] = set()
        for _ in range(800):
            if not self._forward_find(word):
                break
            w_list, w_para, w_end = self._safe_get_pos()
            hit_key = (w_list, w_para, w_end)
            if hit_key in visited_words:
                break
            visited_words.add(hit_key)

            blk_norm = normalize_hwp_preserve_spaces(self._safe_saveblock())
            if blk_norm != target_norm:
                self._hwp.HAction.Run("Cancel")
                self._hwp.SetPos(w_list, w_para, w_end)
                continue

            w_start = max(0, w_end - len(word))
            overlaps, resume_pos = _overlaps_applied_span(
                applied_hwp_spans, (w_list, w_para), w_start, w_end
            )
            if overlaps:
                self._hwp.HAction.Run("Cancel")
                self._hwp.SetPos(w_list, w_para, max(w_end, resume_pos))
                continue

            return (w_list, w_para, w_start, w_end)

        self._hwp.HAction.Run("Cancel")
        return None

    def _apply_highlight_and_memo_on_selection(
        self,
        issue: SpellIssue,
        memo_text: str,
        sel_coords: tuple[int, int, int, int],
        color_bgr: int = 0x00FFFF,
    ) -> tuple[bool, int]:
        """Highlight currently selected range and attach memo using exact SetPos re-selection (never jumps!)."""
        assert self._hwp is not None
        sel_list, sel_para, sel_start, sel_end = sel_coords
        try:
            mp = self._hwp.HParameterSet.HMarkpenShape
            self._hwp.HAction.GetDefault("MarkPenShape", mp.HSet)
            mp.Color = color_bgr
            self._hwp.HAction.Execute("MarkPenShape", mp.HSet)
        except Exception as exc:
            logger.warning("MarkPenShape failed for %r: %s", issue.original_word, exc)

        self._hwp.HAction.Run("Cancel")
        if not self._hwp.SetPos(sel_list, sel_para, sel_start):
            return True, sel_end
        self._hwp.HAction.Run("Select")
        self._hwp.SetPos(sel_list, sel_para, sel_end)

        try:
            memo_opened = bool(self._hwp.HAction.Run("InsertFieldMemo"))
            if not memo_opened:
                memo_opened = bool(self._hwp.HAction.Run("InsertMemo"))
            if memo_opened:
                self._insert_text(memo_text)
                if not self._hwp.HAction.Run("CloseEx"):
                    self._hwp.HAction.Run("Close")
                issue.memo_attached = True
                _, _, post_end = self._safe_get_pos()
                return True, max(sel_end, post_end)
        except Exception as exc:
            logger.warning("InsertFieldMemo failed for %r: %s", issue.original_word, exc)

        self._hwp.HAction.Run("Cancel")
        return False, sel_end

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

        self._hwp.Clear(1)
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
            self._hwp.Clear(1)
            return issues, warnings, False

        if self._stealth and dlg_hwnd:
            make_window_stealth(dlg_hwnd)

        auto.InitializeUIAutomationInCurrentThread()
        try:
            adapter = SpellDialogAdapter.attach(dlg_hwnd, main_hwnd)
            if adapter is None:
                warnings.append("맞춤법 검사 대화상자(또는 작업창)를 찾지 못했습니다.")
                self._hwp.Clear(1)
                return issues, warnings, False

            if adapter.needs_start():
                init_pos = self._safe_get_pos()
                init_blk = self._safe_saveblock()
                transitioned = False
                for attempt in range(5):
                    if attempt < 3:
                        adapter.trigger_start()
                    elif attempt == 3:
                        post_key(adapter.hwnd, win32con.VK_RETURN)
                    else:
                        post_alt_key(adapter.hwnd, adapter.start_mnemonic)
                    deadline_s = time.time() + 1.8
                    while time.time() < deadline_s:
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
            self._hwp.Clear(1)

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
        if self.capabilities.supports_multi_instance:
            max_w = min(4, max(2, (os.cpu_count() or 4) // 2))
            worker_count = min(max_w, max(1, total_chars // 4000)) if len(staged_entries) >= 24 else 1
        else:
            worker_count = 1

        if worker_count == 1:
            emit(20, f"서술형 본문 {len(staged_entries)}개 문단 고속 백그라운드 분석 중...")
            issues, warnings, was_cancelled = self.scan_staged_entries(
                staged_entries=staged_entries,
                options=options,
                whitelist=whitelist,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                chunk_offset=0,
                chunk_dup_ranks=all_dup_ranks,
                stitched_slice=stitched_paragraphs,
            )
        else:
            emit(20, f"대용량 문서({len(staged_entries)}문단) → {worker_count}개 백그라운드 워커 병렬 고속 분석 시작...")
            chunks: list[list[tuple[CellRecord, str]]] = [[] for _ in range(worker_count)]
            chunk_ranks: list[list[int]] = [[] for _ in range(worker_count)]
            chunk_stitched: list[list[StitchedParagraph]] = [[] for _ in range(worker_count)]
            chunk_sizes = [0] * worker_count
            target_per_chunk = total_chars / worker_count
            cur_w = 0
            for idx_e, entry in enumerate(staged_entries):
                if cur_w < worker_count - 1 and chunk_sizes[cur_w] >= target_per_chunk and chunks[cur_w]:
                    cur_w += 1
                chunks[cur_w].append(entry)
                chunk_ranks[cur_w].append(all_dup_ranks[idx_e])
                if stitched_paragraphs is not None:
                    chunk_stitched[cur_w].append(stitched_paragraphs[idx_e])
                chunk_sizes[cur_w] += len(entry[1])

            chunk_offsets: list[int] = []
            running_off = 0
            for ch in chunks:
                chunk_offsets.append(running_off)
                running_off += len(ch)

            progress_lock = threading.Lock()
            worker_pcts = [0] * worker_count

            def _run_chunk(
                w_idx: int,
                chunk: list[tuple[CellRecord, str]],
                c_off: int,
                c_ranks: list[int],
                c_st: list[StitchedParagraph] | None,
            ):
                def _w_cb(p: int, _m: str) -> None:
                    with progress_lock:
                        worker_pcts[w_idx] = p
                        avg = sum(worker_pcts) // worker_count
                        emit(min(89, max(22, avg)), f"{worker_count}개 워커 병렬 분석 중... ({avg}%)")

                if w_idx == 0:
                    return self.scan_staged_entries(
                        staged_entries=chunk,
                        options=options,
                        whitelist=whitelist,
                        progress_cb=_w_cb,
                        cancel_event=cancel_event,
                        chunk_offset=c_off,
                        chunk_dup_ranks=c_ranks,
                        stitched_slice=c_st,
                    )
                with HancomSpellEngine(stealth=self._stealth) as sub_eng:
                    sub_pids = sub_eng.all_tracked_pids()
                    # Guard: if COM reused an existing process (no distinct target_pid), NEVER run parallel UIA!
                    if sub_eng._target_pid is None or sub_eng._target_pid == self._target_pid:
                        return None
                    self._register_child_pids(sub_pids)
                    try:
                        return sub_eng.scan_staged_entries(
                            staged_entries=chunk,
                            options=options,
                            whitelist=whitelist,
                            progress_cb=_w_cb,
                            cancel_event=cancel_event,
                            chunk_offset=c_off,
                            chunk_dup_ranks=c_ranks,
                            stitched_slice=c_st,
                        )
                    finally:
                        self._unregister_child_pids(sub_pids)

            results_by_w: list[tuple[list[SpellIssue], list[str], bool] | None] = [None] * worker_count
            with ThreadPoolExecutor(max_workers=worker_count - 1) as pool:
                futs = {
                    pool.submit(
                        _run_chunk,
                        wi,
                        chunks[wi],
                        chunk_offsets[wi],
                        chunk_ranks[wi],
                        chunk_stitched[wi] if stitched_paragraphs is not None else None,
                    ): wi
                    for wi in range(1, worker_count)
                }
                results_by_w[0] = _run_chunk(
                    0,
                    chunks[0],
                    chunk_offsets[0],
                    chunk_ranks[0],
                    chunk_stitched[0] if stitched_paragraphs is not None else None,
                )
                for fut, wi in futs.items():
                    results_by_w[wi] = fut.result()

            # Sequential fallback on `self` for any chunk whose sub-worker lacked an isolated Hwp.exe PID
            for wi in range(1, worker_count):
                if results_by_w[wi] is None and not (cancel_event is not None and cancel_event.is_set()):
                    results_by_w[wi] = self.scan_staged_entries(
                        staged_entries=chunks[wi],
                        options=options,
                        whitelist=whitelist,
                        progress_cb=progress_cb,
                        cancel_event=cancel_event,
                        chunk_offset=chunk_offsets[wi],
                        chunk_dup_ranks=chunk_ranks[wi],
                        stitched_slice=(chunk_stitched[wi] if stitched_paragraphs is not None else None),
                    )

            issues = []
            warnings = []
            was_cancelled = False
            for res_w in results_by_w:
                if res_w is None:
                    continue
                w_issues, w_warns, w_cancel = res_w
                issues.extend(w_issues)
                warnings.extend(w_warns)
                was_cancelled = was_cancelled or w_cancel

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
                    enable_grammar_checks=options.check_korean_grammar_local,
                    enable_punctuation_checks=options.check_punctuation_integrity,
                )
                issues.extend(local_grammar)
            issues = deduplicate_stage1_issues(issues)
            mark_document_repeated_terms(issues, options.spacing_policy)

        return issues, warnings, was_cancelled

    def apply_selected_issues(
        self,
        working_hwpx: Path,
        issues: list[SpellIssue],
        options: CheckOptions,
        progress_cb: ProgressCallback | None = None,
    ) -> list[str]:
        """Stage 2 (Headless COM Apply with multi-version XML fallback & boundary-straddling support)."""
        assert self._hwp is not None
        warnings: list[str] = []

        # On legacy Hancom without reliable TrackChange or HWPX SaveAs, use pure OWPML XML Writer cleanly!
        if (options.mark_mode == MarkMode.HYBRID and not self.capabilities.supports_track_change_action) or (
            not self.capabilities.supports_hwpx_io
        ):
            warnings.append(
                f"{self.capabilities.product_name}({self.hwp_version}) 호환을 위해 "
                "순수 OWPML XML 수정표시 라이터로 안전하게 반영했습니다."
            )
            warnings.extend(apply_issues_to_hwpx_xml(working_hwpx, issues, options, progress_cb=progress_cb))
            return warnings

        def emit(pct: int, msg: str) -> None:
            if progress_cb:
                progress_cb(pct, msg)

        emit(15, "백그라운드에서 사본 HWPX를 여는 중...")
        self._hwp.Clear(1)
        opened = self._open_with_security_guard(working_hwpx, "HWPX")
        if not opened:
            warnings.append("한글 COM 파일 열기에 실패하여 순수 OWPML XML 라이터로 안전하게 반영했습니다.")
            warnings.extend(apply_issues_to_hwpx_xml(working_hwpx, issues, options, progress_cb=progress_cb))
            return warnings

        selected_issues: list[SpellIssue] = []
        for item in issues:
            item.memo_attached = False
            if item.action == IssueAction.WHITELIST_SKIPPED:
                continue
            item.action = IssueAction.PENDING
            if not item.selected:
                if item.kind in (IssueKind.STRICT_SPACING, IssueKind.STYLE_ADVISORY, IssueKind.REPEATED_TERM):
                    item.action = IssueAction.SPACING_RELAXED_SKIPPED
                else:
                    item.action = IssueAction.USER_SKIPPED
                continue
            selected_issues.append(item)

        # Expand into concrete per-segment operations (handles stitched boundary-straddling items cleanly!)
        planned_ops = []
        for item in selected_issues:
            planned_ops.extend(plan_issue_apply_ops(item, options.mark_mode))

        # Group/sort ascending by target paragraph key, DESCENDING by char_start inside the same paragraph!
        planned_ops.sort(
            key=lambda op: (
                op.section_name,
                op.para_uid if op.para_uid >= 0 else 10**9,
                op.issue.staged_para_idx if op.issue.staged_para_idx >= 0 else 10**9,
                -op.char_start if op.char_start >= 0 else 0,
                op.issue.index,
            )
        )

        total = len(planned_ops)
        applied_stage1_spans: dict[tuple[str, int, str, int], list[tuple[int, int]]] = {}
        applied_hwp_spans: dict[tuple[int, int], list[tuple[int, int]]] = {}
        para_hwp_map: dict[tuple[str, int, str, int], tuple[int, int] | None] = {}
        text_changed_paras: set[tuple[str, int, str, int]] = set()
        text_changed_dup_counts: dict[str, int] = {}
        active_para_sig: tuple[str, int, str, int] | None = None
        memo_inserted_since_resolve = False
        last_para_hint: tuple[int, int, int] | None = None
        issue_outcomes: dict[int, list[IssueAction]] = {}

        def _op_para_sig(op) -> tuple[str, int, str, int]:
            return (op.section_name, op.para_uid, op.orig_para_text, op.orig_dup_rank)

        # Pre-resolve every target paragraph's exact HWP (list_id, para_id) while the document is 100% unmodified!
        for op in planned_ops:
            sig = _op_para_sig(op)
            if op.orig_para_text and sig not in para_hwp_map:
                para_hwp_map[sig] = self._resolve_paragraph_hwp_coords(
                    op.orig_para_text,
                    op.orig_dup_rank,
                )

        for idx, op in enumerate(planned_ops, start=1):
            item = op.issue
            emit(20 + int(72 * idx / max(1, total)), f"선택 항목 반영 중 ({idx}/{total}): '{op.original_fragment}'")

            use_track = op.use_track
            use_memo = not use_track
            sig = _op_para_sig(op)

            if op.orig_para_text and op.char_start >= 0 and op.char_end > op.char_start:
                prev_spans = applied_stage1_spans.get(sig, [])
                if any(_spans_overlap(op.char_start, op.char_end, ps, pe) for ps, pe in prev_spans):
                    warnings.append(
                        f"중복 범위 자동 건너뜀 (이미 수정된 구간과 겹침): '{op.original_fragment}'"
                    )
                    issue_outcomes.setdefault(id(item), []).append(IssueAction.USER_SKIPPED)
                    continue

            sel: tuple[int, int, int, int] | None = None

            if op.orig_para_text:
                if sig != active_para_sig:
                    resolved_para = para_hwp_map.get(sig)
                    if memo_inserted_since_resolve or resolved_para is None:
                        clean_p = normalize_hwp_token(op.orig_para_text)
                        still_valid = False
                        if resolved_para is not None:
                            cur_txt = self._read_current_para_text(resolved_para[0], resolved_para[1])
                            still_valid = (cur_txt == clean_p or strip_neis_system_lines(cur_txt) == clean_p)
                        if not still_valid:
                            eff_rank = max(0, op.orig_dup_rank - text_changed_dup_counts.get(clean_p, 0))
                            resolved_para = self._resolve_paragraph_hwp_coords(op.orig_para_text, eff_rank)
                            para_hwp_map[sig] = resolved_para
                    active_para_sig = sig
                else:
                    resolved_para = para_hwp_map.get(sig)

                if resolved_para is not None:
                    occ_in_para = 0
                    if op.char_start > 0 and op.original_fragment:
                        occ_in_para = len(
                            re.findall(re.escape(op.original_fragment), op.orig_para_text[: op.char_start])
                        )
                    sel = self._find_and_select_in_exact_para(
                        target_para=resolved_para,
                        word=op.original_fragment,
                        target_occ_in_para=occ_in_para,
                        applied_hwp_spans=applied_hwp_spans,
                    )
            else:
                start_hint = last_para_hint
                anchor_str = item.context_anchor or item.context
                sel = self._find_and_select_unmodified(
                    word=op.original_fragment,
                    anchor=anchor_str,
                    applied_hwp_spans=applied_hwp_spans,
                    start_pos_hint=start_hint,
                )

            if sel is None:
                label = "수정표시" if use_track else "형광펜/메모"
                warnings.append(f"{label} 위치 매칭 실패 (리포트에 기록됨): '{op.original_fragment}'")
                issue_outcomes.setdefault(id(item), []).append(IssueAction.REPORT_ONLY)
                continue

            sel_list, sel_para, sel_start, sel_end = sel
            if use_track:
                self._set_track_change(True)
                self._insert_text(op.replacement_fragment)
                post_list, post_para, post_end = self._safe_get_pos()
                eff_post = post_end if (post_list == sel_list and post_para == sel_para) else sel_end
                _record_applied_span(applied_hwp_spans, (sel_list, sel_para), sel_start, sel_end, eff_post)
                issue_outcomes.setdefault(id(item), []).append(IssueAction.TRACK_CHANGED)
                if op.orig_para_text and sig not in text_changed_paras:
                    text_changed_paras.add(sig)
                    cp = normalize_hwp_token(op.orig_para_text)
                    text_changed_dup_counts[cp] = text_changed_dup_counts.get(cp, 0) + 1
            elif use_memo:
                self._set_track_change(False)
                _, eff_post = self._apply_highlight_and_memo_on_selection(item, op.memo_text, sel)
                _record_applied_span(applied_hwp_spans, (sel_list, sel_para), sel_start, sel_end, eff_post)
                issue_outcomes.setdefault(id(item), []).append(IssueAction.HIGHLIGHT_MEMO)
                if item.memo_attached:
                    memo_inserted_since_resolve = True

            para_hwp_map[sig] = (sel_list, sel_para)
            if op.char_start >= 0 and op.char_end > op.char_start:
                applied_stage1_spans.setdefault(sig, []).append((op.char_start, op.char_end))
            last_para_hint = (sel_list, sel_para, 0)

        for item in selected_issues:
            outs = issue_outcomes.get(id(item), [])
            if IssueAction.TRACK_CHANGED in outs:
                item.action = IssueAction.TRACK_CHANGED
            elif IssueAction.HIGHLIGHT_MEMO in outs:
                item.action = IssueAction.HIGHLIGHT_MEMO
            elif IssueAction.USER_SKIPPED in outs:
                item.action = IssueAction.USER_SKIPPED
            elif item.action == IssueAction.PENDING:
                item.action = IssueAction.REPORT_ONLY

        self._set_track_change(False)
        emit(94, "수정표시가 반영된 HWPX 사본 저장 중...")
        saved = self._hwp.SaveAs(str(working_hwpx.resolve()), "HWPX", "")
        self._hwp.Clear(1)
        if not saved:
            raise RuntimeError(f"결과 HWPX 저장 실패: {working_hwpx}")

        return warnings

    def verify_roundtrip_open(self, hwpx_path: Path) -> bool:
        return verify_hwpx_integrity_fast(hwpx_path)
