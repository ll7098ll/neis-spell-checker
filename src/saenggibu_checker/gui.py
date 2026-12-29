"""100% offline PySide6 Desktop GUI with First-Run Rules Setup Wizard & streamlined 3-Stage workflow:
  - First-run Setup Wizard (`SetupRulesDialog`): pre-seeded official NEIS forbidden words, permitted English/units,
    negative behavior keywords (누가기록), and 5 rule toggles — customizable right on launch or anytime via header button.
  - Tab 1 (파일 넣기 · 분석): Drop 1..N .hwpx/.hwp files or folders -> silent background scan (clean, zero clutter).
  - Tab 2 (수정 내용 검토): Review typos & continuous spaces with crisp checkboxes + 5대 생기부 기재요령 점검 drawer.
  - Tab 3 (결과 파일 받기): Inspect per-file summary, open marked HWPX / Excel report, export all to folder or ZIP.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import threading
import zipfile
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from saenggibu_checker.hwp_engine import HancomSpellEngine
from saenggibu_checker.models import (
    CheckOptions,
    CheckResult,
    IssueAction,
    IssueKind,
    MarkMode,
    ScanResult,
    SpacingPolicy,
    SpellIssue,
)
from saenggibu_checker.pipeline import (
    apply_scan_result,
    cleanup_scan_temp,
    cleanup_stale_scan_temps,
    scan_document_pipeline,
)
from saenggibu_checker.security import detect_hancom_installation, terminate_pids
from saenggibu_checker.settings import (
    AppSettings,
    load_app_settings,
    save_app_settings,
)


def _collect_hwp_paths(raw_paths: list[Path]) -> list[Path]:
    found: list[Path] = []
    for p in raw_paths:
        if p.is_dir():
            for sub in sorted(p.rglob("*")):
                if sub.is_file() and sub.suffix.lower() in (".hwpx", ".hwp") and "_수정표시" not in sub.stem:
                    found.append(sub)
        elif p.is_file() and p.suffix.lower() in (".hwpx", ".hwp"):
            found.append(p)
    return found


def _format_file_size(path: Path) -> str:
    try:
        sz = path.stat().st_size
        if sz >= 1024 * 1024:
            return f"{sz / (1024 * 1024):.1f} MB"
        if sz >= 1024:
            return f"{sz / 1024:.0f} KB"
        return f"{sz} B"
    except Exception:
        return ""


def _parse_user_word_list(raw_text: str) -> list[str]:
    """Parse newline- or comma-separated user entries cleanly while ignoring # comments."""
    out: list[str] = []
    seen: set[str] = set()
    for line in raw_text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        for token in re.split(r"[,，]+", s):
            w = token.strip()
            if not w:
                continue
            key = w.lower() if w.isascii() else w
            if key not in seen:
                seen.add(key)
                out.append(w)
    return out


def _format_space_display(text: str) -> str:
    """Make space-only strings visibly distinct in GUI review tables."""
    if text == " ":
        return "␣ (공백 1칸)"
    if text and not text.strip():
        return f"{'␣' * len(text)} (연속 공백 {len(text)}칸)"
    return text


def _unique_dest_file(dst_dir: Path, filename: str) -> Path:
    cand = dst_dir / filename
    if not cand.exists():
        return cand
    p = Path(filename)
    idx = 2
    while True:
        cand = dst_dir / f"{p.stem}_{idx}{p.suffix}"
        if not cand.exists():
            return cand
        idx += 1


# ======================================================================
# Custom Modern Controls (Vector-drawn Anti-Aliased CheckBox, Pills, Cards)
# ======================================================================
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
            p.setBrush(QColor(59, 130, 246, 48))
            p.drawRoundedRect(box_rect.adjusted(-2.5, -2.5, 2.5, 2.5), 7.0, 7.0)

        if not enabled:
            bg = QColor("#e2e8f0") if checked else QColor("#f1f5f9")
            border = QColor("#cbd5e1")
            tick_col = QColor("#94a3b8")
        elif checked:
            bg = QColor("#1d4ed8") if self._hovered else QColor("#2563eb")
            border = bg
            tick_col = QColor("#ffffff")
        else:
            bg = QColor("#eff6ff") if self._hovered else QColor("#ffffff")
            border = QColor("#3b82f6") if self._hovered else QColor("#cbd5e1")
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
            text_color = QColor("#94a3b8") if not enabled else (QColor("#0f172a") if not self._hovered else QColor("#1e3a8a"))
            p.setPen(text_color)
            p.setFont(self.font())
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())

        p.end()


