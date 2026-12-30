"""Pure-local HWPX (OWPML) parser & structural NEIS table extractor.

Key responsibilities:
- Extracts table cells (with full rowSpan / colSpan propagation!) & body paragraphs without Hancom COM.
- Excludes NEIS non-inspection areas completely via `neis_filter`:
    * 1x1 page metadata boxes ('1학년  1반', '종합일람표', school name, print timestamp, page numbers)
    * Table header rows & numeric attendance sub-columns ('결석일수', '지각', '조퇴', exact '결과', '질병', '미인정', '기타')
    * Volunteer activity tables & columns ('봉사활동', '봉사활동 실적', '봉사활동 특기사항' etc.)
    * Dedicated club / sports-club name columns ('동아리명', '부서명', '클럽명', '학교스포츠클럽') — while
      propagating extracted club names to sibling narrative cells on the same row so they are auto-protected!
- Delegates school-record review rules to `review_rules.run_comprehensive_review_rules` (backward-compatible wrapper).
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from lxml import etree

from saenggibu_checker.hwpx_writer import iter_document_paragraphs
from saenggibu_checker.models import CellRecord, LocalRuleIssue
from saenggibu_checker.neis_filter import (
    NEIS_CLUB_INLINE_RE,
    is_club_name_column_header,
    is_neis_system_line,
    is_volunteer_header,
    is_volunteer_table_headers,
    strip_neis_system_lines,
)
from saenggibu_checker.review_rules import (
    DISCOURAGED_SYMBOL_RE,
    EDU_INSTITUTION_ALLOW_RE,
    ENGLISH_TOKEN_RE,
    FORBIDDEN_FALSE_POSITIVE_COMPOUNDS,
    POLITE_OR_PLAIN_ENDING_RE,
    is_nominal_ending_sentence,
    run_comprehensive_review_rules,
)
from saenggibu_checker.whitelist import compose_compat_jamo_to_hangul, normalize_hwp_token

NAME_HEADER_KEYWORDS = ("성명", "이름", "학생명", "학생성명", "학생이름", "항목성명", "재학생성명")

KOREAN_NAME_RE = re.compile(r"^[가-힣]{2,8}$")
FOREIGN_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z.\-\s]{1,28}[A-Za-z]$")


def _extract_valid_student_name(raw_cell_text: str) -> str:
    """Extract normalized student name supporting 2~8 char Korean/multicultural names, `(전입/전출)` tags & foreign names."""
    if not raw_cell_text or not raw_cell_text.strip():
        return ""
    # Strip status annotations like '(전입)', '(전출)', '(1)'
    base = re.sub(r"\([^)]*\)", "", raw_cell_text).strip()
    if not base:
        return ""
    compact = re.sub(r"\s+", "", base)
    if KOREAN_NAME_RE.match(compact) and compact not in NON_NAME_WORDS:
        return compact
    norm_foreign = re.sub(r"\s+", " ", base).strip()
    if FOREIGN_NAME_RE.match(norm_foreign) and len(norm_foreign.split()) <= 4:
        return norm_foreign
    return ""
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

# Narrative column keywords (checked AFTER volunteer & club-name column exclusion!)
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

# Substring-matched system columns
SYSTEM_COLUMN_SUBSTR_KEYWORDS = (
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
    "과목",
    "교과",
    "영역",
    "항목",
    "구분",
}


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


def _extract_paragraph_text_raw(p: etree._Element) -> str:
    """Extract raw active text from a single <hp:p> preserving leading/trailing whitespace and <hp:lineBreak/>."""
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
                    elif slname == "tab":
                        if not in_delete:
                            t_parts.append(" ")
                    elif slname == "lineBreak":
                        if not in_delete:
                            t_parts.append("\n")
                    if sub.tail and not in_delete:
                        t_parts.append(sub.tail)
    return "".join(t_parts).replace("\r", "")


def _normalize_para_keep_linebreaks(raw: str) -> str:
    """Normalize compat jamo + NFC while keeping internal `\\n` from `<hp:lineBreak/>` (exact 1-char length)."""
    if not raw:
        return ""
    import unicodedata

    cleaned = compose_compat_jamo_to_hangul(raw.replace("\r", ""))
    return unicodedata.normalize("NFC", cleaned).strip()


def _extract_paragraph_text(p: etree._Element) -> str:
    """Extract clean text from a single <hp:p> element (skipping deleted TrackChange text, handling tab/lineBreak)."""
    return normalize_hwp_token(_extract_paragraph_text_raw(p))


def _extract_direct_paragraphs_detailed(
    container: etree._Element,
    p_uid_map: dict[etree._Element, int] | None = None,
) -> tuple[str, list[str], list[int], list[bool], list[bool]]:
    """Extract direct <hp:p> lines plus per-paragraph UIDs and raw leading/trailing space flags."""
    lines: list[str] = []
    uids: list[int] = []
    leads: list[bool] = []
    trails: list[bool] = []
    for p in container:
        if _localname(p) != "p":
            continue
        raw = _extract_paragraph_text_raw(p)
        line = _normalize_para_keep_linebreaks(raw)
        if line:
            lines.append(line)
            uids.append(p_uid_map.get(p, -1) if p_uid_map is not None else -1)
            leads.append(bool(raw) and raw[0].isspace())
            trails.append(bool(raw) and raw[-1].isspace())
    return "\n".join(lines), lines, uids, leads, trails


def _extract_direct_paragraphs_text(container: etree._Element) -> str:
    joined, _, _, _, _ = _extract_direct_paragraphs_detailed(container)
    return joined


def _is_header_like_row(row_cells: list[tuple[int, int, int, int, str]]) -> bool:
    """Heuristic to detect header rows in multi-row NEIS tables (e.g. R0~R2)."""
    if not row_cells:
        return False
    tokens = [re.sub(r"\s+", "", txt) for *_, txt in row_cells if txt.strip()]
    if not tokens:
        return False
    # A word in the first student's prose is not evidence of another header.
    if any(len(t) > 36 or re.search(r"[.!?]|\d", t) for t in tokens):
        return False
    known = SYSTEM_COLUMN_EXACT_HEADERS | set(NAME_HEADER_KEYWORDS) | {
        "번호", "출결상황", "출결특기사항", "출결상황특기사항", "수업일수", "결석일수", "특기사항", "비고", "동아리",
        "자율", "진로", "자율·자치", "창의적체험활동", "일상생활활동상황", "학년", "반",
        "활동내용", "장소또는주관기관명", "누계시간", "내용", "학기", "학번",
    }
    hits = sum(
        t in known or t.startswith(("교과학습", "행동특성", "창의적체험", "세부능력", "성취수준",
                                    "자율·자치", "자율활동", "동아리활동", "진로활동", "봉사활동"))
        or is_club_name_column_header(t)
        for t in tokens
    )
    return hits == len(tokens) or (len(tokens) >= 3 and hits >= max(2, len(tokens) // 2))


_CLASS_LABEL = re.compile(r"(?<!\d)(\d)\s*학년\s*(\d{1,2})\s*반")
_PAGE_LABEL = re.compile(r"(?:\d+|/|\d+\s*/\s*\d+|\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.?|"
                         r"종합일람표|[\w· ]{1,35}(?:초등학교|중학교|고등학교))")


def _compatible_continuation(rows: list, schema: dict) -> bool:
    """Only accept a plausible name/number layout when the header is absent."""
    names = schema["name_cols"]
    numbers = schema["number_cols"]
    if not names or not rows:
        return False
    identified = False
    for row in rows:
        for _, col, _, span, text, *_ in row:
            if col in names and text:
                if span > 1 or not _extract_valid_student_name(text):
                    return False
                identified = True
            if col in numbers and text and not re.fullmatch(r"\d{1,3}", text):
                return False
    return identified or bool(schema.get("class_no") and schema.get("last_key"))



def _classify_header_column(
    compact: str,
    *,
    exclude_volunteer_all: bool = True,
    exclude_club_names: bool = True,
) -> str:
    """Classify a table header cell as 'name' | 'club_name' | 'volunteer' | 'narrative' | 'system' | 'neutral'."""
    # A guardian's or teacher's name is never a student identifier.
    if compact in NAME_HEADER_KEYWORDS:
        return "name"
    if exclude_volunteer_all and is_volunteer_header(compact):
        return "volunteer"
    if exclude_club_names and is_club_name_column_header(compact):
        return "club_name"
    if any(kw in compact for kw in NARRATIVE_COLUMN_KEYWORDS):
        return "narrative"
    if compact in SYSTEM_COLUMN_EXACT_HEADERS or is_volunteer_header(compact):
        return "system"
    if any(kw in compact for kw in SYSTEM_COLUMN_SUBSTR_KEYWORDS):
        return "system"
    return "neutral"


def _infer_attendance_note(roles: dict[int, str], paths: dict[int, list[str]]) -> None:
    """An unqualified note belongs to attendance only after a unique numeric block."""
    compact = {i: re.sub(r"\s+", "", s) for i, s in roles.items()}
    if any("출결" in s and "특기사항" in s for s in compact.values()):
        return
    notes = [i for i, s in compact.items() if s == "특기사항" and len(paths[i]) == 1]
    if len(notes) != 1:
        return
    note = notes[0]
    pos = note - 1
    events = set()
    while pos in paths:
        keys = {re.sub(r"\s+", "", s) for s in paths[pos]} & {
            "수업일수", "결석일수", "결석", "지각", "조퇴", "결과",
        }
        if not keys:
            break
        events.update(keys)
        pos -= 1
    if len(events) >= 2 and ({"결석일수", "결석"} & events or "수업일수" in events):
        roles[note] = "출결 특기사항"


def parse_hwpx_structure(
    hwpx_path: Path,
    *,
    exclude_volunteer_all: bool = True,
    exclude_club_names: bool = True,
) -> tuple[list[CellRecord], list[str]]:
    """Parse an HWPX file and return `(extracted_records, auto_detected_student_names)`."""
    records: list[CellRecord] = []
    student_names: list[str] = []
    seen_names: set[str] = set()

    with zipfile.ZipFile(hwpx_path, "r") as zf:
        section_files = sorted(
            n for n in zf.namelist() if re.match(r"^Contents/section\d+\.xml$", n, re.IGNORECASE)
        )
        table_counter = 0
        prev_table_schema: dict | None = None
        grade = class_no = ""
        table_group = 0
        assigned_names: dict[str, str] = {}
        conflicting_keys: set[str] = set()

        for sec_name in section_files:
            sec_root = etree.fromstring(zf.read(sec_name), parser=etree.XMLParser(resolve_entities=False, no_network=True))

            # Assign deterministic 0-based para_uid matching hwpx_writer.iter_document_paragraphs()
            # (excludes <hp:p> inside <hp:fieldBegin> memos so memo insertion NEVER shifts para_uid!)
            p_uid_map: dict[etree._Element, int] = {
                el: uid_seq for uid_seq, el in enumerate(iter_document_paragraphs(sec_root))
            }

            raw_by_uid = {uid: _extract_paragraph_text_raw(p) for p, uid in p_uid_map.items()}
            class_markers: dict[etree._Element, tuple[str, str]] = {}
            current_label = (grade, class_no)
            for node in sec_root.iter():
                if _localname(node) == "p" and node.getparent() is sec_root:
                    body_label = _CLASS_LABEL.fullmatch(_extract_paragraph_text_raw(node).strip())
                    if body_label:
                        current_label = body_label.groups()
                elif _localname(node) == "tbl":
                    class_markers[node] = current_label
                    if len(node.findall("./{*}tr/{*}tc")) == 1:
                        label = "".join(_extract_paragraph_text_raw(x) for x in node.findall("./{*}tr/{*}tc/{*}subList/{*}p"))
                        m_label = _CLASS_LABEL.search(label) if len(label) < 40 else None
                        if m_label:
                            current_label = m_label.groups()
            # 1) Body paragraphs outside tables
            p_idx = 0
            for p in sec_root:
                if _localname(p) != "p":
                    continue
                raw = _extract_paragraph_text_raw(p)
                txt = _normalize_para_keep_linebreaks(raw)
                if txt:
                    is_sys = is_neis_system_line(
                        txt,
                        exclude_volunteer=exclude_volunteer_all,
                        exclude_club_names=exclude_club_names,
                    )
                    records.append(
                        CellRecord(
                            location=f"본문 문단 {p_idx + 1}",
                            text=txt,
                            column_role="메타" if is_sys else "본문",
                            is_system_cell=is_sys,
                            section_name=sec_name,
                            paragraphs=[txt],
                            raw_paragraphs=[raw],
                            field_key=f"{sec_name}:body:{p_idx}",
                            para_uids=[p_uid_map.get(p, -1)],
                            para_leading_spaces=[bool(raw) and raw[0].isspace()],
                            para_trailing_spaces=[bool(raw) and raw[-1].isspace()],
                        )
                    )
                p_idx += 1

            # 2) All tables (single fast XML tree walk with rowSpan / colSpan propagation)
            for tbl in sec_root.iter():
                if _localname(tbl) != "tbl":
                    continue
                table_counter += 1
                next_grade, next_class = class_markers[tbl]
                if grade and (grade, class_no) != (next_grade, next_class):
                    prev_table_schema = None
                grade, class_no = next_grade, next_class
                parsed_rows: list[list[tuple[int, int, int, int, str, list[str], list[int], list[bool], list[bool]]]] = []
                r_idx = 0
                for tr in tbl:
                    if _localname(tr) != "tr":
                        continue
                    row_cells: list[tuple[int, int, int, int, str, list[str], list[int], list[bool], list[bool]]] = []
                    c_fallback = 0
                    for tc in tr:
                        if _localname(tc) != "tc":
                            continue
                        col_addr = c_fallback
                        row_addr = r_idx
                        row_span = 1
                        col_span = 1
                        cell_txt = ""
                        c_paras: list[str] = []
                        c_uids: list[int] = []
                        c_leads: list[bool] = []
                        c_trails: list[bool] = []
                        for tc_child in tc:
                            lname = _localname(tc_child)
                            if lname == "cellAddr":
                                col_addr = int(tc_child.get("colAddr", c_fallback))
                                row_addr = int(tc_child.get("rowAddr", r_idx))
                            elif lname == "cellSpan":
                                col_span = max(1, int(tc_child.get("colSpan", 1)))
                                row_span = max(1, int(tc_child.get("rowSpan", 1)))
                            elif lname == "subList" and not cell_txt:
                                cell_txt, c_paras, c_uids, c_leads, c_trails = _extract_direct_paragraphs_detailed(
                                    tc_child, p_uid_map
                                )
                        row_cells.append((row_addr, col_addr, row_span, col_span, cell_txt, c_paras, c_uids, c_leads, c_trails))
                        c_fallback += col_span
                    parsed_rows.append(row_cells)
                    r_idx += 1

                # Detect 1x1 NEIS page metadata boxes
                total_cells = sum(len(r) for r in parsed_rows)
                if len(parsed_rows) == 1 and total_cells == 1:
                    _, _, _, _, cell_txt, c_paras, c_uids, c_leads, c_trails = parsed_rows[0][0]
                    if cell_txt:
                        is_meta = bool(_PAGE_LABEL.fullmatch(cell_txt) or
                                       (_CLASS_LABEL.search(cell_txt) and len(cell_txt) < 40) or
                                       is_neis_system_line(cell_txt) or
                                       re.search(r"/\d{4}\.\d{1,2}\.\d{1,2} +\d{1,2}:\d{2}/", cell_txt))
                        if not is_meta:
                            prev_table_schema = None
                        records.append(
                            CellRecord(
                                location=f"표{table_counter} 행1 열1" + (" (메타)" if is_meta else ""),
                                text=cell_txt,
                                table_index=table_counter,
                                row_index=1,
                                col_index=1,
                                column_role="메타" if is_meta else "본문",
                                field_key=f"{sec_name}:{table_counter}:1:1",
                                raw_paragraphs=[raw_by_uid.get(i, "") for i in c_uids],
                                is_system_cell=is_meta,
                                section_name=sec_name,
                                paragraphs=c_paras,
                                para_uids=c_uids,
                                para_leading_spaces=c_leads,
                                para_trailing_spaces=c_trails,
                            )
                        )
                    continue

                # Determine header rows, student-name cols, club-name cols, sub-key cols, and column roles
                header_row_indices: set[int] = set()
                name_cols: set[int] = set()
                number_cols: set[int] = set()
                header_paths: dict[int, list[str]] = {}
                club_name_cols: set[int] = set()
                sub_key_cols: set[int] = set()
                col_role_map: dict[int, str] = {}
                col_kind_map: dict[int, str] = {}
                system_cols: set[int] = set()
                all_compact_headers: list[str] = []

                tbl_col_cnt = max(
                    (max((ca + cs for _ra, ca, _rs, cs, *_ in row), default=0) for row in parsed_rows),
                    default=0,
                )

                for r_idx, row_cells in enumerate(parsed_rows):
                    basic_cells = [(ra, ca, rs, cs, txt) for ra, ca, rs, cs, txt, *_ in row_cells]
                    if r_idx == len(header_row_indices) and r_idx <= 3 and _is_header_like_row(basic_cells):
                        header_row_indices.add(r_idx)
                        for _ra, col_addr, _rs, col_span, cell_txt, *_ in row_cells:
                            compact = re.sub(r"\s+", "", cell_txt)
                            if not compact:
                                continue
                            all_compact_headers.append(compact)
                            clean_role = cell_txt.replace("\n", " ").strip()
                            h_kind = _classify_header_column(
                                compact,
                                exclude_volunteer_all=exclude_volunteer_all,
                                exclude_club_names=exclude_club_names,
                            )
                            is_sub_key_hdr = (
                                h_kind not in ("name", "volunteer", "club_name")
                                and any(k in compact for k in ("과목", "교과", "영역", "항목"))
                                and "항목성명" not in compact
                                and "교과학습" not in compact
                            )
                            is_generic_sub = compact in ("특기사항", "활동내용", "내용", "비고", "세부능력및특기사항", "세부능력")
                            for c_pos in range(col_addr, col_addr + col_span):
                                header_paths.setdefault(c_pos, []).append(clean_role)
                                if compact in ("번호", "학번"):
                                    number_cols.add(c_pos)
                                    system_cols.add(c_pos)
                                prev_role = col_role_map.get(c_pos, "")
                                prev_kind = col_kind_map.get(c_pos, "")
                                # Preserve parent header domain for generic child headers (e.g. '봉사활동 > 특기사항', '진로활동 > 특기사항')!
                                if prev_role and is_generic_sub and clean_role not in prev_role:
                                    col_role_map[c_pos] = f"{prev_role} · {clean_role}"
                                else:
                                    col_role_map[c_pos] = clean_role

                                # Never let generic child '특기사항' un-exclude a parent '봉사활동' column!
                                if prev_kind == "volunteer" and exclude_volunteer_all:
                                    col_kind_map[c_pos] = "volunteer"
                                    system_cols.add(c_pos)
                                    continue

                                col_kind_map[c_pos] = h_kind
                                if h_kind == "name":
                                    name_cols.add(c_pos)
                                    system_cols.add(c_pos)
                                elif h_kind == "volunteer":
                                    system_cols.add(c_pos)
                                elif h_kind == "club_name":
                                    club_name_cols.add(c_pos)
                                    system_cols.add(c_pos)
                                elif h_kind == "narrative":
                                    system_cols.discard(c_pos)
                                elif h_kind == "system":
                                    system_cols.add(c_pos)
                                if is_sub_key_hdr:
                                    sub_key_cols.add(c_pos)

                _infer_attendance_note(col_role_map, header_paths)
                is_pure_volunteer_tbl = exclude_volunteer_all and is_volunteer_table_headers(all_compact_headers)
                header_sig = "|".join(
                    re.sub(r"\s+", "", col_role_map[k]) for k in sorted(col_role_map)
                )

                prior = prev_table_schema
                if (not header_row_indices and prior and tbl_col_cnt == prior["col_count"]
                        and _compatible_continuation(parsed_rows, prior)):
                    number_cols = set(prior["number_cols"])
                    header_paths = prior["header_paths"]
                    name_cols = set(prev_table_schema["name_cols"])
                    club_name_cols = set(prev_table_schema["club_name_cols"])
                    sub_key_cols = set(prev_table_schema["sub_key_cols"])
                    col_role_map = dict(prev_table_schema["col_role_map"])
                    system_cols = set(prev_table_schema["system_cols"])
                    is_pure_volunteer_tbl = bool(prev_table_schema["is_pure_volunteer_tbl"])
                    header_sig = str(prev_table_schema["header_sig"])
                elif header_row_indices and tbl_col_cnt >= 2:
                    prev_table_schema = {
                        "number_cols": number_cols,
                        "header_paths": header_paths,
                        "class_no": class_no,
                        "col_count": tbl_col_cnt,
                        "name_cols": set(name_cols),
                        "club_name_cols": set(club_name_cols),
                        "sub_key_cols": set(sub_key_cols),
                        "col_role_map": dict(col_role_map),
                        "system_cols": set(system_cols),
                        "is_pure_volunteer_tbl": is_pure_volunteer_tbl,
                        "header_sig": header_sig,
                    }

                else:
                    prev_table_schema = None

                ambiguous_identity = len(name_cols) > 1 or len(number_cols) > 1 or bool(name_cols & number_cols)
                same_layout = bool(prior and prev_table_schema and prior["header_sig"] == header_sig)
                if not same_layout:
                    table_group += 1
                previous_key = prior.get("last_key", "") if same_layout else ""
                previous_no = prior.get("last_no", "") if same_layout else ""
                row_numbers: dict[int, str] = {}
                # Extract student names, sub_key (과목/영역), and dynamic club names (propagating rowSpan!)
                row_student_map: dict[int, str] = {}
                row_subkey_map: dict[int, str] = {}
                row_club_names_map: dict[int, list[str]] = {}
                data_row_indices: list[int] = []

                for r_idx, row_cells in enumerate(parsed_rows):
                    if r_idx in header_row_indices:
                        continue
                    data_row_indices.append(r_idx)
                    for idx_in_row, (row_addr, col_addr, row_span, _cs, cell_txt, *_) in enumerate(row_cells):
                        compact = re.sub(r"\s+", "", cell_txt)
                        if col_addr in number_cols and re.fullmatch(r"\d{1,3}", compact):
                            for rr in range(row_addr, row_addr + row_span):
                                row_numbers[rr] = str(int(compact))
                        if col_addr in sub_key_cols and compact:
                            for rr in range(row_addr, row_addr + row_span):
                                row_subkey_map[rr] = compact
                        if col_addr in club_name_cols and cell_txt.strip():
                            for raw_cn_ln in cell_txt.splitlines():
                                cn = re.sub(r"\([^)]*\)", "", raw_cn_ln).strip()
                                if cn:
                                    for rr in range(row_addr, row_addr + row_span):
                                        lst = row_club_names_map.setdefault(rr, [])
                                        if cn not in lst:
                                            lst.append(cn)
                        if col_addr in name_cols and not ambiguous_identity:
                            st_val = _extract_valid_student_name(cell_txt)
                            if st_val:
                                for rr in range(row_addr, row_addr + row_span):
                                    row_student_map[rr] = st_val
                                if st_val not in seen_names:
                                    seen_names.add(st_val)
                                    student_names.append(st_val)
                        if (not ambiguous_identity and not name_cols and compact in NAME_HEADER_KEYWORDS
                                and idx_in_row + 1 < len(row_cells)):
                            next_cell = row_cells[idx_in_row + 1]
                            next_val = _extract_valid_student_name(next_cell[4])
                            if next_val:
                                for rr in range(row_addr, row_addr + max(row_span, next_cell[2])):
                                    row_student_map[rr] = next_val
                                if next_val not in seen_names:
                                    seen_names.add(next_val)
                                    student_names.append(next_val)

                first_data_r = data_row_indices[0] if data_row_indices else -1
                last_data_r = data_row_indices[-1] if data_row_indices else -1

                row_keys: dict[int, str] = {}
                # Emit CellRecords with precise domain labels, system-cell flags & stitching metadata
                for r_idx, row_cells in enumerate(parsed_rows):
                    is_hdr_row = r_idx in header_row_indices
                    # A row with ANY non-empty text in `name_cols` is a new student row, NEVER a page continuation!
                    row_has_student = bool(name_cols) and any(
                        (row_addr in row_student_map) or (col_addr in name_cols and bool(cell_txt.strip()))
                        for row_addr, col_addr, _rs, _cs, cell_txt, *_ in row_cells
                    )
                    row_id = row_cells[0][0] if row_cells else r_idx
                    number = row_numbers.get(row_id, "")
                    name = row_student_map.get(row_id, "")
                    numbered = any(c in number_cols and t.strip() for _, c, _, _, t, *_ in row_cells)
                    is_cont_row = not is_hdr_row and bool(name_cols) and not row_has_student and not numbered
                    key = ""
                    uncertain = ambiguous_identity and not is_hdr_row
                    if uncertain:
                        number = ""
                        is_cont_row = False
                    elif not is_hdr_row and name_cols:
                        if is_cont_row:
                            key, number = previous_key, previous_no
                            uncertain = not bool(key)
                        else:
                            scope = f"{grade}/{class_no}" if grade and class_no else f"unknown/{table_group}"
                            suffix = number or f"r{table_counter}.{row_id}"
                            key = f"{scope}/{suffix}"
                            uncertain = not name or (bool(number_cols) and not number)
                            if not number and name and not number_cols:
                                # A vertically merged name and its prior rows share an identity.
                                key = row_keys.get(row_id, key)
                                if (r_idx == first_data_r and previous_key and name == assigned_names.get(previous_key)
                                        and row_subkey_map.get(row_id)
                                        and row_subkey_map[row_id] == prior.get("last_subject")):
                                    key = previous_key
                            if name and key in assigned_names and assigned_names[key] != name:
                                conflicting_keys.add(key)
                                uncertain = True
                                key = f"{scope}/r{table_counter}.{row_id}"
                            if name:
                                assigned_names[key] = name
                            for ra, ca, rs, _, _, *_ in row_cells:
                                if ca in name_cols:
                                    for rr in range(ra, ra + rs):
                                        row_keys[rr] = key
                        previous_key, previous_no = ("", "") if uncertain else (key, number)
                        if prev_table_schema is not None:
                            prev_table_schema.update(last_key=previous_key, last_no=previous_no,
                                                     last_subject=row_subkey_map.get(row_id, ""))
                    is_first_dr = (r_idx == first_data_r)
                    is_last_dr = (r_idx == last_data_r)
                    for row_addr, col_addr, _rs, _cs, cell_txt, c_paras, c_uids, c_leads, c_trails in row_cells:
                        if not cell_txt and (not key or is_cont_row or is_hdr_row or col_addr in name_cols | number_cols):
                            continue
                        st_name = row_student_map.get(row_addr, "")
                        s_key = row_subkey_map.get(row_addr, "")
                        r_clubs = list(row_club_names_map.get(row_addr, []))
                        role = "헤더" if is_hdr_row else col_role_map.get(col_addr, "")
                        compact_role = re.sub(r"\s+", "", role)
                        is_vol_role = exclude_volunteer_all and is_volunteer_header(compact_role)
                        is_club_col = exclude_club_names and (col_addr in club_name_cols or is_club_name_column_header(compact_role))
                        is_narrative_role = (not is_vol_role) and (not is_club_col) and any(
                            kw in compact_role for kw in NARRATIVE_COLUMN_KEYWORDS
                        )
                        # Also exclude pure volunteer sub_key rows inside combined 창체 tables!
                        is_vol_subkey = exclude_volunteer_all and ("봉사" in s_key)

                        is_sys = (
                            is_hdr_row
                            or not cell_txt
                            or is_pure_volunteer_tbl
                            or is_vol_role
                            or is_vol_subkey
                            or is_club_col
                            or col_addr in name_cols
                            or (not is_narrative_role and col_addr in system_cols)
                            or is_neis_system_line(
                                cell_txt,
                                exclude_volunteer=exclude_volunteer_all,
                                exclude_club_names=exclude_club_names,
                                column_role=role,
                            )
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
                                student_key=key,
                                student_no=number,
                                grade=grade,
                                class_no=class_no,
                                field_key=f"{sec_name}:{table_counter}:{row_addr}:{col_addr}",
                                field_state="uncertain" if uncertain else ("present" if cell_txt else "empty"),
                                raw_paragraphs=[raw_by_uid.get(i, "") for i in c_uids],
                                header_path=tuple(header_paths.get(col_addr, ())),
                                column_role=role,
                                is_system_cell=is_sys,
                                is_page_continuation=is_cont_row,
                                section_name=sec_name,
                                paragraphs=c_paras,
                                para_uids=c_uids,
                                para_leading_spaces=c_leads,
                                para_trailing_spaces=c_trails,
                                sub_key=s_key,
                                header_signature=header_sig,
                                is_first_data_row=is_first_dr,
                                is_last_data_row=is_last_dr,
                                club_names=r_clubs,
                            )
                        )

    for rec in records:
        if rec.student_key in conflicting_keys:
            rec.field_state = "uncertain"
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
    check_officer_records: bool = True,
    check_cross_student_names: bool = True,
    check_byte_limit: bool = True,
    check_duplicates: bool = True,
    check_punctuation_integrity: bool = True,
    auto_student_names: list[str] | None = None,
    stitched_paragraphs: list | None = None,
    school_level: str = "high",
    officer_separator_pref: str = "auto",
) -> list[LocalRuleIssue]:
    """Backward-compatible entry point delegating to the dictionary-free comprehensive review engine."""
    issues, _ = run_comprehensive_review_rules(
        records,
        stitched_paragraphs=stitched_paragraphs,
        auto_student_names=auto_student_names,
        forbidden_words=forbidden_words,
        allowed_english_nouns=allowed_english_nouns,
        allowed_units=allowed_units,
        negative_behavior_words=negative_behavior_words,
        school_level=school_level,
        officer_separator_pref=officer_separator_pref,
        check_nominal_ending=check_nominal_ending,
        check_english_limit=check_english_limit,
        check_special_chars=check_special_chars,
        check_negative_behavior=check_negative_behavior,
        check_forbidden_words=check_forbidden_words,
        check_officer_records=check_officer_records,
        check_cross_student_names=check_cross_student_names,
        check_byte_limit=check_byte_limit,
        check_duplicates=check_duplicates,
        check_punctuation_integrity=check_punctuation_integrity,
    )
    return issues
