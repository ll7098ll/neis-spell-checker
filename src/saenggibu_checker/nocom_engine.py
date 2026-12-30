"""Tier 2 No-COM Hancom Office Spellcheck Engine (Direct Hwp.exe + F8 UIA + Pure OWPML XML Apply).

Designed for school PCs where Hancom Office IS installed (e.g. Hancom Office 2024 한글 Edu,
or PCs whose shared COM registry keys were wiped after uninstalling an older Hancom version),
so `HWPFrame.HwpObject` COM is unavailable or unregistered.

How it works (100% offline, zero COM, zero clipboard access, zero admin rights):
1. Writes staged (stitched) narrative paragraphs to a universal `.hml` file (`build_staging_hml`).
2. Launches the detected `Hwp.exe` directly on that staging `.hml`, tracking the real child `Hwp.exe` PID.
3. Sends `F8` to open Hancom's built-in SpellCheck dialog and iterates every finding via `SpellDialogAdapter`.
4. Matches each `(context, suggestions)` hit back to exact `(staged_para_idx, char_start, char_end)`
   using monotonic paragraph tracking + Jamo-level NFD alignment (zero COM `saveblock` required!).
5. Stage 2 applies checked issues directly via pure OWPML XML editing (`hwpx_writer.apply_issues_to_hwpx_xml`).
"""

from __future__ import annotations

import difflib
import logging
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
from contextlib import ExitStack
from pathlib import Path

from saenggibu_checker.hwp_compat import (
    SpellDialogAdapter,
    clean_alt_hint,
    dismiss_popup_hwnd,
    make_window_stealth,
    post_close_window,
    post_key,
    read_ctrl_text,
    scan_hancom_windows,
)
from saenggibu_checker.hwpx_writer import apply_issues_to_hwpx_xml, build_staging_hml
from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues, get_kiwi
from saenggibu_checker.models import (
    CellRecord,
    CheckOptions,
    IssueAction,
    IssueKind,
    ProgressCallback,
    SpellIssue,
    StitchedParagraph,
)
from saenggibu_checker.quiet_hancom import current_window, quiet_spell_windows
from saenggibu_checker.security import get_running_hwp_pids
from saenggibu_checker.spacing_filter import (
    classify_spell_issue,
    deduplicate_stage1_issues,
    default_selected_for_kind,
    detect_extra_obvious_spacing_issues,
    mark_document_repeated_terms,
    review_hancom_suggestions,
    match_neis_system_exclusion,
    sanitize_obvious_spacing_suggestions,
)
from saenggibu_checker.table_stitcher import resolve_issue_on_stitched_paragraph
from saenggibu_checker.whitelist import WhitelistMatcher, normalize_hwp_token

logger = logging.getLogger(__name__)

_TOKEN_SPAN_RE = re.compile(r"\S+")
_STRIP_EDGE_PUNCT_RE = re.compile(r"^[.,!?;:\"'‘’“”()\[\]<>「」『』·]+|[.,!?;:\"'‘’“”()\[\]<>「」『』·]+$")
_COMPAT_JAMO_RE = re.compile(r"[ㄱ-ㅎㅏ-ㅣ]")


def _has_unbalanced_brackets(text: str) -> bool:
    """Return True if parentheses `()` or square brackets `[]` are unbalanced inside `text`."""
    return text.count("(") != text.count(")") or text.count("[") != text.count("]")


