"""Pure-local OWPML (HWPX / KS X 6101) XML Writer & Minimal Staging HWPX Builder (Zero COM Required).

Enables:
1. `build_staging_hwpx`: creates a clean, valid minimal `.hwpx` containing staged narrative paragraphs
   so `NoComHancomEngine` can launch `Hwp.exe` directly without COM.
2. `plan_issue_apply_ops`: maps a single or page-split-boundary `SpellIssue` to exact per-segment
   operations (smart single-side Track Changes when unambiguous, or paired Highlight+Memo on both halves).
3. `apply_review_to_hwpx_xml`: directly injects native Hancom Track Changes (`<hp:deleteBegin>` /
   `<hp:insertBegin>` + `<hh:trackChange>`) or MarkPen + Memo (`<hp:markpenBegin>` + `<hp:fieldBegin type="MEMO">`)
   into `Contents/section*.xml` and `Contents/header.xml` after validating selected spans.
"""

from __future__ import annotations

import copy
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from lxml import etree

from saenggibu_checker.models import (
    CheckOptions,
    LocalRuleIssue,
    ProgressCallback,
    SpellIssue,
)
from saenggibu_checker.apply_plan import (
    ParagraphKey,
    ParagraphPlan,
    PlannedSegmentOp as PlannedSegmentOp,
    ReviewPlan,
    compile_review_plan,
    plan_issue_apply_ops as plan_issue_apply_ops,
)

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


def _piece_slices(p: etree._Element, start: int, end: int):
    """Return active text slots in document order. Leave layout controls intact."""
    for piece in _collect_text_pieces(p):
        if piece["kind"] == "virtual_space":
            continue
        a = max(start, piece["start"])
        b = min(end, piece["end"])
        if a < b:
            yield piece, a - piece["start"], b - piece["start"]


def _write_correction(
    p: etree._Element,
    op: PlannedSegmentOp,
    changes: etree._Element,
    author_id: int,
    counters: list[int],
    timestamp: str,
) -> None:
    """Keep each run's original text and character styling in its own deletion."""
    def revision(kind: str, text: str) -> list[etree._Element]:
        change_id, mark_id = str(counters[0]), str(counters[1])
        counters[0] += 1
        counters[1] += 1
        etree.SubElement(
            changes, f"{{{NS_HH}}}trackChange", id=change_id, type=kind.title(),
            date=timestamp, authorID=str(author_id), hide="0",
        )
        attrs = {"Id": mark_id, "TcId": change_id, "paraend": "0"}
        begin = etree.Element(f"{{{NS_HP}}}{kind}Begin", **attrs)
        begin.tail = text
        return [begin, etree.Element(f"{{{NS_HP}}}{kind}End", **attrs)]

    pieces = list(_piece_slices(p, op.char_start, op.char_end))
    if "".join(piece["text"][a:b] for piece, a, b in pieces) != op.original_fragment:
        raise RuntimeError("적용 중 원본 교정 범위가 바뀌었습니다.")
    # Preserve style boundaries where possible. Any extra characters belong to
    # the final run. No original text, tab or line break is moved between runs.
    replacement = op.replacement_fragment
    for i, (piece, a, b) in enumerate(pieces):
        offset = piece["start"] + a - op.char_start
        stop = None if i == len(pieces) - 1 else offset + b - a
        inserted = replacement[offset:stop]
        nodes = revision("delete", piece["text"][a:b])
        if inserted:
            nodes.extend(revision("insert", inserted))
        _insert_inline_nodes_at_piece_slice(piece, a, b, nodes, piece["text"][b:])


