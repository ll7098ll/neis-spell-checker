"""School-record-friendly deterministic typo, continuous-space, NEIS-exclusion & lenient style filter (100% local, non-AI).

Tuned directly against real NEIS 종합일람표 HWPX documents:
1. EXCLUDE NEIS system-generated areas & patterns completely:
   - Page headers ('1학년  1반'), table headers, school name / timestamp boxes
   - Volunteer performance column ('봉사활동 실적') and '(자율·자치활동)...(1시간)' lines
   - Club / sports club names ('(건강걷기부(1-1) : 방과후학교스포츠클럽)')
2. ALWAYS catch genuine/serious typos (`IssueKind.TYPO`, `IssueKind.NO_SUGGESTION`):
   - Input/spelling typos ('풀엇다'->'풀었다', '참며하고'->'참여하고', '맟춤법'->'맞춤법', '틀렷습니다'->'틀렸습니다')
   - Even when a sentence accidentally omits the trailing period or starts a merged sub-row!
3. ALWAYS catch EVERY continuous space inside teacher-authored narrative text (`IssueKind.OBVIOUS_SPACING`):
   - 2+ consecutive spaces ('  ', '   '), tabs, full-width spaces ('\\u3000'), space before punctuation (' .'),
     and detached particles/endings ('학생 은' -> '학생은')
4. LENIENTLY relax non-critical suggestions in SCHOOL_RELAXED mode (hidden & unchecked by default):
   - `IssueKind.STRICT_SPACING`: compound/condensed splits ('수학문제를'->'수학 문제를', '환경보호'->'환경 보호')
   - `IssueKind.STYLE_ADVISORY`: style/English-translation-tone/wording/punctuation advisories
"""

from __future__ import annotations

import re

from saenggibu_checker.hwpx_parser import strip_neis_system_lines
from saenggibu_checker.models import CellRecord, IssueAction, IssueKind, SpacingPolicy, SpellIssue

# Pure continuous whitespace matcher (never consumes surrounding words so adjacent multi-spaces both match!)
CONTINUOUS_SPACE_ONLY_RE = re.compile(r"(?:[ \t]{2,}|\u3000+)")
PUNCT_BEFORE_SPACE_RE = re.compile(r"(\S+)([ \t\u3000]+)([.,!?])")

# NEIS system-generated text patterns to exclude even if Hancom F8 flags them
_NEIS_GRADE_CLASS_RE = re.compile(r"^\d+\s*학년\s+\d+\s*반$")
_NEIS_CLUB_NAME_RE = re.compile(r"^[가-힣A-Za-z0-9·\-]+(?:부|클럽|반)$")
_NEIS_VOLUNTEER_FRAGMENT_RE = re.compile(r"(?:자치활동|자율활동|동아리활동|진로활동|봉사활동)\)|\([0-9.]+시간\)")

# Keywords in Hancom category/help_text indicating a genuine typo (never relax!)
SERIOUS_TYPO_HINTS: tuple[str, ...] = (
    "입력 오류",
    "철자 검사",
    "어미의 사용이 잘못",
    "잘못된 어미",
    "조사의 사용이 잘못",
    "잘못된 조사",
    "오타",
    "받침",
    "모음",
    "자음",
    "맞춤법에 어긋",
)

# Keywords indicating lenient style/translation/wording/punctuation advisory (not a severe typo)
STYLE_ADVISORY_HINTS: tuple[str, ...] = (
    "영어 투",
    "영어투",
    "번역 투",
    "번역투",
    "일본어투",
    "일본어 투",
    "순화",
    "다듬은 말",
    "우리말로",
    "적절한 우리말",
    "바꿔 써야 좋",
    "외래어",
    "문체",
    "표현이 어색",
    "권장",
    "쓰는 것이 좋",
    "쓰는 것이 자연",
    "이중 피동",
    "불필요한 피동",
    "중복 표현",
    "유의어",
    "한자어",
    "어울리지 않",
    "단어 사용 오류",
    "조어법 오류",
    "소유의 의미",
)

