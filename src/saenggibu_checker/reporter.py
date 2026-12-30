"""Offline Excel (.xlsx) report generator (control-char sanitized, formula-injection safe, includes Officer Period Audit sheet)."""

from __future__ import annotations

import re
from dataclasses import replace
from collections import Counter, defaultdict

from collections.abc import Callable
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from saenggibu_checker.models import CheckResult, MarkMode, RuleSeverity, ScanResult, SpellIssue, LocalRuleIssue, OfficerRecord
from saenggibu_checker.security import sha256_file
from .private_checks import PRIVATE_IDS, sensitive_text

# XML 1.0 illegal ASCII control characters that cause openpyxl IllegalCharacterError
_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_excel_value(val: object) -> object:
    """Strip XML-illegal control characters and neutralize Excel formula prefixes safely."""
    if isinstance(val, (int, float)) or val is None:
        return val
    s = _ILLEGAL_XML_CHARS_RE.sub("", str(val))
    if not s:
        return ""
    stripped = s.lstrip()
    if stripped.startswith("=") or (len(stripped) > 1 and stripped.startswith(("+", "-", "@"))):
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


_HIDDEN = "개별 확인 · 원문 생략"


def _safe_report(result: CheckResult, scan: ScanResult | None = None) -> CheckResult:
    """Hide recognized sensitive fields, also when only another issue was exported."""
    full = scan or result
    hidden = {r.field_key for r in full.records if sensitive_text(r.text, *r.raw_paragraphs)}
    hidden.update(item.field_key for item in full.local_rule_issues if item.rule_id in PRIVATE_IDS)

    def safe_spell(i):
        if i.field_key in hidden or sensitive_text(
            i.context, i.staged_para_text, i.help_text, i.original_word,
            i.selected_replacement, i.whitelist_reason, i.student_hint, *i.suggestions,
        ):
            return replace(i, original_word=_HIDDEN, display_original="", selected_replacement="",
                           suggestions=[], context="", help_text=_HIDDEN, whitelist_reason="",
                           category="개별 확인", student_hint=i.student_key, apply_reason="")
        return i

    def safe_rule(i):
        if i.field_key in hidden or i.rule_id in PRIVATE_IDS or sensitive_text(
            i.orig_para_text, i.context, i.matched_text, i.recommendation, i.location, i.rule_type,
        ):
            return replace(i, matched_text=_HIDDEN, context="", recommendation=_HIDDEN,
                           rule_type="개별 확인", location=i.student_key, subject="", basis="",
                           rule_id="개별 확인", apply_reason="")
        return i

    def safe_officer(i):
        if sensitive_text(i.context, i.role_text, i.period_text, i.location, *i.notes):
            return replace(i, context="", notes=[_HIDDEN], role_text="", period_text="", location=i.student_key)
        return i

    return replace(result, spell_issues=[safe_spell(i) for i in result.spell_issues],
                   local_rule_issues=[safe_rule(i) for i in result.local_rule_issues],
                   officer_records=[safe_officer(i) for i in result.officer_records],
                   warnings=[_HIDDEN if sensitive_text(w) else w for w in result.warnings])


def _flag(value: bool) -> str:
    return "예" if value else "아니요"


def _rule_name(item: SpellIssue | LocalRuleIssue) -> str:
    return item.rule_id or (item.kind.value if isinstance(item, SpellIssue) else item.rule_type)


def _students(items):
    return {i.student_key for i in items if i.student_key}


