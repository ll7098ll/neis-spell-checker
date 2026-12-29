"""NEIS 종합일람표 Non-Inspection Area Filter (Club Names, School Sports Clubs, Volunteer Activities & System Tags).

100% local, zero user-dictionary dependency:
- Excludes volunteer activity tables, columns, and performance lines completely (per NEIS guidelines).
- Excludes club names & school sports club names in dedicated columns, standalone header lines,
  and inline bracketed prefixes while PRESERVING exact character offsets (`orig_offset`) of the
  teacher-authored narrative that follows!
- Dynamically extracts each student/cell's own club/sports-club names so they are automatically
  protected if referenced inside that student's narrative without requiring any user dictionary.
"""

from __future__ import annotations

import re

# Volunteer table/column indicators (excluded completely by default)
VOLUNTEER_HEADER_KEYWORDS: tuple[str, ...] = (
    "봉사활동",
    "봉사활동실적",
    "봉사활동특기사항",
    "장소또는주관기관명",
    "주관기관명",
    "누계시간",
)

VOLUNTEER_EXACT_HEADERS: set[str] = {
    "봉사",
    "봉사활동",
    "봉사활동실적",
    "봉사활동특기사항",
    "장소",
    "주관기관명",
    "장소또는주관기관명",
    "누계시간",
    "누계",
}

# Dedicated club / sports-club name column headers (values are names, NOT narrative!)
CLUB_NAME_COLUMN_KEYWORDS: tuple[str, ...] = (
    "동아리명",
    "부서명",
    "클럽명",
    "스포츠클럽명",
    "학교스포츠클럽",
    "방과후학교스포츠클럽",
    "동아리(부서)명",
    "단체명",
)

# Standalone NEIS class / print footer lines
NEIS_CLASS_HEADER_RE = re.compile(r"^\s*\d+\s*학년\s+\d+\s*반\s*$")
NEIS_PRINT_FOOTER_RE = re.compile(r"\d{4}\.\d{2}\.\d{2}\s+\d{2}:\d{2}/")

# Standalone NEIS area tag line (ONLY when nothing else follows on the line!)
NEIS_AREA_TAG_ONLY_RE = re.compile(
    r"^\s*[\(\[]\s*(?:자율(?:·자치)?|동아리|진로(?:탐색)?|봉사)\s*활동\s*[\)\]]\s*$"
)

# Leading inline area tag prefix (strips ONLY the tag, keeps teacher narrative!)
NEIS_AREA_TAG_PREFIX_RE = re.compile(
    r"^\s*[\(\[]\s*(?:자율(?:·자치)?|동아리|진로(?:탐색)?)\s*활동\s*[\)\]]\s*"
)

# Volunteer line patterns (entire line is volunteer record -> skip completely!)
NEIS_VOLUNTEER_LINE_RE = re.compile(
    r"^\s*(?:"
    r"[\(\[]\s*봉사\s*활동\s*[\)\]].*"
    r"|(?:20\d{2}[.\-/]\d{1,2}[.\-/]\d{1,2}\.?\s+.*(?:\d+(?:\.\d+)?\s*시간|교내|학교|봉사))"
    r"|.*\b봉사활동실적\b.*"
    r"|.*\(\s*\d+(?:\.\d+)?\s*시간\s*\)\s*$"
    r")\s*$"
)

# Standalone school sports club / club header / hours-only summary lines
NEIS_SPORTS_CLUB_SUMMARY_LINE_RE = re.compile(
    r"^\s*(?:"
    r"(?:방과후)?학교\s*스포츠\s*클럽\s*\([^)\n]{1,60}\)\s*(?:\(\s*\d+(?:\.\d+)?\s*시간\s*\))?"
    r"|\([^()\n]{1,45}\s*(?:\([^)]+\))?\s*:\s*[^)\n]*(?:스포츠클럽|동아리|방과후|청소년단체|자율동아리)[^)\n]*\)\s*(?:\(\s*\d+(?:\.\d+)?\s*시간\s*\))?"
    r"|\[\s*[^\]\n]{1,45}\s*:\s*[^\]\n]*(?:스포츠클럽|동아리|방과후|청소년단체)[^\]\n]*\]\s*(?:\(\s*\d+(?:\.\d+)?\s*시간\s*\))?"
    r"|(?:\(\s*\d+(?:\.\d+)?\s*시간\s*\)|총\s*\d+(?:\.\d+)?\s*시간)"
    r")\s*$"
)

