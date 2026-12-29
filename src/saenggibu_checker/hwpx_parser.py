"""Pure-local HWPX (OWPML) parser & 5-Rule Official NEIS School-Record Checker:
- Extracts table cells (with full rowSpan / colSpan propagation!) & body paragraphs without Hancom COM.
- Identifies NEIS system-generated areas to EXCLUDE from spell/spacing/forbidden checks:
    * 1x1 page metadata boxes ('1학년  1반', '종합일람표', school name, print timestamp, page numbers)
    * Table header rows & numeric attendance sub-columns ('결석일수', '지각', '조퇴', exact '결과', '질병', '미인정', '기타')
    * Volunteer activity performance column ('봉사활동 실적' — 장소/기관명 기재 허용 예외)
    * Club / sports club header lines & NEIS auto-formatted volunteer lines
  while NEVER skipping narrative columns such as '봉사활동 특기사항' or '평가결과'!
- Runs 5 official deterministic school-record rules (100% local, Non-AI, No-API):
    1. 명사형 어미 종결 검사 (~함., ~임., ~앎., ~만듦. 등 유니코드 종성 ㅁ/ㄻ + ~기. 판별)
    2. 한글 입력 원칙 · 영문 제한 검사 (허용 일반화 명사·단위 외 영문 포착)
    3. 특수문자 입력 지양 검사 (수학 기호 +×÷= 및 도형 기호 ○△□ 등 포착)
    4. [행동특성 및 종합의견] 부정적 행동특성 입력 시 누가기록 필수 확인 알림
    5. 생기부 전 항목 기재 금지어 검사 (교육관련기관·봉사활동 실적·일상 복합어 오탐 자동 예외)
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from lxml import etree

from saenggibu_checker.models import CellRecord, LocalRuleIssue
from saenggibu_checker.settings import (
    DEFAULT_ALLOWED_ENGLISH_NOUNS,
    DEFAULT_ALLOWED_UNITS,
    DEFAULT_NEGATIVE_BEHAVIOR_WORDS,
)
from saenggibu_checker.whitelist import normalize_hwp_token

NAME_HEADER_KEYWORDS = ("성명", "이름", "학생명", "학생성명", "학생이름", "항목성명")

KOREAN_NAME_RE = re.compile(r"^[가-힣]{2,4}$")
NON_NAME_WORDS = {
    "성명", "이름", "학년", "번호", "비고", "합계", "평균", "계", "소계", "항목", "항목성명",
    "남자", "여자", "전체", "국어", "수학", "영어", "사회", "과학", "도덕",
    "음악", "미술", "체육", "실과", "기술", "가정", "정보", "한문", "진로",
    "자율", "동아리", "봉사", "행동", "특성", "종합", "의견", "출결", "특기",
    "사항", "세부", "능력", "독서", "활동", "상황", "창의", "체험", "평가",
    "성취", "수준", "원점수", "과목", "학기", "일자", "구분", "내용", "결과",
    "해당", "없음", "미입력", "결석", "지각", "조퇴", "인정", "질병", "기타",
    "수업", "일수", "실적", "출결상황", "특기사항", "봉사활동", "자율활동",
}

# Narrative column keywords take STRICT PRIORITY over system keywords (e.g. '봉사활동 특기사항' is narrative!)
NARRATIVE_COLUMN_KEYWORDS = (
    "특기사항",
    "세부능력",
    "행동특성",
    "종합의견",
    "교과학습",
    "창의적체험",
    "자율활동",
    "자율·자치",
    "동아리활동",
    "진로활동",
    "독서활동",
)

# Substring-matched system columns (checked ONLY if header is not explicitly narrative)
SYSTEM_COLUMN_SUBSTR_KEYWORDS = (
    "봉사활동실적",
    "봉사활동",
    "번호",
    "성명",
    "이름",
    "항목성명",
    "수업일수",
    "결석일수",
    "출결상황",
    "원점수",
    "성취도",
    "석차등급",
    "단위수",
    "이수단위",
)

# Exact-matched system headers (prevents '평가결과'/'활동결과' from being skipped as attendance '결과'!)
SYSTEM_COLUMN_EXACT_HEADERS = {
    "봉사",
    "지각",
    "조퇴",
    "결과",
    "결석",
    "질병",
    "미인정",
    "기타",
    "인정",
    "출석인정",
    "일수",
    "시간",
    "일자",
    "날짜",
    "장소",
    "주관기관명",
    "장소또는주관기관명",
}

# NEIS system-generated line patterns inside narrative cells
NEIS_CLASS_HEADER_RE = re.compile(r"^\s*\d+\s*학년\s+\d+\s*반\s*$")
NEIS_VOLUNTEER_LINE_RE = re.compile(
    r"^(?:\((?:자율(?:·자치)?|동아리|진로|봉사)활동\)|.*\(\d+(?:\.\d+)?시간\)\s*$)"
)
NEIS_CLUB_HEADER_LINE_RE = re.compile(
    r"^\s*\([^()\n]{1,35}(?:부|반|팀|클럽)\s*(?:\([^)]+\))?\s*:\s*[^)]*(?:스포츠클럽|동아리|방과후|자율|진로|학교스포츠)[^)]*\)\s*$"
)
NEIS_CLUB_INLINE_RE = re.compile(
    r"\([^()\n]{1,35}(?:부|클럽)\s*(?:\([^)]+\))?\s*:\s*[^)]*(?:스포츠클럽|동아리|방과후)[^)]*\)"
)
NEIS_PRINT_FOOTER_RE = re.compile(r"\d{4}\.\d{2}\.\d{2}\s+\d{2}:\d{2}/")

SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
POLITE_OR_PLAIN_ENDING_RE = re.compile(
    r"(?:습니다|ㅂ니다|니다|었다|았다|였다|했다|한다|된다|있다|없다|이다|갔다|왔다|봤다|줬다|겠다|다|요|죠|네요|까요|나요)[.!?]$"
)

# Rule 2 (English limit): Latin tokens inside Korean narrative text
ENGLISH_TOKEN_RE = re.compile(r"(?<![A-Za-z])([A-Za-z][A-Za-z0-9]*(?:[-'][A-Za-z0-9]+)*)(?![A-Za-z])")

# Rule 3 (Special chars discouraged): math operators (+×÷=...) and geometric/decorative symbols (○△□...)
DISCOURAGED_SYMBOL_RE = re.compile(
    r"[+×÷=≠≤≥±√∞∴∵∠⊥∥○△□◇◎●▲■◆★☆♥♡※▶▷◀◁☞◈▣▦→←↑↓↔]+"
)

# Official exception: Ministry of Education & regional offices of education / affiliated institutions
EDU_INSTITUTION_ALLOW_RE = re.compile(
    r"(?:대한민국\s*)?(?:교육부|[가-힣]{0,5}교육청|[가-힣]{0,5}교육지원청"
    r"|[가-힣]{0,6}과학교육원|[가-힣]{0,6}교육연수원|[가-힣]{0,6}교육과학연구원"
    r"|[가-힣]{0,6}교육정보원|[가-힣]{0,6}유아교육진흥원|[가-힣]{0,6}학생교육원"
    r"|[가-힣]{0,6}학생교육문화원|[가-힣]{0,6}학생수련원|[가-힣]{0,6}교육연구원)"
)

# Everyday legal school-record compound words that must NOT false-positive on short forbidden keywords
FORBIDDEN_FALSE_POSITIVE_COMPOUNDS: dict[str, tuple[str, ...]] = {
    "의사": ("의사소통", "의사 소통", "의사결정", "의사 결정", "의사표현", "의사 표현", "의사전달", "의사 전달", "의사를 표현", "의사를 밝", "의사를 전달"),
    "검사": ("건강검사", "건강 검사", "적성검사", "적성 검사", "심리검사", "심리 검사", "진로검사", "진로 검사", "맞춤법 검사", "맞춤법검사", "자가검사", "성격검사", "체력검사", "시력검사", "안전검사", "학습유형검사", "검사하", "검사를 받", "검사를 통"),
    "교수": ("교수-학습", "교수학습", "교수·학습", "교수법", "교수 방법", "교수방법"),
    "사장": ("행사장", "봉사장소", "봉사 장소", "전시장", "역사장", "공사장", "경사장"),
    "학원": ("과학원", "문학원", "교육원"),
    "수상": ("수상 안전", "수상안전", "수상 스포츠", "수상스포츠", "수상 구조", "수상구조"),
    "동상": ("동상 예방", "동상예방", "이순신 동상", "위인 동상", "동상을 세"),
    "의대": ("회의대", "논의대", "창의대"),
    "치대": ("가치대", "설치대"),
    "약대": ("공약대", "조약대"),
    "판사": ("비판사", "심판사"),
}


def is_nominal_ending_sentence(sentence: str) -> bool:
    """Return True if sentence ends with a Korean nominal ending (~함., ~임., ~앎., ~만듦., ~즐김., ~기.).

    Uses Hangul Unicode jongseong index: 16='ㅁ' (함/임/됨/즐김/배움/가짐/드러냄...), 10='ㄻ' (앎/만듦/이끎/베풂/삶...).
    """
    s = sentence.strip().rstrip("\"'”’)]」』")
    if not s.endswith(".") or len(s) < 2:
        return False
    last_ch = s[-2]
    if last_ch == "기" and len(s) >= 3 and "가" <= s[-3] <= "힣":
        return True
    if "가" <= last_ch <= "힣":
        jong = (ord(last_ch) - 0xAC00) % 28
        if jong in (10, 16):  # ㄻ (10) or ㅁ (16)
            return True
    return False


def is_neis_system_line(line: str) -> bool:
    """Return True if a line is a NEIS system-generated header, club/sports-club label, or volunteer entry."""
    s = line.strip()
    if not s:
        return True
    if NEIS_CLASS_HEADER_RE.match(s):
        return True
    if NEIS_VOLUNTEER_LINE_RE.match(s):
        return True
    if NEIS_CLUB_HEADER_LINE_RE.match(s):
        return True
    if NEIS_PRINT_FOOTER_RE.search(s):
        return True
    if "방과후학교스포츠클럽" in s or "학교스포츠클럽" in s:
        if s.startswith("(") and s.endswith(")"):
            return True
    return False


def strip_neis_system_lines(text: str) -> str:
    """Keep only teacher-authored narrative lines, stripping NEIS club/volunteer/system headers."""
    kept: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or is_neis_system_line(line):
            continue
        cleaned = NEIS_CLUB_INLINE_RE.sub("", line).strip()
        if cleaned and not is_neis_system_line(cleaned):
            kept.append(cleaned)
    return "\n".join(kept)


def _localname(el: etree._Element) -> str:
    tag = el.tag
    if not isinstance(tag, str):
        return ""
    idx = tag.rfind("}")
    return tag[idx + 1:] if idx >= 0 else tag


def has_existing_track_changes(hwpx_path: Path) -> bool:
    """Return True if an HWPX file already contains native Hancom Track Changes (deleteBegin/insertBegin)."""
    try:
        with zipfile.ZipFile(hwpx_path, "r") as zf:
            for name in zf.namelist():
                if re.match(r"^Contents/section\d+\.xml$", name, re.IGNORECASE):
                    raw = zf.read(name)
                    if b"deleteBegin" in raw or b"insertBegin" in raw:
                        return True
    except Exception:
        pass
    return False


def _extract_paragraph_text(p: etree._Element) -> str:
    """Extract clean text from a single <hp:p> element (skipping deleted TrackChange text, handling tab/lineBreak)."""
    t_parts: list[str] = []
    in_delete = False
    for run in p:
        if _localname(run) != "run":
            continue
        for child in run:
            if _localname(child) == "t":
                if child.text and not in_delete:
                    t_parts.append(child.text)
                for sub in child:
                    slname = _localname(sub)
                    if slname == "deleteBegin":
                        in_delete = True
                    elif slname == "deleteEnd":
                        in_delete = False
                    elif slname in ("tab", "lineBreak"):
                        if not in_delete:
                            t_parts.append(" ")
                    if sub.tail and not in_delete:
                        t_parts.append(sub.tail)
    raw_line = "".join(t_parts).replace("\r", "")
    return normalize_hwp_token(raw_line)


def _extract_direct_paragraphs_text(container: etree._Element) -> str:
    """Extract text from direct <hp:p> children of a cell subList or section."""
    lines: list[str] = []
    for p in container:
        if _localname(p) != "p":
            continue
        line = _extract_paragraph_text(p)
        if line:
            lines.append(line)
    return "\n".join(lines)


def _is_header_like_row(row_cells: list[tuple[int, int, int, int, str]]) -> bool:
    """Heuristic to detect header rows in multi-row NEIS tables (e.g. R0~R2)."""
    if not row_cells:
        return False
    header_hits = 0
    for _, _, _, _, txt in row_cells:
        compact = re.sub(r"\s+", "", txt)
        if not compact:
            continue
        if compact in SYSTEM_COLUMN_EXACT_HEADERS or any(
            kw in compact
            for kw in (
                "번호", "성명", "항목성명", "교과학습", "창의적체험", "행동특성",
                "출결상황", "수업일수", "결석일수", "지각", "조퇴",
                "특기사항", "봉사활동실적", "자율·자치", "세부능력", "비고", "과목", "영역",
            )
        ):
            header_hits += 1
    return header_hits >= max(2, len(row_cells) // 2) or (
        len(row_cells) <= 2 and header_hits >= 1
    )


def _classify_header_column(compact: str) -> str:
    """Classify a table header cell as 'name' | 'narrative' | 'system' | 'neutral'."""
    if any(kw in compact for kw in NAME_HEADER_KEYWORDS):
        return "name"
    # Narrative headers take STRICT priority (e.g. '봉사활동 특기사항' is narrative, NOT system!)
    if any(kw in compact for kw in NARRATIVE_COLUMN_KEYWORDS):
        return "narrative"
    if compact in SYSTEM_COLUMN_EXACT_HEADERS:
        return "system"
    if any(kw in compact for kw in SYSTEM_COLUMN_SUBSTR_KEYWORDS):
        return "system"
    return "neutral"


def parse_hwpx_structure(hwpx_path: Path) -> tuple[list[CellRecord], list[str]]:
    """Parse an HWPX file and return (extracted_records, auto_detected_student_names)."""
    records: list[CellRecord] = []
    student_names: list[str] = []
    seen_names: set[str] = set()

    with zipfile.ZipFile(hwpx_path, "r") as zf:
        section_files = sorted(
            n for n in zf.namelist() if re.match(r"^Contents/section\d+\.xml$", n, re.IGNORECASE)
        )
        table_counter = 0

        for sec_name in section_files:
            sec_root = etree.fromstring(zf.read(sec_name))

            # 1) Body paragraphs outside tables
            p_idx = 0
            for p in sec_root:
                if _localname(p) != "p":
                    continue
                txt = _extract_paragraph_text(p)
                if txt:
                    is_sys = is_neis_system_line(txt)
                    records.append(
                        CellRecord(
                            location=f"본문 문단 {p_idx + 1}",
                            text=txt,
                            column_role="메타" if is_sys else "본문",
                            is_system_cell=is_sys,
                        )
                    )
                p_idx += 1

            # 2) All tables (single fast XML tree walk with rowSpan / colSpan propagation)
            for tbl in sec_root.iter():
                if _localname(tbl) != "tbl":
                    continue
                table_counter += 1
                parsed_rows: list[list[tuple[int, int, int, int, str]]] = []
                r_idx = 0
                for tr in tbl:
                    if _localname(tr) != "tr":
                        continue
                    row_cells: list[tuple[int, int, int, int, str]] = []
                    c_fallback = 0
                    for tc in tr:
                        if _localname(tc) != "tc":
                            continue
                        col_addr = c_fallback
                        row_addr = r_idx
                        row_span = 1
                        col_span = 1
                        cell_txt = ""
                        for tc_child in tc:
                            lname = _localname(tc_child)
                            if lname == "cellAddr":
                                col_addr = int(tc_child.get("colAddr", c_fallback))
                                row_addr = int(tc_child.get("rowAddr", r_idx))
                            elif lname == "cellSpan":
                                col_span = max(1, int(tc_child.get("colSpan", 1)))
                                row_span = max(1, int(tc_child.get("rowSpan", 1)))
                            elif lname == "subList" and not cell_txt:
                                cell_txt = _extract_direct_paragraphs_text(tc_child)
                        row_cells.append((row_addr, col_addr, row_span, col_span, cell_txt))
                        c_fallback += col_span
                    parsed_rows.append(row_cells)
                    r_idx += 1

                # Detect 1x1 NEIS page metadata boxes
                total_cells = sum(len(r) for r in parsed_rows)
                if len(parsed_rows) == 1 and total_cells == 1:
                    _, _, _, _, cell_txt = parsed_rows[0][0]
                    if cell_txt:
                        records.append(
                            CellRecord(
                                location=f"표{table_counter} 행1 열1 (메타)",
                                text=cell_txt,
                                table_index=table_counter,
                                row_index=1,
                                col_index=1,
                                column_role="메타",
                                is_system_cell=True,
                            )
                        )
                    continue

                # Determine header rows, student-name columns, and column roles (propagating colSpan!)
                header_row_indices: set[int] = set()
                name_cols: set[int] = set()
                col_role_map: dict[int, str] = {}
                system_cols: set[int] = set()

                for r_idx, row_cells in enumerate(parsed_rows):
                    if r_idx <= 3 and _is_header_like_row(row_cells):
                        header_row_indices.add(r_idx)
                        for _ra, col_addr, _rs, col_span, cell_txt in row_cells:
                            compact = re.sub(r"\s+", "", cell_txt)
                            if not compact:
                                continue
                            clean_role = cell_txt.replace("\n", " ").strip()
                            h_kind = _classify_header_column(compact)
                            for c_pos in range(col_addr, col_addr + col_span):
                                col_role_map[c_pos] = clean_role
                                if h_kind == "name":
                                    name_cols.add(c_pos)
                                    system_cols.add(c_pos)
                                elif h_kind == "narrative":
                                    system_cols.discard(c_pos)
                                elif h_kind == "system":
                                    system_cols.add(c_pos)

                # Extract student names from non-header rows (propagating rowSpan!)
                row_student_map: dict[int, str] = {}
                for r_idx, row_cells in enumerate(parsed_rows):
                    if r_idx in header_row_indices:
                        continue
                    for idx_in_row, (row_addr, col_addr, row_span, _cs, cell_txt) in enumerate(row_cells):
                        compact = re.sub(r"\s+", "", cell_txt)
                        if col_addr in name_cols:
                            if KOREAN_NAME_RE.match(compact) and compact not in NON_NAME_WORDS:
                                for rr in range(row_addr, row_addr + row_span):
                                    row_student_map[rr] = compact
                                if compact not in seen_names:
                                    seen_names.add(compact)
                                    student_names.append(compact)
                        if compact in NAME_HEADER_KEYWORDS and idx_in_row + 1 < len(row_cells):
                            next_cell = row_cells[idx_in_row + 1]
                            next_val = re.sub(r"\s+", "", next_cell[4])
                            if KOREAN_NAME_RE.match(next_val) and next_val not in NON_NAME_WORDS:
                                for rr in range(row_addr, row_addr + max(row_span, next_cell[2])):
                                    row_student_map[rr] = next_val
                                if next_val not in seen_names:
                                    seen_names.add(next_val)
                                    student_names.append(next_val)

                # Emit CellRecords with precise domain labels & system-cell flags
                for r_idx, row_cells in enumerate(parsed_rows):
                    is_hdr_row = r_idx in header_row_indices
                    row_has_student = bool(name_cols) and any(
                        row_addr in row_student_map for row_addr, _, _, _, _ in row_cells
                    )
                    is_cont_row = (not is_hdr_row) and bool(name_cols) and (not row_has_student)
                    for row_addr, col_addr, _rs, _cs, cell_txt in row_cells:
                        if not cell_txt:
                            continue
                        st_name = row_student_map.get(row_addr, "")
                        role = "헤더" if is_hdr_row else col_role_map.get(col_addr, "")
                        compact_role = re.sub(r"\s+", "", role)
                        is_narrative_role = any(kw in compact_role for kw in NARRATIVE_COLUMN_KEYWORDS)
                        is_sys = (
                            is_hdr_row
                            or col_addr in name_cols
                            or (not is_narrative_role and (
                                col_addr in system_cols
                                or "봉사활동실적" in compact_role
                                or compact_role in ("봉사", "봉사활동")
                            ))
                            or is_neis_system_line(cell_txt)
                        )

                        if st_name and role and role != "헤더":
                            loc = f"{st_name} · {role} (표{table_counter})"
                        elif st_name:
                            loc = f"표{table_counter} 행{row_addr + 1} 열{col_addr + 1} ({st_name})"
                        elif is_cont_row and role:
                            loc = f"이전 학생 이어짐 · {role} (표{table_counter})"
                        elif role:
                            loc = f"표{table_counter} 행{row_addr + 1} 열{col_addr + 1} ({role})"
                        else:
                            loc = f"표{table_counter} 행{row_addr + 1} 열{col_addr + 1}"

                        records.append(
                            CellRecord(
                                location=loc,
                                text=cell_txt,
                                table_index=table_counter,
                                row_index=row_addr + 1,
                                col_index=col_addr + 1,
                                student_name=st_name,
                                column_role=role,
                                is_system_cell=is_sys,
                                is_page_continuation=is_cont_row,
                            )
                        )

    return records, student_names


def find_cell_record_for_context(records: list[CellRecord], snippet: str, word: str) -> CellRecord | None:
    """Locate the best-matching CellRecord for a Hancom spellchecker hit."""
    norm_snip = re.sub(r"\s+", " ", normalize_hwp_token(snippet)).strip()
    norm_word = normalize_hwp_token(word)
    if norm_snip and len(norm_snip) >= 6:
        needle = norm_snip[:24]
        for rec in records:
            if needle in re.sub(r"\s+", " ", rec.text):
                return rec
    if norm_word and len(norm_word) >= 2:
        for rec in records:
            if norm_word in rec.text:
                return rec
    return None


def find_student_hint_for_context(records: list[CellRecord], snippet: str, word: str) -> str:
    rec = find_cell_record_for_context(records, snippet, word)
    return rec.location if rec is not None else ""


def _is_inside_edu_institution(text: str, start: int, end: int) -> bool:
    """Return True if [start, end) lies inside a permitted education-authority institution name."""
    for m in EDU_INSTITUTION_ALLOW_RE.finditer(text):
        if m.start() <= start and end <= m.end():
            return True
    return False


def _is_false_positive_compound(text: str, fw: str, start: int, end: int) -> bool:
    """Return True if a short Korean keyword match sits inside a benign everyday school compound word."""
    compounds = FORBIDDEN_FALSE_POSITIVE_COMPOUNDS.get(fw)
    if not compounds:
        return False
    win_s = max(0, start - 6)
    win_e = min(len(text), end + 6)
    window = text[win_s:win_e]
    rel_s = start - win_s
    rel_e = end - win_s
    for comp in compounds:
        idx = window.find(comp)
        while idx != -1:
            if idx <= rel_s and rel_e <= idx + len(comp):
                return True
            idx = window.find(comp, idx + 1)
    return False


def _iter_forbidden_matches(text: str, fw: str) -> list[tuple[int, int, str]]:
    """Find all non-exempt occurrences of forbidden term `fw` inside `text`."""
    is_ascii_word = all(ord(c) < 128 for c in fw)
    if is_ascii_word:
        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(fw)}(?![A-Za-z0-9])", re.IGNORECASE)
    else:
        pattern = re.compile(re.escape(fw), re.IGNORECASE)

    hits: list[tuple[int, int, str]] = []
    for m in pattern.finditer(text):
        s, e = m.start(), m.end()
        if _is_inside_edu_institution(text, s, e):
            continue
        if _is_false_positive_compound(text, fw, s, e):
            continue
        hits.append((s, e, m.group(0)))
    return hits


def _is_behavior_column(rec: CellRecord) -> bool:
    compact_role = re.sub(r"\s+", "", rec.column_role or "")
    return any(k in compact_role for k in ("행동특성", "종합의견", "행특"))


def run_local_rules(
    records: list[CellRecord],
    forbidden_words: list[str] | None = None,
    allowed_english_nouns: list[str] | None = None,
    allowed_units: list[str] | None = None,
    negative_behavior_words: list[str] | None = None,
    *,
    check_nominal_ending: bool = True,
    check_english_limit: bool = True,
    check_special_chars: bool = True,
    check_negative_behavior: bool = True,
    check_forbidden_words: bool = True,
) -> list[LocalRuleIssue]:
    """Run 5 official deterministic school-record rules on teacher-authored narrative cells ONLY.

    Excludes NEIS system cells (page headers, table headers, volunteer performance column, attendance numbers)
    and NEIS auto-generated club/volunteer lines.
    """
    issues: list[LocalRuleIssue] = []

    forbidden = [normalize_hwp_token(w) for w in (forbidden_words or []) if normalize_hwp_token(w)]
    # Deduplicate forbidden list preserving order (case-insensitive for ASCII)
    dedup_fw: list[str] = []
    seen_fw: set[str] = set()
    for fw in forbidden:
        key = fw.lower() if fw.isascii() else fw
        if key not in seen_fw:
            seen_fw.add(key)
            dedup_fw.append(fw)

    eng_allow = {
        normalize_hwp_token(w).lower()
        for w in (allowed_english_nouns if allowed_english_nouns is not None else DEFAULT_ALLOWED_ENGLISH_NOUNS)
        if normalize_hwp_token(w)
    }
    units_raw = allowed_units if allowed_units is not None else DEFAULT_ALLOWED_UNITS
    units_exact = {normalize_hwp_token(u) for u in units_raw if normalize_hwp_token(u)}
    units_lower = {u.lower() for u in units_exact}

    neg_words = [
        normalize_hwp_token(w)
        for w in (negative_behavior_words if negative_behavior_words is not None else DEFAULT_NEGATIVE_BEHAVIOR_WORDS)
        if normalize_hwp_token(w)
    ]

    for rec in records:
        if rec.is_system_cell:
            continue

        clean_text = strip_neis_system_lines(rec.text)
        if not clean_text:
            continue

        forbidden_spans: list[tuple[int, int]] = []

        # Rule 1: Prohibited terms (대학명, 기관명, 상호명, 수상, 인증시험, 강사명 등 + 교육관련기관/복합어 예외)
        if check_forbidden_words and dedup_fw:
            for fw in dedup_fw:
                for s, e, matched in _iter_forbidden_matches(clean_text, fw):
                    forbidden_spans.append((s, e))
                    ctx_s = max(0, s - 15)
                    ctx_e = min(len(clean_text), e + 15)
                    issues.append(
                        LocalRuleIssue(
                            rule_type="기재 금지어",
                            location=rec.location,
                            matched_text=matched,
                            context=clean_text[ctx_s:ctx_e],
                            recommendation="대학·기관·상호·수상·인증시험·강사명 등 기재 금지 사항에 해당하는지 확인하세요. (교육부·교육청 소속기관 제외)",
                        )
                    )

        # Rule 2: Nominal sentence endings (~함., ~임., ~앎., ~만듦. 등)
        if check_nominal_ending and len(clean_text) >= 8:
            for sent in SENTENCE_SPLIT_RE.split(clean_text):
                s = sent.strip()
                if len(s) < 6:
                    continue
                if is_nominal_ending_sentence(s):
                    continue
                if POLITE_OR_PLAIN_ENDING_RE.search(s):
                    issues.append(
                        LocalRuleIssue(
                            rule_type="명사형 어미",
                            location=rec.location,
                            matched_text=s[-12:],
                            context=s[:80],
                            recommendation="서술형 문장은 명사형 어미(~함., ~임., ~앎., ~만듦. 등)로 종결해야 합니다.",
                        )
                    )

        # Rule 3: Hangul-first principle / English restriction
        if check_english_limit:
            for m in ENGLISH_TOKEN_RE.finditer(clean_text):
                s, e = m.start(1), m.end(1)
                tok = m.group(1)
                # Skip if already flagged on this exact span as a forbidden term
                if any(fs <= s and e <= fe for fs, fe in forbidden_spans):
                    continue
                if tok.lower() in eng_allow:
                    continue
                # Check measurement unit exception (multi-char unit or digit-prefixed 1-char unit)
                preceded_by_digit = (s > 0 and clean_text[s - 1].isdigit()) or (
                    s > 1 and clean_text[s - 1] == " " and clean_text[s - 2].isdigit()
                )
                is_unit_match = (tok in units_exact) or (tok.lower() in units_lower)
                if is_unit_match and (len(tok) >= 2 or preceded_by_digit):
                    continue
                ctx_s = max(0, s - 14)
                ctx_e = min(len(clean_text), e + 14)
                issues.append(
                    LocalRuleIssue(
                        rule_type="영문 표기",
                        location=rec.location,
                        matched_text=tok,
                        context=clean_text[ctx_s:ctx_e],
                        recommendation="생기부는 한글 입력 원칙입니다. 외국인 성명·도로명 주소·도서/저자명·허용 명사/단위가 아니면 한글로 바꾸세요.",
                    )
                )

        # Rule 4: Discouraged special characters (+×÷=, ○△□ 등)
        if check_special_chars:
            for m in DISCOURAGED_SYMBOL_RE.finditer(clean_text):
                s, e = m.start(), m.end()
                sym = m.group(0)
                ctx_s = max(0, s - 14)
                ctx_e = min(len(clean_text), e + 14)
                issues.append(
                    LocalRuleIssue(
                        rule_type="특수문자 지양",
                        location=rec.location,
                        matched_text=sym,
                        context=clean_text[ctx_s:ctx_e],
                        recommendation="특수문자·수학기호(+×÷=)·도형기호(○△□) 사용은 지양합니다. 한글로 풀어 쓰세요. 예) ÷ → 나눗셈, ○△□ → 동그라미·세모·네모",
                    )
                )

        # Rule 5: [행동특성 및 종합의견] negative behavior -> 누가기록 필수 확인!
        if check_negative_behavior and neg_words and _is_behavior_column(rec):
            reported_neg: set[str] = set()
            for nw in neg_words:
                if nw in clean_text and nw not in reported_neg:
                    reported_neg.add(nw)
                    idx = clean_text.find(nw)
                    ctx_s = max(0, idx - 16)
                    ctx_e = min(len(clean_text), idx + len(nw) + 16)
                    issues.append(
                        LocalRuleIssue(
                            rule_type="누가기록 확인",
                            location=rec.location,
                            matched_text=nw,
                            context=clean_text[ctx_s:ctx_e],
                            recommendation="[행동특성 및 종합의견] 부정적 행동특성 입력 시 누가기록이 필수입니다. 누가기록 작성 여부를 확인하세요.",
                        )
                    )

    return issues
