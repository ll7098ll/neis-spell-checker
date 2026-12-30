"""School-record-friendly deterministic typo, continuous-space, NEIS/officer-exclusion & lenient style filter.

100% local, non-AI, zero user-dictionary dependency:
1. EXCLUDE NEIS system-generated areas, volunteer activities, club/sports-club names, and officer period blocks:
   - Page headers ('1학년  1반'), table headers, school name / timestamp boxes
   - Volunteer performance tables/columns/lines ('봉사활동', '봉사활동 실적', '(2시간)')
   - Club / sports club names ('(건강걷기부(1-1) : 방과후학교스포츠클럽)', '(보드게임부)', dynamic cell club names)
   - Officer titles & period brackets ('1학기 학급회장(2025.03.01.-2025.08.18.)' -> verified separately!)
2. ALWAYS catch genuine/serious typos (`IssueKind.TYPO`, `IssueKind.NO_SUGGESTION`):
   - Uses NFD Jamo edit-distance so real spelling/ending typos inside multi-word phrases are NEVER falsely
     demoted to `STYLE_ADVISORY`!
3. ALWAYS catch EVERY continuous space, invisible space (`\\u00A0`, `\\u200B`, `\\uFEFF`), and space-before-punctuation
   inside teacher-authored narrative text (`IssueKind.OBVIOUS_SPACING`).
4. Document-level Consensus (`mark_document_repeated_terms`):
   - Repeated unknown tokens (3+ occurrences with NO suggestion across the same document) are automatically
     grouped as `IssueKind.REPEATED_TERM` so school-specific terms don't require a user dictionary!
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections import Counter

from saenggibu_checker.models import (
    CellRecord,
    IssueAction,
    IssueKind,
    SpacingPolicy,
    SpellIssue,
    StitchedParagraph,
)
from saenggibu_checker.neis_filter import (
    find_club_protected_spans,
    strip_neis_system_lines,
)
from saenggibu_checker.officer_checker import is_officer_protected_token
from saenggibu_checker.whitelist import strip_token_punctuation

# Pure continuous whitespace matcher (never consumes surrounding words so adjacent multi-spaces both match!)
CONTINUOUS_SPACE_ONLY_RE = re.compile(r"(?:[ \t]{2,}|\u3000+)")
PUNCT_BEFORE_SPACE_RE = re.compile(r"(\S+)([ \t\u3000]+)([.,!?])")

# NEIS system-generated text patterns to exclude even if Hancom F8 flags them
_NEIS_GRADE_CLASS_RE = re.compile(r"^\d+\s*학년\s+\d+\s*반$")
_NEIS_CLUB_NAME_RE = re.compile(
    r"^[가-힣A-Za-z0-9·\-&/+]+(?:부|클럽|반|동아리|팀|단|회|스카우트|아람단|우주소년단|걸스카우트|보이스카우트|RCY)(?:\s*[0-9A-Za-z]{1,3}(?:반|조|기)?)?$"
)
_NEIS_VOLUNTEER_TAG_RE = re.compile(r"[\(\[]\s*봉사\s*활동\s*[\)\]]|봉사활동\s*실적")
_NEIS_PURE_HOURS_RE = re.compile(r"^\(?\s*\d+(?:\.\d+)?\s*시간\s*\)?$")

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
    *,
    para_text: str = "",
    char_start: int = -1,
    char_end: int = -1,
    exclude_volunteer: bool = True,
    exclude_club_names: bool = True,
) -> tuple[bool, str]:
    """Return `(is_excluded, reason)` for NEIS headers, volunteer areas, club/sports-club names, and officer periods."""
    orig = original_word.strip()
    orig_clean = strip_token_punctuation(orig)
    ctx = context.strip()

    if matched_record is not None and matched_record.is_system_cell:
        role = matched_record.column_role or "시스템 영역"
        return True, f"나이스 비검사 영역 제외 ({role})"

    if _NEIS_GRADE_CLASS_RE.match(orig):
        return True, "나이스 학년·반 머리말 제외"

    # Volunteer exclusion: NEVER exclude genuine typos just because `(2시간)` appears elsewhere in context!
    if exclude_volunteer:
        if _NEIS_VOLUNTEER_TAG_RE.search(orig) or _NEIS_VOLUNTEER_TAG_RE.search(ctx):
            return True, "나이스 봉사활동 영역 제외"
        if _NEIS_PURE_HOURS_RE.match(orig):
            return True, "나이스 활동시간 표기 제외"

    # Club / sports-club names (from inline protected spans, context OR dynamically extracted from this student's cell/row!)
    if exclude_club_names:
        col_role = matched_record.column_role if matched_record is not None else ""
        club_spans = find_club_protected_spans(para_text or ctx, column_role=col_role)
        if club_spans:
            if char_start >= 0 and char_end > char_start:
                for cs, ce in club_spans:
                    if cs <= char_start and char_end <= ce:
                        return True, f"동아리·스포츠클럽명 자동 제외 ({orig_clean or orig})"
            elif para_text or ctx:
                hay = para_text or ctx
                pos = hay.find(orig)
                if pos >= 0:
                    for cs, ce in club_spans:
                        if cs <= pos and pos + len(orig) <= ce:
                            return True, f"동아리·스포츠클럽명 자동 제외 ({orig_clean or orig})"

        if any(k in ctx for k in ("방과후학교스포츠클럽", "학교스포츠클럽", "스포츠클럽")):
            if _NEIS_CLUB_NAME_RE.match(orig_clean) or (":" in ctx and orig_clean and orig_clean in ctx.split(":")[0]):
                return True, f"스포츠클럽·동아리명 제외 ({orig_clean or orig})"
        if orig_clean and _NEIS_CLUB_NAME_RE.match(orig_clean) and (
            f"{orig_clean}(" in ctx or f"({orig_clean}" in ctx or f"[{orig_clean}" in ctx
        ):
            return True, f"동아리·부서명 제외 ({orig_clean})"

        if matched_record is not None and matched_record.club_names:
            for cn in matched_record.club_names:
                if cn and (
                    orig_clean == cn
                    or orig == cn
                    or (len(cn) >= 2 and orig_clean.startswith(cn) and len(orig_clean) <= len(cn) + 3)
                ):
                    return True, f"동아리·스포츠클럽명 자동 제외 ({cn})"

    # Officer title & period blocks (verified by officer_checker, NOT spell typo!)
    ok_off, off_reason = is_officer_protected_token(
        orig,
        para_text or ctx,
        char_start=char_start,
        char_end=char_end,
    )
    if ok_off:
        return True, off_reason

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
    """Detect words genuinely sliced mid-word by NEIS automatic page breaks across tables."""
    orig = original_word.strip()
    pt = para_text.strip()
    if not orig or not pt or "  " in orig:
        return False

    if matched_record is None or matched_record.table_index is None:
        return False

    meta = f"{category} {help_text}"
    if any(k in meta for k in SERIOUS_TYPO_HINTS):
        return False

    if pt.endswith(orig) and not re.search(r"[.!?)'\"」』]$", pt):
        if len(orig) <= 4 and not _COMPLETE_OR_TYPO_ENDING_RE.search(orig):
            return True

    if matched_record.is_page_continuation and pt.startswith(orig):
        if len(orig) <= 4 and not _COMPLETE_OR_TYPO_ENDING_RE.search(orig):
            return True

    return False


def _jamo_edit_distance(a: str, b: str) -> int:
    """Compute exact Levenshtein distance on NFD Hangul jamo strings."""
    na = unicodedata.normalize("NFD", a)
    nb = unicodedata.normalize("NFD", b)
    if na == nb:
        return 0
    if not na:
        return len(nb)
    if not nb:
        return len(na)
    prev = list(range(len(nb) + 1))
    for i, ca in enumerate(na, start=1):
        cur = [i]
        for j, cb in enumerate(nb, start=1):
            cost = 0 if ca == cb else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def _multiword_contains_genuine_typo(orig: str, repl: str) -> bool:
    """Return True if a multi-word replacement fixes a genuine close-jamo typo on one word
    (e.g. '문제를 풀엇다' -> '문제를 풀었다', '발표를 잘햇음' -> '발표를 잘했음')
    rather than rewriting phrasing/style (e.g. '자신의 생각을' -> '제 생각을').
    """
    o_parts = orig.split()
    r_parts = repl.split()
    if len(o_parts) != len(r_parts):
        return False
    diffs = [(o, r) for o, r in zip(o_parts, r_parts) if o != r]
    if len(diffs) != 1:
        return False
    ow, rw = diffs[0]
    if len(ow) < 2 or len(rw) < 2:
        return False
    dist = _jamo_edit_distance(ow, rw)
    ratio = difflib.SequenceMatcher(None, unicodedata.normalize("NFD", ow), unicodedata.normalize("NFD", rw)).ratio()
    # Close phonological/keystroke typo (1~2 jamo edits on >=2 syllable word, high similarity)
    return dist <= 2 and ratio >= 0.72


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
                p in _DETACHED_PARTICLES_ENDINGS for p in parts[1:]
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
            # Improved: check NFD jamo edit distance so real multi-word typos are NEVER hidden!
            if _multiword_contains_genuine_typo(orig, repl):
                return IssueKind.TYPO
            return IssueKind.STYLE_ADVISORY

    return IssueKind.TYPO


def sanitize_obvious_spacing_suggestions(
    original_word: str,
    suggestions: list[str],
    kind: IssueKind,
    policy: SpacingPolicy,
) -> list[str]:
    """Under SCHOOL_RELAXED, prevent Hancom from bundling a strict-spacing word split/merge
    inside an OBVIOUS_SPACING suggestion (e.g. '참여함.  배구형' -> '참여함. 배 구형' becomes
    '참여함. 배구형', preserving Hancom's raw suggestion as secondary option).
    """
    if (
        policy != SpacingPolicy.SCHOOL_RELAXED
        or kind != IssueKind.OBVIOUS_SPACING
        or not suggestions
    ):
        return list(suggestions)

    orig = original_word.strip()
    repl = suggestions[0].strip()
    if not orig or not repl:
        return list(suggestions)

    orig_compact = re.sub(r"\s+", "", orig)
    repl_compact = re.sub(r"\s+", "", repl)
    if orig_compact != repl_compact:
        return list(suggestions)

    safe_ws_fix = re.sub(r"[ \t\u3000]+", " ", orig)
    safe_ws_fix = re.sub(r" +([.,!?])", r"\1", safe_ws_fix)
    if safe_ws_fix == orig or safe_ws_fix == repl:
        return list(suggestions)

    # Allow repl only when it merges detached particles without introducing strict-spacing splits
    safe_toks = safe_ws_fix.split(" ")
    repl_toks = repl.split(" ")
    if len(repl_toks) < len(safe_toks):
        only_detached = True
        r_idx = 0
        s_idx = 0
        while s_idx < len(safe_toks) and r_idx < len(repl_toks):
            cur = safe_toks[s_idx]
            target = repl_toks[r_idx]
            if cur == target:
                s_idx += 1
                r_idx += 1
                continue
            merged = cur
            s_idx += 1
            while s_idx < len(safe_toks) and len(merged) < len(target):
                part = safe_toks[s_idx]
                if part not in _DETACHED_PARTICLES_ENDINGS:
                    only_detached = False
                    break
                merged += part
                s_idx += 1
            if not only_detached or merged != target:
                only_detached = False
                break
            r_idx += 1
        if only_detached and s_idx == len(safe_toks) and r_idx == len(repl_toks):
            return list(suggestions)

    return [safe_ws_fix] + [s for s in suggestions if s.strip() != safe_ws_fix]


def default_selected_for_kind(kind: IssueKind, policy: SpacingPolicy) -> bool:
    """Return whether an issue kind should be checked by default under the chosen policy."""
    if kind == IssueKind.REVIEW_SPELLING:
        return False
    if policy == SpacingPolicy.STANDARD:
        return kind != IssueKind.REPEATED_TERM
    return kind not in (IssueKind.STRICT_SPACING, IssueKind.STYLE_ADVISORY, IssueKind.REPEATED_TERM)


def review_hancom_suggestions(issues: list[SpellIssue]) -> None:
    """Apply the initial review policy after matching local evidence to F8 coordinates.

    Hancom also labels paraphrases as spelling errors. A literal substitution
    is preselected only when it has independent confirmation or changes
    whitespace alone. Do not discard the original choices in either view.
    """
    for item in issues:
        if (not item.source_detector.startswith("한글 맞춤법") or item.rule_id
                or item.action != IssueAction.PENDING or item.review_only):
            continue
        original, replacement = item.original_word, item.selected_replacement
        if not replacement or "".join(original.split()) == "".join(replacement.split()):
            continue
        item.selected = False
        if item.kind in (IssueKind.STYLE_ADVISORY, IssueKind.REPEATED_TERM):
            continue

        before, after = original.split(), replacement.split()
        # Inserting a connector, a particle, or an auxiliary in an existing
        # phrase is a grammar suggestion, not a verified transcription error.
        phrase_edit = len(before) > 1 and (
            len(before) != len(after)
            or any(a != b and (a.startswith(b) or b.startswith(a)) for a, b in zip(before, after))
        )
        if phrase_edit or (len(before) == 1 and len(after) > 1 and len(replacement) > len(original) + 2):
            item.kind = IssueKind.STYLE_ADVISORY
            item.category = "한글 표현 제안"
        else:
            item.kind = IssueKind.REVIEW_SPELLING
            item.category = "표기 확인"
        item.help_text = "한글의 대치어가 원래 뜻과 문장에 맞는지 확인하세요. " + item.help_text


def mark_document_repeated_terms(
    issues: list[SpellIssue],
    policy: SpacingPolicy,
    min_count: int = 3,
) -> None:
    """Dictionary-free Document-Level Consensus:
    When Hancom F8 flags the EXACT same unknown word >= `min_count` times with NO suggestion
    across a single document (e.g. a school-specific program or modern pedagogical term),
    reclassify it as `IssueKind.REPEATED_TERM` so teachers are not spammed without needing a user dictionary!
    """
    counts: Counter[str] = Counter()
    for it in issues:
        if it.action == IssueAction.WHITELIST_SKIPPED:
            continue
        if it.kind == IssueKind.NO_SUGGESTION and not it.suggestions:
            tok = it.original_word.strip()
            # Only group clean Hangul/alphanumeric single words (never malformed jamo or punctuation!)
            if tok and " " not in tok and re.match(r"^[가-힣A-Za-z0-9·\-]{2,20}$", tok):
                counts[tok] += 1

    repeated = {w for w, c in counts.items() if c >= min_count}
    if not repeated:
        return

    for it in issues:
        if it.action == IssueAction.WHITELIST_SKIPPED:
            continue
        tok = it.original_word.strip()
        if it.kind == IssueKind.NO_SUGGESTION and not it.suggestions and tok in repeated:
            it.kind = IssueKind.REPEATED_TERM
            it.category = f"문서 반복 미등재어({counts[tok]}회)"
            it.help_text = (
                f"이 문서에 대치어 없이 {counts[tok]}회 반복 등장한 어휘입니다. "
                "학교 특색 활동명·신규 교육 용어일 가능성이 높아 기본 선택에서 제외했습니다."
            )
            it.selected = False


def deduplicate_stage1_issues(issues: list[SpellIssue]) -> list[SpellIssue]:
    """Remove duplicate Stage-1 detections on the exact same (staged_para_idx, span/word) and renumber."""
    deduped: list[SpellIssue] = []
    seen_exact: set[tuple[int, int, int, str]] = set()
    seen_spans_by_para: dict[int, list[tuple[int, int, str]]] = {}

    for it in issues:
        if it.kind == IssueKind.OBVIOUS_SPACING and it.selected_replacement:
            if CONTINUOUS_SPACE_ONLY_RE.search(it.selected_replacement):
                it.selected_replacement = CONTINUOUS_SPACE_ONLY_RE.sub(" ", it.selected_replacement)
        if it.staged_para_idx >= 0 and it.char_start >= 0 and it.char_end > it.char_start:
            sig = (it.staged_para_idx, it.char_start, it.char_end, it.original_word)
            if sig in seen_exact:
                continue
            # Avoid duplicate hits from both Hancom F8 and local Korean grammar checker on the same span
            prev_spans = seen_spans_by_para.get(it.staged_para_idx, [])
            if any(
                it.char_start == ps and it.char_end == pe and it.original_word == pw
                for ps, pe, pw in prev_spans
            ):
                continue
            seen_exact.add(sig)
            prev_spans.append((it.char_start, it.char_end, it.original_word))
            seen_spans_by_para[it.staged_para_idx] = prev_spans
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
    stitched_paragraphs: list[StitchedParagraph] | None = None,
    *,
    exclude_volunteer: bool = True,
    exclude_club_names: bool = True,
    disabled_rules: list[str] | None = None,
) -> list[SpellIssue]:
    """Detect EVERY continuous space (2+ spaces, tabs, full-width spaces) and space-before-punctuation
    in teacher-authored narrative text ONLY (skipping NEIS system headers, volunteer cells & club labels).
    """
    from saenggibu_checker.table_stitcher import resolve_issue_on_stitched_paragraph

    stitched_by_idx: dict[int, StitchedParagraph] = {}
    if stitched_paragraphs is not None:
        raw_staged: list[tuple[CellRecord, str]] = [
            (sp.primary_record, sp.virtual_text) for sp in stitched_paragraphs
        ]
        for i, sp in enumerate(stitched_paragraphs):
            stitched_by_idx[i] = sp
    elif staged_entries is None:
        raw_staged = []
        for rec in cell_records:
            if rec.is_system_cell:
                continue
            cleaned = strip_neis_system_lines(
                rec.text,
                exclude_volunteer=exclude_volunteer,
                exclude_club_names=exclude_club_names,
                column_role=rec.column_role,
            )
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

    def _ex_vspan(ex: SpellIssue) -> tuple[int, int]:
        if ex.virtual_char_start >= 0 and ex.virtual_char_end > ex.virtual_char_start:
            return ex.virtual_char_start, ex.virtual_char_end
        return ex.char_start, ex.char_end

    for p_idx, rec, line_text, dup_rank in lines_to_scan:
        para_existing = by_para.get(p_idx, [])
        st_para = stitched_by_idx.get(p_idx)
        loc_label = st_para.location_label if st_para is not None else rec.location
        synthetic_boundaries = (
            {b_off for b_off, _glue in st_para.join_boundaries}
            if st_para is not None and st_para.join_boundaries
            else set()
        )
        club_spans = (
            find_club_protected_spans(line_text, column_role=rec.column_role)
            if exclude_club_names
            else []
        )

        claimed_spans: list[tuple[int, int]] = []
        for ex in para_existing:
            es, ee = _ex_vspan(ex)
            if es >= 0 and ee > es:
                if ex.action == IssueAction.WHITELIST_SKIPPED or ex.selected or ex.kind in (
                    IssueKind.TYPO,
                    IssueKind.NO_SUGGESTION,
                    IssueKind.OBVIOUS_SPACING,
                ):
                    claimed_spans.append((es, ee))

        handled_ws_spans: list[tuple[int, int]] = []

        def _existing_covers_ws(ws_s: int, ws_e: int, spaces: str, phrase_for_legacy: str) -> bool:
            if any(cs <= ws_s and ws_e <= ce for cs, ce in club_spans):
                return True
            for ex in para_existing:
                es, ee = _ex_vspan(ex)
                if es >= 0 and ee > es:
                    if _spans_overlap(ws_s, ws_e, es, ee):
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
                if ex.student_hint == loc_label and (
                    spaces in ex.original_word or phrase_for_legacy in ex.original_word
                ) and (phrase_for_legacy in ex.original_word or ex.original_word in phrase_for_legacy):
                    if legacy_counts.get((ex.student_hint, ex.original_word), 0) > 0:
                        legacy_counts[(ex.student_hint, ex.original_word)] -= 1
                        return True
            return False

        # 1) Space(s) before punctuation FIRST
        for m in PUNCT_BEFORE_SPACE_RE.finditer(line_text):
            if disabled_rules and "fm-space" in disabled_rules:
                break
            ws_s, ws_e = m.start(2), m.end(2)
            spaces = m.group(2)
            punct = m.group(3)
            full_s, full_e = m.start(0), m.end(0)
            full_phrase = m.group(0)

            if any(ws_s <= b <= ws_e for b in synthetic_boundaries):
                handled_ws_spans.append((ws_s, ws_e))
                continue

            if _existing_covers_ws(ws_s, ws_e, spaces, full_phrase):
                handled_ws_spans.append((ws_s, ws_e))
                continue

            # In document scans, anchor the edit on punctuation only. Including
            # the adjacent token would suppress the subsequent grammar pass.
            s_span = ws_s if st_para is not None else full_s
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
            cand = SpellIssue(
                index=idx,
                original_word=raw_phrase,
                suggestions=[fixed],
                selected_replacement=fixed,
                category="문장부호 앞 공백",
                rule_id="fm-space",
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
                student_hint=loc_label,
                source_detector="로컬 연속공백/부호 검사",
            )
            if st_para is not None:
                resolved = resolve_issue_on_stitched_paragraph(cand, st_para)
                if resolved is not None:
                    extras.append(resolved)
            else:
                extras.append(cand)

        # 2) EVERY remaining continuous space (2+ spaces/tabs or full-width \u3000)
        for m in CONTINUOUS_SPACE_ONLY_RE.finditer(line_text):
            if disabled_rules and "fm-space2" in disabled_rules:
                break
            ws_s, ws_e = m.start(), m.end()
            spaces = m.group(0)

            if any(ws_s <= b <= ws_e for b in synthetic_boundaries):
                handled_ws_spans.append((ws_s, ws_e))
                continue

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

            if st_para is not None:
                ls, re_end = ws_s, ws_e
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
            cand = SpellIssue(
                index=idx,
                original_word=raw_phrase,
                suggestions=[fixed],
                selected_replacement=fixed,
                category=space_desc,
                rule_id="fm-space2",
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
                student_hint=loc_label,
                source_detector="로컬 연속공백/부호 검사",
            )
            if st_para is not None:
                resolved = resolve_issue_on_stitched_paragraph(cand, st_para)
                if resolved is not None:
                    extras.append(resolved)
            else:
                extras.append(cand)

    return extras
