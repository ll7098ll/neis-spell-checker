"""Local review-only readers for NEIS Excel tables and text-based PDFs.

Grid documents are translated in memory to the XML table vocabulary already
understood by hwpx_parser. The temporary coordinates are namespaced by format,
so they cannot be mistaken for writable HWPX paragraph addresses.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from io import BytesIO
from pathlib import Path
import re
import threading
from zipfile import BadZipFile, ZipFile

from lxml import etree
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries

from .hwpx_parser import (
    NAME_HEADER_KEYWORDS, _CLASS_LABEL, _PAGE_LABEL, _is_header_like_row, parse_hwpx_structure,
)
from .models import CellRecord, CheckOptions
from .neis_filter import is_neis_system_line
from .pdf_grid import PageGrid, page_grid


def _value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, date):
        return value.strftime("%Y.%m.%d.")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace("_x000D_", "").replace("\r\n", "\n").replace("\r", "\n")


def _sheet_metadata(book: ZipFile, worksheet) -> tuple[dict, set[str]]:
    """Streaming worksheets omit merged-cell metadata. Read the same sheet's XML directly."""
    spans = {}
    uncached = set()
    with book.open(worksheet._worksheet_path) as stream:
        for _, el in etree.iterparse(
            stream, events=("end",), tag=("{*}mergeCell", "{*}c"),
            resolve_entities=False, no_network=True,
        ):
            if el.tag.endswith("mergeCell"):
                x1, y1, x2, y2 = range_boundaries(el.get("ref"))
                spans[y1, x1] = (y2 - y1 + 1, x2 - x1 + 1)
            elif el.find("{*}f") is not None and not el.findtext("{*}v"):
                uncached.add(el.get("r"))
            el.clear()
    return spans, uncached


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _read_table(
    rows: dict[int, dict[int, str]],
    headers: list[int],
    body: list[int],
    spans: dict,
    label: tuple[str, str] | None,
    options: CheckOptions,
) -> list[CellRecord]:
    """Pass only the recognized grid, with actual spreadsheet row/column indices."""
    root = etree.Element("sec")
    if label:
        etree.SubElement(etree.SubElement(etree.SubElement(root, "p"), "run"), "t").text = (
            f"{label[0]}학년 {label[1]}반"
        )
    table = etree.SubElement(root, "tbl")
    # Preserve real empty cells only for columns present in this table's
    # headings. Formatting in otherwise empty ranges must not manufacture data.
    columns = sorted({c for r in headers for c in rows[r]})
    for r in [*headers, *body]:
        tr = etree.SubElement(table, "tr")
        # A shifted row can contain data outside the header grid. Keep these
        # cells available for review without assigning them to a student.
        for c in (sorted(rows[r]) if r in headers else sorted(set(columns) | rows[r].keys())):
            cell = etree.SubElement(tr, "tc")
            etree.SubElement(cell, "cellAddr", rowAddr=str(r - 1), colAddr=str(c - 1))
            h, w = spans.get((r, c), (1, 1))
            etree.SubElement(cell, "cellSpan", rowSpan=str(min(h, body[-1] - r + 1)), colSpan=str(w))
            container = etree.SubElement(cell, "subList")
            for line in rows[r].get(c, "").split("\n"):
                p = etree.SubElement(container, "p")
                etree.SubElement(etree.SubElement(p, "run"), "t").text = line
    with BytesIO() as data:
        with ZipFile(data, "w") as archive:
            archive.writestr("Contents/section0.xml", etree.tostring(root, encoding="utf-8"))
        records, _ = parse_hwpx_structure(
            data,  # ZipFile accepts seekable binary streams, no student data is written to disk.
            exclude_volunteer_all=options.exclude_volunteer_all,
            exclude_club_names=options.exclude_club_names,
        )
    body_rows = set(body)
    result = [rec for rec in records if rec.table_index is not None and rec.row_index in body_rows]
    for rec in result:
        if not rec.column_role:
            rec.field_state = "uncertain"
    return result