# Standalone bracketed club/sports-club title line with NO narrative after it
# e.g. "(보드게임부)", "(K-POP댄스부)", "(티볼부(3-2))", "(축구부)(17시간)", "[배드민턴부]"
_CLUB_TITLE_CORE = (
    r"(?:[가-힣A-Za-z0-9·&\-\s/+]{1,28}"
    r"(?:부|반|클럽|동아리|팀|단|회|스카우트|아람단|우주소년단|걸스카우트|보이스카우트|RCY))"
)
NEIS_STANDALONE_CLUB_LINE_RE = re.compile(
    rf"^\s*[\(\[]\s*(?:(?:자율동아리|정규동아리|청소년단체|학교스포츠클럽|스포츠클럽)\s*[:：]\s*)?"
    rf"(?P<name>{_CLUB_TITLE_CORE})\s*(?:\([^)\n]{{1,16}}\))?\s*[\)\]]\s*"
    rf"(?:\(\s*\d+(?:\.\d+)?\s*시간\s*\))?\s*$"
)

# Leading inline club/sports-club prefix followed by teacher narrative!
# Examples:
#   "(건강걷기부(1-1) : 방과후학교스포츠클럽) 매주 걷기 활동에..."
#   "(축구부 : 학교스포츠클럽) 경기 규칙을..."
#   "(보드게임부) 친구들과 전략을..."
#   "(K-POP댄스부)(17시간) 음악에 맞춰..."
#   "(자율동아리: 과학탐구반) 실험을 통해..."
#   "[배드민턴부] 셔틀콕을 주고받으며..."
NEIS_CLUB_COLON_PREFIX_RE = re.compile(
    r"^\s*[\(\[]\s*(?P<name>[^()\[\]\n:：]{1,36}?)\s*(?:\([^)\n]{1,16}\))?\s*[:：]\s*"
    r"[^)\]\n]*(?:스포츠클럽|동아리|방과후|자율|진로|청소년단체|학교스포츠)[^)\]\n]*[\)\]]\s*"
    r"(?:\(\s*\d+(?:\.\d+)?\s*시간\s*\))?\s*"
)

NEIS_CLUB_SIMPLE_PREFIX_RE = re.compile(
    rf"^\s*[\(\[]\s*(?:(?:자율동아리|정규동아리|청소년단체|학교스포츠클럽|스포츠클럽)\s*[:：]\s*)?"
    rf"(?P<name>{_CLUB_TITLE_CORE})\s*(?:\([^)\n]{{1,16}}\))?\s*[\)\]]\s*"
    rf"(?:\(\s*\d+(?:\.\d+)?\s*시간\s*\))?\s*"
)

# Inline colon-style club label appearing mid-paragraph (preserved for compatibility)
NEIS_CLUB_INLINE_RE = re.compile(
    r"\([^()\n]{1,38}(?:부|반|팀|클럽|동아리)\s*(?:\([^)]+\))?\s*:\s*[^)]*(?:스포츠클럽|동아리|방과후|학교스포츠)[^)]*\)"
)

# Standalone trailing hours tag right after a stripped header: "(17시간) "
NEIS_LEADING_HOURS_PREFIX_RE = re.compile(r"^\s*\(\s*\d+(?:\.\d+)?\s*시간\s*\)\s*")


