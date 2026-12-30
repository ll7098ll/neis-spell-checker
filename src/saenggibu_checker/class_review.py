"""Review the filtered class list without leaving the table."""
from __future__ import annotations

from dataclasses import dataclass
from html import escape
import re

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QComboBox, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QSizePolicy, QSplitter, QStyle, QStyledItemDelegate, QTableView, QTextEdit,
    QVBoxLayout, QWidget,
)

from .action_icons import icon
from .models import LocalRuleIssue, SpellIssue
from .review_guidance import explanation
from .review_panel import Finding, ReviewPanel, _highlight_targets, show_record, visible_spaces
from .review_widgets import GREEN, INK, MUTED, PRIORITIES, SourceReader, draw_priority
from .desktop_style import ModernCheckBox


_SENTENCE_BREAK = re.compile(r"(?<=[.!?。！？])\s+|[\r\n]+")


def _excerpt(issue: Finding, sources: dict) -> tuple[str, str, str]:
    """Keep the verified occurrence centered, even when the same word occurs twice."""
    fragments = []
    for segment in _highlight_targets(issue):
        section, uid = segment.get("section_name"), segment.get("para_uid")
        start, end = segment.get("char_start"), segment.get("char_end")
        if not section or not all(type(n) is int for n in (uid, start, end)) or uid < 0:
            break
        source = sources.get((section, uid), "")
        if not 0 <= start < end <= len(source) or source[start:end] != segment.get("fragment_text"):
            break
        if not fragments:
            prefix = source[max(0, start - 50):start]
            if start > 50:
                prefix = "…" + prefix
        fragments.append(source[start:end])
        suffix = source[end:end + 50] + ("…" if end + 50 < len(source) else "")
    else:
        if fragments:
            before = _SENTENCE_BREAK.split(prefix)[-1]
            after = _SENTENCE_BREAK.split(suffix, 1)[0]
            return before, visible_spaces("│".join(fragments)), after
    # An unlocated issue can offer context, but must not point to a guessed word.
    return "", "", issue.context or "원문에서 위치 확인"


@dataclass(frozen=True, slots=True)
class _Line:
    issue: Finding
    cells: tuple[str, ...]
    priority: int
    filename: str
    replacement: bool
    enabled: bool
    student: str
    excerpt: tuple[str, str, str]
    reason: str


