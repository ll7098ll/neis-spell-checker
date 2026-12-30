"""Filtered review statistics and a print list without source paragraphs."""
from __future__ import annotations

from collections import Counter, defaultdict
from html import escape

from .models import IssueKind, RuleSeverity, SpellIssue
from .private_checks import sensitive_text


def _table(headers, rows) -> str:
    header = "".join(f'<th bgcolor="#e2e8f0">{escape(text)}</th>' for text in headers)
    parts = [f'<table width="100%" cellspacing="1" cellpadding="5"><thead><tr>{header}</tr></thead>']
    for i, row in enumerate(rows):
        color = "#ffffff" if i % 2 else "#f1f5f9"
        cells = "".join(f'<td bgcolor="{color}">{escape(str(value))}</td>' for value in row)
        parts.append(f"<tr>{cells}</tr>")
    return "".join(parts) + "</table>"


def _private(item):
    return item.rule_id.startswith("sv-") or item.rule_id == "att-disease"


def _level(item):
    if isinstance(item, SpellIssue) and item.kind == IssueKind.REVIEW_SPELLING:
        return IssueKind.REVIEW_SPELLING.value
    return "오탈자" if isinstance(item, SpellIssue) else item.severity.value


def _kind(item):
    if _private(item):
        return "개별 확인"
    return item.kind.value if isinstance(item, SpellIssue) else item.rule_type


def review_statistics(docs) -> str:
    if not docs:
        return "<h3>현재 필터에 맞는 항목이 없습니다.</h3>"
    counts, done = Counter(), Counter()
    students = defaultdict(set)
    classes, people = set(), set()
    officers = 0
    levels = Counter()
    for scan, spells, rules, records in docs:
        officers += len(records)
        for item in (*spells, *rules):
            key = _level(item), _kind(item), "" if _private(item) else item.rule_id
            levels[key[0]] += 1
            counts[key] += 1
            done[key] += item.reviewed
            if item.student_key:
                student = scan.source_path, item.student_key
                people.add(student)
                students[key].add(student)
                if not item.student_key.startswith("unknown/") and item.student_key.count("/") == 2:
                    classes.add((scan.source_path, item.student_key.rsplit("/", 1)[0]))
    order = [level.value for level in RuleSeverity] + ["오탈자", IssueKind.REVIEW_SPELLING.value]
    headline = (
        f"<h2>현재 필터 · 지적 {sum(counts.values())}건</h2>"
        f"<p>파일 {len(docs)}개 · 식별된 학급 {len(classes)}개 · 지적 학생 {len(people)}명 · "
        f"확인 완료 {sum(done.values())}건 · 별도 임원기록 {officers}건</p>"
        "<p>같은 학생의 여러 지적은 학생 수에서 한 번만 셉니다. 파일이 다르면 따로 세며 "
        "학생이 식별되지 않은 자료는 지적 건수에만 포함합니다.</p>"
        "<h3>" + "　 · 　".join(f"{name} {levels[name]}건" for name in order) + "</h3>"
    )
    rows = [
        (key[0], key[1], key[2] or "—", counts[key], len(students[key]), done[key])
        for key in sorted(counts, key=lambda k: (order.index(k[0]), -counts[k], k[1:]))
    ]
    return headline + _table(("등급", "점검 기준", "규칙 ID", "건수", "학생 수", "확인 완료"), rows)


def print_list_html(docs) -> str:
    """Use student keys and finding IDs. Never print the full field or its context."""
    output = [
        "<h2>학교생활기록부 검토 목록</h2>",
        "<p>현재 필터 기준 · 학생 정보가 포함될 수 있습니다. 검토가 끝나면 출력물을 안전하게 폐기하세요.</p>",
    ]
    for number, (scan, spells, rules, officers) in enumerate(docs, 1):
        # A private finding may be filtered out while a spelling finding from
        # the same field remains. Check the full scan before formatting a row.
        hidden = {r.field_key for r in scan.local_rule_issues if _private(r)}
        hidden.update(r.field_key for r in scan.records if sensitive_text(r.text, *r.raw_paragraphs))
        name = scan.source_path.name
        label = f"자료 {number}" if sensitive_text(name) else name
        output.append(f"<h3>{escape(label)} · 지적 {len(spells) + len(rules)}건 · 임원기록 {len(officers)}건</h3>")
        rows = []
        for item in (*spells, *rules):
            if isinstance(item, SpellIssue):
                text = item.original_word
                advice = item.help_text or item.category
                if item.selected_replacement:
                    advice = f"교정 후보 {item.selected_replacement} · {advice}"
            else:
                text = item.matched_text
                advice = item.recommendation
            kind = _kind(item)
            if item.field_key in hidden or _private(item) or sensitive_text(item.context, text, kind, advice):
                kind, advice = "개별 확인", "내용 생략 · 앱의 지적 ID로 확인하세요."
            key = item.student_key if item.student_key and not sensitive_text(item.student_key) else "—"
            rows.append((key, item.issue_id, _level(item), kind, advice,
                         "완료" if item.reviewed else "미확인"))
        for item in officers:
            advice = "임원기록 대조표에서 기간 확인"
            key = item.student_key if item.student_key and not sensitive_text(item.student_key) else "—"
            status = "확인 필요" if sensitive_text(item.status) else item.status
            rows.append((key, "—", "임원", "기간 대조", advice, status))
        output.append(_table(("학생 키", "지적 ID", "등급", "점검 기준", "확인 안내", "상태"), rows))
    return "".join(output)


def print_preview(parent, docs):
    from PySide6.QtGui import QTextDocument
    from PySide6.QtPrintSupport import QPrinter, QPrintPreviewDialog

    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    document = QTextDocument()
    document.setHtml(print_list_html(docs))
    preview = QPrintPreviewDialog(printer, parent)
    preview.setWindowTitle("현재 필터 · 인쇄 전에 학생 정보와 출력 대상을 확인하세요")
    preview.resize(980, 720)
    preview.paintRequested.connect(document.print_)
    preview.exec()
    preview.deleteLater()