# Complete Korean sentence-final words (including common typos like 풀엇다/틀렷습니다) that are NOT page-split cuts
_COMPLETE_OR_TYPO_ENDING_RE = re.compile(
    r"(?:다|요|함|임|됨|음|기|니다|습니다|엇다|앗다|엿다|햇다|렷다|렷습니다|햇습니다)$"
)


def compute_para_dup_ranks(staged_entries: list[tuple[CellRecord, str]]) -> list[int]:
    """Return 0-based duplicate rank among identical staged lines for deterministic Stage-2 binding."""
    counts: dict[str, int] = {}
    ranks: list[int] = []
    for _, ln in staged_entries:
        r = counts.get(ln, 0)
        ranks.append(r)
        counts[ln] = r + 1
    return ranks


def match_neis_system_exclusion(
    original_word: str,
    context: str,
    matched_record: CellRecord | None,
) -> tuple[bool, str]:
    """Return (is_neis_system_excluded, reason) for NEIS headers, volunteer rows, and club/sports-club names."""
    orig = original_word.strip()
    ctx = context.strip()

    if matched_record is not None and matched_record.is_system_cell:
        role = matched_record.column_role or "시스템 영역"
        return True, f"나이스 시스템 영역 제외 ({role})"

    if _NEIS_GRADE_CLASS_RE.match(orig):
        return True, "나이스 학년·반 머리말 제외"

    if _NEIS_VOLUNTEER_FRAGMENT_RE.search(orig) or _NEIS_VOLUNTEER_FRAGMENT_RE.search(ctx):
        return True, "나이스 봉사활동 실적 영역 제외"

    if any(k in ctx for k in ("방과후학교스포츠클럽", "학교스포츠클럽", "스포츠클럽")):
        if _NEIS_CLUB_NAME_RE.match(orig) or orig in ctx.split(":")[0]:
            return True, f"스포츠클럽·동아리명 제외 ({orig})"
    if _NEIS_CLUB_NAME_RE.match(orig) and (f"{orig}(" in ctx or f"({orig}" in ctx):
        return True, f"동아리·부서명 제외 ({orig})"

    return False, ""


# Short Korean particles/endings that should NEVER be detached from the preceding word
_DETACHED_PARTICLES_ENDINGS: set[str] = {
    "은", "는", "이", "가", "을", "를", "의", "에", "로", "와", "과", "도", "만",
    "에서", "으로", "에게", "한테", "부터", "까지", "보다", "처럼", "이랑", "하고",
    "함", "임", "됨", "음", "다", "요", "며", "고", "서", "니", "면", "지", "나", "네",
}


def is_page_split_fragment(
    original_word: str,
    para_text: str,
    matched_record: CellRecord | None,
    category: str = "",
    help_text: str = "",
) -> bool:
    """Detect words genuinely sliced mid-word by NEIS automatic page breaks across tables.

    Guards against hiding real typos:
    - Only applies to table cells (`matched_record.table_index is not None`).
    - Never hides explicit spelling/input/ending/particle errors (`SERIOUS_TYPO_HINTS`).
    - Never hides complete/typo sentence endings missing a period (e.g. '풀엇다', '참며함').
    """
    orig = original_word.strip()
    pt = para_text.strip()
    if not orig or not pt or "  " in orig:
        return False

    # Must be inside a real table cell (never body paragraphs or unmarked text)
    if matched_record is None or matched_record.table_index is None:
        return False

    # Never relax explicit serious typo categories/help
    meta = f"{category} {help_text}"
    if any(k in meta for k in SERIOUS_TYPO_HINTS):
        return False

    # 1) Table cell ends abruptly mid-word without punctuation (short incomplete fragment like '어울', '기꺼', '정돈하')
    if pt.endswith(orig) and not re.search(r"[.!?)'\"」』]$", pt):
        if len(orig) <= 4 and not _COMPLETE_OR_TYPO_ENDING_RE.search(orig):
            return True

    # 2) True page-break continuation cell starts mid-word (e.g. '려하는', '른')
    if matched_record.is_page_continuation and pt.startswith(orig):
        if len(orig) <= 4 and not _COMPLETE_OR_TYPO_ENDING_RE.search(orig):
            return True

    return False