class ChecklistModel(QAbstractTableModel):
    headers = ("등급 · 학생", "영역 · 과목", "분류", "원문", "원문과 제안", "검토 상태")
    selection_requested = Signal(object, bool)

    def __init__(self, parent):
        super().__init__(parent)
        self.lines: list[_Line] = []
        self.positions: dict[int, int] = {}
        self._index = None

    def refresh(self, panel: ReviewPanel):
        if panel.index is not self._index:
            self._index = panel.index
            self._already_done = set(panel.index.reviewed)
            self._multi_class = len({s.class_label for s in panel.index.students.values() if s.records}) > 1
            # Paragraph uids are document-local. Restrict each lookup to one record.
            self._sources = {
                rec: {(s.section_name, s.para_uid): s.orig_para_text for p in paragraphs for s in p.segments}
                for rec, paragraphs in panel.index.paragraphs.items()
            }
            self._excerpts = {}
        rows = []
        for key, items in panel.entries.items():
            student = panel.index.students[key]
            name = student.title
            numbered = student.records and student.records[0].student_key
            who = student.name if numbered and not self._multi_class else student.title
            if panel.multi_file:
                name = f"파일 {panel.file_number(key[0])} · {name}"
                who = f"파일 {panel.file_number(key[0])} · {who}"
            for issue in items:
                guide = panel.guides[id(issue)]
                enabled = panel.can_apply(issue)
                decision = ("반영" if issue.selected else "미선택") if enabled else "검토 전용"
                progress = "확인" if id(issue) in panel.index.reviewed else "미확인"
                advice = visible_spaces(guide.replacement) or guide.reason
                if isinstance(issue, LocalRuleIssue):
                    advice = f"{issue.rule_type} · {advice}"
                cells = (name, guide.area, guide.tag, visible_spaces(guide.original) or "원문 확인",
                         advice, f"{progress} · {decision}")
                if id(issue) not in self._excerpts:
                    rec = panel.index.records.get(id(issue))
                    self._excerpts[id(issue)] = _excerpt(issue, self._sources.get(id(rec), {}))
                rows.append(_Line(issue, cells, guide.priority, str(key[0]), bool(guide.replacement), enabled,
                                  who, self._excerpts[id(issue)], explanation(issue, guide)))
        # Start with pending items but never move a row out from under the mouse on a click.
        rows.sort(key=lambda row: (id(row.issue) in self._already_done, row.priority))
        # Most clicks change just one check or suggestion. Keep the current cell and scroll position.
        if len(rows) == len(self.lines) and all(a.issue is b.issue for a, b in zip(rows, self.lines)):
            previous, self.lines = self.lines, rows
            for i, (old, new) in enumerate(zip(previous, rows)):
                if old != new:
                    self.dataChanged.emit(self.index(i, 0), self.index(i, 5))
            return
        self.beginResetModel()
        self.lines = rows
        self.positions = {id(line.issue): i for i, line in enumerate(rows)}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.lines)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]

    def _checkable(self, index):
        return (index.isValid() and index.column() == 5 and 0 <= index.row() < len(self.lines)
                and self.lines[index.row()].enabled)

    def flags(self, index):
        flags = super().flags(index)
        return flags | Qt.ItemFlag.ItemIsUserCheckable if self._checkable(index) else flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.CheckStateRole or not self._checkable(index):
            return False
        try:
            state = Qt.CheckState(value)
        except (TypeError, ValueError):
            return False
        if state not in (Qt.CheckState.Unchecked, Qt.CheckState.Checked):
            return False
        self.selection_requested.emit(self.lines[index.row()].issue, state == Qt.CheckState.Checked)
        return True

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.lines):
            return None
        row, col = self.lines[index.row()], index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return " ".join(row.cells[col].split())
        if role == Qt.ItemDataRole.CheckStateRole and self._checkable(index):
            return Qt.CheckState.Checked if row.issue.selected else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.AccessibleTextRole and col == 4:
            return f"{row.cells[1]}  {''.join(row.excerpt)}  {row.cells[4]}  {row.reason}"
        if role == Qt.ItemDataRole.ToolTipRole:
            hints = {0: "학생 이름을 누르면 학생별 검토로 이동합니다.", 5: "체크하면 결과 사본에 반영합니다."}
            if isinstance(row.issue, SpellIssue):
                hints[4] = "두 번 클릭하면 교정어를 편집합니다."
            hint = hints.get(col, "") if row.enabled or col == 0 else "검토 전용"
            parts = (row.cells[0], row.cells[1], row.cells[2], "".join(row.excerpt),
                     row.cells[4] if row.replacement else "", row.reason, row.filename, hint)
            return "<br>".join(escape(s) for s in parts if s)
        if role == Qt.ItemDataRole.ForegroundRole:
            if col == 0:
                return QColor(GREEN)
            if col == 2:
                return QColor(PRIORITIES[row.priority][0])
            if col == 4 and row.replacement:
                return QColor(GREEN)


