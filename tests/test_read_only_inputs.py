"""Synthetic workbooks and PDF streams only. No installed office software required."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import socket

from openpyxl import Workbook
import pytest
from PySide6.QtCore import QCoreApplication

from saenggibu_checker.models import CheckOptions
from saenggibu_checker.read_only_inputs import parse_read_only
from saenggibu_checker.table_stitcher import stitch_table_records


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def block(*args, **kwargs):
        raise AssertionError("External network access is disabled")

    monkeypatch.setattr(socket, "socket", block)


def test_xlsx_read_only_merged_headers_and_class_scope(tmp_path):
    path = tmp_path / "review.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["종합일람표"])
    ws.append(["2학년 1반"])
    ws.append(["번호", "성명", "교과학습발달상황", "창의적 체험활동", None, "출결상황"])
    ws.append([None, None, None, "자율·자치/동아리/진로", "봉사활동 실적", "수업일수", "특기사항"])
    for span in ["A1:G1", "A2:G2", "A3:A4", "B3:B4", "C3:C4", "D3:E3", "F3:G3"]:
        ws.merge_cells(span)
    ws.append([1, "가나봄", "국어: 독서함.\n수학: 풀엇다.", "(독서부) 독서함.", "봉사함.", 185, "기타 사유"])
    ws.append([2, "다라봄", None, "탐구함.", "정리함.", 185, None])
    ws2 = wb.create_sheet("2학년 2반")
    ws2.append(["번호", "성명", "행동특성 및 종합의견"])
    ws2.append([1, "가나봄", "과제를 완성함."])
    hidden = wb.create_sheet()
    hidden.append(["번호", "성명", "특기사항"])
    hidden.append([2, "숨은봄", "비공개 내용"])
    hidden.sheet_state = "hidden"
    wb.save(path)
    before = path.read_bytes()
    warnings = []
    records, names = parse_read_only(path, CheckOptions(), warnings)
    assert names == ["가나봄", "다라봄"]
    assert {r.student_key for r in records} == {"2/1/1", "2/1/2", "2/2/1"}
    lookup = {r.field_key: r for r in records}
    assert lookup["xlsx/1/C5"].paragraphs == ["국어: 독서함.", "수학: 풀엇다."]
    assert lookup["xlsx/1/C6"].field_state == "empty"
    assert lookup["xlsx/1/E5"].is_system_cell
    assert lookup["xlsx/1/F5"].is_system_cell and lookup["xlsx/1/F5"].text == "185"
    assert lookup["xlsx/1/G5"].header_path == ("출결상황", "특기사항")
    assert not lookup["xlsx/1/G5"].is_system_cell
    staged = stitch_table_records(records).staged_paragraphs
    assert "독서함." in {p.virtual_text for p in staged}
    assert all("봉사함" not in p.virtual_text and "비공개" not in p.virtual_text for p in staged)
    assert all(s.section_name.startswith("xlsx/") for p in staged for s in p.segments)
    assert len(lookup) == len(records)
    assert path.read_bytes() == before
    assert any("시트" in w for w in warnings)


def test_xlsx_no_identity_inheritance_and_merged_student_rows(tmp_path):
    path = tmp_path / "student.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["3학년 5반"])
    ws.append(["번호", "성명", "교과", "세부능력 및 특기사항"])
    ws.append([1, "가나봄", "국어", "발표함."])
    ws.append([None, None, "수학", "답을 구함."])
    ws.merge_cells("A3:A4")
    ws.merge_cells("B3:B4")
    ws.append([None, None, None, "귀속 불명."])
    ws.append([2, None, "국어", "확인 대상."])
    wb.save(path)
    records, _ = parse_read_only(path, CheckOptions(), [])
    texts = {r.text: r for r in records if not r.is_system_cell}
    assert texts["발표함."].student_key == texts["답을 구함."].student_key == "3/5/1"
    assert texts["답을 구함."].sub_key == "수학"
    for text in ["귀속 불명.", "확인 대상."]:
        assert not texts[text].student_key and not texts[text].student_name
        assert texts[text].field_state == "uncertain"
    assert stitch_table_records(records).stitched_cell_count == 0


def test_xlsx_per_row_class_metadata_and_uncached_formula(tmp_path):
    path = tmp_path / "rowclasses.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["학년", "반", "번호", "성명", "특기사항"])
    ws.append([2, 1, 1, "가나봄", "서술함."])
    ws.append([2, 2, 1, "다라봄", "착실함."])
    ws.append([2, 2, 2, "마바봄", "=SUM(1,2)"])
    wb.save(path)
    warnings = []
    records, names = parse_read_only(path, CheckOptions(), warnings)
    assert len(names) == 3
    assert {r.student_key for r in records if r.student_key} == {"2/1/1", "2/2/1", "2/2/2"}
    assert all("SUM" not in r.text for r in records)
    assert any("수식" in w for w in warnings)
    assert next(r for r in records if r.field_key == "xlsx/1/E4").field_state == "uncertain"


def test_xlsx_conflicting_ids_and_unrecognized_workbook(tmp_path):
    path = tmp_path / "conflict.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["2학년 3반"])
    ws.append(["번호", "성명", "특기사항"])
    ws.append([1, "가나봄", "발표함."])
    ws.append([1, "다라봄", "집중함."])
    wb.save(path)
    records, names = parse_read_only(path, CheckOptions(), [])
    assert not names
    assert all(not r.student_key and r.field_state == "uncertain" for r in records)
    wb = Workbook()
    wb.active.append(["학생표가 아닙니다"])
    wb.save(path)
    with pytest.raises(ValueError, match="일람표"):
        parse_read_only(path, CheckOptions(), [])
    path.write_bytes(b"this is not an Excel workbook")
    with pytest.raises(ValueError, match="엑셀"):
        parse_read_only(path, CheckOptions(), [])


def make_pdf(filename: Path, text: str):
    letters = list(dict.fromkeys(text))
    codes = {ch: f"{32 + i:02X}" for i, ch in enumerate(letters)}
    encoded = "".join(codes[ch] for ch in text)
    stream = f"BT /F1 16 Tf 72 700 Td <{encoded}> Tj ET".encode("ascii")
    mappings = "\n".join(f"<{code}> <{ch.encode('utf-16-be').hex()}>" for ch, code in codes.items())
    cmap = f"""\