def generate_xlsx_report(
    result: CheckResult, output_path: Path, *, guard: Callable[[], None] | None = None,
) -> Path:
    """Generate a styled multi-sheet Excel (.xlsx) report for teacher review."""
    wb = Workbook()
    result = _safe_report(result)
    # max_row scans the populated worksheet. Enumerate from the first data
    # row instead of rescanning thousands of rows after every append.
    top_alignment = Alignment(vertical="top", wrap_text=True)

    def check_progress(row: int) -> None:
        if guard and row % 64 == 0:
            guard()

    header_fill = PatternFill("solid", fgColor="1E3A8A")
    header_font = Font(name="맑은 고딕", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="맑은 고딕", size=10)
    bold_font = Font(name="맑은 고딕", size=10, bold=True)
    red_font = Font(name="맑은 고딕", size=10, bold=True, color="B91C1C")
    green_font = Font(name="맑은 고딕", size=10, bold=True, color="047857")
    amber_font = Font(name="맑은 고딕", size=10, bold=True, color="B45309")
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    rule_style_map = {
        "타 학생 이름 혼입": (PatternFill("solid", fgColor="FEE2E2"), Font(name="맑은 고딕", size=10, bold=True, color="991B1B")),
        "기재 금지어": (PatternFill("solid", fgColor="FEF2F2"), Font(name="맑은 고딕", size=10, bold=True, color="B91C1C")),
        "임원기록 표기": (PatternFill("solid", fgColor="EEF2FF"), Font(name="맑은 고딕", size=10, bold=True, color="3730A3")),
        "괄호·따옴표 짝": (PatternFill("solid", fgColor="FEF3C7"), Font(name="맑은 고딕", size=10, bold=True, color="92400E")),
        "바이트 초과": (PatternFill("solid", fgColor="FEE2E2"), Font(name="맑은 고딕", size=10, bold=True, color="B91C1C")),
        "누가기록 확인": (PatternFill("solid", fgColor="FFF7ED"), Font(name="맑은 고딕", size=10, bold=True, color="C2410C")),
        "특수문자 지양": (PatternFill("solid", fgColor="F5F3FF"), Font(name="맑은 고딕", size=10, bold=True, color="6D28D9")),
        "영문 표기": (PatternFill("solid", fgColor="EFF6FF"), Font(name="맑은 고딕", size=10, bold=True, color="1D4ED8")),
        "명사형 어미": (PatternFill("solid", fgColor="F0FDFA"), Font(name="맑은 고딕", size=10, bold=True, color="0F766E")),
        "중복 표현": (PatternFill("solid", fgColor="FEFCE8"), Font(name="맑은 고딕", size=10, bold=True, color="854D0E")),
        "시점·날짜 확인": (PatternFill("solid", fgColor="F1F5F9"), Font(name="맑은 고딕", size=10, bold=True, color="334155")),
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
    style_header(ws_sum, ["항목", "값"], [34, 68])
    rule_counts = Counter(r.rule_type for r in result.local_rule_issues)
    off_warn_cnt = sum(1 for o in result.officer_records if o.status != "정상")
    summary_rows = [
        ("원본 파일", _HIDDEN if sensitive_text(str(result.source_path)) else str(result.source_path)),
        ("수정표시 결과 파일", _HIDDEN if sensitive_text(str(result.output_hwpx_path)) else str(result.output_hwpx_path) if result.output_hwpx_path else "검토 보고서 전용"),
        ("한컴오피스 버전", result.hwp_version or "-"),
        ("실행 호환 모드", result.engine_mode or "-"),
        ("한컴 PC 사용자 사전 진단", result.hancom_user_dict_notice or "개인 사용자 사전 미감지 (정상)"),
        ("일람표 페이지 잘림 연결 건수", result.stitched_cell_count),
        ("표시 방식", "수정표시 + 대치어 없음 메모" if result.mark_mode.value == "hybrid" else "원문 보존 · 형광펜+메모"),
        ("원본 무결성(SHA-256)", "일치 (원본 변경 0건)" if result.source_integrity_ok else "불일치 확인 필요"),
        ("수정표시(변경 내용 추적) 건수", result.count_track_changed),
        ("오탈자 형광펜+메모 표시 건수", result.count_highlight_memo),
        ("기재요령 형광펜+메모 표시 건수", result.count_rule_marked),
        ("미선택/유연 제외 건수", result.count_user_skipped),
        ("자동 제외(성명·동아리명·임원표기) 건수", result.count_whitelist_skipped),
        ("임원기록 추출 건수 (확인 필요)", f"{len(result.officer_records)}건 (확인 필요 {off_warn_cnt}건)"),
        ("기재요령·구조 점검 총 건수", len(result.local_rule_issues)),
        *[(f"  - {name}", count) for name, count in sorted(rule_counts.items())],
        ("자동 추출 학생명 수", len(result.auto_student_names)),
        ("보고서 작성 전 소요 시간(초)", round(result.elapsed_sec, 2)),
    ]
    groups = {}
    for item in result.local_rule_issues:
        if item.group_id:
            groups.setdefault(item.group_id, []).append(item)
    level = {"elementary": "초등", "middle": "중등", "high": "고등"}.get(result.school_level, "미확정")
    summary_rows.extend([
        ("적용 기준", f"{result.school_year}학년도 {level}"),
        ("검사 범위", " · ".join(result.inspection_scope)),
        ("중복 묶음 수", len(groups)),
        ("문서 반영 보류", result.count_report_only),
        ("검토 전용", sum(x.review_only for x in (*result.spell_issues, *result.local_rule_issues))),
    ])
    issues = [*result.spell_issues, *result.local_rule_issues]
    summary_rows.extend([("지적 학생 수", len(_students(issues))),
                         ("확인 완료", sum(x.reviewed for x in issues)),
                         ("반영 선택", sum(x.selected and not x.review_only for x in issues))])
    grouped = defaultdict(list)
    for x in issues:
        grouped[_rule_name(x)].append(x)
    for key, rows in sorted(grouped.items()):
        summary_rows.append((f"규칙 · {key}", f"{len(rows)}건 · 학생 {len(_students(rows))}명 · "
                             f"확인 완료 {sum(x.reviewed for x in rows)}건"))
    summary_rows.extend(("확인 사항", msg) for msg in dict.fromkeys(result.warnings))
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
        ["번호", "처리 방식", "위치 / 학생", "원문", "추천 대치어", "오류 유형", "문맥", "도움말 / 사유", "지적 ID", "학생 키", "반영 안내", "확인 완료", "반영 선택", "규칙 ID"],
        [8, 18, 24, 18, 20, 22, 38, 46, 14, 18, 42, 13, 13, 22],
    )
    for r, item in enumerate(result.spell_issues, start=2):
        check_progress(r)
        sugg = _display_replacement(item.selected_replacement, item.suggestions)
        orig_raw = item.display_original or item.original_word
        orig_disp = f"[공백 {len(orig_raw)}칸]" if (orig_raw and not orig_raw.strip()) else orig_raw
        ws_sp.append([
            item.index,
            sanitize_excel_value("검토 전용" if item.review_only else item.action.value),
            sanitize_excel_value(item.student_hint or "-"),
            sanitize_excel_value(orig_disp),
            sanitize_excel_value(sugg),
            sanitize_excel_value(item.category),
            sanitize_excel_value(item.context),
            sanitize_excel_value(item.whitelist_reason or item.help_text),
            sanitize_excel_value(item.issue_id),
            sanitize_excel_value(item.student_key),
            sanitize_excel_value(item.apply_reason),
            _flag(item.reviewed), _flag(item.selected and not item.review_only), sanitize_excel_value(item.rule_id),
        ])
        for c in range(1, 15):
            cell = ws_sp.cell(r, c)
            cell.border = border
            cell.font = red_font if c == 4 else (green_font if c == 5 else body_font)
            cell.alignment = top_alignment
    ws_sp.auto_filter.ref = f"A1:N{max(1, ws_sp.max_row)}"

    # Sheet 3: 생기부 기재요령 점검
    ws_rl = wb.create_sheet("생기부 기재요령 점검")
    style_header(
        ws_rl,
        ["번호", "심각도", "규칙 유형", "HWPX 반영", "위치 / 학생", "감지 표현", "주변 문맥", "기재요령 안내", "지적 ID", "학생 키", "교과", "근거", "반영 안내", "묶음 ID", "규칙 ID", "확인 완료", "반영 선택"],
        [8, 12, 18, 14, 24, 22, 40, 50, 14, 18, 18, 30, 40, 32, 24, 13, 13],
    )
    for idx, r_item in enumerate(result.local_rule_issues, start=1):
        check_progress(idx)
        ws_rl.append([
            idx,
            sanitize_excel_value(r_item.severity.value),
            sanitize_excel_value(r_item.rule_type),
            sanitize_excel_value("검토 전용" if r_item.review_only else r_item.action.value),
            sanitize_excel_value(r_item.location),
            sanitize_excel_value(r_item.matched_text),
            sanitize_excel_value(r_item.context),
            sanitize_excel_value(r_item.recommendation),
            *[sanitize_excel_value(v) for v in (r_item.issue_id, r_item.student_key, r_item.subject, r_item.basis,
                                                r_item.apply_reason, r_item.group_id, r_item.rule_id)],
            _flag(r_item.reviewed), _flag(r_item.selected and not r_item.review_only),
        ])
        r = idx + 1
        for c in range(1, 18):
            cell = ws_rl.cell(r, c)
            cell.border = border
            if c == 2:
                cell.font = red_font if r_item.severity == RuleSeverity.HIGH else amber_font
            elif c == 3 and r_item.rule_type in rule_style_map:
                fill_r, font_r = rule_style_map[r_item.rule_type]
                cell.fill = fill_r
                cell.font = font_r
            elif c == 6:
                cell.font = red_font
            else:
                cell.font = body_font
            cell.alignment = top_alignment
    ws_rl.auto_filter.ref = f"A1:Q{max(1, ws_rl.max_row)}"

    # Sheet 4: 임원기록 기간 대조 (created whenever officer records exist!)
    if result.officer_records:
        ws_off = wb.create_sheet("임원기록 기간 대조")
        style_header(
            ws_off,
            ["번호", "학생명", "위치", "임원 명칭", "기재된 기간", "학기 구분", "검증 상태", "확인 사항 / 문맥"],
            [8, 14, 24, 22, 26, 12, 14, 52],
        )
        ok_fill = PatternFill("solid", fgColor="ECFDF5")
        warn_fill = PatternFill("solid", fgColor="FEF2F2")
        for idx, o in enumerate(result.officer_records, start=1):
            check_progress(idx)
            detail = " / ".join(o.notes) if o.notes else o.context
            ws_off.append([
                idx,
                sanitize_excel_value(o.student_name),
                sanitize_excel_value(o.location),
                sanitize_excel_value(o.role_text),
                sanitize_excel_value(o.period_text),
                sanitize_excel_value(o.semester_hint),
                sanitize_excel_value(o.status),
                sanitize_excel_value(detail),
            ])
            r = idx + 1
            for c in range(1, 9):
                cell = ws_off.cell(r, c)
                cell.border = border
                if c == 7:
                    if o.status == "정상":
                        cell.fill = ok_fill
                        cell.font = green_font
                    else:
                        cell.fill = warn_fill
                        cell.font = red_font
                else:
                    cell.font = bold_font if c in (2, 5) else body_font
                cell.alignment = top_alignment
        ws_off.auto_filter.ref = f"A1:H{max(1, ws_off.max_row)}"

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if groups:
        ws_dups = wb.create_sheet("중복 묶음")
        style_header(ws_dups, ["묶음 ID", "구분", "교과", "학생 수", "학생 키", "개별 지적 ID", "비교 문구"],
                     [32, 20, 20, 12, 38, 36, 70])
        for idx, (group_id, members) in enumerate(groups.items(), start=1):
            check_progress(idx)
            keys = list(dict.fromkeys(r.student_key or r.student_name for r in members))
            item = members[0]
            values = [group_id, item.rule_type, item.subject, len(keys), ", ".join(keys),
                      ", ".join(r.issue_id for r in members),
                      _HIDDEN if any(m.matched_text == _HIDDEN for m in members) else item.matched_text]
            ws_dups.append([sanitize_excel_value(v) for v in values])
        ws_dups.auto_filter.ref = ws_dups.dimensions
    if guard:
        guard()
    wb.save(output_path)
    return output_path


