"""Student and duplicate views backed by the findings shared with the review tables."""

from __future__ import annotations

from collections import defaultdict
from html import escape
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QTextBlockFormat, QTextCursor
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMenu, QPushButton, QSizePolicy, QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

from .class_checks import domain, split_subjects
from .hwpx_parser import NAME_HEADER_KEYWORDS
from .models import (
    CellRecord, IssueAction, IssueKind, LocalRuleIssue, OfficerRecord, RuleSeverity,
    ScanResult, SpellIssue, StitchedParagraph,
)
from .review_rules import compute_neis_bytes
from .review_guidance import explanation, guidance
from .review_widgets import PRIORITIES, PRIORITY_LABELS, ROW_ROLE, ReviewRow, ReviewRows, SourceReader
from .desktop_style import ModernCheckBox, ModernComboBox
from .record_checks import _att_key, _number

Finding = SpellIssue | LocalRuleIssue
StudentId = tuple[Path, str]
LEVEL_NAMES = {"elementary": "초등", "middle": "중등", "high": "고등"}


SMALL_BUTTON = """
    QPushButton { font-size: 13px; color: #006D65; background: white;
                  padding: 4px 7px; border: 1px solid #C9D9DF; border-radius: 6px; }
    QPushButton:hover { background: #E4F5F1; }
    QPushButton:focus { border-color: #006D65; }
    QPushButton:checked { color: #006D65; background: #E4F5F1; border-color: #006D65; }
    QPushButton:disabled { color: #788C97; background: #F2F6F8; }
"""


def visible_spaces(text):
    if text and not text.strip():
        return f"공백 {len(text)}칸"
    return text.replace(" ", "·") if "  " in text or text.strip() != text else text


class SeverityFilter(QPushButton):
    """Allow any combination of spelling and guideline severity filters."""

    changed = Signal()

    def __init__(self):
        super().__init__("모든 등급")
        self.setAccessibleName("등급 복수 선택")
        self.setMinimumWidth(114)
        self.setMaximumWidth(135)
        menu = QMenu(self)
        menu.addAction("모든 등급", self.reset)
        menu.addSeparator()
        self.actions_by_key = {}
        for key, name in [("spell", "맞춤법 전체"), ("candidate", IssueKind.REVIEW_SPELLING.value),
                          *((s.value, s.value) for s in RuleSeverity)]:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.triggered.connect(self._update)
            self.actions_by_key[key] = action
        self.setMenu(menu)

    def currentData(self):
        return frozenset(key for key, action in self.actions_by_key.items() if action.isChecked())

    def reset(self):
        for action in self.actions_by_key.values():
            action.setChecked(False)
        self._update()

    def _update(self):
        names = [a.text() for a in self.actions_by_key.values() if a.isChecked()]
        self.setText(f"등급 {len(names)}개" if len(names) > 1 else names[0] if names else "모든 등급")
        self.setToolTip(" · ".join(names) or "모든 등급 · 여러 항목을 함께 선택할 수 있습니다.")
        self.changed.emit()


def attendance_summary(records):
    cells = defaultdict(list)
    for rec in records:
        key = _att_key(rec)
        if key:
            cells[key].append(rec)
    if not cells:
        return ""
    values = []
    for key, title in (("days", "수업일수"), ("abs", "결석"), ("late", "지각"), ("early", "조퇴"), ("skip", "결과")):
        records = cells[key]
        n = None
        if records and all(r.field_state == "present" for r in records):
            n = _number(records) if key == "days" else _number(records, grouped=True)
        values.append(f"{title} {n if n is not None else '—'}")
    return " · ".join(values)


def review_field(rec: CellRecord) -> bool:
    if not rec.is_system_cell:
        return True
    role = "".join(rec.column_role.split())
    return bool(rec.student_key) and role not in (
        *NAME_HEADER_KEYWORDS, "번호", "학번", "학년", "반", "헤더", "메타",
    )


def markable(issue: Finding) -> bool:
    if issue.review_only or issue.action == IssueAction.WHITELIST_SKIPPED:
        return False
    return isinstance(issue, SpellIssue) or bool(issue.matched_text and issue.rule_type != "바이트 초과")


def _highlight_targets(item: Finding):
    return item.segment_targets or [dict(
        section_name=item.section_name, para_uid=item.para_uid,
        char_start=item.char_start, char_end=item.char_end,
        fragment_text=item.original_word if isinstance(item, SpellIssue) else item.matched_text,
    )]


def overlapping_findings(selected: Finding, issues: list[Finding], visible: set[int]):
    """Compare source ranges, including findings continued across pages."""
    def ranges(item):
        for t in _highlight_targets(item):
            uid, section = t.get("para_uid"), t.get("section_name")
            start, end = t.get("char_start"), t.get("char_end")
            if (section and all(type(v) is int for v in (uid, start, end))
                    and uid >= 0 and 0 <= start < end):
                yield section, uid, start, end

    current = list(ranges(selected))
    if not current:
        return
    for other in issues:
        if other is selected or id(other) not in visible or other.action == IssueAction.WHITELIST_SKIPPED:
            continue
        if any(s1 == s2 and u1 == u2 and a < d and c < b
               for s1, u1, a, b in current for s2, u2, c, d in ranges(other)):
            yield other


def label(issue: Finding) -> str:
    if isinstance(issue, SpellIssue):
        return f"{issue.kind.value} · {issue.display_original or issue.original_word}"
    return f"{issue.severity.value} · {issue.rule_type} · {issue.matched_text or issue.subject}"


@dataclass
class Student:
    scan: ScanResult
    key: str
    records: list[CellRecord] = field(default_factory=list)
    issues: list[Finding] = field(default_factory=list)

    @property
    def class_label(self) -> str:
        rec = self.records[0] if self.records else None
        if rec and rec.class_no:
            return (f"{rec.grade}학년 " if rec.grade else "") + f"{rec.class_no}반"
        return "반 미확정"

    @property
    def name(self) -> str:
        if self.records:
            rec = self.records[0]
            number = f"{rec.student_no}번 " if rec.student_no else ""
            return number + (next((r.student_name for r in self.records if r.student_name), "") or "성명 미확정")
        return "기타 · 학생 미확정"

    @property
    def title(self) -> str:
        if self.records and not self.records[0].student_key and self.records[0].section_name.startswith("pdf/"):
            return self.records[0].location
        return f"{self.class_label}  {self.name}"