class _OverviewRows(QStyledItemDelegate):
    """Render the six model fields as three two-line columns, without per-row widgets."""

    def paint(self, painter, option, index):
        line = index.model().lines[index.row()]
        col, r = index.column(), option.rect
        selected = option.state & QStyle.StateFlag.State_Selected
        hovered = option.state & QStyle.StateFlag.State_MouseOver
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(r)
        painter.fillRect(r, QColor("#ebf8f5" if selected else "#f5f9fb" if hovered else "white"))
        painter.setPen(QPen(QColor("#e4ecf0"), 1))
        painter.drawLine(r.bottomLeft(), r.bottomRight())
        if selected and col == 0:
            painter.fillRect(QRect(r.left(), r.top(), 4, r.height()), QColor(GREEN))

        fg, bg = PRIORITIES[line.priority]
        x = r.left() + 13
        top, bottom = r.center().y() - 14, r.center().y() + 14
        available = r.width() - 21
        font = QFont(option.font)

        def draw(left, y, width, text, color=INK, size=14, bold=False):
            font.setPixelSize(size)
            font.setBold(bold)
            painter.setFont(font)
            fm = QFontMetrics(font)
            value = fm.elidedText(" ".join(text.split()), Qt.TextElideMode.ElideRight, max(width, 0))
            painter.setPen(QColor(color))
            painter.drawText(QRect(left, y-12, width, 24), Qt.AlignmentFlag.AlignVCenter, value)
            return fm.horizontalAdvance(value)

        if col == 0:
            draw_priority(painter, x, top-12, line.priority)
            draw(x, bottom, available, line.student, GREEN if selected else INK, 14, True)
        elif col == 4:
            area = line.cells[1].split(" · ")[-1]
            before, word, after = line.excerpt
            if before.startswith((area + ":", area + "：")):
                before = before[len(area) + 1:].lstrip()
            area = {"행동특성 및 종합의견": "행동특성", "교과학습발달상황": "교과학습",
                    "창의적 체험활동상황": "창의적 체험활동"}.get(area, area)
            offset = draw(x, top, available // 4, area, MUTED, 13) + 12
            self._context(painter, x + offset, top, available - offset, (before, word, after), fg, bg)
            if line.replacement:
                suggestion = "→  " + line.cells[4]
            else:
                suggestion = line.issue.rule_type if isinstance(line.issue, LocalRuleIssue) else line.cells[2]
            offset = draw(x, bottom, available // 3, suggestion, GREEN, 14, True) + 12
            draw(x + offset, bottom, available - offset, line.reason, MUTED, 14)
        elif col == 5:
            done = line.issue.reviewed
            draw(x, top, available, "확인 완료" if done else "미확인", GREEN if done else MUTED, 13, done)
            if not line.enabled:
                draw(x, bottom, available, "검토 전용", MUTED, 13)
            else:
                checked = line.issue.selected
                painter.setPen(QColor(GREEN if checked else "#8da2af"))
                painter.setBrush(QColor(GREEN if checked else "#ffffff"))
                painter.drawRoundedRect(QRect(x, bottom-8, 16, 16), 3, 3)
                if checked:
                    painter.setPen(QPen(QColor("#fff"), 1.8))
                    painter.drawLine(x+3, bottom, x+7, bottom+4)
                    painter.drawLine(x+7, bottom+4, x+13, bottom-4)
                draw(x+22, bottom, available-22, "반영" if checked else "미선택", GREEN if checked else MUTED, 13)
        painter.restore()

    @staticmethod
    def _context(painter, x, y, width, excerpt, fg, bg):
        font = painter.font()
        font.setPixelSize(15)
        font.setWeight(QFont.Weight.Medium)
        painter.setFont(font)
        fm = QFontMetrics(font)
        left, word, right = (s.replace("\n", " ").replace("\t", " ") for s in excerpt)
        if word.startswith("공백 ") and word.endswith("칸"):
            word = " " + word + " "
        word = fm.elidedText(word, Qt.TextElideMode.ElideRight, max(0, width))
        room = width - fm.horizontalAdvance(word)
        left_limit = max(room // 2, room - fm.horizontalAdvance(right))
        left = fm.elidedText(left, Qt.TextElideMode.ElideLeft, max(0, left_limit))
        right = fm.elidedText(right, Qt.TextElideMode.ElideRight, max(0, room - fm.horizontalAdvance(left)))
        for s, marked in ((left, False), (word, True), (right, False)):
            if not s:
                continue
            span = fm.horizontalAdvance(s)
            bounds = QRect(x, y-12, span, 24)
            painter.setPen(QColor(fg if marked else INK))
            if marked:
                painter.fillRect(bounds, QColor(bg))
                painter.drawLine(bounds.bottomLeft(), bounds.bottomRight())
            painter.drawText(bounds, Qt.AlignmentFlag.AlignVCenter, s)
            x += span

    def editorEvent(self, event, model, option, index):
        if index.column() != 5 or not model._checkable(index):
            return False
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if event.position().y() > option.rect.center().y():
                state = Qt.CheckState.Unchecked if model.lines[index.row()].issue.selected else Qt.CheckState.Checked
                return model.setData(index, state, Qt.ItemDataRole.CheckStateRole)
        return False


class _OverviewTable(QTableView):
    """Fit whole two-line findings at common window heights and DPI scales."""

    def resizeEvent(self, event):
        super().resizeEvent(event)
        height = self.viewport().height()
        count = max(1, round(height / 78))
        row_height = max(66, min(88, height // count))
        header = self.verticalHeader()
        if header.defaultSectionSize() != row_height:
            header.setDefaultSectionSize(row_height)


class ClassChecklist(QWidget):
    opened = Signal(object)
    changed = Signal()
    replacement_saved = Signal(object, str)
    compare_requested = Signal(object)

    def __init__(self, replacement: QComboBox | None = None):
        super().__init__()
        self._panel: ReviewPanel | None = None
        self._item: Finding | None = None
        self._saved_text = None
        self._source_scope = None
        self._refreshing = False
        self._compact = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 5, 2, 2)
        layout.setSpacing(5)
        self.caption = QLabel()
        self.caption.setStyleSheet("font-size: 13px; color: #904800; background: #fff2d9; padding: 4px;")
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)
        self.split = QSplitter()
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(10)
        self.split.setStyleSheet("QSplitter::handle:hover { background: #cfece8; }")
        layout.addWidget(self.split, 1)
        self.table = _OverviewTable()
        self.table.setAccessibleName("학급별 점검 항목")
        self.table.setAccessibleDescription("방향키로 이동, Enter로 학생별 검토, Space로 사본 반영")
        self.table.setStyleSheet(
            "QTableView { border: 1px solid #d5e0e7; border-radius: 10px; background: white; padding: 2px; }"
            "QTableView:focus { border-color: #8abbb6; }"
            "QHeaderView::section { border: none; border-bottom: 1px solid #e4ecf0; background: white; "
            "padding: 8px 13px; color: #455e71; font-size: 14px; font-weight: 500; }")
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(max(78, self.table.fontMetrics().height() * 2 + 28))
        self.table.setWordWrap(False)
        self.table.setMinimumSize(340, 98)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.model = ChecklistModel(self)
        self.table.setModel(self.model)
        self.table.setItemDelegate(_OverviewRows(self.table))
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionsClickable(False)
        header.setMinimumSectionSize(92)
        for col in (1, 2, 3):
            self.table.hideColumn(col)
        self.table.setColumnWidth(0, 124)
        self.table.setColumnWidth(5, 103)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.model.selection_requested.connect(self._choose)
        self.table.selectionModel().currentRowChanged.connect(self._row_changed)
        self.table.activated.connect(self._activate)
        self.table.clicked.connect(self._student_link)
        for key, handler in (("Space", lambda: self.apply.click()), ("Return", self._open_student),
                             ("Enter", self._open_student)):
            shortcut = QShortcut(QKeySequence(key), self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(handler)
        self.split.addWidget(self.table)
        self.split.addWidget(self._build_detail(replacement or QComboBox()))
        self._display(None)

    def _build_detail(self, replacement):
        detail = QWidget()
        detail.setObjectName("overviewDetail")
        detail.setStyleSheet("""
            QWidget#overviewDetail { background: white; border: 1px solid #d5e0e7; border-radius: 10px; }
            QWidget#overviewDetail QPushButton {
                color: #243c4e; background: white; border: 1px solid #c6d4dd; border-radius: 6px;
                font-size: 14px; padding: 6px 8px; min-height: 16px; min-width: 0px; }
            QWidget#overviewDetail QPushButton[link="true"] {
                color: #006d65; border: 1px solid transparent; font-weight: bold; padding: 4px; }
            QWidget#overviewDetail QPushButton:hover { background: #e4f5f1; border-color: #006d65; }
            QWidget#overviewDetail QPushButton#advance { background: #006d65; border-color: #006d65;
                color: white; font-weight: bold; }
            QWidget#overviewDetail QPushButton#advance:hover { background: #005751; }
            QWidget#overviewDetail QPushButton:focus { border: 2px solid #006d65; }
            QWidget#overviewDetail QPushButton:disabled, QWidget#overviewDetail QPushButton#advance:disabled {
                color: #788b98; background: #f2f6f8; border: 1px solid #e0e7eb; }
            QWidget#overviewDetail QCheckBox { font-size: 13px; color: #142b3b; spacing: 5px; }
            QWidget#overviewDetail QCheckBox:disabled { color: #617381; }
            QWidget#overviewDetail QCheckBox::indicator { width: 17px; height: 17px; }
        """)
        self.columns = QBoxLayout(QBoxLayout.Direction.TopToBottom, detail)
        self.columns.setContentsMargins(13, 9, 13, 10)
        self.columns.setSpacing(9)
        left = QVBoxLayout()
        left.setSpacing(6)
        title = QHBoxLayout()
        title.setSpacing(4)
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.heading.setStyleSheet("font-size: 16px; font-weight: bold; color: #142b3b;")
        title.addWidget(self.heading, 1)
        self.open_student = QPushButton("학생별 검토 →")
        self.open_student.setProperty("link", True)
        self.open_student.clicked.connect(self._open_student)
        title.addWidget(self.open_student)
        self.previous = QPushButton()
        self.next = QPushButton()
        for button, delta, name in ((self.previous, -1, "이전 항목"), (self.next, 1, "다음 항목")):
            button.setStyleSheet("padding: 0; min-width: 28px;")
            button.setIcon(icon("back" if delta < 0 else "forward", "#465e70"))
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.setFixedSize(30, 30)
            button.clicked.connect(lambda _, step=delta: self._move(step))
            title.addWidget(button)
        left.addLayout(title)
        self.source = SourceReader()
        self.source.setMinimumHeight(64)
        self.source.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.source.setStyleSheet(
            "QTextEdit { background: #f5f8fa; border: 1px solid transparent; border-radius: 8px;"
            "color: #243c4e; padding: 8px; font-size: 17px; } QTextEdit:focus { border-color: #006d65; }")
        self.source.activated.connect(self.reveal)
        left.addWidget(self.source, 1)
        self.columns.addLayout(left, 6)

        right = QVBoxLayout()
        right.setSpacing(7)
        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setAccessibleName("선택한 원문과 확인할 내용")
        self.detail.setMinimumHeight(64)
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.detail.setStyleSheet(
            "QTextEdit { background: white; color: #243c4e; border: 1px solid transparent;"
            "border-radius: 6px; padding: 0px; font-size: 14px; } QTextEdit:focus { border-color: #006d65; }")
        right.addWidget(self.detail, 1)

        self.editor = QWidget()
        edit = QHBoxLayout(self.editor)
        edit.setContentsMargins(0, 0, 0, 0)
        label = QLabel("교정어")
        label.setStyleSheet("font-size: 13px; font-weight: bold; color: #536879;")
        edit.addWidget(label)
        self.replacement = replacement
        self.replacement.setEditable(True)
        self.replacement.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.replacement.setCompleter(None)
        self.replacement.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.replacement.setAccessibleName("교정어 선택 또는 직접 입력")
        self.replacement.setToolTip("후보를 고르거나 직접 입력한 뒤 Enter로 저장하세요. 비우면 형광펜과 메모로 표시합니다.")
        self.replacement.lineEdit().setPlaceholderText("비우면 형광펜과 메모")
        self.replacement.installEventFilter(self)
        self.replacement.lineEdit().installEventFilter(self)
        self.replacement.editTextChanged.connect(self._edit_status)
        label.setBuddy(self.replacement)
        edit.addWidget(self.replacement, 1)
        self.discard = QPushButton("취소")
        self.discard.clicked.connect(self._discard)
        edit.addWidget(self.discard)
        self.save = QPushButton("교정어 저장")
        self.save.setToolTip("교정어를 저장하고 결과 사본에 반영할 항목으로 선택합니다. 원본 파일은 바뀌지 않습니다.")
        self.save.clicked.connect(self._save)
        edit.addWidget(self.save)
        right.addWidget(self.editor)
        self.compare = QPushButton("중복 문장 대조")
        self.compare.clicked.connect(lambda: self.compare_requested.emit(self._item))
        right.addWidget(self.compare)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.apply = ModernCheckBox("사본 반영", box_size=17)
        self.apply.setToolTip("선택하면 결과 사본에 반영합니다. 확인 완료 여부는 바뀌지 않습니다.")
        self.apply.clicked.connect(lambda checked: self._choose(self._item, checked))
        self.done = ModernCheckBox("확인 완료", box_size=17)
        self.done.setToolTip("이 항목을 읽었음을 표시합니다. 사본 반영 여부는 바뀌지 않습니다.")
        self.done.clicked.connect(self._review)
        actions.addWidget(self.apply)
        actions.addWidget(self.done)
        actions.addStretch()
        self.next_open = QPushButton("건너뛰기")
        self.next_open.setToolTip("확인과 사본 반영을 유지하고 다음 미확인 항목으로 이동합니다. (F6)")
        self.next_open.setShortcut("F6")
        self.next_open.clicked.connect(lambda: self._advance(False))
        self.advance = QPushButton("확인 후 다음")
        self.advance.setObjectName("advance")
        self.advance.setToolTip("사본 반영 여부는 그대로 두고 확인 완료로 표시합니다. (Ctrl+Enter)")
        self.advance.setShortcut("Ctrl+Return")
        self.advance.clicked.connect(lambda: self._advance(True))
        actions.addWidget(self.next_open)
        actions.addWidget(self.advance)
        right.addLayout(actions)
        self.columns.addLayout(right, 5)
        return detail

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.window().width() < 1180
        if self._compact != compact:
            self._compact = compact
            self.split.setOrientation(Qt.Orientation.Vertical if compact else Qt.Orientation.Horizontal)
            self.columns.setDirection(QBoxLayout.Direction.LeftToRight if compact else QBoxLayout.Direction.TopToBottom)
            self.columns.setStretch(0, 5 if compact else 6)
            self.split.setSizes([530, 470] if compact else [620, 380])
            self.refresh_detail()

    def refresh(self, panel: ReviewPanel):
        self._panel = panel
        old = self.table.currentIndex().row()
        self._refreshing = True
        try:
            self.model.refresh(panel)
            rows = self.model.lines
            self.table.setColumnWidth(0, 124 + 44 * panel.multi_file + 62 * self.model._multi_class)
            # An active filter may remove the item just reviewed. Prefer its successor.
            row = self.model.positions.get(id(self._item))
            if row is None:
                row = 0 if old < 0 else min(old, len(rows) - 1)
            if rows and self.table.currentIndex().row() != row:
                self.table.selectRow(row)
        finally:
            self._refreshing = False
        self._display(rows[row] if rows else None)

    def showEvent(self, event):
        super().showEvent(event)
        row = self.model.positions.get(id(self._item))
        if row is not None:
            self._display(self.model.lines[row])

    def reveal(self, issue):
        row = self.model.positions.get(id(issue))
        if row is not None:
            self.table.selectRow(row)
            self.table.scrollTo(self.model.index(row, 0))

    def _row_changed(self, current, _previous):
        if not self._refreshing:
            self._display(self.model.lines[current.row()] if current.isValid() else None)

    def focus_student(self):
        if self._item is not None:
            self._panel.focus_issue(self._item)

    def _move(self, step):
        row = self.table.currentIndex().row() + step
        if 0 <= row < len(self.model.lines):
            self.table.selectRow(row)

    def _advance(self, finish):
        rows = self.model.lines
        if not self._item:
            return
        current = self.table.currentIndex().row()
        # Resolve the next object before changing a status that can remove a row.
        next_issue = None
        owner = self._panel.index.owner
        for step in range(1, len(rows)):
            candidate = rows[(current + step) % len(rows)].issue
            if candidate.reviewed:
                continue
            if next_issue is None:
                next_issue = candidate
            if not finish or owner[id(candidate)] == owner[id(self._item)]:
                next_issue = candidate
                break
        if finish and not self._item.reviewed:
            self._review(True)
        if next_issue is not None:
            self.reveal(next_issue)

    def _open_student(self):
        if self._item is not None:
            self.opened.emit(self._item)

    def _student_link(self, index):
        if index.column() == 0:
            self._activate(index)

    def _activate(self, index):
        if not index.isValid() or not 0 <= index.row() < len(self.model.lines):
            return
        item = self.model.lines[index.row()].issue
        if item is not self._item:
            self.reveal(item)
        if index.column() == 0:
            self.opened.emit(item)
        elif index.column() == 4 and self.replacement.isEnabled():
            self.replacement.setFocus()
            self.replacement.lineEdit().selectAll()

    def _display(self, line: _Line | None):
        issue = line.issue if line else None
        editable = isinstance(issue, SpellIssue) and line.enabled
        same_item = issue is self._item
        self._item = issue
        self.open_student.setEnabled(issue is not None)
        self.compare.setVisible(isinstance(issue, LocalRuleIssue) and bool(issue.group_id))
        self.editor.setVisible(editable)
        self.editor.setEnabled(editable)
        self.apply.setEnabled(bool(line and line.enabled))
        self.apply.setChecked(bool(line and line.enabled and issue.selected))
        self.done.setEnabled(issue is not None)
        self.done.setChecked(bool(issue and issue.reviewed))
        row = self.table.currentIndex().row()
        self.previous.setEnabled(row > 0)
        self.next.setEnabled(0 <= row < len(self.model.lines) - 1)
        has_next = any(it.issue is not issue and not it.issue.reviewed for it in self.model.lines)
        self.next_open.setEnabled(has_next)
        self.advance.setEnabled(bool(issue) and (not issue.reviewed or has_next))
        self.advance.setText("확인 후 다음" if has_next or not issue else "모두 확인" if issue.reviewed else "확인 마침")
        self.advance.setShortcut("Ctrl+Return")
        # Toggling completion on the same row shouldn't erase a draft or reset the source scroll.
        saved = issue.selected_replacement if editable else None
        value = self._panel.drafts.get(id(issue), saved) if editable else ""
        if not same_item or saved != self._saved_text or self.replacement.currentText() != value:
            self._saved_text = saved
            self.replacement.blockSignals(True)
            self.replacement.clear()
            if editable:
                self.replacement.addItems(list(dict.fromkeys([saved, *issue.suggestions])))
                self.replacement.setEditText(value)
                self.replacement.lineEdit().setCursorPosition(0)
            self.replacement.blockSignals(False)
        self._edit_status()
        if issue is None:
            self._source_scope = None
            self.heading.clear()
            self.heading.setToolTip("")
            self.source.targets.clear()
            self.source.setExtraSelections([])
            self.source.clear()
            self.detail.clear()
            return
        panel = self._panel
        student = panel.index.students[panel.index.owner[id(issue)]]
        self.heading.setText(line.student)
        self.heading.setToolTip(escape(f"{line.cells[0]}   ·   {line.cells[1]}\n{line.filename}"))
        scope = (panel.area, panel.visible)
        if not same_item or self._source_scope != scope:
            self._source_scope = scope
            show_record(self.source, panel.index, student, issue, panel.visible, panel.area)
        self.refresh_detail()

    def refresh_detail(self):
        issue = self._item
        if issue is None:
            return
        panel = self._panel
        info = panel.guides[id(issue)]
        tag = issue.rule_type if isinstance(issue, LocalRuleIssue) else info.tag
        original = visible_spaces(info.original) or "해당 영역 확인"
        reason = explanation(issue, info)
        fg, _ = PRIORITIES[info.priority]
        proposal = f'<b style="color:{fg}">{escape(original)}</b>'
        if info.replacement:
            proposal += f' <b style="color:{GREEN}"> →　{escape(visible_spaces(info.replacement))}</b>'
        basis = issue.source_detector if isinstance(issue, SpellIssue) else issue.basis
        notes = []
        if basis:
            notes.append(f"근거  {basis}")
        if not panel.can_apply(issue):
            notes.append("검토 전용 · 문서에 반영되지 않습니다.")
        elif panel.memo_only or not info.replacement:
            notes.append("반영 시 원문을 유지하고 형광펜과 메모로 표시합니다.")
        if issue.apply_reason:
            notes.append(issue.apply_reason)
        if not any(target is issue for _, _, target in self.source.targets):
            notes.append("위치 직접 확인  " + issue.context)
        extra = "<br>".join(escape(note) for note in notes)
        if self._compact:
            # In the stacked layout the lower pane is shallow. Put the reason
            # above the metadata so that the correction is understandable at a glance.
            self.detail.setHtml(
                f'<div style="font-size:17px">{proposal}</div>'
                f'<div style="margin-top:3px;font-size:14px"><b>확인 이유　</b>{escape(reason)}</div>'
                f'<div style="margin-top:4px;font-size:13px;color:{MUTED}">'
                f'{escape(info.area)}　·　{escape(tag)}<br>{extra}</div>'
            )
            return
        self.detail.setHtml(
            f'<span style="font-size:14px;color:{MUTED}">{escape(info.area)}　·　{escape(tag)}</span>'
            f'<div style="margin-top:7px;font-size:19px">{proposal}</div>'
            f'<div style="margin-top:9px;font-size:15px;line-height:130%"><b>확인 이유　</b>{escape(reason)}</div>'
            f'<div style="margin-top:7px;font-size:14px;color:{MUTED}">{extra}</div>'
        )

    def has_drafts(self):
        return bool(self._panel and self._panel.drafts)

    def pending_edit(self):
        return (isinstance(self._item, SpellIssue) and self.replacement.isEnabled()
                and self._item.selected_replacement != self.replacement.currentText())

    def _edit_status(self):
        pending = self.pending_edit()
        self.discard.setVisible(pending)
        self.save.setText("교정어 저장" if self.replacement.currentText() else "메모로 저장")
        if isinstance(self._item, SpellIssue) and self.replacement.isEnabled():
            if pending:
                self._panel.drafts[id(self._item)] = self.replacement.currentText()
            else:
                self._panel.drafts.pop(id(self._item), None)
        self.caption.setVisible(not self.model.lines or self.has_drafts())
        if not self.model.lines:
            filtered = bool(self._panel and self._panel.index.initial_decisions)
            self.caption.setText("현재 조건에 맞는 항목이 없습니다. 필터와 검색어를 확인하세요." if filtered
                                 else "점검 항목이 없습니다. 검사 범위와 경고를 확인하세요.")
        elif self.has_drafts():
            self.caption.setText(f"미저장 교정어 {len(self._panel.drafts)}건  ·  편집 내용은 항목별로 유지됩니다. "
                                 "교정어 저장 또는 Enter를 눌러야 사본에 반영됩니다.")
        else:
            self.caption.clear()

    def eventFilter(self, watched, event):
        # Do not change a suggestion when scrolling past the editor.
        if event.type() == QEvent.Type.Wheel and not self.replacement.view().isVisible():
            event.ignore()
            return True
        # Handle Enter once, before QComboBox can change the current suggestion.
        if event.type() == QEvent.Type.KeyPress and self.replacement.isEnabled():
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if not event.isAutoRepeat():
                    self._save()
                return True
            if event.key() == Qt.Key.Key_Escape:
                self._discard()
                return True
        return super().eventFilter(watched, event)

    def _discard(self):
        if isinstance(self._item, SpellIssue):
            self.replacement.setEditText(self._item.selected_replacement)
            self.table.setFocus()

    def _save(self):
        if isinstance(self._item, SpellIssue) and self._panel.can_apply(self._item):
            self._saved_text = None
            self._panel.drafts.pop(id(self._item), None)
            self.replacement_saved.emit(self._item, self.replacement.currentText())

    def _choose(self, item, checked):
        if id(item) not in self.model.positions or not self._panel.can_apply(item):
            return
        if self._item is not item:
            self.reveal(item)
        if checked and self.pending_edit():
            self._save()
            return
        item.selected = checked
        self.changed.emit()

    def _review(self, done):
        if self._item is not None:
            self._panel.index.set_reviewed(self._item, done)
            self.changed.emit()
