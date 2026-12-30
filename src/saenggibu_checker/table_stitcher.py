"""NEIS 일람표 Page-Split Table Stitching & Boundary-Aware Issue Resolution (100% Local, Non-AI).

Stitches student narrative cells split across page breaks:
- Cross-table splits (Table N last row -> optional 1x1 metadata box / repeated headers -> Table N+1 first row)
- Multi-page chains (Page 1 -> Page 2 -> Page 3+)
- Intra-table split continuation rows (blank student name, non-rowSpan)
- Repeated-name continuations when previous cell ended mid-sentence without terminal punctuation
- Guards against cross-subject false merges via `sub_key` ('과목'/'영역'/'항목')

Uses `neis_filter.strip_neis_line_with_offset()` to strip club/sports-club/area prefixes
while keeping 100% exact character offsets (`orig_offset`) and propagating dynamically extracted
club names onto the logical CellRecord.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from saenggibu_checker.source_map import paragraph_view
from saenggibu_checker.models import (
    CellRecord,
    ParagraphSegment,
    SpellIssue,
    StitchedParagraph,
)
from saenggibu_checker.neis_filter import (
    detect_area_tag_in_line,
    strip_neis_line_with_offset,
)

_TERMINAL_PUNCT_RE = re.compile(r"[.!?…][\"'”’)\]」』]*$")


@dataclass
class StitchedDocument:
    """Result of stitching page-split table cells across an HWPX document."""

    logical_records: list[CellRecord] = field(default_factory=list)
    staged_paragraphs: list[StitchedParagraph] = field(default_factory=list)
    stitched_cell_count: int = 0


@dataclass
class _RawParaSlice:
    cell_record: CellRecord
    section_name: str
    para_uid: int
    orig_para_text: str
    clean_text: str
    orig_offset: int
    orig_dup_rank: int
    has_leading_space: bool
    has_trailing_space: bool
    source_boundaries: tuple[int, ...] = ()


@dataclass
class _LogicalCellChain:
    records: list[CellRecord] = field(default_factory=list)
    para_slices: list[_RawParaSlice] = field(default_factory=list)
    student_name: str = ""
    column_role: str = ""
    col_index: int | None = None
    sub_key: str = ""
    header_signature: str = ""
    table_indices: list[int] = field(default_factory=list)
    club_names: list[str] = field(default_factory=list)

    @property
    def is_stitched(self) -> bool:
        return len(self.records) > 1

    def location_label(self) -> str:
        if not self.is_stitched:
            return self.records[0].location
        t_seq = "→".join(f"표{t}" for t in dict.fromkeys(self.table_indices))
        if self.student_name and self.column_role:
            return f"{self.student_name} · {self.column_role} ({t_seq} 연결)"
        if self.student_name:
            return f"{self.student_name} ({t_seq} 연결)"
        if self.column_role:
            return f"{self.column_role} ({t_seq} 연결)"
        return f"{self.records[0].location} ({t_seq} 연결)"


def _extract_clean_para_slices(
    rec: CellRecord,
    dup_counter: dict[str, int],
    *,
    exclude_volunteer: bool = True,
    exclude_club_names: bool = True,
) -> tuple[list[_RawParaSlice], list[str]]:
    """Extract clean teacher-authored paragraph slices with exact offsets, dup ranks & dynamic club names.

    Handles both multi-paragraph cells (`<hp:p>`) and intra-paragraph `<hp:lineBreak/>` (`\\n`) splits
    while tracking `(동아리활동)` / `(자율활동)` / `(진로활동)` context across consecutive lines.
    """
    slices: list[_RawParaSlice] = []
    club_names: list[str] = list(rec.club_names)
    paras = rec.paragraphs if rec.paragraphs else [ln for ln in rec.text.splitlines() if ln.strip()]
    uids = rec.para_uids if len(rec.para_uids) == len(paras) else [-1] * len(paras)
    leads = rec.para_leading_spaces if len(rec.para_leading_spaces) == len(paras) else [False] * len(paras)
    trails = rec.para_trailing_spaces if len(rec.para_trailing_spaces) == len(paras) else [False] * len(paras)

    in_club_ctx = False

    originals = rec.raw_paragraphs if len(rec.raw_paragraphs) == len(paras) else paras
    for p_txt, p_uid, lead_sp, trail_sp, original in zip(paras, uids, leads, trails, originals):
        raw_para, leading, edges = paragraph_view(original, p_txt.strip())
        if not raw_para:
            continue

        # Normalize internal `\n` (from `<hp:lineBreak/>`) to `" "` for exact Stage-2 paragraph lookup
        orig_para_flat = original.replace("\n", " ")

        # Split on internal `\n` while preserving exact 1-char-per-break base offset into `raw_para`
        sub_lines: list[tuple[str, int]] = []
        if "\n" in raw_para:
            pos = 0
            for part in raw_para.split("\n"):
                sub_lines.append((part, pos))
                pos += len(part) + 1
        else:
            sub_lines.append((raw_para, 0))

        para_slices_added = 0
        para_rank: int | None = None

        for sub_idx, (sub_raw, sub_base_off) in enumerate(sub_lines):
            area = detect_area_tag_in_line(sub_raw)
            if area == "동아리":
                in_club_ctx = True
            elif area in ("자율", "진로", "봉사"):
                in_club_ctx = False

            cleaned, orig_off, found_clubs = strip_neis_line_with_offset(
                sub_raw,
                exclude_volunteer=exclude_volunteer,
                exclude_club_names=exclude_club_names,
                column_role=rec.column_role,
                in_club_context=in_club_ctx,
            )
            for cn in found_clubs:
                if cn and cn not in club_names:
                    club_names.append(cn)
            if not cleaned:
                continue

            if para_rank is None:
                para_rank = dup_counter.get(orig_para_flat, 0)
                dup_counter[orig_para_flat] = para_rank + 1

            is_first_sub = (sub_idx == 0)
            is_last_sub = (sub_idx == len(sub_lines) - 1)
            start = sub_base_off + orig_off
            boundaries = edges[start:start + len(cleaned) + 1]
            slices.append(
                _RawParaSlice(
                    cell_record=rec,
                    section_name=rec.section_name,
                    para_uid=p_uid,
                    orig_para_text=orig_para_flat,
                    clean_text=cleaned,
                    orig_offset=boundaries[0] if boundaries else leading + start,
                    source_boundaries=boundaries,
                    orig_dup_rank=para_rank,
                    has_leading_space=(lead_sp if is_first_sub else False),
                    has_trailing_space=(trail_sp if is_last_sub else False),
                )
            )
            para_slices_added += 1

    if club_names:
        rec.club_names = list(club_names)
    return slices, club_names


def _col_match_key(rec: CellRecord) -> str:
    role = re.sub(r"\s+", "", rec.column_role or "")
    if role:
        return f"role:{role}"
    return f"col:{rec.col_index}"


def _can_stitch_records(prev_chain: _LogicalCellChain, nxt: CellRecord) -> bool:
    """Decide whether `nxt` is a genuine page-split continuation of `prev_chain`."""
    if nxt.table_index is None or prev_chain.records[-1].table_index is None:
        return False

    prev_rec = prev_chain.records[-1]

    if nxt.field_state != "present" or prev_rec.field_state != "present":
        return False
    if prev_rec.student_key and nxt.student_key and nxt.student_key != prev_rec.student_key:
        return False
    if prev_rec.grade and nxt.grade and (prev_rec.grade, prev_rec.class_no) != (nxt.grade, nxt.class_no):
        return False
    if prev_rec.header_signature and nxt.header_signature and prev_rec.header_signature != nxt.header_signature:
        return False
    if prev_rec.col_index != nxt.col_index:
        return False

    # Guard against merging different subjects/areas (e.g. 국어 row vs 수학 row)
    if prev_chain.sub_key and nxt.sub_key and prev_chain.sub_key != nxt.sub_key:
        return False

    same_table = nxt.table_index == prev_rec.table_index
    if same_table:
        # Intra-table split row: immediately following row with blank student name & non-rowSpan
        if not nxt.is_page_continuation:
            return False
        if nxt.row_index is not None and prev_rec.row_index is not None:
            if nxt.row_index != prev_rec.row_index + 1:
                return False
        return True

    # Cross-table page break: `nxt` MUST be on the first data row of the new table
    if not nxt.is_first_data_row:
        return False
    # And previous record must have been on the last data row of its table
    if not prev_rec.is_last_data_row:
        return False

    # Column compatibility check
    if prev_chain.column_role and nxt.column_role:
        if re.sub(r"\s+", "", prev_chain.column_role) != re.sub(r"\s+", "", nxt.column_role):
            return False
    elif prev_chain.col_index != nxt.col_index:
        return False

    # Case 1: Blank student name continuation row on new page (standard NEIS 종합일람표)
    if nxt.is_page_continuation:
        return True

    # Case 2: Same student name repeated on Page N+1 first row while previous cell ended mid-sentence!
    if prev_chain.student_name and nxt.student_name == prev_chain.student_name:
        if prev_chain.para_slices:
            last_text = prev_chain.para_slices[-1].clean_text
            if last_text and not _TERMINAL_PUNCT_RE.search(last_text):
                return True

    return False


def _choose_join_glue(prev_slice: _RawParaSlice, next_slice: _RawParaSlice) -> str | None:
    """Choose how to join `prev_slice` and `next_slice` across a page split.

    Returns:
      - `None`: keep as separate paragraphs (previous sentence already ended with terminal punctuation)
      - `" "`: join with single space (raw whitespace existed at boundary)
      - `""`: zero-space join (mid-word or space-stripped page wrap; synthetic boundary recorded!)
    """
    prev_txt = prev_slice.clean_text
    next_txt = next_slice.clean_text
    if not prev_txt or not next_txt:
        return None
    if _TERMINAL_PUNCT_RE.search(prev_txt):
        return None
    if prev_slice.has_trailing_space or next_slice.has_leading_space:
        return " "
    return ""


def _build_stitched_paragraphs_for_chain(chain: _LogicalCellChain) -> tuple[list[StitchedParagraph], str]:
    """Build StitchedParagraphs and combined logical text for one cell chain."""
    loc_label = chain.location_label()
    primary = chain.records[0]

    if not chain.para_slices:
        return [], ""

    # Group para_slices into merged virtual lines across record boundaries
    groups: list[tuple[list[_RawParaSlice], list[str]]] = []
    cur_slices: list[_RawParaSlice] = [chain.para_slices[0]]
    cur_glues: list[str] = []

    for sl in chain.para_slices[1:]:
        prev_sl = cur_slices[-1]
        is_cross_record = sl.cell_record is not prev_sl.cell_record
        glue = _choose_join_glue(prev_sl, sl) if is_cross_record else None
        if glue is not None:
            cur_glues.append(glue)
            cur_slices.append(sl)
        else:
            groups.append((cur_slices, cur_glues))
            cur_slices = [sl]
            cur_glues = []
    groups.append((cur_slices, cur_glues))

    stitched_paras: list[StitchedParagraph] = []
    combined_lines: list[str] = []

    for g_slices, g_glues in groups:
        parts: list[str] = []
        segments: list[ParagraphSegment] = []
        boundaries: list[tuple[int, str]] = []
        cursor = 0
        for idx_s, sl in enumerate(g_slices):
            if idx_s > 0:
                glue = g_glues[idx_s - 1]
                boundaries.append((cursor, glue))
                if glue:
                    parts.append(glue)
                    cursor += len(glue)
            v_start = cursor
            parts.append(sl.clean_text)
            cursor += len(sl.clean_text)
            v_end = cursor
            segments.append(
                ParagraphSegment(
                    cell_record=sl.cell_record,
                    section_name=sl.section_name,
                    para_uid=sl.para_uid,
                    orig_para_text=sl.orig_para_text,
                    orig_dup_rank=sl.orig_dup_rank,
                    virtual_start=v_start,
                    virtual_end=v_end,
                    orig_offset=sl.orig_offset,
                    source_boundaries=sl.source_boundaries,
                )
            )
        v_text = "".join(parts)
        combined_lines.append(v_text)
        stitched_paras.append(
            StitchedParagraph(
                virtual_text=v_text,
                segments=segments,
                join_boundaries=boundaries,
                primary_record=primary,
                location_label=loc_label if len(segments) > 1 or chain.is_stitched else g_slices[0].cell_record.location,
                is_stitched=(len(segments) > 1),
            )
        )

    return stitched_paras, "\n".join(combined_lines)


def stitch_table_records(
    cell_records: list[CellRecord],
    enabled: bool = True,
    *,
    exclude_volunteer: bool = True,
    exclude_club_names: bool = True,
) -> StitchedDocument:
    """Stitch NEIS page-split table cells into logical records and staged paragraphs."""
    dup_counter: dict[str, int] = {}
    doc = StitchedDocument()

    if not enabled:
        for rec in cell_records:
            doc.logical_records.append(rec)
            if rec.is_system_cell:
                continue
            slices, _ = _extract_clean_para_slices(
                rec,
                dup_counter,
                exclude_volunteer=exclude_volunteer,
                exclude_club_names=exclude_club_names,
            )
            for sl in slices:
                seg = ParagraphSegment(
                    cell_record=rec,
                    section_name=sl.section_name,
                    para_uid=sl.para_uid,
                    orig_para_text=sl.orig_para_text,
                    orig_dup_rank=sl.orig_dup_rank,
                    virtual_start=0,
                    virtual_end=len(sl.clean_text),
                    orig_offset=sl.orig_offset,
                    source_boundaries=sl.source_boundaries,
                )
                doc.staged_paragraphs.append(
                    StitchedParagraph(
                        virtual_text=sl.clean_text,
                        segments=[seg],
                        join_boundaries=[],
                        primary_record=rec,
                        location_label=rec.location,
                        is_stitched=False,
                    )
                )
        return doc

    chains: list[_LogicalCellChain] = []
    active_by_col: dict[str, _LogicalCellChain] = {}
    last_narrative_table: int | None = None
    last_row_in_table: int | None = None

    for rec in cell_records:
        if rec.is_system_cell:
            doc.logical_records.append(rec)
            continue

        slices, found_clubs = _extract_clean_para_slices(
            rec,
            dup_counter,
            exclude_volunteer=exclude_volunteer,
            exclude_club_names=exclude_club_names,
        )

        # Body paragraphs (non-table) never stitch into tables
        if rec.table_index is None:
            ch = _LogicalCellChain(
                records=[rec],
                para_slices=slices,
                student_name=rec.student_name,
                column_role=rec.column_role,
                col_index=rec.col_index,
                sub_key=rec.sub_key,
                header_signature=rec.header_signature,
                table_indices=[],
                club_names=list(found_clubs),
            )
            chains.append(ch)
            continue

        # If we moved to a non-first data row in a new table, clear previous table's open chains
        if last_narrative_table is not None and rec.table_index != last_narrative_table:
            if not rec.is_first_data_row:
                active_by_col.clear()
        elif last_narrative_table == rec.table_index and last_row_in_table is not None:
            if rec.row_index is not None and rec.row_index > last_row_in_table + 1:
                active_by_col.clear()

        col_key = _col_match_key(rec)
        prev_chain = active_by_col.get(col_key)

        if prev_chain is not None and _can_stitch_records(prev_chain, rec):
            prev_chain.records.append(rec)
            prev_chain.para_slices.extend(slices)
            for cn in found_clubs:
                if cn not in prev_chain.club_names:
                    prev_chain.club_names.append(cn)
            if rec.table_index is not None:
                prev_chain.table_indices.append(rec.table_index)
            doc.stitched_cell_count += 1
            active_by_col[col_key] = prev_chain
        else:
            new_chain = _LogicalCellChain(
                records=[rec],
                para_slices=slices,
                student_name=rec.student_name,
                column_role=rec.column_role,
                col_index=rec.col_index,
                sub_key=rec.sub_key,
                header_signature=rec.header_signature,
                table_indices=[rec.table_index] if rec.table_index is not None else [],
                club_names=list(found_clubs),
            )
            chains.append(new_chain)
            active_by_col[col_key] = new_chain

        last_narrative_table = rec.table_index
        last_row_in_table = rec.row_index

    # Emit logical CellRecords and StitchedParagraphs
    for ch in chains:
        st_paras, joined_text = _build_stitched_paragraphs_for_chain(ch)
        primary = ch.records[0]
        if ch.club_names:
            primary.club_names = list(ch.club_names)
        if ch.is_stitched:
            logical_rec = CellRecord(
                location=ch.location_label(),
                text=joined_text,
                table_index=primary.table_index,
                row_index=primary.row_index,
                col_index=primary.col_index,
                student_name=ch.student_name,
                student_key=primary.student_key,
                grade=primary.grade,
                class_no=primary.class_no,
                student_no=primary.student_no,
                field_key=primary.field_key,
                field_state=primary.field_state,
                header_path=primary.header_path,
                raw_paragraphs=[p for rc in ch.records for p in rc.raw_paragraphs],
                column_role=ch.column_role,
                is_system_cell=False,
                is_page_continuation=False,
                section_name=primary.section_name,
                sub_key=ch.sub_key,
                header_signature=ch.header_signature,
                club_names=list(ch.club_names),
            )
            # Re-bind all StitchedParagraphs of this chain to `logical_rec` so `stitched_by_rec[id(rec)]` resolves 100%!
            for sp in st_paras:
                sp.primary_record = logical_rec
            doc.logical_records.append(logical_rec)
        else:
            doc.logical_records.append(primary)
        doc.staged_paragraphs.extend(st_paras)

    return doc


def resolve_issue_on_stitched_paragraph(
    issue: SpellIssue,
    st_para: StitchedParagraph,
) -> SpellIssue | None:
    """Bind a Stage-1 `SpellIssue` on `st_para` to exact original HWPX segment coordinates.

    Also eliminates synthetic word-boundary page-wrap false positives:
    - If a zero-space boundary `B` lies inside `[char_start, char_end)` and the suggestion ONLY inserts
      a space at `B` (e.g. `'문제를'│'열심히'` -> `'문제를 열심히'`), return `None` to suppress false positive!
    - If the suggestion inserts a space at `B` AND fixes a genuine typo on ONE side only
      (e.g. `'문제를'│'풀엇다'` -> `'문제를 풀었다'`), trim the issue cleanly to ONLY the real typo (`'풀엇다'->'풀었다'`)!
    """
    cs = issue.char_start
    ce = issue.char_end
    if cs < 0 or ce <= cs:
        if issue.original_word and st_para.virtual_text.count(issue.original_word) == 1:
            cs = st_para.virtual_text.find(issue.original_word)
            ce = cs + len(issue.original_word)
            issue.char_start = cs
            issue.char_end = ce
        else:
            issue.review_only = True
            issue.selected = False
            issue.apply_reason = "검사 위치를 하나로 확정할 수 없습니다."
            return issue

    if ce > len(st_para.virtual_text) or st_para.virtual_text[cs:ce] != issue.original_word:
        issue.review_only = True
        issue.selected = False
        issue.apply_reason = "검사 단어가 지정 위치의 원문과 다릅니다."
        return issue

    # 1) Check zero-space synthetic boundaries strictly inside (cs, ce)
    if st_para.join_boundaries:
        for b_off, glue in st_para.join_boundaries:
            if glue == "" and cs < b_off < ce:
                rel_b = b_off - cs
                orig = issue.original_word
                repl = issue.selected_replacement or (issue.suggestions[0] if issue.suggestions else "")
                if 0 < rel_b < len(orig) and repl:
                    left_orig = orig[:rel_b]
                    right_orig = orig[rel_b:]
                    if repl == f"{left_orig} {right_orig}":
                        return None
                    if repl.startswith(f"{left_orig} "):
                        new_right = repl[len(left_orig) + 1:]
                        if new_right and new_right != right_orig:
                            issue.original_word = right_orig
                            issue.selected_replacement = new_right
                            issue.suggestions = [new_right]
                            cs = b_off
                            issue.char_start = cs
                            issue.char_end = ce
                            break
                    if repl.endswith(f" {right_orig}"):
                        new_left = repl[: len(repl) - len(right_orig) - 1]
                        if new_left and new_left != left_orig:
                            issue.original_word = left_orig
                            issue.selected_replacement = new_left
                            issue.suggestions = [new_left]
                            ce = b_off
                            issue.char_start = cs
                            issue.char_end = ce
                            break

    # Preserve exact virtual-text coordinates BEFORE converting `char_start/char_end` to original paragraph offsets!
    issue.virtual_char_start = cs
    issue.virtual_char_end = ce

    # 2) Map [cs, ce) to overlapping original ParagraphSegments
    overlapping: list[tuple[ParagraphSegment, int, int, str]] = []
    for idx_seg, seg in enumerate(st_para.segments):
        ov_s = max(cs, seg.virtual_start)
        ov_e = min(ce, seg.virtual_end)
        if ov_s < ov_e:
            orig_s, orig_e = seg.source_range(ov_s, ov_e)
            frag = seg.orig_para_text[orig_s:orig_e]
            overlapping.append((seg, orig_s, orig_e, frag))

    if not overlapping:
        return issue

    targets: list[dict] = []
    for idx_o, (seg, orig_s, orig_e, frag) in enumerate(overlapping):
        glue_after = ""
        if idx_o + 1 < len(overlapping):
            seg_pos = st_para.segments.index(seg)
            if seg_pos < len(st_para.join_boundaries):
                glue_after = st_para.join_boundaries[seg_pos][1]
        targets.append({
            "section_name": seg.section_name,
            "para_uid": seg.para_uid,
            "orig_para_text": seg.orig_para_text,
            "orig_dup_rank": seg.orig_dup_rank,
            "char_start": orig_s,
            "char_end": orig_e,
            "fragment_text": frag,
            "glue_after": glue_after,
            "location": seg.cell_record.location,
        })

    issue.student_key = st_para.primary_record.student_key
    issue.field_key = st_para.primary_record.field_key
    if st_para.primary_record.field_state == "uncertain":
        issue.review_only = True
        issue.selected = False
        issue.apply_reason = "학생을 확정할 수 없는 행입니다."
    issue.segment_targets = targets
    issue.student_hint = st_para.location_label

    if len(targets) == 1:
        t0 = targets[0]
        issue.section_name = t0["section_name"]
        issue.para_uid = t0["para_uid"]
        issue.staged_para_text = t0["orig_para_text"]
        issue.staged_para_dup_rank = t0["orig_dup_rank"]
        issue.char_start = t0["char_start"]
        issue.char_end = t0["char_end"]
        issue.is_stitched_boundary = False
        issue.display_original = ""
    else:
        issue.section_name = targets[0]["section_name"]
        issue.para_uid = targets[0]["para_uid"]
        issue.is_stitched_boundary = True
        issue.display_original = "│".join(t["fragment_text"] for t in targets)

    return issue
