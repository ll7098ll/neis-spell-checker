"""The application mark, shared by Qt and the Windows executable."""

from pathlib import Path
from struct import pack

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
)


ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def mark(size: int) -> QImage:
    """Draw the paper, folded corner and approval mark on a 128-unit grid."""
    image = QImage(size * 4, size * 4, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(image.width() / 128, image.height() / 128)
    p.setPen(Qt.PenStyle.NoPen)

    tile = QLinearGradient(18, 0, 110, 125)
    tile.setColorAt(0, QColor("#009C87"))
    tile.setColorAt(.58, QColor("#006F68"))
    tile.setColorAt(1, QColor("#004755"))
    p.setBrush(tile)
    p.drawRoundedRect(QRectF(3, 3, 122, 122), 29, 29)

    sheet = QPainterPath()
    sheet.moveTo(37, 21)
    sheet.lineTo(72, 21)
    sheet.lineTo(97, 46)
    sheet.lineTo(97, 96)
    sheet.quadTo(97, 105, 88, 105)
    sheet.lineTo(37, 105)
    sheet.quadTo(27, 105, 27, 95)
    sheet.lineTo(27, 31)
    sheet.quadTo(27, 21, 37, 21)
    p.fillPath(sheet.translated(0, 3), QColor(0, 36, 47, 55))
    paper = QLinearGradient(27, 21, 90, 105)
    paper.setColorAt(0, QColor("#FFFFFF"))
    paper.setColorAt(1, QColor("#E3F6F1"))
    p.fillPath(sheet, paper)

    fold = QPainterPath()
    fold.moveTo(72, 21)
    fold.lineTo(72, 39)
    fold.quadTo(72, 46, 79, 46)
    fold.lineTo(97, 46)
    p.fillPath(fold, QColor("#8FDACE"))

    p.setBrush(QColor("#05776F"))
    p.drawRoundedRect(QRectF(39, 42, 22, 7), 3.5, 3.5)
    p.drawRoundedRect(QRectF(39, 58, 28, 7), 3.5, 3.5)
    if size >= 24:
        p.drawRoundedRect(QRectF(39, 74, 13, 7), 3.5, 3.5)

    p.setBrush(tile)
    p.drawEllipse(QPointF(88, 90), 31, 31)
    badge = QLinearGradient(80, 66, 95, 112)
    badge.setColorAt(0, QColor("#B5FFE9"))
    badge.setColorAt(1, QColor("#4FE0B8"))
    p.setBrush(badge)
    p.drawEllipse(QPointF(88, 90), 25.5, 25.5)
    check = QPainterPath()
    check.moveTo(75.5, 90)
    check.lineTo(84.5, 99)
    check.lineTo(101, 81)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#034C4B"), 8 if size <= 24 else 7,
                  Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(check)
    p.end()
    return image.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)


def application_icon() -> QIcon:
    result = QIcon()
    for size in ICON_SIZES:
        result.addPixmap(QPixmap.fromImage(mark(size)))
    return result


def write_windows_icon(path: Path):
    """Write PNG frames with a standard ICO directory, without a build-time dependency."""
    frames = []
    for size in ICON_SIZES:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not mark(size).save(buffer, "PNG"):
            raise OSError("아이콘 이미지를 만들 수 없습니다.")
        frames.append(bytes(buffer.data()))
    offset = 6 + 16 * len(frames)
    directory = bytearray(pack("<HHH", 0, 1, len(frames)))
    for size, frame in zip(ICON_SIZES, frames):
        dimension = size if size < 256 else 0
        directory.extend(pack("<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(frame), offset))
        offset += len(frame)
    path.write_bytes(bytes(directory) + b"".join(frames))


if __name__ == "__main__":
    write_windows_icon(Path(__file__).resolve().parents[2] / "assets" / "checker.ico")