def classify_spell_issue(
    original_word: str,
    suggestions: list[str],
    category: str = "",
    help_text: str = "",
    para_text: str = "",
    matched_record: CellRecord | None = None,
) -> IssueKind:
    """Classify a Hancom spellchecker hit for lenient school-record review."""
    if is_page_split_fragment(original_word, para_text, matched_record, category=category, help_text=help_text):
        return IssueKind.STYLE_ADVISORY

    if not suggestions:
        return IssueKind.NO_SUGGESTION

    orig = original_word.strip()
    repl = suggestions[0].strip()

    # 0. Identical suggestion
    if orig == repl:
        return IssueKind.STYLE_ADVISORY

    # 1. Continuous spaces (2+ spaces/tabs or full-width space) -> ALWAYS OBVIOUS_SPACING!
    if re.search(r"[ \t]{2,}|\u3000+", orig):
        return IssueKind.OBVIOUS_SPACING

    # 2. Space immediately before punctuation -> ALWAYS OBVIOUS_SPACING!
    if re.search(r"[ \t]+[.,!?]", orig):
        return IssueKind.OBVIOUS_SPACING

    # 3. Compare character-only forms (ignoring whitespace)
    orig_compact = re.sub(r"\s+", "", orig)
    repl_compact = re.sub(r"\s+", "", repl)

    if orig_compact == repl_compact:
        orig_spaces = len(re.findall(r"[ \t\u3000]", orig))
        repl_spaces = len(re.findall(r"[ \t\u3000]", repl))
        if orig_spaces > repl_spaces:
            parts = orig.split()
            has_detached_particle = any(
                len(p) == 1 or p in _DETACHED_PARTICLES_ENDINGS for p in parts[1:]
            )
            if has_detached_particle:
                return IssueKind.OBVIOUS_SPACING
            return IssueKind.STRICT_SPACING
        return IssueKind.STRICT_SPACING

    # 4. Punctuation-only addition/removal
    orig_nopunct = re.sub(r"[.,!?;:·\"'()]", "", orig_compact)
    repl_nopunct = re.sub(r"[.,!?;:·\"'()]", "", repl_compact)
    if orig_nopunct == repl_nopunct:
        return IssueKind.STYLE_ADVISORY

    # 5. Distinguish serious typos from lenient style/translation/wording advisories
    meta = f"{category} {help_text}"
    is_explicit_serious = any(k in meta for k in SERIOUS_TYPO_HINTS)
    is_advisory = any(k in meta for k in STYLE_ADVISORY_HINTS)

    if is_advisory and not is_explicit_serious:
        return IssueKind.STYLE_ADVISORY

    if (" " in orig or " " in repl) and not is_explicit_serious:
        if "입력 오류" not in meta and "조사" not in category and "어미" not in category:
            return IssueKind.STYLE_ADVISORY

    return IssueKind.TYPO


def default_selected_for_kind(kind: IssueKind, policy: SpacingPolicy) -> bool:
    """Return whether an issue kind should be checked by default under the chosen policy."""
    if policy == SpacingPolicy.STANDARD:
        return True
    return kind not in (IssueKind.STRICT_SPACING, IssueKind.STYLE_ADVISORY)


def deduplicate_stage1_issues(issues: list[SpellIssue]) -> list[SpellIssue]:
    """Remove duplicate Stage-1 detections on the exact same (staged_para_idx, span/word) and renumber."""
    deduped: list[SpellIssue] = []
    seen_exact: set[tuple[int, int, int, str]] = set()
    for it in issues:
        if it.kind == IssueKind.OBVIOUS_SPACING and it.selected_replacement:
            if CONTINUOUS_SPACE_ONLY_RE.search(it.selected_replacement):
                it.selected_replacement = CONTINUOUS_SPACE_ONLY_RE.sub(" ", it.selected_replacement)
        if it.staged_para_idx >= 0 and it.char_start >= 0 and it.char_end > it.char_start:
            sig = (it.staged_para_idx, it.char_start, it.char_end, it.original_word)
            if sig in seen_exact:
                continue
            seen_exact.add(sig)
        deduped.append(it)
    for idx, it in enumerate(deduped, start=1):
        it.index = idx
    return deduped