class ReviewIndex:
    """Keep source identifiers local to each file, even for identically named students."""

    def __init__(self, scans: list[ScanResult]):
        self.students: dict[StudentId, Student] = {}
        self.owner: dict[int, StudentId] = {}
        self.records: dict[int, CellRecord] = {}
        self.subjects = {}
        self.subject_for_issue = {}
        self.paragraphs: dict[int, list[StitchedParagraph]] = defaultdict(list)
        self.source_lines: dict[int, dict[int, str]] = {}
        self.reviewed: set[int] = set()
        self.initial_decisions: dict[int, tuple[bool, str | None]] = {}
        for scan in scans:
            fields = {}
            field_owners = {}
            positions = defaultdict(list)
            for rec in scan.records:
                if rec.is_system_cell and not rec.student_key:
                    continue
                key = rec.student_key
                if not key and (rec.student_name or rec.field_state == "uncertain"):
                    key = (f"source:{rec.field_key}" if rec.table_index is None and rec.field_key
                           else f"row:{rec.table_index}/{rec.row_index}")
                student_id = (scan.source_path, key)
                self.students.setdefault(student_id, Student(scan, key)).records.append(rec)
                if rec.field_key:
                    fields[rec.field_key] = rec
                    field_owners[rec.field_key] = key
            for sp in scan.staged_paragraphs:
                self.paragraphs[id(sp.primary_record)].append(sp)
                for seg in sp.segments:
                    original = seg.cell_record
                    if id(original) not in self.source_lines:
                        self.source_lines[id(original)] = dict(zip(original.para_uids, original.raw_paragraphs))
            for rec in scan.records:
                if domain(rec) != "subj":
                    continue
                lines = self.paragraphs.get(id(rec), [])
                text = "\n".join(sp.virtual_text for sp in lines) if lines else rec.text
                parts = split_subjects(text, rec.sub_key)
                self.subjects[id(rec)] = [part for part in parts if part.name]
                offset = 0
                for sp in lines:
                    for seg in sp.segments:
                        positions[seg.section_name, seg.para_uid].append((rec, seg, offset))
                    offset += len(sp.virtual_text) + 1
            for item in (*scan.spell_issues, *scan.local_rule_issues, *scan.officer_records):
                rec = fields.get(getattr(item, "field_key", ""))
                if isinstance(item, OfficerRecord):
                    candidates = [r for r in scan.records if r.student_key == item.student_key and r.location == item.location]
                    if len(candidates) == 1:
                        rec = candidates[0]
                key = item.student_key or (field_owners.get(rec.field_key, "") if rec else "")
                student_id = (scan.source_path, key)
                self.owner[id(item)] = student_id
                if rec and (rec.student_key == key or (not item.student_key and not rec.student_key)):
                    self.records[id(item)] = rec
                if not isinstance(item, OfficerRecord):
                    self.initial_decisions[id(item)] = (
                        item.selected, item.selected_replacement if isinstance(item, SpellIssue) else None,
                    )
                    if item.reviewed:
                        self.reviewed.add(id(item))
                    # A forced line break splits one paragraph into multiple
                    # staged lines. Only translate offsets in the matching slice.
                    for owner, seg, start in positions.get((item.section_name, item.para_uid), ()):
                        lo, hi = seg.source_range(seg.virtual_start, seg.virtual_end)
                        if owner is not rec or not lo <= item.char_start < item.char_end <= hi:
                            continue
                        a, b = seg.virtual_range(item.char_start, item.char_end)
                        self.subject_for_issue[id(item)] = next((
                            p.name for p in self.subjects[id(rec)]
                            if p.start < start + b and start + a < p.end
                        ), "")
                        break
                    self.students.setdefault(student_id, Student(scan, key)).issues.append(item)
        for student in self.students.values():
            student.records.sort(key=lambda rec: (rec.is_system_cell, rec.table_index or 0, rec.col_index or 0))
            student.issues.sort(key=lambda it: (
                0 if isinstance(it, SpellIssue) else 1 + list(RuleSeverity).index(it.severity),
                it.para_uid, it.char_start,
            ))

    def set_reviewed(self, item: Finding, reviewed: bool):
        item.reviewed = reviewed
        if reviewed:
            self.reviewed.add(id(item))
        else:
            self.reviewed.discard(id(item))

    def matches(
        self, item: Finding | OfficerRecord, *, classroom: str, area: str,
        severity: frozenset[str], status: str, query: str, include_rules: bool = True, urgent_only: bool = False,
    ) -> bool:
        student = self.students.get(self.owner.get(id(item)))
        if classroom and (not student or student.class_label != classroom):
            return False
        rec = self.records.get(id(item))
        if area and area not in (
            rec.column_role if rec else "", rec.sub_key if rec else "", getattr(item, "subject", ""),
            self.subject_for_issue.get(id(item)),
        ):
            return False
        if severity:
            if isinstance(item, OfficerRecord):
                return False
            if isinstance(item, SpellIssue):
                if "spell" not in severity and not (
                    "candidate" in severity and item.kind == IssueKind.REVIEW_SPELLING
                ):
                    return False
            elif item.severity.value not in severity:
                return False
        if status or urgent_only:
            if isinstance(item, OfficerRecord):
                return False
            enabled = markable(item) and (isinstance(item, SpellIssue) or include_rules)
            if urgent_only and guidance(self, item).priority != 0:
                return False
            if status == "selected" and not (item.selected and enabled):
                return False
            if status == "review" and enabled:
                return False
            if status in ("done", "todo") and (id(item) in self.reviewed) != (status == "done"):
                return False
        if query:
            if query.isdecimal():
                return bool(student and any(r.student_no == query for r in student.records))
            parts = [student.title if student else "", item.context, getattr(item, "issue_id", ""),
                     rec.column_role if rec else "", rec.sub_key if rec else "",
                     self.subject_for_issue.get(id(item), ""), getattr(item, "subject", "")]
            if isinstance(item, SpellIssue):
                parts += [item.original_word, item.display_original, item.selected_replacement, item.student_hint, item.help_text]
            elif isinstance(item, LocalRuleIssue):
                parts += [item.location, item.matched_text, item.recommendation, item.rule_type]
            else:
                parts += [item.location, item.role_text, item.student_name]
            return query in " ".join(parts).casefold()
        return True


def _utf16(text: str, pos: int) -> int:
    return len(text[:pos].replace("\r\n", "\n").encode("utf-16-le")) // 2


