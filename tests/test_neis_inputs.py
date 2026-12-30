"""Synthetic files only: no office automation or external documents."""
from collections import Counter
from zipfile import ZipFile

from openpyxl import Workbook
from PySide6.QtCore import QCoreApplication
import pytest

from saenggibu_checker.models import CellRecord, CheckOptions
from saenggibu_checker.read_only_inputs import parse_read_only
from saenggibu_checker.record_checks import check_structured_records
from saenggibu_checker.table_stitcher import stitch_table_records


def options(**kwargs):
    return CheckOptions(
        school_level="elementary", school_year=2026, check_attendance=True,
        check_volunteer_records=True, **kwargs,
    )


def check(records, **kwargs):
    issues = check_structured_records(records, options(**kwargs), [])
    assert all(r.review_only and not r.selected for r in issues)
    return Counter(r.rule_id for r in issues)


@pytest.mark.parametrize("ext", ["xlsx", "xlsm"])
def test_repeated_captions_and_no_new_header(tmp_path, ext):
    path = tmp_path / f"table.{ext}"
    wb = Workbook()
    ws = wb.active
    ws.append(["3학년 1반"])
    ws.append(["번호", "재학생 성명", "보호자 성명", "행동특성 및 종합의견"])
    ws.append([1, "합성가", "합성마", "협력함."])
    ws.append(["3학년 1반"])
    ws.append([2, "합성나", "합성마", "참여함."])
    ws.append(["3학년 2반"])
    ws.append([1, "합성다", "합성마", "발표함."])
    ws.append(["3학년 2반"])
    ws.append(["번호", "성명", "교과학습발달상황"])
    ws.append([2, "합성라", "국어: 독서함."])
    wb.save(path)
    if ext == "xlsm":
        with ZipFile(path, "r") as packed:
            parts = {name: packed.read(name) for name in packed.namelist()}
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
            b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
            b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
        )
        with ZipFile(path, "w") as packed:
            for name, data in parts.items():
                packed.writestr(name, data)
            packed.writestr("xl/vbaProject.bin", b"synthetic opaque content")
    before = path.read_bytes()
    records, names = parse_read_only(path, options(), [])
    assert names == ["합성가", "합성나", "합성다", "합성라"]
    assert [(r.student_key, r.text) for r in records if not r.is_system_cell] == [
        ("3/1/1", "협력함."), ("3/1/2", "참여함."), ("3/2/1", "발표함."), ("3/2/2", "국어: 독서함.")
    ]
    assert all(r.section_name.startswith(f"{ext}/") for r in records)
    assert path.read_bytes() == before


def test_duplicate_name_columns_and_unlabelled_cells_are_not_assigned(tmp_path):
    path = tmp_path / "ambiguous.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["3학년 1반"])
    ws.append(["번호", "성명", "학생성명", "교과학습발달상황"])
    ws.append([1, "합성가", "합성나", "독서함."])
    ws.append(["번호", "성명", "교과학습발달상황"])
    ws.append([2, "합성다", "정리함.", "열 불명."])
    wb.save(path)
    records, names = parse_read_only(path, options(), [])
    assert names == ["합성다"]
    stray = [r for r in records if r.text in ("독서함.", "열 불명.")]
    assert len(stray) == 2
    assert all(not r.student_key and r.field_state == "uncertain" for r in stray)


@pytest.mark.parametrize("nested", [False, True])
def test_attendance_identifies_flat_or_merged_note(tmp_path, nested):
    path = tmp_path / "attendance.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["3학년 1반"])
    if nested:
        ws.append(["번호", "성명", "출결상황"])
        ws.merge_cells("C2:H2")
    ws.append([None if nested else "번호", None if nested else "성명",
               "수업일수", "결석", "지각", "조퇴", "결과", "특기사항"])
    ws.append([1, "합성가", 170, "1\n0\n0", 0, 0, 0, "개근"])
    ws.append([2, "합성나", None, 0, 0, 0, 0, "개근"])
    wb.save(path)
    records, _ = parse_read_only(path, options(), [])
    notes = [r for r in records if r.text == "개근"]
    assert len(notes) == 2 and all("출결" in r.column_role for r in notes)
    assert check(records, year_end=False, min_school_days=190) == {"att-perfect": 1}
    assert check(records, year_end=True, min_school_days=190) == {"att-perfect": 1, "att-days": 2}
    assert check(records, year_end=True, min_school_days=0) == {"att-perfect": 1, "att-days": 1}
    assert check(records, year_end=True, min_school_days=190, disabled_rules=["att-days"]) == {"att-perfect": 1}


