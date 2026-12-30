"""Shared priority markers, keyboard-navigable rows and the source text viewer."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygon
from PySide6.QtWidgets import QMenu, QStyle, QStyledItemDelegate, QTextEdit


ROW_ROLE = Qt.ItemDataRole.UserRole + 1
MUTED = "#536879"
INK = "#142B3B"
GREEN = "#006D65"
PRIORITIES = (("#AD2838", "#FDECEF"), ("#904800", "#FFF2D9"),
              ("#315B9E", "#EBF1FF"), (MUTED, "#ECF0F3"))
PRIORITY_LABELS = ("우선 확인", "확인 권장", "참고", "자동 제외")


def draw_priority(painter: QPainter, x: int, y: int, priority: int, font: QFont | None = None) -> int:
    """Use distinct shapes and words in addition to color, including in grayscale."""
    fg, bg = PRIORITIES[priority]
    label = PRIORITY_LABELS[priority]
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    face = QFont(font or painter.font())
    if font is None:
        face.setPixelSize(13)
    face.setBold(True)
    width = QFontMetrics(face).horizontalAdvance(label) + 36
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(bg))
    painter.drawRoundedRect(QRect(x, y, width, 24), 6, 6)
    painter.setBrush(QColor(fg))
    if priority == 0:
        painter.drawPolygon(QPolygon([QPoint(x+14, y+4), QPoint(x+6, y+19), QPoint(x+22, y+19)]))
    else:
        painter.drawEllipse(QRect(x+7, y+5, 14, 14))
    painter.setPen(QColor(fg))
    painter.setFont(face)
    painter.drawText(QRect(x+27, y, width-27, 24), Qt.AlignmentFlag.AlignVCenter, label)
    face.setPixelSize(11 if priority == 0 else 12)
    painter.setFont(face)
    painter.setPen(QColor("white"))
    icon = ("!", "?", "i", "−")[priority]
    painter.drawText(QRect(x+4, y+(2 if priority == 0 else 0), 20, 24), Qt.AlignmentFlag.AlignCenter, icon)
    painter.restore()
    return width


@dataclass(frozen=True)
class ReviewRow:
    title: str
    subtitle: str
    badge: str
    priority: int
    number: str = ""
    complete: bool = False
    marked: bool = False


class ReviewRows(QStyledItemDelegate):
    """Paint only visible rows. Native items retain searchable, accessible text."""

    def __init__(self, parent, *, roster):
        super().__init__(parent)
        self.roster = roster

    def sizeHint(self, option, index):
        return QSize(80, 63 if self.roster else 94)

    def paint(self, painter, option, index):
        data = index.data(ROW_ROLE)
        if not isinstance(data, ReviewRow):
            return super().paint(painter, option, index)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(option.rect)
        r = option.rect.adjusted(3, 2, -3, -2)
        selected = option.state & QStyle.StateFlag.State_Selected
        hover = option.state & QStyle.StateFlag.State_MouseOver
        left, right = r.left() + 9, r.right() - 9
        top = r.top()
        font = QFont(option.font)

        def style(px, bold=False):
            font.setPixelSize(px)
            font.setBold(bold)
            painter.setFont(font)
            return QFontMetrics(font)

        def text(x, y, width, value, color, size, bold=False):
            metrics = style(size, bold)
            painter.setPen(QColor(color))
            painter.drawText(QRect(x, y, max(0, width), 22),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             metrics.elidedText(value, Qt.TextElideMode.ElideRight, max(0, width)))

        def pill(x, y, value, color, bg, *, align_right=False):
            width = style(12, True).horizontalAdvance(value) + 14
            if align_right:
                x -= width
            box = QRect(x, y, width, 20)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(bg))
            painter.drawRoundedRect(box, 6, 6)
            painter.setPen(QColor(color))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, value)
            return width + 6

        focus = option.state & QStyle.StateFlag.State_HasFocus
        painter.setPen(QPen(QColor(GREEN), 2 if focus else 1) if selected else Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#F0FAF8" if selected else "#F2F6F8" if hover else "#FFFFFF"))
        painter.drawRoundedRect(r, 8, 8)
        if not selected and not hover:
            painter.setPen(QColor("#E6EDF1"))
            painter.drawLine(left, r.bottom()+1, right, r.bottom()+1)
        fg, bg = PRIORITIES[data.priority]
        if self.roster:
            if data.number:
                number = data.number.zfill(2) if data.number.isdecimal() else data.number
                available = style(14, True).horizontalAdvance(number) + 8
                text(left, top+6, available, number, GREEN if selected else MUTED, 14, True)
                left += available
            available = right - left
            if data.badge:
                if data.complete:
                    fg, bg = GREEN, "#E4F5F1"
                available -= pill(right, top + 7, data.badge, fg, bg, align_right=True)
            text(left, top+6, available, data.title, GREEN if selected else INK, 15, True)
            text(r.left()+9, top+30, right-r.left()-9, data.subtitle, MUTED, 13)
        else:
            style(13, True)
            draw_priority(painter, left, top+7, data.priority, font)
            if data.complete:
                right -= pill(right, top+9, "확인", GREEN, "#E4F5F1", align_right=True)
            if data.marked:
                pill(right, top+9, "반영", GREEN, "#E4F5F1", align_right=True)
            available = r.width()-18
            text(left, top+35, available, data.title, INK, 15, True)
            summary = "  ·  ".join(filter(None, (data.badge, data.subtitle)))
            text(left, top+60, available, summary, MUTED, 13)
        painter.restore()


class SourceReader(QTextEdit):
    """A click selects only a finding whose original character range was verified."""

    activated = Signal(object)

    def __init__(self):
        super().__init__()
        self.targets = []
        self.labels = {}
        self._chooser = None
        self._pending_anchor = False
        self.setReadOnly(True)
        self.setAccessibleName("학생 원문 · 강조된 부분을 누르면 해당 항목으로 이동")
        self.setMouseTracking(True)

    def clear(self):
        if self._chooser is not None:
            self._chooser.close()
        self.labels.clear()
        self.targets.clear()
        self._pending_anchor = False
        self.setExtraSelections([])
        super().clear()

    def reveal_anchor(self):
        """Leave preceding lines visible, including on first opening a hidden tab."""
        self._pending_anchor = not self.isVisible()
        if not self._pending_anchor:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() + self.cursorRect().top() - self.viewport().height() // 3)

    def showEvent(self, event):
        super().showEvent(event)
        if self._pending_anchor:
            self.reveal_anchor()

    def _hit(self, pos):
        offset = self.cursorForPosition(pos).position()
        for first, end, issue in reversed(self.targets):
            if first <= offset < end:
                return issue
        return None

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        clickable = not event.buttons() and self._hit(event.position().toPoint()) is not None
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.IBeamCursor)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and not self.textCursor().hasSelection():
            pos = event.position().toPoint()
            offset = self.cursorForPosition(pos).position()
            hits = {id(item): item for start, end, item in self.targets if start <= offset < end}
            if len(hits) == 1:
                self.activated.emit(next(iter(hits.values())))
            elif hits:
                menu = QMenu(self)
                menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                self._chooser = menu
                menu.aboutToHide.connect(lambda: setattr(self, "_chooser", None))
                for key, item in hits.items():
                    label = self.labels.get(key, "점검 항목").replace("&", "&&")
                    action = menu.addAction(self.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, 400))
                    action.triggered.connect(lambda _checked=False, it=item: self.activated.emit(it))
                menu.popup(self.viewport().mapToGlobal(pos))
