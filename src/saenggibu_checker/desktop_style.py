"""Shared desktop appearance. No engine or document state belongs in this module."""

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QSpinBox, QWidget

# The Windows Noto Sans KR variable face can map 600 to a hairline in Qt.
# Use the font's real Medium and Bold weights for controls and headings.
SHEET = """
QMainWindow, QDialog { background: #f3f6fa; }
QWidget { color: #142b3b; font-family: "Noto Sans KR", "Malgun Gothic", "맑은 고딕", "Segoe UI";
          font-size: 14px; selection-color: #142b3b; selection-background-color: #cef0e9; }
QFrame#header, QFrame#card, QFrame#toolbar {
    background: #ffffff; border: 1px solid #d8e3ea; border-radius: 12px;
}
QFrame#header { border: none; border-bottom: 1px solid #d8e3ea; border-radius: 0; }
QFrame#actionBar { background: #ffffff; border-top: 1px solid #d8e3ea; }
QFrame#stepLine { background: #cedce2; }
QTabWidget::pane { border: none; background: transparent; padding: 0; }
QTabBar::tab { padding: 8px 13px; margin: 0 6px 6px 0; color: #455e71; font-weight: 500;
               background: transparent; border-bottom: 3px solid transparent; }
QTabBar::tab:selected { color: #006d65; border-bottom: 3px solid #006d65; }
QTabBar::tab:hover { background: #e4f5f1; }
QTabBar::tab:disabled { color: #899ba7; }
QLabel#brand { font-size: 18px; font-weight: bold; color: #112d3d; }
QLabel#section { font-size: 18px; font-weight: bold; }
QLabel#muted { color: #455e71; font-size: 13px; }
QLabel#count { color: #142b3b; font-size: 14px; font-weight: bold; }
QLabel#warning { color: #904800; background: #fff2d9; padding: 7px 10px; border-radius: 6px; }
QPushButton {
    background: white; border: 1px solid #c7d5dd; border-radius: 7px; padding: 6px 11px;
    color: #243c4e; font-size: 14px; font-weight: 500;
}
QPushButton:hover { background: #f0faf8; color: #005d55; border-color: #74aca6; }
QPushButton:pressed, QPushButton:checked, QPushButton#settingsBtn {
    background: #e4f5f1; color: #006d65; border-color: #bedfd9;
}
QPushButton#settingsBtn:hover { background: #d1ede8; }
QPushButton:disabled { background: #edf2f5; border-color: #dce5eb; color: #788b98; }
QPushButton#primaryBtn, QPushButton#primaryButton, QPushButton#applyBtn, QPushButton#zipBtn {
    background: #006d65; color: white; border: 1px solid #006d65;
    padding: 8px 17px; font-weight: bold;
}
QPushButton#primaryBtn:hover, QPushButton#primaryButton:hover, QPushButton#applyBtn:hover, QPushButton#zipBtn:hover {
    background: #00574f;
}
QPushButton#stopBtn { background: #fdecef; color: #ad2838; border: 1px solid #edc1c7; }
QPushButton#stopBtn:hover { background: #f9d5db; }
QPushButton#primaryBtn:disabled, QPushButton#primaryButton:disabled, QPushButton#applyBtn:disabled,
QPushButton#zipBtn:disabled, QPushButton#stopBtn:disabled, QPushButton#settingsBtn:disabled {
    background: #e5edf0; border-color: #dce5eb; color: #677e8a;
}
QPushButton#subtleBtn { font-size: 14px; padding: 6px 11px; }
QPushButton#addFile { background: #006d65; color: white; padding: 6px 14px; border-color: #006d65; }
QPushButton#addFile:hover { background: #00574f; }
QPushButton#addFile:disabled { background: #e5edf0; border-color: #dce5eb; color: #677e8a; }
QPushButton#viewLink, QPushButton#stageLink {
    color: #536879; background: transparent; border: none; border-bottom: 3px solid transparent;
    border-radius: 0; font-size: 16px; font-weight: bold; padding: 7px 6px;
}
QPushButton#stageLink { font-size: 15px; padding: 6px 8px; border: none; border-radius: 7px; }
QPushButton#stageLink:checked { color: #006d65; background: transparent; }
QPushButton#viewLink:checked { color: #006d65; border-bottom: 3px solid #006d65; }
QPushButton#stageLink:hover, QPushButton#viewLink:hover { color: #005c55; background: #eaf7f4; }
QPushButton#stageLink:disabled { color: #637788; }
QPushButton#stageLink:disabled:checked { color: #006d65; }
QPushButton#plainBtn { background: transparent; color: #536879; padding: 5px 7px; border-color: transparent; }
QPushButton#plainBtn:hover { color: #006d65; background: #e4f5f1; }
QPushButton:focus, QPushButton#plainBtn:focus {
    border-color: #00776c;
}
QPushButton#viewLink:focus, QPushButton#stageLink:focus { background: #edf6f5; }
QPushButton#primaryBtn:focus, QPushButton#primaryButton:focus, QPushButton#applyBtn:focus { border-color: #142b3b; }
QMenu { background: #ffffff; padding: 5px; border: 1px solid #c7d5dd; }
QMenu::item { padding: 7px 22px; border-radius: 5px; }
QMenu::item:selected { color: #006d65; background: #e4f5f1; }
QMenu::item:disabled { color: #788b98; }
QMenu::separator { height: 1px; margin: 5px; background: #dce5eb; }
QToolTip { background: #142b3b; color: white; padding: 5px; border: none; }
QComboBox, QLineEdit, QSpinBox, QPlainTextEdit, QTextEdit, QTextBrowser {
    background: white; border: 1px solid #c7d5dd; border-radius: 7px; padding: 6px 10px; color: #142b3b;
}
QComboBox { padding-right: 24px; }
QSpinBox { padding-right: 30px; }
QSpinBox::up-button, QSpinBox::down-button { width: 26px; border: none; background: transparent; }
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background: #e4f5f1; border-radius: 4px; }
ModernSpinBox::up-arrow, ModernSpinBox::down-arrow { width: 0; height: 0; image: none; }
QComboBox::drop-down { border: none; width: 25px; subcontrol-origin: padding; subcontrol-position: top right; }
ModernComboBox::down-arrow { image: none; width: 0px; height: 0px; }
QComboBox QLineEdit { padding: 0; border: none; background: transparent; }
QComboBox:focus, QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus { border-color: #006d65; }
QComboBox:disabled, QLineEdit:disabled, QPlainTextEdit:disabled, QSpinBox:disabled {
    background: #f2f6f8; color: #738997;
}
QComboBox QAbstractItemView { padding: 4px; background: white; border: 1px solid #c7d5dd;
                             selection-background-color: #e4f5f1; selection-color: #006d65; }
QScrollArea { border: none; background: #f3f6fa; }
QScrollArea > QWidget > QWidget { background: #f3f6fa; }
QListWidget, QTableView { background: white; alternate-background-color: #f5f8fb; gridline-color: #e3ebef; border: 1px solid #d5e0e7; border-radius: 8px;
                         selection-background-color: #e4f5f1; selection-color: #142b3b; }
QListWidget { padding: 3px; }
QListWidget::item { padding: 7px 9px; border-radius: 5px; }
QListWidget::item:hover { background: #f2f6f8; }
QListWidget::item:selected { background: #e4f5f1; color: #006d65; }
QTableWidget::item { padding: 3px 6px; border-bottom: 1px solid #e6edf1; }
QTableWidget::item:selected { background: #e4f5f1; color: #142b3b; }
QTableWidget, QTableWidget::item { font-size: 14px; }
QHeaderView::section { background: #f6f9fa; color: #536879; font-size: 13px; font-weight: bold;
                       padding: 6px; border: none; border-bottom: 1px solid #dce5eb; }
QProgressBar { border: none; border-radius: 4px; height: 8px; background: #dce5eb; color: transparent; }
QProgressBar::chunk { background: #006d65; border-radius: 4px; }
QScrollBar:vertical { background: transparent; width: 12px; margin: 3px 2px; }
QScrollBar::handle:vertical { background: #aec2ce; border-radius: 4px; min-height: 25px; }
QScrollBar:horizontal { background: transparent; height: 12px; margin: 2px 3px; }
QScrollBar::handle:horizontal { background: #aec2ce; border-radius: 4px; min-width: 25px; }
QScrollBar::handle:hover { background: #71908e; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QSplitter::handle { background: transparent; }
QSplitter::handle:hover { background: #b5e2da; }
"""