def test_ambiguous_generic_notes_not_attendance(tmp_path):
    path = tmp_path / "ambiguous.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["번호", "성명", "수업일수", "결석", "지각", "조퇴", "결과", "특기사항", "특기사항"])
    ws.append([1, "합성가", 190, 1, 0, 0, 0, "개근", "개근"])
    wb.save(path)
    records, _ = parse_read_only(path, options(), [])
    assert "att-perfect" not in check(records)


def test_counting_and_volunteer_boundaries():
    def rec(role, text):
        return CellRecord(location="test", text=text, student_key="3/1/1", column_role=role)
    rows = [
        rec("출결 특기사항", "가" * 499 + "12"),
        rec("행동특성 및 종합의견", "6년 개근"),
        rec("창의적체험활동", "개근상"),
        rec("봉사활동 실적", "가" * 50 + "\n" + "A" * 51 + "\n배움\n느낌 (9시간)\n"
            "2026.03.05. 정리 (5시간)\n2026.03.05. 지원 (4.5시간)\n"
            "2026.03.01.~2026.03.05. 합계 (12시간)"),
    ]
    assert check(rows) == {"att-len": 1, "att-word": 2, "vol-eval": 2, "vol-hours": 2, "vol-len": 1}


def synthetic_pdf(entries: list[tuple[int, int, str]]) -> bytes:
    # Tiny, embedded ToUnicode map for coordinate tests independent of installed fonts.
    chars = dict.fromkeys("".join(t for _, _, t in entries))
    codes = {ch: f"{65+i:02x}" for i, ch in enumerate(chars)}
    text_stream = "\n".join(
        f"BT /F1 12 Tf {x} {y} Td <{''.join(codes[ch] for ch in txt)}> Tj ET"
        for x, y, txt in entries
    )
    mappings = "\n".join(f"<{code}> <{ch.encode('utf-16-be').hex()}>" for ch, code in codes.items())
    cmap = f"""/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Identity-UCS def
/CMapType 2 def
1 begincodespacerange
<00> <FF>
endcodespacerange
{len(chars)} beginbfchar
{mappings}
endbfchar
endcmap
CMapName currentdict /CMap defineresource pop
end end"""
    parts = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 6 0 R >>",
        *(f"<< /Length {len(s)} >>\nstream\n{s}\nendstream" for s in (text_stream, cmap)),
    ]
    out = "%PDF-1.4\n"
    offsets = []
    for i, part in enumerate(parts, 1):
        offsets.append(len(out))
        out += f'{i} 0 obj\n{part}\nendobj\n'
    start = len(out)
    out += f"xref\n0 {len(parts)+1}\n0000000000 65535 f \n"
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    out += f"trailer\n<< /Size {len(parts)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n"
    return out.encode("ascii")


def grid_entries():
    data = [
        ["번호", "성명", "교과학습발달상황", "행동특성및종합의견"],
        ["1", "합성가", "글을 읽음.", "발표함."],
        ["2", "합성나", "잘 지냄.", "쓰기 수행함."],
    ]
    return [(30, 760, "2학년 1반")] + [
        (x, y, text) for row, y in zip(data, [720, 690, 660]) for x, text in zip([40, 105, 208, 390], row)
    ]


def test_actual_pdf_positions_preserve_student_and_subject(tmp_path):
    path = tmp_path / "grid.pdf"
    before = synthetic_pdf(grid_entries())
    path.write_bytes(before)
    app = QCoreApplication.instance()
    warnings = []
    records, names = parse_read_only(path, options(), warnings)
    assert QCoreApplication.instance() is app
    assert names == ["합성가", "합성나"]
    assert [(r.student_key, r.text) for r in records if r.column_role == "교과학습발달상황"] == [
        ("2/1/1", "글을 읽음."), ("2/1/2", "잘 지냄.")
    ]
    assert all(r.field_key.startswith("pdf/") for r in records)
    assert any("열 위치" in w for w in warnings)
    assert len(stitch_table_records(records).staged_paragraphs) == 4
    assert path.read_bytes() == before


@pytest.mark.parametrize("problem", ["no_class", "no_name", "repeated_number", "extra_line", "cross_boundary"])
def test_actual_pdf_falls_back_for_whole_uncertain_page(tmp_path, problem):
    items = grid_entries()
    if problem == "no_class":
        items.pop(0)
    elif problem == "no_name":
        items.pop(10)
    elif problem == "repeated_number":
        items[9] = (40, 660, "1")
    elif problem == "extra_line":
        items.append((210, 640, "계속함."))
    elif problem == "cross_boundary":
        items[11] = (315, 660, "잘 지냄.")
    path = tmp_path / "ambiguous.pdf"
    path.write_bytes(synthetic_pdf(items))
    warnings = []
    records, names = parse_read_only(path, options(), warnings)
    assert not names and len(records) == 1
    assert not records[0].student_key and records[0].field_state == "uncertain"
    assert any("학생별" in w for w in warnings)
