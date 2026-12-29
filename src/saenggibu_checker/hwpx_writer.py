"""Pure-local OWPML (HWPX / KS X 6101) XML Writer & Minimal Staging HWPX Builder (Zero COM Required).

Enables:
1. `build_staging_hwpx`: creates a clean, valid minimal `.hwpx` containing staged narrative paragraphs
   so `NoComHancomEngine` can launch `Hwp.exe` directly without COM.
2. `plan_issue_apply_ops`: maps a single or page-split-boundary `SpellIssue` to exact per-segment
   operations (smart single-side Track Changes when unambiguous, or paired Highlight+Memo on both halves).
3. `apply_issues_to_hwpx_xml`: directly injects native Hancom Track Changes (`<hp:deleteBegin>` /
   `<hp:insertBegin>` + `<hh:trackChange>`) or MarkPen + Memo (`<hp:markpenBegin>` + `<hp:fieldBegin type="MEMO">`)
   into `Contents/section*.xml` and `Contents/header.xml` with 100% deterministic paragraph/offset precision.
"""

from __future__ import annotations

import copy
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from lxml import etree

from saenggibu_checker.models import (
    CheckOptions,
    IssueAction,
    IssueKind,
    LocalRuleIssue,
    MarkMode,
    ProgressCallback,
    RuleSeverity,
    SpellIssue,
)
from saenggibu_checker.whitelist import normalize_hwp_preserve_spaces, normalize_hwp_token

NS_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
NS_HH = "http://www.hancom.co.kr/hwpml/2011/head"
NS_HS = "http://www.hancom.co.kr/hwpml/2011/section"
NS_HC = "http://www.hancom.co.kr/hwpml/2011/core"

_MINIMAL_MIMETYPE = "application/hwp+zip"

_MINIMAL_VERSION_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<hv:HCFVersion xmlns:hv="http://www.hancom.co.kr/hwpml/2011/version"
               tagetApplication="WORDPROCESSOR" major="5" minor="1" micro="1" buildNumber="0"
               os="1" xmlVersion="1.5" application="Hancom Office Hangul" appVersion="13, 0, 0, 564 WIN32LEWindows_10"/>
"""

_MINIMAL_CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<ocf:container xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container"
               xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf">
  <ocf:rootfiles>
    <ocf:rootfile full-path="Contents/content.hpf" media-type="application/hwpml-package+xml"/>
  </ocf:rootfiles>
</ocf:container>
"""

_MINIMAL_MANIFEST_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<odf:manifest xmlns:odf="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>
"""

_MINIMAL_CONTENT_HPF = """<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<opf:package xmlns:opf="http://www.idpf.org/2007/opf/" version="" unique-identifier="" id="">
  <opf:metadata>
    <opf:title>Saenggibu Staging</opf:title>
    <opf:language>ko</opf:language>
  </opf:metadata>
  <opf:manifest>
    <opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>
    <opf:item id="section0" href="Contents/section0.xml" media-type="application/xml"/>
  </opf:manifest>
  <opf:spine>
    <opf:itemref idref="header" linear="yes"/>
    <opf:itemref idref="section0" linear="yes"/>
  </opf:spine>
</opf:package>
"""

_MINIMAL_HEADER_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head"
         xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core"
         version="1.5" secCnt="1">
  <hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1" equation="1"/>
  <hh:refList>
    <hh:fontfaces itemCnt="1">
      <hh:fontface lang="HANGUL" fontCnt="1">
        <hh:font id="0" face="함초롬바탕" type="TTF" isEmbedded="0"/>
      </hh:fontface>
    </hh:fontfaces>
    <hh:borderFills itemCnt="1">
      <hh:borderFill id="1" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0">
        <hh:slash type="NONE" Crooked="0" isCounter="0"/>
        <hh:backSlash type="NONE" Crooked="0" isCounter="0"/>
        <hh:leftBorder type="NONE" width="0.1 mm" color="#000000"/>
        <hh:rightBorder type="NONE" width="0.1 mm" color="#000000"/>
        <hh:topBorder type="NONE" width="0.1 mm" color="#000000"/>
        <hh:bottomBorder type="NONE" width="0.1 mm" color="#000000"/>
      </hh:borderFill>
    </hh:borderFills>
    <hh:charProperties itemCnt="1">
      <hh:charPr id="0" height="1000" textColor="#000000" shadeColor="none" useFontSpace="0" useKerning="0" symMark="NONE" borderFillIDRef="1">
        <hh:fontRef hangul="0" latin="0" hanja="0" japanese="0" other="0" symbol="0" user="0"/>
        <hh:ratio hangul="100" latin="100" hanja="100" japanese="100" other="100" symbol="100" user="100"/>
        <hh:spacing hangul="0" latin="0" hanja="0" japanese="0" other="0" symbol="0" user="0"/>
        <hh:relSz hangul="100" latin="100" hanja="100" japanese="100" other="100" symbol="100" user="100"/>
        <hh:offset hangul="0" latin="0" hanja="0" japanese="0" other="0" symbol="0" user="0"/>
      </hh:charPr>
    </hh:charProperties>
    <hh:tabProperties itemCnt="1">
      <hh:tabPr id="0" autoTabLeft="0" autoTabRight="0"/>
    </hh:tabProperties>
    <hh:paraProperties itemCnt="1">
      <hh:paraPr id="0" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" checked="0">
        <hh:align horizontal="JUSTIFY" vertical="BASELINE"/>
        <hh:heading type="NONE" idRef="0" level="0"/>
        <hh:breakSetting breakLatinWord="KEEP_WORD" breakNonLatinWord="BREAK_WORD" widowOrphan="0" keepWithNext="0" keepLines="0" pageBreakBefore="0" lineWrap="BREAK"/>
        <hh:autoSpacing eAsianEng="0" eAsianNum="0"/>
        <hh:margin>
          <hc:intent value="0" unit="HWPUNIT"/>
          <hc:left value="0" unit="HWPUNIT"/>
          <hc:right value="0" unit="HWPUNIT"/>
          <hc:prev value="0" unit="HWPUNIT"/>
          <hc:next value="0" unit="HWPUNIT"/>
        </hh:margin>
        <hh:lineSpacing type="PERCENT" value="160" unit="HWPUNIT"/>
        <hh:border borderFillIDRef="1" offsetLeft="0" offsetRight="0" offsetTop="0" offsetBottom="0" connect="0" ignoreMargin="0"/>
      </hh:paraPr>
    </hh:paraProperties>
    <hh:styles itemCnt="1">
      <hh:style id="0" type="PARA" name="바탕글" engName="Normal" paraPrIDRef="0" charPrIDRef="0" nextStyleIDRef="0" langID="1042" lockForm="0"/>
    </hh:styles>
  </hh:refList>
  <hh:compatibleDocument targetProgram="HWP201X"/>
  <hh:docOption/>
  <hh:trackchageConfig flags="56"/>
</hh:head>
"""

