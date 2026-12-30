"""Locally drawn, single-colour toolbar icons on a shared 24-unit grid."""
from __future__ import annotations

from math import cos, pi, sin

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap


def _path(name: str) -> QPainterPath:
    path = QPainterPath()

    def line(x, y, *points):
        path.moveTo(x, y)
        for a, b in points:
            path.lineTo(a, b)

    def box(x, y, w, h, radius=2):
        path.addRoundedRect(QRectF(x, y, w, h), radius, radius)

    def circle(cx, cy, radius):
        path.addEllipse(QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius))

    if name in ("file-add", "report", "zip"):
        # A common page silhouette with a folded upper right corner.
        line(6.5, 2.5, (14, 2.5), (19.5, 8), (19.5, 19.5))
        path.quadTo(19.5, 21.5, 17.5, 21.5)
        path.lineTo(6.5, 21.5)
        path.quadTo(4.5, 21.5, 4.5, 19.5)
        path.lineTo(4.5, 4.5)
        path.quadTo(4.5, 2.5, 6.5, 2.5)
        path.closeSubpath()
        line(14, 2.5, (14, 8), (19.5, 8))
        if name == "file-add":
            line(8.5, 14, (15.5, 14))
            line(12, 10.5, (12, 17.5))
        elif name == "report":
            line(8.5, 8, (10, 8))
            line(8.5, 12.5, (15.5, 12.5))
            line(8.5, 17, (14, 17))
        else:
            for i in range(4):
                x = 8.5 + (i % 2) * 2
                line(x, 5 + 2.6 * i, (x + 0.7, 5 + 2.6 * i))
            box(8.5, 15.5, 4, 3, 0.8)
    elif name == "folder":
        line(2.5, 9, (2.5, 6))
        path.quadTo(2.5, 4, 4.5, 4)
        path.lineTo(9, 4)
        path.lineTo(11.5, 7)
        path.lineTo(19.5, 7)
        path.quadTo(21.5, 7, 21.5, 9)
        path.lineTo(21.5, 18)
        path.quadTo(21.5, 20, 19.5, 20)
        path.lineTo(4.5, 20)
        path.quadTo(2.5, 20, 2.5, 18)
        path.closeSubpath()
        line(2.5, 10.5, (21.5, 10.5))
    elif name == "settings":
        for tooth in range(8):
            for offset, radius in ((-0.5, 8), (-0.32, 8), (-0.19, 10), (0.19, 10), (0.32, 8)):
                angle = (tooth + offset) * pi / 4
                point = (12 + radius * cos(angle), 12 + radius * sin(angle))
                if path.elementCount() == 0:
                    path.moveTo(*point)
                else:
                    path.lineTo(*point)
        path.closeSubpath()
        circle(12, 12, 3.3)
    elif name == "mail":
        box(2, 4.5, 20, 15, 2.5)
        line(3.5, 7, (12, 13), (20.5, 7))
    elif name == "external":
        line(13, 3.5, (20.5, 3.5), (20.5, 11))
        line(20, 4, (10, 14))
        line(9, 5, (5.5, 5))
        path.quadTo(3, 5, 3, 7.5)
        path.lineTo(3, 18.5)
        path.quadTo(3, 21, 5.5, 21)
        path.lineTo(16.5, 21)
        path.quadTo(19, 21, 19, 18.5)
        path.lineTo(19, 15)
    elif name == "help":
        circle(12, 12, 9.5)
        path.moveTo(9, 9)
        path.cubicTo(9.5, 5.5, 15.5, 6, 15, 9.5)
        path.cubicTo(14.7, 11.5, 12, 11, 12, 13.5)
        line(12, 17, (12, 17.1))
    elif name == "scan":
        for x, y in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            line(12 + 9*x, 12 + 4*y, (12 + 9*x, 12 + 9*y), (12 + 4*x, 12 + 9*y))
        line(7, 12, (10.5, 15.5), (17, 9))
    elif name == "search":
        circle(10, 10, 7)
        line(15, 15, (21, 21))
    elif name == "filter":
        line(2.5, 4, (21.5, 4), (14, 12.5), (14, 18.5), (10, 21), (10, 12.5))
        path.closeSubpath()
    elif name == "save":
        line(3, 5, (3, 19))
        path.quadTo(3, 21, 5, 21)
        path.lineTo(19, 21)
        path.quadTo(21, 21, 21, 19)
        path.lineTo(21, 8)
        path.lineTo(16, 3)
        path.lineTo(5, 3)
        path.quadTo(3, 3, 3, 5)
        path.closeSubpath()
        line(7.5, 3, (7.5, 8.5), (15, 8.5), (15, 3))
        line(7.5, 21, (7.5, 13), (16.5, 13), (16.5, 21))
    elif name == "export":
        line(3, 14.5, (3, 20.5), (21, 20.5), (21, 14.5))
        line(12, 15, (12, 3))
        line(6.5, 8.5, (12, 3), (17.5, 8.5))
    elif name == "print":
        line(6.5, 8, (6.5, 3), (17.5, 3), (17.5, 8))
        line(6.5, 17, (2.5, 17), (2.5, 8), (21.5, 8), (21.5, 17), (17.5, 17))
        line(17.5, 11, (18, 11))
        box(6.5, 14, 11, 7, 0.6)
    elif name == "edit":
        line(3, 21, (4.5, 15), (16, 3.5))
        path.quadTo(17.5, 2, 19, 3.5)
        path.lineTo(20.5, 5)
        path.quadTo(22, 6.5, 20.5, 8)
        path.lineTo(9, 19.5)
        path.closeSubpath()
        line(13.5, 6, (18, 10.5))
    elif name == "back":
        line(11, 4.5, (3.5, 12), (11, 19.5))
        line(4, 12, (21, 12))
    elif name == "copy":
        line(7.5, 16, (4.5, 16))
        path.quadTo(2.5, 16, 2.5, 14)
        path.lineTo(2.5, 4.5)
        path.quadTo(2.5, 2.5, 4.5, 2.5)
        path.lineTo(14, 2.5)
        path.quadTo(16, 2.5, 16, 4.5)
        path.lineTo(16, 7.5)
        box(7.5, 7.5, 14, 14)
    elif name == "check":
        line(3.5, 12, (9, 17.5), (20.5, 6))
    elif name == "table":
        box(2.5, 3.5, 19, 17)
        line(2.5, 9, (21.5, 9))
        line(2.5, 15, (21.5, 15))
        line(9, 9, (9, 20.5))
    elif name == "student":
        circle(12, 7, 4.5)
        path.moveTo(3.5, 21)
        path.cubicTo(3.5, 12, 20.5, 12, 20.5, 21)
    elif name == "compare":
        line(3, 7.5, (20.5, 7.5), (16, 3))
        line(21, 16.5, (3.5, 16.5), (8, 21))
    elif name == "chart":
        line(3, 20.5, (21, 20.5))
        for x, y in ((6, 13), (12, 4), (18, 8)):
            line(x, 16.5, (x, y))
    elif name == "stop":
        box(4, 4, 16, 16, 3)
    elif name == "protection":
        line(12, 2, (20, 5), (20, 11))
        path.quadTo(20, 17.5, 12, 22)
        path.quadTo(4, 17.5, 4, 11)
        path.lineTo(4, 5)
        path.closeSubpath()
        line(8, 11, (11, 14), (16, 9))
    elif name == "options":
        for y, x in ((6, 9), (12, 16), (18, 7)):
            line(2.5, y, (x-2, y))
            line(x+2, y, (21.5, y))
            circle(x, y, 2)
    elif name == "forward":
        line(13, 4.5, (20.5, 12), (13, 19.5))
        line(20, 12, (3, 12))
    else:
        raise ValueError(f"Unknown action icon: {name}")
    return path