def make_review_result(
    scan: ScanResult, spell_issues: list[SpellIssue], local_rule_issues: list[LocalRuleIssue],
    officer_records: list[OfficerRecord],
) -> CheckResult:
    """Snapshot the explicit export selection. Do not copy filtered-out students to a report."""
    keys = {i.student_key for i in [*spell_issues, *local_rule_issues, *officer_records] if i.student_key}
    names = {r.student_name for r in scan.records if r.student_key in keys and r.student_name}
    current_hash = sha256_file(scan.source_path)
    if scan.source_sha256 != current_hash:
        raise ValueError("원본이 변경되어 다시 분석해야 합니다.")
    return CheckResult(
        source_path=scan.source_path, output_hwpx_path=None, source_sha256_before=scan.source_sha256,
        source_sha256_after=current_hash, hwp_version=scan.hwp_version, spacing_policy=scan.spacing_policy,
        mark_mode=scan.options_snapshot.mark_mode if scan.options_snapshot else MarkMode.HYBRID,
        auto_student_names=sorted(names), spell_issues=spell_issues, local_rule_issues=local_rule_issues,
        officer_records=officer_records, elapsed_sec=scan.elapsed_sec, engine_mode=scan.engine_mode,
        warnings=[w for w in [scan.read_only_reason, *scan.warnings] if w],
        inspection_scope=[*scan.inspection_scope, f"내보낸 지적의 학생 수 {len(keys)}명"],
        school_level=scan.school_level, school_year=scan.school_year, stitched_cell_count=scan.stitched_cell_count,
    )


