"""Read-only summary of the planned HWPX copies."""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from .action_icons import icon


@dataclass(frozen=True)
class SaveEstimate:
    source: Path
    corrections: int = 0
    memos: int = 0
    held: int = 0
    review_only: int = 0
    outside: int = 0
    read_only_reason: str = ""

    def line(self):
        if self.read_only_reason:
            return f"{self.source.name}   검토 전용 · 한글 생성 제외"
        return (f"{self.source.name}   교정 {self.corrections} · 메모 {self.memos} · 충돌 등 보류 {self.held} · "
                f"검토 전용 {self.review_only} · 화면 밖 선택 {self.outside}")


class SavePreviewDialog(QDialog):
    def __init__(self, parent, estimates, warnings, drafts, output_dir):
        super().__init__(parent)
        self.setWindowTitle("저장 전 확인")
        self.resize(740, 500)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        copies = sum(not entry.read_only_reason for entry in estimates)
        title = QLabel(f"HWPX 사본 {copies}개를 만듭니다")
        title.setObjectName("section")
        layout.addWidget(title)
        totals = [
            sum(entry.corrections for entry in estimates),
            sum(entry.memos for entry in estimates),
            sum(entry.held for entry in estimates),
        ]
        counts = QFrame()
        counts.setObjectName("card")
        row = QHBoxLayout(counts)
        row.setContentsMargins(18, 12, 18, 12)
        for title, value in zip(("수정표시", "메모", "보류"), totals):
            stack = QVBoxLayout()
            category = QLabel(title)
            category.setObjectName("muted")
            stack.addWidget(category)
            count = QLabel(f"{value}건")
            color = "#904800" if title == "보류" and value else "#142b3b"
            count.setStyleSheet(f"font-size: 22px; font-weight: bold; color: {color};")
            stack.addWidget(count)
            row.addLayout(stack, 1)
        layout.addWidget(counts)
        outside = sum(entry.outside for entry in estimates)
        scope = QLabel(f"선택 {sum(totals)}건 중 화면 밖 선택 {outside}건 포함   ·   "
                       "저장할 때 원문과 다시 대조합니다.")
        scope.setObjectName("count")
        scope.setWordWrap(True)
        layout.addWidget(scope)
        if drafts:
            notice = QLabel(
                f"저장하지 않은 교정어 {drafts}건은 반영되지 않습니다. 선택한 항목은 편집 전 값으로 처리합니다.\n"
                "편집한 내용을 반영하려면 ‘검토 계속’으로 돌아가 교정어를 저장하세요."
            )
            notice.setObjectName("warning")
            notice.setWordWrap(True)
            layout.addWidget(notice)

        details = QPlainTextEdit()
        details.setAccessibleName("파일별 예상 결과와 보류 사유")
        details.setReadOnly(True)
        lines = []
        for entry in estimates:
            lines.append(entry.line())
            lines.append(f"    {entry.source}")
            if entry.read_only_reason:
                lines.append(f"    {entry.read_only_reason}")
        if warnings:
            lines.extend(("", "보류 사유와 주의 사항", *warnings))
        details.setPlainText("\n".join(lines))
        layout.addWidget(details, 1)

        destination = QLabel()
        destination.setTextFormat(Qt.TextFormat.PlainText)
        destination.setWordWrap(True)
        destination.setText(f"저장 위치   {output_dir or '원본과 같은 폴더'}")
        destination.setObjectName("muted")
        layout.addWidget(destination)
        actions = QHBoxLayout()
        actions.addWidget(QLabel("원본을 유지합니다. 최종 수락과 거부는 한글에서 진행하세요."), 1)
        back = QPushButton("검토 계속")
        back.clicked.connect(self.reject)
        back.setDefault(True)
        actions.addWidget(back)
        save = QPushButton("사본 만들기")
        save.setIcon(icon("check", "#ffffff"))
        save.setObjectName("primaryBtn")
        save.setEnabled(bool(copies))
        save.clicked.connect(self.accept)
        actions.addWidget(save)
        layout.addLayout(actions)
        back.setFocus()