def is_volunteer_header(compact_header: str) -> bool:
    """Return True if a compact (whitespace-removed) table header belongs to volunteer activities."""
    if not compact_header:
        return False
    if compact_header in VOLUNTEER_EXACT_HEADERS:
        return True
    return any(kw in compact_header for kw in VOLUNTEER_HEADER_KEYWORDS)


def is_club_name_column_header(compact_header: str) -> bool:
    """Return True if a compact header is a dedicated club / sports-club name column."""
    if not compact_header:
        return False
    if any(k in compact_header for k in ("특기사항", "세부능력", "활동내용")):
        return False
    return any(kw in compact_header for kw in CLUB_NAME_COLUMN_KEYWORDS)


def is_volunteer_table_headers(compact_headers: list[str]) -> bool:
    """Return True ONLY if an entire table is a dedicated NEIS volunteer performance table
    (e.g. 일자 / 장소 또는 주관기관명 / 활동내용 / 시간 / 누계시간) with NO other narrative domains.
    """
    joined = " ".join(compact_headers)
    has_vol = any(k in joined for k in ("봉사활동실적", "장소또는주관기관명", "누계시간"))
    if not has_vol:
        return False
    has_other_domains = any(
        k in joined
        for k in (
            "교과학습", "세부능력", "행동특성", "종합의견",
            "자율활동", "자율·자치", "동아리", "진로활동",
            "평가", "독서", "과목", "교과",
        )
    )
    return not has_other_domains


def is_neis_system_line(
    line: str,
    *,
    exclude_volunteer: bool = True,
    exclude_club_names: bool = True,
) -> bool:
    """Return True if an entire line is a NEIS system header, volunteer line, or standalone club/sports-club label.

    IMPORTANT: Does NOT discard lines that begin with `(자율활동)` / `(동아리활동)` / `(보드게임부)` followed by
    teacher-authored narrative! Use `strip_neis_line_with_offset()` to strip only the prefix and keep the text.
    """
    s = (line or "").strip()
    if not s:
        return True
    if NEIS_CLASS_HEADER_RE.match(s):
        return True
    if NEIS_PRINT_FOOTER_RE.search(s):
        return True
    if NEIS_AREA_TAG_ONLY_RE.match(s):
        return True
    if exclude_volunteer and NEIS_VOLUNTEER_LINE_RE.match(s):
        return True
    if exclude_club_names:
        if NEIS_SPORTS_CLUB_SUMMARY_LINE_RE.match(s):
            return True
        if NEIS_STANDALONE_CLUB_LINE_RE.match(s):
            return True
        if ("방과후학교스포츠클럽" in s or "학교스포츠클럽" in s) and s.startswith("(") and s.endswith(")"):
            return True
    return False


def _clean_extracted_club_name(raw_name: str) -> str:
    s = re.sub(r"\([^)]*\)", "", raw_name or "").strip()
    s = re.sub(r"^(?:자율동아리|정규동아리|청소년단체|학교스포츠클럽|스포츠클럽)\s*[:：]\s*", "", s).strip()
    return s