def show_record(
    editor: QTextEdit, index: ReviewIndex, student: Student, selected: Finding | None,
    visible: set[int], area: str = "",
) -> None:
    """Display exact paragraph fragments and highlight only verified source coordinates."""
    chunks = []
    offsets = {}
    field_starts = {}
    field_totals = {}
    size = 0

    def append(text):
        nonlocal size
        chunks.append(text)
        size += len(text)

    selected_record = index.records.get(id(selected))
    summary = attendance_summary(student.records)
    if summary and (not area or any(_att_key(r) and area == r.column_role for r in student.records)):
        append(f"출결 요약   {summary}\n")
        if "—" in summary:
            append("— 표시된 값은 원본 확인이 필요합니다.\n")
        append("\n")
    for rec in student.records:
        if not review_field(rec):
            continue
        subjects = index.subjects.get(id(rec), [])
        if (area and rec is not selected_record and area not in (rec.column_role, rec.sub_key)
                and not any(p.name == area for p in subjects)):
            continue
        field_starts[id(rec)] = size
        title = " · ".join(filter(None, (rec.column_role or rec.location, rec.sub_key)))
        summary = f"{len(rec.text)}자 · 약 {compute_neis_bytes(rec.text)}B"
        if rec.field_state != "present":
            summary = {"empty": "빈칸", "uncertain": "판독 불확실"}.get(rec.field_state, rec.field_state)
        elif rec.is_system_cell:
            summary = "서술 검사 제외"
        if len(subjects) == 1 and rec.field_state == "present" and not rec.is_system_cell:
            field_totals[size] = f"영역 전체  {summary}"
            subject = subjects[0]
            if subject.name not in (part.strip() for part in title.split("·")):
                title += f" · {subject.name}"
            summary = f"{len(subject.body)}자 · 약 {compute_neis_bytes(subject.body)}B"
        append(f"{title}     {summary}\n")
        if len(subjects) > 1:
            append("  ·  ".join(
                f"{s.name} {len(s.body)}자 / {compute_neis_bytes(s.body)}B" for s in subjects
            ) + "\n")
        paragraphs = index.paragraphs.get(id(rec), [])
        if not paragraphs:
            append(rec.text + "\n")
        for sp in paragraphs:
            before = size
            for i, seg in enumerate(sp.segments):
                key = seg.section_name, seg.para_uid
                if key in offsets:
                    continue
                if i:
                    append("│")
                raw = seg.orig_para_text
                if seg.para_uid >= 0:
                    offsets[key] = (size, seg.orig_para_text)
                    line = index.source_lines[id(seg.cell_record)].get(seg.para_uid)
                    if line and line.replace("\n", " ") == raw:
                        raw = line
                append(raw)
            if before != size:
                append("\n")
        append("\n")

    # The last field doesn't need the separator meant for the next field.
    text = "".join(chunks).removesuffix("\n\n")
    if isinstance(editor, SourceReader):
        editor.clear()
        editor.setFontWeight(400)
        editor.setTextColor(QColor("#243C4E"))
    editor.setPlainText(text or (selected.context if selected else "원문을 확인할 수 없습니다."))
    if isinstance(editor, SourceReader):
        # The overview can load a student's text before this tab has a layout.
        # Give Qt real line metrics for anchors, then let QTextEdit own resizes.
        if editor.document().textWidth() <= 0:
            editor.document().setTextWidth(max(1, editor.viewport().width()))
        editor.targets = []
        cursor = QTextCursor(editor.document())
        cursor.select(QTextCursor.SelectionType.Document)
        spacing = QTextBlockFormat()
        spacing.setLineHeight(122, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        cursor.mergeBlockFormat(spacing)
        for start in field_starts.values():
            cursor.setPosition(_utf16(text, start))
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
            style = cursor.charFormat()
            style.setFontWeight(700)
            font = style.font()
            font.setPixelSize(14)
            style.setFont(font)
            style.setForeground(QColor("#455e71"))
            if start in field_totals:
                style.setToolTip(field_totals[start])
            cursor.mergeCharFormat(style)
    highlights = []
    active = None
    for item in sorted(student.issues, key=lambda it: (
        it is selected, isinstance(it, LocalRuleIssue) and it.severity == RuleSeverity.HIGH,
    )):
        if id(item) not in visible or item.action == IssueAction.WHITELIST_SKIPPED:
            continue
        priority = guidance(index, item).priority
        foreground, background = PRIORITIES[priority]
        for t in _highlight_targets(item):
            paragraph = offsets.get((t.get("section_name"), t.get("para_uid")))
            start, end = t.get("char_start", -1), t.get("char_end", -1)
            if not paragraph or type(start) is not int or type(end) is not int or start < 0 or end <= start:
                continue
            base, source = paragraph
            if source[start:end] != t.get("fragment_text") or end > len(source):
                continue
            mark = QTextEdit.ExtraSelection()
            mark.cursor = QTextCursor(editor.document())
            mark.cursor.setPosition(_utf16(text, base + start))
            mark.cursor.setPosition(_utf16(text, base + end), QTextCursor.MoveMode.KeepAnchor)
            mark.format.setBackground(QColor(background))
            mark.format.setForeground(QColor(foreground))
            if item is selected:
                mark.format.setFontUnderline(True)
                mark.format.setFontWeight(700)
            mark.format.setToolTip(label(item))
            highlights.append(mark)
            if isinstance(editor, SourceReader):
                editor.targets.append((mark.cursor.selectionStart(), mark.cursor.selectionEnd(), item))
                editor.labels[id(item)] = f"{item.issue_id}  {label(item)}"
            if item is selected and active is None:
                active = mark.cursor.selectionStart()
    editor.setExtraSelections(highlights)
    if active is None:
        active = _utf16(text, field_starts.get(id(selected_record), 0))
    cursor = editor.textCursor()
    cursor.setPosition(active)
    editor.setTextCursor(cursor)
    editor.ensureCursorVisible()
    if isinstance(editor, SourceReader) and active > 0:
        editor.reveal_anchor()


class ReviewPanel(QWidget):
    """Use the same finding objects for student review, grouping, and the editable tables."""

    changed = Signal()
    edit = Signal(object)
    compare_requested = Signal(object)

    back_requested = Signal()
    replacement_saved = Signal(object, str)

    def __init__(self, groups=False):
        super().__init__()
        self.groups = groups
        self.key = None
        self.memo_only = False
        self._students = []
        self.index = ReviewIndex([])
        self.visible = set()
        self.items = []
        self.entries = {}
        self.area = ""
        self.include_rules = True
        self._source_scope = None
        # Shared with the class review, scoped to the lifetime of one ReviewIndex.
        self.drafts: dict[int, str] = {}
        self._narrow = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setHandleWidth(10)
        self.split.setChildrenCollapsible(False)
        self.split.setStyleSheet("""
            QSplitter::handle { background: transparent; }
            QSplitter::handle:hover { background: #DCECE9; }
            QFrame#reviewColumn { background: white; border: 1px solid #CFDCE4; border-radius: 9px; }
            QWidget#reviewHeader { background: white; border-bottom: 1px solid #DCE5EB; }
            QWidget#reviewHeader QLabel { background: transparent; color: #142B3B; font-size: 15px; font-weight: bold; }
        """)
        layout.addWidget(self.split)
        self.back = QPushButton("전체 검토로")
        self.back.setStyleSheet(SMALL_BUTTON)
        self.back.clicked.connect(self.back_requested)
        if groups:
            self._build_comparison()
        else:
            self._build_student()
        self._show_entry(-1)

    def _column(self, width):
        frame = QFrame()
        frame.setObjectName("reviewColumn")
        frame.setMinimumWidth(width)
        box = QVBoxLayout(frame)
        box.setContentsMargins(7, 7, 7, 7)
        box.setSpacing(6)
        self.split.addWidget(frame)
        return box

    @staticmethod
    def _header(title, parent):
        header = QFrame()
        header.setObjectName("reviewHeader")
        row = QHBoxLayout(header)
        row.setContentsMargins(5, 0, 5, 6)
        row.setSpacing(6)
        lbl = QLabel(title)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setMinimumHeight(30)
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(lbl, 1)
        parent.addWidget(header)
        return row, lbl

    @staticmethod
    def _list(name, *, roster=False):
        box = QListWidget()
        box.setAccessibleName(name)
        box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        box.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        box.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        box.setUniformItemSizes(True)
        box.setItemDelegate(ReviewRows(box, roster=roster))
        box.setStyleSheet("QListWidget { border: none; padding: 0; background: white; }"
                          "QListWidget::item { padding: 0; }")
        box.setMouseTracking(True)
        return box

    @staticmethod
    def _reader(*, original=False):
        box = SourceReader() if original else QTextEdit()
        box.setReadOnly(True)
        box.setMinimumHeight(48)
        box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        box.setStyleSheet(
            "QTextEdit { color: #243C4E; border: 1px solid transparent; border-radius: 6px;"
            " padding: 3px 5px; " + ("background: white; font-size: 17px;" if original else
                                      "background: #F2F6F8; font-size: 14px;") +
            "} QTextEdit:focus { border-color: #006D65; }"
        )
        return box

    def _build_comparison(self):
        left = self._column(181)
        _, self.roster_title = self._header("중복 묶음", left)
        self.roster = self._list("중복 묶음", roster=True)
        self.roster.currentRowChanged.connect(self._show_entry)
        left.addWidget(self.roster)

        center = self._column(302)
        self.pair = QSplitter(Qt.Orientation.Vertical)
        self.pair.setChildrenCollapsible(False)
        self.pair.setHandleWidth(8)
        center.addWidget(self.pair)
        panels = []
        for _ in range(2):
            side = QWidget()
            side.setMinimumWidth(196)
            column = QVBoxLayout(side)
            column.setContentsMargins(0, 0, 0, 0)
            self.pair.addWidget(side)
            panels.append(column)
        row, self.heading = self._header("", panels[0])
        row.addWidget(self.back)
        self.source = self._reader(original=True)
        self.source.activated.connect(self.focus_issue)
        panels[0].addWidget(self.source, 1)
        self.compare = ModernComboBox()
        self.compare.setAccessibleName("대조할 학생")
        self.compare.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.compare.currentIndexChanged.connect(self._compare)
        self.second = self._reader(original=True)
        self.second.activated.connect(self.focus_issue)
        panels[1].addWidget(self.compare)
        panels[1].addWidget(self.second, 1)
        self.pair.setSizes([1, 1])

        right = self._column(248)
        _, self.findings_title = self._header("학생별 위치", right)
        self.findings = self._list("해당 위치 목록", roster=True)
        self.findings.currentRowChanged.connect(self._show_finding)
        self.findings.itemActivated.connect(lambda _item: self._show_finding(self.findings.currentRow()))
        right.addWidget(self.findings, 3)
        self.detail = self._reader()
        self.detail.setAccessibleName("중복 대조 근거")
        right.addWidget(self.detail, 2)
        right.addLayout(self._actions())
        group_actions = QHBoxLayout()
        self.group_done = QPushButton("묶음 확인 완료")
        self.group_done.clicked.connect(self._finish_group)
        group_actions.addWidget(self.group_done)
        self.group_mark = QPushButton("표시된 학생 메모")
        self.group_mark.clicked.connect(self._mark_group)
        group_actions.addWidget(self.group_mark)
        for button in (self.group_done, self.group_mark):
            button.setStyleSheet(SMALL_BUTTON)
        right.addLayout(group_actions)
        self.split.setSizes([221, 505, 275])
        self.split.setStretchFactor(1, 1)

    def _actions(self):
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.apply = ModernCheckBox("사본 반영", box_size=17)
        self.apply.clicked.connect(self._choose)
        self.apply.setToolTip("선택한 항목만 결과 사본에 표시됩니다.")
        self.done = ModernCheckBox("확인 완료", box_size=17)
        self.done.clicked.connect(self._review)
        self.done.setToolTip("읽은 항목으로 표시합니다. 사본 반영 여부는 따로 선택합니다.")
        for check in (self.apply, self.done):
            check.setStyleSheet("QCheckBox { font-size: 14px; color: #142B3B; spacing: 6px; }"
                                "QCheckBox:disabled { color: #617381; }"
                                "QCheckBox::indicator { width: 17px; height: 17px; }")
            actions.addWidget(check)
        actions.addStretch()
        return actions

    def _build_student(self):
        left = self._column(186)
        row, self.roster_title = self._header("학생", left)
        self.priority_order = QPushButton("우선순 정렬")
        self.priority_order.setToolTip("아직 확인하지 않은 오탈자·명백한 띄어쓰기·필수 수정이 많은 학생부터 보기")
        self.priority_order.setCheckable(True)
        self.priority_order.setStyleSheet(SMALL_BUTTON)
        self.priority_order.toggled.connect(self._reorder)
        row.addWidget(self.priority_order)
        self.roster = self._list("학생 목록", roster=True)
        self.roster.currentRowChanged.connect(self._show_entry)
        left.addWidget(self.roster)

        center = self._column(218)
        row, self.findings_title = self._header("점검 항목", center)
        self.progress_text = QLabel()
        self.progress_text.setStyleSheet("font-size: 13px; color: #536879;")
        row.addWidget(self.progress_text)
        self.toggle_roster = QPushButton("학생 명단")
        self.toggle_roster.setCheckable(True)
        self.toggle_roster.setStyleSheet(SMALL_BUTTON)
        self.toggle_roster.toggled.connect(self._toggle_roster)
        row.addWidget(self.toggle_roster)
        self.findings = self._list("학생별 점검 항목")
        self.findings.currentRowChanged.connect(self._show_finding)
        center.addWidget(self.findings)
        self.empty_list = QLabel()
        self.empty_list.setWordWrap(True)
        self.empty_list.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_list.setStyleSheet("font-size: 14px; color: #536879;")
        center.addWidget(self.empty_list, 1)

        right = self._column(410)
        row, self.heading = self._header("", right)
        self.filename = QLabel()
        self.filename.setTextFormat(Qt.TextFormat.PlainText)
        self.filename.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.filename.setStyleSheet("font-size: 13px; color: #536879;")
        row.addWidget(self.filename, 1)
        row.addWidget(self.back)
        actions = self._actions()

        details = QSplitter(Qt.Orientation.Vertical)
        details.setChildrenCollapsible(False)
        details.setHandleWidth(6)
        details.setStyleSheet("QSplitter::handle { background: #E4EBEF; margin: 2px 0; }")
        self.source = self._reader(original=True)
        self.source.activated.connect(self.focus_issue)
        details.addWidget(self.source)
        self.detail = self._reader()
        self.detail.setAccessibleName("점검 영역과 교정 제안")
        self.detail.setMinimumHeight(62)
        details.addWidget(self.detail)
        details.setSizes([225, 115])
        details.setStretchFactor(0, 1)
        self.source_title = QLabel()
        self.source_title.setStyleSheet("font-size: 13px; color: #536879;")
        self.source_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        context = QHBoxLayout()
        context.setContentsMargins(5, 0, 5, 0)
        context.addWidget(self.source_title, 1)
        self.edit_button = QPushButton("교정어 편집")
        self.edit_button.clicked.connect(lambda: self.edit.emit(self.current()))
        self.compare_button = QPushButton("중복 대조")
        self.compare_button.clicked.connect(lambda: self.compare_requested.emit(self.current()))
        for button in (self.edit_button, self.compare_button):
            button.setStyleSheet(SMALL_BUTTON)
            context.addWidget(button)
        right.addLayout(context)
        right.addWidget(details, 1)
        right.addWidget(self._editor())
        self.next_open = QPushButton("건너뛰기  F6")
        self.next_open.setStyleSheet(SMALL_BUTTON)
        self.next_open.setToolTip("현재 상태를 바꾸지 않고 다음 미확인 항목으로 이동합니다. (F6)")
        self.next_open.setShortcut("F6")
        self.next_open.setAutoDefault(False)
        self.next_open.clicked.connect(self._next_open)
        actions.addWidget(self.next_open)
        self.advance = QPushButton("확인 후 다음")
        self.advance.setObjectName("primaryButton")
        self.advance.setToolTip("사본 반영 선택을 유지한 채 확인 완료로 표시하고 다음 미확인 항목으로 이동합니다. (Ctrl+Enter)")
        self.advance.setAutoDefault(False)
        self.advance.clicked.connect(self._finish_next)
        actions.addWidget(self.advance)
        right.addLayout(actions)
        self.split.setSizes([215, 267, 515])
        self.split.setStretchFactor(2, 1)

    def _toggle_roster(self, visible):
        self.split.widget(0).setVisible(visible or not self._narrow)
        self.toggle_roster.setText("명단 접기" if visible else "학생 명단")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.window().width() < 1180
        if narrow != self._narrow:
            self._narrow = narrow
            if self.groups:
                self.pair.setOrientation(Qt.Orientation.Vertical if narrow else Qt.Orientation.Horizontal)
                self.pair.setSizes([1, 1])
                return
            self.toggle_roster.setVisible(narrow)
            self.progress_text.setVisible(not narrow)
            self.toggle_roster.setChecked(False)
            self._toggle_roster(False)

    def _editor(self):
        self._editor_issue = None
        self.editor = QWidget()
        row = QHBoxLayout(self.editor)
        row.setContentsMargins(4, 0, 4, 0)
        self.editor_label = QLabel("교정어")
        self.editor_label.setStyleSheet("font-size: 14px; color: #536879; font-weight: bold;")
        row.addWidget(self.editor_label)
        self.replacement = ModernComboBox()
        self.replacement.setEditable(True)
        self.replacement.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.replacement.setCompleter(None)
        self.replacement.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.replacement.setAccessibleName("학생별 교정어 선택 또는 직접 입력")
        self.replacement.lineEdit().setPlaceholderText("비우면 형광펜과 메모")
        self.replacement.setToolTip("Enter로 교정어를 저장합니다. Esc로 작성 중인 교정어를 취소합니다.")
        self.replacement.installEventFilter(self)
        self.replacement.lineEdit().installEventFilter(self)
        self.replacement.editTextChanged.connect(self._draft_changed)
        self.editor_label.setBuddy(self.replacement)
        row.addWidget(self.replacement, 1)
        self.discard = QPushButton("취소")
        self.discard.setStyleSheet(SMALL_BUTTON)
        self.discard.clicked.connect(self._discard)
        row.addWidget(self.discard)
        self.save = QPushButton("교정어 저장")
        self.save.setStyleSheet(SMALL_BUTTON)
        self.save.setToolTip("교정어를 저장하고 사본 반영을 선택합니다. 확인 여부는 유지합니다.")
        self.save.clicked.connect(self._save)
        row.addWidget(self.save)
        return self.editor

    def _display_editor(self, issue):
        editable = isinstance(issue, SpellIssue) and self.can_apply(issue)
        self.editor.setVisible(editable)
        self.editor.setEnabled(editable)
        value = self.drafts.get(id(issue), issue.selected_replacement) if editable else ""
        if (editable and issue is self._editor_issue and self.replacement.currentText() == value
                and self.replacement.itemText(0) == issue.selected_replacement):
            self._draft_changed()
            return
        with QSignalBlocker(self.replacement):
            self.replacement.clear()
            self._editor_issue = issue if editable else None
            if editable:
                saved = issue.selected_replacement
                self.replacement.addItems(list(dict.fromkeys([saved, *issue.suggestions])))
                self.replacement.setEditText(value)
                self.replacement.lineEdit().setCursorPosition(0)
        self._draft_changed()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.groups:
            self._display_editor(self.current())

    def _draft_changed(self):
        issue = self.current()
        if not isinstance(issue, SpellIssue) or not self.can_apply(issue):
            return
        value = self.replacement.currentText()
        pending = issue.selected_replacement != value
        if pending:
            self.drafts[id(issue)] = value
        else:
            self.drafts.pop(id(issue), None)
        self.editor_label.setText("저장 전" if pending else "교정어")
        self.discard.setVisible(pending)
        self.save.setText("교정어 저장" if value else "메모로 저장")

    def has_drafts(self):
        return bool(self.drafts)

    def _save(self):
        issue = self.current()
        if isinstance(issue, SpellIssue) and self.can_apply(issue):
            self.drafts.pop(id(issue), None)
            self.replacement_saved.emit(issue, self.replacement.currentText())

    def _discard(self):
        issue = self.current()
        if isinstance(issue, SpellIssue):
            self.replacement.setEditText(issue.selected_replacement)
            self.findings.setFocus()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel and not self.replacement.view().isVisible():
            event.ignore()
            return True
        if event.type() == QEvent.Type.KeyPress and self.replacement.isEnabled():
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if not event.isAutoRepeat():
                    self._save()
                return True
            if event.key() == Qt.Key.Key_Escape:
                self._discard()
                return True
        return super().eventFilter(watched, event)

    def _reorder(self):
        self.refresh(self.index, self.visible, self._students, self.include_rules, self.area)
        self.roster.scrollToTop()

    def focus_issue(self, issue):
        """Activate an existing visible object, even for names repeated across files."""
        for row, items in enumerate(self.entries.values()):
            for pos, item in enumerate(items):
                if item is issue:
                    self.roster.setCurrentRow(row)
                    self.findings.setCurrentRow(pos)
                    return True
        return False

    def _next_item(self):
        current = self.current()
        ordered = [it for items in self.entries.values() for it in items]
        start = next((i + 1 for i, it in enumerate(ordered) if it is current), 0)
        for other in ordered[start:] + ordered[:start]:
            if other is not current and id(other) not in self.index.reviewed:
                return other
        return None

    def _next_open(self):
        self.focus_issue(self._next_item())

    def _finish_next(self):
        if self.current() is None:
            return
        # "미확인" may remove this row and its student on the synchronous refresh.
        other = self._next_item()
        if id(self.current()) not in self.index.reviewed:
            self._review(True)
        if other is not None:
            self.focus_issue(other)

    def _student_row(self, key, items, pending):
        st = self.index.students[key]
        rec = st.records[0] if st.records else None
        number = rec.student_no if rec and len(rec.student_no) <= 3 else ""
        name = st.name.removeprefix(f"{number}번 ") if number else st.name
        if rec and not rec.student_key and rec.section_name.startswith("pdf/"):
            name = st.title
        urgent = sum(self.guides[id(it)].priority == 0 and id(it) not in self.index.reviewed for it in items)
        status = (f"미확인 {pending}/{len(items)}" if pending else f"{len(items)}건 확인") if items else "항목 없음"
        badge = f"우선 {urgent}" if urgent else "완료" if items and not pending else ""
        file = self._file_label(key[0])
        subtitle = f"{st.class_label}  ·  {status}"
        if self.multi_file:
            subtitle = f"{status}  ·  {file}"
        summary = f"{st.title}  {badge}  {status}\n{file}"
        entry = QListWidgetItem(summary)
        entry.setData(ROW_ROLE, ReviewRow(name, subtitle, badge, 0, number, bool(items and not pending)))
        entry.setToolTip(escape(summary + "\n" + str(key[0])))
        return entry

    def file_number(self, path):
        return self._files[path]

    def _file_label(self, path):
        return f"파일 {self.file_number(path)}  ·  {path.name}" if self.multi_file else path.name

    def _issue_row(self, issue):
        info = self.guides[id(issue)]
        title = visible_spaces(info.original) or "원문 확인"
        if info.replacement:
            title += " → " + visible_spaces(info.replacement)
        elif isinstance(issue, LocalRuleIssue):
            title = issue.rule_type + (" · " + title if info.original else "")
        shown = self.can_apply(issue) and issue.selected
        done = id(issue) in self.index.reviewed
        tags = ("확인 완료  " if done else "") + ("반영  " if shown else "")
        summary = f"{tags}{PRIORITY_LABELS[info.priority]} · {info.tag} · {info.area}\n{title}"
        line = QListWidgetItem(summary)
        line.setToolTip(escape(summary + "\n" + info.reason))
        line.setData(ROW_ROLE, ReviewRow(title, info.area, info.tag, info.priority,
                                         complete=done, marked=shown))
        return line

    def _show_student(self, student, issue):
        self.heading.setText(student.title if student else "조건에 맞는 학생이 없습니다")
        self.heading.setToolTip(escape(self.heading.text()))
        self.filename.setText(self._file_label(student.scan.source_path) if student else "")
        self.filename.setToolTip(escape(str(student.scan.source_path)) if student else "")
        self.filename.setVisible(bool(student))
        pending = sum(id(it) not in self.index.reviewed for it in self.items)
        self.findings_title.setText(f"점검 항목  {len(self.items)}")
        self.progress_text.setText(f"미확인 {pending}" if pending else "모두 확인" if self.items else "")
        self.findings.setVisible(bool(self.items))
        self.empty_list.setVisible(not self.items)
        self.empty_list.setText("현재 조건에서 표시할\n항목이 없습니다." if student else "검색어나 필터를\n확인해 주세요.")
        enabled = bool(issue and self.can_apply(issue))
        done = issue is not None and id(issue) in self.index.reviewed
        self.apply.setEnabled(enabled)
        self.apply.setChecked(enabled and issue.selected)
        self.done.setEnabled(issue is not None)
        self.done.setChecked(done)
        self.apply.setText("사본 반영" if enabled else "검토 전용")
        self.apply.setToolTip("선택한 항목만 결과 사본에 표시됩니다." if enabled else "원문 검토만 가능합니다.")
        self.edit_button.setVisible(isinstance(issue, SpellIssue))
        self.edit_button.setEnabled(isinstance(issue, SpellIssue) and enabled)
        self._display_editor(issue)
        self.compare_button.setVisible(isinstance(issue, LocalRuleIssue) and bool(issue.group_id))
        has_next = self._next_item() is not None
        self.next_open.setEnabled(has_next)
        self.advance.setEnabled(bool(issue) and (not done or has_next))
        if done:
            self.advance.setText("다음으로" if has_next else "모두 확인")
        else:
            self.advance.setText("확인 마침" if issue and not has_next else "확인 후 다음")
        # Changing a QAbstractButton's text can reset its keyboard shortcut.
        self.advance.setShortcut("Ctrl+Return")
        # Toggling a decision should not take the reader away from the paragraph.
        scope = (id(student), id(issue), self.area, self.visible)
        if student and scope != self._source_scope:
            show_record(self.source, self.index, student, issue, self.visible, self.area)
        elif not student:
            self.source.clear()
        self._source_scope = scope
        self.detail.setVisible(issue is not None)
        if issue is None:
            self.source_title.setText("학생 원문")
            self.source_title.setToolTip("")
            self.detail.clear()
            return
        anchored = any(it is issue for _, _, it in self.source.targets)
        info = self.guides[id(issue)]
        self.source_title.setTextFormat(Qt.TextFormat.PlainText)
        self.source_title.setText(f"{info.area}  ·  {info.tag}" if anchored else "학생 원문  ·  위치 직접 확인")
        self.source_title.setToolTip("선택한 항목은 밑줄로 표시합니다. 다른 강조 부분을 누르면 해당 항목으로 이동합니다. │는 쪽 경계입니다.")
        color, _ = PRIORITIES[info.priority]
        kind = info.tag if isinstance(issue, SpellIssue) else issue.rule_type
        title = f'<b style="color:{color}">{escape(kind)}</b>'
        words = escape(visible_spaces(info.original)) or "원문에서 확인"
        if info.replacement:
            revised = escape(visible_spaces(info.replacement))
            fg, bg = PRIORITIES[info.priority]
            change = (f'<span style="color:{fg};background-color:{bg}">{words}</span>'
                      f'　<span style="color:#536879">→</span>　'
                      f'<span style="color:#006D65;background-color:#E4F5F1">{revised}</span>')
        else:
            change = words
        notes = []
        if isinstance(issue, SpellIssue) and issue.kind == IssueKind.REVIEW_SPELLING:
            notes.append("문맥에 따라 원문이 맞을 수 있습니다. 원문과 대조 후 개별 선택하세요." if enabled
                         else "문맥에 따라 원문이 맞을 수 있습니다.")
        if not enabled:
            notes.append("검토 전용 · 문서에 표시하지 않음")
        elif not info.replacement or self.memo_only:
            notes.append("반영 시 원문을 유지하고 형광펜과 메모로 표시합니다.")
        if issue.action != IssueAction.PENDING:
            notes.append(f"최근 처리  {issue.action.value}")
        notes.append(issue.apply_reason)
        if not anchored and issue.context:
            notes.append("관련 문맥  " + issue.context)
        related = list(overlapping_findings(issue, student.issues, self.visible))
        if related:
            notes.append(f"같은 위치의 다른 지적 {len(related)}건")
            for other in related:
                more = self.guides[id(other)]
                notes.append(f"· {other.issue_id}  {more.tag}  {more.reason}")
        notes.append(" · ".join(filter(None, (
            issue.source_detector if isinstance(issue, SpellIssue) else issue.basis, issue.issue_id,
        ))))
        detail = "<br>".join(escape(msg) for msg in notes if msg)
        self.detail.setHtml(
            f'<div style="font-size:15px;font-weight:bold;white-space:pre-wrap">{title}　{change}</div>'
            f'<p style="margin:4px 0;color:#142B3B;font-size:15px"><b>이유</b>　{escape(explanation(issue, info))}</p>'
            f'<div style="color:#536879;font-size:13px">{detail}</div>'
        )
        self.detail.moveCursor(QTextCursor.MoveOperation.Start)

    def refresh(self, index, visible, students, include_rules, area=""):
        old_key = self.key if index is self.index else None
        if index is not self.index:
            self.drafts.clear()
            self._source_scope = None
        if not self.groups and not index.students:
            self.priority_order.blockSignals(True)
            self.priority_order.setChecked(False)
            self.priority_order.blockSignals(False)
        self.index, self.visible, self.include_rules, self.area = index, visible, include_rules, area
        self._students = list(students)
        self._files = {path: i for i, path in enumerate(dict.fromkeys(k[0] for k in index.students), 1)}
        self.multi_file = len(self._files) > 1
        self.entries = {}
        self.guides = {}
        for key in students:
            shown = [it for it in index.students[key].issues if id(it) in visible]
            if self.groups:
                for it in shown:
                    if isinstance(it, LocalRuleIssue) and it.group_id:
                        self.entries.setdefault((key[0], it.group_id), []).append(it)
            else:
                self.guides.update((id(it), guidance(index, it)) for it in shown)
                self.entries[key] = sorted(shown, key=lambda it: self.guides[id(it)].priority)
        if not self.groups:
            self.roster_title.setText(f"학생  {len(self.entries)}")
            if self.priority_order.isChecked():
                def rank(key):
                    left = [it for it in self.entries[key] if id(it) not in index.reviewed]
                    return -sum(self.guides[id(it)].priority == 0 for it in left), -len(left)
                self.entries = {k: self.entries[k] for k in sorted(self.entries, key=rank)}

        self.roster.blockSignals(True)
        self.roster.clear()
        target = None
        for i, (key, items) in enumerate(self.entries.items()):
            pending = sum(id(it) not in index.reviewed for it in items)
            if key == old_key or (target is None and pending):
                target = i
            if self.groups:
                first = items[0]
                count = len({index.owner[id(it)] for it in items})
                kind = {
                    "dup-peer-field": "영역", "dup-peer-subj": "교과", "dup-peer-sent": "문장",
                    "dup-peer-extra": "추가 비교", "dup-near": "유사 문장",
                }.get(first.rule_id, "중복")
                title = f"{kind} {first.subject} · {count}명 · {len(items)}곳\n{first.matched_text[:28]}"
                line = QListWidgetItem(f"미확인 {pending}  ·  {title}")
                line.setToolTip(escape(f"{key[0]}\n{title}"))
                line.setData(ROW_ROLE, ReviewRow(
                    f"{kind} · {count}명", first.matched_text or first.subject,
                    f"미확인 {pending}" if pending else "완료", guidance(index, first).priority,
                    complete=not pending,
                ))
            else:
                line = self._student_row(key, items, pending)
            line.setData(Qt.ItemDataRole.UserRole, key)
            self.roster.addItem(line)
        self.roster.setCurrentRow(target or 0)
        self.roster.blockSignals(False)
        self._show_entry(self.roster.currentRow())

    def current(self):
        i = self.findings.currentRow()
        return self.items[i] if 0 <= i < len(self.items) else None

    def _show_entry(self, row):
        previous = self.current()
        self.key = self.roster.item(row).data(Qt.ItemDataRole.UserRole) if row >= 0 else None
        self.items = self.entries.get(self.key, [])
        self.findings.blockSignals(True)
        self.findings.clear()
        if self.groups:
            self.roster_title.setText(f"중복 묶음  {len(self.entries)}개")
            self.findings_title.setText(f"학생별 위치  {len(self.items)}곳")
            self.compare.blockSignals(True)
            self.compare.clear()
        target = None
        for i, issue in enumerate(self.items):
            if issue is previous or (target is None and id(issue) not in self.index.reviewed):
                target = i
            if self.groups:
                title = self.index.students[self.index.owner[id(issue)]].title
                self.compare.addItem(f"대조 · {title}")
                prefix = "✓ " if id(issue) in self.index.reviewed else ""
                if self.can_apply(issue) and issue.selected:
                    prefix += "[반영] "
                line = QListWidgetItem(prefix + title)
                line.setToolTip(escape(label(issue)))
                complete = id(issue) in self.index.reviewed
                line.setData(ROW_ROLE, ReviewRow(
                    title, ("반영  ·  " if self.can_apply(issue) and issue.selected else "") + issue.location,
                    "완료" if complete else "미확인", guidance(self.index, issue).priority, complete=complete,
                ))
            else:
                line = self._issue_row(issue)
            self.findings.addItem(line)
        self.findings.setCurrentRow(target or 0)
        self.findings.blockSignals(False)
        if self.groups:
            self.compare.blockSignals(False)
            self.group_done.setEnabled(bool(self.items))
            self.group_mark.setEnabled(any(self.can_apply(item) for item in self.items))
        self._show_finding(self.findings.currentRow())

    def can_apply(self, issue):
        return markable(issue) and (isinstance(issue, SpellIssue) or self.include_rules)

    def refresh_detail(self):
        self._show_finding(self.findings.currentRow())

    def _show_finding(self, row):
        issue = self.current()
        st = self.index.students.get(self.index.owner[id(issue)] if issue else self.key)
        if not self.groups:
            self._show_student(st, issue)
            return
        self.heading.setText(st.title if st else "표시할 중복 묶음이 없습니다.")
        self.heading.setToolTip(escape(f"{st.title}  ·  {st.scan.source_path}  (│ 쪽 경계)") if st else "")
        self._group_visible = {id(it) for it in self.items}
        if st:
            show_record(self.source, self.index, st, issue, self._group_visible, self.area)
        else:
            self.source.clear()
        pair = next((i for i, other in enumerate(self.items)
                     if self.index.owner[id(other)] != self.index.owner[id(issue)]), -1) if issue else -1
        with QSignalBlocker(self.compare):
            self.compare.setCurrentIndex(pair)
        self.compare.setEnabled(len(self.items) > 1)
        self.compare.setPlaceholderText("비교할 다른 학생이 없습니다.")
        self._compare(pair)
        enabled = bool(issue and self.can_apply(issue))
        self.apply.setEnabled(enabled)
        self.apply.setChecked(enabled and issue.selected)
        self.apply.setText("사본 반영" if enabled else "검토 전용")
        self.done.setEnabled(issue is not None)
        self.done.setChecked(bool(issue and id(issue) in self.index.reviewed))
        if issue is None:
            self.detail.setPlainText("현재 조건에 표시할 항목이 없습니다.")
            return
        lines = [label(issue)]
        if isinstance(issue, SpellIssue):
            if issue.kind == IssueKind.REVIEW_SPELLING:
                lines.append("문맥에 따라 원문이 맞을 수 있습니다. 원문 대조 후 개별 선택하세요." if enabled
                             else "문맥에 따라 원문이 맞을 수 있습니다. 원문을 대조하세요.")
            lines += [f"교정어  {issue.selected_replacement or '없음 · 메모'}", issue.source_detector, issue.help_text]
        else:
            lines += [issue.subject, issue.recommendation, issue.basis]
        if not enabled:
            lines.append("검토 전용 · 문서에 표시하지 않음")
        if issue.action != IssueAction.PENDING:
            lines.append(f"최근 처리  {issue.action.value}")
        lines.extend([issue.apply_reason, issue.issue_id])
        if st:
            related = list(overlapping_findings(issue, st.issues, self.visible))
            if related:
                lines.append(f"\n같은 위치의 다른 지적 {len(related)}건")
                for other in related:
                    kind = other.kind.value if isinstance(other, SpellIssue) else other.rule_type
                    reason = other.help_text if isinstance(other, SpellIssue) else other.recommendation
                    lines.append(f"· {other.issue_id}  {kind}  {reason}")
        self.detail.setPlainText("\n".join(s for s in lines if s))

    def _compare(self, i):
        if i < 0:
            self.second.clear()
            self.second.setPlainText("다른 학생을 보려면 검색·필터를 해제하세요." if self.items else "")
            return
        item = self.items[i]
        st = self.index.students[self.index.owner[id(item)]]
        show_record(self.second, self.index, st, item, self._group_visible, self.area)

    def _choose(self, checked):
        item = self.current()
        if item and self.can_apply(item):
            if checked and id(item) in self.drafts:
                self._save()
                return
            item.selected = checked
            self.changed.emit()

    def _review(self, done):
        if self.current():
            self.index.set_reviewed(self.current(), done)
            self.changed.emit()

    def _finish_group(self):
        for item in self.items:
            self.index.set_reviewed(item, True)
        self.changed.emit()

    def _mark_group(self):
        for item in self.items:
            if self.can_apply(item):
                item.selected = True
        self.changed.emit()