_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _sanitize_xml_text(text: str) -> str:
    return _XML_ILLEGAL_RE.sub("", text or "")


def _xml_escape(text: str) -> str:
    return (
        _sanitize_xml_text(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def build_staging_hml(lines: list[str], output_path: Path) -> Path:
    """Create a universal HWPML 2.x (`.hml`) staging document readable by ALL Hancom versions (2010~2024/Edu).

    Opens directly in `Hwp.exe <file.hml>` with ZERO COM and ZERO error/format popups.
    """
    safe_lines = lines if lines else [""]
    para_xml = "\n".join(
        f'<P ParaShape="0"><TEXT CharShape="0"><CHAR>{_xml_escape(ln)}</CHAR></TEXT></P>'
        for ln in safe_lines
    )
    hml_doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no" ?>\n'
        '<HWPML Style="embed" SubVersion="10.0.0.0" Version="2.91">\n'
        '<HEAD SecCnt="1"><DOCSUMMARY/><DOCSETTING/><MAPPINGTABLE/></HEAD>\n'
        '<BODY><SECTION Id="0">\n'
        f"{para_xml}\n"
        "</SECTION></BODY></HWPML>\n"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(hml_doc, encoding="utf-8")
    return output_path


def build_staging_hwpx(lines: list[str], output_path: Path) -> Path:
    """Create a minimal, valid OWPML `.hwpx` file with 1 `<hp:p>` per staging line (zero COM)."""
    sec = etree.Element(
        f"{{{NS_HS}}}sec",
        nsmap={"hs": NS_HS, "hp": NS_HP, "hc": NS_HC},
    )
    safe_lines = lines if lines else [""]
    for idx, raw_ln in enumerate(safe_lines):
        p = etree.SubElement(
            sec,
            f"{{{NS_HP}}}p",
            id=str(idx),
            paraPrIDRef="0",
            styleIDRef="0",
            pageBreak="0",
            columnBreak="0",
            merged="0",
        )
        run = etree.SubElement(p, f"{{{NS_HP}}}run", charPrIDRef="0")
        if idx == 0:
            sec_pr = etree.SubElement(
                run,
                f"{{{NS_HP}}}secPr",
                id="",
                textDirection="HORIZONTAL",
                spaceColumns="1134",
                tabStop="8000",
                outlineShapeIDRef="1",
                memoShapeIDRef="0",
                textVerticalWidthHead="0",
                masterPageCnt="0",
            )
            etree.SubElement(
                sec_pr,
                f"{{{NS_HP}}}pagePr",
                landscape="WIDELY",
                width="59528",
                height="84186",
                gutterType="LEFT_ONLY",
            )
        t = etree.SubElement(run, f"{{{NS_HP}}}t")
        t.text = _sanitize_xml_text(raw_ln)

    sec_bytes = etree.tostring(sec, xml_declaration=True, encoding="UTF-8", standalone=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w") as zf:
        zf.writestr("mimetype", _MINIMAL_MIMETYPE.encode("ascii"), compress_type=zipfile.ZIP_STORED)
        zf.writestr("version.xml", _MINIMAL_VERSION_XML.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("META-INF/container.xml", _MINIMAL_CONTAINER_XML.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("META-INF/manifest.xml", _MINIMAL_MANIFEST_XML.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/content.hpf", _MINIMAL_CONTENT_HPF.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/header.xml", _MINIMAL_HEADER_XML.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/section0.xml", sec_bytes, compress_type=zipfile.ZIP_DEFLATED)
    return output_path


@dataclass(slots=True)
class PlannedSegmentOp:
    """One concrete edit operation mapped to a single original HWPX paragraph."""

    issue: SpellIssue
    section_name: str
    para_uid: int
    orig_para_text: str
    orig_dup_rank: int
    char_start: int
    char_end: int
    original_fragment: str
    replacement_fragment: str
    use_track: bool
    memo_text: str = ""
    location: str = ""


def _build_memo_body(issue: SpellIssue, side_note: str = "") -> str:
    has_repl = bool(issue.selected_replacement)
    orig_disp = issue.display_original or issue.original_word
    if has_repl:
        repl_label = "공백 1칸" if issue.selected_replacement == " " else issue.selected_replacement
        header = "[페이지 연결 오탈자]" if issue.is_stitched_boundary else "[오탈자 점검]"
        body = f"{header} '{orig_disp}' → '{repl_label}'\n유형: {issue.category or issue.kind.value}"
        if side_note:
            body += f"\n연결 안내: {side_note}"
        if issue.help_text:
            body += f"\n도움말: {issue.help_text[:180]}"
        return body
    header = "[페이지 연결 오탈자 의심 · 대치어 없음]" if issue.is_stitched_boundary else "[오탈자 의심 · 대치어 없음]"
    body = (
        f"{header}\n원문: '{orig_disp}'\n"
        f"유형: {issue.category or '맞춤법 오류'}\n"
        "안내: 대치어가 제시되지 않은 오류입니다. 직접 확인 후 수정하세요."
    )
    if side_note:
        body += f"\n연결 안내: {side_note}"
    return body


def plan_issue_apply_ops(issue: SpellIssue, mark_mode: MarkMode) -> list[PlannedSegmentOp]:
    """Translate a reviewed `SpellIssue` into 1..N exact original-paragraph edit operations.

    For boundary-straddling issues (e.g. `풀│엇다` -> `풀었다`):
    - If `HYBRID` and ONLY one fragment mutated (e.g. prefix `'풀'` unchanged -> `'엇다'->'었다'`,
      or suffix `'춤법'` unchanged -> `'맟'->'맞'`), emit a SINGLE native Track Change on the mutated side!
    - If BOTH fragments mutated across the boundary (e.g. `'되│었' -> '됐'`) or `HIGHLIGHT_MEMO` / no replacement,
      emit paired Highlight+Memo ops on BOTH fragments with cross-referenced memos!
    """
    has_repl = bool(issue.selected_replacement)
    want_track = mark_mode == MarkMode.HYBRID and has_repl

    targets = issue.segment_targets or []

    # Case 1: Single-segment or non-stitched issue
    if len(targets) <= 1:
        if targets:
            t0 = targets[0]
            return [
                PlannedSegmentOp(
                    issue=issue,
                    section_name=str(t0.get("section_name", issue.section_name)),
                    para_uid=int(t0.get("para_uid", issue.para_uid)),
                    orig_para_text=str(t0.get("orig_para_text", issue.staged_para_text)),
                    orig_dup_rank=int(t0.get("orig_dup_rank", issue.staged_para_dup_rank)),
                    char_start=int(t0.get("char_start", issue.char_start)),
                    char_end=int(t0.get("char_end", issue.char_end)),
                    original_fragment=str(t0.get("fragment_text", issue.original_word)),
                    replacement_fragment=issue.selected_replacement,
                    use_track=want_track,
                    memo_text="" if want_track else _build_memo_body(issue),
                    location=str(t0.get("location", issue.student_hint)),
                )
            ]
        return [
            PlannedSegmentOp(
                issue=issue,
                section_name=issue.section_name,
                para_uid=issue.para_uid,
                orig_para_text=issue.staged_para_text,
                orig_dup_rank=issue.staged_para_dup_rank,
                char_start=issue.char_start,
                char_end=issue.char_end,
                original_fragment=issue.original_word,
                replacement_fragment=issue.selected_replacement,
                use_track=want_track,
                memo_text="" if want_track else _build_memo_body(issue),
                location=issue.student_hint,
            )
        ]

    # Case 2: Straddles a page-split boundary (2+ segments)
    if want_track and len(targets) == 2:
        t_left, t_right = targets[0], targets[1]
        left_frag = str(t_left.get("fragment_text", ""))
        right_frag = str(t_right.get("fragment_text", ""))
        repl = issue.selected_replacement
        glue = str(t_left.get("glue_after", ""))

        # Check if ONLY right fragment changed (left_frag + glue preserved verbatim at start of repl)
        left_prefix = left_frag + glue
        if left_prefix and repl.startswith(left_prefix):
            new_right = repl[len(left_prefix):]
            if new_right and new_right != right_frag:
                return [
                    PlannedSegmentOp(
                        issue=issue,
                        section_name=str(t_right.get("section_name", "")),
                        para_uid=int(t_right.get("para_uid", -1)),
                        orig_para_text=str(t_right.get("orig_para_text", "")),
                        orig_dup_rank=int(t_right.get("orig_dup_rank", 0)),
                        char_start=int(t_right.get("char_start", -1)),
                        char_end=int(t_right.get("char_end", -1)),
                        original_fragment=right_frag,
                        replacement_fragment=new_right,
                        use_track=True,
                        location=str(t_right.get("location", issue.student_hint)),
                    )
                ]

        # Check if ONLY left fragment changed (glue + right_frag preserved verbatim at end of repl)
        right_suffix = glue + right_frag
        if right_suffix and repl.endswith(right_suffix):
            new_left = repl[: len(repl) - len(right_suffix)]
            if new_left and new_left != left_frag:
                return [
                    PlannedSegmentOp(
                        issue=issue,
                        section_name=str(t_left.get("section_name", "")),
                        para_uid=int(t_left.get("para_uid", -1)),
                        orig_para_text=str(t_left.get("orig_para_text", "")),
                        orig_dup_rank=int(t_left.get("orig_dup_rank", 0)),
                        char_start=int(t_left.get("char_start", -1)),
                        char_end=int(t_left.get("char_end", -1)),
                        original_fragment=left_frag,
                        replacement_fragment=new_left,
                        use_track=True,
                        location=str(t_left.get("location", issue.student_hint)),
                    )
                ]

    # Fallback (both fragments changed OR HIGHLIGHT_MEMO OR no replacement): Highlight+Memo on EVERY fragment!
    ops: list[PlannedSegmentOp] = []
    for idx_t, t in enumerate(targets):
        frag = str(t.get("fragment_text", ""))
        if not frag:
            continue
        if idx_t == 0:
            note = "다음 페이지 시작 조각과 이어져 검출됨"
        elif idx_t == len(targets) - 1:
            note = "이전 페이지 끝 조각과 이어져 검출됨"
        else:
            note = "이전·다음 페이지 조각과 이어져 검출됨"
        ops.append(
            PlannedSegmentOp(
                issue=issue,
                section_name=str(t.get("section_name", "")),
                para_uid=int(t.get("para_uid", -1)),
                orig_para_text=str(t.get("orig_para_text", "")),
                orig_dup_rank=int(t.get("orig_dup_rank", 0)),
                char_start=int(t.get("char_start", -1)),
                char_end=int(t.get("char_end", -1)),
                original_fragment=frag,
                replacement_fragment="",
                use_track=False,
                memo_text=_build_memo_body(issue, side_note=note),
                location=str(t.get("location", issue.student_hint)),
            )
        )
    return ops


def _localname(el: etree._Element) -> str:
    tag = el.tag
    if not isinstance(tag, str):
        return ""
    idx = tag.rfind("}")
    return tag[idx + 1:] if idx >= 0 else tag


def _ensure_header_track_change_setup(hdr_root: etree._Element) -> tuple[etree._Element, int, int]:
    """Ensure `<hh:trackChangeAuthors>` and `<hh:trackChanges>` exist in header.xml.

    Returns `(track_changes_el, author_id, next_tc_id)`.
    """
    ref_list = None
    for ch in hdr_root:
        if _localname(ch) == "refList":
            ref_list = ch
            break
    if ref_list is None:
        ref_list = etree.SubElement(hdr_root, f"{{{NS_HH}}}refList")

    authors_el = None
    tcs_el = None
    for ch in ref_list:
        ln = _localname(ch)
        if ln == "trackChangeAuthors":
            authors_el = ch
        elif ln == "trackChanges":
            tcs_el = ch

    if authors_el is None:
        authors_el = etree.SubElement(ref_list, f"{{{NS_HH}}}trackChangeAuthors", itemCnt="0")
    existing_author_ids = [int(el.get("id", "0")) for el in authors_el if _localname(el) == "trackChangeAuthor"]
    author_id = None
    for el in authors_el:
        if _localname(el) == "trackChangeAuthor" and el.get("name") == "오탈자점검기":
            author_id = int(el.get("id", "1"))
            break
    if author_id is None:
        author_id = max(existing_author_ids, default=0) + 1
        etree.SubElement(
            authors_el,
            f"{{{NS_HH}}}trackChangeAuthor",
            id=str(author_id),
            name="오탈자점검기",
            mark="1",
        )
        authors_el.set("itemCnt", str(len(authors_el)))

    if tcs_el is None:
        tcs_el = etree.SubElement(ref_list, f"{{{NS_HH}}}trackChanges", itemCnt="0")
    existing_tc_ids = [int(el.get("id", "0")) for el in tcs_el if _localname(el) == "trackChange"]
    next_tc_id = max(existing_tc_ids, default=0) + 1

    # Ensure trackChangeConfig exists
    has_cfg = any(_localname(ch) in ("trackchageConfig", "trackChangeConfig") for ch in hdr_root)
    if not has_cfg:
        etree.SubElement(hdr_root, f"{{{NS_HH}}}trackchageConfig", flags="56")

    return tcs_el, author_id, next_tc_id


def _ensure_header_memo_property(hdr_root: etree._Element) -> str:
    """Ensure `<hh:memoProperties>` has at least one valid `<hh:memoPr>` and return its id."""
    ref_list = None
    for ch in hdr_root:
        if _localname(ch) == "refList":
            ref_list = ch
            break
    if ref_list is None:
        ref_list = etree.SubElement(hdr_root, f"{{{NS_HH}}}refList")

    memo_props = None
    for ch in ref_list:
        if _localname(ch) == "memoProperties":
            memo_props = ch
            break
    if memo_props is None:
        memo_props = etree.SubElement(ref_list, f"{{{NS_HH}}}memoProperties", itemCnt="1")
        etree.SubElement(
            memo_props,
            f"{{{NS_HH}}}memoPr",
            id="1",
            width="14400",
            lineWidth="0.12 mm",
            lineType="SOLID",
            lineColor="#C8C8C8",
            fillColor="#FFF9C4",
            activeColor="#FFEE58",
            memoType="NORMAL",
        )
        return "1"
    for ch in memo_props:
        if _localname(ch) == "memoPr":
            return str(ch.get("id", "1"))
    etree.SubElement(
        memo_props,
        f"{{{NS_HH}}}memoPr",
        id="1",
        width="14400",
        lineWidth="0.12 mm",
        lineType="SOLID",
        lineColor="#C8C8C8",
        fillColor="#FFF9C4",
        activeColor="#FFEE58",
        memoType="NORMAL",
    )
    memo_props.set("itemCnt", str(len(memo_props)))
    return "1"


def _collect_text_pieces(p_el: etree._Element) -> list[dict]:
    """Collect active (non-deleted) text pieces across `<hp:run>/<hp:t>` inside one `<hp:p>`.

    Each entry maps a slice of the paragraph's raw concatenated text to either:
      - `kind='text'` on `node` (`<hp:t>.text`)
      - `kind='tail'` on `node` (tail of child element inside `<hp:t>`)
    """
    pieces: list[dict] = []
    in_delete = False
    offset = 0
    for run in p_el:
        if _localname(run) != "run":
            continue
        for child in run:
            if _localname(child) != "t":
                continue
            if child.text and not in_delete:
                s = child.text
                pieces.append({
                    "run": run,
                    "t": child,
                    "node": child,
                    "kind": "text",
                    "text": s,
                    "start": offset,
                    "end": offset + len(s),
                })
                offset += len(s)
            for sub in list(child):
                slname = _localname(sub)
                if slname == "deleteBegin":
                    in_delete = True
                elif slname == "deleteEnd":
                    in_delete = False
                elif slname in ("tab", "lineBreak") and not in_delete:
                    # Virtual space for tab/lineBreak so offsets align with parser
                    pieces.append({
                        "run": run,
                        "t": child,
                        "node": sub,
                        "kind": "virtual_space",
                        "text": " ",
                        "start": offset,
                        "end": offset + 1,
                    })
                    offset += 1
                if sub.tail and not in_delete:
                    s = sub.tail
                    pieces.append({
                        "run": run,
                        "t": child,
                        "node": sub,
                        "kind": "tail",
                        "text": s,
                        "start": offset,
                        "end": offset + len(s),
                    })
                    offset += len(s)
    return pieces


def _locate_span_in_raw_para(
    raw_text: str,
    target_word: str,
    hint_start: int,
    already_used_spans: list[tuple[int, int]],
) -> tuple[int, int] | None:
    """Find exact [start, end) of `target_word` inside `raw_text`, respecting `hint_start` and non-overlap."""
    if not raw_text or not target_word:
        return None
    matches = [m.start() for m in re.finditer(re.escape(target_word), raw_text)]
    if not matches:
        # Try normalized whitespace comparison if exact raw match didn't hit
        norm_target = normalize_hwp_preserve_spaces(target_word)
        if norm_target and norm_target != target_word:
            matches = [m.start() for m in re.finditer(re.escape(norm_target), raw_text)]
            target_word = norm_target
    if not matches:
        return None

    def _overlaps(s: int, e: int) -> bool:
        return any(s < ue and e > us for us, ue in already_used_spans)

    free = [s for s in matches if not _overlaps(s, s + len(target_word))]
    if not free:
        return None
    if hint_start >= 0:
        best_s = min(free, key=lambda s: abs(s - hint_start))
    else:
        best_s = free[0]
    return best_s, best_s + len(target_word)


def _insert_inline_nodes_at_piece_slice(
    piece: dict,
    rel_start: int,
    rel_end: int,
    new_nodes: list[etree._Element],
    after_text: str,
) -> None:
    """Replace `piece['text'][rel_start:rel_end]` inside `<hp:t>` with `new_nodes` followed by `after_text`."""
    full_txt = piece["text"]
    before_txt = full_txt[:rel_start]
    t_el: etree._Element = piece["t"]
    node: etree._Element = piece["node"]

    if piece["kind"] == "text":
        t_el.text = before_txt
        insert_pos = 0
        for nd in new_nodes:
            t_el.insert(insert_pos, nd)
            insert_pos += 1
        if new_nodes:
            new_nodes[-1].tail = (new_nodes[-1].tail or "") + after_text
    else:
        # piece['kind'] == 'tail' of `node` inside `t_el`
        node.tail = before_txt
        parent = node.getparent()
        assert parent is not None
        idx = list(parent).index(node) + 1
        for nd in new_nodes:
            parent.insert(idx, nd)
            idx += 1
        if new_nodes:
            new_nodes[-1].tail = (new_nodes[-1].tail or "") + after_text


def _apply_single_xml_edit(
    p_el: etree._Element,
    span_start: int,
    span_end: int,
    orig_word: str,
    replacement: str,
    use_track: bool,
    memo_text: str,
    tcs_el: etree._Element | None,
    author_id: int,
    id_counter: list[int],
    memo_pr_id: str,
    iso_now: str,
    markpen_color: str = "#FFFF00",
) -> bool:
    """Inject TrackChange or MarkPen(+Memo) directly into `<hp:p>` at `[span_start, span_end)`."""
    pieces = _collect_text_pieces(p_el)
    if not pieces:
        return False

    # Find overlapping text pieces (most edits lie inside a single `<hp:t>` piece)
    overlapping = [pc for pc in pieces if pc["start"] < span_end and pc["end"] > span_start and pc["kind"] != "virtual_space"]
    if not overlapping:
        return False

    # Single-piece fast path (99%+ of school record text edits)
    if len(overlapping) == 1:
        pc = overlapping[0]
        rel_s = max(0, span_start - pc["start"])
        rel_e = min(len(pc["text"]), span_end - pc["start"])
        matched_slice = pc["text"][rel_s:rel_e]
        after_txt = pc["text"][rel_e:]

        if use_track and tcs_el is not None:
            tc_del_id = id_counter[0]
            id_counter[0] += 1
            tc_ins_id = id_counter[0]
            id_counter[0] += 1
            mark_del_id = id_counter[1]
            id_counter[1] += 1
            mark_ins_id = id_counter[1]
            id_counter[1] += 1

            etree.SubElement(
                tcs_el,
                f"{{{NS_HH}}}trackChange",
                id=str(tc_del_id),
                type="Delete",
                date=iso_now,
                authorID=str(author_id),
                hide="0",
            )
            etree.SubElement(
                tcs_el,
                f"{{{NS_HH}}}trackChange",
                id=str(tc_ins_id),
                type="Insert",
                date=iso_now,
                authorID=str(author_id),
                hide="0",
            )
            tcs_el.set("itemCnt", str(len(tcs_el)))

            del_b = etree.Element(f"{{{NS_HP}}}deleteBegin", Id=str(mark_del_id), TcId=str(tc_del_id), paraend="0")
            del_b.tail = matched_slice
            del_e = etree.Element(f"{{{NS_HP}}}deleteEnd", Id=str(mark_del_id), TcId=str(tc_del_id), paraend="0")
            ins_b = etree.Element(f"{{{NS_HP}}}insertBegin", Id=str(mark_ins_id), TcId=str(tc_ins_id), paraend="0")
            ins_b.tail = _sanitize_xml_text(replacement)
            ins_e = etree.Element(f"{{{NS_HP}}}insertEnd", Id=str(mark_ins_id), TcId=str(tc_ins_id), paraend="0")

            _insert_inline_nodes_at_piece_slice(pc, rel_s, rel_e, [del_b, del_e, ins_b, ins_e], after_txt)
            return True

        # Highlight (MarkPen) + optional Memo
        mp_b = etree.Element(f"{{{NS_HP}}}markpenBegin", color=markpen_color)
        mp_b.tail = matched_slice
        mp_e = etree.Element(f"{{{NS_HP}}}markpenEnd")
        _insert_inline_nodes_at_piece_slice(pc, rel_s, rel_e, [mp_b, mp_e], after_txt)

        if memo_text:
            _append_memo_after_run(p_el, pc["run"], memo_text, id_counter, memo_pr_id, iso_now)
        return True

    # Multi-piece span (word split across two adjacent `<hp:run>` elements in XML)
    first_pc = overlapping[0]
    last_pc = overlapping[-1]
    if use_track and tcs_el is not None:
        # Collapse matched multi-run text into first piece's position and delete remainder from trailing pieces
        full_matched = "".join(
            pc["text"][max(0, span_start - pc["start"]): min(len(pc["text"]), span_end - pc["start"])]
            for pc in overlapping
        )
        # Trim trailing pieces first (reverse order so indices stay valid)
        for pc in reversed(overlapping[1:]):
            r_s = max(0, span_start - pc["start"])
            r_e = min(len(pc["text"]), span_end - pc["start"])
            remaining = pc["text"][:r_s] + pc["text"][r_e:]
            if pc["kind"] == "text":
                pc["t"].text = remaining
            else:
                pc["node"].tail = remaining

        rel_s0 = max(0, span_start - first_pc["start"])
        rel_e0 = min(len(first_pc["text"]), span_end - first_pc["start"])
        after0 = first_pc["text"][rel_e0:]

        tc_del_id = id_counter[0]
        id_counter[0] += 1
        tc_ins_id = id_counter[0]
        id_counter[0] += 1
        mark_del_id = id_counter[1]
        id_counter[1] += 1
        mark_ins_id = id_counter[1]
        id_counter[1] += 1

        etree.SubElement(tcs_el, f"{{{NS_HH}}}trackChange", id=str(tc_del_id), type="Delete", date=iso_now, authorID=str(author_id), hide="0")
        etree.SubElement(tcs_el, f"{{{NS_HH}}}trackChange", id=str(tc_ins_id), type="Insert", date=iso_now, authorID=str(author_id), hide="0")
        tcs_el.set("itemCnt", str(len(tcs_el)))

        del_b = etree.Element(f"{{{NS_HP}}}deleteBegin", Id=str(mark_del_id), TcId=str(tc_del_id), paraend="0")
        del_b.tail = full_matched
        del_e = etree.Element(f"{{{NS_HP}}}deleteEnd", Id=str(mark_del_id), TcId=str(tc_del_id), paraend="0")
        ins_b = etree.Element(f"{{{NS_HP}}}insertBegin", Id=str(mark_ins_id), TcId=str(tc_ins_id), paraend="0")
        ins_b.tail = _sanitize_xml_text(replacement)
        ins_e = etree.Element(f"{{{NS_HP}}}insertEnd", Id=str(mark_ins_id), TcId=str(tc_ins_id), paraend="0")
        _insert_inline_nodes_at_piece_slice(first_pc, rel_s0, rel_e0, [del_b, del_e, ins_b, ins_e], after0)
        return True

    # Multi-piece Highlight + Memo: highlight each overlapping slice
    for pc in reversed(overlapping):
        r_s = max(0, span_start - pc["start"])
        r_e = min(len(pc["text"]), span_end - pc["start"])
        sl = pc["text"][r_s:r_e]
        after = pc["text"][r_e:]
        mp_b = etree.Element(f"{{{NS_HP}}}markpenBegin", color=markpen_color)
        mp_b.tail = sl
        mp_e = etree.Element(f"{{{NS_HP}}}markpenEnd")
        _insert_inline_nodes_at_piece_slice(pc, r_s, r_e, [mp_b, mp_e], after)
    if memo_text:
        _append_memo_after_run(p_el, last_pc["run"], memo_text, id_counter, memo_pr_id, iso_now)
    return True


def _append_memo_after_run(
    p_el: etree._Element,
    anchor_run: etree._Element,
    memo_text: str,
    id_counter: list[int],
    memo_pr_id: str,
    iso_now: str,
) -> None:
    """Attach a Hancom OWPML MEMO field right after `anchor_run`."""
    begin_id = str(id_counter[2])
    id_counter[2] += 1
    field_id = str(id_counter[2])
    id_counter[2] += 1

    char_pr = anchor_run.get("charPrIDRef", "0")
    memo_run = etree.Element(f"{{{NS_HP}}}run", charPrIDRef=char_pr)

    ctrl_begin = etree.SubElement(memo_run, f"{{{NS_HP}}}ctrl")
    fb = etree.SubElement(
        ctrl_begin,
        f"{{{NS_HP}}}fieldBegin",
        id=begin_id,
        type="MEMO",
        name="",
        editable="1",
        dirty="0",
        zorder="-1",
        fieldid=field_id,
    )
    params = etree.SubElement(fb, f"{{{NS_HP}}}parameters", cnt="3", name="")
    p1 = etree.SubElement(params, f"{{{NS_HP}}}integerParam", name="MemoShapeID")
    p1.text = memo_pr_id
    p2 = etree.SubElement(params, f"{{{NS_HP}}}stringParam", name="Author")
    p2.text = "오탈자점검기"
    p3 = etree.SubElement(params, f"{{{NS_HP}}}stringParam", name="CreateDateTime")
    p3.text = iso_now

    sub = etree.SubElement(
        fb,
        f"{{{NS_HP}}}subList",
        id="",
        textDirection="HORIZONTAL",
        lineWrap="BREAK",
        vertAlign="TOP",
        linkListIDRef="0",
        linkListNextIDRef="0",
        textWidth="0",
        textHeight="0",
        hasTextRef="0",
        hasNumRef="0",
    )
    for line_idx, mline in enumerate(_sanitize_xml_text(memo_text).splitlines() or [""]):
        mp = etree.SubElement(
            sub,
            f"{{{NS_HP}}}p",
            id=str(line_idx),
            paraPrIDRef="0",
            styleIDRef="0",
            pageBreak="0",
            columnBreak="0",
            merged="0",
        )
        mr = etree.SubElement(mp, f"{{{NS_HP}}}run", charPrIDRef="0")
        mt = etree.SubElement(mr, f"{{{NS_HP}}}t")
        mt.text = mline

    ctrl_end = etree.SubElement(memo_run, f"{{{NS_HP}}}ctrl")
    etree.SubElement(ctrl_end, f"{{{NS_HP}}}fieldEnd", beginIDRef=begin_id, fieldid=field_id)

    siblings = list(p_el)
    try:
        idx = siblings.index(anchor_run) + 1
    except ValueError:
        idx = len(siblings)
    p_el.insert(idx, memo_run)


def iter_document_paragraphs(sec_root: etree._Element) -> list[etree._Element]:
    """Return document `<hp:p>` elements in deterministic tree order, EXCLUDING `<hp:p>` inside `<hp:fieldBegin>`
    (such as MEMO bodies). Shared by both `hwpx_parser` and `hwpx_writer` so inserting memos NEVER shifts `para_uid`!
    """
    out: list[etree._Element] = []

    def _walk(node: etree._Element) -> None:
        for ch in node:
            ln = _localname(ch)
            if ln == "fieldBegin":
                continue
            if ln == "p":
                out.append(ch)
            _walk(ch)

    _walk(sec_root)
    return out


def _index_section_paragraphs(sec_root: etree._Element) -> list[etree._Element]:
    """Return all document `<hp:p>` elements in tree order (matching `para_uid` assigned by hwpx_parser)."""
    return iter_document_paragraphs(sec_root)


def _scan_max_inline_ids(sec_roots: dict[str, etree._Element]) -> tuple[int, int]:
    """Return `(next_inline_mark_id, next_field_id)` safely above all existing IDs in section XMLs."""
    max_mark_id = 1000
    max_field_id = 200000
    for root in sec_roots.values():
        for el in root.iter():
            ln = _localname(el)
            if ln in ("deleteBegin", "deleteEnd", "insertBegin", "insertEnd"):
                try:
                    v = int(el.get("Id", "0") or 0)
                    if v >= max_mark_id:
                        max_mark_id = v + 10
                except ValueError:
                    pass
            elif ln == "fieldBegin":
                for attr in ("id", "fieldid"):
                    try:
                        v = int(el.get(attr, "0") or 0)
                        if v >= max_field_id:
                            max_field_id = v + 10
                    except ValueError:
                        pass
    return max_mark_id, max_field_id


def _raw_para_text(p_el: etree._Element) -> str:
    return "".join(pc["text"] for pc in _collect_text_pieces(p_el))


def apply_issues_to_hwpx_xml(
    working_hwpx: Path,
    issues: list[SpellIssue],
    options: CheckOptions,
    progress_cb: ProgressCallback | None = None,
) -> list[str]:
    """Apply ONLY teacher-checked issues directly into an HWPX archive via pure OWPML XML editing.

    Works on ALL PCs regardless of Hancom version or COM registration!
    """
    warnings: list[str] = []

    def emit(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    emit(15, "HWPX 문서 구조(XML) 로드 중...")
    with zipfile.ZipFile(working_hwpx, "r") as zf:
        zip_entries: list[tuple[zipfile.ZipInfo, bytes]] = [
            (info, zf.read(info.filename)) for info in zf.infolist()
        ]

    entry_map: dict[str, bytes] = {info.filename: data for info, data in zip_entries}
    if "Contents/header.xml" not in entry_map:
        raise RuntimeError(f"유효한 HWPX 파일이 아닙니다 (header.xml 누락): {working_hwpx}")

    hdr_root = etree.fromstring(entry_map["Contents/header.xml"])
    section_names = sorted(
        n for n in entry_map if re.match(r"^Contents/section\d+\.xml$", n, re.IGNORECASE)
    )
    sec_roots: dict[str, etree._Element] = {
        n: etree.fromstring(entry_map[n]) for n in section_names
    }
    sec_paras: dict[str, list[etree._Element]] = {
        n: _index_section_paragraphs(root) for n, root in sec_roots.items()
    }

    # Build text -> [(section_name, para_uid)] index for fallback resolution when para_uid is unset
    para_text_index: dict[str, list[tuple[str, int]]] = {}
    for sn, plist in sec_paras.items():
        for uid, p_el in enumerate(plist):
            norm = normalize_hwp_token(_raw_para_text(p_el))
            if norm:
                para_text_index.setdefault(norm, []).append((sn, uid))

    # Classify checked vs skipped & expand to concrete segment operations (reset stale actions on re-apply!)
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

    all_ops: list[PlannedSegmentOp] = []
    for item in selected_issues:
        all_ops.extend(plan_issue_apply_ops(item, options.mark_mode))

    # Resolve concrete (section_name, para_uid) for every op BEFORE mutating XML
    resolved_ops: list[tuple[str, int, PlannedSegmentOp]] = []
    for op in all_ops:
        sn = op.section_name
        uid = op.para_uid
        if sn in sec_paras and 0 <= uid < len(sec_paras[sn]):
            resolved_ops.append((sn, uid, op))
            continue
        # Fallback by exact normalized paragraph text + dup_rank
        clean_p = normalize_hwp_token(op.orig_para_text)
        cands = para_text_index.get(clean_p, [])
        if cands:
            pick = cands[op.orig_dup_rank] if op.orig_dup_rank < len(cands) else cands[-1]
            resolved_ops.append((pick[0], pick[1], op))
            continue
        # Last-resort substring search across sections
        found_target: tuple[str, int] | None = None
        needle = op.original_fragment
        for s_name, plist in sec_paras.items():
            for p_u, p_el in enumerate(plist):
                if needle and needle in _raw_para_text(p_el):
                    found_target = (s_name, p_u)
                    break
            if found_target is not None:
                break
        if found_target is not None:
            resolved_ops.append((found_target[0], found_target[1], op))
        else:
            warnings.append(f"위치 매칭 실패 (리포트에 기록됨): '{op.original_fragment}'")
            op.issue.action = IssueAction.REPORT_ONLY

    # Sort descending by char_start inside each (section_name, para_uid) so right-to-left XML edits never shift earlier offsets!
    resolved_ops.sort(
        key=lambda tup: (tup[0], tup[1], -(tup[2].char_start if tup[2].char_start >= 0 else 0), tup[2].issue.index)
    )

    any_track = any(op.use_track for _, _, op in resolved_ops)
    any_memo = any((not op.use_track) and bool(op.memo_text) for _, _, op in resolved_ops)
    tcs_el = None
    author_id = 1
    next_tc_id = 1
    if any_track:
        tcs_el, author_id, next_tc_id = _ensure_header_track_change_setup(hdr_root)
    memo_pr_id = _ensure_header_memo_property(hdr_root) if any_memo else "1"

    # [next_tc_id, next_inline_mark_id, next_field_id] — scanned from existing XML so IDs never collide!
    next_mark_id, next_field_id = _scan_max_inline_ids(sec_roots)
    id_counter = [next_tc_id, next_mark_id, next_field_id]
    iso_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    applied_spans_by_para: dict[tuple[str, int], list[tuple[int, int]]] = {}
    issue_outcome: dict[int, list[IssueAction]] = {}

    total = len(resolved_ops)
    for idx, (sn, uid, op) in enumerate(resolved_ops, start=1):
        emit(20 + int(70 * idx / max(1, total)), f"XML 수정 반영 중 ({idx}/{total}): '{op.original_fragment}'")
        p_el = sec_paras[sn][uid]
        raw_txt = _raw_para_text(p_el)
        used = applied_spans_by_para.setdefault((sn, uid), [])

        span = _locate_span_in_raw_para(raw_txt, op.original_fragment, op.char_start, used)
        if span is None:
            warnings.append(f"문단 내 오프셋 매칭 실패 (리포트에 기록됨): '{op.original_fragment}'")
            issue_outcome.setdefault(id(op.issue), []).append(IssueAction.REPORT_ONLY)
            continue

        s_pos, e_pos = span
        ok = _apply_single_xml_edit(
            p_el=p_el,
            span_start=s_pos,
            span_end=e_pos,
            orig_word=op.original_fragment,
            replacement=op.replacement_fragment,
            use_track=op.use_track,
            memo_text=op.memo_text,
            tcs_el=tcs_el,
            author_id=author_id,
            id_counter=id_counter,
            memo_pr_id=memo_pr_id,
            iso_now=iso_now,
        )
        if ok:
            used.append((s_pos, e_pos))
            if op.use_track:
                issue_outcome.setdefault(id(op.issue), []).append(IssueAction.TRACK_CHANGED)
            else:
                op.issue.memo_attached = bool(op.memo_text)
                issue_outcome.setdefault(id(op.issue), []).append(IssueAction.HIGHLIGHT_MEMO)
        else:
            warnings.append(f"XML 노드 기록 실패 (리포트에 기록됨): '{op.original_fragment}'")
            issue_outcome.setdefault(id(op.issue), []).append(IssueAction.REPORT_ONLY)

    # Finalize per-issue action cleanly
    for item in selected_issues:
        outcomes = issue_outcome.get(id(item), [])
        if IssueAction.TRACK_CHANGED in outcomes:
            item.action = IssueAction.TRACK_CHANGED
        elif IssueAction.HIGHLIGHT_MEMO in outcomes:
            item.action = IssueAction.HIGHLIGHT_MEMO
        elif item.action == IssueAction.PENDING:
            item.action = IssueAction.REPORT_ONLY

    emit(93, "수정표시가 반영된 HWPX 아카이브 저장 중...")
    updated_bytes: dict[str, bytes] = {
        "Contents/header.xml": etree.tostring(hdr_root, xml_declaration=True, encoding="UTF-8", standalone=True)
    }
    for sn, root in sec_roots.items():
        updated_bytes[sn] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

    tmp_out = working_hwpx.with_suffix(".hwpx.tmp")
    with zipfile.ZipFile(tmp_out, "w") as zout:
        for info, orig_data in zip_entries:
            data = updated_bytes.get(info.filename, orig_data)
            new_info = copy.copy(info)
            if info.filename == "mimetype":
                new_info.compress_type = zipfile.ZIP_STORED
            zout.writestr(new_info, data)
    tmp_out.replace(working_hwpx)
    return warnings


def apply_rule_issues_to_hwpx_xml(
    working_hwpx: Path,
    rule_issues: list[LocalRuleIssue],
    progress_cb: ProgressCallback | None = None,
) -> list[str]:
    """Mark teacher-checked NEIS guideline/officer/structural issues directly into HWPX as color-coded
    Highlight (MarkPen) + Memo WITHOUT mutating a single character of original text!
    """
    # Reset stale actions on re-apply so unchecked rules NEVER keep old HIGHLIGHT_MEMO status!
    for r in rule_issues:
        r.action = IssueAction.PENDING if (r.selected and r.matched_text) else IssueAction.USER_SKIPPED

    selected_rules = [r for r in rule_issues if r.selected and r.matched_text]
    if not selected_rules:
        return []

    warnings: list[str] = []

    def emit(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    with zipfile.ZipFile(working_hwpx, "r") as zf:
        zip_entries: list[tuple[zipfile.ZipInfo, bytes]] = [
            (info, zf.read(info.filename)) for info in zf.infolist()
        ]

    entry_map: dict[str, bytes] = {info.filename: data for info, data in zip_entries}
    if "Contents/header.xml" not in entry_map:
        return [f"기재요령 표시 생략: 유효한 HWPX 헤더가 없습니다 ({working_hwpx.name})."]

    hdr_root = etree.fromstring(entry_map["Contents/header.xml"])
    section_names = sorted(
        n for n in entry_map if re.match(r"^Contents/section\d+\.xml$", n, re.IGNORECASE)
    )
    sec_roots: dict[str, etree._Element] = {
        n: etree.fromstring(entry_map[n]) for n in section_names
    }
    sec_paras: dict[str, list[etree._Element]] = {
        n: _index_section_paragraphs(root) for n, root in sec_roots.items()
    }

    # Build text -> [(section_name, para_uid)] fallback index
    para_text_index: dict[str, list[tuple[str, int]]] = {}
    for sn, plist in sec_paras.items():
        for uid, p_el in enumerate(plist):
            norm = normalize_hwp_token(_raw_para_text(p_el))
            if norm:
                para_text_index.setdefault(norm, []).append((sn, uid))

    # Avoid field ID collisions with existing memos/track-changes in section XMLs
    next_mark_id, next_field_id = _scan_max_inline_ids(sec_roots)
    memo_pr_id = _ensure_header_memo_property(hdr_root)
    id_counter = [1, max(5000, next_mark_id), max(300000, next_field_id)]
    iso_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _resolve_one_target(
        sn: str,
        uid: int,
        orig_para_text: str,
        orig_dup_rank: int,
        needle: str,
    ) -> tuple[str, int] | None:
        # 1) Direct para_uid lookup WITH defensive text verification (protects against COM SaveAs reflow!)
        if sn in sec_paras and 0 <= uid < len(sec_paras[sn]):
            cand_raw = _raw_para_text(sec_paras[sn][uid])
            if not needle or needle in cand_raw:
                return (sn, uid)
            if orig_para_text and normalize_hwp_token(cand_raw) == normalize_hwp_token(orig_para_text):
                return (sn, uid)
        # 2) Exact normalized paragraph text + dup_rank fallback
        clean_p = normalize_hwp_token(orig_para_text)
        cands = para_text_index.get(clean_p, []) if clean_p else []
        if cands:
            pick = cands[orig_dup_rank] if orig_dup_rank < len(cands) else cands[-1]
            return pick
        # 3) Last-resort substring search across sections
        if needle:
            for s_name, plist in sec_paras.items():
                for p_u, p_el in enumerate(plist):
                    if needle in _raw_para_text(p_el):
                        return (s_name, p_u)
        return None

    # Resolve target paragraphs for each selected rule issue (supports multi-segment stitched rules!)
    resolved: list[tuple[str, int, str, int, LocalRuleIssue]] = []
    for r in selected_rules:
        if r.segment_targets:
            any_t = False
            for t in r.segment_targets:
                frag = str(t.get("fragment_text", "") or r.matched_text)
                if not frag:
                    continue
                hit = _resolve_one_target(
                    str(t.get("section_name", r.section_name)),
                    int(t.get("para_uid", -1)),
                    str(t.get("orig_para_text", "")),
                    int(t.get("orig_dup_rank", 0)),
                    frag,
                )
                if hit is not None:
                    resolved.append((hit[0], hit[1], frag, int(t.get("char_start", -1)), r))
                    any_t = True
            if not any_t:
                r.action = IssueAction.REPORT_ONLY
            continue

        hit = _resolve_one_target(
            r.section_name,
            r.para_uid,
            r.orig_para_text,
            r.orig_dup_rank,
            r.matched_text,
        )
        if hit is not None:
            resolved.append((hit[0], hit[1], r.matched_text, r.char_start, r))
        else:
            r.action = IssueAction.REPORT_ONLY

    # Sort descending by char_start per paragraph so right-to-left XML edits never shift earlier offsets!
    resolved.sort(key=lambda tup: (tup[0], tup[1], -(tup[3] if tup[3] >= 0 else 0)))

    severity_color = {
        RuleSeverity.HIGH: "#FFCDD2",    # Soft rose/red for mandatory NEIS rule violations
        RuleSeverity.MEDIUM: "#FFE0B2",  # Soft amber for verification-recommended findings
        RuleSeverity.LOW: "#E1F5FE",     # Soft sky blue for informational notices
    }

    applied_spans: dict[tuple[str, int], list[tuple[int, int]]] = {}
    rule_marked_any: set[int] = set()
    total = len(resolved)
    any_modified = False

    for idx, (sn, uid, target_frag, hint_cs, r) in enumerate(resolved, start=1):
        emit(90 + int(4 * idx / max(1, total)), f"기재요령 형광펜+메모 표시 중 ({idx}/{total}): '{target_frag}'")
        p_el = sec_paras[sn][uid]
        raw_txt = _raw_para_text(p_el)
        used = applied_spans.setdefault((sn, uid), [])
        span = _locate_span_in_raw_para(raw_txt, target_frag, hint_cs, used)
        if span is None:
            continue
        s_pos, e_pos = span
        memo_body = (
            f"[기재요령 · {r.rule_type} ({r.severity.value})]\n"
            f"감지 표현: '{r.matched_text}'\n"
            f"안내: {r.recommendation}"
        )
        color = severity_color.get(r.severity, "#FFE0B2")
        ok = _apply_single_xml_edit(
            p_el=p_el,
            span_start=s_pos,
            span_end=e_pos,
            orig_word=target_frag,
            replacement="",
            use_track=False,
            memo_text=memo_body,
            tcs_el=None,
            author_id=1,
            id_counter=id_counter,
            memo_pr_id=memo_pr_id,
            iso_now=iso_now,
            markpen_color=color,
        )
        if ok:
            used.append((s_pos, e_pos))
            rule_marked_any.add(id(r))
            any_modified = True

    for r in selected_rules:
        if id(r) in rule_marked_any:
            r.action = IssueAction.HIGHLIGHT_MEMO
        else:
            r.action = IssueAction.REPORT_ONLY

    if any_modified:
        updated_bytes: dict[str, bytes] = {
            "Contents/header.xml": etree.tostring(hdr_root, xml_declaration=True, encoding="UTF-8", standalone=True)
        }
        for sn, root in sec_roots.items():
            updated_bytes[sn] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

        tmp_out = working_hwpx.with_suffix(".hwpx.tmp")
        with zipfile.ZipFile(tmp_out, "w") as zout:
            for info, orig_data in zip_entries:
                data = updated_bytes.get(info.filename, orig_data)
                new_info = copy.copy(info)
                if info.filename == "mimetype":
                    new_info.compress_type = zipfile.ZIP_STORED
                zout.writestr(new_info, data)
        tmp_out.replace(working_hwpx)

    return warnings