def _write_annotations(
    p: etree._Element,
    para: ParagraphPlan,
    counters: list[int],
    memo_pr: str,
    timestamp: str,
) -> None:
    # Split all overlapping ranges into disjoint spans, with one color per
    # segment and a separate memo for every selected issue on this paragraph.
    for start, end, color in reversed(para.highlights()):
        # Wrapping an insertion may move insertEnd.tail onto a new pen marker.
        # Finish that tail first so no saved slot can later write it twice.
        for pc, a, b in reversed(list(_piece_slices(p, start, end))):
            begin = etree.Element(f"{{{NS_HP}}}markpenBegin", color=color)
            finish = etree.Element(f"{{{NS_HP}}}markpenEnd")
            if pc["kind"] == "tail" and _localname(pc["node"]) == "insertBegin":
                # Keep the insertion's literal text attached to insertBegin.
                # All ranges touching part of a replacement cover it in full.
                ins = pc["node"]
                end_ins = ins.getnext()
                if a != 0 or b != len(pc["text"]) or end_ins is None or _localname(end_ins) != "insertEnd":
                    raise RuntimeError("변경 추적 범위와 형광펜 위치가 일치하지 않습니다.")
                finish.tail, end_ins.tail = end_ins.tail, None
                ins.addprevious(begin)
                end_ins.addnext(finish)
                continue
            begin.tail = pc["text"][a:b]
            _insert_inline_nodes_at_piece_slice(pc, a, b, [begin, finish], pc["text"][b:])
    for op in para.annotations:
        start, end = para.map_annotation(op)
        anchors = list(_piece_slices(p, start, end))
        if not anchors:
            raise RuntimeError("검토 메모의 원문 위치를 확인하지 못했습니다.")
        _append_memo_after_run(p, anchors[-1][0]["run"], op.memo_text, counters, memo_pr, timestamp)