def strip_neis_line_with_offset(
    raw_line: str,
    *,
    exclude_volunteer: bool = True,
    exclude_club_names: bool = True,
) -> tuple[str, int, list[str]]:
    """Strip NEIS leading system/club/sports-club prefixes from a single paragraph line while preserving exact offset.

    Returns `(cleaned_text, orig_offset_in_raw_line, extracted_club_names)`.
    Returns `("", 0, extracted_club_names)` if the entire line should be skipped.
    """
    if not raw_line or not raw_line.strip():
        return "", 0, []

    extracted_clubs: list[str] = []

    # Check if whole line is a system/volunteer/standalone-club line first (but extract club name if present!)
    m_standalone = NEIS_STANDALONE_CLUB_LINE_RE.match(raw_line)
    if m_standalone:
        cn = _clean_extracted_club_name(m_standalone.group("name"))
        if cn:
            extracted_clubs.append(cn)
        if exclude_club_names:
            return "", 0, extracted_clubs

    if is_neis_system_line(
        raw_line,
        exclude_volunteer=exclude_volunteer,
        exclude_club_names=exclude_club_names,
    ):
        m_colon = NEIS_CLUB_COLON_PREFIX_RE.match(raw_line)
        if m_colon:
            cn = _clean_extracted_club_name(m_colon.group("name"))
            if cn:
                extracted_clubs.append(cn)
        return "", 0, extracted_clubs

    # Strip leading prefixes iteratively while tracking exact cursor offset in `raw_line`
    cursor = 0
    n = len(raw_line)
    while cursor < n and raw_line[cursor].isspace():
        cursor += 1

    for _ in range(4):
        rem = raw_line[cursor:]
        if not rem:
            break

        # 1) Leading area tag like "(자율·자치활동) " or "(동아리활동) "
        m_area = NEIS_AREA_TAG_PREFIX_RE.match(rem)
        if m_area:
            cursor += m_area.end()
            continue

        # 2) Leading colon-style club/sports-club header: "(건강걷기부(1-1) : 방과후학교스포츠클럽) "
        if exclude_club_names:
            m_col = NEIS_CLUB_COLON_PREFIX_RE.match(rem)
            if m_col:
                cn = _clean_extracted_club_name(m_col.group("name"))
                if cn and cn not in extracted_clubs:
                    extracted_clubs.append(cn)
                cursor += m_col.end()
                continue

            # 3) Leading simple club header: "(보드게임부) ", "(K-POP댄스부)(17시간) ", "[배드민턴부] "
            m_sim = NEIS_CLUB_SIMPLE_PREFIX_RE.match(rem)
            if m_sim:
                cn = _clean_extracted_club_name(m_sim.group("name"))
                # Guard: do NOT strip an officer role like "(학급회장)" or "(학생자치회)" if someone put it in parens
                if cn and not any(k in cn for k in ("학생자치회", "어린이회", "학생회", "대의원회")):
                    if cn not in extracted_clubs:
                        extracted_clubs.append(cn)
                    cursor += m_sim.end()
                    continue

        # 4) Leading hours tag "(17시간) "
        m_hr = NEIS_LEADING_HOURS_PREFIX_RE.match(rem)
        if m_hr:
            cursor += m_hr.end()
            continue

        break

    cleaned = raw_line[cursor:].strip()
    if not cleaned:
        return "", 0, extracted_clubs

    # Check again if remaining text is a system/volunteer line
    if is_neis_system_line(
        cleaned,
        exclude_volunteer=exclude_volunteer,
        exclude_club_names=exclude_club_names,
    ):
        return "", 0, extracted_clubs

    # Handle rare inline colon-style club tag in the middle
    if exclude_club_names and NEIS_CLUB_INLINE_RE.search(cleaned):
        cleaned = NEIS_CLUB_INLINE_RE.sub("", cleaned).strip()
        if not cleaned or is_neis_system_line(
            cleaned,
            exclude_volunteer=exclude_volunteer,
            exclude_club_names=exclude_club_names,
        ):
            return "", 0, extracted_clubs
        re_off = raw_line.find(cleaned, cursor)
        if re_off >= 0:
            cursor = re_off

    return cleaned, cursor, extracted_clubs


def strip_neis_system_lines(
    text: str,
    *,
    exclude_volunteer: bool = True,
    exclude_club_names: bool = True,
) -> str:
    """Keep only teacher-authored narrative lines, stripping NEIS club/sports-club/volunteer headers."""
    kept: list[str] = []
    for raw_line in (text or "").splitlines():
        cleaned, _, _ = strip_neis_line_with_offset(
            raw_line,
            exclude_volunteer=exclude_volunteer,
            exclude_club_names=exclude_club_names,
        )
        if cleaned:
            kept.append(cleaned)
    return "\n".join(kept)
