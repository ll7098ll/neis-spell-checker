"""Offline Excel (.xlsx) report generator (control-char sanitized & formula-injection safe)."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from saenggibu_checker.models import CheckResult

# XML 1.0 illegal ASCII control characters that cause openpyxl IllegalCharacterError
_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_excel_value(val: object) -> object:
    """Strip XML-illegal control characters and neutralize Excel formula prefixes safely."""
    if isinstance(val, (int, float)) or val is None:
        return val
    s = _ILLEGAL_XML_CHARS_RE.sub("", str(val))
    if not s:
        return ""
    if s.startswith("=") or (len(s) > 1 and s[0] in ("+", "-", "@")):
        return f"'{s}"
    return s


def _display_replacement(repl: str, suggestions: list[str]) -> str:
    if repl == " ":
        return "공백 1칸"
    if repl:
        return repl
    if suggestions:
        return ", ".join("공백 1칸" if x == " " else x for x in suggestions[:3])
    return "(대치어 없음)"


def generate_xlsx_report(result: CheckResult, output_path: Path) -> Path:
    """Generate a styled multi-sheet Excel (.xlsx) report for teacher review."""
    wb = Workbook()

    header_fill = PatternFill("solid", fgColor="1E3A8A")
    header_font = Font(name="맑은 고딕", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="맑은 고딕", size=10)
    bold_font = Font(name="맑은 고딕", size=10, bold=True)
    red_font = Font(name="맑은 고딕", size=10, bold=True, color="B91C1C")
    green_font = Font(name="맑은 고딕", size=10, bold=True, color="047857")
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    rule_style_map = {
        "기재 금지어": (PatternFill("solid", fgColor="FEF2F2"), Font(name="맑은 고딕", size=10, bold=True, color="B91C1C")),
        "누가기록 확인": (PatternFill("solid", fgColor="FFF7ED"), Font(name="맑은 고딕", size=10, bold=True, color="C2410C")),
        "특수문자 지양": (PatternFill("solid", fgColor="F5F3FF"), Font(name="맑은 고딕", size=10, bold=True, color="6D28D9")),
        "영문 표기": (PatternFill("solid", fgColor="EFF6FF"), Font(name="맑은 고딕", size=10, bold=True, color="1D4ED8")),
        "명사형 어미": (PatternFill("solid", fgColor="F0FDFA"), Font(name="맑은 고딕", size=10, bold=True, color="0F766E")),
    }

    def style_header(ws, headers: list[str], widths: list[int]) -> None:
        ws.append(headers)
        for col_idx, width in enumerate(widths, start=1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border
            ws.column_dimensions[get_column_letter(col_idx)].width = width
        ws.row_dimensions[1].height = 24
        ws.freeze_panes = "A2"

    # Sheet 1: 요약
    ws_sum = wb.active
    ws_sum.title = "요약"
    style_header(ws_sum, ["항목", "값"], [32, 66])
    rule_counts = Counter(r.rule_type for r in result.local_rule_issues)
    summary_rows = [
        ("원본 파일", str(result.source_path)),
        ("수정표시 결과 파일", str(result.output_hwpx_path)),
        ("한컴오피스 버전", result.hwp_version or "-"),
        ("표시 방식", "수정표시 + 대치어 없음 메모" if result.mark_mode.value == "hybrid" else "원문 보존 · 형광펜+메모"),
        ("원본 무결성(SHA-256)", "일치 (원본 변경 0건)" if result.source_integrity_ok else "불일치 확인 필요"),
        ("수정표시(변경 내용 추적) 건수", result.count_track_changed),
        ("형광펜+메모 표시 건수", result.count_highlight_memo),
        ("미선택/유연 제외 건수", result.count_user_skipped),
        ("화이트리스트 자동 제외 건수", result.count_whitelist_skipped),
        ("기재요령 점검 총 건수", len(result.local_rule_issues)),
        ("  - 기재 금지어", rule_counts.get("기재 금지어", 0)),
        ("  - 누가기록 확인 (행동특성)", rule_counts.get("누가기록 확인", 0)),
        ("  - 명사형 어미", rule_counts.get("명사형 어미", 0)),
        ("  - 영문 표기", rule_counts.get("영문 표기", 0)),
        ("  - 특수문자 지양", rule_counts.get("특수문자 지양", 0)),
        ("자동 추출 학생명 수", len(result.auto_student_names)),
        ("소요 시간(초)", round(result.elapsed_sec, 2)),
    ]
    for r_idx, (k, v) in enumerate(summary_rows, start=2):
        ws_sum.append([sanitize_excel_value(k), sanitize_excel_value(v)])
        ws_sum.cell(r_idx, 1).font = bold_font
        ws_sum.cell(r_idx, 2).font = body_font
        for c in (1, 2):
            ws_sum.cell(r_idx, c).border = border
            ws_sum.cell(r_idx, c).alignment = Alignment(vertical="center", wrap_text=True)

    # Sheet 2: 맞춤법 오탈자
    ws_sp = wb.create_sheet("맞춤법 오탈자")
    style_header(
        ws_sp,
        ["번호", "처리 방식", "위치 / 학생", "원문", "추천 대치어", "오류 유형", "문맥", "도움말 / 사유"],
        [8, 18, 24, 18, 20, 20, 38, 46],
    )
    for item in result.spell_issues:
        sugg = _display_replacement(item.selected_replacement, item.suggestions)
        orig_disp = f"[공백 {len(item.original_word)}칸]" if (item.original_word and not item.original_word.strip()) else item.original_word
        ws_sp.append([
            item.index,
            sanitize_excel_value(item.action.value),
            sanitize_excel_value(item.student_hint or "-"),
            sanitize_excel_value(orig_disp),
            sanitize_excel_value(sugg),
            sanitize_excel_value(item.category),
            sanitize_excel_value(item.context),
            sanitize_excel_value(item.whitelist_reason or item.help_text),
        ])
        r = ws_sp.max_row
        for c in range(1, 9):
            cell = ws_sp.cell(r, c)
            cell.border = border
            cell.font = red_font if c == 4 else (green_font if c == 5 else body_font)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws_sp.auto_filter.ref = f"A1:H{max(1, ws_sp.max_row)}"

    # Sheet 3: 생기부 기재요령 점검
    ws_rl = wb.create_sheet("생기부 기재요령 점검")
    style_header(
        ws_rl,
        ["번호", "규칙 유형", "위치 / 학생", "감지 표현", "주변 문맥", "기재요령 안내"],
        [8, 16, 24, 20, 42, 48],
    )
    for idx, r_item in enumerate(result.local_rule_issues, start=1):
        ws_rl.append([
            idx,
            sanitize_excel_value(r_item.rule_type),
            sanitize_excel_value(r_item.location),
            sanitize_excel_value(r_item.matched_text),
            sanitize_excel_value(r_item.context),
            sanitize_excel_value(r_item.recommendation),
        ])
        r = ws_rl.max_row
        for c in range(1, 7):
            cell = ws_rl.cell(r, c)
            cell.border = border
            if c == 2 and r_item.rule_type in rule_style_map:
                fill_r, font_r = rule_style_map[r_item.rule_type]
                cell.fill = fill_r
                cell.font = font_r
            elif c == 4:
                cell.font = red_font
            else:
                cell.font = body_font
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws_rl.auto_filter.ref = f"A1:F{max(1, ws_rl.max_row)}"

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    return output_path