def _blocks(rows: dict[int, dict[int, str]], title: str):
    """Identify each repeated header and keep its class boundary explicit."""
    label = _CLASS_LABEL.fullmatch(title.strip())
    current = label.groups() if label else None
    headers: list[int] = []
    body: list[int] = []
    class_columns: dict[str, int] = {}
    block_class = current
    for r, row in rows.items():
        packed = {col: _compact(text) for col, text in row.items()}
        joined = " ".join(row.values())
        marker = _CLASS_LABEL.fullmatch(joined.strip())
        if marker is None and not headers and len(joined) < 55:
            marker = _CLASS_LABEL.search(joined)
        if marker:
            if body:
                yield headers, body, block_class
            current = marker.groups()
            # A repeated class caption can replace the page header. Retain
            # the column layout but never carry student identity across it.
            body = []
            block_class = current
            continue
        header = _is_header_like_row([(r, c, 1, 1, t) for c, t in row.items()])
        first_header = header and not set(packed.values()).isdisjoint(NAME_HEADER_KEYWORDS)
        if first_header:
            if body:
                yield headers, body, block_class
            headers, body, class_columns = [], [], {}
        if not headers and not first_header:
            continue
        if not body and header and len(headers) < 4:
            headers.append(r)
            class_columns.update({t: col for col, t in packed.items() if t in ("학년", "반")})
            continue
        if len(row) == 1 and _PAGE_LABEL.fullmatch(joined.strip()):
            continue
        row_class = current
        if "학년" in class_columns and "반" in class_columns:
            grade = re.fullmatch(r"(\d)(?:학년)?", packed.get(class_columns["학년"], ""))
            group = re.fullmatch(r"(\d{1,2})(?:반)?", packed.get(class_columns["반"], ""))
            row_class = (grade[1], str(int(group[1]))) if grade and group else None
        if body and row_class != block_class:
            yield headers, body, block_class
            body = []
        block_class = row_class
        body.append(r)
    if body:
        yield headers, body, block_class


def _excel(path: Path, options: CheckOptions, warnings: list[str]) -> tuple[list[CellRecord], list[str]]:
    records: list[CellRecord] = []
    names_by_key: dict[str, set[str]] = defaultdict(set)
    table_index = skipped = missing_cache = 0
    fmt = path.suffix.lower().lstrip(".")
    with ZipFile(path) as book:
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False, keep_vba=False)
        try:
            for sheet_no, sheet in enumerate(workbook.worksheets, 1):
                if sheet.sheet_state != "visible":
                    skipped += 1
                    continue
                spans, uncached = _sheet_metadata(book, sheet)
                missing_cache += len(uncached)
                sheet.reset_dimensions()
                rows = {}
                for r, source in enumerate(sheet.iter_rows(), 1):
                    values = {
                        c: _value(cell.value) for c, cell in enumerate(source, 1)
                        if cell.value is not None and cell.data_type != "e"
                    }
                    if row := {c: value for c, value in values.items() if value.strip()}:
                        rows[r] = row
                before = len(records)
                for headers, body, label in _blocks(rows, sheet.title):
                    table_index += 1
                    cells = _read_table(rows, headers, body, spans, label, options)
                    for rec in cells:
                        addr = f"{get_column_letter(rec.col_index)}{rec.row_index}"
                        rec.section_name = f"{fmt}/sheet{sheet_no}/table{table_index}"
                        rec.table_index = table_index
                        rec.field_key = f"{fmt}/{sheet_no}/{addr}"
                        rec.header_signature = f"{sheet_no}|{rec.header_signature}"
                        rec.location = f"시트 {sheet_no} {addr} · {rec.column_role or '내용'}"
                        if rec.column_role in ("학년", "반", "비고"):
                            rec.is_system_cell = True
                        # Only merged cells prove shared identity in a spreadsheet.
                        # Do not inherit the previous row's name just because an
                        # unrelated row has a blank student number or name.
                        if (rec.is_page_continuation or not rec.student_name or not rec.student_key
                                or rec.field_state == "uncertain" or addr in uncached):
                            rec.field_state = "uncertain"
                            rec.student_key = rec.student_name = ""
                            rec.student_no = ""
                            rec.is_page_continuation = False
                        elif not label:
                            # The review engine treats the second component of
                            # an unknown key as a cohort. Isolate each identity
                            # when no class is printed on the sheet.
                            identity = rec.student_no or f"row{rec.row_index}"
                            rec.student_key = f"unknown/x{sheet_no}.{table_index}.{identity}/{identity}"
                        if rec.student_key:
                            names_by_key[rec.student_key].add(rec.student_name)
                        records.append(rec)
                if len(records) == before:
                    skipped += 1
        finally:
            workbook.close()
    if not records:
        raise ValueError("엑셀에서 성명과 서술 항목이 있는 일람표를 찾지 못했습니다. 열 제목과 데이터 행을 확인하세요.")
    for rec in records:
        if rec.student_key and len(names_by_key[rec.student_key]) > 1:
            rec.field_state = "uncertain"
            rec.student_key = rec.student_name = rec.student_no = ""
    names = list(dict.fromkeys(rec.student_name for rec in records if rec.student_name))
    uncertain_rows = {(r.table_index, r.row_index) for r in records
                      if not r.is_system_cell and r.field_state == "uncertain"}
    if uncertain_rows:
        warnings.append(f"학생 또는 셀 값을 확정하지 못한 엑셀 행 {len(uncertain_rows)}개가 있습니다. "
                        "원본의 학급·번호·성명과 계산값을 확인하세요.")
    if skipped:
        warnings.append(f"숨겨져 있거나 일람표 양식을 판독할 수 없는 시트 {skipped}개는 제외했습니다.")
    if missing_cache:
        warnings.append(f"저장된 계산값이 없는 수식 셀 {missing_cache}개는 읽을 수 없습니다. 엑셀에서 계산 후 저장해 주세요.")
    if any(rec.student_key.startswith("unknown/") for rec in records):
        warnings.append("학년·반이 없는 시트는 학급별 대조가 제한됩니다.")
    warnings.append("엑셀은 저장된 셀 값을 읽어 검토합니다. 수식·매크로를 실행하거나 원본을 변경하지 않습니다.")
    return records, names