class ModernSpinBox(QSpinBox):
    """Match the selector chevrons without using theme-dependent system arrows."""

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#475569" if self.isEnabled() else "#94a3b8"), 1.6,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            x = self.width() - 15
            for direction in (-1, 1):
                y = self.height() / 2 + direction * 6
                path = QPainterPath()
                path.moveTo(x - 3.5, y - 1.75 * direction)
                path.lineTo(x, y + 1.75 * direction)
                path.lineTo(x + 3.5, y - 1.75 * direction)
                painter.drawPath(path)


class ModernComboBox(QComboBox):
    """QComboBox with crisp vector-drawn chevron arrow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = self.width() - 16.0
        cy = self.height() / 2.0 + 0.5
        path = QPainterPath()
        path.moveTo(cx - 4.2, cy - 2.2)
        path.lineTo(cx, cy + 2.2)
        path.lineTo(cx + 4.2, cy - 2.2)
        col = QColor("#94a3b8") if not self.isEnabled() else QColor("#475569")
        pen = QPen(col, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


class ModernCheckBox(QCheckBox):
    """Crisp, DPI-independent, vector-rendered rounded checkbox."""

    def __init__(self, text: str = "", parent: QWidget | None = None, box_size: int = 19) -> None:
        super().__init__(text, parent)
        self._box_size = box_size
        self._hovered = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def sizeHint(self) -> QSize:
        b = self._box_size
        if not self.text():
            return QSize(b + 6, b + 6)
        fm = QFontMetrics(self.font())
        tw = fm.horizontalAdvance(self.text())
        th = max(b + 6, fm.height() + 6)
        return QSize(b + 10 + tw + 4, th)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        b = float(self._box_size)
        has_text = bool(self.text())
        bx = 2.0 if has_text else (self.width() - b) / 2.0
        by = (self.height() - b) / 2.0
        box_rect = QRectF(bx, by, b, b)

        checked = self.isChecked()
        enabled = self.isEnabled()

        if self.hasFocus() and enabled:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 109, 101, 64))
            p.drawRoundedRect(box_rect.adjusted(-2.5, -2.5, 2.5, 2.5), 7.0, 7.0)

        if not enabled:
            bg = QColor("#e2e8f0") if checked else QColor("#f1f5f9")
            border = QColor("#cbd5e1")
            tick_col = QColor("#94a3b8")
        elif checked:
            bg = QColor("#00574f") if self._hovered else QColor("#006d65")
            border = bg
            tick_col = QColor("#ffffff")
        else:
            bg = QColor("#e4f5f1") if self._hovered else QColor("#ffffff")
            border = QColor("#006d65") if self._hovered else QColor("#cbd5e1")
            tick_col = QColor("#ffffff")

        p.setBrush(bg)
        p.setPen(QPen(border, 1.5))
        p.drawRoundedRect(box_rect, 5.5, 5.5)

        if checked:
            path = QPainterPath()
            path.moveTo(bx + b * 0.24, by + b * 0.52)
            path.lineTo(bx + b * 0.43, by + b * 0.71)
            path.lineTo(bx + b * 0.77, by + b * 0.31)
            pen = QPen(tick_col, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

        if has_text:
            text_x = int(bx + b + 9)
            text_rect = QRectF(text_x, 0, self.width() - text_x, self.height())
            text_color = QColor("#94a3b8") if not enabled else (QColor("#142b3b") if not self._hovered else QColor("#006d65"))
            p.setPen(text_color)
            p.setFont(self.font())
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())

        p.end()