class TableCheckCell(QWidget):
    """Centered clickable table cell hosting a ModernCheckBox."""

    toggled_row = Signal(int, bool)

    def __init__(self, row: int, checked: bool, enabled: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.row = row
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.checkbox = ModernCheckBox("", self, box_size=19)
        self.checkbox.setEnabled(enabled)
        self.checkbox.setChecked(checked)
        self.checkbox.toggled.connect(self._emit_toggled)
        layout.addWidget(self.checkbox)

    def _emit_toggled(self, state: bool) -> None:
        self.toggled_row.emit(self.row, state)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.checkbox.isEnabled():
            self.checkbox.toggle()
            event.accept()
            return
        super().mousePressEvent(event)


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


def _make_pill_badge(text: str, bg: str, fg: str, border: str) -> QWidget:
    wrap = QWidget()
    wrap.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    lay = QHBoxLayout(wrap)
    lay.setContentsMargins(4, 2, 4, 2)
    lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    lbl.setStyleSheet(
        f"QLabel {{ background: {bg}; color: {fg}; border: 1px solid {border};"
        " border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: bold; }"
    )
    lay.addWidget(lbl)
    return wrap


def _make_kpi_chip(title: str, value: str, bg: str, fg: str, border: str) -> tuple[QFrame, QLabel]:
    chip = QFrame()
    chip.setStyleSheet(f"QFrame {{ background: {bg}; border: 1px solid {border}; border-radius: 9px; }}")
    lay = QHBoxLayout(chip)
    lay.setContentsMargins(11, 5, 11, 5)
    lay.setSpacing(6)
    t_lbl = QLabel(title)
    t_lbl.setStyleSheet(f"color: {fg}; font-size: 11.5px; font-weight: normal; border: none; background: transparent;")
    v_lbl = QLabel(value)
    v_lbl.setStyleSheet(f"color: {fg}; font-size: 13px; font-weight: bold; border: none; background: transparent;")
    lay.addWidget(t_lbl)
    lay.addWidget(v_lbl)
    return chip, v_lbl


# ======================================================================
# Initial Setup Wizard & Unified Rules/Dictionaries Dialog
# ======================================================================
class SetupRulesDialog(QDialog):
    """First-run onboarding & unified editor for official NEIS rules, forbidden words, allowed English, and 누가기록."""

    def __init__(
        self,
        settings: AppSettings,
        first_run: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._first_run = first_run
        self.result_settings: AppSettings | None = None

        self.setWindowTitle(
            "초기 설정 — 생기부 금지어 · 점검 규칙 세팅" if first_run else "생기부 점검 규칙 · 금칙어 설정"
        )
        self.resize(820, 650)
        self.setMinimumSize(720, 560)
        self.setStyleSheet(
            """
            QDialog { background: #f3f5f9; }
            QWidget { color: #0f172a; font-family: "맑은 고딕", "Malgun Gothic", sans-serif; }
            QTabWidget::pane {
                border: 1px solid #e2e8f0; border-radius: 12px; background: #ffffff; padding: 12px; top: -1px;
            }
            QTabBar::tab {
                background: #e9eef6; color: #475569; padding: 8px 15px; margin-right: 5px;
                margin-bottom: 5px; border-radius: 8px; font-weight: bold; font-size: 12.5px;
            }
            QTabBar::tab:hover { background: #dbeafe; color: #1e3a8a; }
            QTabBar::tab:selected { background: #2563eb; color: #ffffff; }
            QPlainTextEdit {
                background: #ffffff; border: 1.5px solid #cbd5e1; border-radius: 8px;
                padding: 8px; font-size: 12px; color: #0f172a;
            }
            QPlainTextEdit:focus { border-color: #2563eb; }
            QPushButton {
                background: #ffffff; border: 1.5px solid #cbd5e1; border-radius: 8px;
                padding: 8px 16px; font-size: 12.5px; font-weight: 600; color: #334155;
            }
            QPushButton:hover { background: #f1f5f9; border-color: #94a3b8; }
            QPushButton#primaryBtn {
                background: #2563eb; color: #ffffff; border: none; font-weight: bold; padding: 9px 20px;
            }
            QPushButton#primaryBtn:hover { background: #1d4ed8; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header intro banner
        banner = QFrame()
        banner.setStyleSheet("QFrame { background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 10px; }")
        b_lay = QVBoxLayout(banner)
        b_lay.setContentsMargins(14, 10, 14, 10)
        b_lay.setSpacing(3)
        b_title = QLabel(
            "처음 오셨네요! 학교 기준에 맞게 금칙어와 기재요령 규칙을 먼저 확인해 보세요."
            if first_run
            else "학교생활기록부 기재요령 점검 규칙과 금칙어·허용 사전을 관리합니다."
        )
        b_title.setStyleSheet("color: #1e3a8a; font-size: 13.5px; font-weight: bold; background: transparent; border: none;")
        b_desc = QLabel(
            "교육부 생기부 기재요령(명사형 어미, 영문 제한, 특수문자 지양, 부정적 행동특성 누가기록, 대학·기관·상호·수상 금지)을 기본값으로 미리 세팅해 두었습니다. 쉼표(,) 또는 줄바꿈으로 자유롭게 추가·삭제할 수 있습니다."
        )
        b_desc.setWordWrap(True)
        b_desc.setStyleSheet("color: #334155; font-size: 12px; background: transparent; border: none;")
        b_lay.addWidget(b_title)
        b_lay.addWidget(b_desc)
        root.addWidget(banner)

        self.tabs = QTabWidget()
        self.forbidden_editors: dict[str, QPlainTextEdit] = {}
        self.tabs.addTab(self._build_forbidden_tab(), "1. 기재 금지어")
        self.tabs.addTab(self._build_allowed_tab(), "2. 허용 영문 · 화이트리스트")
        self.tabs.addTab(self._build_behavior_tab(), "3. 행동특성 누가기록")
        self.tabs.addTab(self._build_rules_toggle_tab(), "4. 점검 항목 ON/OFF")
        root.addWidget(self.tabs, 1)

        # Bottom action row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_reset = QPushButton("기본값으로 복원")
        btn_reset.clicked.connect(self._reset_to_defaults)
        btn_row.addWidget(btn_reset)
        btn_row.addStretch()

        if first_run:
            btn_skip = QPushButton("기본값으로 바로 시작")
            btn_skip.clicked.connect(self._accept_with_defaults)
            btn_save = QPushButton("설정 저장하고 시작")
            btn_save.setObjectName("primaryBtn")
            btn_save.clicked.connect(self._on_save)
            btn_row.addWidget(btn_skip)
            btn_row.addWidget(btn_save)
        else:
            btn_cancel = QPushButton("취소")
            btn_cancel.clicked.connect(self.reject)
            btn_save = QPushButton("설정 저장")
            btn_save.setObjectName("primaryBtn")
            btn_save.clicked.connect(self._on_save)
            btn_row.addWidget(btn_cancel)
            btn_row.addWidget(btn_save)
        root.addLayout(btn_row)

        self._load_into_fields(settings)

    def _build_forbidden_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(8)
        note = QLabel(
            "• 생기부 모든 항목에 대학명, 기관명, 상호명(유튜브·줌·엔트리 등), 수상실적, 교내외 인증시험, 강사명 등의 기재를 금지합니다.\n"
            "• 자동 예외: 교육부·시도교육청·교육지원청 및 소속기관 / 봉사활동 실적 열의 '장소 또는 주관기관명' / 일상 복합어(의사소통, 건강검사, 교수-학습 등)."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #475569; font-size: 11.5px;")
        lay.addWidget(note)

        grid = QGridLayout()
        grid.setSpacing(10)
        cat_specs = [
            ("대학명", "대학명 (예: 서울대, KAIST, 의대 등)", 0, 0),
            ("국제기구·기관·장소명", "국제기구·기관·장소명 (예: 유네스코, OECD, UN, 백남준 아트센터 등)", 0, 1),
            ("상호·플랫폼·SW명", "상호·플랫폼·SW명 (예: 유튜브, 줌, 엔트리, 커리어넷, 스크래치 등)", 1, 0),
            ("수상·인증시험·사교육·강사·부모직업", "수상실적·인증시험·사교육·강사·부모직업", 1, 1),
        ]
        for key, label, r, c in cat_specs:
            box = QWidget()
            bl = QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(4)
            lbl = QLabel(label)
            lbl.setStyleSheet("color: #1e293b; font-weight: bold; font-size: 12px;")
            ed = QPlainTextEdit()
            ed.setPlaceholderText("쉼표(,) 또는 줄바꿈으로 단어를 입력하세요.")
            self.forbidden_editors[key] = ed
            bl.addWidget(lbl)
            bl.addWidget(ed, 1)
            grid.addWidget(box, r, c)
        lay.addLayout(grid, 1)
        return w

    def _build_allowed_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(8)
        note = QLabel(
            "• 생기부는 한글 입력이 원칙이며, 일반화된 명사(CEO, PD, UCC, IT, POP, CF, TV, PAPS, SNS, PPT 등), 단위(cm, kg 등), 외국인 성명·도로명 주소·도서/저자명만 예외적으로 영문 입력이 가능합니다."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #475569; font-size: 11.5px;")
        lay.addWidget(note)

        l1 = QLabel("허용 일반화 영문 명사 (학교 기준에 맞게 추가/삭제)")
        l1.setStyleSheet("font-weight: bold; font-size: 12px;")
        self.ed_allowed_eng = QPlainTextEdit()
        self.ed_allowed_eng.setFixedHeight(78)

        l2 = QLabel("허용 측정 단위 (숫자 결합 예: 150cm, 50kg, 100m, 2L 자동 허용)")
        l2.setStyleSheet("font-weight: bold; font-size: 12px;")
        self.ed_allowed_units = QPlainTextEdit()
        self.ed_allowed_units.setFixedHeight(68)

        l3 = QLabel("맞춤법 화이트리스트 (학생 성명은 표에서 자동 제외 · 학교 특색 교육 용어만 입력)")
        l3.setStyleSheet("font-weight: bold; font-size: 12px;")
        self.ed_whitelist = QPlainTextEdit()

        lay.addWidget(l1)
        lay.addWidget(self.ed_allowed_eng)
        lay.addWidget(l2)
        lay.addWidget(self.ed_allowed_units)
        lay.addWidget(l3)
        lay.addWidget(self.ed_whitelist, 1)
        return w

    def _build_behavior_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(8)
        note = QLabel(
            "• [행동특성 및 종합의견] 열에 학생의 부정적인 행동특성을 입력하는 경우 누가기록이 필수입니다.\n"
            "• 아래 키워드가 [행동특성 및 종합의견] 셀에서 감지되면 검토 화면과 엑셀 리포트에 '누가기록 확인' 안내를 표시합니다."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #9a3412; font-size: 12px; background: #fff7ed; border: 1px solid #fed7aa; border-radius: 8px; padding: 10px;")
        lay.addWidget(note)

        lbl = QLabel("부정적 행동특성 감지 키워드 (쉼표 또는 줄바꿈 구분)")
        lbl.setStyleSheet("font-weight: bold; font-size: 12px;")
        self.ed_neg_behavior = QPlainTextEdit()
        lay.addWidget(lbl)
        lay.addWidget(self.ed_neg_behavior, 1)
        return w

    def _build_rules_toggle_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(12)

        def _add_rule_card(title: str, desc: str) -> ModernCheckBox:
            card = QFrame()
            card.setStyleSheet("QFrame { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; }")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 10, 14, 10)
            cl.setSpacing(3)
            chk = ModernCheckBox(title)
            chk.setFont(QFont("맑은 고딕", 10, QFont.Weight.Bold))
            dl = QLabel(desc)
            dl.setWordWrap(True)
            dl.setStyleSheet("color: #475569; font-size: 11.5px; padding-left: 28px; border: none; background: transparent;")
            cl.addWidget(chk)
            cl.addWidget(dl)
            lay.addWidget(card)
            return chk

        self.chk_rule_nominal = _add_rule_card(
            "명사형 어미 종결 검사",
            "서술형 문장이 명사형 어미(~함., ~임., ~앎., ~만듦. 등) 대신 서술형(~다., ~요., ~습니다.)으로 끝난 경우를 포착합니다.",
        )
        self.chk_rule_english = _add_rule_card(
            "한글 입력 원칙 · 영문 표기 제한 검사",
            "허용 영문 명사(CEO, PD, PPT 등)·단위(cm, kg 등) 외의 영문 단어가 나오면 예외 해당 여부를 확인하도록 안내합니다.",
        )
        self.chk_rule_symbols = _add_rule_card(
            "특수문자 · 수학/도형 기호 지양 검사",
            "수학 기호(+×÷=)와 도형·장식 기호(○△□★※ 등)를 포착해 한글 표현(소수의 나눗셈, 동그라미·세모·네모)으로 바꾸도록 안내합니다.",
        )
        self.chk_rule_behavior = _add_rule_card(
            "[행동특성 및 종합의견] 부정적 행동특성 누가기록 필수 알림",
            "행동특성 및 종합의견 열에서 부정적 행동특성 표현이 감지되면 누가기록 작성 여부를 확인하도록 강조 표시합니다.",
        )
        self.chk_rule_forbidden = _add_rule_card(
            "생기부 전 항목 기재 금지어 검사",
            "대학명·기관명·상호명·수상실적·인증시험·강사명 등을 포착합니다. (교육부·교육청 소속기관 및 봉사활동 실적 장소 자동 예외)",
        )
        lay.addStretch()
        return w

    def _load_into_fields(self, settings: AppSettings) -> None:
        for key, ed in self.forbidden_editors.items():
            words = settings.forbidden_categories.get(key, [])
            ed.setPlainText(", ".join(words))
        self.ed_allowed_eng.setPlainText(", ".join(settings.allowed_english_nouns))
        self.ed_allowed_units.setPlainText(", ".join(settings.allowed_units))
        self.ed_whitelist.setPlainText(", ".join(settings.whitelist_words))
        self.ed_neg_behavior.setPlainText(", ".join(settings.negative_behavior_words))

        self.chk_rule_nominal.setChecked(settings.check_nominal_ending)
        self.chk_rule_english.setChecked(settings.check_english_limit)
        self.chk_rule_symbols.setChecked(settings.check_special_chars)
        self.chk_rule_behavior.setChecked(settings.check_negative_behavior)
        self.chk_rule_forbidden.setChecked(settings.check_forbidden_words)

    def _collect_settings(self) -> AppSettings:
        cats = {key: _parse_user_word_list(ed.toPlainText()) for key, ed in self.forbidden_editors.items()}
        return AppSettings(
            setup_completed=True,
            forbidden_categories=cats,
            allowed_english_nouns=_parse_user_word_list(self.ed_allowed_eng.toPlainText()),
            allowed_units=_parse_user_word_list(self.ed_allowed_units.toPlainText()),
            whitelist_words=_parse_user_word_list(self.ed_whitelist.toPlainText()),
            negative_behavior_words=_parse_user_word_list(self.ed_neg_behavior.toPlainText()),
            check_nominal_ending=self.chk_rule_nominal.isChecked(),
            check_english_limit=self.chk_rule_english.isChecked(),
            check_special_chars=self.chk_rule_symbols.isChecked(),
            check_negative_behavior=self.chk_rule_behavior.isChecked(),
            check_forbidden_words=self.chk_rule_forbidden.isChecked(),
        )

    def _reset_to_defaults(self) -> None:
        self._load_into_fields(AppSettings.defaults(setup_completed=True))

    def _accept_with_defaults(self) -> None:
        self.result_settings = AppSettings.defaults(setup_completed=True)
        save_app_settings(self.result_settings)
        self.accept()

    def _on_save(self) -> None:
        self.result_settings = self._collect_settings()
        save_app_settings(self.result_settings)
        self.accept()


# ======================================================================
# Drag-and-Drop Widgets
# ======================================================================
class DropZoneCard(QFrame):
    """Clean modern dashed drop-zone card supporting multi-file & folder drag-and-drop."""

    files_dropped = Signal(list)
    clicked = Signal()

    _IDLE_STYLE = (
        "QFrame#dropZone { background: #f8fbff; border: 2px dashed #93c5fd; border-radius: 14px; }"
        "QFrame#dropZone:hover { background: #eff6ff; border-color: #2563eb; }"
    )
    _HOVER_STYLE = (
        "QFrame#dropZone { background: #dbeafe; border: 2px solid #2563eb; border-radius: 14px; }"
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(88)
        self.setMaximumHeight(98)
        self.setStyleSheet(self._IDLE_STYLE)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(5)

        main_lbl = QLabel("한글 파일(.hwpx / .hwp) 또는 폴더를 여기에 끌어다 놓으세요")
        main_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_lbl.setStyleSheet("color: #1e3a8a; font-size: 14.5px; font-weight: bold; background: transparent; border: none;")
        sub_lbl = QLabel("클릭해서 여러 파일 동시 선택 가능 · 한글 창을 띄우지 않고 백그라운드에서 안전하게 분석합니다")
        sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_lbl.setStyleSheet("color: #64748b; font-size: 12px; background: transparent; border: none;")
        layout.addWidget(main_lbl)
        layout.addWidget(sub_lbl)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            self.setStyleSheet(self._HOVER_STYLE)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self.setStyleSheet(self._IDLE_STYLE)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self.setStyleSheet(self._IDLE_STYLE)
        raw = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.toLocalFile()]
        found = _collect_hwp_paths(raw)
        if found:
            self.files_dropped.emit(found)
        event.acceptProposedAction()


class DropFileListWidget(QListWidget):
    files_dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setAlternatingRowColors(False)
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.setMinimumHeight(110)
        self.setSpacing(2)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        raw = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.toLocalFile()]
        found = _collect_hwp_paths(raw)
        if found:
            self.files_dropped.emit(found)
        event.acceptProposedAction()


# ======================================================================
# Background Workers (Defensive Exception Isolation + Full PID Cleanup)
# ======================================================================
class ScanWorkerThread(QThread):
    """Stage 1 Worker: Silently scans 1..N files with full exception recovery & child PID tracking."""

    progress_changed = Signal(int, str)
    all_scanned = Signal(list, list)

    def __init__(self, files: list[Path], options: CheckOptions) -> None:
        super().__init__()
        self.files = files
        self.options = options
        self.cancel_event = threading.Event()
        self._active_engine: HancomSpellEngine | None = None

    def request_cancel(self) -> None:
        self.cancel_event.set()

    def force_cleanup_hwp(self) -> None:
        self.cancel_event.set()
        eng = self._active_engine
        if eng is not None:
            pids = eng.all_tracked_pids()
            if pids:
                terminate_pids(pids)

    def run(self) -> None:
        scans: list[ScanResult] = []
        failures: list[tuple[str, str]] = []
        total = len(self.files)

        try:
            with HancomSpellEngine(stealth=self.options.stealth_background) as shared_engine:
                self._active_engine = shared_engine
                try:
                    for idx, fpath in enumerate(self.files, start=1):
                        if self.cancel_event.is_set():
                            break

                        def on_prog(pct: int, msg: str, _idx: int = idx, _name: str = fpath.name) -> None:
                            overall = int(((_idx - 1) * 100 + pct) / max(1, total))
                            self.progress_changed.emit(overall, f"[{_idx}/{total}] {_name} — {msg}")

                        try:
                            sr = scan_document_pipeline(
                                source_path=fpath,
                                options=self.options,
                                progress_cb=on_prog,
                                cancel_event=self.cancel_event,
                                engine=shared_engine,
                            )
                            scans.append(sr)
                        except Exception as exc:
                            failures.append((fpath.name, f"{type(exc).__name__}: {exc}"))
                finally:
                    self._active_engine = None
        except Exception as exc:
            failures.append(("한컴오피스 엔진 시작 오류", f"{type(exc).__name__}: {exc}"))
        finally:
            self.all_scanned.emit(scans, failures)


class ApplyWorkerThread(QThread):
    """Stage 2 Worker: Applies ONLY checked issues in headless COM with full exception recovery."""

    progress_changed = Signal(int, str)
    file_done = Signal(int, object)
    file_failed = Signal(int, str, str)
    all_applied = Signal(list, int, str)

    def __init__(self, scans: list[ScanResult], options: CheckOptions) -> None:
        super().__init__()
        self.scans = scans
        self.options = options
        self._active_engine: HancomSpellEngine | None = None

    def force_cleanup_hwp(self) -> None:
        eng = self._active_engine
        if eng is not None:
            pids = eng.all_tracked_pids()
            if pids:
                terminate_pids(pids)

    def run(self) -> None:
        results: list[CheckResult] = []
        fail_count = 0
        fatal_error = ""
        total = len(self.scans)

        try:
            with HancomSpellEngine(stealth=self.options.stealth_background) as shared_engine:
                self._active_engine = shared_engine
                try:
                    for row_idx, scan in enumerate(self.scans):
                        num = row_idx + 1

                        def on_prog(pct: int, msg: str, _num: int = num, _name: str = scan.source_path.name) -> None:
                            overall = int(((_num - 1) * 100 + pct) / max(1, total))
                            self.progress_changed.emit(overall, f"[{_num}/{total}] {_name} — {msg}")

                        try:
                            res = apply_scan_result(
                                scan, options=self.options, progress_cb=on_prog, engine=shared_engine
                            )
                            results.append(res)
                            self.file_done.emit(row_idx, res)
                        except Exception as exc:
                            fail_count += 1
                            self.file_failed.emit(row_idx, scan.source_path.name, f"{type(exc).__name__}: {exc}")
                finally:
                    self._active_engine = None
        except Exception as exc:
            fatal_error = f"한컴오피스 엔진 시작 오류: {type(exc).__name__}: {exc}"
            fail_count = max(fail_count, total - len(results))
        finally:
            self.all_applied.emit(results, fail_count, fatal_error)


# ======================================================================
# Main Application Window
# ======================================================================
class MainWindow(QMainWindow):
    def __init__(
        self,
        initial_files: list[Path] | None = None,
        skip_initial_setup: bool = False,
    ) -> None:
        super().__init__()
        self.setWindowTitle("학교생활기록부 오탈자 · 기재요령 점검기")
        self.resize(1120, 820)
        self.setMinimumSize(940, 680)

        # Clean up any leftover temp copies from prior crashed sessions (student PII protection)
        cleanup_stale_scan_temps()

        self._settings: AppSettings = load_app_settings()
        self._skip_initial_setup = skip_initial_setup
        self._files: list[Path] = []
        self._scans: list[ScanResult] = []
        self._review_rows: list[tuple[ScanResult, SpellIssue]] = []
        self._all_local_rules: list[tuple[str, object]] = []
        self._row_results: dict[int, CheckResult] = {}
        self._last_results: list[CheckResult] = []
        self._scan_worker: ScanWorkerThread | None = None
        self._apply_worker: ApplyWorkerThread | None = None
        self._populating_table = False

        self._build_ui()
        self._refresh_rules_summary()
        self._check_environment()
        if initial_files:
            self._add_files(_collect_hwp_paths(initial_files))

        # Show first-run initial setup wizard once the window appears
        if (
            not self._settings.setup_completed
            and not self._skip_initial_setup
            and os.environ.get("QT_QPA_PLATFORM") != "offscreen"
        ):
            QTimer.singleShot(120, self._open_initial_setup_wizard)

    def closeEvent(self, event: QCloseEvent) -> None:
        for w in (self._scan_worker, self._apply_worker):
            if w is not None and w.isRunning():
                w.force_cleanup_hwp()
                w.wait(2500)
        self._cleanup_all_scans()
        super().closeEvent(event)

    def _cleanup_all_scans(self) -> None:
        for sr in self._scans:
            cleanup_scan_temp(sr)
        self._scans.clear()

    def _set_busy(self, busy: bool, active_tab: int) -> None:
        """Lock interactive tabs and controls while Stage 1 or Stage 2 worker is running."""
        for idx in range(self.tabs.count()):
            self.tabs.setTabEnabled(idx, True if not busy else (idx == active_tab))
        self.btn_settings.setEnabled(not busy)

    def _build_ui(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background: #f3f5f9; }
            QWidget { color: #0f172a; font-family: "맑은 고딕", "Malgun Gothic", "Segoe UI", sans-serif; }

            QTabWidget::pane {
                border: 1px solid #e2e8f0;
                border-radius: 14px;
                background: #ffffff;
                padding: 14px;
                top: -1px;
            }
            QTabBar::tab {
                background: #e9eef6;
                color: #475569;
                padding: 10px 20px;
                margin-right: 6px;
                margin-bottom: 6px;
                border-radius: 10px;
                font-weight: bold;
                font-size: 13px;
            }
            QTabBar::tab:hover { background: #dbeafe; color: #1e3a8a; }
            QTabBar::tab:selected { background: #2563eb; color: #ffffff; }
            QTabBar::tab:disabled { color: #94a3b8; background: #f1f5f9; }

            QFrame#card {
                background: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: 12px;
            }

            QComboBox, QLineEdit {
                background: #ffffff;
                border: 1.5px solid #cbd5e1;
                border-radius: 8px;
                padding: 6px 11px;
                font-size: 12.5px;
                color: #0f172a;
                min-height: 20px;
            }
            QComboBox { padding-right: 30px; }
            QComboBox:hover, QLineEdit:hover { border-color: #93c5fd; }
            QComboBox:focus, QLineEdit:focus { border-color: #2563eb; background: #ffffff; }
            QComboBox::drop-down {
                border: none;
                width: 28px;
                subcontrol-origin: padding;
                subcontrol-position: top right;
            }
            QComboBox::down-arrow { image: none; width: 0px; height: 0px; }
            QComboBox QAbstractItemView {
                background: #ffffff;
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                selection-background-color: #eff6ff;
                selection-color: #1e3a8a;
                padding: 4px;
                outline: none;
            }

            QListWidget {
                background: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: 10px;
                padding: 4px;
                font-size: 12.5px;
                outline: none;
            }
            QListWidget::item { padding: 7px 10px; border-radius: 7px; color: #1e293b; }
            QListWidget::item:hover { background: #f1f5f9; }
            QListWidget::item:selected { background: #eff6ff; color: #1e3a8a; font-weight: bold; }

            QPushButton {
                background: #ffffff;
                border: 1.5px solid #d5dde8;
                border-radius: 8px;
                padding: 7px 14px;
                font-size: 12.5px;
                font-weight: 600;
                color: #334155;
            }
            QPushButton:hover { background: #f1f5f9; border-color: #94a3b8; color: #0f172a; }
            QPushButton:pressed { background: #e2e8f0; }
            QPushButton:disabled { color: #94a3b8; background: #f8fafc; border-color: #e2e8f0; }

            QPushButton#primaryBtn {
                background: #2563eb; color: #ffffff; border: none; border-radius: 10px;
                font-weight: bold; padding: 12px 22px; font-size: 14px;
            }
            QPushButton#primaryBtn:hover { background: #1d4ed8; }
            QPushButton#primaryBtn:disabled { background: #94a3b8; color: #f8fafc; }

            QPushButton#applyBtn {
                background: #059669; color: #ffffff; border: none; border-radius: 10px;
                font-weight: bold; padding: 12px 22px; font-size: 14px;
            }
            QPushButton#applyBtn:hover { background: #047857; }
            QPushButton#applyBtn:disabled { background: #94a3b8; color: #f8fafc; }

            QPushButton#zipBtn {
                background: #0f766e; color: #ffffff; border: none; border-radius: 9px;
                font-weight: bold; padding: 9px 16px; font-size: 12.5px;
            }
            QPushButton#zipBtn:hover { background: #0d9488; }
            QPushButton#zipBtn:disabled { background: #cbd5e1; color: #64748b; }

            QPushButton#stopBtn {
                background: #ef4444; color: #ffffff; border: none; border-radius: 10px;
                font-weight: bold; padding: 12px 16px; font-size: 13.5px;
            }
            QPushButton#stopBtn:hover { background: #dc2626; }
            QPushButton#stopBtn:disabled { background: #e2e8f0; color: #94a3b8; }

            QPushButton#subtleBtn {
                background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 7px;
                padding: 6px 12px; font-size: 12px; color: #475569;
            }
            QPushButton#subtleBtn:hover { background: #eff6ff; border-color: #93c5fd; color: #1e3a8a; }

            QPushButton#settingsBtn {
                background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 10px;
                padding: 6px 13px; font-size: 12px; font-weight: bold; color: #1e40af;
            }
            QPushButton#settingsBtn:hover { background: #dbeafe; border-color: #60a5fa; }

            QTableWidget {
                border: 1px solid #e2e8f0; border-radius: 10px; background: #ffffff;
                font-size: 12.5px; outline: none; selection-background-color: #eff6ff; selection-color: #0f172a;
            }
            QTableWidget::item { padding: 6px 8px; border-bottom: 1px solid #f1f5f9; }
            QTableWidget::item:selected { background: #eff6ff; color: #0f172a; }
            QHeaderView::section {
                background: #f8fafc; color: #475569; font-weight: bold; font-size: 12px;
                padding: 9px 8px; border: none; border-bottom: 1.5px solid #e2e8f0;
            }

            QProgressBar {
                border: none; border-radius: 5px; height: 9px; background: #e2e8f0;
                text-align: center; color: transparent;
            }
            QProgressBar::chunk {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2563eb, stop:1 #3b82f6);
                border-radius: 5px;
            }

            QScrollBar:vertical { background: transparent; width: 9px; margin: 2px 0; }
            QScrollBar::handle:vertical { background: #cbd5e1; border-radius: 4px; min-height: 28px; }
            QScrollBar::handle:vertical:hover { background: #94a3b8; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar:horizontal { background: transparent; height: 9px; margin: 0 2px; }
            QScrollBar::handle:horizontal { background: #cbd5e1; border-radius: 4px; min-width: 28px; }
            QScrollBar::handle:horizontal:hover { background: #94a3b8; }
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

            QSplitter::handle { background: #e2e8f0; height: 4px; border-radius: 2px; margin: 3px 0; }
            QSplitter::handle:hover { background: #93c5fd; }
            """
        )

        root = QWidget()
        self.setCentralWidget(root)
        main_layout = QVBoxLayout(root)
        main_layout.setContentsMargins(18, 14, 18, 14)
        main_layout.setSpacing(12)

        # Clean Top Header Card
        header = QFrame()
        header.setStyleSheet("QFrame { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 14px; }")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(18, 12, 18, 12)
        h_layout.setSpacing(10)

        left_box = QVBoxLayout()
        left_box.setSpacing(2)
        title_lbl = QLabel("학교생활기록부 오탈자 · 기재요령 점검기")
        title_lbl.setStyleSheet("color: #0f172a; font-size: 17px; font-weight: bold; border: none; background: transparent;")
        sub_lbl = QLabel("100% 오프라인 · AI/외부 API 없음 · 한글 백그라운드 분석 · 생기부 5대 기재요령 점검")
        sub_lbl.setStyleSheet("color: #64748b; font-size: 12px; border: none; background: transparent;")
        left_box.addWidget(title_lbl)
        left_box.addWidget(sub_lbl)
        h_layout.addLayout(left_box, 1)

        self.btn_settings = QPushButton("⚙ 규칙·금칙어 설정")
        self.btn_settings.setObjectName("settingsBtn")
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(self._open_settings_dialog)
        h_layout.addWidget(self.btn_settings, 0, Qt.AlignmentFlag.AlignVCenter)

        self.env_lbl = QLabel("환경 진단 중...")
        self.env_lbl.setStyleSheet(
            "QLabel { background: #fef3c7; color: #92400e; border: 1px solid #fde68a;"
            " border-radius: 12px; padding: 5px 12px; font-size: 11.5px; font-weight: bold; }"
        )
        h_layout.addWidget(self.env_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        main_layout.addWidget(header)

        # 3-Stage Tab Widget
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_tab1_input(), "1. 파일 넣기 · 분석")
        self.tabs.addTab(self._build_tab2_review(), "2. 수정 내용 검토")
        self.tabs.addTab(self._build_tab3_results(), "3. 결과 파일 받기")
        main_layout.addWidget(self.tabs, 1)

        # Slim Bottom Status & Progress Strip
        footer = QFrame()
        footer.setStyleSheet("QFrame { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; }")
        f_layout = QVBoxLayout(footer)
        f_layout.setContentsMargins(14, 8, 14, 9)
        f_layout.setSpacing(6)

        status_row = QHBoxLayout()
        self.status_lbl = QLabel("대기 중 — 1단계에서 한글 파일(.hwpx / .hwp)을 넣고 [백그라운드 분석 시작]을 눌러주세요.")
        self.status_lbl.setStyleSheet("color: #334155; font-size: 12px; border: none; background: transparent;")
        self.pct_lbl = QLabel("0%")
        self.pct_lbl.setStyleSheet("color: #2563eb; font-size: 12px; font-weight: bold; border: none; background: transparent;")
        status_row.addWidget(self.status_lbl, 1)
        status_row.addWidget(self.pct_lbl)
        f_layout.addLayout(status_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        f_layout.addWidget(self.progress_bar)
        main_layout.addWidget(footer)

    # ------------------------------------------------------------------
    # TAB 1: Streamlined File Input + Essential Options Only
    # ------------------------------------------------------------------
    def _build_tab1_input(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(12)

        self.drop_zone = DropZoneCard()
        self.drop_zone.clicked.connect(self._browse_files)
        self.drop_zone.files_dropped.connect(self._add_files)
        layout.addWidget(self.drop_zone)

        # File Queue Header + List
        q_row = QHBoxLayout()
        self.file_count_lbl = QLabel("대기 파일 0개")
        self.file_count_lbl.setStyleSheet("color: #1e3a8a; font-weight: bold; font-size: 13px;")
        btn_add_file = QPushButton("파일 추가...")
        btn_add_file.setObjectName("subtleBtn")
        btn_add_file.clicked.connect(self._browse_files)
        btn_add_dir = QPushButton("폴더 추가...")
        btn_add_dir.setObjectName("subtleBtn")
        btn_add_dir.clicked.connect(self._browse_folder)
        btn_rm = QPushButton("선택 삭제")
        btn_rm.setObjectName("subtleBtn")
        btn_rm.clicked.connect(self._remove_selected)
        btn_clear = QPushButton("전체 비우기")
        btn_clear.setObjectName("subtleBtn")
        btn_clear.clicked.connect(self._clear_files)

        q_row.addWidget(self.file_count_lbl)
        q_row.addStretch()
        q_row.addWidget(btn_add_file)
        q_row.addWidget(btn_add_dir)
        q_row.addWidget(btn_rm)
        q_row.addWidget(btn_clear)
        layout.addLayout(q_row)

        self.file_list = DropFileListWidget()
        self.file_list.files_dropped.connect(self._add_files)
        layout.addWidget(self.file_list, 1)

        # Clean Essential Settings Card
        opt_card = QFrame()
        opt_card.setObjectName("card")
        opt_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        o_layout = QVBoxLayout(opt_card)
        o_layout.setContentsMargins(16, 12, 16, 12)
        o_layout.setSpacing(10)

        hdr_row = QHBoxLayout()
        sec_hdr = QLabel("점검 방식 및 저장 설정")
        sec_hdr.setStyleSheet("color: #1e293b; font-size: 13px; font-weight: bold; background: transparent; border: none;")
        self.rules_summary_lbl = QLabel("")
        self.rules_summary_lbl.setStyleSheet("color: #2563eb; font-size: 11.5px; font-weight: 600; background: transparent; border: none;")
        hdr_row.addWidget(sec_hdr)
        hdr_row.addStretch()
        hdr_row.addWidget(self.rules_summary_lbl)
        o_layout.addLayout(hdr_row)

        form_grid = QGridLayout()
        form_grid.setHorizontalSpacing(12)
        form_grid.setVerticalSpacing(10)
        form_grid.setColumnStretch(1, 1)

        lbl_sp = QLabel("띄어쓰기 기준")
        lbl_sp.setStyleSheet("color: #475569; font-size: 12.5px; font-weight: 600; background: transparent;")
        self.spacing_combo = ModernComboBox()
        self.spacing_combo.setFixedHeight(35)
        self.spacing_combo.addItem(
            "생기부 유연 맞춤 — 심각한 오탈자 + 연속 공백·조사 분리만 (문체·붙여쓰기 유하게) [권장]",
            SpacingPolicy.SCHOOL_RELAXED.value,
        )
        self.spacing_combo.addItem(
            "한글 표준 — 모든 띄어쓰기·문체·표기 권고까지 포함",
            SpacingPolicy.STANDARD.value,
        )
        form_grid.addWidget(lbl_sp, 0, 0)
        form_grid.addWidget(self.spacing_combo, 0, 1)

        lbl_mode = QLabel("한글 표시 방식")
        lbl_mode.setStyleSheet("color: #475569; font-size: 12.5px; font-weight: 600; background: transparent;")
        self.mode_combo = ModernComboBox()
        self.mode_combo.setFixedHeight(35)
        self.mode_combo.addItem("수정표시(변경 내용 추적) + 대치어 없음 형광펜·메모 [권장]", MarkMode.HYBRID.value)
        self.mode_combo.addItem("원문 보존 · 형광펜 + 추천어/사유 메모만 표시", MarkMode.HIGHLIGHT_MEMO.value)
        self.mode_combo.currentIndexChanged.connect(self._update_selected_summary)
        form_grid.addWidget(lbl_mode, 1, 0)
        form_grid.addWidget(self.mode_combo, 1, 1)

        lbl_out = QLabel("결과 저장 폴더")
        lbl_out.setStyleSheet("color: #475569; font-size: 12.5px; font-weight: 600; background: transparent;")
        out_inner = QHBoxLayout()
        out_inner.setContentsMargins(0, 0, 0, 0)
        out_inner.setSpacing(8)
        self.out_dir_edit = QLineEdit()
        self.out_dir_edit.setFixedHeight(35)
        self.out_dir_edit.setPlaceholderText("비워두면 원본 파일 폴더에 '*_수정표시.hwpx' 저장 (3단계에서 폴더/ZIP 받기 가능)")
        btn_out_dir = QPushButton("폴더 지정")
        btn_out_dir.setObjectName("subtleBtn")
        btn_out_dir.setFixedHeight(35)
        btn_out_dir.clicked.connect(self._browse_out_dir)
        self.chk_xlsx = ModernCheckBox("엑셀(.xlsx) 리포트 저장")
        self.chk_xlsx.setChecked(True)
        out_inner.addWidget(self.out_dir_edit, 1)
        out_inner.addWidget(btn_out_dir)
        out_inner.addWidget(self.chk_xlsx)
        form_grid.addWidget(lbl_out, 2, 0)
        form_grid.addLayout(out_inner, 2, 1)
        o_layout.addLayout(form_grid)

        layout.addWidget(opt_card)

        # Primary Scan Action Row
        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.btn_scan = QPushButton("1단계: 백그라운드 오탈자 · 기재요령 분석 시작")
        self.btn_scan.setObjectName("primaryBtn")
        self.btn_scan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_scan.clicked.connect(self._start_scan)
        self.btn_stop = QPushButton("중단")
        self.btn_stop.setObjectName("stopBtn")
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_scan)
        act_row.addWidget(self.btn_scan, 5)
        act_row.addWidget(self.btn_stop, 1)
        layout.addLayout(act_row)
        return page

    # ------------------------------------------------------------------
    # TAB 2: Interactive Review + Upgraded 5대 생기부 기재요령 Panel
    # ------------------------------------------------------------------
    def _build_tab2_review(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(10)

        # Optional partial-cancel banner (hidden unless scan was cancelled mid-way)
        self.partial_banner = QLabel(
            "⚠ 분석이 중간에 중단되어 일부 파일·문단만 표시됩니다. 전체 점검이 필요하면 1단계에서 다시 분석해 주세요."
        )
        self.partial_banner.setStyleSheet(
            "QLabel { background: #fffbeb; color: #92400e; border: 1px solid #fcd34d;"
            " border-radius: 8px; padding: 7px 12px; font-size: 12px; font-weight: bold; }"
        )
        self.partial_banner.setVisible(False)
        layout.addWidget(self.partial_banner)

        # Top KPI Summary Strip
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        c_sel, self.kpi_sel_val = _make_kpi_chip("적용 선택", "0건", "#ecfdf5", "#047857", "#a7f3d0")
        c_typo, self.kpi_typo_val = _make_kpi_chip("심각한 오탈자", "0건", "#fef2f2", "#dc2626", "#fecaca")
        c_sp, self.kpi_space_val = _make_kpi_chip("연속 공백", "0건", "#fff7ed", "#c2410c", "#fed7aa")
        c_hid, self.kpi_hidden_val = _make_kpi_chip("유연 숨김", "0건", "#f1f5f9", "#475569", "#cbd5e1")
        kpi_row.addWidget(c_sel)
        kpi_row.addWidget(c_typo)
        kpi_row.addWidget(c_sp)
        kpi_row.addWidget(c_hid)
        kpi_row.addStretch()

        self.review_count_lbl = QLabel("수정표시 0건 · 형광펜+메모 0건")
        self.review_count_lbl.setStyleSheet("color: #047857; font-weight: bold; font-size: 12.5px;")
        kpi_row.addWidget(self.review_count_lbl)
        layout.addLayout(kpi_row)

        # Filter & Search Bar Card
        flt_card = QFrame()
        flt_card.setObjectName("card")
        flt_layout = QVBoxLayout(flt_card)
        flt_layout.setContentsMargins(12, 9, 12, 9)
        flt_layout.setSpacing(8)

        flt_row = QHBoxLayout()
        flt_row.setSpacing(8)
        self.flt_file_combo = ModernComboBox()
        self.flt_file_combo.addItem("전체 파일", "__ALL__")
        self.flt_file_combo.setMinimumWidth(160)
        self.flt_file_combo.currentIndexChanged.connect(self._refresh_review_table)
        flt_row.addWidget(self.flt_file_combo)

        self.flt_kind_combo = ModernComboBox()
        self.flt_kind_combo.addItem("전체 분류", "__ALL__")
        self.flt_kind_combo.addItem(IssueKind.TYPO.value, IssueKind.TYPO.value)
        self.flt_kind_combo.addItem(IssueKind.OBVIOUS_SPACING.value, IssueKind.OBVIOUS_SPACING.value)
        self.flt_kind_combo.addItem(IssueKind.NO_SUGGESTION.value, IssueKind.NO_SUGGESTION.value)
        self.flt_kind_combo.addItem(IssueKind.STYLE_ADVISORY.value, IssueKind.STYLE_ADVISORY.value)
        self.flt_kind_combo.addItem(IssueKind.STRICT_SPACING.value, IssueKind.STRICT_SPACING.value)
        self.flt_kind_combo.addItem("화이트리스트 제외됨", "__WL__")
        self.flt_kind_combo.setMinimumWidth(175)
        self.flt_kind_combo.currentIndexChanged.connect(self._refresh_review_table)
        flt_row.addWidget(self.flt_kind_combo)

        self.chk_show_strict = ModernCheckBox("단순 띄어쓰기·문체 권고도 보기 (0건)")
        self.chk_show_strict.setChecked(False)
        self.chk_show_strict.toggled.connect(self._refresh_review_table)
        flt_row.addWidget(self.chk_show_strict)

        self.review_search = QLineEdit()
        self.review_search.setPlaceholderText("원문 · 학생명 · 문맥 검색...")
        self.review_search.setClearButtonEnabled(True)
        self.review_search.textChanged.connect(self._refresh_review_table)
        flt_row.addWidget(self.review_search, 1)
        flt_layout.addLayout(flt_row)

        bulk_row = QHBoxLayout()
        bulk_row.setSpacing(6)
        btn_all_on = QPushButton("보이는 항목 모두 선택")
        btn_all_on.setObjectName("subtleBtn")
        btn_all_on.clicked.connect(lambda: self._bulk_set_visible_checked(True))
        btn_all_off = QPushButton("모두 해제")
        btn_all_off.setObjectName("subtleBtn")
        btn_all_off.clicked.connect(lambda: self._bulk_set_visible_checked(False))
        btn_edit_repl = QPushButton("교정어 바꾸기...")
        btn_edit_repl.setObjectName("subtleBtn")
        btn_edit_repl.clicked.connect(self._edit_selected_replacement)
        btn_add_wl = QPushButton("화이트리스트 제외 추가")
        btn_add_wl.setObjectName("subtleBtn")
        btn_add_wl.clicked.connect(self._whitelist_selected_row)

        hint_lbl = QLabel("팁: 스페이스바(Space)로 빠른 체크 · 교정어 칸 더블클릭으로 직접 수정")
        hint_lbl.setStyleSheet("color: #64748b; font-size: 11.5px; background: transparent;")

        bulk_row.addWidget(btn_all_on)
        bulk_row.addWidget(btn_all_off)
        bulk_row.addWidget(btn_edit_repl)
        bulk_row.addWidget(btn_add_wl)
        bulk_row.addStretch()
        bulk_row.addWidget(hint_lbl)
        flt_layout.addLayout(bulk_row)

        layout.addWidget(flt_card)

        # Splitter: Spell Table + 5대 생기부 기재요령 점검 Drawer
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.review_table = QTableWidget(0, 8)
        self.review_table.setHorizontalHeaderLabels(
            ["적용", "파일명", "위치 / 학생", "분류", "원문", "교정어 (더블클릭 편집)", "주변 문맥", "도움말 / 사유"]
        )
        self.review_table.setShowGrid(False)
        self.review_table.setWordWrap(False)
        self.review_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.review_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.review_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.review_table.verticalHeader().setVisible(False)
        self.review_table.verticalHeader().setDefaultSectionSize(40)
        self.review_table.installEventFilter(self)

        rh = self.review_table.horizontalHeader()
        rh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        rh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        rh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        rh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        rh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        rh.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        rh.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        rh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        rh.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.review_table.setColumnWidth(0, 56)
        self.review_table.setColumnWidth(1, 108)
        self.review_table.setColumnWidth(2, 175)
        self.review_table.setColumnWidth(3, 114)
        self.review_table.setColumnWidth(4, 122)
        self.review_table.setColumnWidth(5, 148)
        for c_center in (0, 3):
            hi = self.review_table.horizontalHeaderItem(c_center)
            if hi is not None:
                hi.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.review_table.cellDoubleClicked.connect(self._on_review_cell_double_clicked)
        splitter.addWidget(self.review_table)

        # Upgraded 5대 생기부 기재요령 점검 Drawer
        rule_card = QFrame()
        rule_card.setObjectName("card")
        rule_card.setMinimumHeight(155)
        rb_layout = QVBoxLayout(rule_card)
        rb_layout.setContentsMargins(10, 8, 10, 8)
        rb_layout.setSpacing(6)

        rule_hdr_row = QHBoxLayout()
        self.rule_header_lbl = QLabel("생기부 기재요령 점검 (명사형 · 영문 · 특수문자 · 금지어 · 누가기록 0건)")
        self.rule_header_lbl.setStyleSheet("color: #1e293b; font-size: 12.5px; font-weight: bold; background: transparent;")
        self.flt_rule_combo = ModernComboBox()
        self.flt_rule_combo.setMinimumWidth(145)
        self.flt_rule_combo.addItem("전체 기재요령", "__ALL__")
        self.flt_rule_combo.addItem("기재 금지어", "기재 금지어")
        self.flt_rule_combo.addItem("누가기록 확인", "누가기록 확인")
        self.flt_rule_combo.addItem("명사형 어미", "명사형 어미")
        self.flt_rule_combo.addItem("영문 표기", "영문 표기")
        self.flt_rule_combo.addItem("특수문자 지양", "특수문자 지양")
        self.flt_rule_combo.currentIndexChanged.connect(self._render_local_rule_table)
        rule_hdr_row.addWidget(self.rule_header_lbl)
        rule_hdr_row.addStretch()
        rule_hdr_row.addWidget(self.flt_rule_combo)
        rb_layout.addLayout(rule_hdr_row)

        self.rule_table = QTableWidget(0, 5)
        self.rule_table.setHorizontalHeaderLabels(["파일명", "규칙 유형", "위치 / 학생", "감지 표현", "주변 문맥 / 기재요령 안내"])
        self.rule_table.setShowGrid(False)
        self.rule_table.setWordWrap(False)
        self.rule_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.rule_table.verticalHeader().setVisible(False)
        self.rule_table.verticalHeader().setDefaultSectionSize(36)
        rlh = self.rule_table.horizontalHeader()
        rlh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        rlh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.rule_table.setColumnWidth(0, 125)
        self.rule_table.setColumnWidth(1, 112)
        self.rule_table.setColumnWidth(2, 185)
        self.rule_table.setColumnWidth(3, 125)
        rb_layout.addWidget(self.rule_table)
        splitter.addWidget(rule_card)

        splitter.setSizes([355, 185])
        layout.addWidget(splitter, 1)

        # Bottom Apply Action Bar
        apply_row = QHBoxLayout()
        apply_row.setSpacing(8)
        btn_back1 = QPushButton("← 1단계로")
        btn_back1.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_back1.clicked.connect(lambda: self.tabs.setCurrentIndex(0))
        self.btn_apply = QPushButton("2단계: 선택한 항목만 한글 수정표시로 결과 파일 생성")
        self.btn_apply.setObjectName("applyBtn")
        self.btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._start_apply)
        apply_row.addWidget(btn_back1, 1)
        apply_row.addWidget(self.btn_apply, 5)
        layout.addLayout(apply_row)
        return page

    # ------------------------------------------------------------------
    # TAB 3: Final Outputs, Excel Report & Bulk Folder/ZIP Export
    # ------------------------------------------------------------------
    def _build_tab3_results(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(11)

        banner_card = QFrame()
        banner_card.setObjectName("card")
        b_lay = QHBoxLayout(banner_card)
        b_lay.setContentsMargins(16, 12, 16, 12)
        self.result_banner_lbl = QLabel("2단계에서 선택한 항목을 반영하면 여기에 결과 파일 목록이 표시됩니다.")
        self.result_banner_lbl.setStyleSheet("color: #334155; font-size: 13.5px; font-weight: bold; background: transparent;")
        b_lay.addWidget(self.result_banner_lbl)
        layout.addWidget(banner_card)

        self.result_table = QTableWidget(0, 8)
        self.result_table.setHorizontalHeaderLabels(
            ["원본 파일", "상태", "수정표시", "형광펜+메모", "미선택/제외", "화이트리스트", "기재요령", "소요시간"]
        )
        self.result_table.setShowGrid(False)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.verticalHeader().setVisible(False)
        self.result_table.verticalHeader().setDefaultSectionSize(40)
        rh3 = self.result_table.horizontalHeader()
        rh3.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        rh3.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.result_table.setColumnWidth(1, 86)
        for col in range(2, 8):
            rh3.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.result_table.itemSelectionChanged.connect(self._on_result_row_selected)
        self.result_table.cellDoubleClicked.connect(lambda _r, _c: self._open_selected_hwpx())
        layout.addWidget(self.result_table, 1)

        bulk_row = QHBoxLayout()
        bulk_row.setSpacing(8)
        self.btn_save_all = QPushButton("결과 파일 한 폴더로 받기...")
        self.btn_save_all.setObjectName("applyBtn")
        self.btn_save_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_all.setEnabled(False)
        self.btn_save_all.clicked.connect(self._save_results_to_folder_or_file)

        self.btn_save_zip = QPushButton("전체 결과 ZIP으로 한 번에 받기...")
        self.btn_save_zip.setObjectName("zipBtn")
        self.btn_save_zip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_zip.setEnabled(False)
        self.btn_save_zip.clicked.connect(self._save_results_as_zip)

        btn_recheck = QPushButton("← 검토 화면으로 돌아가 다시 선택")
        btn_recheck.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_recheck.clicked.connect(lambda: self.tabs.setCurrentIndex(1))

        bulk_row.addWidget(self.btn_save_all)
        bulk_row.addWidget(self.btn_save_zip)
        bulk_row.addStretch()
        bulk_row.addWidget(btn_recheck)
        layout.addLayout(bulk_row)

        # Quick-Open Bar Card (HWPX + Excel + Folder)
        open_card = QFrame()
        open_card.setObjectName("card")
        sel_row = QHBoxLayout(open_card)
        sel_row.setContentsMargins(12, 9, 12, 9)
        sel_row.setSpacing(8)
        sel_lbl = QLabel("선택한 파일 바로 열기")
        sel_lbl.setStyleSheet("color: #475569; font-size: 12px; font-weight: bold; background: transparent;")
        sel_row.addWidget(sel_lbl)

        self.btn_open_hwpx = QPushButton("수정표시 HWPX 열기")
        self.btn_open_hwpx.setEnabled(False)
        self.btn_open_hwpx.clicked.connect(self._open_selected_hwpx)

        self.btn_open_xlsx = QPushButton("엑셀 요약 리포트")
        self.btn_open_xlsx.setEnabled(False)
        self.btn_open_xlsx.clicked.connect(self._open_selected_xlsx)

        self.btn_open_dir = QPushButton("저장 폴더 열기")
        self.btn_open_dir.setEnabled(False)
        self.btn_open_dir.clicked.connect(self._open_selected_dir)

        sel_row.addWidget(self.btn_open_hwpx)
        sel_row.addWidget(self.btn_open_xlsx)
        sel_row.addWidget(self.btn_open_dir)
        sel_row.addStretch()
        layout.addWidget(open_card)

        tip = QLabel(
            "안내: 한글에서 결과 HWPX를 연 뒤 상단 [검토] → [변경 내용 추적]에서 [다음] / [적용] / [취소]로 빠르게 최종 확정할 수 있습니다."
        )
        tip.setStyleSheet("color: #64748b; font-size: 12px;")
        layout.addWidget(tip)
        return page

    # ------------------------------------------------------------------
    # Event Filter: Spacebar toggles checkbox on selected review row
    # ------------------------------------------------------------------
    def eventFilter(self, obj, event) -> bool:
        if obj is self.review_table and event.type() == QEvent.Type.KeyPress:
            key_ev: QKeyEvent = event
            if key_ev.key() == Qt.Key.Key_Space:
                row = self.review_table.currentRow()
                if 0 <= row < len(self._review_rows):
                    cell_w = self.review_table.cellWidget(row, 0)
                    if isinstance(cell_w, TableCheckCell) and cell_w.checkbox.isEnabled():
                        cell_w.checkbox.toggle()
                        return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # Settings & Initial Setup Wizard
    # ------------------------------------------------------------------
    def _refresh_rules_summary(self) -> None:
        s = self._settings
        active_rules = sum(
            1 for flag in (
                s.check_nominal_ending,
                s.check_english_limit,
                s.check_special_chars,
                s.check_negative_behavior,
                s.check_forbidden_words,
            ) if flag
        )
        self.rules_summary_lbl.setText(
            f"금지어 {len(s.all_forbidden_words())}개 · 허용영문 {len(s.allowed_english_nouns)}개 · 기재요령 {active_rules}/5 활성"
        )

    def _open_initial_setup_wizard(self) -> None:
        dlg = SetupRulesDialog(self._settings, first_run=True, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_settings is not None:
            self._settings = dlg.result_settings
        else:
            # User closed dialog via X -> mark setup completed with default presets so it doesn't nag repeatedly
            self._settings.setup_completed = True
            save_app_settings(self._settings)
        self._refresh_rules_summary()

    def _open_settings_dialog(self) -> None:
        dlg = SetupRulesDialog(self._settings, first_run=False, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_settings is not None:
            self._settings = dlg.result_settings
            self._refresh_rules_summary()
            self.status_lbl.setText("기재요령 규칙과 금칙어·허용 사전이 저장되었습니다. 다음 분석부터 반영됩니다.")

    # ------------------------------------------------------------------
    # Tab 1 Actions
    # ------------------------------------------------------------------
    def _check_environment(self) -> None:
        info = detect_hancom_installation()
        if info["com_registered"]:
            sec = "보안모듈 정상" if info["security_module_ok"] else "보안모듈 미등록"
            self.env_lbl.setText(f"● 한컴오피스 연결됨 · {sec}")
            self.env_lbl.setStyleSheet(
                "QLabel { background: #ecfdf5; color: #047857; border: 1px solid #a7f3d0;"
                " border-radius: 12px; padding: 5px 12px; font-size: 11.5px; font-weight: bold; }"
            )
        else:
            self.env_lbl.setText("● 한컴오피스 미감지")
            self.env_lbl.setStyleSheet(
                "QLabel { background: #fef2f2; color: #b91c1c; border: 1px solid #fecaca;"
                " border-radius: 12px; padding: 5px 12px; font-size: 11.5px; font-weight: bold; }"
            )

    def _refresh_file_count(self) -> None:
        cnt = len(self._files)
        self.file_count_lbl.setText(f"대기 파일 {cnt}개")
        if cnt > 1:
            self.btn_scan.setText(f"1단계: {cnt}개 파일 백그라운드 일괄 분석 시작")
        else:
            self.btn_scan.setText("1단계: 백그라운드 오탈자 · 기재요령 분석 시작")

    def _add_files(self, paths: list[Path]) -> None:
        existing = {str(p.resolve()) for p in self._files}
        added = 0
        for p in paths:
            rp = p.resolve()
            if str(rp) not in existing and rp.exists():
                self._files.append(rp)
                existing.add(str(rp))
                sz = _format_file_size(rp)
                sz_part = f"  [{sz}]" if sz else ""
                item = QListWidgetItem(f"{rp.name}{sz_part}   ·   {rp.parent}")
                item.setData(Qt.ItemDataRole.UserRole, str(rp))
                self.file_list.addItem(item)
                added += 1
        self._refresh_file_count()
        if added:
            self.status_lbl.setText(f"{len(self._files)}개 파일 대기 중 — [1단계: 백그라운드 분석 시작]을 눌러주세요.")

    def _browse_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "점검할 한글 파일 선택 (여러 개 선택 가능)", "", "한글 문서 (*.hwpx *.hwp);;모든 파일 (*.*)"
        )
        if files:
            self._add_files([Path(f) for f in files])

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "종합일람표 폴더 선택")
        if folder:
            self._add_files(_collect_hwp_paths([Path(folder)]))

    def _remove_selected(self) -> None:
        for item in self.file_list.selectedItems():
            p_str = item.data(Qt.ItemDataRole.UserRole)
            self._files = [p for p in self._files if str(p) != p_str]
            self.file_list.takeItem(self.file_list.row(item))
        self._refresh_file_count()

    def _clear_files(self) -> None:
        self._files.clear()
        self.file_list.clear()
        self._refresh_file_count()

    def _browse_out_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "결과 저장 폴더 선택")
        if folder:
            self.out_dir_edit.setText(folder)

    def _collect_options(self) -> CheckOptions:
        s = self._settings
        out_dir_str = self.out_dir_edit.text().strip()
        any_rule_enabled = any((
            s.check_nominal_ending,
            s.check_english_limit,
            s.check_special_chars,
            s.check_negative_behavior,
            s.check_forbidden_words,
        ))
        return CheckOptions(
            mark_mode=MarkMode(self.mode_combo.currentData()),
            spacing_policy=SpacingPolicy(self.spacing_combo.currentData()),
            auto_extract_student_names=True,
            enable_local_rules=any_rule_enabled,
            generate_xlsx_report=self.chk_xlsx.isChecked(),
            whitelist_words=list(s.whitelist_words),
            forbidden_words=s.all_forbidden_words(),
            allowed_english_nouns=list(s.allowed_english_nouns),
            allowed_units=list(s.allowed_units),
            negative_behavior_words=list(s.negative_behavior_words),
            check_nominal_ending=s.check_nominal_ending,
            check_english_limit=s.check_english_limit,
            check_special_chars=s.check_special_chars,
            check_negative_behavior=s.check_negative_behavior,
            check_forbidden_words=s.check_forbidden_words,
            output_dir=Path(out_dir_str) if out_dir_str else None,
            stealth_background=True,
        )

    def _start_scan(self) -> None:
        if not self._files:
            QMessageBox.information(self, "안내", "먼저 점검할 .hwpx 또는 .hwp 파일을 1개 이상 추가해 주세요.")
            return

        self._cleanup_all_scans()
        opts = self._collect_options()
        self._set_busy(True, active_tab=0)
        self.btn_scan.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_apply.setEnabled(False)
        self._on_progress(0, f"총 {len(self._files)}개 파일 백그라운드 분석을 시작합니다...")

        self._scan_worker = ScanWorkerThread(list(self._files), opts)
        self._scan_worker.progress_changed.connect(self._on_progress)
        self._scan_worker.all_scanned.connect(self._on_all_scanned)
        self._scan_worker.start()

    def _stop_scan(self) -> None:
        if self._scan_worker is not None:
            self._scan_worker.request_cancel()
            self.btn_stop.setEnabled(False)
            self.status_lbl.setText("중단 요청 중... 안전하게 종료하고 있습니다.")

    def _on_progress(self, pct: int, msg: str) -> None:
        clamped = max(0, min(100, pct))
        self.progress_bar.setValue(clamped)
        self.pct_lbl.setText(f"{clamped}%")
        self.status_lbl.setText(msg)

    def _on_all_scanned(self, scans: list[ScanResult], failures: list[tuple[str, str]]) -> None:
        self._scans = scans
        self._set_busy(False, active_tab=0)
        self.btn_scan.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self._on_progress(100, "분석 완료")

        if not scans:
            msg = "분석에 성공한 파일이 없습니다."
            if failures:
                msg += "\n\n" + "\n".join(f"- {n}: {e}" for n, e in failures)
            QMessageBox.warning(self, "분석 실패", msg)
            return

        if failures:
            err_lines = "\n".join(f"- {n}: {e}" for n, e in failures)
            QMessageBox.warning(
                self,
                "일부 파일 분석 실패",
                f"{len(scans)}개 파일 분석 완료, {len(failures)}개 파일 실패:\n\n{err_lines}",
            )

        self.partial_banner.setVisible(any(s.cancelled for s in scans))

        self.flt_file_combo.blockSignals(True)
        self.flt_file_combo.clear()
        self.flt_file_combo.addItem(f"전체 파일 ({len(scans)}개)", "__ALL__")
        for sr in scans:
            self.flt_file_combo.addItem(sr.source_path.name, str(sr.source_path))
        self.flt_file_combo.blockSignals(False)

        is_standard = SpacingPolicy(self.spacing_combo.currentData()) == SpacingPolicy.STANDARD
        self.chk_show_strict.blockSignals(True)
        self.chk_show_strict.setChecked(is_standard)
        self.chk_show_strict.blockSignals(False)

        self._populate_local_rule_table()
        self._refresh_review_table()
        self.btn_apply.setEnabled(True)

        total_sel = sum(s.count_selected for s in scans)
        total_hid = sum(s.count_relaxed_hidden for s in scans)
        total_rules = sum(len(s.local_rule_issues) for s in scans)
        self.tabs.setTabText(1, f"2. 수정 내용 검토 ({total_sel})")
        self.status_lbl.setText(
            f"분석 완료 ({len(scans)}개 파일) — 적용 추천 {total_sel}건 · 유연 숨김 {total_hid}건 · 기재요령 점검 {total_rules}건"
        )
        self.tabs.setCurrentIndex(1)

    # ------------------------------------------------------------------
    # Tab 2: Review & 5대 생기부 기재요령 Drawer Helpers
    # ------------------------------------------------------------------
    def _populate_local_rule_table(self) -> None:
        self._all_local_rules = []
        for sr in self._scans:
            for r in sr.local_rule_issues:
                self._all_local_rules.append((sr.source_path.name, r))
        self.flt_rule_combo.blockSignals(True)
        self.flt_rule_combo.setCurrentIndex(0)
        self.flt_rule_combo.blockSignals(False)
        self._render_local_rule_table()

    def _render_local_rule_table(self) -> None:
        rule_flt = self.flt_rule_combo.currentData()
        rows = [
            (fn, r)
            for fn, r in self._all_local_rules
            if rule_flt == "__ALL__" or r.rule_type == rule_flt
        ]
        self.rule_header_lbl.setText(
            f"생기부 기재요령 점검 (명사형 · 영문 · 특수문자 · 금지어 · 누가기록 — 표시 {len(rows)} / 전체 {len(self._all_local_rules)}건)"
        )
        rule_palette = {
            "기재 금지어": ("#fef2f2", "#b91c1c", "#fecaca"),
            "누가기록 확인": ("#fff7ed", "#c2410c", "#fed7aa"),
            "특수문자 지양": ("#f5f3ff", "#6d28d9", "#ddd6fe"),
            "영문 표기": ("#eff6ff", "#1d4ed8", "#bfdbfe"),
            "명사형 어미": ("#f0fdfa", "#0f766e", "#99f6e4"),
        }
        self.rule_table.setRowCount(len(rows))
        for i, (fname, r) in enumerate(rows):
            self.rule_table.setItem(i, 0, QTableWidgetItem(fname))
            bg, fg, bd = rule_palette.get(r.rule_type, ("#f1f5f9", "#475569", "#cbd5e1"))
            self.rule_table.setCellWidget(i, 1, _make_pill_badge(r.rule_type, bg, fg, bd))
            self.rule_table.setItem(i, 2, QTableWidgetItem(r.location))
            m_it = QTableWidgetItem(r.matched_text)
            m_it.setForeground(QColor("#dc2626"))
            self.rule_table.setItem(i, 3, m_it)
            detail_txt = f"{r.context}  —  {r.recommendation}"
            d_it = QTableWidgetItem(detail_txt)
            d_it.setToolTip(detail_txt)
            self.rule_table.setItem(i, 4, d_it)

    def _style_review_row(self, row: int, item: SpellIssue, is_wl: bool) -> None:
        active = item.selected and not is_wl
        row_bg = QColor("#ffffff") if active else QColor("#f8fafc")
        dim_fg = QColor("#94a3b8")

        bold_f = QFont(self.font())
        bold_f.setBold(active)

        for col in (1, 2, 4, 5, 6, 7):
            it = self.review_table.item(row, col)
            if it is None:
                continue
            it.setBackground(row_bg)
            if not active:
                it.setForeground(dim_fg)
                it.setFont(self.font())
            else:
                if col == 4:
                    it.setForeground(QColor("#dc2626"))
                    it.setFont(bold_f)
                elif col == 5:
                    it.setForeground(QColor("#059669") if item.selected_replacement else QColor("#b45309"))
                    it.setFont(bold_f)
                elif col in (6, 7):
                    it.setForeground(QColor("#475569"))
                    it.setFont(self.font())
                else:
                    it.setForeground(QColor("#0f172a"))
                    it.setFont(self.font())

    def _refresh_review_table(self) -> None:
        file_flt = self.flt_file_combo.currentData()
        kind_flt = self.flt_kind_combo.currentData()
        show_strict = self.chk_show_strict.isChecked()
        query = (self.review_search.text() or "").strip().lower()

        total_strict_hidden = sum(s.count_relaxed_hidden for s in self._scans)
        self.chk_show_strict.setText(f"단순 띄어쓰기·문체 권고도 보기 ({total_strict_hidden}건)")

        visible_pairs: list[tuple[ScanResult, SpellIssue]] = []
        for sr in self._scans:
            if file_flt != "__ALL__" and str(sr.source_path) != file_flt:
                continue
            for item in sr.spell_issues:
                is_wl = item.action == IssueAction.WHITELIST_SKIPPED
                if kind_flt == "__WL__":
                    if not is_wl:
                        continue
                else:
                    if is_wl:
                        continue
                    if kind_flt != "__ALL__" and item.kind.value != kind_flt:
                        continue
                    if (
                        kind_flt == "__ALL__"
                        and item.kind in (IssueKind.STRICT_SPACING, IssueKind.STYLE_ADVISORY)
                        and not show_strict
                    ):
                        continue
                if query:
                    hay = f"{sr.source_path.name} {item.student_hint} {item.original_word} {item.selected_replacement} {item.context} {item.help_text}".lower()
                    if query not in hay:
                        continue
                visible_pairs.append((sr, item))

        self._review_rows = visible_pairs
        self._populating_table = True
        self.review_table.setRowCount(len(visible_pairs))

        badge_palette = {
            IssueKind.TYPO: ("심각한 오탈자", "#fef2f2", "#dc2626", "#fecaca"),
            IssueKind.OBVIOUS_SPACING: ("연속 공백", "#fff7ed", "#c2410c", "#fed7aa"),
            IssueKind.NO_SUGGESTION: ("대치어 없음", "#f5f3ff", "#7c3aed", "#ddd6fe"),
            IssueKind.STYLE_ADVISORY: ("문체 권고", "#f0f9ff", "#0369a1", "#bae6fd"),
            IssueKind.STRICT_SPACING: ("단순 띄어쓰기", "#f1f5f9", "#475569", "#cbd5e1"),
        }

        for r_idx, (sr, item) in enumerate(visible_pairs):
            is_wl = item.action == IssueAction.WHITELIST_SKIPPED

            chk_cell = TableCheckCell(r_idx, checked=(item.selected and not is_wl), enabled=(not is_wl))
            chk_cell.toggled_row.connect(self._on_review_checkbox_toggled)
            self.review_table.setCellWidget(r_idx, 0, chk_cell)

            self.review_table.setItem(r_idx, 1, QTableWidgetItem(sr.source_path.name))
            self.review_table.setItem(r_idx, 2, QTableWidgetItem(item.student_hint or "-"))

            if is_wl:
                b_txt, b_bg, b_fg, b_bd = ("제외됨", "#f1f5f9", "#64748b", "#cbd5e1")
            else:
                b_txt, b_bg, b_fg, b_bd = badge_palette.get(
                    item.kind, (item.kind.value, "#f1f5f9", "#475569", "#cbd5e1")
                )
            self.review_table.setCellWidget(r_idx, 3, _make_pill_badge(b_txt, b_bg, b_fg, b_bd))

            self.review_table.setItem(r_idx, 4, QTableWidgetItem(_format_space_display(item.original_word)))

            repl_disp = (
                _format_space_display(item.selected_replacement)
                if item.selected_replacement
                else "(대치어 없음 · 형광펜+메모)"
            )
            repl_it = QTableWidgetItem(repl_disp)
            repl_it.setToolTip("더블클릭하여 교정어를 직접 바꿀 수 있습니다.")
            self.review_table.setItem(r_idx, 5, repl_it)

            ctx_it = QTableWidgetItem(item.context)
            ctx_it.setToolTip(item.context)
            self.review_table.setItem(r_idx, 6, ctx_it)

            note = item.whitelist_reason if is_wl else (item.help_text or item.category)
            note_it = QTableWidgetItem(note)
            note_it.setToolTip(note)
            self.review_table.setItem(r_idx, 7, note_it)

            self._style_review_row(r_idx, item, is_wl)

        self._populating_table = False
        self._update_selected_summary()

    def _on_review_checkbox_toggled(self, row: int, checked: bool) -> None:
        if self._populating_table:
            return
        if 0 <= row < len(self._review_rows):
            _, issue = self._review_rows[row]
            issue.selected = checked
            self._style_review_row(row, issue, is_wl=(issue.action == IssueAction.WHITELIST_SKIPPED))
            self._update_selected_summary()

    def _on_review_cell_double_clicked(self, row: int, col: int) -> None:
        if not (0 <= row < len(self._review_rows)):
            return
        _, issue = self._review_rows[row]
        if issue.action == IssueAction.WHITELIST_SKIPPED:
            return
        if col == 5:
            self._edit_replacement_at_row(row)
        else:
            cell_w = self.review_table.cellWidget(row, 0)
            if isinstance(cell_w, TableCheckCell) and cell_w.checkbox.isEnabled():
                cell_w.checkbox.toggle()

    def _edit_selected_replacement(self) -> None:
        row = self.review_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "안내", "교정어를 바꿀 행을 먼저 클릭해 주세요.")
            return
        self._edit_replacement_at_row(row)

    def _edit_replacement_at_row(self, row: int) -> None:
        if not (0 <= row < len(self._review_rows)):
            return
        _, issue = self._review_rows[row]
        if issue.action == IssueAction.WHITELIST_SKIPPED:
            return
        if len(issue.suggestions) > 1:
            choice, ok = QInputDialog.getItem(
                self,
                "교정어 선택 / 직접 입력",
                f"원문 '{_format_space_display(issue.original_word)}'에 적용할 교정어를 선택하거나 직접 입력하세요:",
                issue.suggestions,
                0,
                True,
            )
        else:
            choice, ok = QInputDialog.getText(
                self,
                "교정어 직접 입력",
                f"원문 '{_format_space_display(issue.original_word)}'에 적용할 교정어를 입력하세요 (비워두면 형광펜+메모 처리):",
                text=issue.selected_replacement,
            )
        if ok:
            # Preserve intentional single/edge spaces for spacing issues!
            if issue.kind == IssueKind.OBVIOUS_SPACING or (choice and not choice.strip()):
                issue.selected_replacement = choice
            else:
                issue.selected_replacement = choice.strip()
            issue.selected = True
            self._refresh_review_table()

    def _bulk_set_visible_checked(self, checked: bool) -> None:
        self._populating_table = True
        for r_idx, (_, issue) in enumerate(self._review_rows):
            if issue.action == IssueAction.WHITELIST_SKIPPED:
                continue
            issue.selected = checked
            cell_w = self.review_table.cellWidget(r_idx, 0)
            if isinstance(cell_w, TableCheckCell):
                cell_w.checkbox.blockSignals(True)
                cell_w.checkbox.setChecked(checked)
                cell_w.checkbox.blockSignals(False)
            self._style_review_row(r_idx, issue, is_wl=False)
        self._populating_table = False
        self._update_selected_summary()

    def _whitelist_selected_row(self) -> None:
        row = self.review_table.currentRow()
        if not (0 <= row < len(self._review_rows)):
            QMessageBox.information(self, "안내", "화이트리스트에 추가할 항목의 행을 먼저 클릭해 주세요.")
            return
        _, target_issue = self._review_rows[row]
        word = target_issue.original_word.strip()
        if not word:
            return

        if word not in self._settings.whitelist_words:
            self._settings.whitelist_words.append(word)
            save_app_settings(self._settings)
            self._refresh_rules_summary()

        count = 0
        for sr in self._scans:
            for it in sr.spell_issues:
                if it.original_word == word:
                    it.selected = False
                    it.action = IssueAction.WHITELIST_SKIPPED
                    it.whitelist_reason = f"사용자 화이트리스트 추가 ({word})"
                    count += 1
        self._refresh_review_table()
        self.status_lbl.setText(f"'{word}'을(를) 화이트리스트에 저장하고 현재 목록 {count}건을 제외했습니다.")

    def _update_selected_summary(self) -> None:
        mode = MarkMode(self.mode_combo.currentData())
        track_cnt = 0
        memo_cnt = 0
        typo_cnt = 0
        space_cnt = 0
        hidden_cnt = 0
        for sr in self._scans:
            hidden_cnt += sr.count_relaxed_hidden
            for item in sr.spell_issues:
                if item.action == IssueAction.WHITELIST_SKIPPED:
                    continue
                if item.kind in (IssueKind.TYPO, IssueKind.NO_SUGGESTION):
                    typo_cnt += 1
                elif item.kind == IssueKind.OBVIOUS_SPACING:
                    space_cnt += 1
                if not item.selected:
                    continue
                has_repl = bool(item.selected_replacement)
                if mode == MarkMode.HYBRID and has_repl:
                    track_cnt += 1
                else:
                    memo_cnt += 1
        total = track_cnt + memo_cnt
        self.kpi_sel_val.setText(f"{total}건")
        self.kpi_typo_val.setText(f"{typo_cnt}건")
        self.kpi_space_val.setText(f"{space_cnt}건")
        self.kpi_hidden_val.setText(f"{hidden_cnt}건")
        self.review_count_lbl.setText(f"수정표시 {track_cnt}건 · 형광펜+메모 {memo_cnt}건")
        self.tabs.setTabText(1, f"2. 수정 내용 검토 ({total})")
        self.btn_apply.setText(
            f"2단계: 선택한 {total}건만 한글 수정표시로 결과 파일 생성 ({len(self._scans)}개 파일)"
        )

    # ------------------------------------------------------------------
    # Stage 2: Apply Selected & Receive Result Files
    # ------------------------------------------------------------------
    def _start_apply(self) -> None:
        if not self._scans:
            return
        opts = self._collect_options()
        self._set_busy(True, active_tab=2)
        self.btn_apply.setEnabled(False)
        self.btn_scan.setEnabled(False)
        self.btn_save_all.setEnabled(False)
        self.btn_save_zip.setEnabled(False)
        self.btn_open_hwpx.setEnabled(False)
        self.btn_open_xlsx.setEnabled(False)
        self.btn_open_dir.setEnabled(False)
        self._on_progress(0, "선택한 항목만 백그라운드에서 한글 수정표시 파일로 생성하고 있습니다...")

        self._row_results.clear()
        self._last_results.clear()
        self.result_table.setRowCount(len(self._scans))
        for r, sr in enumerate(self._scans):
            self.result_table.setItem(r, 0, QTableWidgetItem(sr.source_path.name))
            self.result_table.setCellWidget(r, 1, _make_pill_badge("생성 중", "#eff6ff", "#1d4ed8", "#bfdbfe"))
            for c in range(2, 8):
                d = QTableWidgetItem("-")
                d.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.result_table.setItem(r, c, d)

        self.result_banner_lbl.setText("선택한 항목만 백그라운드에서 한글 수정표시 파일로 생성하고 있습니다...")
        self.result_banner_lbl.setStyleSheet("color: #1e3a8a; font-size: 13.5px; font-weight: bold; background: transparent;")
        self.tabs.setCurrentIndex(2)

        self._apply_worker = ApplyWorkerThread(list(self._scans), opts)
        self._apply_worker.progress_changed.connect(self._on_progress)
        self._apply_worker.file_done.connect(self._on_apply_file_done)
        self._apply_worker.file_failed.connect(self._on_apply_file_failed)
        self._apply_worker.all_applied.connect(self._on_all_applied)
        self._apply_worker.start()

    def _on_apply_file_done(self, row: int, res: CheckResult) -> None:
        self._row_results[row] = res
        self.result_table.setCellWidget(row, 1, _make_pill_badge("완료", "#ecfdf5", "#047857", "#a7f3d0"))
        vals = [
            f"{res.count_track_changed}건",
            f"{res.count_highlight_memo}건",
            f"{res.count_user_skipped}건",
            f"{res.count_whitelist_skipped}건",
            f"{len(res.local_rule_issues)}건",
            f"{res.elapsed_sec:.1f}초",
        ]
        for col, txt in enumerate(vals, start=2):
            it = QTableWidgetItem(txt)
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.result_table.setItem(row, col, it)
        self.result_table.selectRow(row)
        self._on_result_row_selected()

    def _on_apply_file_failed(self, row: int, _name: str, err: str) -> None:
        badge = _make_pill_badge("실패", "#fef2f2", "#b91c1c", "#fecaca")
        badge.setToolTip(err)
        self.result_table.setCellWidget(row, 1, badge)

    def _on_all_applied(self, results: list[CheckResult], fail_count: int, fatal_error: str) -> None:
        self._last_results = results
        self._set_busy(False, active_tab=2)
        self.btn_apply.setEnabled(True)
        self.btn_scan.setEnabled(True)
        self._on_progress(100, "완료 — 아래 버튼으로 결과 파일을 저장하거나 한글로 바로 열어보세요.")

        if fatal_error:
            QMessageBox.critical(self, "적용 오류", fatal_error)

        if results:
            self.btn_save_all.setEnabled(True)
            self.btn_save_zip.setEnabled(True)
            self.btn_save_all.setText(
                "결과 HWPX 다른 이름으로 받기..."
                if len(results) == 1
                else f"{len(results)}개 결과 파일 한 폴더로 받기..."
            )
            self._on_result_row_selected()
            tc = sum(r.count_track_changed for r in results)
            hm = sum(r.count_highlight_memo for r in results)
            fail_s = f" · 실패 {fail_count}개" if fail_count else ""
            self.result_banner_lbl.setText(
                f"생성 완료 — 성공 {len(results)}개{fail_s} · 수정표시 총 {tc}건 · 형광펜+메모 총 {hm}건"
            )
            self.result_banner_lbl.setStyleSheet("color: #047857; font-size: 13.5px; font-weight: bold; background: transparent;")
            self.tabs.setTabText(2, f"3. 결과 파일 받기 ({len(results)})")
        else:
            self.result_banner_lbl.setText(f"결과 파일 생성에 실패했습니다. (실패 {fail_count}개)")
            self.result_banner_lbl.setStyleSheet("color: #b91c1c; font-size: 13.5px; font-weight: bold; background: transparent;")

    def _selected_result(self) -> CheckResult | None:
        row = self.result_table.currentRow()
        if row in self._row_results:
            return self._row_results[row]
        return self._last_results[-1] if self._last_results else None

    def _on_result_row_selected(self) -> None:
        res = self._selected_result()
        has = res is not None
        self.btn_open_hwpx.setEnabled(has and res.output_hwpx_path.exists())
        self.btn_open_dir.setEnabled(has and res.output_hwpx_path.parent.exists())
        self.btn_open_xlsx.setEnabled(bool(has and res.xlsx_report_path and res.xlsx_report_path.exists()))

    def _save_results_to_folder_or_file(self) -> None:
        if not self._last_results:
            return
        if len(self._last_results) == 1:
            res = self._last_results[0]
            dst_str, _ = QFileDialog.getSaveFileName(
                self, "수정표시 결과 HWPX 저장(받기)", str(res.output_hwpx_path), "한글 문서 (*.hwpx)"
            )
            if not dst_str:
                return
            dst = Path(dst_str)
            if dst.suffix.lower() != ".hwpx":
                dst = dst.with_suffix(".hwpx")
            if dst.resolve() != res.output_hwpx_path.resolve():
                shutil.copy2(res.output_hwpx_path, dst)
            QMessageBox.information(self, "저장 완료", f"결과 파일을 저장했습니다:\n{dst}")
        else:
            folder = QFileDialog.getExistingDirectory(self, "모든 결과 파일을 복사해 받을 폴더 선택")
            if not folder:
                return
            dst_dir = Path(folder)
            copied = 0
            used_targets: set[Path] = set()
            for res in self._last_results:
                for p in (res.output_hwpx_path, res.xlsx_report_path):
                    if p and p.exists():
                        target = dst_dir / p.name
                        if target.resolve() != p.resolve():
                            if target in used_targets or target.exists():
                                target = _unique_dest_file(dst_dir, p.name)
                            shutil.copy2(p, target)
                        used_targets.add(target)
                        copied += 1
            QMessageBox.information(
                self,
                "일괄 받기 완료",
                f"총 {len(self._last_results)}개 문서의 결과/엑셀 파일 {copied}개를 저장했습니다:\n{dst_dir}",
            )

    def _save_results_as_zip(self) -> None:
        if not self._last_results:
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        default_zip = self._last_results[0].output_hwpx_path.parent / f"생기부_오탈자점검결과_{stamp}.zip"
        dst_str, _ = QFileDialog.getSaveFileName(
            self, "전체 결과 파일 ZIP으로 한 번에 받기", str(default_zip), "ZIP 압축 파일 (*.zip)"
        )
        if not dst_str:
            return
        dst = Path(dst_str)
        if dst.suffix.lower() != ".zip":
            dst = dst.with_suffix(".zip")

        added = 0
        used_names: set[str] = set()
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zf:
            for res in self._last_results:
                for p in (res.output_hwpx_path, res.xlsx_report_path):
                    if p and p.exists():
                        arcname = p.name
                        idx = 2
                        while arcname in used_names:
                            arcname = f"{p.stem}_{idx}{p.suffix}"
                            idx += 1
                        used_names.add(arcname)
                        zf.write(p, arcname=arcname)
                        added += 1

        QMessageBox.information(
            self,
            "ZIP 일괄 받기 완료",
            f"총 {len(self._last_results)}개 문서의 결과/엑셀 {added}개 파일을 ZIP으로 묶어 저장했습니다:\n{dst}",
        )

    def _safe_startfile(self, path: Path) -> None:
        try:
            os.startfile(str(path))
        except OSError as exc:
            QMessageBox.warning(self, "열기 실패", f"파일을 열 수 없습니다:\n{path}\n\n{exc}")

    def _open_selected_hwpx(self) -> None:
        res = self._selected_result()
        if res and res.output_hwpx_path.exists():
            self._safe_startfile(res.output_hwpx_path)

    def _open_selected_xlsx(self) -> None:
        res = self._selected_result()
        if res and res.xlsx_report_path and res.xlsx_report_path.exists():
            self._safe_startfile(res.xlsx_report_path)

    def _open_selected_dir(self) -> None:
        res = self._selected_result()
        if res and res.output_hwpx_path.parent.exists():
            self._safe_startfile(res.output_hwpx_path.parent)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    initial_files = [Path(a) for a in args if not a.startswith("-") and Path(a).exists()]
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("맑은 고딕", 10))
    win = MainWindow(initial_files=initial_files)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