def icon(name: str, color: str = "#006d65") -> QIcon:
    """Build after QApplication starts. Qt chooses a raster for the display scale."""
    path = _path(name)
    result = QIcon()
    variants = [(QIcon.Mode.Normal, color)]
    if color.lower() in ("#fff", "#ffffff"):
        variants.append((QIcon.Mode.Disabled, "#677e8a"))
    for mode, ink in variants:
        pen = QPen(QColor(ink), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        for size in (16, 20, 24, 32, 40, 48, 64):
            pixmap = QPixmap(size, size)
            pixmap.fill(Qt.GlobalColor.transparent)
            with QPainter(pixmap) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.scale(size / 24, size / 24)
                painter.setPen(pen)
                painter.drawPath(path)
            result.addPixmap(pixmap, mode)
    return result


def step_icon(number: int) -> QIcon:
    """Use the native checked state so the selected step stays in sync."""
    result = QIcon()
    for on in (True, False):
        for size in (24, 30, 36, 42, 48, 72):
            pixmap = QPixmap(size, size)
            pixmap.fill(Qt.GlobalColor.transparent)
            with QPainter(pixmap) as p:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#006d65" if on else "#e9eff3"))
                p.drawEllipse(pixmap.rect())
                font = QFont("Segoe UI")
                font.setPixelSize(round(size * .56))
                font.setBold(True)
                p.setFont(font)
                p.setPen(QColor("white" if on else "#486174"))
                p.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, str(number))
            for mode in (QIcon.Mode.Normal, QIcon.Mode.Active, QIcon.Mode.Disabled):
                result.addPixmap(pixmap, mode, QIcon.State.On if on else QIcon.State.Off)
    return result


