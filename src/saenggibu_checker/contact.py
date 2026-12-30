"""Contact details use fixed destinations, independent of the current document."""
from __future__ import annotations

from functools import partial

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QVBoxLayout, QWidget,
)

from saenggibu_checker import __version__
from saenggibu_checker.action_icons import icon


EMAIL = "ll7098ll@bonggokcho.com"
PROFILE = "https://github.com/ll7098ll"
ISSUES = f"{PROFILE}/neis-spell-checker/issues"


class ContactDialog(QDialog):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("학교생활기록부 점검기 · 문의")
        self.setMinimumWidth(552)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        header = QHBoxLayout()
        title = QLabel("문의 및 오류 제보")
        title.setObjectName("section")
        header.addWidget(title)
        header.addStretch()
        version = QLabel(f"v{__version__} · UI2")
        version.setObjectName("muted")
        header.addWidget(version)
        layout.addLayout(header)

        card = QFrame()
        card.setObjectName("card")
        grid = QGridLayout(card)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(12)
        grid.setColumnStretch(0, 1)
        channels = (
            ("이메일", EMAIL, "메일 쓰기"),
            ("GitHub 공개 문의", ISSUES, "이슈 열기"),
            ("GitHub 프로필", PROFILE, "프로필 열기"),
        )
        for row, (name, address, action) in enumerate(channels):
            link = QVBoxLayout()
            link.setSpacing(3)
            label = QLabel(name)
            label.setObjectName("count")
            value = QLabel(address)
            value.setObjectName("muted")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            link.addWidget(label)
            link.addWidget(value)
            grid.addLayout(link, row, 0)
            copy = QPushButton()
            copy.setIcon(icon("copy"))
            copy.setAccessibleName(f"{name} 주소 복사")
            copy.setToolTip(copy.accessibleName())
            copy.clicked.connect(partial(self._copy, name, address))
            launch = QPushButton(action)
            launch.setIcon(icon("mail" if address == EMAIL else "external"))
            launch.setToolTip("기본 메일 앱에서 새 메일 작성" if address == EMAIL else f"브라우저에서 {name} 열기")
            launch.clicked.connect(partial(self._open, address))
            for column, button in enumerate((copy, launch), start=1):
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setAutoDefault(False)
                grid.addWidget(button, row, column)
        layout.addWidget(card)

        notice = QLabel("GitHub 이슈는 공개됩니다. 학생 정보나 원본 파일은 보내지 마세요.")
        notice.setWordWrap(True)
        notice.setObjectName("warning")
        layout.addWidget(notice)
        footer = QHBoxLayout()
        self.status = QLabel("문서나 검사 결과는 자동으로 전송되지 않습니다.")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        close = QPushButton("닫기")
        close.setDefault(True)
        close.setFocus()
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        layout.addLayout(footer)

    def _copy(self, name: str, address: str) -> None:
        QApplication.clipboard().setText(address)
        self.status.setText(f"{name} 주소를 복사했습니다.")

    def _open(self, address: str) -> None:
        target = f"mailto:{address}" if address == EMAIL else address
        if QDesktopServices.openUrl(QUrl(target)):
            self.status.setText("창이 열리지 않으면 주소를 복사해 사용하세요.")
        else:
            self.status.setText("기본 앱을 열 수 없습니다. 주소를 복사해 사용하세요.")