def _pdf_pages(path: Path) -> list[tuple[str, PageGrid | None]]:
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtPdf import QPdfDocument

    # GUI workers already have an application owned by the main thread. A CLI
    # invocation creates a short-lived core application, never a visible window.
    owned = None
    if QCoreApplication.instance() is None:
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("PDF 검토를 시작하려면 메인 스레드에서 Qt를 초기화해 주세요.")
        owned = QCoreApplication([])
    try:
        doc = QPdfDocument(None)
        try:
            status = doc.load(str(path.resolve()))
            if status in (QPdfDocument.Error.IncorrectPassword, QPdfDocument.Error.UnsupportedSecurityScheme):
                raise ValueError("암호로 보호된 PDF입니다. 암호가 없는 사본을 선택해 주세요.")
            if status != QPdfDocument.Error.None_ or doc.status() != QPdfDocument.Status.Ready:
                raise ValueError("PDF를 읽을 수 없습니다. 파일이 손상되었거나 지원하지 않는 형식입니다.")
            pages = []
            for i in range(doc.pageCount()):
                text = doc.getAllText(i).text()
                try:
                    table = page_grid(doc, i, text)
                except (RuntimeError, ValueError, OverflowError, IndexError):
                    table = None
                pages.append((text, table))
            return pages
        finally:
            doc.close()
            del doc
    finally:
        if owned is not None:
            owned.shutdown()


def _pdf_records(grid: PageGrid, page: int, options: CheckOptions) -> list[CellRecord]:
    body = list(grid.rows)[1:]
    records = _read_table(grid.rows, [1], body, {}, grid.classroom, options)
    # Absent PDF text may be an extraction failure. It is not proof of a blank.
    records = [r for r in records if r.text]
    if not records or any(not r.student_key or r.field_state != "present" for r in records):
        return []
    if {r.row_index for r in records} != set(body):
        return []
    for rec in records:
        rec.section_name = f"pdf/page{page}/table"
        rec.field_key = f"pdf/{page}/{rec.row_index}/{rec.col_index}"
        rec.table_index = page
        rec.header_signature = f"pdf/{page}|{rec.header_signature}"
        rec.location = f"PDF {page}쪽 표 {rec.row_index}행 · {rec.column_role}"
        if rec.column_role == "비고":
            rec.is_system_cell = True
    return records