def draw_inbox(p: QPainter, area: QRectF):
    """An open folder and a record sheet, drawn directly at the display's DPI."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(area.topLeft())
    p.scale(area.width() / 146, area.height() / 100)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#d6eee9"))
    p.drawEllipse(QRectF(15, 86, 116, 10))
    # Back flap and tab.
    tab = QPainterPath()
    tab.moveTo(28, 77)
    tab.lineTo(23, 33)
    tab.quadTo(22, 25, 30, 25)
    tab.lineTo(51, 25)
    tab.lineTo(61, 34)
    tab.lineTo(115, 34)
    tab.quadTo(122, 34, 121, 42)
    tab.lineTo(113, 82)
    tab.closeSubpath()
    p.fillPath(tab, QColor("#00776d"))
    p.save()
    p.translate(74, 44)
    p.rotate(9)
    p.setPen(QPen(QColor("#a8d9d3"), 1.4))
    p.setBrush(QColor("#e0faf4"))
    p.drawRoundedRect(QRectF(-24, -32, 58, 63), 5, 5)
    p.restore()
    p.save()
    p.translate(72, 39)
    p.rotate(-7)
    p.setPen(QPen(QColor("#abd9d1"), 1.4))
    p.setBrush(QColor("white"))
    p.drawRoundedRect(QRectF(-29, -32, 58, 70), 5, 5)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#00776d"))
    p.drawRoundedRect(QRectF(-19, -21, 20, 4), 2, 2)
    p.setBrush(QColor("#b1d6d4"))
    for y in (-11, -3, 5):
        p.drawRoundedRect(QRectF(-19, y, 38, 3), 1.5, 1.5)
    p.restore()
    flap = QPainterPath()
    flap.moveTo(22, 54)
    flap.quadTo(21, 47, 29, 47)
    flap.lineTo(117, 47)
    flap.quadTo(125, 47, 124, 54)
    flap.lineTo(117, 83)
    flap.quadTo(116, 90, 108, 90)
    flap.lineTo(38, 90)
    flap.quadTo(30, 90, 29, 83)
    flap.closeSubpath()
    tint = QLinearGradient(66, 47, 77, 90)
    tint.setColorAt(0, QColor("#25b8a3"))
    tint.setColorAt(1, QColor("#008378"))
    p.fillPath(flap, tint)
    p.setPen(QPen(QColor("white"), 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(73, 78, 73, 59)
    p.drawLine(64, 68, 73, 59)
    p.drawLine(82, 68, 73, 59)
    p.setPen(QPen(QColor("#52b6a6"), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for x, y, r in ((14, 18, 4), (126, 19, 6), (137, 65, 3)):
        p.drawLine(x-r, y, x+r, y)
        p.drawLine(x, y-r, x, y+r)
    p.restore()
