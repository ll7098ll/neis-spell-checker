"""Official NEIS School-Record Officer (임원기록) Protector & Period/Format Verifier (100% Local, Zero Dictionary).

Two complementary responsibilities:
1. Protect officer titles + parenthesized period blocks (e.g. `1학기 학급회장(2025.03.01.-2025.08.18.)`)
   from false-positive Hancom F8 spell/punctuation/spacing errors (`find_officer_protected_spans`).
2. Verify all 6 official NEIS officer-record rules without any user dictionary:
   (1) 소속 구분 명시 여부 (전교 / 학년 / 학급 / 학생자치회 / 어린이회 등)
   (2) 재임 기간 괄호 병기 누락 여부 (비임원 문맥 '선거/투표/도와' 자동 제외)
   (3) 날짜·마침표·0패딩·4자리 연도·괄호·연결기호(- / ~) 형식 검증
   (4) 실제 달력 유효성(윤년 포함), 시작일 < 종료일 역전, 1/2학기 월 범위 정합성, 학년도 오기 검증
   (5) 같은 문서 내 동일 학기/연간 임원 간 기간·연결기호 교차 대조 (이상치 자동 포착)
   (6) 직위·기간 단독 기재(구체적 역할/활동 서술 부족) 안내
   Plus builds a class-wide `OfficerRecord` summary table for instant teacher review!
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date

from saenggibu_checker.models import (
    CellRecord,
    LocalRuleIssue,
    OfficerRecord,
    RuleSeverity,
    StitchedParagraph,
)

# Semester prefix (optional): "1학기", "2학기", "제1학기"
_SEMESTER_PREFIX = r"(?:(?:제\s*)?(?P<sem>[12])\s*학기\s*)?"

# Affiliation / scope prefix (expected by NEIS guidelines): 전교, 학년, 학급, 학생자치회, 학생회, 어린이회, 학급자치회, 대의원회
_SCOPE_WORDS = (
    r"(?:전교\s*학생\s*자치회|전교\s*학생회|전교\s*어린이회|전교\s*임원|전교"
    r"|학급\s*자치회|학급\s*어린이회|학급\s*임원|학급"
    r"|학년\s*자치회|학년\s*대표|학년"
    r"|학생\s*자치회|학생회|어린이회|대의원회)"
)

# Officer position titles
_TITLE_WORDS = r"(?:부회장|회장|부반장|반장|대의원|임원|총무|서기)"

# Flexible date pattern inside or adjacent to officer mention: catches valid AND malformed forms!
_DATE_PART = r"(?P<y1>\d{2,4})\s*(?P<dsep1>[.\-/])\s*(?P<m1>\d{1,2})\s*(?P<dsep2>[.\-/])\s*(?P<d1>\d{1,2})(?P<dot1>\.?)"
_DATE_PART2 = r"(?P<y2>\d{2,4})\s*(?P<dsep3>[.\-/])\s*(?P<m2>\d{1,2})\s*(?P<dsep4>[.\-/])\s*(?P<d2>\d{1,2})(?P<dot2>\.?)"
_PERIOD_CORE = rf"{_DATE_PART}\s*(?P<rsep>[\-~–—])\s*{_DATE_PART2}"

# Full officer mention matcher: optional semester + optional scope + title + optional period (with or without parens)
OFFICER_MENTION_RE = re.compile(
    rf"(?<![가-힣])"
    rf"{_SEMESTER_PREFIX}"
    rf"(?P<scope>{_SCOPE_WORDS})?\s*"
    rf"(?P<title>{_TITLE_WORDS})"
    rf"(?:\s*(?P<open_p>[\(\[]?)\s*(?P<period>{_PERIOD_CORE})\s*(?P<close_p>[\)\]]?))?"
)

# Standalone parenthesized date range (for F8 protection even if separated from title)
PARENTHESIZED_DATE_RANGE_RE = re.compile(
    rf"[\(\[]\s*{_DATE_PART}\s*[\-~–—]\s*{_DATE_PART2}\s*[\)\]]"
)

# Non-officer contexts when NO period is attached (prevents false positives like '회장 선거에 참여함')
_NON_OFFICER_AFTER_RE = re.compile(
    r"^\s*(?:선거|후보|투표|선출\s*과정|선출\s*대회|추천|추대|을\s*도와|를\s*도와|과\s*함께|와\s*함께|과\s*협력|와\s*협력|의\s*의견|의\s*안내|의\s*지시|들[과와을를이의은는]?)"
)
_NON_OFFICER_BEFORE_RE = re.compile(
    r"(?:동아리|모둠|조|팀|부서|클럽|학부모|운영위원회|위원회|어머니|아버지)\s*$"
)

# Active role-holding cue immediately after officer title (required when NO period is attached)
_ACTIVE_HOLDER_AFTER_RE = re.compile(
    r"^\s*(?:으로(?:서|써)?|로(?:서|써)?|을\s*(?:맡|역임|수행|지내)|를\s*(?:맡|역임|수행|지내)|에\s*(?:선출|임명|당선)|이\s*(?:되|되어|됨)|가\s*(?:되|되어|됨)|임\.|임$|활동)"
)

# Strict NEIS standard date token: YYYY.MM.DD.
_STRICT_DATE_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}\.$")


def find_officer_protected_spans(text: str) -> list[tuple[int, int]]:
    """Return `[(start, end), ...]` spans for officer titles & parenthesized period blocks
    so Hancom F8 spell/punctuation/spacing false positives inside them are automatically ignored.
    """
    if not text:
        return []
    spans: list[tuple[int, int]] = []

    for m in OFFICER_MENTION_RE.finditer(text):
        has_scope = bool(m.group("scope"))
        has_period = bool(m.group("period"))
        has_sem = bool(m.group("sem"))
        if not (has_scope or has_period or has_sem):
            continue
        s, e = m.start(), m.end()
        # Extend through immediate postposition (e.g. '으로서', '으로', '을', '이')
        tail = text[e: e + 5]
        m_tail = re.match(r"^(?:으로서|으로써|로서|로써|으로|로|을|를|은|는|이|가|의|임)", tail)
        if m_tail:
            e += m_tail.end()
        spans.append((s, e))

    for m in PARENTHESIZED_DATE_RANGE_RE.finditer(text):
        spans.append((m.start(), m.end()))

    if not spans:
        return []
    spans.sort()
    merged: list[tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def is_officer_protected_token(
    original_word: str,
    para_text: str,
    char_start: int = -1,
    char_end: int = -1,
) -> tuple[bool, str]:
    """Return `(True, reason)` if a Hancom F8 hit sits on an officer title or date-period block."""
    orig = (original_word or "").strip()
    if not orig:
        return False, ""

    # Quick check on date-range fragment alone
    if PARENTHESIZED_DATE_RANGE_RE.search(orig):
        return True, "임원기록·기간 표기 자동 제외 (전용 규칙에서 별도 검증)"

    if para_text:
        spans = find_officer_protected_spans(para_text)
        if spans:
            if char_start >= 0 and char_end > char_start:
                for s, e in spans:
                    # Protected ONLY if the flagged hit is contained within (or largely inside) the officer span
                    if s <= char_start and char_end <= e:
                        return True, "임원기록·기간 표기 자동 제외 (전용 규칙에서 별도 검증)"
            else:
                idx = para_text.find(orig)
                if idx >= 0:
                    for s, e in spans:
                        if s <= idx and idx + len(orig) <= e:
                            return True, "임원기록·기간 표기 자동 제외 (전용 규칙에서 별도 검증)"
    return False, ""


def _parse_int_safe(val: str) -> int:
    try:
        return int(val)
    except Exception:
        return -1


def _infer_dominant_school_year(records: list[CellRecord]) -> int | None:
    """Infer the dominant 4-digit school year (e.g. 2025 or 2026) from dates across the document."""
    years: Counter[int] = Counter()
    year_re = re.compile(r"\b(20\d{2})\s*[.\-/년]")
    for rec in records:
        for m in year_re.finditer(rec.text or ""):
            y = int(m.group(1))
            if 2015 <= y <= 2035:
                years[y] += 1
    if not years:
        return None
    # Note: academic year 2025 spans 2025.03~2026.02, so the start year is typically the smaller of the top 2
    return years.most_common(1)[0][0]


def _resolve_text_coords(
    rec: CellRecord,
    stitched_by_rec: dict[int, list[StitchedParagraph]],
    matched_text: str,
    approx_pos: int,
) -> tuple[str, int, str, int, int, int, list[dict]]:
    """Resolve `(section_name, para_uid, orig_para_text, orig_dup_rank, char_start, char_end, segment_targets)`."""
    st_list = stitched_by_rec.get(id(rec), [])
    for sp in st_list:
        idx = sp.virtual_text.find(matched_text)
        if idx >= 0 and sp.segments:
            end = idx + len(matched_text)
            seg_targets: list[dict] = []
            for seg in sp.segments:
                ov_s = max(idx, seg.virtual_start)
                ov_e = min(end, seg.virtual_end)
                if ov_s < ov_e:
                    o_s = seg.orig_offset + (ov_s - seg.virtual_start)
                    o_e = seg.orig_offset + (ov_e - seg.virtual_start)
                    seg_targets.append({
                        "section_name": seg.section_name,
                        "para_uid": seg.para_uid,
                        "orig_para_text": seg.orig_para_text,
                        "orig_dup_rank": seg.orig_dup_rank,
                        "char_start": o_s,
                        "char_end": o_e,
                        "fragment_text": sp.virtual_text[ov_s:ov_e],
                    })
            if seg_targets:
                t0 = seg_targets[0]
                return (
                    t0["section_name"],
                    t0["para_uid"],
                    t0["orig_para_text"],
                    t0["orig_dup_rank"],
                    t0["char_start"],
                    t0["char_end"],
                    seg_targets if len(seg_targets) > 1 else [],
                )
    # Fallback to direct CellRecord paragraphs
    for p_txt, p_uid in zip(rec.paragraphs, rec.para_uids):
        idx = p_txt.find(matched_text)
        if idx >= 0:
            return rec.section_name, p_uid, p_txt, 0, idx, idx + len(matched_text), []
    return rec.section_name, (rec.para_uids[0] if rec.para_uids else -1), "", 0, -1, -1, []


def _is_club_only_column(rec: CellRecord) -> bool:
    """Return True ONLY for pure club/sports-club columns (NOT merged '자율·자치/동아리' columns!)."""
    role = re.sub(r"\s+", "", rec.column_role or "")
    if any(k in role for k in ("자율", "창의적", "창체")):
        return False
    return "동아리" in role or "스포츠클럽" in role


def _classify_semester(sem_group: str | None, start_d: date | None, end_d: date | None) -> str:
    if sem_group == "1":
        return "1학기"
    if sem_group == "2":
        return "2학기"
    if start_d and end_d:
        days = (end_d - start_d).days
        if days >= 240:
            return "연간"
        if 2 <= start_d.month <= 5 and 6 <= end_d.month <= 9:
            return "1학기"
        if 7 <= start_d.month <= 10 and (end_d.month in (12, 1, 2)):
            return "2학기"
    return "미상"


def analyze_officer_records(
    logical_records: list[CellRecord],
    stitched_paragraphs: list[StitchedParagraph] | None = None,
    *,
    preferred_sep: str = "auto",
) -> tuple[list[OfficerRecord], list[LocalRuleIssue]]:
    """Extract and validate all student officer records across the document (zero user dictionary!).

    Returns `(officer_records_for_summary_table, officer_rule_issues)`.
    """
    officer_records: list[OfficerRecord] = []
    issues: list[LocalRuleIssue] = []

    stitched_by_rec: dict[int, list[StitchedParagraph]] = {}
    for sp in (stitched_paragraphs or []):
        stitched_by_rec.setdefault(id(sp.primary_record), []).append(sp)

    dom_year = _infer_dominant_school_year(logical_records)

    # Track parsed entries for class-wide cross-consistency checks
    parsed_entries: list[dict] = []

    for rec in logical_records:
        if rec.is_system_cell:
            continue
        # Skip pure 동아리활동 cells for '동아리 회장/부회장' unless explicit 학급/전교/학생자치회 scope is present
        is_club_col = _is_club_only_column(rec)
        text = rec.text or ""
        if not text:
            continue

        for m in OFFICER_MENTION_RE.finditer(text):
            sem_g = m.group("sem")
            scope = (m.group("scope") or "").strip()
            title = (m.group("title") or "").strip()
            period_raw = (m.group("period") or "").strip()
            open_p = m.group("open_p") or ""
            close_p = m.group("close_p") or ""

            s_pos, e_pos = m.start(), m.end()
            before_ctx = text[max(0, s_pos - 16): s_pos]
            after_ctx = text[e_pos: min(len(text), e_pos + 24)]

            # Filter out non-officer mentions (e.g. '동아리 회장', '회장 선거', '회장을 도와')
            if _NON_OFFICER_BEFORE_RE.search(before_ctx):
                continue
            if is_club_col and not any(k in scope for k in ("전교", "학급", "학년", "학생자치회", "학생회", "어린이회")):
                continue

            nonstd_paren_period = ""
            if not period_raw:
                # Detect non-standard Korean/partial period inside parens (e.g. '(2025년 3월 1일 ~ 8월 18일)')
                m_nonstd = re.match(r"^\s*\(([^)\n]{4,36})\)", after_ctx)
                if m_nonstd and re.search(r"\d{1,2}\s*월|\d{2,4}\s*년|~|현재", m_nonstd.group(1)):
                    nonstd_paren_period = m_nonstd.group(1).strip()
                    e_pos += m_nonstd.end()
                    after_ctx = text[e_pos: min(len(text), e_pos + 24)]
                else:
                    if _NON_OFFICER_AFTER_RE.search(after_ctx):
                        continue
                    if not _ACTIVE_HOLDER_AFTER_RE.search(after_ctx):
                        continue
                    # Require at least scope or semester when no period, unless title is '학급회장' etc. (caught in scope)
                    if not scope and not sem_g and title in ("임원", "총무", "서기"):
                        continue

            role_parts = []
            if sem_g:
                role_parts.append(f"{sem_g}학기")
            if scope:
                role_parts.append(scope)
            if title and (not scope or not scope.endswith(title)):
                role_parts.append(title)
            role_label = " ".join(role_parts).strip()

            full_matched = text[s_pos:e_pos].strip()
            ctx_s = max(0, s_pos - 14)
            ctx_e = min(len(text), e_pos + 26)
            context_snip = text[ctx_s:ctx_e].replace("\n", " ").strip()

            entry_notes: list[str] = []
            entry_severities: list[RuleSeverity] = []
            start_d: date | None = None
            end_d: date | None = None
            norm_sep = ""

            # Check 1: Affiliation / scope missing (e.g. "1학기 회장(...)" without 전교/학년/학급)
            if not scope:
                entry_notes.append(
                    f"임원 소속 구분('전교'·'학년'·'학급' 등)이 누락되었습니다. 예: '{sem_g + '학기 ' if sem_g else ''}학급 {title}'"
                )
                entry_severities.append(RuleSeverity.HIGH)

            # Check 2: Period missing completely OR non-standard Korean format
            if not period_raw and nonstd_paren_period:
                period_raw = nonstd_paren_period
                entry_notes.append(
                    f"기간 표기 형식 확인 필요 ('{nonstd_paren_period}' — 한글/비표준 형식). 권장 표기: (2026.03.01.-2026.08.18.)"
                )
                entry_severities.append(RuleSeverity.HIGH)
            elif not period_raw:
                entry_notes.append(
                    "임원 직위 뒤에 재임 기간 괄호 표기가 누락되었습니다. 예: (2026.03.01.-2026.08.18.)"
                )
                entry_severities.append(RuleSeverity.HIGH)
            else:
                y1_s, dsep1, m1_s, dsep2, d1_s, dot1 = (
                    m.group("y1"), m.group("dsep1"), m.group("m1"), m.group("dsep2"), m.group("d1"), m.group("dot1")
                )
                rsep = m.group("rsep")
                y2_s, dsep3, m2_s, dsep4, d2_s, dot2 = (
                    m.group("y2"), m.group("dsep3"), m.group("m2"), m.group("dsep4"), m.group("d2"), m.group("dot2")
                )
                norm_sep = "-" if rsep in ("-", "–", "—") else "~"

                # Check 3A: Parentheses balance / presence
                if not open_p or not close_p:
                    entry_notes.append("임원 재임 기간은 괄호 '( )' 안에 병기해야 합니다.")
                    entry_severities.append(RuleSeverity.HIGH)

                # Check 3B: 4-digit year, 2-digit zero-padded month/day, dot separators, trailing dot
                fmt_problems: list[str] = []
                if len(y1_s) != 4 or len(y2_s) != 4:
                    fmt_problems.append("연도는 4자리(예: 2026)")
                if dsep1 != "." or dsep2 != "." or dsep3 != "." or dsep4 != ".":
                    fmt_problems.append("날짜 구분자는 마침표('.')")
                if len(m1_s) != 2 or len(d1_s) != 2 or len(m2_s) != 2 or len(d2_s) != 2:
                    fmt_problems.append("월·일은 두 자리 0패딩(예: 03.01.)")
                if dot1 != "." or dot2 != ".":
                    fmt_problems.append("일(日) 뒤 마침표('.') 누락")

                y1_i = _parse_int_safe(y1_s)
                m1_i = _parse_int_safe(m1_s)
                d1_i = _parse_int_safe(d1_s)
                y2_i = _parse_int_safe(y2_s)
                m2_i = _parse_int_safe(m2_s)
                d2_i = _parse_int_safe(d2_s)
                if len(y1_s) == 2 and y1_i >= 0:
                    y1_i += 2000
                if len(y2_s) == 2 and y2_i >= 0:
                    y2_i += 2000

                # Check 4A: Calendar validity (real date including leap years)
                try:
                    start_d = date(y1_i, m1_i, d1_i)
                except ValueError:
                    entry_notes.append(f"시작일({y1_s}.{m1_s}.{d1_s})이 실제 달력에 존재하지 않는 날짜입니다.")
                    entry_severities.append(RuleSeverity.HIGH)
                try:
                    end_d = date(y2_i, m2_i, d2_i)
                except ValueError:
                    entry_notes.append(f"종료일({y2_s}.{m2_s}.{d2_s})이 실제 달력에 존재하지 않는 날짜입니다.")
                    entry_severities.append(RuleSeverity.HIGH)

                if fmt_problems:
                    suggest_sep = "-" if preferred_sep != "~" else "~"
                    if start_d and end_d:
                        example = f"({start_d.strftime('%Y.%m.%d.')}{suggest_sep}{end_d.strftime('%Y.%m.%d.')})"
                    else:
                        example = "(2026.03.01.-2026.08.18.)"
                    entry_notes.append(
                        f"기간 표기 형식 확인 필요 ({', '.join(fmt_problems)}). 권장 표기: {example}"
                    )
                    entry_severities.append(RuleSeverity.HIGH)

                if preferred_sep in ("-", "~") and norm_sep != preferred_sep:
                    entry_notes.append(
                        f"기간 연결 기호가 설정 기준('{preferred_sep}')과 다릅니다 (현재 '{rsep}')."
                    )
                    entry_severities.append(RuleSeverity.MEDIUM)

                # Check 4B: Chronological order & duration sanity
                if start_d and end_d:
                    if start_d >= end_d:
                        entry_notes.append(
                            f"시작일({start_d.strftime('%Y.%m.%d.')})이 종료일({end_d.strftime('%Y.%m.%d.')})보다 늦거나 같습니다."
                        )
                        entry_severities.append(RuleSeverity.HIGH)
                    elif (end_d - start_d).days > 370:
                        entry_notes.append(
                            f"재임 기간이 1년({(end_d - start_d).days}일)을 초과합니다. 연도 오기 여부를 확인하세요."
                        )
                        entry_severities.append(RuleSeverity.HIGH)

                    # Check 4C: Semester vs month consistency
                    if sem_g == "1":
                        if start_d.month >= 7 or end_d.month >= 10 or end_d.month in (1, 2):
                            entry_notes.append(
                                f"'1학기' 임원으로 표기되었으나 기간({period_raw})이 2학기/연간 기간과 겹칩니다."
                            )
                            entry_severities.append(RuleSeverity.HIGH)
                    elif sem_g == "2":
                        if start_d.month <= 5:
                            entry_notes.append(
                                f"'2학기' 임원으로 표기되었으나 시작일({start_d.strftime('%Y.%m.%d.')})이 1학기(3~5월)입니다."
                            )
                            entry_severities.append(RuleSeverity.HIGH)

                    # Check 4D: Academic year drift (copy-pasted last year's period)
                    if dom_year is not None and abs(start_d.year - dom_year) >= 2:
                        entry_notes.append(
                            f"임원 기간 연도({start_d.year})가 문서의 주 학년도({dom_year})와 크게 다릅니다. 오기/복붙 여부를 확인하세요."
                        )
                        entry_severities.append(RuleSeverity.HIGH)

            # Check 6: Role + period written ALONE without concrete activity narrative
            # Find the sentence containing this mention
            sent_start = max(text.rfind(".", 0, s_pos), text.rfind("\n", 0, s_pos)) + 1
            sent_end_dot = text.find(".", e_pos)
            sent_end_nl = text.find("\n", e_pos)
            cands_end = [x for x in (sent_end_dot, sent_end_nl) if x >= 0]
            sent_end = min(cands_end) if cands_end else len(text)
            sentence = text[sent_start:sent_end].strip()
            remainder = sentence.replace(full_matched, "", 1)
            remainder_hangul = re.sub(r"[^가-힣]", "", remainder)
            # Only warn if the ENTIRE cell has almost no description beyond the role+period!
            cell_remainder = re.sub(r"[^가-힣]", "", text.replace(full_matched, "", 1))
            if len(remainder_hangul) < 6 and len(cell_remainder) < 12:
                entry_notes.append(
                    "임원 직위·기간만 단독 기재된 것으로 보입니다. 실제 수행한 역할과 구체적 활동·행동 특성을 함께 서술하세요."
                )
                entry_severities.append(RuleSeverity.MEDIUM)

            sem_hint = _classify_semester(sem_g, start_d, end_d)
            off_rec = OfficerRecord(
                student_name=rec.student_name or "(학생 미상)",
                location=rec.location,
                role_text=role_label,
                period_text=period_raw if period_raw else "(기간 미기재)",
                semester_hint=sem_hint,
                start_date=start_d.isoformat() if start_d else "",
                end_date=end_d.isoformat() if end_d else "",
                separator=norm_sep,
                status="확인 필요" if entry_notes else "정상",
                notes=list(entry_notes),
                context=context_snip,
            )
            officer_records.append(off_rec)

            coords = _resolve_text_coords(rec, stitched_by_rec, full_matched, s_pos)
            parsed_entries.append({
                "off_rec": off_rec,
                "rec": rec,
                "matched_text": full_matched,
                "context": context_snip,
                "coords": coords,
                "notes": entry_notes,
                "severities": entry_severities,
            })

    # Check 5: Class-wide cross-consistency across all officer records in the same document!
    # 5A. Separator consistency ('-' vs '~')
    seps = Counter(e["off_rec"].separator for e in parsed_entries if e["off_rec"].separator)
    if preferred_sep == "auto" and len(seps) > 1:
        majority_sep = seps.most_common(1)[0][0]
        for ent in parsed_entries:
            o = ent["off_rec"]
            if o.separator and o.separator != majority_sep:
                note = (
                    f"같은 문서 내 임원 기간 연결기호가 혼용되었습니다 "
                    f"(다수 '{majority_sep}' vs 현재 '{o.separator}'). 하나로 통일하세요."
                )
                o.notes.append(note)
                o.status = "확인 필요"
                ent["notes"].append(note)
                ent["severities"].append(RuleSeverity.MEDIUM)

    # 5B. Period date consistency per semester group (1학기 / 2학기 / 연간)
    by_sem: dict[str, list[dict]] = {}
    for ent in parsed_entries:
        o = ent["off_rec"]
        if o.semester_hint in ("1학기", "2학기", "연간") and o.start_date and o.end_date:
            by_sem.setdefault(o.semester_hint, []).append(ent)

    for sem_label, group in by_sem.items():
        if len(group) < 2:
            continue
        pair_counts = Counter((e["off_rec"].start_date, e["off_rec"].end_date) for e in group)
        if len(pair_counts) <= 1:
            continue
        top_pair, top_cnt = pair_counts.most_common(1)[0]
        # Flag any entry differing from the majority (or flag all if 1:1 tie so teacher checks which date is official!)
        top_fmt = f"{top_pair[0].replace('-', '.')}.-{top_pair[1].replace('-', '.')}."
        for ent in group:
            o = ent["off_rec"]
            cur_pair = (o.start_date, o.end_date)
            if top_cnt >= 2 and cur_pair == top_pair:
                continue
            if top_cnt == 1:
                note = (
                    f"문서 내 '{sem_label}' 임원 재임 기간이 학생마다 다르게 표기되었습니다 "
                    f"(현재: {o.period_text}). 학사일정 기준 기간을 확인하세요."
                )
            else:
                note = (
                    f"같은 문서 내 다수 '{sem_label}' 임원 기간({top_fmt}, {top_cnt}명)과 "
                    f"날짜가 다릅니다(현재: {o.period_text}). 오기 여부를 확인하세요."
                )
            o.notes.append(note)
            o.status = "확인 필요"
            ent["notes"].append(note)
            ent["severities"].append(RuleSeverity.HIGH)

    # Emit one consolidated LocalRuleIssue per flagged officer entry (clean, zero clutter!)
    for ent in parsed_entries:
        if not ent["notes"]:
            continue
        sev = RuleSeverity.HIGH if RuleSeverity.HIGH in ent["severities"] else RuleSeverity.MEDIUM
        sn, uid, orig_p, dup_r, cs, ce, seg_targets = ent["coords"]
        issues.append(
            LocalRuleIssue(
                rule_type="임원기록 표기",
                location=ent["rec"].location,
                matched_text=ent["matched_text"],
                context=ent["context"],
                recommendation=" / ".join(dict.fromkeys(ent["notes"])),
                severity=sev,
                selected=(sev == RuleSeverity.HIGH),
                student_name=ent["rec"].student_name,
                section_name=sn,
                para_uid=uid,
                orig_para_text=orig_p,
                orig_dup_rank=dup_r,
                char_start=cs,
                char_end=ce,
                segment_targets=seg_targets,
            )
        )

    return officer_records, issues