/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Identity-UCS def
/CMapType 2 def
1 begincodespacerange
<00> <FF>
endcodespacerange
{len(letters)} beginbfchar
{mappings}
endbfchar
endcmap
CMapName currentdict /CMap defineresource pop
end end""".encode("ascii")
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 6 0 R >>',
        b'<< /Length ' + str(len(stream)).encode() + b' >>\nstream\n' + stream + b'\nendstream',
        b'<< /Length ' + str(len(cmap)).encode() + b' >>\nstream\n' + cmap + b'\nendstream',
    ]
    out = bytearray(b'%PDF-1.4\n')
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f'{i} 0 obj\n'.encode() + obj + b'\nendobj\n'
    start = len(out)
    out += f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    filename.write_bytes(out)


def test_pdf_text_stays_unassigned_and_preserves_application(tmp_path):
    path = tmp_path / "text.pdf"
    make_pdf(path, "문제를 풀엇다.")
    before = path.read_bytes()
    existing = QCoreApplication.instance()
    warnings = []
    records, names = parse_read_only(path, CheckOptions(), warnings)
    assert QCoreApplication.instance() is existing
    assert not names and len(records) == 1
    rec, = records
    assert rec.text == "문제를 풀엇다."
    assert not rec.student_key and rec.field_state == "uncertain"
    assert rec.section_name == "pdf/page1" and "1쪽" in rec.location
    assert path.read_bytes() == before
    assert any("학생별" in w for w in warnings)


def test_pdf_worker_uses_existing_application_and_empty_pages_explain_ocr(tmp_path):
    app = QCoreApplication.instance()
    owned = QCoreApplication([]) if app is None else None
    try:
        path = tmp_path / "worker.pdf"
        make_pdf(path, "Worker text.")
        with ThreadPoolExecutor(max_workers=1) as pool:
            records, _ = pool.submit(parse_read_only, path, CheckOptions(), []).result(timeout=10)
        assert records[0].text == "Worker text."
        assert QCoreApplication.instance() is (owned or app)
        make_pdf(path, "")
        with pytest.raises(ValueError, match="OCR"):
            parse_read_only(path, CheckOptions(), [])
        path.write_bytes(b"not a PDF")
        with pytest.raises(ValueError, match="PDF"):
            parse_read_only(path, CheckOptions(), [])
    finally:
        if owned is not None:
            owned.shutdown()