def export_review_report(
    scan: ScanResult, output_path: Path, spell_issues: list[SpellIssue],
    local_rule_issues: list[LocalRuleIssue], officer_records: list[OfficerRecord],
    *, guard: Callable[[], None] | None = None,
) -> Path:
    """Write a review-only report without overwriting any input or previous result."""
    from tempfile import TemporaryDirectory

    from saenggibu_checker.pipeline import _publish

    result = _safe_report(make_review_result(scan, spell_issues, local_rule_issues, officer_records), scan)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".neis-report-", dir=output_path.parent) as d:
        report = generate_xlsx_report(result, Path(d) / "report.xlsx", guard=guard)
        if guard:
            guard()
        if sha256_file(scan.source_path) != scan.source_sha256:
            raise ValueError("보고서 생성 중 원본이 변경되어 다시 분석해야 합니다.")
        return _publish(report, output_path.parent, output_path.stem, ".xlsx")


def export_combined_report(
    entries: list[tuple[ScanResult, list[SpellIssue], list[LocalRuleIssue], list[OfficerRecord]]],
    output_path: Path, *, guard: Callable[[], None] | None = None,
) -> Path:
    """Save only the selected view, separating students and group IDs by source."""
    from tempfile import TemporaryDirectory

    from .pipeline import _publish

    if not entries:
        raise ValueError("내보낼 문서가 없습니다.")
    workbook = Workbook()
    summary = workbook.active
    summary.title = "파일별 요약"
    summary.append(["파일 번호", "파일명", "기준", "지적 학생 수", "맞춤법", "기재요령", "확인 완료", "반영 선택", "임원기록", "검사 범위"])
    by_rule = workbook.create_sheet("규칙별 통계")
    by_rule.append(["규칙 ID 또는 유형", "파일 수", "학급 수", "지적 학생 수", "건수", "확인 완료", "반영 선택"])
    detail = workbook.create_sheet("통합 검토 목록")
    detail.append(["파일 번호", "파일명", "학생 키", "위치", "지적 ID", "분류", "규칙 ID", "등급", "감지 표현",
                   "교정 후보 또는 안내", "확인 완료", "반영 선택", "검토 전용", "묶음 ID", "반영 안내"])
    officers = workbook.create_sheet("임원기록 기간 대조")
    officers.append(["파일 번호", "파일명", "학생 키", "임원 명칭", "기간", "학기", "상태", "안내"])
    grouped = defaultdict(list)

    def append(sheet, row):
        sheet.append([sanitize_excel_value(v) for v in row])

    for n, (scan, spells, rules, records) in enumerate(entries, 1):
        if guard:
            guard()
        chosen = _safe_report(make_review_result(scan, spells, rules, records), scan)
        name = scan.source_path.name
        if sensitive_text(name):
            name = f"자료 {n}"
        issues = [*chosen.spell_issues, *chosen.local_rule_issues]
        level = {"elementary": "초등", "middle": "중등", "high": "고등"}.get(scan.school_level, "미확정")
        append(summary, [n, name, f"{scan.school_year} {level}", len(_students(issues)), len(spells), len(rules),
                         sum(x.reviewed for x in issues), sum(x.selected and not x.review_only for x in issues),
                         len(records), " · ".join(chosen.inspection_scope)])
        for index, item in enumerate(issues):
            if guard and index % 64 == 0:
                guard()
            grouped[_rule_name(item)].append((n, item))
            if isinstance(item, SpellIssue):
                fields = [item.student_hint, item.issue_id, item.category, item.rule_id, item.kind.value,
                          item.display_original or item.original_word,
                          _display_replacement(item.selected_replacement, item.suggestions)]
                group_id = ""
            else:
                fields = [item.location, item.issue_id, item.rule_type, item.rule_id, item.severity.value,
                          item.matched_text, item.recommendation]
                group_id = f"{n}/{item.group_id}" if item.group_id else ""
            append(detail, [n, name, item.student_key, *fields, _flag(item.reviewed),
                            _flag(item.selected and not item.review_only), _flag(item.review_only),
                            group_id, item.apply_reason])
        for officer in chosen.officer_records:
            append(officers, [n, name, officer.student_key, officer.role_text, officer.period_text,
                              officer.semester_hint, officer.status, " / ".join(officer.notes)])
    for rule, members in sorted(grouped.items()):
        people = {(n, key) for n, item in members for key in _students([item])}
        classes = {(n, key.rsplit("/", 1)[0]) for n, key in people if not key.startswith("unknown/") and key.count("/") == 2}
        append(by_rule, [rule, len({n for n, _ in members}), len(classes), len(people), len(members),
                         sum(x.reviewed for _, x in members),
                         sum(x.selected and not x.review_only for _, x in members)])
    for sheet, widths in (
        (summary, [12, 30, 15, 15, 12, 12, 14, 14, 12, 65]),
        (by_rule, [40, 12, 12, 15, 12, 14, 14]),
        (detail, [12, 28, 16, 32, 14, 23, 24, 20, 25, 50, 14, 14, 14, 32, 40]),
        (officers, [12, 28, 16, 22, 30, 12, 17, 46]),
    ):
        sheet.freeze_panes = "C2" if sheet is detail else "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for c, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(c)].width = width
            sheet.cell(1, c).font = Font(color="FFFFFF", bold=True)
            sheet.cell(1, c).fill = PatternFill("solid", fgColor="21556B")
        sheet.row_dimensions[1].height = 24
        align = Alignment(wrap_text=True, vertical="top")
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = align
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".neis-report-", dir=output_path.parent) as d:
        path = Path(d) / "combined.xlsx"
        workbook.save(path)
        if guard:
            guard()
        for scan, *_ in entries:
            if sha256_file(scan.source_path) != scan.source_sha256:
                raise ValueError("통합 보고서를 만드는 중 원본이 변경되었습니다. 다시 분석하세요.")
        return _publish(path, output_path.parent, output_path.stem, ".xlsx")
