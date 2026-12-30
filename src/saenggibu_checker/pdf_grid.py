"""Recognize only simple NEIS PDF tables with independently aligned student rows.

Content extraction order is unreliable. Every non-space token must have matching
coordinates and a unique row/column before a page can carry student identities.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import re
from statistics import median
from typing import TYPE_CHECKING

from .hwpx_parser import NAME_HEADER_KEYWORDS, _CLASS_LABEL, _PAGE_LABEL, _extract_valid_student_name

if TYPE_CHECKING:
    from PySide6.QtPdf import QPdfDocument


@dataclass
class PageGrid:
    classroom: tuple[str, str]
    rows: dict[int, dict[int, str]]


@dataclass(frozen=True)
class _Word:
    left: float
    right: float
    mid_y: float
    height: float
    text: str


_NARRATIVE = {
    "교과학습발달상황", "세부능력및특기사항", "성취수준및특기사항", "행동특성및종합의견",
    "창의적체험활동", "창의적체험활동상황", "자율활동", "진로활동", "동아리활동",
    "자율·자치/동아리/진로", "자율·자치활동", "봉사활동", "봉사활동실적",
}
_NUMERIC = {"수업일수", "결석", "결석일수", "지각", "조퇴", "결과"}
_COLUMNS = _NARRATIVE | _NUMERIC | {"특기사항", "출결특기사항", "출결상황특기사항", "비고"}


def _positioned_lines(doc: QPdfDocument, page: int, text: str) -> tuple[list[list[_Word]], float] | None:
    words = []
    # Reject a bad Unicode index mapping instead of guessing the adjacent glyph.
    for match in re.finditer(r"\S+", text):
        selection = doc.getSelectionAtIndex(page, match.start(), len(match[0]))
        rect = selection.boundingRectangle()
        if (selection.text() != match[0] or len(selection.bounds()) != 1
                or rect.isEmpty() or not all(isfinite(v) for v in rect.getRect())):
            return None
        words.append(_Word(rect.left(), rect.right(), rect.center().y(), rect.height(), match[0]))
    if not words:
        return None
    height = median(w.height for w in words)
    lines: list[list[_Word]] = []
    for word in sorted(words, key=lambda w: w.mid_y):
        if not lines or word.mid_y - lines[-1][0].mid_y >= height:
            lines.append([word])
            continue
        if word.mid_y - lines[-1][0].mid_y > height * 0.55:
            return None
        lines[-1].append(word)
    for line in lines:
        line.sort(key=lambda w: w.left)
        if any(b.left < a.right - height * 0.15 for a, b in zip(line, line[1:])):
            return None
    return lines, height


def _header(line: list[_Word], height: float) -> list[_Word] | None:
    cells: list[_Word] = []
    for word in line:
        if cells and word.left - cells[-1].right < height * 0.75:
            prev = cells[-1]
            cells[-1] = _Word(prev.left, word.right, prev.mid_y, prev.height, prev.text + word.text)
        else:
            cells.append(word)
    labels = [w.text for w in cells]
    if (len(labels) < 3 or len(set(labels)) != len(labels)
            or labels[0] not in ("번호", "학번") or labels[1] not in NAME_HEADER_KEYWORDS
            or not set(labels[2:]) <= _COLUMNS or not set(labels[2:]) & _NARRATIVE):
        return None
    return cells


def _student(line: list[_Word], header: list[_Word], height: float) -> dict[int, str] | None:
    # A token crossing an estimated column boundary could belong to either
    # field. A tight word pair near a boundary could be a single phrase.
    cuts = [(a.right + b.left) / 2 for a, b in zip(header, header[1:])]
    cells: dict[int, list[_Word]] = {}
    col = 1
    for pos, word in enumerate(line):
        previous = col
        while col <= len(cuts) and word.left > cuts[col - 1]:
            col += 1
        if col <= len(cuts) and word.right >= cuts[col - 1]:
            return None
        if pos and previous != col and word.left - line[pos - 1].right < height * 0.65:
            return None
        cells.setdefault(col, []).append(word)
    row = {c: " ".join(w.text for w in items) for c, items in cells.items()}
    if not re.fullmatch(r"[1-9]\d{0,2}", row.get(1, "")) or not _extract_valid_student_name(row.get(2, "")):
        return None
    for c, heading in enumerate(header, 1):
        if c not in cells:
            if heading.text in _NARRATIVE:
                return None
            continue
        first, last = cells[c][0], cells[c][-1]
        if c <= 2 or heading.text in _NUMERIC:
            # Require either left-aligned or centred number/name anchors.
            delta_mid = abs((first.left + last.right - heading.left - heading.right) / 2)
            if min(abs(first.left - heading.left), delta_mid) > height * 1.5:
                return None
        if heading.text in _NUMERIC and not re.fullmatch(r"\d{1,3}", row[c]):
            return None
    return row


def page_grid(doc: QPdfDocument, page: int, text: str) -> PageGrid | None:
    """Read a self-contained page. Never continue a previous page's student by proximity."""
    if len(text) > 20000 or re.search(r"[\ufffd\ue000-\uf8ff]", text):
        return None
    compact = re.sub(r"\s+", "", text)
    if not _CLASS_LABEL.search(compact) or not any(label in compact for label in NAME_HEADER_KEYWORDS):
        return None
    if len(text.split()) > 1500:
        return None
    positioned = _positioned_lines(doc, page, text)
    if not positioned:
        return None
    lines, height = positioned
    label = None
    header = None
    rows = {}
    numbers = set()
    for line in lines:
        joined = "".join(w.text for w in line)
        if header is None:
            if marker := _CLASS_LABEL.fullmatch(joined):
                if label is not None:
                    return None
                label = marker.groups()
                continue
            if _PAGE_LABEL.fullmatch(joined):
                continue
            header = _header(line, height)
            if not label or not header:
                return None
            rows[1] = {i: w.text for i, w in enumerate(header, 1)}
            continue
        if line is lines[-1] and re.fullmatch(r"\d+/\d+", joined):
            continue
        row = _student(line, header, height)
        if not row or row[1] in numbers:
            return None
        numbers.add(row[1])
        rows[len(rows) + 1] = row
    if not label or not numbers:
        return None
    return PageGrid(label, rows)