def _pdf(path: Path, options: CheckOptions, warnings: list[str]) -> tuple[list[CellRecord], list[str]]:
    records: list[CellRecord] = []
    unreadable = noisy = mapped = plain = 0
    pages = _pdf_pages(path)
    # A repeated student number could indicate a split row or a conflicting
    # roster. Do not accept either page without independent row boundaries.
    counts = Counter((*grid.classroom, row[1]) for _, grid in pages if grid
                     for i, row in grid.rows.items() if i > 1)
    for page, (text, grid) in enumerate(pages, 1):
        if not text.strip() or not re.search(r"[가-힣A-Za-z0-9]", text):
            unreadable += 1
            continue
        if re.search(r"[\ufffd\ue000-\uf8ff]", text):
            noisy += 1
        if grid and all(counts[*grid.classroom, row[1]] == 1 for i, row in grid.rows.items() if i > 1):
            cells = _pdf_records(grid, page, options)
            if cells:
                records.extend(cells)
                mapped += 1
                continue
        # Text order alone cannot establish student or column identity.
        lines = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line or _PAGE_LABEL.fullmatch(line) or _CLASS_LABEL.fullmatch(line):
                continue
            if is_neis_system_line(
                line, exclude_volunteer=options.exclude_volunteer_all,
                exclude_club_names=options.exclude_club_names,
            ):
                continue
            if _compact(line) in {
                "번호", "성명", "교과학습발달상황", "창의적체험활동", "행동특성및종합의견",
                "출결상황", "특기사항", "수업일수", "결석일수", "지각", "조퇴", "결과", "비고",
            }:
                continue
            lines.append(line)
        if lines:
            plain += 1
            records.append(CellRecord(
                location=f"PDF {page}쪽", text="\n".join(lines), column_role="본문",
                section_name=f"pdf/page{page}", field_key=f"pdf/{page}", field_state="uncertain",
                paragraphs=lines, raw_paragraphs=lines.copy(), para_uids=list(range(len(lines))),
            ))
    if not records:
        raise ValueError(
            "PDF에서 검토할 텍스트를 찾지 못했습니다. 이미지로 스캔한 PDF는 문자 인식(OCR) 후 저장하거나 "
            "원본 HWPX·엑셀 파일을 사용해 주세요."
        )
    if mapped:
        warnings.append(f"PDF {mapped}개 쪽에서 학급·번호·성명과 열 위치가 일치하는 표를 읽었습니다. "
                        "추출한 문구와 학생별 구분을 원본에서 확인하세요.")
    if plain:
        warnings.append(f"PDF {plain}개 쪽은 표의 행과 열을 확정하지 못해 페이지별 텍스트만 검토합니다. "
                        "줄바꿈과 읽기 순서가 달라질 수 있어 해당 쪽의 학생별 대조와 영역별 검사를 생략합니다.")
    if unreadable:
        warnings.append(f"문자를 추출할 수 없는 PDF {unreadable}쪽은 제외했습니다. 스캔한 페이지를 확인하세요.")
    if noisy:
        warnings.append(f"PDF {noisy}쪽에서 깨진 글자나 특수 글꼴 문자가 발견되었습니다. 원본과 대조해 주세요.")
    return records, list(dict.fromkeys(r.student_name for r in records if r.student_name))


def parse_read_only(
    path: Path, options: CheckOptions, warnings: list[str],
) -> tuple[list[CellRecord], list[str]]:
    """Read a local spreadsheet or text PDF for a review-only ScanResult."""
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        return _pdf(path, options, warnings)
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        try:
            return _excel(path, options, warnings)
        except (BadZipFile, KeyError, etree.XMLSyntaxError) as exc:
            raise ValueError("엑셀 파일을 읽을 수 없습니다. 암호가 없는 정상적인 .xlsx 또는 .xlsm 파일인지 확인하세요.") from exc
    raise ValueError("검토 전용 입력 형식은 .xlsx, .xlsm, .pdf입니다.")