def _jamo_similarity(a: str, b: str) -> float:
    """Compute Hangul jamo-decomposed similarity ratio in [0.0, 1.0]."""
    if not a or not b:
        return 0.0
    na = unicodedata.normalize("NFD", a)
    nb = unicodedata.normalize("NFD", b)
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def _pick_no_suggestion_token(tok_matches: list[re.Match[str]], ctx: str, para_text: str) -> str:
    """Pick the most likely unknown/typo token when Hancom offers NO suggestions."""
    cleaned_toks = [
        _STRIP_EDGE_PUNCT_RE.sub("", m.group(0)) or m.group(0) for m in tok_matches
    ]

    # 1) Direct standalone compat jamo typo (e.g. 'ㅋㅋ', 'ㄱㅡㄲ')
    for ct in cleaned_toks:
        if _COMPAT_JAMO_RE.search(ct):
            return ct

    # 2) Offline Kiwi anomaly scoring (finds first/last-word typos instead of blindly picking center token!)
    kiwi = get_kiwi()
    if kiwi is not None and len(cleaned_toks) >= 2:
        per_char_scores: list[tuple[float, bool, int]] = []
        for i, ct in enumerate(cleaned_toks):
            if not ct or ct.isdigit():
                per_char_scores.append((0.0, False, i))
                continue
            try:
                toks, score = kiwi.analyze(ct)[0]
                has_un = any(t.tag == "UN" for t in toks)
                per_char_scores.append((score / max(1, len(ct)), has_un, i))
            except Exception:
                per_char_scores.append((0.0, False, i))
        un_cands = [i for _, has_un, i in per_char_scores if has_un]
        if len(un_cands) == 1:
            return cleaned_toks[un_cands[0]]
        sorted_sc = sorted(per_char_scores, key=lambda x: x[0])
        worst_sc, _, worst_i = sorted_sc[0]
        second_sc = sorted_sc[1][0]
        # Only override positional fallback when one token is clearly anomalous vs the rest
        if second_sc - worst_sc >= 2.2:
            return cleaned_toks[worst_i]

    # 3) Positional fallback: center token for 3+ words, boundary check for 2 words
    if len(cleaned_toks) >= 3:
        return cleaned_toks[len(cleaned_toks) // 2]
    if para_text:
        norm_p = normalize_hwp_token(para_text)
        if norm_p.startswith(ctx):
            return cleaned_toks[0]
        if norm_p.endswith(ctx):
            return cleaned_toks[-1]
    return cleaned_toks[-1]


def extract_flagged_word_from_context(
    context: str,
    suggestions: list[str],
    para_text: str = "",
) -> str:
    """Identify the exact flagged word/phrase inside Hancom's spellcheck `context` snippet without COM.

    Evaluates n-grams from 1 up to max(sugg_wc + 2, 4) so BOTH multi-word splits (1 -> 3+ words,
    e.g. '탐구새싹이1' -> '탐구 새싹이 1') and multi-word merges (3+ -> 1 word) match accurately,
    while penalizing candidates that slice across bracket boundaries!
    """
    ctx = normalize_hwp_token(context)
    if not ctx:
        return ""

    tok_matches = list(_TOKEN_SPAN_RE.finditer(ctx))
    if not tok_matches:
        return ctx
    if len(tok_matches) == 1:
        raw_t = tok_matches[0].group(0)
        return _STRIP_EDGE_PUNCT_RE.sub("", raw_t) or raw_t

    first_sugg = normalize_hwp_token(suggestions[0]) if suggestions else ""
    if first_sugg:
        sugg_words = first_sugg.split()
        sugg_wc = len(sugg_words)
        sugg_compact = re.sub(r"\s+", "", first_sugg)
        sugg_clean = _STRIP_EDGE_PUNCT_RE.sub("", first_sugg)
        sugg_unbalanced = _has_unbalanced_brackets(first_sugg)

        best_score = -1.0
        best_cand = ""
        center_idx = len(tok_matches) / 2.0

        # Always include n=1..max(sugg_wc+2, 4) so 1->3+ splits and 3+->1 merges are NEVER missed!
        min_n = 1
        max_n = min(len(tok_matches), max(sugg_wc + 2, 4))
        for n in range(min_n, max_n + 1):
            for i in range(0, len(tok_matches) - n + 1):
                s_off = tok_matches[i].start()
                e_off = tok_matches[i + n - 1].end()
                raw_phrase = ctx[s_off:e_off]
                clean_phrase = _STRIP_EDGE_PUNCT_RE.sub("", raw_phrase) or raw_phrase
                # Prefer clean_phrase unless suggestion itself carries trailing sentence punctuation
                cand = (
                    raw_phrase
                    if (first_sugg and first_sugg[-1] in ".!?," and raw_phrase[-1] in ".!?,")
                    else clean_phrase
                )

                # Exact same as suggestion -> skip unless nothing else matches (a typo differs from suggestion!)
                is_identical = (cand == first_sugg) or (clean_phrase == sugg_clean)

                cand_compact = re.sub(r"\s+", "", cand)
                if cand_compact == sugg_compact and not is_identical:
                    # Pure spacing match (e.g. '수학문제를' vs '수학 문제를', '탐구새싹이1' vs '탐구 새싹이 1') -> highest score!
                    score = 1.95
                else:
                    score = _jamo_similarity(cand, first_sugg)
                    if is_identical:
                        score -= 0.45

                # Strong penalty if candidate slices across a bracket boundary (e.g. '탐구새싹이1) 구운')
                if _has_unbalanced_brackets(cand) and not sugg_unbalanced:
                    score -= 0.65

                # Mild preference for center token (Hancom shows ~1 word before & ~1 word after)
                mid = i + n / 2.0
                dist_penalty = 0.03 * abs(mid - center_idx)
                total = score - dist_penalty
                if total > best_score:
                    best_score = total
                    best_cand = cand

        if best_cand and best_score >= 0.35:
            return best_cand

    return _pick_no_suggestion_token(tok_matches, ctx, para_text)


def match_context_to_staged_paragraph(
    staged_paragraphs: list[StitchedParagraph],
    context: str,
    flagged_word: str,
    min_para_idx: int,
    min_char_pos: int,
) -> tuple[int, int, int, str]:
    """Only return a unique occurrence in the supplied context.

    A context-only lookup can identify a paragraph to assist word extraction,
    but can never supply a writable range. The cursor is a lower bound.
    """
    ctx = normalize_hwp_token(context)
    word = normalize_hwp_token(flagged_word)
    missing = (-1, -1, -1, word)
    if not ctx and not word:
        return missing
    candidate = None
    for index in range(max(0, min_para_idx), len(staged_paragraphs)):
        text = staged_paragraphs[index].virtual_text
        cursor = min_char_pos if index == min_para_idx else 0
        needle = ctx or word
        pos = text.find(needle, max(0, cursor - len(needle)))
        while pos >= 0:
            if not word:
                if pos + len(ctx) > cursor:
                    if candidate is not None:
                        return missing
                    candidate = (index, -1, -1, ctx)
            else:
                stop = pos + len(needle)
                start = text.find(word, max(cursor, pos), stop)
                if start >= 0:
                    end = start + len(word)
                    if text.find(word, start + 1, stop) >= 0:
                        return missing
                    hit = (index, start, end, text[max(0, start - 8):end])
                    if candidate is not None and candidate != hit:
                        return missing
                    candidate = hit
            pos = text.find(needle, pos + 1)
    return candidate or missing


def build_unique_staging_plan(
    staged_paragraphs: list[StitchedParagraph],
) -> tuple[list[StitchedParagraph], dict[str, list[int]]]:
    """Deduplicate identical `virtual_text` paragraphs for No-COM F8 staging.

    Prevents consecutive identical class-template sentences from triggering `ui_sig == last_ui_sig`
    skips or premature scan termination while speeding up F8 scanning on repetitive class records.
    """
    unique_staged: list[StitchedParagraph] = []
    vtext_to_indices: dict[str, list[int]] = {}
    for orig_idx, sp in enumerate(staged_paragraphs):
        vt = sp.virtual_text
        if vt not in vtext_to_indices:
            unique_staged.append(sp)
            vtext_to_indices[vt] = []
        vtext_to_indices[vt].append(orig_idx)
    return unique_staged, vtext_to_indices


def expand_nocom_hit_to_paragraphs(
    *,
    display_word: str,
    suggestions: list[str],
    category: str,
    help_text: str,
    context: str,
    char_s: int,
    char_e: int,
    anchor: str,
    target_indices: list[int],
    staged_paragraphs: list[StitchedParagraph],
    options: CheckOptions,
    whitelist: WhitelistMatcher,
    start_index: int,
) -> list[SpellIssue]:
    """Expand one deduplicated No-COM F8 hit onto every matching student `StitchedParagraph` independently."""
    emitted: list[SpellIssue] = []
    cur_idx = start_index
    for orig_p_idx in target_indices:
        st_para = staged_paragraphs[orig_p_idx] if 0 <= orig_p_idx < len(staged_paragraphs) else None
        matched_rec = st_para.primary_record if st_para is not None else None
        para_text = st_para.virtual_text if st_para is not None else context
        student_hint = st_para.location_label if st_para is not None else ""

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
            cur_idx += 1
            raw_issue = SpellIssue(
                index=cur_idx,
                original_word=display_word,
                suggestions=list(suggestions),
                selected_replacement="",
                category="자동 제외",
                help_text="",
                context=context or para_text[:80],
                action=IssueAction.WHITELIST_SKIPPED,
                kind=IssueKind.TYPO,
                selected=False,
                raw_saveblock=display_word,
                context_anchor=anchor,
                staged_para_idx=orig_p_idx,
                staged_para_text=para_text,
                staged_para_dup_rank=0,
                char_start=char_s,
                char_end=char_e,
                student_hint=student_hint,
                whitelist_reason=wl_reason,
                source_detector="한글 맞춤법(호환)",
            )
        else:
            kind = classify_spell_issue(
                display_word,
                suggestions,
                category,
                help_text,
                para_text=para_text,
                matched_record=matched_rec,
            )
            eff_suggestions = sanitize_obvious_spacing_suggestions(
                display_word, suggestions, kind, options.spacing_policy
            )
            default_checked = default_selected_for_kind(kind, options.spacing_policy)
            cur_idx += 1
            raw_issue = SpellIssue(
                index=cur_idx,
                original_word=display_word,
                suggestions=eff_suggestions,
                selected_replacement=eff_suggestions[0] if eff_suggestions else "",
                category=category or kind.value,
                help_text=help_text,
                context=context or para_text[:80],
                action=IssueAction.PENDING,
                kind=kind,
                selected=default_checked,
                raw_saveblock=display_word,
                context_anchor=anchor,
                staged_para_idx=orig_p_idx,
                staged_para_text=para_text,
                staged_para_dup_rank=0,
                char_start=char_s,
                char_end=char_e,
                student_hint=student_hint,
                whitelist_reason="",
                source_detector="한글 맞춤법(호환)",
            )
        resolved = (
            resolve_issue_on_stitched_paragraph(raw_issue, st_para)
            if st_para is not None
            else raw_issue
        )
        if resolved is not None:
            emitted.append(resolved)
    return emitted


class NoComHancomEngine:
    """Tier 2 No-COM engine: runs `Hwp.exe <stage.hml>` + `F8` UIA for Stage 1 and XML Writer for Stage 2."""

    def __init__(self, exe_path: str | Path, product_name: str = "", file_version: str = "", stealth: bool = True) -> None:
        self.exe_path = Path(exe_path)
        self.product_name = product_name or "한컴오피스 한글"
        self.hwp_version = f"{file_version} ({self.product_name} · 호환 모드)" if file_version else f"{self.product_name} (호환 모드)"
        self._stealth = stealth
        self.private_desktop: str | None = None
        self._spawned_pids: set[int] = set()
        self._pids_lock = threading.Lock()

    def all_tracked_pids(self) -> set[int]:
        with self._pids_lock:
            return set(self._spawned_pids)

    def __enter__(self) -> "NoComHancomEngine":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def close(self) -> None:
        # The staging window is closed in the scan's finally block.
        with self._pids_lock:
            self._spawned_pids.clear()

    def _find_loaded_window_for_file(
        self,
        filename_stem: str,
        candidate_pids: set[int],
    ) -> tuple[int, int]:
        """Find `(hwnd, pid)` of the Hancom main window that loaded `filename_stem`."""
        import win32gui
        import win32process

        found_hwnd = 0
        found_pid = 0

        def _cb(hwnd, _):
            nonlocal found_hwnd, found_pid
            if found_hwnd:
                return False
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if candidate_pids and pid not in candidate_pids:
                    return True
                title = win32gui.GetWindowText(hwnd) or ""
                if filename_stem.lower() in title.lower() and "맞춤법" not in title:
                    found_hwnd = hwnd
                    found_pid = pid
                    return False
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(_cb, None)
        except Exception:
            pass
        return found_hwnd, found_pid

    def scan_stitched_document(
        self,
        staged_paragraphs: list[StitchedParagraph],
        cell_records: list[CellRecord],
        options: CheckOptions,
        whitelist: WhitelistMatcher,
        progress_cb: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[list[SpellIssue], list[str], bool]:
        """Stage 1 No-COM Scan: launches Hwp.exe on temporary `.hml` and drives F8 via UIA."""
        import uiautomation as auto
        import win32con
        import win32gui

        issues: list[SpellIssue] = []
        warnings: list[str] = []
        was_cancelled = False

        def emit(pct: int, msg: str) -> None:
            if progress_cb:
                progress_cb(pct, msg)

        if not staged_paragraphs:
            emit(95, "검사할 서술형 본문 문장이 없습니다.")
            return [], [], False

        if not self.exe_path.exists():
            raise FileNotFoundError(f"한컴오피스 실행 파일을 찾을 수 없습니다: {self.exe_path}")

        pre_pids = get_running_hwp_pids()
        if self._stealth and pre_pids:
            warnings.append("기존 한글 문서를 보호하기 위해 호환 모드의 한글 실행을 생략하고 로컬 점검만 했습니다.")
            return self._finish_scan(
                issues, warnings, False, emit, cell_records, staged_paragraphs, options, whitelist
            )
        tmp_dir = Path(tempfile.mkdtemp(prefix="saenggibu_scan_nocom_"))
        stage_stem = f"sgb_stage_{tmp_dir.name[-8:]}"
        unique_staged, vtext_to_indices = build_unique_staging_plan(staged_paragraphs)
        stage_hml = build_staging_hml([sp.virtual_text for sp in unique_staged], tmp_dir / f"{stage_stem}.hml")

        proc: subprocess.Popen | None = None
        target_pid: int | None = None
        main_hwnd = 0
        windows = ExitStack()

        emit(20, f"호환(No-COM) 모드로 {self.product_name} 맞춤법 검사기 준비 중...")
        try:
            previous = current_window() if self._stealth else 0
            startup = None
            if self._stealth:
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = win32con.SW_SHOWMINNOACTIVE
            proc = subprocess.Popen(
                [str(self.exe_path), str(stage_hml)], close_fds=True, startupinfo=startup
            )
            with self._pids_lock:
                self._spawned_pids.add(proc.pid)

            # Wait up to 15s for the staging document window to load (handles child-process spawn!)
            load_deadline = time.time() + max(12.0, options.step_timeout_sec)
            while time.time() < load_deadline:
                if cancel_event is not None and cancel_event.is_set():
                    # Wait for the specific staging window so the finally block
                    # can close it, even when cancellation raced process startup.
                    was_cancelled = True
                cur_pids = get_running_hwp_pids()
                new_pids = cur_pids - pre_pids

                # Search among newly spawned PIDs first
                h, p = self._find_loaded_window_for_file(stage_stem, new_pids | {proc.pid})
                if h:
                    main_hwnd, target_pid = h, p
                    break
                # A shared instance may have other open documents. Leave it untouched.
                if pre_pids and self._find_loaded_window_for_file(stage_stem, pre_pids)[0]:
                    warnings.append("한글이 기존 창을 재사용하여 자동 조작을 중단했습니다. 검사 임시 문서 탭을 확인해 주세요.")
                    break
                time.sleep(0.12)

            if was_cancelled:
                warnings.append("사용자 요청으로 분석이 중단되었습니다.")
                return [], warnings, True

            if not main_hwnd or not target_pid:
                warnings.append(
                    "호환(No-COM) 모드에서 한글 창 로드를 확인하지 못해 로컬 연속공백·기재요령 점검 결과만 표시합니다."
                )
            else:
                emit(25, "한글 자체 맞춤법 검사(F8) 실행 중...")
                if self.private_desktop:
                    from .desktop_worker import _verify_window
                    _verify_window(main_hwnd, self.private_desktop, target_pid)
                windows.enter_context(quiet_spell_windows(
                    target_pid, main_hwnd,
                    enabled=self._stealth and not self.private_desktop and target_pid not in pre_pids, previous=previous,
                ))
                time.sleep(0.35)

                auto.InitializeUIAutomationInCurrentThread()
                try:
                    # Trigger F8 directly on HwpMainEditWnd child (100% silent, zero focus steal!)
                    spell_hwnd = 0
                    pop_hwnd = 0
                    pop_title = ""
                    adapter: SpellDialogAdapter | None = None

                    def _post_f8_to_editor(parent_hwnd: int) -> None:
                        edit_children: list[int] = []
                        all_children: list[int] = []

                        def _cb_ch(ch, _):
                            try:
                                cc = win32gui.GetClassName(ch) or ""
                                all_children.append(ch)
                                if any(k in cc for k in ("HwpMainEditWnd", "Edit", "View")):
                                    edit_children.append(ch)
                            except Exception:
                                pass
                            return True

                        try:
                            win32gui.EnumChildWindows(parent_hwnd, _cb_ch, None)
                        except Exception:
                            pass
                        targets = edit_children or all_children or [parent_hwnd]
                        for th in targets:
                            post_key(th, win32con.VK_F8)

                    for f8_try in range(3):
                        if cancel_event is not None and cancel_event.is_set():
                            return [], warnings, True
                        if self._find_loaded_window_for_file(stage_stem, {target_pid}) != (main_hwnd, target_pid):
                            break
                        if f8_try < 2:
                            _post_f8_to_editor(main_hwnd)
                        else:
                            # SendKeys targets the user's active app if acquiring focus fails.
                            post_key(main_hwnd, win32con.VK_F8)

                        wait_dl = time.time() + 3.0
                        while time.time() < wait_dl:
                            ws = scan_hancom_windows(target_pid)
                            if ws.spell_hwnd or ws.popup_hwnd:
                                spell_hwnd = ws.spell_hwnd
                                pop_hwnd = ws.popup_hwnd
                                pop_title = ws.popup_title
                                break
                            if cancel_event is not None and cancel_event.is_set():
                                return [], warnings, True
                            time.sleep(0.06)
                        if spell_hwnd or pop_hwnd:
                            break
                        if f8_try == 2:
                            adapter = SpellDialogAdapter.attach(0, main_hwnd)
                            if adapter is not None:
                                spell_hwnd = adapter.hwnd
                                break

                    if pop_hwnd and not spell_hwnd:
                        dismiss_popup_hwnd(pop_hwnd, pop_title, stealth=self._stealth)
                    elif spell_hwnd:
                        if self._stealth and not (adapter and adapter.is_docked_pane):
                            make_window_stealth(spell_hwnd)
                        if adapter is None:
                            adapter = SpellDialogAdapter.attach(spell_hwnd, main_hwnd)

                    if adapter is None and not pop_hwnd:
                        warnings.append("맞춤법 창에 연결하지 못해 한글 검사를 완료하지 못했습니다. 로컬 점검 결과만 표시합니다.")
                    if adapter is not None:
                        # Start spellcheck if dialog opens in '시작' standby state
                        if adapter.needs_start():
                            for attempt in range(4):
                                if cancel_event is not None and cancel_event.is_set():
                                    break
                                adapter.trigger_start()
                                start_dl = time.time() + 1.5
                                started = False
                                while time.time() < start_dl:
                                    if cancel_event is not None and cancel_event.is_set():
                                        break
                                    ws = scan_hancom_windows(target_pid)
                                    if ws.popup_hwnd:
                                        pop_hwnd, pop_title = ws.popup_hwnd, ws.popup_title
                                        started = True
                                        break
                                    c_txt, c_ed, c_cat = adapter.read_poll_signature()
                                    if c_txt or c_ed or (c_cat and "검사 시작" not in c_cat):
                                        started = True
                                        break
                                    time.sleep(0.015)
                                if started or (cancel_event is not None and cancel_event.is_set()):
                                    break
                                if attempt == 2:
                                    post_key(adapter.hwnd, win32con.VK_RETURN)

                        issue_idx = 0
                        cursor_para = 0
                        cursor_char = 0
                        last_ui_sig: tuple[str, str, str] | None = None
                        same_sig_count = 0
                        empty_standby_count = 0
                        cached_poll_sig: tuple[str, str, str] | None = None
                        scan_wall_deadline = time.time() + max(90.0, len(staged_paragraphs) * 1.5)

                        for _step in range(1, options.max_steps + 1):
                            if time.time() > scan_wall_deadline:
                                warnings.append("호환(No-COM) 맞춤법 검사 제한 시간 초과로 안전 종료했습니다.")
                                adapter.trigger_close()
                                break
                            if cancel_event is not None and cancel_event.is_set():
                                was_cancelled = True
                                warnings.append("사용자 요청으로 분석이 중단되었습니다.")
                                break

                            if not pop_hwnd:
                                ws = scan_hancom_windows(target_pid)
                                pop_hwnd, pop_title = ws.popup_hwnd, ws.popup_title
                            if pop_hwnd:
                                dismiss_popup_hwnd(pop_hwnd, pop_title, stealth=self._stealth)
                                adapter.trigger_close()
                                time.sleep(0.04)
                                break

                            if not adapter.is_docked_pane and not win32gui.IsWindow(adapter.hwnd):
                                break

                            if cached_poll_sig is not None:
                                context, first_edit, category = cached_poll_sig
                                cached_poll_sig = None
                                suggestions = [first_edit] if first_edit else []
                                help_text = ""
                            else:
                                context, first_edit, category = adapter.read_poll_signature()
                                suggestions = [first_edit] if first_edit else []
                                help_text = ""

                            wrong_hint = ""
                            if adapter.edit_wrong is not None:
                                wrong_hint = clean_alt_hint(
                                    read_ctrl_text(adapter.edit_wrong, is_win32_edit=adapter.is_win32_dialog)
                                )

                            # Detect completion standby state (context empty after last hit)
                            if not context and not first_edit:
                                ws_chk = scan_hancom_windows(target_pid)
                                if ws_chk.popup_hwnd:
                                    dismiss_popup_hwnd(ws_chk.popup_hwnd, ws_chk.popup_title, stealth=self._stealth)
                                    adapter.trigger_close()
                                    break
                                if last_ui_sig is not None:
                                    # Already processed at least 1 hit and returned to empty standby -> DONE!
                                    adapter.trigger_close()
                                    break
                                empty_standby_count += 1
                                if empty_standby_count >= 5:
                                    warnings.append("맞춤법 검사 시작 응답이 없어 로컬 검사 결과만 표시합니다.")
                                    adapter.trigger_close()
                                    break
                                adapter.trigger_start()
                                time.sleep(0.15)
                                continue

                            empty_standby_count = 0
                            ui_sig = (context, first_edit, category)
                            if ui_sig == last_ui_sig:
                                same_sig_count += 1
                                ws_stall = scan_hancom_windows(target_pid)
                                if ws_stall.popup_hwnd:
                                    dismiss_popup_hwnd(ws_stall.popup_hwnd, ws_stall.popup_title, stealth=self._stealth)
                                    adapter.trigger_close()
                                    break
                                if adapter.is_start_ready_again():
                                    adapter.trigger_close()
                                    break
                                if same_sig_count <= 3:
                                    adapter.trigger_skip()
                                    pop_hwnd, pop_title, cached_poll_sig = self._wait_ui_advance(
                                        adapter, ui_sig, target_pid, min(options.step_timeout_sec, 1.5)
                                    )
                                    continue
                                adapter.trigger_close()
                                break

                            same_sig_count = 0
                            last_ui_sig = ui_sig

                            # Locate candidate paragraph by context first so `para_text` assists boundary extraction!
                            pre_p_idx, _, _, _ = match_context_to_staged_paragraph(
                                unique_staged,
                                context,
                                wrong_hint,
                                min_para_idx=cursor_para,
                                min_char_pos=cursor_char,
                            )
                            hint_para_text = (
                                unique_staged[pre_p_idx].virtual_text
                                if 0 <= pre_p_idx < len(unique_staged)
                                else ""
                            )
                            display_word = wrong_hint or extract_flagged_word_from_context(
                                context,
                                suggestions,
                                para_text=hint_para_text,
                            )
                            u_idx, char_s, char_e, anchor = match_context_to_staged_paragraph(
                                unique_staged,
                                context,
                                display_word,
                                min_para_idx=cursor_para,
                                min_char_pos=cursor_char,
                            )

                            u_para = unique_staged[u_idx] if 0 <= u_idx < len(unique_staged) else None
                            u_vtext = u_para.virtual_text if u_para is not None else context

                            if u_idx >= 0:
                                # Only advance cursor monotonically when match wasn't a backward wraparound
                                if u_idx > cursor_para or (u_idx == cursor_para and char_e >= cursor_char):
                                    cursor_para = u_idx
                                    cursor_char = max(0, char_e)

                            if suggestions and display_word == suggestions[0]:
                                adapter.trigger_skip()
                                pop_hwnd, pop_title, cached_poll_sig = self._wait_ui_advance(
                                    adapter, ui_sig, target_pid, options.step_timeout_sec
                                )
                                continue

                            # Read help_text (and full suggestions for likely TYPO) ONCE per unique hit!
                            _, help_text, _, _, _, _ = adapter.read_fields(read_help=True, read_list=False)
                            probe_rec = u_para.primary_record if u_para is not None else None
                            probe_kind = classify_spell_issue(
                                display_word,
                                suggestions,
                                category,
                                help_text,
                                para_text=u_vtext,
                                matched_record=probe_rec,
                            )
                            if default_selected_for_kind(probe_kind, options.spacing_policy) and probe_kind == IssueKind.TYPO:
                                _, _, full_suggs, _, _, _ = adapter.read_fields(read_help=False, read_list=True)
                                if full_suggs:
                                    suggestions = full_suggs

                            target_indices = (
                                vtext_to_indices.get(u_vtext, [-1])
                                if u_para is not None
                                else [-1]
                            )
                            expanded = expand_nocom_hit_to_paragraphs(
                                display_word=display_word,
                                suggestions=suggestions,
                                category=category,
                                help_text=help_text,
                                context=context,
                                char_s=char_s,
                                char_e=char_e,
                                anchor=anchor,
                                target_indices=target_indices,
                                staged_paragraphs=staged_paragraphs,
                                options=options,
                                whitelist=whitelist,
                                start_index=issue_idx,
                            )
                            issue_idx += len(expanded)
                            issues.extend(expanded)

                            if issue_idx % 3 == 1:
                                pct = 28 + int(60 * (max(0, cursor_para) + 1) / max(1, len(unique_staged)))
                                emit(
                                    min(89, pct),
                                    f"호환(No-COM) 맞춤법 분석 중 ({max(0, cursor_para) + 1}/{len(unique_staged)} 고유 문단 · {len(issues)}건)",
                                )

                            adapter.trigger_skip()
                            pop_hwnd, pop_title, cached_poll_sig = self._wait_ui_advance(
                                adapter, ui_sig, target_pid, options.step_timeout_sec
                            )

                        else:
                            warnings.append("호환 모드의 검사 횟수 한도에 도달하여 일부 문단을 확인하지 못했습니다.")

                        # Cleanup any leftover dialog/popup
                        ws_end = scan_hancom_windows(target_pid)
                        if ws_end.popup_hwnd:
                            dismiss_popup_hwnd(ws_end.popup_hwnd, ws_end.popup_title, stealth=self._stealth)
                        if not adapter.is_docked_pane and win32gui.IsWindow(adapter.hwnd):
                            adapter.trigger_close()
                finally:
                    try:
                        auto.UninitializeUIAutomationInCurrentThread()
                    except Exception:
                        pass
        finally:
            windows.close()
            # A process started while we were waiting may belong to another user action.
            # Only close a window whose PID, title and handle still identify our staging file.
            if main_hwnd and target_pid and target_pid not in pre_pids:
                try:
                    if self._find_loaded_window_for_file(stage_stem, {target_pid}) == (main_hwnd, target_pid):
                        post_close_window(main_hwnd)
                        if proc is not None:
                            proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    warnings.append("검사 임시 문서가 닫혔는지 확인할 수 없습니다.")
            with self._pids_lock:
                self._spawned_pids.clear()
            shutil.rmtree(tmp_dir, ignore_errors=True)

        return self._finish_scan(
            issues, warnings, was_cancelled, emit, cell_records, staged_paragraphs, options, whitelist
        )

    @staticmethod
    def _finish_scan(issues, warnings, was_cancelled, emit, cell_records, staged_paragraphs, options, whitelist):
        if not was_cancelled:
            emit(91, "본문 연속 공백 · 조사 호응 · 로컬 문법 보완 전수 검사 중...")
            # Restore natural document reading order after deduplicated staging fan-out
            issues.sort(
                key=lambda x: (
                    x.staged_para_idx if x.staged_para_idx >= 0 else 10**9,
                    x.virtual_char_start if x.virtual_char_start >= 0 else x.char_start,
                    x.index,
                )
            )
            issues = deduplicate_stage1_issues(issues)
            extra_spacing = detect_extra_obvious_spacing_issues(
                cell_records,
                issues,
                start_index=len(issues),
                stitched_paragraphs=staged_paragraphs,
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
                    stitched_paragraphs=staged_paragraphs,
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

    def _wait_ui_advance(
        self,
        adapter: SpellDialogAdapter,
        prev_sig: tuple[str, str, str],
        target_pid: int,
        timeout_sec: float,
    ) -> tuple[int, str, tuple[str, str, str] | None]:
        """High-speed 10ms UIA poll until state advances or completion popup appears."""
        deadline = time.time() + min(timeout_sec, 1.8)
        time.sleep(0.012)
        checks = 0
        while time.time() < deadline:
            cur_sig = adapter.read_poll_signature()
            if cur_sig != prev_sig:
                return 0, "", cur_sig
            checks += 1
            if checks >= 2 and checks % 3 == 0:
                ws = scan_hancom_windows(target_pid)
                if ws.popup_hwnd:
                    if self._stealth:
                        make_window_stealth(ws.popup_hwnd)
                    return ws.popup_hwnd, ws.popup_title, None
            time.sleep(0.012 if checks < 15 else 0.025)
        return 0, "", None

    def apply_selected_issues(
        self,
        working_hwpx: Path,
        issues: list[SpellIssue],
        options: CheckOptions,
        progress_cb: ProgressCallback | None = None,
    ) -> list[str]:
        """Stage 2 (No-COM): Direct OWPML XML Writer — fast, deterministic, zero COM required."""
        return apply_issues_to_hwpx_xml(
            working_hwpx=working_hwpx,
            issues=issues,
            options=options,
            progress_cb=progress_cb,
        )