def _spans_overlap(a_s: int, a_e: int, b_s: int, b_e: int) -> bool:
    return a_s < b_e and a_e > b_s


def detect_extra_obvious_spacing_issues(
    cell_records: list[CellRecord],
    existing_issues: list[SpellIssue],
    start_index: int,
    staged_entries: list[tuple[CellRecord, str]] | None = None,
) -> list[SpellIssue]:
    """Detect EVERY continuous space (2+ spaces, tabs, full-width spaces) and space-before-punctuation
    in teacher-authored narrative text ONLY (skipping NEIS system headers, volunteer cells & club labels).

    Guarantees ZERO overlap or duplication with Hancom F8 issues, adjacent multi-spaces, or space-before-punct!
    """
    if staged_entries is None:
        raw_staged: list[tuple[CellRecord, str]] = []
        for rec in cell_records:
            if rec.is_system_cell:
                continue
            cleaned = strip_neis_system_lines(rec.text)
            if not cleaned:
                continue
            for raw_ln in cleaned.splitlines():
                ln = raw_ln.strip()
                if ln:
                    raw_staged.append((rec, ln))
    else:
        raw_staged = staged_entries

    dup_ranks = compute_para_dup_ranks(raw_staged)
    lines_to_scan = [(i, rec, ln, dup_ranks[i]) for i, (rec, ln) in enumerate(raw_staged)]

    by_para: dict[int, list[SpellIssue]] = {}
    legacy_counts: dict[tuple[str, str], int] = {}
    for ex in existing_issues:
        if ex.staged_para_idx >= 0:
            by_para.setdefault(ex.staged_para_idx, []).append(ex)
        else:
            key = (ex.student_hint, ex.original_word)
            legacy_counts[key] = legacy_counts.get(key, 0) + 1

    extras: list[SpellIssue] = []
    idx = start_index

    for p_idx, rec, line_text, dup_rank in lines_to_scan:
        para_existing = by_para.get(p_idx, [])

        claimed_spans: list[tuple[int, int]] = []
        for ex in para_existing:
            if ex.char_start >= 0 and ex.char_end > ex.char_start:
                if ex.action == IssueAction.WHITELIST_SKIPPED or ex.selected or ex.kind in (
                    IssueKind.TYPO,
                    IssueKind.NO_SUGGESTION,
                    IssueKind.OBVIOUS_SPACING,
                ):
                    claimed_spans.append((ex.char_start, ex.char_end))

        handled_ws_spans: list[tuple[int, int]] = []

        def _existing_covers_ws(ws_s: int, ws_e: int, spaces: str, phrase_for_legacy: str) -> bool:
            for ex in para_existing:
                if ex.char_start >= 0 and ex.char_end > ex.char_start:
                    if _spans_overlap(ws_s, ws_e, ex.char_start, ex.char_end):
                        if ex.action == IssueAction.WHITELIST_SKIPPED:
                            return True
                        if (
                            ex.kind == IssueKind.OBVIOUS_SPACING
                            or CONTINUOUS_SPACE_ONLY_RE.search(ex.original_word)
                            or re.search(r"[ \t\u3000]+[.,!?]", ex.original_word)
                        ):
                            return True
            for ex in existing_issues:
                if ex.staged_para_idx >= 0:
                    continue
                if ex.student_hint == rec.location and (
                    spaces in ex.original_word or phrase_for_legacy in ex.original_word
                ) and (phrase_for_legacy in ex.original_word or ex.original_word in phrase_for_legacy):
                    if legacy_counts.get((ex.student_hint, ex.original_word), 0) > 0:
                        legacy_counts[(ex.student_hint, ex.original_word)] -= 1
                        return True
            return False

        # 1) Space(s) before punctuation FIRST
        for m in PUNCT_BEFORE_SPACE_RE.finditer(line_text):
            ws_s, ws_e = m.start(2), m.end(2)
            spaces = m.group(2)
            punct = m.group(3)
            full_s, full_e = m.start(0), m.end(0)
            full_phrase = m.group(0)

            if _existing_covers_ws(ws_s, ws_e, spaces, full_phrase):
                handled_ws_spans.append((ws_s, ws_e))
                continue

            s_span = full_s
            for cs, ce in claimed_spans:
                if _spans_overlap(s_span, ws_s, cs, ce):
                    s_span = max(s_span, min(ws_s, ce))

            raw_phrase = line_text[s_span:full_e]
            left_part = line_text[s_span:ws_s]
            fixed = f"{left_part}{punct}"
            handled_ws_spans.append((ws_s, ws_e))
            claimed_spans.append((s_span, full_e))

            ctx_s = max(0, s_span - 14)
            ctx_e = min(len(line_text), full_e + 14)
            anchor = line_text[max(0, s_span - 8) : full_e]
            idx += 1
            extras.append(
                SpellIssue(
                    index=idx,
                    original_word=raw_phrase,
                    suggestions=[fixed],
                    selected_replacement=fixed,
                    category="문장부호 앞 공백",
                    help_text="마침표·쉼표 등 문장부호 앞에 불필요한 공백이 들어갔습니다.",
                    context=line_text[ctx_s:ctx_e],
                    kind=IssueKind.OBVIOUS_SPACING,
                    selected=True,
                    raw_saveblock=raw_phrase,
                    context_anchor=anchor,
                    staged_para_idx=p_idx,
                    staged_para_text=line_text,
                    staged_para_dup_rank=dup_rank,
                    char_start=s_span,
                    char_end=full_e,
                    hwp_pos=(0, 0, 0),
                    student_hint=rec.location,
                    source_detector="로컬 연속공백/부호 검사",
                )
            )

        # 2) EVERY remaining continuous space (2+ spaces/tabs or full-width \u3000)
        for m in CONTINUOUS_SPACE_ONLY_RE.finditer(line_text):
            ws_s, ws_e = m.start(), m.end()
            spaces = m.group(0)

            if any(_spans_overlap(ws_s, ws_e, hs, he) for hs, he in handled_ws_spans):
                continue

            ls = ws_s
            while ls > 0 and not line_text[ls - 1].isspace():
                ls -= 1
            re_end = ws_e
            while re_end < len(line_text) and not line_text[re_end].isspace():
                re_end += 1

            full_phrase = line_text[ls:re_end]
            if _existing_covers_ws(ws_s, ws_e, spaces, full_phrase):
                handled_ws_spans.append((ws_s, ws_e))
                continue

            for cs, ce in claimed_spans:
                if _spans_overlap(ls, ws_s, cs, ce):
                    ls = max(ls, min(ws_s, ce))
                if _spans_overlap(ws_e, re_end, cs, ce):
                    re_end = min(re_end, max(ws_e, cs))

            left = line_text[ls:ws_s]
            right = line_text[ws_e:re_end]
            raw_phrase = line_text[ls:re_end]
            if not raw_phrase:
                continue

            if ws_s > 0 and ws_e < len(line_text):
                fixed = f"{left} {right}"
            else:
                fixed = f"{left}{right}"

            handled_ws_spans.append((ws_s, ws_e))
            claimed_spans.append((ls, re_end))

            ctx_s = max(0, ls - 14)
            ctx_e = min(len(line_text), re_end + 14)
            anchor = line_text[max(0, ls - 8) : re_end]
            space_desc = "전각 공백" if "\u3000" in spaces else f"연속 공백({len(spaces)}칸)"
            idx += 1
            extras.append(
                SpellIssue(
                    index=idx,
                    original_word=raw_phrase,
                    suggestions=[fixed],
                    selected_replacement=fixed,
                    category=space_desc,
                    help_text=f"{space_desc}이 입력되었습니다. 단일 띄어쓰기로 정리하세요.",
                    context=line_text[ctx_s:ctx_e],
                    kind=IssueKind.OBVIOUS_SPACING,
                    selected=True,
                    raw_saveblock=raw_phrase,
                    context_anchor=anchor,
                    staged_para_idx=p_idx,
                    staged_para_text=line_text,
                    staged_para_dup_rank=dup_rank,
                    char_start=ls,
                    char_end=re_end,
                    hwp_pos=(0, 0, 0),
                    student_hint=rec.location,
                    source_detector="로컬 연속공백/부호 검사",
                )
            )

    return extras