def _render_plan(
    plan: ReviewPlan,
    header: etree._Element,
    sections: dict[str, etree._Element],
    paragraphs: dict[ParagraphKey, etree._Element],
    progress_cb: ProgressCallback | None,
) -> None:
    changes = None
    author, first_change = 1, 1
    if any(para.corrections for para in plan.paragraphs.values()):
        changes, author, first_change = _ensure_header_track_change_setup(header)
    memo_pr = "1"
    if any(para.annotations for para in plan.paragraphs.values()):
        memo_pr = _ensure_header_memo_property(header)
    counters = [first_change, *_scan_max_inline_ids(sections)]
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    total = len(plan.paragraphs)
    for n, (key, para) in enumerate(plan.paragraphs.items(), 1):
        p = paragraphs[key]
        if changes is not None:
            for op in reversed(para.corrections):
                _write_correction(p, op, changes, author, counters, timestamp)
        if para.annotations:
            _write_annotations(p, para, counters, memo_pr, timestamp)
        if progress_cb:
            progress_cb(20 + 65 * n // total, f"선택한 문단에 교정과 메모를 반영하고 있습니다 ({n}/{total}).")
    if changes is not None:
        changes.set("itemCnt", str(len(changes)))


def _read_view(p: etree._Element, *, accept: bool, pens: dict[int, str] | None = None) -> str:
    """Read a saved revision view independently of the editor's slot mapping."""
    skip = "delete" if accept else "insert"
    hidden = False
    parts: list[str] = []
    colors: list[str] = []
    pos = 0

    def append(text: str) -> None:
        nonlocal pos
        parts.append(text)
        if pens is not None and colors:
            pens.update(dict.fromkeys(range(pos, pos + len(text)), colors[-1]))
        pos += len(text)

    for t in p.findall("./{*}run/{*}t"):
        if t.text and not hidden:
            append(t.text)
        for el in t:
            name = _localname(el)
            if name == skip + "Begin":
                hidden = True
            elif name == skip + "End":
                hidden = False
            elif name == "markpenBegin":
                colors.append(el.get("color", ""))
            elif name == "markpenEnd" and colors:
                colors.pop()
            elif not hidden and name in ("lineBreak", "tab"):
                append("\n" if name == "lineBreak" else "\t")
            if el.tail and not hidden:
                append(el.tail)
    return "".join(parts)


def _count_memos(p: etree._Element) -> int:
    return len(p.findall("./{*}run/{*}ctrl/{*}fieldBegin[@type='MEMO']"))


def _verify_references(
    p: etree._Element,
    changes: set[tuple[str, str]],
    shapes: set[str],
    seen: set[str],
) -> None:
    """Validate inline references against the serialized header and paired tags."""
    for t in p.findall("./{*}run/{*}t"):
        for el in t:
            name = _localname(el)
            if name not in ("deleteBegin", "insertBegin"):
                continue
            kind = name.removesuffix("Begin")
            close = el.getnext()
            mark = el.get("Id", "")
            if (
                not mark or mark in seen
                or (el.get("TcId", ""), kind.title()) not in changes
                or close is None or _localname(close) != kind + "End"
                or (close.get("Id"), close.get("TcId")) != (mark, el.get("TcId"))
            ):
                raise RuntimeError("변경 추적의 시작·끝 표시 또는 헤더 참조가 유효하지 않습니다.")
            seen.add(mark)
    for run in p.findall("./{*}run"):
        for memo in run.findall("./{*}ctrl/{*}fieldBegin[@type='MEMO']"):
            # Other programs may store existing comment fields across runs.
            author = memo.findtext("./{*}parameters/{*}stringParam[@name='Author']")
            if author != "오탈자점검기":
                continue
            shape = memo.findtext("./{*}parameters/{*}integerParam[@name='MemoShapeID']")
            end = run.find("./{*}ctrl/{*}fieldEnd")
            if (shape not in shapes or end is None or end.get("beginIDRef") != memo.get("id")
                    or end.get("fieldid") != memo.get("fieldid")):
                raise RuntimeError("메모의 시작·끝 표시 또는 헤더 참조가 유효하지 않습니다.")


def _verify_saved_review(
    path: Path,
    plan: ReviewPlan,
    before: dict[ParagraphKey, tuple[str, str, int]],
) -> None:
    """An accepted copy must match the plan. Rejecting must restore the source."""
    checked = 0
    with zipfile.ZipFile(path, "r") as archive:
        header = etree.fromstring(archive.read("Contents/header.xml"))
        authors = {e.get("id", "") for e in header.iter(f"{{{NS_HH}}}trackChangeAuthor")}
        changes = {
            (e.get("id", ""), e.get("type", "")) for e in header.iter(f"{{{NS_HH}}}trackChange")
            if e.get("authorID") in authors
        }
        shapes = {e.get("id", "") for e in header.iter(f"{{{NS_HH}}}memoPr")}
        seen: set[str] = set()
        for sn in archive.namelist():
            if not re.fullmatch(r"Contents/section\d+\.xml", sn, re.IGNORECASE):
                continue
            root = etree.fromstring(archive.read(sn))
            for uid, p in enumerate(iter_document_paragraphs(root)):
                checked += 1
                key = (sn, uid)
                accepted, rejected, memo_count = before[key]
                pp = plan.paragraphs.get(key)
                if pp is not None:
                    _verify_references(p, changes, shapes, seen)
                    accepted = pp.accepted_text(accepted)
                    memo_count += len(pp.annotations)
                pens: dict[int, str] = {}
                if _read_view(p, accept=True, pens=pens) != accepted or _read_view(p, accept=False) != rejected:
                    raise RuntimeError("결과 문서의 변경 수락·거부 검증에 실패했습니다.")
                if pp is not None:
                    for a, b, color in pp.highlights():
                        if any(accepted[i] not in "\t\n" and pens.get(i) != color for i in range(a, b)):
                            raise RuntimeError("형광펜 표시 위치가 검토 계획과 다릅니다.")
                if _count_memos(p) != memo_count:
                    raise RuntimeError("결과 문서의 메모 수가 검토 계획과 다릅니다.")
        if checked != len(before):
            raise RuntimeError("결과 문서의 문단 수가 원본과 다릅니다.")


def _save_review(
    working_hwpx: Path,
    changed: dict[str, etree._Element],
    plan: ReviewPlan,
    before: dict[ParagraphKey, tuple[str, str, int]],
) -> None:
    with NamedTemporaryFile(dir=working_hwpx.parent, suffix=".hwpx.tmp", delete=False) as tmp:
        candidate = Path(tmp.name)
    try:
        with zipfile.ZipFile(working_hwpx, "r") as source, zipfile.ZipFile(candidate, "w") as out:
            for original in source.infolist():
                info = copy.copy(original)
                if info.filename in changed:
                    data = etree.tostring(
                        changed[info.filename], xml_declaration=True, encoding="UTF-8", standalone=True,
                    )
                else:
                    data = source.read(original)
                if info.filename == "mimetype":
                    info.compress_type = zipfile.ZIP_STORED
                out.writestr(info, data)
        _verify_saved_review(candidate, plan, before)
        candidate.replace(working_hwpx)
    finally:
        candidate.unlink(missing_ok=True)


def apply_review_to_hwpx_xml(
    working_hwpx: Path,
    issues: list[SpellIssue],
    rule_issues: list[LocalRuleIssue],
    options: CheckOptions,
    progress_cb: ProgressCallback | None = None,
    *,
    _legacy: bool = False,
) -> list[str]:
    """Validate spell and rule targets together against the unmodified copy."""
    if progress_cb:
        progress_cb(15, "원문 문단과 선택한 표시 위치를 대조하고 있습니다.")
    with zipfile.ZipFile(working_hwpx, "r") as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise RuntimeError("중복된 HWPX 구성 요소가 있어 결과 파일을 작성할 수 없습니다.")
        if "Contents/header.xml" not in names:
            raise RuntimeError("유효한 HWPX 파일이 아닙니다 (header.xml 누락).")
        header = etree.fromstring(archive.read("Contents/header.xml"))
        sections = {
            sn: etree.fromstring(archive.read(sn)) for sn in names
            if re.fullmatch(r"Contents/section\d+\.xml", sn, re.IGNORECASE)
        }
    if not sections:
        raise RuntimeError("HWPX 본문 구역을 찾을 수 없습니다.")
    paragraphs = {
        (sn, uid): p for sn, root in sections.items() for uid, p in enumerate(iter_document_paragraphs(root))
    }
    originals: dict[ParagraphKey, str] = {}
    protected: set[ParagraphKey] = set()
    breaks: dict[ParagraphKey, set[int]] = {}
    before: dict[ParagraphKey, tuple[str, str, int]] = {}
    for key, p in paragraphs.items():
        pieces = _collect_text_pieces(p)
        originals[key] = "".join(pc["text"] for pc in pieces)
        breaks[key] = {pc["start"] for pc in pieces if pc["kind"] == "virtual_space"}
        if any(_localname(el) in ("insertBegin", "deleteBegin", "insertEnd", "deleteEnd")
               for el in p.findall("./{*}run/{*}t/*")):
            protected.add(key)
        before[key] = _read_view(p, accept=True), _read_view(p, accept=False), _count_memos(p)

    plan = compile_review_plan(
        originals, issues, rule_issues, options, protected=protected, breaks=breaks, legacy=_legacy,
    )
    if not plan.paragraphs:
        return plan.warnings
    try:
        _render_plan(plan, header, sections, paragraphs, progress_cb)
        if progress_cb:
            progress_cb(89, "저장 후 변경을 수락하거나 거부했을 때의 본문을 검증하고 있습니다.")
        changed = {"Contents/header.xml": header}
        changed.update({sn: sections[sn] for sn, uid in plan.paragraphs})
        _save_review(working_hwpx, changed, plan, before)
    except BaseException:
        plan.finish(saved=False)
        raise
    plan.finish(saved=True)
    return plan.warnings


def apply_issues_to_hwpx_xml(
    working_hwpx: Path,
    issues: list[SpellIssue],
    options: CheckOptions,
    progress_cb: ProgressCallback | None = None,
) -> list[str]:
    """Compatibility entry point for direct spelling-only calls."""
    return apply_review_to_hwpx_xml(working_hwpx, issues, [], options, progress_cb, _legacy=True)


def apply_rule_issues_to_hwpx_xml(
    working_hwpx: Path,
    rule_issues: list[LocalRuleIssue],
    progress_cb: ProgressCallback | None = None,
) -> list[str]:
    """Compatibility entry point for direct rule-only calls."""
    return apply_review_to_hwpx_xml(working_hwpx, [], rule_issues, CheckOptions(), progress_cb, _legacy=True)
