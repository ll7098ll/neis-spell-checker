"""Offline desktop workflow for scanning, reviewing and saving school records."""

from __future__ import annotations

import os
import re
import shutil
import sys
import threading
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QThread, Signal, Slot
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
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
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from saenggibu_checker import __version__
from saenggibu_checker.action_icons import draw_inbox, icon, step_icon
from saenggibu_checker.apply_plan import compile_review_plan
from saenggibu_checker.branding import application_icon
from saenggibu_checker.contact import ContactDialog, EMAIL, PROFILE
from saenggibu_checker.isolated_hancom import IsolatedHancomEngine
from saenggibu_checker.korean_checker import get_kiwi
from saenggibu_checker.review_panel import (
    LEVEL_NAMES, ReviewIndex, ReviewPanel, SeverityFilter, label as finding_label, markable, review_field,
)
from saenggibu_checker.class_review import ClassChecklist
from saenggibu_checker.desktop_style import SHEET, ModernCheckBox, ModernComboBox, ModernSpinBox
from saenggibu_checker.review_guidance import explanation, guidance
from saenggibu_checker.review_output import print_preview, review_statistics
from saenggibu_checker.review_session import ReviewMemory
from saenggibu_checker.review_widgets import PRIORITIES
from saenggibu_checker.save_preview import SaveEstimate, SavePreviewDialog
from saenggibu_checker.models import (
    CheckOptions,
    CheckResult,
    HancomStatus,
    IssueAction,
    IssueKind,
    LocalRuleIssue,
    MarkMode,
    OfficerRecord,
    RuleSeverity,
    ScanResult,
    SpacingPolicy,
    SpellIssue,
)
from saenggibu_checker.pipeline import (
    EngineLike,
    LocalOnlyEngine,
    apply_scan_result,
    cleanup_scan_temp,
    cleanup_stale_scan_temps,
    create_best_engine,
    scan_document_pipeline,
)
from saenggibu_checker.security import (
    detect_hancom_installation,
    launch_hancom_com_repair,
    sha256_file,
)
from saenggibu_checker.settings import (
    AppSettings,
    load_app_settings,
    save_app_settings,
)


if TYPE_CHECKING:
    from saenggibu_checker.f8_snapshot import F8Snapshot


READ_ONLY = (".xlsx", ".xlsm", ".pdf")
SUPPORTED = (".hwpx", ".hwp", *READ_ONLY)
DEFER_TABLE_ROWS = 80


def _collect_hwp_paths(raw_paths: list[Path]) -> list[Path]:
    found: list[Path] = []
    for p in raw_paths:
        if p.is_dir():
            for sub in sorted(p.rglob("*")):
                if (sub.is_file() and sub.suffix.lower() in SUPPORTED and not sub.name.startswith("~$")
                        and not any(s in sub.stem for s in ("_수정표시", "_검토목록", "_리포트"))):
                    found.append(sub)
        elif p.is_file() and p.suffix.lower() in SUPPORTED:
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
        " border-radius: 10px; padding: 2px 5px; font-size: 13px; font-weight: bold; }"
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
    t_lbl.setStyleSheet(f"color: {fg}; font-size: 13px; font-weight: normal; border: none; background: transparent;")
    v_lbl = QLabel(value)
    v_lbl.setStyleSheet(f"color: {fg}; font-size: 13px; font-weight: bold; border: none; background: transparent;")
    lay.addWidget(t_lbl)
    lay.addWidget(v_lbl)
    return chip, v_lbl


# ======================================================================
# Rules & School-Level Settings Dialog (Dictionary-Free Default!)
# ======================================================================
class SetupRulesDialog(QDialog):
    """Unified editor focusing on structural NEIS rules, school level & officer period checks (zero dictionary required)."""

    def __init__(
        self,
        settings: AppSettings,
        first_run: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._first_run = first_run
        self._orig_settings = settings
        self.result_settings: AppSettings | None = None

        self.setWindowTitle("생기부 점검 규칙 · 학교급 설정")
        self.resize(920, min(710, self.screen().availableGeometry().height() - 48))
        self.setMinimumSize(760, 580)
        self.setStyleSheet(SHEET)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        banner = QFrame()
        banner.setStyleSheet("QFrame { background: #e4f5f1; border: 1px solid #bedfd9; border-radius: 10px; }")
        b_lay = QVBoxLayout(banner)
        b_lay.setContentsMargins(14, 10, 14, 10)
        b_lay.setSpacing(3)
        b_title = QLabel("학교급과 작성 시점에 맞춰 점검할 항목을 선택하세요.")
        b_title.setStyleSheet("color: #006d65; font-size: 15px; font-weight: bold; background: transparent; border: none;")
        b_desc = QLabel(
            "출결·봉사 실적·동아리 기재 추가 검사는 2026학년도 초등 자료에 적용됩니다. "
            "점검 결과는 실제 기록과 대조해 주세요."
        )
        b_desc.setWordWrap(True)
        b_desc.setStyleSheet("color: #334155; font-size: 14px; background: transparent; border: none;")
        b_lay.addWidget(b_title)
        b_lay.addWidget(b_desc)
        root.addWidget(banner)

        self.tabs = QTabWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._build_rules_tab())
        self.tabs.addTab(scroll, "점검 규칙과 학교급")
        self.tabs.addTab(self._build_advanced_exceptions_tab(), "추가 예외 설정")
        from saenggibu_checker.rule_settings_ui import RuleSettingsTab
        self.detail_tab = RuleSettingsTab()
        self.tabs.addTab(self.detail_tab, "세부 규칙·사전")
        root.addWidget(self.tabs, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_reset = QPushButton("기본값으로 복원")
        btn_reset.clicked.connect(self._reset_to_defaults)
        btn_row.addWidget(btn_reset)
        btn_row.addStretch()

        btn_cancel = QPushButton("취소")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("설정 저장")
        btn_save.setObjectName("primaryBtn")
        btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        root.addLayout(btn_row)

        self._load_into_fields(settings)

    def _build_rules_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(10)

        # Top row: School level + Officer separator preference
        top_card = QFrame()
        top_card.setStyleSheet("QFrame { background: white; border: 1px solid #d8e3ea; border-radius: 10px; } QLabel { border: none; }")
        tg = QGridLayout(top_card)
        tg.setContentsMargins(12, 10, 12, 10)
        tg.setHorizontalSpacing(14)
        tg.setVerticalSpacing(8)
        tg.setColumnStretch(1, 1)
        tg.setColumnStretch(3, 1)

        l_lv = QLabel("학교급 (바이트 기준)")
        l_lv.setStyleSheet("font-weight: bold; font-size: 14px; background: transparent; border: none;")
        self.cmb_school_level = ModernComboBox()
        self.cmb_school_level.addItem("초등학교", "elementary")
        self.cmb_school_level.addItem("중학교", "middle")
        self.cmb_school_level.addItem("고등학교", "high")

        l_sep = QLabel("임원 기간 연결 기호")
        l_sep.setStyleSheet("font-weight: bold; font-size: 14px; background: transparent; border: none;")
        self.cmb_officer_sep = ModernComboBox()
        self.cmb_officer_sep.addItem("문서 내 통일성 자동 검사 [권장]", "auto")
        self.cmb_officer_sep.addItem("하이픈 (-)", "-")
        self.cmb_officer_sep.addItem("물결표 (~)", "~")

        tg.addWidget(l_lv, 0, 0)
        tg.addWidget(self.cmb_school_level, 0, 1)
        tg.addWidget(l_sep, 0, 2)
        tg.addWidget(self.cmb_officer_sep, 0, 3)

        self.chk_excl_volunteer = ModernCheckBox("봉사활동 서술 맞춤법 검사 제외")
        self.chk_excl_clubs = ModernCheckBox("동아리·스포츠클럽 명칭 제외")
        self.chk_merge_splits = ModernCheckBox("일람표 페이지 잘림 셀 자동 연결")
        self.chk_apply_rules_hwpx = ModernCheckBox("선택한 기재요령을 HWPX에 표시")
        tg.addWidget(self.chk_excl_volunteer, 1, 0, 1, 2)
        tg.addWidget(self.chk_excl_clubs, 1, 2, 1, 2)
        tg.addWidget(self.chk_merge_splits, 2, 0, 1, 2)
        tg.addWidget(self.chk_apply_rules_hwpx, 2, 2, 1, 2)
        self.year = ModernSpinBox()
        self.year.setRange(1000, 9999)
        self.year_end = ModernCheckBox("학년말 마감 후 기준 적용")
        tg.addWidget(QLabel("학년도"), 3, 0)
        tg.addWidget(self.year, 3, 1)
        tg.addWidget(self.year_end, 3, 2, 1, 2)
        lay.addWidget(top_card)

        # 2-column grid of structural/contextual check toggles
        grid = QGridLayout()
        grid.setSpacing(8)

        def _make_toggle_card(title: str, desc: str) -> tuple[QFrame, ModernCheckBox]:
            card = QFrame()
            card.setStyleSheet("QFrame { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 9px; }")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(11, 8, 11, 8)
            cl.setSpacing(2)
            chk = ModernCheckBox(title)
            chk.setStyleSheet("font-size: 14px; font-weight: bold;")
            dl = QLabel(desc)
            dl.setWordWrap(True)
            dl.setStyleSheet("color: #465e70; font-size: 13px; padding-left: 30px; border: none; background: transparent;")
            cl.addWidget(chk)
            cl.addWidget(dl)
            return card, chk

        specs = [
            ("chk_rule_officer", "임원 기록의 기간과 소속", "기간과 소속 누락, 날짜 형식, 학기와 학급 내 표기를 확인합니다."),
            ("chk_rule_cross_name", "다른 학생 이름 확인", "기록에 다른 학생의 이름이 들어갔는지 학급 명단과 대조합니다."),
            ("chk_rule_grammar", "조사와 자주 틀리는 표현", "한글 사용자 사전과 별도로 조사, 어미, 비표준어를 확인합니다."),
            ("chk_rule_nominal", "명사형 어미 종결 · 마침표 누락", "따옴표 안의 문장부호를 고려해 비명사형 종결과 마침표 누락 확인"),
            ("chk_rule_forbidden", "기재 금지어 (구조·문맥 패턴)", "대학명·외부기관·수상/등수·상호/URL·부모직업 문맥 결합(교육청 자동 예외)"),
            ("chk_rule_behavior", "행동특성과 누가기록 확인", "부정 행동 표현 감지 시 누가기록 안내 (극복·해결 등 긍정 전환 자동 제외)"),
            ("chk_rule_english", "영문 표기 제한 (교과·기호 예외)", "영어 교과·화학식·수학기호·도서명·허용 단위 외 영문 표기 확인"),
            ("chk_rule_symbols", "특수문자 · 기호 · 이모지 지양", "수학 기호(+×÷=), 도형(○△□), 장식 기호, 화살표, 이모지 검출"),
            ("chk_rule_punct", "괄호·따옴표 짝 · 숨은 공백", "괄호/따옴표 짝 불일치, 제로폭/NBSP 공백, 전각·중복 문장부호 검출"),
            ("chk_rule_bytes", "바이트 초과", "학교급과 학년도별로 적용 가능한 영역만 확인"),
            ("chk_rule_duplicates", "중복 문장 감지", "반복된 표현과 학생 사이에 같은 문장 확인"),
        ]
        for idx, (attr, title, desc) in enumerate(specs):
            card, chk = _make_toggle_card(title, desc)
            setattr(self, attr, chk)
            grid.addWidget(card, idx // 2, idx % 2)
        lay.addLayout(grid, 1)
        self.optional_rules = {}
        extra = QGridLayout()
        for i, (key, title) in enumerate((
            ("check_missing", "빈칸 · 교과 누락 확인"),
            ("check_extended_duplicates", "짧은 공통 문장·4명 이상 반복 문장 추가 비교"),
            ("check_additional_rules", "추가 표기 · 서술 형식 확인"),
            ("check_perspective", "서술 시점 확인"),
            ("check_calendar", "달력 날짜 확인"),
            ("check_attendance", "출결 수치 · 특기사항 대조"),
            ("check_volunteer_records", "봉사 실적 구조 확인 (맞춤법과 별개)"),
            ("check_club_records", "동아리 기재 확인"),
        )):
            self.optional_rules[key] = ModernCheckBox(title)
            extra.addWidget(self.optional_rules[key], i // 2, i % 2)
        self.optional_rules["check_extended_duplicates"].setToolTip(
            "중복 문장 감지와 함께 사용합니다. 공백과 끝 마침표 차이를 제외한 10자 이상 문장과 4명 이상이 공유한 문장도 비교합니다."
        )
        lay.addLayout(extra)
        lay.addWidget(QLabel("학교 자체 분량 기준  ·  글자 수로 확인하며 바이트 한도와 별개입니다."))
        limits = QHBoxLayout()
        self.char_limits = {}
        for key, title in (("subj", "교과"), ("cc", "창체"), ("beh", "행동특성")):
            box = ModernSpinBox()
            box.setRange(0, 999999)
            box.setSpecialValueText("미사용")
            box.setSuffix("자")
            self.char_limits[key] = box
            limits.addWidget(QLabel(title))
            limits.addWidget(box, 1)
        lay.addLayout(limits)
        return w

    def _build_advanced_exceptions_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        self.chk_use_custom_dict = ModernCheckBox("사용자 추가 사전 사용")
        self.chk_use_custom_dict.setFont(QFont("맑은 고딕", 10, QFont.Weight.Bold))
        self.chk_use_custom_dict.toggled.connect(self._sync_custom_dict_enabled)
        lay.addWidget(self.chk_use_custom_dict)

        note = QLabel(
            "학교의 예외 단어나 추가 금지어를 관리할 때만 사용하세요. 기본 점검은 추가 사전 없이도 동작합니다."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #64748b; font-size: 13px;")
        lay.addWidget(note)

        l1 = QLabel("허용할 영문 명사  ·  항상 적용")
        l1.setStyleSheet("font-weight: bold; font-size: 14px;")
        self.ed_allowed_eng = QPlainTextEdit()
        self.ed_allowed_eng.setFixedHeight(64)

        l2 = QLabel("추가 기재 금지어 (위 체크박스를 켠 경우에만 적용)")
        l2.setStyleSheet("font-weight: bold; font-size: 14px;")
        self.ed_extra_forbidden = QPlainTextEdit()
        self.ed_extra_forbidden.setFixedHeight(96)

        l3 = QLabel("추가 맞춤법 예외 단어 (위 체크박스를 켠 경우에만 적용 · 학생명/동아리명/임원기록은 자동 제외)")
        l3.setStyleSheet("font-weight: bold; font-size: 14px;")
        self.ed_whitelist = QPlainTextEdit()

        lay.addWidget(l1)
        lay.addWidget(self.ed_allowed_eng)
        lay.addWidget(l2)
        lay.addWidget(self.ed_extra_forbidden)
        lay.addWidget(l3)
        lay.addWidget(self.ed_whitelist, 1)
        return w

    def _sync_custom_dict_enabled(self, enabled: bool) -> None:
        self.ed_extra_forbidden.setEnabled(enabled)
        self.ed_whitelist.setEnabled(enabled)

    def _load_into_fields(self, settings: AppSettings) -> None:
        self.detail_tab.load(settings)
        idx_lv = self.cmb_school_level.findData(settings.school_level)
        if idx_lv >= 0:
            self.cmb_school_level.setCurrentIndex(idx_lv)
        idx_sep = self.cmb_officer_sep.findData(settings.officer_separator_pref)
        if idx_sep >= 0:
            self.cmb_officer_sep.setCurrentIndex(idx_sep)

        self.chk_excl_volunteer.setChecked(settings.exclude_volunteer_all)
        self.chk_excl_clubs.setChecked(settings.exclude_club_names)
        self.chk_merge_splits.setChecked(settings.merge_split_table_cells)
        self.chk_apply_rules_hwpx.setChecked(settings.apply_selected_rule_issues)

        self.chk_rule_officer.setChecked(settings.check_officer_records)
        self.chk_rule_cross_name.setChecked(settings.check_cross_student_names)
        self.chk_rule_grammar.setChecked(settings.check_korean_grammar_local)
        self.chk_rule_nominal.setChecked(settings.check_nominal_ending)
        self.chk_rule_forbidden.setChecked(settings.check_forbidden_words)
        self.chk_rule_behavior.setChecked(settings.check_negative_behavior)
        self.chk_rule_english.setChecked(settings.check_english_limit)
        self.chk_rule_symbols.setChecked(settings.check_special_chars)
        self.chk_rule_punct.setChecked(settings.check_punctuation_integrity)
        self.chk_rule_bytes.setChecked(settings.check_byte_limit)
        self.chk_rule_duplicates.setChecked(settings.check_duplicates)
        self.year.setValue(settings.school_year)
        self.year_end.setChecked(settings.year_end)
        for key, box in self.optional_rules.items():
            box.setChecked(getattr(settings, key))
        for key, box in self.char_limits.items():
            box.setValue(settings.custom_char_limits.get(key, 0))

        self.chk_use_custom_dict.setChecked(settings.use_custom_dictionaries)
        self.ed_allowed_eng.setPlainText(", ".join(settings.allowed_english_nouns))
        self.ed_extra_forbidden.setPlainText(", ".join(settings.all_forbidden_words()))
        self.ed_whitelist.setPlainText(", ".join(settings.whitelist_words))
        self._sync_custom_dict_enabled(settings.use_custom_dictionaries)

    def _collect_settings(self) -> AppSettings:
        extra_fw_list = _parse_user_word_list(self.ed_extra_forbidden.toPlainText())
        cats = dict(self._orig_settings.forbidden_categories)
        if self.chk_use_custom_dict.isChecked():
            cats = {"사용자 추가 금지어": extra_fw_list}
        return AppSettings(
            **{key: box.isChecked() for key, box in self.optional_rules.items()},
            **self.detail_tab.values(),
            custom_char_limits={k: b.value() for k, b in self.char_limits.items() if b.value()},
            school_year=self.year.value(),
            year_end=self.year_end.isChecked(),
            setup_completed=True,
            use_custom_dictionaries=self.chk_use_custom_dict.isChecked(),
            school_level=str(self.cmb_school_level.currentData() or "high"),
            officer_separator_pref=str(self.cmb_officer_sep.currentData() or "auto"),
            exclude_volunteer_all=self.chk_excl_volunteer.isChecked(),
            exclude_club_names=self.chk_excl_clubs.isChecked(),
            forbidden_categories=cats,
            allowed_english_nouns=_parse_user_word_list(self.ed_allowed_eng.toPlainText()),
            allowed_units=list(self._orig_settings.allowed_units),
            whitelist_words=_parse_user_word_list(self.ed_whitelist.toPlainText()),
            negative_behavior_words=list(self._orig_settings.negative_behavior_words),
            check_nominal_ending=self.chk_rule_nominal.isChecked(),
            check_english_limit=self.chk_rule_english.isChecked(),
            check_special_chars=self.chk_rule_symbols.isChecked(),
            check_negative_behavior=self.chk_rule_behavior.isChecked(),
            check_forbidden_words=self.chk_rule_forbidden.isChecked(),
            check_officer_records=self.chk_rule_officer.isChecked(),
            check_cross_student_names=self.chk_rule_cross_name.isChecked(),
            check_korean_grammar_local=self.chk_rule_grammar.isChecked(),
            check_byte_limit=self.chk_rule_bytes.isChecked(),
            check_duplicates=self.chk_rule_duplicates.isChecked(),
            check_punctuation_integrity=self.chk_rule_punct.isChecked(),
            merge_split_table_cells=self.chk_merge_splits.isChecked(),
            apply_selected_rule_issues=self.chk_apply_rules_hwpx.isChecked(),
        )

    def _reset_to_defaults(self) -> None:
        self._orig_settings = AppSettings.defaults(setup_completed=True)
        self._load_into_fields(self._orig_settings)

    def _on_save(self) -> None:
        try:
            self.result_settings = self._collect_settings()
            save_app_settings(self.result_settings)
        except ValueError as exc:
            self.tabs.setCurrentWidget(self.detail_tab)
            QMessageBox.warning(self, "세부 설정 확인", str(exc))
            return
        except OSError as exc:
            QMessageBox.warning(self, "설정 저장 실패", str(exc))
            return
        self.accept()


# ======================================================================
# Drag-and-Drop Widgets
# ======================================================================
class DropZoneCard(QFrame):
    """File picker and drop target for the empty queue."""

    files_dropped = Signal(list)
    clicked = Signal()

    _IDLE_STYLE = (
        "QFrame#dropZone { background: #f5fbfa; border: 1px dashed #80bab5; border-radius: 10px; }"
        "QFrame#dropZone:hover, QFrame#dropZone:focus { background: #eaf8f5; border-color: #006D65; }"
    )
    _HOVER_STYLE = (
        "QFrame#dropZone { background: #E4F5F1; border: 2px solid #006D65; border-radius: 10px; }"
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("종합일람표 파일 선택")
        self.setStyleSheet(self._IDLE_STYLE)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(5)
        main_lbl = QLabel("점검할 파일이나 폴더를 끌어다 놓으세요")
        main_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_lbl.setStyleSheet("color: #133643; font-size: 20px; font-weight: bold;")
        sub_lbl = QLabel("여기를 눌러 종합일람표를 직접 선택할 수도 있습니다.")
        sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_lbl.setStyleSheet("color: #435f6c; font-size: 15px;")
        layout.addWidget(main_lbl)
        layout.addWidget(sub_lbl)
        self._headline = main_lbl
        self._subhead = sub_lbl

    def resizeEvent(self, event):
        super().resizeEvent(event)
        height = event.size().height()
        self._subhead.setVisible(height >= 86)
        self._art_height = min(100, max(0, (height - 105) // 2)) if height >= 172 else 0
        reserve = self._art_height + 14 if self._art_height else 0
        self.layout().setContentsMargins(12, 6 + reserve, 12, 6)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        h = getattr(self, "_art_height", 0)
        if not h or self._headline.y() < h + 10:
            return
        with QPainter(self) as painter:
            draw_inbox(painter, QRectF((self.width() - h * 1.46) / 2, self._headline.y() - h - 12, h * 1.46, h))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)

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
        self.files_dropped.emit(raw)
        event.acceptProposedAction()


class DropFileListWidget(QListWidget):
    files_dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setAlternatingRowColors(False)
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.setMinimumHeight(54)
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
        self.files_dropped.emit(raw)
        event.acceptProposedAction()


# ======================================================================
# Background Workers (Defensive Exception Isolation + Full PID Cleanup)
# ======================================================================
class ScanWorkerThread(QThread):
    """Scan a batch with separate local-only handling and cooperative cancellation."""

    progress_changed = Signal(int, str)
    preview_ready = Signal(object)
    all_scanned = Signal(list, list)

    def __init__(
        self, files: list[Path], options: CheckOptions, *, local_only: bool = False, parallel: bool = False,
        previous_f8: F8Snapshot | None = None,
    ) -> None:
        super().__init__()
        self.files = files
        self.options = options
        self.local_only = local_only
        self.parallel = parallel
        self.previous_f8 = previous_f8
        self.cancel_event = threading.Event()
        self._preview_cancel = threading.Event()
        self._preview_lock = threading.Lock()
        self._preview: ScanResult | None = None
        self.preview_adopted = False
        self.outcome: tuple[list[ScanResult], list[tuple[str, str]]] = ([], [])

    def request_cancel(self) -> None:
        self.cancel_event.set()
        self._preview_cancel.set()

    def _prepare_preview(self, path: Path) -> None:
        """Overlap the local scan with COM startup, never with another Kiwi pass."""
        if self._preview_cancel.is_set():
            return
        result = scan_document_pipeline(
            source_path=path, options=deepcopy(self.options), engine=LocalOnlyEngine(),
            progress_cb=None, cancel_event=self._preview_cancel,
        )
        if result.cancelled or self._preview_cancel.is_set():
            cleanup_scan_temp(result)
            return
        with self._preview_lock:
            self._preview = result
        self.preview_ready.emit(result)

    @staticmethod
    def _unchanged(scan: ScanResult) -> bool:
        try:
            return bool(scan.source_sha256) and sha256_file(scan.source_path) == scan.source_sha256
        except OSError:
            return False

    def take_preview(self) -> ScanResult | None:
        """Transfer the local copy to the GUI before asking the COM worker to stop."""
        with self._preview_lock:
            preview = self._preview
            if preview is None or self.cancel_event.is_set():
                return None
            if not self._unchanged(preview):
                raise ValueError("원본이 변경되었거나 읽을 수 없어 현재 결과를 사용할 수 없습니다. 다시 분석하세요.")
            self.preview_adopted = True
            self.cancel_event.set()
            return preview

    def _finish_preview(self, scans: list[ScanResult], failures: list[tuple[str, str]]) -> None:
        with self._preview_lock:
            preview, self._preview = self._preview, None
        if preview is None:
            return
        if self.preview_adopted:
            # The user may already be editing these findings in the GUI.
            for late in scans:
                if late is not preview:
                    cleanup_scan_temp(late)
            scans[:] = [preview]
            failures.clear()
            return
        if self.cancel_event.is_set() or scans:
            cleanup_scan_temp(preview)
            return
        # The detected engine was local-only, or Hancom failed before returning.
        if not self._unchanged(preview):
            cleanup_scan_temp(preview)
            failures[:] = [(str(preview.source_path), "원본이 변경되었거나 읽을 수 없습니다. 다시 분석하세요.")]
            return
        if failures:
            preview.warnings.append(f"한글 검사 실패로 로컬 결과만 표시합니다. {failures[0][1]}")
            failures.clear()
        scans.append(preview)

    def run(self) -> None:
        total = len(self.files)
        results: list[ScanResult | None] = [None] * total
        errors: list[tuple[str, str] | None] = [None] * total
        percentages = [0] * total
        progress_lock = threading.Lock()
        shared_engine: EngineLike | None = None
        startup_error = ""

        def use_local(path: Path) -> bool:
            return self.local_only or path.suffix.lower() in READ_ONLY

        def process(indices: list[int]) -> None:
            nonlocal shared_engine, startup_error
            for idx in indices:
                if self.cancel_event.is_set():
                    break
                path = self.files[idx]

                def progress(pct: int, msg: str, pos: int = idx) -> None:
                    with progress_lock:
                        if self.cancel_event.is_set():
                            return
                        percentages[pos] = max(percentages[pos], min(pct, 100))
                        self.progress_changed.emit(
                            sum(percentages) // total, f"[{pos + 1}/{total}] {self.files[pos].name} — {msg}",
                        )

                try:
                    if self.local_only and path.suffix.lower() == ".hwp":
                        raise ValueError("HWP는 한글로 변환해야 합니다. HWPX 사본을 사용하거나 로컬 전용을 해제하세요.")
                    if not use_local(path) and shared_engine is None:
                        if startup_error:
                            errors[idx] = str(path), startup_error
                            continue
                        if total == 1 and path.suffix.lower() == ".hwpx":
                            progress(1, "한글 준비와 로컬 점검을 함께 시작합니다.")
                            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-review") as pool:
                                local = pool.submit(self._prepare_preview, path)
                                shared_engine = create_best_engine(self.options)
                                if isinstance(shared_engine, IsolatedHancomEngine):
                                    shared_engine.capture_f8 = True
                                    shared_engine.previous_f8 = self.previous_f8
                                try:
                                    local.result()
                                except Exception:
                                    if isinstance(shared_engine, LocalOnlyEngine):
                                        raise
                            if isinstance(shared_engine, LocalOnlyEngine):
                                break  # Reuse the local preview.
                        else:
                            shared_engine = create_best_engine(self.options)
                    if self.cancel_event.is_set():
                        break
                    scan = scan_document_pipeline(
                        source_path=path,
                        options=deepcopy(self.options),
                        progress_cb=progress,
                        cancel_event=self.cancel_event,
                        engine=LocalOnlyEngine() if use_local(path) else shared_engine,
                    )
                    results[idx] = scan
                    if scan.cancelled:
                        self.request_cancel()
                        break
                    if (total == 1 and path.suffix.lower() == ".hwpx" and not self.local_only
                            and isinstance(shared_engine, IsolatedHancomEngine) and not self.cancel_event.is_set()):
                        if not scan.warnings:
                            scan.f8_snapshot = shared_engine.f8_snapshot
                        if shared_engine.reused_slices:
                            scan.engine_mode += (
                                f" · 한글 {shared_engine.f8_total}구간 중 "
                                f"{shared_engine.reused_slices}구간 이전 결과 사용"
                            )
                    progress(100, "분석 완료")
                except Exception as exc:
                    if self.cancel_event.is_set():
                        break
                    error = f"{type(exc).__name__}: {exc}"
                    errors[idx] = str(path), error
                    if not use_local(path) and shared_engine is None:
                        startup_error = error
                    progress(100, "분석 실패")

        # Only this QThread creates, uses and closes the Hancom instance. Each
        # local file belongs to one queue. PDF documents stay on a single thread.
        main: list[int] = []
        lanes: tuple[list[int], list[int]] = ([], [])
        has_pdf = any(path.suffix.lower() == ".pdf" for path in self.files)
        for index, path in enumerate(self.files):
            if total < 2 or not self.parallel or not use_local(path):
                main.append(index)
            elif has_pdf:
                lanes[0 if path.suffix.lower() == ".pdf" else 1].append(index)
            else:
                min(lanes, key=len).append(index)
        try:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="local-batch") as pool:
                pending = [pool.submit(process, lane) for lane in lanes if lane]
                process(main)
                for future in pending:
                    future.result()
        except Exception as exc:
            for idx in range(total):
                if not results[idx] and not errors[idx]:
                    errors[idx] = str(self.files[idx]), f"{type(exc).__name__}: {exc}"
        finally:
            if shared_engine is not None:
                try:
                    shared_engine.close()
                except Exception:
                    pass
            scans = [scan for scan in results if scan is not None]
            failures = [error for error in errors if error is not None]
            self._finish_preview(scans, failures)
            self.previous_f8 = None
            if self.cancel_event.is_set():
                for scan in scans:
                    scan.f8_snapshot = None
            self.outcome = scans, failures
            self.all_scanned.emit(*self.outcome)


class ApplyWorkerThread(QThread):
    """Apply selected findings to a separate copy and report each file independently."""

    progress_changed = Signal(int, str)
    file_done = Signal(int, object)
    file_failed = Signal(int, str, str)
    file_readonly = Signal(int, str)
    all_applied = Signal(list, int, str)

    def __init__(self, scans: list[ScanResult], options: CheckOptions) -> None:
        super().__init__()
        self.scans = scans
        self.options = options
        self.cancel_event = threading.Event()
        self.outcome: tuple[list[CheckResult], int, str] = ([], 0, "")

    def request_cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        results: list[CheckResult] = []
        fail_count = 0
        fatal_error = ""
        total = len(self.scans)

        try:
            for row_idx, scan in enumerate(self.scans):
                if scan.read_only_reason:
                    self.file_readonly.emit(row_idx, scan.read_only_reason)
                    continue
                if self.cancel_event.is_set() or scan.cancelled:
                    self.file_failed.emit(row_idx, scan.source_path.name, "취소됨")
                    continue
                num = row_idx + 1

                def on_prog(pct: int, msg: str, _num: int = num, _name: str = scan.source_path.name) -> None:
                    overall = int(((_num - 1) * 100 + pct) / max(1, total))
                    self.progress_changed.emit(overall, f"[{_num}/{total}] {_name} — {msg}")

                try:
                    res = apply_scan_result(
                        scan,
                        options=self.options,
                        progress_cb=on_prog,
                        cancel_event=self.cancel_event,
                    )
                    results.append(res)
                    self.file_done.emit(row_idx, res)
                except Exception as exc:
                    if self.cancel_event.is_set():
                        self.file_failed.emit(row_idx, scan.source_path.name, "취소됨")
                        continue
                    fail_count += 1
                    self.file_failed.emit(row_idx, scan.source_path.name, f"{type(exc).__name__}: {exc}")
        except Exception as exc:
            fatal_error = f"결과 생성 오류: {type(exc).__name__}: {exc}"
            fail_count = max(fail_count, total - len(results))
        finally:
            self.outcome = results, fail_count, fatal_error
            self.all_applied.emit(*self.outcome)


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
        self.setWindowTitle(f"학교생활기록부 오탈자 · 기재요령 점검기 v{__version__}  ·  UI 2")
        self.setWindowIcon(application_icon())
        # Leave room for the taskbar and the Windows frame at high DPI.
        available = self.screen().availableGeometry().size() - QSize(24, 48)
        self.setMinimumSize(940, max(550, min(680, available.height())))
        self.resize(QSize(1220, 840).boundedTo(available))

        # Clean up any leftover temp copies from prior crashed sessions (student PII protection)
        cleanup_stale_scan_temps()

        self._settings: AppSettings = load_app_settings()
        self._skip_initial_setup = skip_initial_setup
        self._files: list[Path] = []
        self._scans: list[ScanResult] = []
        self._index = ReviewIndex([])
        self._memory = ReviewMemory()
        self._visible_ids: set[int] = set()
        self._row_messages: dict[int, str] = {}
        self._closing = False
        self._scan_options: CheckOptions | None = None
        self._batch_cancelled = False
        self._working = False
        self._review_rows: list[tuple[ScanResult, SpellIssue]] = []
        self._all_local_rules: list[tuple[str, str, LocalRuleIssue]] = []
        self._visible_rule_rows: list[tuple[str, str, LocalRuleIssue]] = []
        self._all_officer_records: list[tuple[str, str, OfficerRecord]] = []
        self._visible_officers: list[tuple[str, str, OfficerRecord]] = []
        self._tables_dirty = False
        self._row_results: dict[int, CheckResult] = {}
        self._last_results: list[CheckResult] = []
        self._scan_worker: ScanWorkerThread | None = None
        self._apply_worker: ApplyWorkerThread | None = None
        self._populating_table = False
        self._populating_rule_table = False

        self._build_ui()
        self.review_views.currentChanged.connect(self._render_review_tables)
        self.review_views.currentChanged.connect(self._update_statistics)
        self.tabs.currentChanged.connect(self._render_review_tables)
        self._refresh_rules_summary()
        self._refresh_file_count()
        if initial_files:
            self._add_files(initial_files)

    def _busy(self) -> bool:
        # Keep the worker alive until its finished event has reached the GUI,
        # including the short interval after run() has returned.
        return self._scan_worker is not None or self._apply_worker is not None

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._closing and self.isVisible() and not self._confirm_drop_drafts("점검기를 종료할까요?"):
            event.ignore()
            return
        worker = self._scan_worker or self._apply_worker
        if worker is not None:
            event.ignore()
            self._closing = True
            worker.request_cancel()
            self.status_lbl.setText("작업을 중단하고 임시 사본을 정리한 후 종료합니다.")
            self.setEnabled(False)
            return
        self._cleanup_all_scans()
        super().closeEvent(event)

    @Slot()
    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if worker is None or worker not in (self._scan_worker, self._apply_worker):
            return
        worker.wait()  # Synchronize native thread cleanup only after QThread.finished.
        worker.deleteLater()
        if worker is self._scan_worker:
            self._scan_worker = None
            self._hide_preview()
            if worker.preview_adopted:
                # Preserve any decisions already made while Hancom was closing.
                if not self._closing:
                    self._set_busy(False, active_tab=1)
                    self._refresh_file_count()
                    self.btn_apply.setEnabled(any(not scan.read_only_reason for scan in self._scans))
                    self._on_progress(100, "로컬 점검 결과를 검토 중입니다. 한글 검사를 종료했습니다.")
            else:
                self._on_all_scanned(*worker.outcome, cancelled=worker.cancel_event.is_set())
        else:
            self._apply_worker = None
            self._on_all_applied(*worker.outcome)
        if self._closing:
            self.close()

    @Slot()
    def _shutdown(self) -> None:
        """Handle application quit even when Qt bypasses the window close event."""
        self._closing = True
        worker = self._scan_worker or self._apply_worker
        if worker is not None:
            worker.request_cancel()
            worker.wait()
            if worker is self._scan_worker:
                self._scans = worker.outcome[0]
            self._scan_worker = self._apply_worker = None
        self._cleanup_all_scans()

    def _cleanup_all_scans(self) -> None:
        for sr in self._scans:
            sr.f8_snapshot = None
            cleanup_scan_temp(sr)
        self._scans = []

    def _set_busy(self, busy: bool, active_tab: int) -> None:
        """Lock interactive tabs and controls while Stage 1 or Stage 2 worker is running."""
        self._working = busy
        for idx in range(self.tabs.count()):
            self.tabs.setTabEnabled(idx, True if not busy else (idx == active_tab))
        self.btn_settings.setEnabled(not busy)
        self.env_lbl.setEnabled(not busy)
        self.btn_finish.setEnabled(not busy)
        self.btn_back_input.setEnabled(not busy)
        for widget in self._input_controls:
            widget.setEnabled(not busy)
        self.btn_stop_apply.setEnabled(busy and active_tab == 2)
        self.btn_stop_apply.setVisible(busy and active_tab == 2)
        self.btn_stop.setVisible(busy and active_tab == 0)
        self._review_layout()

    def _build_ui(self) -> None:
        self.setStyleSheet(SHEET)
        root = QWidget()
        self.setCentralWidget(root)
        main_layout = QVBoxLayout(root)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("header")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(19, 11, 18, 11)
        h_layout.setSpacing(7)
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(QSize(35, 35), self.devicePixelRatioF()))
        h_layout.addWidget(logo)
        title = QLabel("학교생활기록부 점검기")
        self.brand_title = title
        title.setObjectName("brand")
        h_layout.addWidget(title)
        h_layout.addStretch()

        self.tabs = QTabWidget()
        self.tabs.tabBar().hide()
        self.steps = []
        self.step_lines = []
        for i, (label, build) in enumerate((
            ("1   파일과 기준", self._build_tab1_input),
            ("2   검토", self._build_tab2_review),
            ("3   결과", self._build_tab3_results),
        )):
            self.tabs.addTab(build(), label)
            if i:
                line = QFrame()
                line.setObjectName("stepLine")
                line.setFixedSize(20, 1)
                self.step_lines.append(line)
                h_layout.addWidget(line)
            step = self._nav_link(" " + label.split(maxsplit=1)[1], "stageLink")
            step.setAccessibleName(label)
            step.setIcon(step_icon(i + 1))
            step.setIconSize(QSize(24, 24))
            step.clicked.connect(lambda _, index=i: self.tabs.setCurrentIndex(index))
            h_layout.addWidget(step)
            self.steps.append(step)
        h_layout.addStretch()

        self.env_lbl = QPushButton("한글 진단")
        self.env_lbl.setObjectName("plainBtn")
        self.env_lbl.setToolTip("한컴오피스 환경과 COM 연결을 진단합니다.")
        self.env_lbl.clicked.connect(self._open_env_diagnostics)
        self.btn_settings = QPushButton("점검 규칙 설정")
        self.btn_settings.setIcon(icon("settings"))
        self.btn_settings.setObjectName("settingsBtn")
        self.btn_settings.setAccessibleName("점검 규칙 설정")
        self.btn_settings.clicked.connect(self._open_settings_dialog)
        help_button = QPushButton("사용 안내")
        self.help_button = help_button
        help_button.setAccessibleName("사용 안내")
        help_button.setObjectName("plainBtn")
        help_button.setIcon(icon("help", "#536879"))
        help_button.setShortcut("F1")
        help_button.setToolTip("사용 안내 (F1)")
        help_button.clicked.connect(self._show_help)
        self.contact_button = QPushButton("문의")
        self.contact_button.setObjectName("plainBtn")
        self.contact_button.setIcon(icon("mail", "#536879"))
        self.contact_button.setToolTip("이메일과 GitHub 문의처 보기")
        self.contact_button.clicked.connect(self._show_contact)
        self.btn_finish = QPushButton("검토 종료")
        self.btn_finish.setObjectName("subtleBtn")
        self.btn_finish.clicked.connect(self._finish_session)
        for button in (self.env_lbl, self.btn_settings, help_button, self.contact_button, self.btn_finish):
            h_layout.addWidget(button)
        main_layout.addWidget(header)
        body = QVBoxLayout()
        body.setContentsMargins(15, 12, 15, 11)
        body.addWidget(self.tabs)
        main_layout.addLayout(body, 1)

        # Slim Bottom Status & Progress Strip
        footer = QFrame()
        footer.setObjectName("actionBar")
        f_layout = QVBoxLayout(footer)
        f_layout.setContentsMargins(14, 8, 14, 9)
        f_layout.setSpacing(6)

        status_row = QHBoxLayout()
        self.status_lbl = QLabel()
        self.status_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.status_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_lbl.setStyleSheet("color: #334155; font-size: 14px; border: none; background: transparent;")
        self.btn_failure_details = QPushButton("분석 실패 내역")
        self.btn_failure_details.clicked.connect(self._show_scope)
        self.btn_failure_details.hide()
        self.pct_lbl = QLabel("0%")
        self.pct_lbl.setStyleSheet("color: #006d65; font-size: 14px; font-weight: bold; border: none; background: transparent;")
        status_row.addWidget(self.status_lbl, 1)
        status_row.addWidget(self.btn_failure_details)
        status_row.addWidget(self.pct_lbl)
        f_layout.addLayout(status_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(7)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        f_layout.addWidget(self.progress_bar)
        main_layout.addWidget(footer)
        self.footer = footer
        self.tabs.currentChanged.connect(self._review_layout)

        self._review_layout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "help_button"):
            width = event.size().width()
            compact = width < 1220
            self.brand_title.setText("생기부 점검기" if compact else "학교생활기록부 점검기")
            help_label = "" if compact else "사용 안내"
            if self.help_button.text() != help_label:
                # Qt resets a button's shortcut when its text changes.
                self.help_button.setText(help_label)
                self.help_button.setShortcut("F1")
            narrow = width < 1090
            self.steps[0].setText(" 파일" if width < 1010 else " 파일과 기준")
            self.btn_settings.setText("규칙 설정" if narrow else "점검 규칙 설정")
            for line in self.step_lines:
                line.setVisible(not narrow)
            self.review_search.setPlaceholderText("학생·표현 검색" if compact else "번호, 이름, 과목, 표현 검색")

    @staticmethod
    def _nav_link(title, style):
        button = QPushButton(title)
        button.setObjectName(style)
        button.setCheckable(True)
        button.setAutoExclusive(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _review_layout(self):
        active = self.tabs.currentIndex()
        for i, step in enumerate(self.steps):
            available = (True, bool(self._scans), self.result_table.rowCount() > 0)[i]
            step.setEnabled(self.tabs.isTabEnabled(i) and (available or i == active))
            step.setChecked(active == i)
        self.btn_finish.setVisible(bool(self._files or self._scans))
        busy = self._working
        self.pct_lbl.setVisible(busy)
        self.progress_bar.setVisible(busy)
        self.footer.setVisible(busy or (active == 0 and bool(self.status_lbl.text())))

    # ------------------------------------------------------------------
    # TAB 1: Streamlined File Input + Essential Options Only
    # ------------------------------------------------------------------
    def _build_tab1_input(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(2, 2, 2, 2)
        page_layout.setSpacing(12)
        # Keep the main action within reach even with every option expanded.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        form_page = QWidget()
        scroll.setWidget(form_page)
        page_layout.addWidget(scroll, 1)
        layout = QVBoxLayout(form_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        title_style = "color: #142B3B; font-weight: bold; font-size: 18px;"
        hint_style = "color: #465e70; font-size: 14px;"

        queue_card = QFrame()
        queue_card.setObjectName("card")
        queue = QVBoxLayout(queue_card)
        queue.setContentsMargins(20, 14, 20, 14)
        queue.setSpacing(13)
        layout.addWidget(queue_card, 1)
        q_row = QHBoxLayout()
        self.file_count_lbl = QLabel("대기 파일 0개")
        self.file_count_lbl.setStyleSheet(title_style)
        q_row.addWidget(self.file_count_lbl)
        q_row.addStretch()
        btn_add_file = QPushButton("파일 추가")
        btn_add_file.setIcon(icon("file-add", "#ffffff"))
        btn_add_file.clicked.connect(self._browse_files)
        btn_add_dir = QPushButton("폴더 추가")
        btn_add_dir.setIcon(icon("folder"))
        btn_add_dir.clicked.connect(self._browse_folder)
        self.btn_remove_files = QPushButton("선택 제거")
        self.btn_remove_files.setToolTip("선택한 파일을 대기 목록에서만 제거합니다.")
        self.btn_remove_files.clicked.connect(self._remove_selected)
        self.btn_clear_files = QPushButton("전체 비우기")
        self.btn_clear_files.clicked.connect(self._clear_files)
        for button in (btn_add_file, btn_add_dir, self.btn_remove_files, self.btn_clear_files):
            button.setObjectName("addFile" if button == btn_add_file else "subtleBtn")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            q_row.addWidget(button)
        queue.addLayout(q_row)

        self.drop_zone = DropZoneCard()
        self.drop_zone.clicked.connect(self._browse_files)
        self.drop_zone.files_dropped.connect(self._add_files)
        queue.addWidget(self.drop_zone, 1)
        self.file_list = DropFileListWidget()
        self.file_list.setAccessibleName("점검할 파일 목록")
        self.file_list.files_dropped.connect(self._add_files)
        queue.addWidget(self.file_list, 1)

        self.preview_card = QFrame()
        self.preview_card.setObjectName("localPreview")
        self.preview_card.setStyleSheet(
            "QFrame#localPreview { background: #E4F5F1; border: 1px solid #B8DCD6; border-radius: 8px; }"
        )
        preview_row = QHBoxLayout(self.preview_card)
        preview_row.setContentsMargins(14, 8, 14, 8)
        preview_row.setSpacing(10)
        self.preview_summary = QLabel()
        self.preview_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_summary.setWordWrap(True)
        self.preview_summary.setStyleSheet("font-size: 14px; color: #0B4846;")
        self.preview_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        preview_row.addWidget(self.preview_summary, 1)
        self._preview_scan: ScanResult | None = None
        self.btn_preview_details = QPushButton("먼저 보기")
        self.btn_preview_details.setCheckable(True)
        self.btn_preview_details.setToolTip("한글 검사를 계속하면서 로컬 지적과 원문을 읽습니다.")
        self.btn_preview_details.toggled.connect(self._toggle_preview_details)
        preview_row.addWidget(self.btn_preview_details)
        self.btn_use_preview = QPushButton("한글 중단 · 현재 결과로 검토")
        self.btn_use_preview.setToolTip("추가 한글 검사를 중지하고 지금 준비된 로컬 결과로 검토를 시작합니다.")
        self.btn_use_preview.clicked.connect(self._use_preview)
        preview_row.addWidget(self.btn_use_preview)
        self.preview_card.hide()
        queue.addWidget(self.preview_card)
        self.preview_details = QPlainTextEdit()
        self.preview_details.setReadOnly(True)
        self.preview_details.setAccessibleName("로컬 지적 먼저 보기 · 읽기 전용")
        self.preview_details.hide()
        queue.addWidget(self.preview_details, 1)

        formats = QHBoxLayout()
        formats.setSpacing(8)
        for kind, info, ink, paper in (
            ("HWPX", "수정표시 사본", "#006d65", "#e3f5f0"),
            ("HWP", "한글 변환 필요", "#325994", "#eaf1fc"),
            ("XLSX · XLSM · PDF", "검토와 보고서 전용", "#465e70", "#edf2f6"),
        ):
            badge = QLabel(kind)
            badge.setStyleSheet(f"background:{paper}; color:{ink}; padding:3px 8px; border-radius:5px; "
                                "font-size:13px; font-weight:bold;")
            formats.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
            legend = QLabel(info)
            legend.setStyleSheet(hint_style)
            formats.addWidget(legend, 0, Qt.AlignmentFlag.AlignVCenter)
            formats.addSpacing(17)
        formats.addStretch()
        queue.addLayout(formats)

        self.input_options = QFrame()
        self.input_options.setObjectName("card")
        options = QVBoxLayout(self.input_options)
        options.setContentsMargins(20, 15, 20, 15)
        options.setSpacing(11)
        layout.addWidget(self.input_options)
        heading = QHBoxLayout()
        criteria = QLabel("이번 점검 기준")
        criteria.setStyleSheet(title_style)
        self.rules_summary_lbl = QLabel()
        self.rules_summary_lbl.setStyleSheet(hint_style)
        heading.addWidget(criteria)
        heading.addStretch()
        heading.addWidget(self.rules_summary_lbl)
        options.addLayout(heading)

        profile = QGridLayout()
        profile.setHorizontalSpacing(16)
        profile.setVerticalSpacing(5)
        self.level_combo = ModernComboBox()
        for level, title in LEVEL_NAMES.items():
            self.level_combo.addItem(title + "학교", level)
        self.year_spin = ModernSpinBox()
        self.year_spin.setRange(1000, 9999)
        self.year_spin.setSuffix("학년도")
        self.phase_combo = ModernComboBox()
        self.phase_combo.addItem("작성 중", False)
        self.phase_combo.addItem("학년말 마감 후", True)
        for col, (title, field) in enumerate((
            ("학교급", self.level_combo), ("학년도", self.year_spin), ("작성 시점", self.phase_combo),
        )):
            label = QLabel(title)
            label.setStyleSheet("color: #243c4e; font-size: 14px; font-weight: 500;")
            label.setBuddy(field)
            field.setAccessibleName(title)
            field.setMinimumHeight(34)
            profile.addWidget(label, 0, col)
            profile.addWidget(field, 1, col)
            profile.setColumnStretch(col, 1)
        self.chk_local_only = ModernCheckBox("로컬 전용 · 한글 실행 안 함")
        self.chk_local_only.setToolTip("한글 맞춤법 검사를 생략합니다. HWP는 한글에서 HWPX로 변환한 뒤 추가하세요.")
        self.chk_local_only.toggled.connect(self._refresh_file_count)
        profile.addWidget(self.chk_local_only, 1, 3)
        options.addLayout(profile)
        self.engine_hint = QLabel()
        self.engine_hint.setWordWrap(True)
        self.engine_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.engine_hint.setStyleSheet(hint_style)
        options.addWidget(self.engine_hint)

        settings_row = QHBoxLayout()
        self.btn_input_options = QPushButton("검사·저장 옵션 펼치기")
        self.btn_input_options.setIcon(icon("options"))
        self.btn_input_options.setCheckable(True)
        self.btn_input_options.setObjectName("subtleBtn")
        self.btn_input_options.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        settings_row.addWidget(self.btn_input_options)
        self.input_summary = QLabel()
        self.input_summary.setStyleSheet("color: #17635e; font-size: 14px;")
        self.input_summary.setWordWrap(True)
        settings_row.addSpacing(4)
        settings_row.addWidget(self.input_summary, 1)
        settings_row.addStretch()
        options.addLayout(settings_row)

        advanced = QWidget()
        advanced.hide()
        options.addWidget(advanced)
        form = QGridLayout(advanced)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        self.spacing_combo = ModernComboBox()
        self.spacing_combo.addItem("생기부 유연 맞춤", SpacingPolicy.SCHOOL_RELAXED.value)
        self.spacing_combo.addItem("표준 검사", SpacingPolicy.STANDARD.value)
        self.spacing_combo.setToolTip("유연 맞춤은 오탈자·연속 공백·조사 위주로, 표준 검사는 단순 띄어쓰기와 문체 권고까지 보여줍니다.")
        self.mode_combo = ModernComboBox()
        self.mode_combo.addItem("수정표시와 메모", MarkMode.HYBRID.value)
        self.mode_combo.addItem("형광펜과 메모만", MarkMode.HIGHLIGHT_MEMO.value)
        self.mode_combo.setToolTip("수정표시는 교정어가 있으면 변경 내용을 추적합니다. 교정어가 없으면 원문에 메모를 남깁니다.")
        self.mode_combo.currentIndexChanged.connect(self._update_selected_summary)
        for col, (title, field) in enumerate((("띄어쓰기 기준", self.spacing_combo), ("한글 표시 방식", self.mode_combo))):
            label = QLabel(title)
            label.setBuddy(field)
            field.setAccessibleName(title)
            form.addWidget(label, 0, col * 2)
            form.addWidget(field, 0, col * 2 + 1)

        self.out_dir_edit = QLineEdit()
        self.out_dir_edit.setAccessibleName("결과 저장 폴더")
        self.out_dir_edit.setPlaceholderText("비워 두면 원본 파일과 같은 폴더에 저장합니다.")
        self.out_dir_edit.setClearButtonEnabled(True)
        btn_out_dir = QPushButton("폴더 지정")
        btn_out_dir.setIcon(icon("folder"))
        btn_out_dir.setObjectName("subtleBtn")
        btn_out_dir.clicked.connect(self._browse_out_dir)
        self.chk_xlsx = ModernCheckBox("엑셀 보고서 함께 저장")
        self.chk_xlsx.setChecked(True)
        folder = QLabel("결과 저장 폴더")
        folder.setBuddy(self.out_dir_edit)
        form.addWidget(folder, 1, 0)
        form.addWidget(self.out_dir_edit, 1, 1)
        form.addWidget(btn_out_dir, 1, 2)
        form.addWidget(self.chk_xlsx, 1, 3)
        self.btn_input_options.toggled.connect(advanced.setVisible)
        for signal in (
            self.btn_input_options.toggled, self.spacing_combo.currentIndexChanged,
            self.mode_combo.currentIndexChanged, self.out_dir_edit.textChanged, self.chk_xlsx.toggled,
        ):
            signal.connect(self._update_input_summary)
        self._input_controls = (
            self.drop_zone, self.file_list, btn_add_dir, btn_add_file, self.btn_remove_files,
            self.btn_clear_files, self.input_options,
        )

        action = QHBoxLayout()
        action.setSpacing(10)
        shield = QLabel()
        shield.setPixmap(icon("protection").pixmap(QSize(20, 20), self.devicePixelRatioF()))
        action.addWidget(shield)
        privacy = QLabel("이 PC에서만 점검하며 원본 파일은 그대로 유지합니다.")
        privacy.setStyleSheet(hint_style)
        action.addWidget(privacy)
        action.addStretch()
        self.btn_scan = QPushButton("분석 시작")
        self.btn_scan.setIcon(icon("scan", "#ffffff"))
        self.btn_scan.setObjectName("primaryBtn")
        self.btn_scan.setMinimumSize(165, 44)
        self.btn_scan.setStyleSheet("font-size: 16px;")
        self.btn_scan.setIconSize(QSize(20, 20))
        self.btn_scan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_scan.clicked.connect(self._start_scan)
        self.btn_stop = QPushButton("분석 중단")
        self.btn_stop.hide()
        self.btn_stop.setIcon(icon("stop", "#ad2838"))
        self.btn_stop.setObjectName("stopBtn")
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_scan)
        action.addWidget(self.btn_stop)
        action.addWidget(self.btn_scan)
        page_layout.addLayout(action)
        return page

    def _update_input_summary(self) -> None:
        expanded = self.btn_input_options.isChecked()
        self.btn_input_options.setText("검사·저장 옵션 접기" if expanded else "검사·저장 옵션 펼치기")
        read_only = bool(self._files) and all(p.suffix.lower() in READ_ONLY for p in self._files)
        self.input_summary.setVisible(read_only or not expanded)
        if read_only:
            self.input_summary.setText(
                "한글 표시와 사본 저장 옵션은 엑셀·PDF에 적용되지 않습니다."
                if expanded else "검토 전용   ·   분석 후 검토 화면에서 목록을 저장하거나 인쇄하세요."
            )
            self.input_summary.setToolTip("")
            return
        target = self.out_dir_edit.text().strip()
        self.input_summary.setText("   ·   ".join((
            self.spacing_combo.currentText(), self.mode_combo.currentText(),
            "엑셀 보고서 포함" if self.chk_xlsx.isChecked() else "엑셀 보고서 제외",
            "지정 폴더에 저장" if target else "원본 폴더에 저장",
        )))
        self.input_summary.setToolTip(target)

    # ------------------------------------------------------------------
    # TAB 2: Student, duplicate and table views over the same review decisions.
    # ------------------------------------------------------------------
    def _build_tab2_review(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(7)

        # Per-file scope, warnings and cancellation details.
        self.partial_banner = QPushButton("파일별 분석 범위 보기")
        self.partial_banner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.partial_banner.clicked.connect(self._show_scope)
        self.partial_banner.setVisible(False)
        summary = QHBoxLayout()
        summary.setSpacing(10)
        self.progress_count = QLabel()
        self.progress_count.setStyleSheet("font-size: 13px; font-weight: bold; color: #29486b;")
        self.review_progress = QProgressBar()
        self.review_progress.setAccessibleName("현재 필터의 확인 진행률")
        self.review_progress.setFixedSize(96, 7)
        self.review_progress.setTextVisible(False)
        summary.addWidget(self.partial_banner, 1)
        summary.addWidget(self.review_progress)
        summary.addWidget(self.progress_count)
        layout.addLayout(summary)

        # Subtle notice banner when PC's Hancom Hangul has a personal user dictionary
        self.udic_banner = QLabel("")
        self.udic_banner.setWordWrap(True)
        self.udic_banner.setObjectName("warning")
        self.udic_banner.setVisible(False)
        layout.addWidget(self.udic_banner)

        # Top KPI Summary Strip
        self.review_totals = QWidget()
        self.review_totals.hide()
        kpi_row = QHBoxLayout(self.review_totals)
        kpi_row.setContentsMargins(0, 0, 0, 0)
        kpi_row.setSpacing(8)
        c_sel, self.kpi_sel_val = _make_kpi_chip("적용 선택", "0건", "#ecfdf5", "#047857", "#a7f3d0")
        c_typo, self.kpi_typo_val = _make_kpi_chip("오탈자 의심", "0건", "#fef2f2", "#dc2626", "#fecaca")
        c_check, self.kpi_review_val = _make_kpi_chip("표기 확인", "0건", "#fffbeb", "#92400e", "#fcd34d")
        c_check.setToolTip("원문과 대조할 후보입니다. 등급에서 ‘표기 확인’을 선택해 모아 볼 수 있습니다. 개별 선택만 반영합니다.")
        c_sp, self.kpi_space_val = _make_kpi_chip("띄어쓰기", "0건", "#fdecef", "#ad2838", "#f4d0d5")
        c_hid, self.kpi_hidden_val = _make_kpi_chip("유연 숨김", "0건", "#f1f5f9", "#475569", "#cbd5e1")
        kpi_row.addWidget(c_sel)
        kpi_row.addWidget(c_typo)
        kpi_row.addWidget(c_check)
        kpi_row.addWidget(c_sp)
        kpi_row.addWidget(c_hid)
        kpi_row.addStretch()

        self.review_count_lbl = QLabel("수정표시 0건 · 형광펜+메모 0건")
        self.review_count_lbl.setWordWrap(True)
        self.review_count_lbl.setStyleSheet("color: #047857; font-weight: bold; font-size: 13px;")
        kpi_row.addWidget(self.review_count_lbl)
        layout.addWidget(self.review_totals)

        # Keep the two reading modes visible. Less frequent filters share a
        # collapsible row, so opening the detail reader does not change the scope.
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.overview_link = self._nav_link("전체 검토", "viewLink")
        self.student_link = self._nav_link("학생별 검토", "viewLink")
        self.overview_link.setIcon(icon("table"))
        self.student_link.setIcon(icon("student"))
        self.overview_link.setAutoExclusive(False)
        self.student_link.setAutoExclusive(False)
        toolbar.addWidget(self.overview_link)
        toolbar.addWidget(self.student_link)
        toolbar.addSpacing(10)
        layout.addLayout(toolbar)

        self.filter_card = QFrame()
        self.filter_card.setObjectName("card")
        self.filter_card.hide()
        flt_row = QHBoxLayout(self.filter_card)
        flt_row.setContentsMargins(9, 7, 9, 7)
        flt_row.setSpacing(6)
        layout.addWidget(self.filter_card)

        self.flt_file_combo = ModernComboBox()
        self.flt_file_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.flt_file_combo.addItem("전체 파일", "__ALL__")
        self.flt_file_combo.setMinimumWidth(110)
        self.flt_file_combo.currentIndexChanged.connect(self._on_file_filter_changed)
        flt_row.addWidget(self.flt_file_combo)
        self.flt_class = ModernComboBox()
        self.flt_area = ModernComboBox()
        self.flt_severity = SeverityFilter()
        self.flt_status = ModernComboBox()
        self.flt_type = ModernComboBox()
        self.flt_type.setAccessibleName("점검 유형")
        self.flt_type.addItem("전체 유형", "")
        self.flt_type.addItem("맞춤법", "spelling")
        self.flt_type.addItem("기재요령", "rules")
        self.flt_class.addItem("모든 반", "")
        self.flt_area.addItem("영역·과목", "")
        self.flt_severity.changed.connect(self._refresh_all)
        for title, key in (("검토 상태", ""), ("미확인", "todo"), ("확인 완료", "done"),
                           ("반영 선택", "selected"), ("검토 전용", "review")):
            self.flt_status.addItem(title, key)
        for combo in (self.flt_class, self.flt_area, self.flt_type, self.flt_status):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumWidth(108)
            combo.currentTextChanged.connect(combo.setToolTip)
            combo.currentIndexChanged.connect(self._refresh_all)
            flt_row.addWidget(combo)
        flt_row.addWidget(self.flt_severity)
        self.review_search = QLineEdit()
        self.review_search.addAction(icon("search", "#536879"), QLineEdit.ActionPosition.LeadingPosition)
        self.review_search.setPlaceholderText("번호·이름·과목·표현")
        self.review_search.setAccessibleName("학생과 기록 검색")
        self.review_search.setMinimumWidth(135)
        self.review_search.setToolTip("학생 번호를 정확히 입력하거나 이름, 영역, 교과, 원문, 교정어를 검색하세요.")
        self.review_search.setClearButtonEnabled(True)
        self.review_search.textChanged.connect(self._refresh_all)
        toolbar.addWidget(self.review_search, 1)
        self.clear_filters = QPushButton("전체")
        self.clear_filters.setCheckable(True)
        self.clear_filters.setToolTip("검색과 모든 필터 초기화")
        self.clear_filters.clicked.connect(self._reset_filters)
        self.pending_only = QPushButton("미확인")
        self.pending_only.setCheckable(True)
        self.pending_only.clicked.connect(
            lambda on: self.flt_status.setCurrentIndex(self.flt_status.findData("todo" if on else ""))
        )
        self.urgent_only = QPushButton("우선 확인")
        self.urgent_only.setCheckable(True)
        self.urgent_only.setToolTip("오탈자, 명백한 띄어쓰기, 기재요령 필수 수정 항목을 모아 봅니다.")
        self.urgent_only.toggled.connect(self._refresh_all)
        self.more_filters = QPushButton("상세 필터")
        self.more_filters.setIcon(icon("filter"))
        self.more_filters.setCheckable(True)
        self.more_filters.toggled.connect(self.filter_card.setVisible)
        self.only_findings = ModernCheckBox("지적 있는 학생만")
        self.only_findings.toggled.connect(self._refresh_all)
        self.only_findings.setStyleSheet("font-size: 13px;")
        flt_row.addWidget(self.only_findings)
        self.tools_button = QPushButton("비교 · 통계 · 임원")
        for button in (self.clear_filters, self.pending_only, self.urgent_only,
                       self.more_filters, self.tools_button):
            toolbar.addWidget(button)

        self.review_views = QTabWidget()
        self.review_views.tabBar().hide()
        self.student_view = ReviewPanel()
        self.duplicate_view = ReviewPanel(groups=True)
        self.student_view.compare_requested.connect(self._compare_from_student)
        self.mode_combo.currentIndexChanged.connect(self._update_student_mode)
        for view in (self.student_view, self.duplicate_view):
            view.changed.connect(self._selection_changed)
            view.edit.connect(self._edit_issue)
        self.review_views.addTab(self.student_view, "학생별 검토")
        self.review_views.addTab(self.duplicate_view, "중복 묶음")
        tables = QWidget()
        table_layout = QVBoxLayout(tables)
        table_layout.setContentsMargins(0, 0, 0, 0)
        self.review_views.addTab(tables, "오탈자 · 기재요령 · 임원")
        self.review_stats = QTextBrowser()
        self.review_stats.setOpenExternalLinks(False)
        self.review_stats.setOpenLinks(False)
        self.review_views.addTab(self.review_stats, "검토 통계")
        self.checklist = ClassChecklist(ModernComboBox())
        self.checklist.changed.connect(self._selection_changed)
        self.checklist.replacement_saved.connect(self._commit_replacement)
        self.checklist.opened.connect(self._show_student_issue)
        self.review_views.addTab(self.checklist, "전체 검토")
        self._from_class = True
        self.review_views.setCurrentWidget(self.checklist)
        self.review_views.currentChanged.connect(self._reveal_student)
        self.overview_link.setChecked(True)
        self.overview_link.clicked.connect(self._open_overview)
        self.student_link.clicked.connect(self._open_student)
        self.checklist.compare_requested.connect(self._compare_from_student)
        self.student_view.replacement_saved.connect(self._commit_replacement)
        for view in (self.student_view, self.duplicate_view):
            view.back_requested.connect(self._open_overview)
        self.tables_view = tables
        tools = QMenu(self.tools_button)
        self.tools_button.setMenu(tools)
        self.duplicates_action = tools.addAction(
            "중복 대조", lambda: self.review_views.setCurrentWidget(self.duplicate_view)
        )
        self.duplicates_action.setIcon(icon("compare"))
        tools.addAction("오탈자 · 기재요령 표", lambda: self._open_tables(0)).setIcon(icon("table"))
        tools.addAction("임원 기록 대조표", lambda: self._open_tables(1)).setIcon(icon("report"))
        tools.addAction("검토 통계", lambda: self.review_views.setCurrentWidget(self.review_stats)).setIcon(icon("chart"))
        tools.addSeparator()
        self.strict_action = tools.addAction("단순 띄어쓰기·문체·반복어 보기")
        self.strict_action.setCheckable(True)
        self.strict_action.triggered.connect(lambda on: self.chk_show_strict.setChecked(on))
        tools.addSeparator()
        self._bulk_undo = []
        self.select_action = tools.addAction("맞춤법 일괄 선택", lambda: self._bulk_set_visible_checked(True))
        self.undo_action = tools.addAction("직전 일괄 선택 되돌리기", self._undo_bulk)
        tools.aboutToShow.connect(self._update_tools)
        layout.addWidget(self.review_views, 1)
        flt_row = QHBoxLayout()
        self.flt_kind_combo = ModernComboBox()
        self.flt_kind_combo.addItem("전체 분류", "__ALL__")
        self.flt_kind_combo.addItem(IssueKind.TYPO.value, IssueKind.TYPO.value)
        self.flt_kind_combo.addItem(IssueKind.REVIEW_SPELLING.value, IssueKind.REVIEW_SPELLING.value)
        self.flt_kind_combo.addItem(IssueKind.OBVIOUS_SPACING.value, IssueKind.OBVIOUS_SPACING.value)
        self.flt_kind_combo.addItem(IssueKind.NO_SUGGESTION.value, IssueKind.NO_SUGGESTION.value)
        self.flt_kind_combo.addItem(IssueKind.REPEATED_TERM.value, IssueKind.REPEATED_TERM.value)
        self.flt_kind_combo.addItem(IssueKind.STYLE_ADVISORY.value, IssueKind.STYLE_ADVISORY.value)
        self.flt_kind_combo.addItem(IssueKind.STRICT_SPACING.value, IssueKind.STRICT_SPACING.value)
        self.flt_kind_combo.addItem("자동 제외됨(성명·동아리·임원)", "__WL__")
        self.flt_kind_combo.setMinimumWidth(185)
        self.flt_kind_combo.currentIndexChanged.connect(self._refresh_all)
        flt_row.addWidget(self.flt_kind_combo)
        self.chk_show_strict = ModernCheckBox("단순 띄어쓰기·문체·반복어 보기 (0건)")
        self.chk_show_strict.toggled.connect(self._refresh_all)
        flt_row.addWidget(self.chk_show_strict)
        flt_row.addStretch()
        table_layout.addLayout(flt_row)

        bulk_row = QHBoxLayout()
        bulk_row.setSpacing(6)
        btn_all_on = QPushButton("표기 확인 빼고 선택")
        btn_all_on.setToolTip("보이는 맞춤법 항목을 선택합니다. ‘표기 확인’은 개별 선택한 상태를 유지합니다.")
        btn_all_on.setObjectName("subtleBtn")
        btn_all_on.clicked.connect(lambda: self._bulk_set_visible_checked(True))
        btn_all_off = QPushButton("보이는 항목 해제")
        btn_all_off.setObjectName("subtleBtn")
        btn_all_off.clicked.connect(lambda: self._bulk_set_visible_checked(False))
        btn_edit_repl = QPushButton("교정어 바꾸기...")
        btn_edit_repl.setIcon(icon("edit"))
        btn_edit_repl.setObjectName("subtleBtn")
        btn_edit_repl.clicked.connect(self._edit_selected_replacement)
        btn_ignore_once = QPushButton("같은 파일 · 표시된 동일 어휘 해제")
        btn_ignore_once.setObjectName("subtleBtn")
        btn_ignore_once.clicked.connect(self._ignore_selected_word_for_session)
        hint_lbl = QLabel("Space로 체크")
        hint_lbl.setStyleSheet("color: #64748b; font-size: 13px; background: transparent;")

        bulk_row.addWidget(btn_all_on)
        bulk_row.addWidget(btn_all_off)
        bulk_row.addWidget(btn_edit_repl)
        bulk_row.addWidget(btn_ignore_once)
        bulk_row.addStretch()
        bulk_row.addWidget(hint_lbl)
        table_layout.addLayout(bulk_row)

        # Spell and school-record checks.
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.review_table = QTableWidget(0, 8)
        self.review_table.setHorizontalHeaderLabels(
            ["적용", "파일명", "학생 · 영역 ↗", "분류", "원문", "교정어 (더블클릭 편집)", "주변 문맥", "도움말 / 사유"]
        )
        self.review_table.setShowGrid(False)
        self.review_table.setWordWrap(False)
        self.review_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.review_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.review_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.review_table.verticalHeader().setVisible(False)
        self.review_table.verticalHeader().setDefaultSectionSize(36)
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

        # Upgraded 2-Subtab Drawer: (1) 기재요령·구조 점검 (with HWPX Highlight+Memo checkboxes!) + (2) 임원기록 기간 대조표
        rule_card = QFrame()
        rule_card.setObjectName("card")
        rule_card.setMinimumHeight(177)
        self.review_table.setMinimumHeight(76)
        splitter.setChildrenCollapsible(False)
        rb_layout = QVBoxLayout(rule_card)
        rb_layout.setContentsMargins(4, 3, 4, 3)
        rb_layout.setSpacing(6)

        self.rule_tabs = QTabWidget()
        self.rule_tabs.setDocumentMode(False)

        # Subtab A: NEIS structural/guideline findings with checkboxes
        sub_rules = QWidget()
        sr_lay = QVBoxLayout(sub_rules)
        sr_lay.setContentsMargins(4, 4, 4, 4)
        sr_lay.setSpacing(6)

        rule_hdr_row = QHBoxLayout()
        rule_hdr_row.setSpacing(6)
        self.rule_header_lbl = QLabel("생기부 기재요령 · 구조 점검 (표시 0 / 전체 0건 — 체크한 항목은 HWPX 형광펜+메모로 반영)")
        self.rule_header_lbl.setStyleSheet("color: #1e293b; font-size: 14px; font-weight: bold; background: transparent;")
        self.rule_header_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        btn_rule_high = QPushButton("필수 수정만 선택")
        btn_rule_high.setObjectName("subtleBtn")
        btn_rule_high.clicked.connect(self._select_high_rules)
        btn_rule_none = QPushButton("보이는 항목 해제")
        btn_rule_none.setObjectName("subtleBtn")
        btn_rule_none.clicked.connect(lambda: self._bulk_set_visible_rules(False))

        self.flt_rule_combo = ModernComboBox()
        self.flt_rule_combo.setMinimumWidth(155)
        for label_r, val_r in (
            ("전체 기재요령", "__ALL__"),
            ("타 학생 이름 혼입", "타 학생 이름 혼입"),
            ("임원기록 표기", "임원기록 표기"),
            ("기재 금지어", "기재 금지어"),
            ("명사형 어미", "명사형 어미"),
            ("누가기록 확인", "누가기록 확인"),
            ("괄호·따옴표 짝", "괄호·따옴표 짝"),
            ("바이트 초과", "바이트 초과"),
            ("중복 표현", "중복 표현"),
            ("영문 표기", "영문 표기"),
            ("특수문자 지양", "특수문자 지양"),
            ("시점·날짜 확인", "시점·날짜 확인"),
        ):
            self.flt_rule_combo.addItem(label_r, val_r)
        self.flt_rule_combo.currentIndexChanged.connect(self._refresh_all)

        rule_hdr_row.addWidget(self.rule_header_lbl, 1)
        rule_hdr_row.addWidget(btn_rule_high)
        rule_hdr_row.addWidget(btn_rule_none)
        rule_hdr_row.addWidget(self.flt_rule_combo)
        sr_lay.addLayout(rule_hdr_row)

        self.rule_table = QTableWidget(0, 7)
        self.rule_table.setHorizontalHeaderLabels(
            ["표시", "파일명", "심각도", "규칙 유형", "학생 · 영역 ↗", "감지 표현", "주변 문맥 / 기재요령 안내"]
        )
        self.rule_table.setShowGrid(False)
        self.rule_table.setWordWrap(False)
        self.rule_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rule_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.rule_table.verticalHeader().setVisible(False)
        self.rule_table.verticalHeader().setDefaultSectionSize(36)
        rlh = self.rule_table.horizontalHeader()
        rlh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        rlh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        rlh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        rlh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.rule_table.setColumnWidth(0, 50)
        self.rule_table.setColumnWidth(1, 108)
        self.rule_table.setColumnWidth(2, 102)
        self.rule_table.setColumnWidth(3, 135)
        self.rule_table.setColumnWidth(4, 165)
        self.rule_table.setColumnWidth(5, 130)
        self.rule_table.cellDoubleClicked.connect(self._on_rule_double_clicked)
        for grid, col in ((self.rule_table, 4), (self.review_table, 2)):
            grid.horizontalHeaderItem(col).setToolTip("학생을 두 번 클릭해 해당 원문에서 검토합니다.")
        sr_lay.addWidget(self.rule_table)

        # Subtab B: Class-wide Officer Record Period Audit Table
        sub_off = QWidget()
        so_lay = QVBoxLayout(sub_off)
        so_lay.setContentsMargins(4, 4, 4, 4)
        so_lay.setSpacing(6)
        self.officer_header_lbl = QLabel("임원기록 기간 일괄 대조표 (0건 — 임원 명칭·기간은 오탈자에서 제외되고 여기서 기간·표기를 일괄 확인합니다)")
        self.officer_header_lbl.setStyleSheet("color: #1e293b; font-size: 14px; font-weight: bold; background: transparent;")
        so_lay.addWidget(self.officer_header_lbl)

        self.officer_table = QTableWidget(0, 7)
        self.officer_table.setHorizontalHeaderLabels(
            ["파일명", "학생명", "위치", "임원 명칭", "기재된 기간", "검증 상태", "확인 사항 / 문맥"]
        )
        self.officer_table.setShowGrid(False)
        self.officer_table.setWordWrap(False)
        self.officer_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.officer_table.verticalHeader().setVisible(False)
        self.officer_table.verticalHeader().setDefaultSectionSize(36)
        oh = self.officer_table.horizontalHeader()
        oh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        oh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.officer_table.setColumnWidth(0, 110)
        self.officer_table.setColumnWidth(1, 86)
        self.officer_table.setColumnWidth(2, 165)
        self.officer_table.setColumnWidth(3, 145)
        self.officer_table.setColumnWidth(4, 175)
        self.officer_table.setColumnWidth(5, 86)
        so_lay.addWidget(self.officer_table)

        self.rule_tabs.addTab(sub_rules, "기재요령 · 구조 점검 (0)")
        self.rule_tabs.addTab(sub_off, "임원기록 기간 대조표 (0)")
        rb_layout.addWidget(self.rule_tabs)
        splitter.addWidget(rule_card)

        splitter.setSizes([255, 290])
        table_layout.addWidget(splitter, 1)

        # Bottom Apply Action Bar
        apply_row = QHBoxLayout()
        apply_row.setSpacing(8)
        self.btn_back_input = QPushButton("파일과 기준")
        self.btn_back_input.setIcon(icon("back", "#536879"))
        self.btn_back_input.setObjectName("plainBtn")
        self.btn_back_input.clicked.connect(lambda: self.tabs.setCurrentIndex(0))
        self.btn_apply = QPushButton("저장 전 확인")
        self.btn_apply.setIcon(icon("save", "#ffffff"))
        self.btn_apply.setObjectName("applyBtn")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._start_apply)
        apply_row.addWidget(self.btn_back_input)
        self.selected_count = QLabel("사본 반영 선택 0건")
        self.selected_count.setObjectName("count")
        apply_row.addWidget(self.selected_count)
        self.visible_lbl = QLabel()
        self.visible_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        apply_row.addWidget(self.visible_lbl, 1)
        self.show_selected = QPushButton("선택 보기")
        self.show_selected.setObjectName("subtleBtn")
        self.show_selected.setToolTip("기존 필터를 해제하고 화면 밖 선택을 포함한 모든 반영 선택을 봅니다.")
        self.show_selected.clicked.connect(self._show_selected)
        self.show_selected.hide()
        apply_row.addWidget(self.show_selected)
        self.btn_export_review = QPushButton("검토 목록 저장 · 인쇄")
        self.btn_export_review.setIcon(icon("export"))
        self.btn_export_review.setEnabled(False)
        export_menu = QMenu(self.btn_export_review)
        export_menu.addAction("파일별 엑셀 저장…", self._export_review)
        export_menu.addAction("통합 엑셀 저장…", lambda: self._export_review(combined=True))
        export_menu.addSeparator()
        export_menu.addAction("현재 필터로 인쇄 미리보기…", self._print_review).setIcon(icon("print"))
        self.btn_export_review.setMenu(export_menu)
        apply_row.addWidget(self.btn_export_review)
        apply_row.addWidget(self.btn_apply)
        layout.addLayout(apply_row)
        return page

    def _open_tables(self, subtab):
        self.rule_tabs.setCurrentIndex(subtab)
        self.review_views.setCurrentWidget(self.tables_view)

    def _open_overview(self):
        self.overview_link.setChecked(True)
        self.review_views.setCurrentWidget(self.checklist)

    def _open_student(self):
        self.student_link.setChecked(True)
        self.review_views.setCurrentWidget(self.student_view)

    def _show_selected(self):
        self._reset_filters(selected=True)
        self._open_overview()
        self.more_filters.setChecked(True)

    def _update_tools(self):
        self.strict_action.setChecked(self.chk_show_strict.isChecked())
        self.strict_action.setText(self.chk_show_strict.text())
        count = sum(markable(i) and i.kind != IssueKind.REVIEW_SPELLING for _, i in self._review_rows)
        self.select_action.setText(f"맞춤법 {count}건 일괄 선택 (표기 확인 제외)")
        self.select_action.setEnabled(bool(count))
        self.undo_action.setEnabled(bool(self._bulk_undo))

    # ------------------------------------------------------------------
    # TAB 3: Final Outputs, Excel Report & Bulk Folder/ZIP Export
    # ------------------------------------------------------------------
    def _build_tab3_results(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(12)
        title_style = "color: #142B3B; font-size: 17px; font-weight: bold;"
        hint_style = "color: #536879; font-size: 13px;"

        banner = QHBoxLayout()
        title = QLabel("저장 결과")
        title.setStyleSheet(title_style)
        banner.addWidget(title)
        banner.addSpacing(12)
        self.result_banner_lbl = QLabel("검토 화면에서 사본을 만들면 파일별 결과가 표시됩니다.")
        self.result_banner_lbl.setStyleSheet(hint_style)
        self.result_banner_lbl.setWordWrap(True)
        self.result_banner_lbl.setTextFormat(Qt.TextFormat.PlainText)
        banner.addWidget(self.result_banner_lbl, 1)
        self.btn_stop_apply = QPushButton("저장 중단")
        self.btn_stop_apply.hide()
        self.btn_stop_apply.setIcon(icon("stop", "#ad2838"))
        self.btn_stop_apply.setObjectName("stopBtn")
        self.btn_stop_apply.setEnabled(False)
        self.btn_stop_apply.clicked.connect(self._stop_apply)
        banner.addWidget(self.btn_stop_apply)
        layout.addLayout(banner)

        self.result_table = QTableWidget(0, 8)
        self.result_table.setAccessibleName("파일별 저장 결과")
        self.result_table.setHorizontalHeaderLabels(
            ["원본 파일", "상태", "수정표시", "형광펜·메모", "미선택·제외", "자동 제외", "기재요령", "소요 시간"]
        )
        self.result_table.setShowGrid(False)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.result_table.setWordWrap(False)
        self.result_table.verticalHeader().setVisible(False)
        self.result_table.verticalHeader().setDefaultSectionSize(46)
        header = self.result_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.result_table.setColumnWidth(1, 108)
        for col in range(2, 8):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.result_table.currentCellChanged.connect(self._on_result_row_selected)
        self.result_table.cellDoubleClicked.connect(lambda _r, _c: self._open_selected_hwpx())
        layout.addWidget(self.result_table, 2)

        card = QFrame()
        card.setObjectName("card")
        selected = QVBoxLayout(card)
        selected.setContentsMargins(16, 12, 16, 12)
        selected.setSpacing(12)
        actions = QHBoxLayout()
        heading = QLabel("선택한 파일의 저장 내역")
        heading.setStyleSheet(title_style)
        actions.addWidget(heading)
        actions.addStretch()
        self.btn_open_hwpx = QPushButton("한글 사본 열기")
        self.btn_open_hwpx.setIcon(icon("report", "#ffffff"))
        self.btn_open_hwpx.setObjectName("primaryBtn")
        self.btn_open_hwpx.clicked.connect(self._open_selected_hwpx)
        self.btn_open_xlsx = QPushButton("보고서 열기")
        self.btn_open_xlsx.setIcon(icon("table"))
        self.btn_open_xlsx.clicked.connect(self._open_selected_xlsx)
        self.btn_open_dir = QPushButton("저장 폴더 열기")
        self.btn_open_dir.setIcon(icon("folder"))
        self.btn_open_dir.clicked.connect(self._open_selected_dir)
        for button in (self.btn_open_hwpx, self.btn_open_xlsx, self.btn_open_dir):
            button.setEnabled(False)
            actions.addWidget(button)
        selected.addLayout(actions)

        details = QHBoxLayout()
        metrics = QGridLayout()
        metrics.setHorizontalSpacing(12)
        metrics.setVerticalSpacing(4)
        metrics.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.result_counts = []
        for col, name in enumerate(("수정표시", "메모", "보류")):
            label = QLabel(name)
            label.setStyleSheet(hint_style)
            count = QLabel("—")
            count.setAccessibleName(f"{name} 건수")
            color = "#904800" if name == "보류" else "#142B3B"
            count.setStyleSheet(f"font-size: 22px; font-weight: bold; color: {color};")
            self.result_counts.append(count)
            metrics.addWidget(label, 0, col)
            metrics.addWidget(count, 1, col)
            metrics.setColumnMinimumWidth(col, 76)
        details.addLayout(metrics)
        details.addSpacing(12)
        self.result_detail = QPlainTextEdit()
        self.result_detail.setAccessibleName("선택 파일의 검사 범위, 보류 사유와 저장 경로")
        self.result_detail.setReadOnly(True)
        self.result_detail.setMinimumHeight(84)
        self.result_detail.setMaximumHeight(280)
        self.result_detail.setPlaceholderText("파일을 선택하면 검사 범위, 보류 사유와 저장 경로가 표시됩니다.")
        details.addWidget(self.result_detail, 1)
        selected.addLayout(details, 1)
        tip = QLabel("원본은 그대로 유지됩니다. 한글 사본에서 변경 내용을 확인한 뒤 최종 내용을 나이스에 직접 반영하세요.")
        tip.setStyleSheet(hint_style)
        tip.setWordWrap(True)
        selected.addWidget(tip)
        layout.addWidget(card, 3)

        bulk_row = QHBoxLayout()
        btn_recheck = QPushButton("검토로 돌아가기")
        btn_recheck.setIcon(icon("back"))
        btn_recheck.clicked.connect(lambda: self.tabs.setCurrentIndex(1))
        bulk_row.addWidget(btn_recheck)
        bulk_row.addStretch()
        self.btn_save_all = QPushButton("결과 파일 복사")
        self.btn_save_all.setIcon(icon("copy"))
        self.btn_save_all.setEnabled(False)
        self.btn_save_all.clicked.connect(self._save_results_to_folder_or_file)
        self.btn_save_zip = QPushButton("전체 결과 ZIP으로 저장")
        self.btn_save_zip.setIcon(icon("zip"))
        self.btn_save_zip.setEnabled(False)
        self.btn_save_zip.clicked.connect(self._save_results_as_zip)
        bulk_row.addWidget(self.btn_save_all)
        bulk_row.addWidget(self.btn_save_zip)
        layout.addLayout(bulk_row)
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
    def _show_contact(self):
        dialog = ContactDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def _show_help(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(f"점검기 v{__version__} · 사용 안내")
        dialog.resize(700, 530)
        layout = QVBoxLayout(dialog)
        text = QTextBrowser()
        text.setHtml(
            "<h2>종합일람표 검토하기</h2>"
            "<p>교사의 대조와 확인을 돕는 비공식 도구입니다. 지적이 없어도 사실 관계, 학생별 특성, "
            "누락 여부는 원본과 해당 학년도 기재요령에서 확인하세요.</p>"
            "<h3>1. 파일과 기준 정하기</h3>"
            "<p>나이스에서 내려받은 자료를 추가하고 학교급·학년도·작성 시점을 선택하세요. "
            "분석 중에는 다른 작업을 할 수 있습니다. 중단하거나 창을 닫으면 현재 작업을 정리한 후 종료합니다.</p>"
            "<ul><li><b>HWPX</b>는 기본으로 로컬 규칙과 한글 맞춤법 검사를 함께 사용합니다. "
            "사용 중인 화면과 분리한 작업 공간에서 한글을 실행합니다. 큰 문서는 문단별로 나눠 검사하고 경계의 결과를 대조합니다. "
            "한글 연동이 불가능하면 로컬 규칙으로 점검합니다.</li>"
            "<li>HWPX 한 개를 분석하면 한글 준비와 함께 로컬 점검을 시작합니다. "
            "<b>먼저 보기</b>를 누르면 한글 검사를 계속하면서 로컬 지적을 읽을 수 있습니다. "
            "검사가 끝나면 전체 결과로 전환합니다. <b>한글 중단 · 현재 결과로 검토</b>를 누르면 추가 검사를 중지하고 "
            "로컬 결과로 바로 검토합니다. 한글 정리가 끝나면 새 분석과 수정표시 저장이 가능합니다.</li>"
            "<li>경고 없이 한글 검사를 마친 HWPX 한 개를 같은 창에서 다시 분석할 때 "
            "<b>변경 구간 재점검</b>을 선택할 수 있습니다. 입력과 문맥이 같은 구간은 이전 한글 결과를 사용하고 "
            "로컬 검사는 전체를 다시 확인합니다. 한글 설정이나 사전을 바꿨다면 <b>전체 재점검</b>을 선택하세요. "
            "파일 목록을 바꾸거나 검토를 종료하면 이전 결과를 사용할 수 없습니다.</li>"
            "<li>여러 파일의 한글 연동은 파일 순서대로 진행하며 로컬 점검을 최대 두 개까지 함께 진행합니다. "
            "PDF끼리는 차례로 읽습니다. 검토 결과는 추가한 순서로 보여 줍니다.</li>"
            "<li><b>로컬 전용</b>을 선택하면 한글을 실행하지 않습니다. 한글 맞춤법 검사는 생략하며 "
            "HWPX의 오탈자·기재요령 점검과 수정표시 사본 생성은 가능합니다.</li>"
            "<li><b>HWP</b>를 변환하려면 한글 COM 연결이 필요합니다. 로컬 전용을 해제하거나 HWPX 사본을 추가하세요.</li>"
            "<li><b>XLSX·XLSM·PDF</b>는 항상 로컬 검토와 보고서 전용입니다. 엑셀은 저장된 셀 값을 사용하며 "
            "매크로를 실행하지 않습니다. PDF 판독 범위는 파일별 안내에서 확인하세요.</li></ul>"
            "<h3>2. 전체 검토와 학생별 검토</h3>"
            "<p>분석이 끝나면 <b>전체 검토</b>에서 원문 발췌와 교정안, 확인 이유를 함께 보세요. "
            "빨강은 우선 확인, 주황은 확인 권장, 파랑은 참고입니다. 행을 선택하면 오른쪽에 원문이 열립니다. "
            "창이 좁으면 목록 아래에 원문이 표시됩니다. 학생 이름이나 학생별 검토를 눌러 해당 학생의 기록을 봅니다.</p>"
            "<p>왼쪽에서 학생을 고른 뒤 가운데에서 점검 항목을 선택하세요. 오른쪽에서 교정 제안과 원문을 대조합니다. "
            "원문의 색칠된 부분을 눌러도 해당 항목으로 이동합니다. 중복 문장은 <b>중복 대조</b>로 비교하세요.</p>"
            "<p>두 보기에서 교정어를 고르거나 직접 입력한 뒤 <b>교정어 저장</b> 또는 입력칸의 Enter를 누르면 사본 반영이 선택됩니다. "
            "저장하지 않은 입력은 이번 검토의 해당 항목에만 임시로 남습니다. 목록의 체크칸 또는 Space로 반영 여부를 바꿀 수 있습니다. "
            "확인 완료는 따로 표시합니다. <b>비교 · 통계 · 임원</b>에서 중복 대조, 오탈자·기재요령 표와 일괄 선택, 임원 기록, 통계를 엽니다.</p>"
            "<p><b>우선순 정렬</b>은 미확인 오탈자·명백한 띄어쓰기·필수 수정이 많은 학생을 먼저 보여 줍니다. "
            "<b>우선 확인</b>으로 해당 항목을 모아 보세요. <b>확인 후 다음</b>(Ctrl+Enter)은 반영 여부를 바꾸지 않고 "
            "현재 항목을 확인 완료로 표시합니다. <b>건너뛰기</b>(F6)는 이동만 합니다.</p>"
            "<p>검사 범위에서 실제 엔진과 판독 경고를 확인하세요. 등급을 여러 개 선택하거나 학생 번호로 찾을 수 있습니다. "
            "필수 수정은 우선 대조할 항목, 확인 권장은 문맥 검토가 필요한 항목, 참고는 작성 시점과 학교 기준에 따라 "
            "달라지는 항목입니다. 확인 완료와 문서 반영은 별도입니다.</p>"
            "<p><b>표기 확인</b>은 문맥에 따라 원문이 맞을 수 있는 후보입니다. 등급에서 ‘표기 확인’을 고르면 "
            "후보만 모아 볼 수 있습니다. 기본 선택과 일괄 선택에서 제외하므로 원문을 읽고 개별 선택하세요.</p>"
            "<p>중복 묶음에서 다른 학생의 원문과 대조하세요. 처음 사용할 때는 10자 이상 짧은 공통 문장과 "
            "4명 이상 반복 문장도 비교합니다. 기존에 추가 비교를 꺼 두었다면 해당 설정을 유지합니다. "
            "‘점검 규칙 설정’에서 변경할 수 있습니다. 유사 문장 비교는 일부 부사 차이만 찾아 검토용으로 표시합니다.</p>"
            "<p>파일 구성을 바꾸면 다시 분석해야 합니다. 파일과 원문 위치가 같고 하나로 특정되는 지적만 "
            "이전 선택과 교정어를 이어갑니다. 통계와 인쇄는 현재 필터를 따릅니다.</p>"
            "<h3>3. 결과 확인과 개인정보 관리</h3>"
            "<p>한글 결과에는 필터로 가린 선택도 포함합니다. 별도 HWPX 사본에서 교정을 확인하고 최종 내용을 "
            "나이스에 직접 반영하세요. 중단 전 이미 저장한 파일은 남습니다.</p>"
            "<p>검사는 이 PC에서 진행하며 분석용 임시 사본을 만듭니다. 검토 종료 시 임시 사본과 검토 상태를 "
            "정리합니다. 저장한 설정과 원본·결과는 남습니다. 엑셀, 수정표시 사본, 출력물의 보관과 폐기에 유의하세요.</p>"
            "<h3>4. 문의 및 오류 제보</h3>"
            f"<p>이메일 {EMAIL}<br>GitHub {PROFILE}</p>"
            "<p>아래 <b>문의</b>에서 주소를 복사하거나 GitHub 이슈와 메일 앱을 열 수 있습니다. "
            "오류를 설명할 때는 학생 정보가 없는 가상 예시를 사용하세요.</p>"
        )
        layout.addWidget(text)
        actions = QHBoxLayout()
        contact = QPushButton("문의")
        contact.setIcon(icon("mail"))
        contact.setAutoDefault(False)
        contact.clicked.connect(self._show_contact)
        actions.addWidget(contact)
        actions.addStretch()
        close = QPushButton("닫기")
        close.setDefault(True)
        close.clicked.connect(dialog.accept)
        actions.addWidget(close)
        layout.addLayout(actions)
        dialog.exec()
        dialog.deleteLater()

    def _refresh_rules_summary(self) -> None:
        s = self._settings
        active_rules = sum(v is True for k, v in vars(s).items() if k.startswith("check_"))
        self.level_combo.setCurrentIndex(self.level_combo.findData(s.school_level))
        self.year_spin.setValue(s.school_year)
        self.phase_combo.setCurrentIndex(int(s.year_end))
        dict_tag = "추가 사전 사용" if s.use_custom_dictionaries else "추가 사전 끔"
        parts = [dict_tag, f"검사 묶음 {active_rules}개"]
        if s.school_corrections:
            parts.append(f"학교 교정어 {len(s.school_corrections)}개")
        if s.disabled_rules:
            parts.append(f"세부 규칙 {len(s.disabled_rules)}개 제외")
        self.rules_summary_lbl.setText(" · ".join(parts))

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
        current = replace(
            self._settings, school_level=self.level_combo.currentData(),
            school_year=self.year_spin.value(), year_end=bool(self.phase_combo.currentData()),
        )
        dlg = SetupRulesDialog(current, first_run=False, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_settings is not None:
            self._settings = dlg.result_settings
            self._refresh_rules_summary()
            self._set_status("설정을 저장했습니다. 다음 분석부터 적용합니다.")
            if self._scans and self._files:
                self._offer_rescan()

    def _available_f8(self) -> F8Snapshot | None:
        if (self._batch_cancelled or self.chk_local_only.isChecked()
                or len(self._scans) != 1 or len(self._files) != 1):
            return None
        scan = self._scans[0]
        if (scan.source_path != self._files[0] or scan.source_path.suffix.lower() != ".hwpx"
                or scan.cancelled or scan.warnings):
            return None
        return scan.f8_snapshot

    def _draft_warning(self) -> str:
        count = len(self.student_view.drafts)
        return f"저장하지 않은 교정어 {count}건이 사라집니다.\n" if count else ""

    def _confirm_drop_drafts(self, action: str) -> bool:
        warning = self._draft_warning()
        return not warning or QMessageBox.question(
            self, "미저장 교정어", warning + action,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _offer_rescan(self) -> None:
        choice = QMessageBox(self)
        choice.setWindowTitle("검토 중인 파일이 있습니다")
        choice.setText(
            self._draft_warning() + "다시 분석할까요? 원본이 같고 학생·위치·지적 내용이 일치할 때만 "
            "확인 상태와 반영 선택, 저장한 교정어를 이어갑니다."
        )
        rescan = choice.addButton("전체 재점검", QMessageBox.ButtonRole.AcceptRole)
        previous = self._available_f8()
        changed = None
        if previous is not None:
            choice.setInformativeText(
                "‘변경 구간 재점검’은 입력과 문맥이 같은 구간에만 이전 한글 결과를 사용합니다. "
                "로컬 검사는 전체를 다시 확인합니다.\n한글 설정이나 사전을 바꿨다면 ‘전체 재점검’을 선택하세요."
            )
            changed = choice.addButton("변경 구간 재점검", QMessageBox.ButtonRole.ActionRole)
        keep = choice.addButton("다음 분석부터 적용", QMessageBox.ButtonRole.RejectRole)
        choice.setDefaultButton(keep)
        choice.exec()
        clicked = choice.clickedButton()
        choice.deleteLater()
        if clicked == rescan:
            self._start_scan(confirmed=True)
        elif changed is not None and clicked == changed:
            self._start_scan(confirmed=True, previous_f8=previous)

    # ------------------------------------------------------------------
    # Tab 1 Actions
    # ------------------------------------------------------------------
    def _check_environment(self) -> None:
        info = detect_hancom_installation()
        self._last_env_info = info
        status = str(info.get("status", ""))
        prod = str(info.get("product_name") or "한컴오피스")
        if status == HancomStatus.COM_READY.value:
            sec = "보안모듈 정상" if info["security_module_ok"] else "보안모듈 미등록"
            title, detail = "한글 연동", f"{prod} COM 등록 · {sec}"
        elif status in (HancomStatus.EXE_ONLY_NO_COM.value, HancomStatus.COM_BROKEN_PATH.value):
            title, detail = "한글 호환 모드", f"{prod} · 호환(No-COM) 모드"
        else:
            title, detail = "로컬 모드", "한컴 미설치 · 로컬 규칙 모드"
        self.env_lbl.setText(title + " · 진단")
        self.env_lbl.setToolTip(detail + "\n한글 환경 진단과 연결 복구 안내")


    def _open_env_diagnostics(self) -> None:
        self._check_environment()
        info = self._last_env_info

        lines = [
            f"• 종합 상태: {info['summary']}",
            f"• 감지된 한컴오피스: {info['product_name'] or '미설치'} (버전 {info['file_version'] or '-'})",
            f"• 실행 파일(Hwp.exe): {info['exe_path'] or '없음'}",
            f"• COM 오토메이션: {'정상 등록됨 (' + str(info['prog_id']) + ')' if info['com_registered'] else '미등록 / 유실'}",
            f"• 보안 모듈: {info['security_module_detail']}",
            f"• 한컴 PC 사용자 사전: {info.get('user_dict_summary', '-')}",
            f"• 오프라인 형태소 분석기(Kiwi): {'활성 (조사·문법 독립 보완 ON)' if get_kiwi() is not None else '미설치 (규칙 폴백)'}",
        ]
        legacy_dirs = info.get("legacy_conflict_dirs") or []
        if legacy_dirs:
            lines.append(f"• 구버전 잔여 폴더 감지: {', '.join(legacy_dirs)} (구버전 제거 시 COM 키 유실 원인)")

        if info["status"] in (HancomStatus.EXE_ONLY_NO_COM.value, HancomStatus.COM_BROKEN_PATH.value):
            lines.append("")
            lines.append(
                "※ 한글 연결이 되지 않으면 검사 범위가 달라질 수 있습니다. "
                "분석 후 2단계에서 파일별 검사 방식과 제외 항목을 확인하세요."
            )

        msg = QMessageBox(self)
        msg.setWindowTitle("한컴오피스 호환성 환경 진단")
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setText("\n".join(lines))

        repair_btn = None
        if info["status"] in (HancomStatus.EXE_ONLY_NO_COM.value, HancomStatus.COM_BROKEN_PATH.value):
            repair_btn = msg.addButton("COM 연결 복구 시도", QMessageBox.ButtonRole.ActionRole)
        refresh_btn = msg.addButton("다시 확인", QMessageBox.ButtonRole.ActionRole)
        msg.addButton("닫기", QMessageBox.ButtonRole.AcceptRole)
        msg.exec()

        clicked = msg.clickedButton()
        if repair_btn is not None and clicked == repair_btn:
            ok, detail = launch_hancom_com_repair(
                exe_path=str(info.get("exe_path") or ""),
                hconfig_path=str(info.get("hconfig_path") or ""),
            )
            QMessageBox.information(self, "COM 연결 복구 안내", detail)
            self._check_environment()
        elif clicked == refresh_btn:
            self._check_environment()

    def _refresh_file_count(self) -> None:
        cnt = len(self._files)
        self.file_count_lbl.setText(f"점검할 파일  {cnt}개" if cnt else "점검할 파일")
        self.drop_zone.setVisible(not cnt)
        self.file_list.setVisible(bool(cnt) and not self.btn_preview_details.isChecked())
        self.btn_remove_files.setVisible(bool(cnt))
        self.btn_clear_files.setVisible(bool(cnt))
        self._update_input_summary()
        local = self.chk_local_only.isChecked()
        hwp = sum(p.suffix.lower() == ".hwp" for p in self._files)
        if cnt and all(p.suffix.lower() in READ_ONLY for p in self._files):
            hint = "엑셀·PDF는 한글 실행 없이 로컬 규칙으로 점검합니다. 검토와 보고서 저장만 가능합니다."
        elif local:
            hint = "로컬 전용은 한글 맞춤법 검사를 생략합니다. HWPX는 로컬 규칙으로 점검하고 수정표시 사본을 만들 수 있습니다."
            if hwp:
                hint = f"HWP {hwp}개는 한글 변환이 필요합니다. 로컬 전용을 해제하거나 HWPX로 저장해 추가하세요."
                if cnt > hwp:
                    hint += " 다른 파일만 점검합니다."
        else:
            hint = "한글을 백그라운드에서 실행해 맞춤법도 확인합니다. 한글을 실행하지 않으려면 ‘로컬 전용’을 선택하세요."
        self.engine_hint.setText(hint)
        count = f"{cnt}개 파일 " if cnt > 1 else ""
        self.btn_scan.setText(f"{count}분석 시작")
        self.btn_scan.setEnabled(bool(cnt) and not self._busy() and not (local and hwp == cnt))
        self.btn_scan.setToolTip("" if cnt else "점검할 파일을 먼저 추가하세요.")

    def _add_files(self, paths: list[Path]) -> None:
        if self._busy() or self._closing:
            return
        unsupported = sum(p.is_file() and p.suffix.lower() not in SUPPORTED for p in paths)
        paths = _collect_hwp_paths(paths)
        if not paths:
            self._set_status("추가할 파일이 없습니다. HWPX · HWP · XLSX · XLSM · PDF 형식을 확인하세요.")
            return
        existing = {p.resolve() for p in self._files}
        added = 0
        for p in paths:
            rp = p.resolve()
            if rp not in existing and rp.is_file() and rp.suffix.lower() in SUPPORTED:
                if not added and not self._confirm_drop_drafts("파일을 추가할까요?"):
                    return
                self._files.append(rp)
                existing.add(rp)
                item = QListWidgetItem(rp.name)
                item.setIcon(icon("table" if rp.suffix.lower() in (".xlsx", ".xlsm") else "report"))
                item.setToolTip(str(rp))
                item.setData(Qt.ItemDataRole.UserRole, str(rp))
                self.file_list.addItem(item)
                added += 1
        self._refresh_file_count()
        if added:
            self._queue_changed()
        if unsupported:
            self._set_status(
                f"{added}개 추가 · 지원하지 않는 형식 {unsupported}개 제외 · HWPX, HWP, XLSX, XLSM, PDF만 지원합니다."
            )
        elif not added:
            self._set_status("이미 추가한 파일입니다. 대기 목록을 확인하세요.")

    def _queue_changed(self):
        had_review = bool(self._scans)
        self._clear_review(keep_decisions=True)
        self.tabs.setCurrentIndex(0)
        for i in range(self.file_list.count()):
            item = self.file_list.item(i)
            path = Path(item.data(Qt.ItemDataRole.UserRole))
            size = _format_file_size(path)
            item.setText(f"{path.name}  [{size}]   ·   {path.parent}" if size else f"{path.name}   ·   {path.parent}")
        if not self._files:
            self._on_progress(0, "목록과 검토 내용을 비웠습니다. 저장한 결과는 유지됩니다.")
        elif had_review:
            self._on_progress(0, "파일 목록이 바뀌었습니다. 다시 분석하면 변경되지 않은 파일의 일치하는 검토를 이어갑니다.")
        else:
            self._on_progress(0, "")

    def _browse_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "점검할 파일 선택", "", "종합일람표 (*.hwpx *.hwp *.xlsx *.xlsm *.pdf)"
        )
        if files:
            self._add_files([Path(f) for f in files])

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "종합일람표 폴더 선택")
        if folder:
            self._add_files([Path(folder)])

    def _remove_selected(self) -> None:
        if self._busy() or self._closing or not self.file_list.selectedItems():
            return
        if not self._confirm_drop_drafts("선택한 파일을 목록에서 제거할까요?"):
            return
        for item in self.file_list.selectedItems():
            p_str = item.data(Qt.ItemDataRole.UserRole)
            self._files = [p for p in self._files if str(p) != p_str]
            self.file_list.takeItem(self.file_list.row(item))
        self._refresh_file_count()
        self._queue_changed()

    def _clear_files(self, *, confirmed: bool = False) -> None:
        if self._busy() or self._closing:
            return
        if not confirmed and not self._confirm_drop_drafts("파일 목록과 검토 내용을 모두 비울까요?"):
            return
        self._files.clear()
        self.file_list.clear()
        self._refresh_file_count()
        self._queue_changed()

    def _browse_out_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "결과 저장 폴더 선택")
        if folder:
            self.out_dir_edit.setText(folder)

    def _collect_options(self) -> CheckOptions:
        s = self._settings
        out_dir_str = self.out_dir_edit.text().strip()
        profile = s.review_options()
        profile.update(school_year=self.year_spin.value(), year_end=bool(self.phase_combo.currentData()))
        any_rule_enabled = any(v for k, v in vars(s).items() if k.startswith("check_")) or bool(s.custom_char_limits)
        return CheckOptions(
            **profile,
            mark_mode=MarkMode(self.mode_combo.currentData()),
            spacing_policy=SpacingPolicy(self.spacing_combo.currentData()),
            auto_extract_student_names=True,
            enable_local_rules=any_rule_enabled,
            generate_xlsx_report=self.chk_xlsx.isChecked(),
            merge_split_table_cells=s.merge_split_table_cells,
            school_level=self.level_combo.currentData(),
            officer_separator_pref=s.officer_separator_pref,
            exclude_volunteer_all=s.exclude_volunteer_all,
            exclude_club_names=s.exclude_club_names,
            use_custom_dictionaries=s.use_custom_dictionaries,
            whitelist_words=list(s.whitelist_words) if s.use_custom_dictionaries else [],
            forbidden_words=s.all_forbidden_words() if s.use_custom_dictionaries else [],
            allowed_english_nouns=list(s.allowed_english_nouns),
            allowed_units=list(s.allowed_units),
            negative_behavior_words=list(s.negative_behavior_words) if s.use_custom_dictionaries else [],
            check_nominal_ending=s.check_nominal_ending,
            check_english_limit=s.check_english_limit,
            check_special_chars=s.check_special_chars,
            check_negative_behavior=s.check_negative_behavior,
            check_forbidden_words=s.check_forbidden_words,
            check_officer_records=s.check_officer_records,
            check_cross_student_names=s.check_cross_student_names,
            check_korean_grammar_local=s.check_korean_grammar_local,
            check_byte_limit=s.check_byte_limit,
            check_duplicates=s.check_duplicates,
            check_punctuation_integrity=s.check_punctuation_integrity,
            apply_selected_rule_issues=s.apply_selected_rule_issues,
            output_dir=Path(out_dir_str) if out_dir_str else None,
            stealth_background=True,
        )

    def _clear_review(self, *, keep_decisions=False):
        if keep_decisions:
            self._memory.remember(self._files, [] if self._batch_cancelled else self._scans, self._index)
        else:
            self._memory = ReviewMemory()
        self._cleanup_all_scans()
        self._index = ReviewIndex([])
        self._scan_options = None
        self._batch_cancelled = False
        self._scope = ""
        self.btn_failure_details.hide()
        self._row_results.clear()
        self._row_messages.clear()
        self._last_results = []
        self._all_local_rules = []
        self._all_officer_records = []
        self._bulk_undo.clear()
        self.more_filters.setChecked(False)
        self._open_overview()
        self._reset_filters(rebuild=True)
        self.result_table.setRowCount(0)
        self.btn_save_all.setText("결과 파일 복사")
        self._on_result_row_selected()
        self.result_detail.clear()
        self.result_banner_lbl.setText("2단계에서 선택한 항목을 반영하면 결과가 표시됩니다.")
        for btn in (self.btn_apply, self.btn_export_review, self.btn_open_hwpx, self.btn_open_xlsx, self.btn_open_dir,
                    self.btn_save_all, self.btn_save_zip):
            btn.setEnabled(False)
        self.partial_banner.hide()
        self.partial_banner.setText("파일별 분석 범위 보기")
        self.partial_banner.setToolTip("")
        self.udic_banner.clear()
        self.udic_banner.hide()
        self.tabs.setTabText(1, "2. 수정 내용 검토")
        self.tabs.setTabText(2, "3. 결과 파일 받기")

    def _finish_session(self):
        if self._scans and QMessageBox.question(
            self, "검토 종료", f"{self._draft_warning()}현재 창의 검토 내용과 임시 사본을 지울까요? "
            "원본과 저장한 결과는 유지됩니다.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._clear_files(confirmed=True)
        self.out_dir_edit.clear()
        self.tabs.setCurrentIndex(0)
        self._on_progress(0, "검토를 종료했습니다. 새 파일을 추가하세요.")

    def _start_scan(self, *, confirmed: bool = False, previous_f8: F8Snapshot | None = None) -> None:
        if self._busy() or self._closing:
            return
        if not self._files:
            QMessageBox.information(self, "안내", "먼저 점검할 HWPX · HWP · XLSX · XLSM · PDF 파일을 추가하세요.")
            return

        if self.chk_local_only.isChecked() and all(p.suffix.lower() == ".hwp" for p in self._files):
            self.tabs.setCurrentIndex(0)
            self._set_status(self.engine_hint.text())
            return
        if self._scans and not confirmed:
            self._offer_rescan()
            return
        if not confirmed or previous_f8 is not self._available_f8():
            previous_f8 = None
        self._clear_review(keep_decisions=True)
        opts = self._collect_options()
        self._scan_options = opts
        self._set_busy(True, active_tab=0)
        self.btn_scan.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_apply.setEnabled(False)
        self._on_progress(0, f"총 {len(self._files)}개 파일 백그라운드 분석을 시작합니다...")

        self._scan_worker = ScanWorkerThread(
            list(self._files), opts, local_only=self.chk_local_only.isChecked(), parallel=True,
            previous_f8=previous_f8,
        )
        self._scan_worker.progress_changed.connect(self._on_worker_progress)
        self._scan_worker.preview_ready.connect(self._show_preview, Qt.ConnectionType.QueuedConnection)
        self._scan_worker.finished.connect(self._on_worker_finished, Qt.ConnectionType.QueuedConnection)
        self._scan_worker.start()

    @Slot(object)
    def _show_preview(self, scan: ScanResult) -> None:
        worker = self._scan_worker
        if (worker is None or self.sender() is not worker or not worker.isRunning()
                or self._closing or worker.cancel_event.is_set()):
            return
        counts = Counter(
            item.kind.value for item in scan.spell_issues
            if item.action != IssueAction.WHITELIST_SKIPPED and item.kind not in (
                IssueKind.STRICT_SPACING, IssueKind.STYLE_ADVISORY, IssueKind.REPEATED_TERM,
            )
        )
        counts.update(item.rule_type for item in scan.local_rule_issues)
        reasons = " · ".join(f"{name} {n}건" for name, n in counts.most_common(3)) or "우선 확인할 항목 없음"
        self.preview_summary.setText(
            f"로컬 점검 완료 · 우선 확인 {sum(counts.values())}건   |   기다리면 한글 검사까지 진행합니다.\n{reasons}"
        )
        self.preview_summary.setToolTip(
            f"{scan.source_path.name}\n" + "\n".join(f"{key} {n}건" for key, n in counts.most_common())
        )
        self._preview_scan = scan
        self.btn_use_preview.setEnabled(True)
        self.preview_card.show()

    def _toggle_preview_details(self, expanded: bool) -> None:
        scan = self._preview_scan
        expanded = expanded and scan is not None
        self.btn_preview_details.setText("접기" if expanded else "먼저 보기")
        # Keep a single flexible content area above the format legend.
        self.file_list.setVisible(bool(self._files) and not expanded)
        self.input_options.setVisible(not expanded)
        self.preview_details.setVisible(expanded)
        if not expanded:
            self.preview_details.clear()
            return
        lines = [f"{scan.source_path.name} · 로컬 결과 먼저 보기 (읽기 전용) · 한글 검사 후 전체 결과로 전환합니다."]
        records = {r.field_key: r for r in scan.records if r.field_key}
        for item in (*scan.spell_issues, *scan.local_rule_issues):
            if item.action == IssueAction.WHITELIST_SKIPPED:
                continue
            rec = records.get(item.field_key)
            if isinstance(item, SpellIssue):
                location = item.student_hint or (rec.location if rec else "")
                advice = " · ".join(filter(None, (item.selected_replacement, item.help_text or item.category)))
            else:
                location = item.location
                advice = item.recommendation or item.basis
            student = item.student_key or (rec.student_key if rec else "")
            heading = " · ".join(filter(None, (item.issue_id, student, location, finding_label(item))))
            lines.extend(("", heading))
            if item.context:
                lines.append(f"원문  {item.context}")
            if advice:
                lines.append(f"제안  {advice}")
        if len(lines) == 1:
            lines.append("표시할 로컬 지적이 없습니다.")
        self.preview_details.setPlainText("\n".join(lines))

    def _hide_preview(self) -> None:
        self._preview_scan = None
        self.btn_preview_details.setChecked(False)
        self.preview_card.hide()
        self.preview_summary.clear()
        self.preview_summary.setToolTip("")

    def _use_preview(self) -> None:
        worker = self._scan_worker
        if self._closing or worker is None or worker.preview_adopted:
            return
        self.btn_use_preview.setEnabled(False)
        try:
            scan = worker.take_preview()
        except ValueError as exc:
            self.preview_summary.setText(str(exc))
            return
        if scan is None:
            return
        self._hide_preview()
        scan.inspection_scope.append("현재 결과로 검토 선택 · 한글 맞춤법 검사 제외")
        self._on_all_scanned([scan], [])
        self._set_busy(True, active_tab=1)
        self.btn_apply.setEnabled(False)
        self.status_lbl.setText("로컬 결과로 검토할 수 있습니다. 한글을 정리한 뒤 새 분석과 수정표시 저장이 가능합니다.")

    def _stop_scan(self) -> None:
        if self._scan_worker is not None:
            self._scan_worker.request_cancel()
            self._hide_preview()
            self.btn_stop.setEnabled(False)
            self.status_lbl.setText("중단 요청 중... 안전하게 종료하고 있습니다.")

    @Slot(int, str)
    def _on_worker_progress(self, pct: int, msg: str) -> None:
        worker = self.sender()
        if worker is not None and worker in (self._scan_worker, self._apply_worker) and not worker.cancel_event.is_set():
            self._on_progress(pct, msg)

    def _set_status(self, msg: str) -> None:
        self.status_lbl.setText(msg)
        self.status_lbl.setToolTip(msg)
        self._review_layout()

    def _on_progress(self, pct: int, msg: str) -> None:
        clamped = max(0, min(100, pct))
        self.progress_bar.setValue(clamped)
        self.pct_lbl.setText(f"{clamped}%")
        self._set_status(msg)

    def _on_all_scanned(self, scans: list[ScanResult], failures: list[tuple[str, str]], *, cancelled=False) -> None:
        self._scans = list(scans)
        if self._closing:
            self._cleanup_all_scans()
            return
        self._batch_cancelled = cancelled or any(s.cancelled for s in scans)
        for scan in self._scans:
            if self._batch_cancelled or scan.warnings or failures:
                scan.f8_snapshot = None
        self._set_busy(False, active_tab=0)
        self._refresh_file_count()
        self.btn_stop.setEnabled(False)
        self._index = ReviewIndex(self._scans)
        if self._scan_options is None and scans:
            self._scan_options = scans[0].options_snapshot
        summaries = []
        scope = []
        for sr in scans:
            students = [st for st in self._index.students.values() if st.scan is sr and any(r.student_key for r in st.records)]
            classes = sorted({st.class_label for st in students})
            class_summary = ", ".join(classes[:2]) or "반 미확정"
            if len(classes) > 2:
                class_summary += f" 외 {len(classes) - 2}개 반"
            fields = [r for r in sr.records if review_field(r)]
            roles = ", ".join(sorted({r.column_role for r in fields if r.column_role}))
            summary = (
                f"{sr.engine_mode} · {class_summary} · "
                f"{str(len(students)) + '명' if students else '학생 미인식'}"
                + (f" · 쪽 연결 {sr.stitched_cell_count}건" if sr.stitched_cell_count else "")
            )
            summaries.append(summary)
            for i in range(self.file_list.count()):
                item = self.file_list.item(i)
                if item.data(Qt.ItemDataRole.UserRole) == str(sr.source_path):
                    item.setText(f"{sr.source_path.name}  ·  {summary}")
                    item.setToolTip(str(sr.source_path))
                    break
            scope.append("\n".join(filter(None, (
                str(sr.source_path), f"{sr.school_year}학년도 {LEVEL_NAMES.get(sr.school_level, '')} · {summary}",
                f"학생별 영역  {roles}" if roles else "",
                (f"빈칸 {sum(r.field_state == 'empty' for r in fields)}곳 · "
                 f"판독 불확실 {sum(r.field_state == 'uncertain' for r in fields)}곳") if fields else "",
                sr.read_only_reason, *sr.inspection_scope, *sr.warnings,
            ))))
        for name, detail in failures:
            scope.append(f"분석 실패  {name}\n{detail}")
        self._scope = "\n\n".join(scope)
        if not scans:
            message = "분석을 취소했습니다." if self._batch_cancelled else "분석에 성공한 파일이 없습니다."
            self._set_status(message)
            self.btn_failure_details.setVisible(bool(failures))
            return

        alerts = [w for s in scans for w in (s.read_only_reason, *s.warnings) if w]
        prefix = "중단됨 · 재분석 필요" if self._batch_cancelled else summaries[0]
        if len(scans) > 1 and not self._batch_cancelled:
            prefix += f" 외 {len(scans) - 1}개 파일"
        if failures:
            prefix += f" · 실패 {len(failures)}개"
        if alerts:
            prefix += f" · 안내 {len(alerts)}건"
        risky = self._batch_cancelled or failures or any(
            message != "한글 맞춤법 검사를 사용하지 않고 로컬 검사로 점검했습니다." for message in alerts
        )
        colors = ("#fff2d9", "#904800", "#f0d7a9") if risky else ("#f3f6fa", "#40596d", "#f3f6fa")
        self.partial_banner.setStyleSheet(
            f"QPushButton {{ background: {colors[0]}; color: {colors[1]}; border: 1px solid {colors[2]};"
            " border-radius: 7px; padding: 4px 6px; font-size: 14px; text-align: left; }"
            "QPushButton:hover { border-color: #74aca6; }"
        )
        self.partial_banner.setIcon(icon("report", colors[1]))
        self.partial_banner.setText(" 검사 범위 보기    ·    " + prefix)
        self.partial_banner.setToolTip(self._scope)
        self.partial_banner.show()
        notice = next((s.hancom_user_dict_notice for s in scans if s.hancom_user_dict_notice), "")
        self.udic_banner.setText(notice)
        self.udic_banner.setVisible(bool(notice))

        self._all_local_rules = []
        self._all_officer_records = []
        for sr in scans:
            for item in (*sr.spell_issues, *sr.local_rule_issues):
                if sr.read_only_reason or self._batch_cancelled:
                    item.review_only = True
                    item.apply_reason = sr.read_only_reason or "분석 취소"
                if not self._can_mark(item):
                    item.selected = False
            self._all_local_rules.extend((str(sr.source_path), sr.source_path.name, r) for r in sr.local_rule_issues)
            self._all_officer_records.extend((str(sr.source_path), sr.source_path.name, o) for o in sr.officer_records)
        if not self._batch_cancelled:
            restored = self._memory.restore(self._scans, self._index)
            if restored:
                self._scope += f"\n\n동일한 원본과 위치에서 이전 검토 상태 {restored}건을 이어받았습니다."
                self.partial_banner.setToolTip(self._scope)
                self.partial_banner.setText(self.partial_banner.text() + f" · 검토 유지 {restored}건")
        self._bulk_undo.clear()
        self.more_filters.setChecked(False)
        self._open_overview()
        self._reset_filters(rebuild=True)
        self.btn_apply.setEnabled(not self._batch_cancelled and any(not sr.read_only_reason for sr in scans))
        self.btn_export_review.setEnabled(not self._batch_cancelled)
        self.tabs.setCurrentIndex(1)
        self.checklist.table.setFocus(Qt.FocusReason.OtherFocusReason)
        if self._batch_cancelled:
            self.status_lbl.setText("분석을 중단했습니다. 결과를 만들려면 다시 분석하세요.")
        else:
            count = sum(bool(sr.read_only_reason) for sr in scans)
            self._on_progress(100, f"분석 {len(scans)}개 (검토 전용 {count}개) · 실패 {len(failures)}개 · 검토 목록을 엑셀로 저장할 수 있습니다.")

    def _show_scope(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("파일별 검사 범위와 경고")
        dialog.resize(740, 470)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(self._scope)
        layout.addWidget(text)
        close = QPushButton("닫기")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()
        dialog.deleteLater()

    def _update_student_mode(self):
        self.student_view.memo_only = self.mode_combo.currentData() == MarkMode.HIGHLIGHT_MEMO.value
        self.student_view.refresh_detail()
        self.checklist.refresh_detail()

    def _compare_from_student(self, item):
        if item is not None and self.duplicate_view.focus_issue(item):
            self.review_views.setCurrentWidget(self.duplicate_view)

    def _location_item(self, issue):
        student = self._index.students.get(self._index.owner.get(id(issue)))
        who = student.title if student else "학생 미확정"
        area = guidance(self._index, issue).area
        result = QTableWidgetItem(f"{who}  ·  {area}")
        result.setForeground(QColor("#2454a0"))
        original = issue.student_hint if isinstance(issue, SpellIssue) else issue.location
        result.setToolTip(f"{who}  ·  {area}\n{original}\n두 번 클릭해 학생 원문에서 검토")
        return result

    def _on_rule_double_clicked(self, row, col):
        if col == 4 and not self._tables_dirty and 0 <= row < len(self._visible_rule_rows):
            self._show_student_issue(self._visible_rule_rows[row][-1])

    def _reveal_student(self):
        view = self.review_views.currentWidget()
        self.review_totals.setVisible(view is self.review_stats)
        self.overview_link.setChecked(view is self.checklist)
        self.student_link.setChecked(view is self.student_view)
        self.tools_button.setText({
            self.review_stats: "검토 통계", self.duplicate_view: "중복 대조",
            self.tables_view: "항목별 표",
        }.get(view, "비교 · 통계 · 임원"))
        if self._from_class and view is self.student_view and self.student_view.index is self._index:
            self.checklist.focus_student()
        self._from_class = view is self.checklist


    def _show_student_issue(self, issue):
        if self.student_view.focus_issue(issue):
            self.review_views.setCurrentWidget(self.student_view)

    def _on_file_filter_changed(self):
        self._refresh_all()

    def _reset_filters(self, *, rebuild=False, selected=False):
        filters = (self.flt_file_combo, self.flt_class, self.flt_area, self.flt_type, self.flt_status,
                   self.flt_rule_combo, self.flt_kind_combo)
        controls = (*filters, self.flt_severity, self.only_findings, self.urgent_only, self.review_search, self.chk_show_strict)
        for control in controls:
            control.blockSignals(True)
        if rebuild:
            for combo in (self.flt_file_combo, self.flt_class, self.flt_area, self.flt_rule_combo):
                while combo.count() > 1:
                    combo.removeItem(combo.count() - 1)
            self.flt_file_combo.setItemText(0, f"전체 파일 ({len(self._scans)})")
            for sr in self._scans:
                title = sr.source_path.name
                if sum(s.source_path.name == title for s in self._scans) > 1:
                    title += f" · {sr.source_path.parent}"
                self.flt_file_combo.addItem(title, str(sr.source_path))
            for title in sorted({st.class_label for st in self._index.students.values()}):
                self.flt_class.addItem(title, title)
            areas = {
                name for s in self._scans for r in s.records if review_field(r)
                for name in (r.column_role, r.sub_key)
            }
            areas.update(issue.subject for _, _, issue in self._all_local_rules)
            areas.update(p.name for parts in self._index.subjects.values() for p in parts)
            for title in sorted(areas - {""}):
                self.flt_area.addItem(title, title)
            for title in sorted({issue.rule_type for _, _, issue in self._all_local_rules}):
                self.flt_rule_combo.addItem(title, title)
        for combo in filters:
            combo.setCurrentIndex(0)
        if selected:
            self.flt_status.setCurrentIndex(self.flt_status.findData("selected"))
        self.only_findings.setChecked(False)
        self.urgent_only.setChecked(False)
        self.flt_severity.reset()
        self.review_search.clear()
        self.chk_show_strict.setChecked(selected or any(s.spacing_policy == SpacingPolicy.STANDARD for s in self._scans))
        for control in controls:
            control.blockSignals(False)
        self._refresh_all()

    def _can_mark(self, issue):
        return markable(issue) and (isinstance(issue, SpellIssue) or self._rules_enabled())

    def _rules_enabled(self):
        return (self._scan_options or self._settings).apply_selected_rule_issues

    def _refresh_all(self):
        self._filters = dict(
            classroom=self.flt_class.currentData(), area=self.flt_area.currentData(),
            severity=self.flt_severity.currentData(), status=self.flt_status.currentData(),
            include_rules=self._rules_enabled(),
            query=self.review_search.text().strip().casefold(), urgent_only=self.urgent_only.isChecked(),
        )
        # Keep filters, export and the two source views live even before the
        # teacher first opens a table with hundreds of individual Qt widgets.
        self._filter_local_rules()
        self._filter_spelling()
        self._filter_officers()
        self._tables_dirty = True
        self._render_review_tables()
        self._refresh_panels()

    def _render_review_tables(self):
        if not self._tables_dirty:
            return
        count = len(self._review_rows) + len(self._visible_rule_rows) + len(self._visible_officers)
        if count >= DEFER_TABLE_ROWS and (self.tabs.currentIndex() != 1 or self.review_views.currentIndex() != 2):
            # Discard any earlier, smaller selection. Materialize synchronously
            # on tab change, so a delayed callback cannot restore a stale batch.
            for table in (self.review_table, self.rule_table, self.officer_table):
                if table.rowCount():
                    table.setRowCount(0)
            return
        self._render_local_rule_table()
        self._render_officer_table()
        self._render_spell_table()
        self._tables_dirty = False

    def _selection_changed(self):
        # Never undo over a later individual decision.
        self._bulk_undo.clear()
        if self._filters["status"]:
            # A row can disappear if its selection or review status changes.
            self._refresh_all()
            return
        if not self._tables_dirty:
            self._sync_table_checks()
        self._update_rule_count()
        self._refresh_panels()

    def _sync_table_checks(self):
        # Reuse table widgets on the common path and preserve keyboard focus.
        for table, rows in ((self.review_table, self._review_rows), (self.rule_table, self._visible_rule_rows)):
            for row, entry in enumerate(rows):
                item = entry[-1]
                box = table.cellWidget(row, 0).checkbox
                checked = item.selected and self._can_mark(item)
                if box.isChecked() != checked:
                    box.blockSignals(True)
                    box.setChecked(checked)
                    box.blockSignals(False)
                    if isinstance(item, SpellIssue):
                        self._style_review_row(row, item, False)

    def _refresh_panels(self):
        file_key = self.flt_file_combo.currentData()
        self._visible_ids = {id(it) for _, it in self._review_rows}
        self._visible_ids.update(id(it) for _, _, it in self._visible_rule_rows)
        students = []
        for key, st in self._index.students.items():
            if file_key != "__ALL__" and str(key[0]) != file_key:
                continue
            if any(id(it) in self._visible_ids for it in st.issues):
                students.append(key)
                continue
            if (self.only_findings.isChecked() or self.flt_type.currentData()
                    or self._filters["urgent_only"] or self._filters["severity"]
                    or self._filters["status"] or not st.records):
                continue
            if self._filters["classroom"] and self._filters["classroom"] != st.class_label:
                continue
            area = self._filters["area"]
            if area and not any(
                area in (r.column_role, r.sub_key) or any(p.name == area for p in self._index.subjects.get(id(r), []))
                for r in st.records
            ):
                continue
            query = self._filters["query"]
            if query.isdecimal():
                if not any(query == rec.student_no for rec in st.records):
                    continue
            elif query and query not in st.title.casefold() and not any(query in r.text.casefold() for r in st.records):
                continue
            students.append(key)
        self.student_view.memo_only = self.mode_combo.currentData() == MarkMode.HIGHLIGHT_MEMO.value
        for panel in (self.student_view, self.duplicate_view):
            panel.refresh(self._index, self._visible_ids, students, self._rules_enabled(), self._filters["area"])
        self.checklist.refresh(self.student_view)
        self.duplicates_action.setText(f"중복 대조  ·  {len(self.duplicate_view.entries)}묶음")
        self.pending_only.setChecked(self.flt_status.currentData() == "todo")
        active = [combo.currentText() for combo in (self.flt_file_combo, self.flt_class, self.flt_area, self.flt_type,
                  self.flt_rule_combo, self.flt_kind_combo, self.flt_status)
                  if combo.currentIndex() > 0 and not (combo is self.flt_status and self.pending_only.isChecked())]
        if self.only_findings.isChecked():
            active.append(self.only_findings.text())
        if self.flt_severity.currentData():
            active.append(self.flt_severity.text())
        if self.chk_show_strict.isChecked() != any(s.spacing_policy == SpacingPolicy.STANDARD for s in self._scans):
            active.append(self.chk_show_strict.text())
        self.more_filters.setText(f"상세 필터 {len(active)}" if active else "상세 필터")
        self.more_filters.setToolTip(" · ".join(active) or "파일, 학급, 과목, 상태와 등급으로 좁히기")
        self.clear_filters.setChecked(not (active or self.urgent_only.isChecked()
                                          or self.pending_only.isChecked() or self.review_search.text()))
        total = len(self._visible_ids)
        checked = len(self._index.reviewed & self._visible_ids)
        self.pending_only.setText(f"미확인 {total - checked}건"
                                  if self._scans and self.flt_status.currentData() in ("", "todo") else "미확인")
        self.progress_count.setText(f"확인 {checked} / {total}건")
        self.review_progress.setRange(0, max(1, total))
        self.review_progress.setValue(checked)
        for widget in (self.review_progress, self.progress_count):
            widget.setToolTip(f"현재 필터 결과 중 미확인 {total - checked}건")
            widget.setVisible(bool(self._scans))
        self.review_views.setTabText(0, f"학생별 검토 ({len(students)})")
        self.review_views.setTabText(1, f"중복 묶음 ({len(self.duplicate_view.entries)})")
        self._update_selected_summary()
        self._update_statistics()

    def _update_statistics(self):
        if self.review_views.currentWidget() is self.review_stats and self._scans:
            docs = list(self._review_exports("visible"))
            self.review_stats.setHtml(review_statistics(docs))
        else:
            self.review_stats.clear()

    def _update_rule_count(self):
        selected = sum(1 for _, _, r in self._all_local_rules if r.selected)
        self.rule_header_lbl.setText(
            f"기재요령 · 구조 점검 — 표시 {len(self._visible_rule_rows)} / 전체 {len(self._all_local_rules)}건 "
            f"(HWPX 형광펜 선택 {selected}건)"
        )

    def _filter_local_rules(self) -> None:
        file_flt = self.flt_file_combo.currentData()
        rule_flt = self.flt_rule_combo.currentData()
        rows = [
            (sk, fn, r)
            for sk, fn, r in self._all_local_rules
            if self.flt_type.currentData() != "spelling"
            and (file_flt == "__ALL__" or sk == file_flt)
            and (rule_flt == "__ALL__" or r.rule_type == rule_flt)
            and self._index.matches(r, **self._filters)
        ]
        self._visible_rule_rows = rows
        self._update_rule_count()
        self.rule_tabs.setTabText(0, f"기재요령 · 구조 점검 ({len(rows)})")

    def _render_local_rule_table(self) -> None:
        rows = self._visible_rule_rows
        self._populating_rule_table = True
        self.rule_table.setRowCount(len(rows))
        for i, (_sk, fname, r) in enumerate(rows):
            can_mark = self._can_mark(r)
            chk_cell = TableCheckCell(i, checked=(r.selected and can_mark), enabled=can_mark)
            chk_cell.toggled_row.connect(self._on_rule_checkbox_toggled)
            self.rule_table.setCellWidget(i, 0, chk_cell)

            self.rule_table.setItem(i, 1, QTableWidgetItem(fname))
            fg, bg = PRIORITIES[guidance(self._index, r).priority]
            self.rule_table.setCellWidget(i, 2, _make_pill_badge(r.severity.value, bg, fg, bg))
            self.rule_table.setItem(i, 3, QTableWidgetItem(r.rule_type))
            self.rule_table.setItem(i, 4, self._location_item(r))
            m_it = QTableWidgetItem(r.matched_text)
            m_it.setForeground(QColor(fg))
            self.rule_table.setItem(i, 5, m_it)
            detail_txt = " · ".join(filter(None, (r.context, r.recommendation, r.basis, r.apply_reason, r.issue_id)))
            d_it = QTableWidgetItem(detail_txt)
            d_it.setToolTip(detail_txt)
            self.rule_table.setItem(i, 6, d_it)
        self._populating_rule_table = False

    def _on_rule_checkbox_toggled(self, row: int, checked: bool) -> None:
        if self._tables_dirty or self._populating_rule_table:
            return
        if 0 <= row < len(self._visible_rule_rows):
            if self.sender() is not self.rule_table.cellWidget(row, 0):
                return
            _, _, rule_item = self._visible_rule_rows[row]
            if self._can_mark(rule_item):
                rule_item.selected = checked
                self._selection_changed()

    def _select_high_rules(self) -> None:
        self._bulk_change((r, r.severity == RuleSeverity.HIGH) for _, _, r in self._visible_rule_rows)

    def _bulk_set_visible_rules(self, checked: bool) -> None:
        self._bulk_change((r, checked) for _, _, r in self._visible_rule_rows)

    def _filter_officers(self) -> None:
        file_flt = self.flt_file_combo.currentData()
        owners = None
        if self.only_findings.isChecked():
            owners = {
                self._index.owner[id(entry[-1])]
                for rows in (self._review_rows, self._visible_rule_rows) for entry in rows
            }
        rows = [
            (sk, fn, o)
            for sk, fn, o in self._all_officer_records
            if not self.flt_type.currentData()
            and (file_flt == "__ALL__" or sk == file_flt)
            and (owners is None or self._index.owner[id(o)] in owners)
            and self._index.matches(o, **self._filters)
        ]
        self._visible_officers = rows
        warn_cnt = sum(1 for _, _, o in rows if o.status != "정상")
        self.rule_tabs.setTabText(1, f"임원기록 기간 대조표 ({len(rows)})")
        self.officer_header_lbl.setText(
            f"임원기록 기간 일괄 대조표 — 총 {len(rows)}건 (정상 {len(rows) - warn_cnt}건 · 확인 필요 {warn_cnt}건)"
        )

    def _render_officer_table(self) -> None:
        rows = self._visible_officers
        self.officer_table.setRowCount(len(rows))
        for i, (_sk, fname, o) in enumerate(rows):
            self.officer_table.setItem(i, 0, QTableWidgetItem(fname))
            self.officer_table.setItem(i, 1, QTableWidgetItem(o.student_name))
            self.officer_table.setItem(i, 2, QTableWidgetItem(o.location))
            self.officer_table.setItem(i, 3, QTableWidgetItem(o.role_text))
            p_it = QTableWidgetItem(o.period_text)
            p_it.setForeground(QColor("#1e3a8a") if o.status == "정상" else QColor("#dc2626"))
            self.officer_table.setItem(i, 4, p_it)
            if o.status == "정상":
                self.officer_table.setCellWidget(i, 5, _make_pill_badge("정상", "#ecfdf5", "#047857", "#a7f3d0"))
            else:
                self.officer_table.setCellWidget(i, 5, _make_pill_badge("확인 필요", "#fef2f2", "#b91c1c", "#fecaca"))
            detail = " / ".join(o.notes) if o.notes else o.context
            d_it = QTableWidgetItem(detail)
            d_it.setToolTip(detail)
            self.officer_table.setItem(i, 6, d_it)

    def _style_review_row(self, row: int, item: SpellIssue, is_wl: bool) -> None:
        foreground = PRIORITIES[guidance(self._index, item).priority][0]
        candidate = not is_wl and not item.selected and item.kind == IssueKind.REVIEW_SPELLING
        for col in (1, 2, 4, 5, 6, 7):
            cell = self.review_table.item(row, col)
            if cell is None:
                continue
            cell.setBackground(QColor("#fffbeb" if candidate and col in (4, 5) else "#ffffff"))
            color = {2: "#006d65", 4: foreground, 5: "#006d65"}.get(col, "#536879")
            cell.setForeground(QColor("#536879" if is_wl else color))
            font = QFont(self.font())
            font.setBold(col in (4, 5) and item.selected and not is_wl)
            cell.setFont(font)

    def _filter_spelling(self) -> None:
        file_flt = self.flt_file_combo.currentData()
        kind_flt = self.flt_kind_combo.currentData()
        show_strict = self.chk_show_strict.isChecked()

        total_strict_hidden = sum(s.count_relaxed_hidden for s in self._scans)
        self.chk_show_strict.setText(f"단순 띄어쓰기·문체·반복어 보기 ({total_strict_hidden}건)")

        visible_pairs: list[tuple[ScanResult, SpellIssue]] = []
        if self.flt_type.currentData() == "rules":
            self._review_rows = []
            return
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
                        and item.kind in (IssueKind.STRICT_SPACING, IssueKind.STYLE_ADVISORY, IssueKind.REPEATED_TERM)
                        and not show_strict
                    ):
                        continue
                if not self._index.matches(item, **self._filters):
                    continue
                visible_pairs.append((sr, item))

        self._review_rows = visible_pairs

    def _render_spell_table(self) -> None:
        visible_pairs = self._review_rows
        self._populating_table = True
        self.review_table.setRowCount(len(visible_pairs))

        for r_idx, (sr, item) in enumerate(visible_pairs):
            is_wl = item.action == IssueAction.WHITELIST_SKIPPED

            chk_cell = TableCheckCell(r_idx, checked=item.selected and markable(item), enabled=markable(item))
            chk_cell.toggled_row.connect(self._on_review_checkbox_toggled)
            self.review_table.setCellWidget(r_idx, 0, chk_cell)

            self.review_table.setItem(r_idx, 1, QTableWidgetItem(sr.source_path.name))
            self.review_table.setItem(r_idx, 2, self._location_item(item))

            guide = guidance(self._index, item)
            fg, bg = PRIORITIES[guide.priority]
            self.review_table.setCellWidget(r_idx, 3, _make_pill_badge(guide.tag, bg, fg, bg))

            orig_disp_text = item.display_original or item.original_word
            orig_it = QTableWidgetItem(_format_space_display(orig_disp_text))
            if item.is_stitched_boundary:
                orig_it.setToolTip("일람표 페이지 잘림 경계를 연결해 검출한 오탈자입니다 (│ = 페이지 잘림 위치).")
            self.review_table.setItem(r_idx, 4, orig_it)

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

            note = item.whitelist_reason if is_wl else " · ".join(dict.fromkeys(filter(None, (
                explanation(item, guide), item.help_text, item.apply_reason, item.issue_id,
            ))))
            note_it = QTableWidgetItem(note)
            note_it.setToolTip(note)
            self.review_table.setItem(r_idx, 7, note_it)

            self._style_review_row(r_idx, item, is_wl)

        self._populating_table = False

    def _on_review_checkbox_toggled(self, row: int, checked: bool) -> None:
        if self._tables_dirty or self._populating_table:
            return
        if 0 <= row < len(self._review_rows):
            if self.sender() is not self.review_table.cellWidget(row, 0):
                return
            _, issue = self._review_rows[row]
            if markable(issue):
                issue.selected = checked
                self._style_review_row(row, issue, False)
                self._selection_changed()

    def _on_review_cell_double_clicked(self, row: int, col: int) -> None:
        if not (0 <= row < len(self._review_rows)):
            return
        _, issue = self._review_rows[row]
        if col == 2:
            self._show_student_issue(issue)
            return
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
        self._edit_issue(issue)

    def _edit_issue(self, issue: SpellIssue):
        if not markable(issue):
            return
        if len(issue.suggestions) > 1:
            choice, ok = QInputDialog.getItem(
                self,
                "교정어 선택 / 직접 입력",
                f"원문 '{_format_space_display(issue.original_word)}'에 적용할 교정어를 선택하거나 직접 입력하세요:",
                list(dict.fromkeys([issue.selected_replacement, *issue.suggestions])),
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
            self._commit_replacement(issue, choice)

    def _commit_replacement(self, issue: SpellIssue, choice: str):
        if not isinstance(issue, SpellIssue) or id(issue) not in self._visible_ids or not self._can_mark(issue):
            return
        # Preserve intentional single/edge spaces for spacing issues.
        if issue.kind == IssueKind.OBVIOUS_SPACING or (choice and not choice.strip()):
            issue.selected_replacement = choice
        else:
            issue.selected_replacement = choice.strip()
        issue.selected = True
        self._bulk_undo.clear()
        self.student_view.drafts.pop(id(issue), None)
        self._refresh_all()

    def _bulk_change(self, decisions):
        previous = []
        for item, checked in decisions:
            if self._can_mark(item) and item.selected != checked:
                previous.append((item, item.selected))
                item.selected = checked
        self._selection_changed()
        self._bulk_undo = previous

    def _undo_bulk(self):
        for item, checked in self._bulk_undo:
            if self._can_mark(item):
                item.selected = checked
        self._selection_changed()

    def _bulk_set_visible_checked(self, checked: bool) -> None:
        excluded = 0
        decisions = []
        for _, issue in self._review_rows:
            if markable(issue):
                if checked and issue.kind == IssueKind.REVIEW_SPELLING:
                    excluded += 1
                    continue
                decisions.append((issue, checked))
        self._bulk_change(decisions)
        if excluded:
            self.status_lbl.setText(f"표기 확인 {excluded}건은 기존 선택을 유지했습니다. 문맥을 보고 개별 선택하세요.")

    def _ignore_selected_word_for_session(self) -> None:
        row = self.review_table.currentRow()
        if not (0 <= row < len(self._review_rows)):
            QMessageBox.information(self, "안내", "이번 검토에서 무시할 항목의 행을 먼저 클릭해 주세요.")
            return
        target_scan, target = self._review_rows[row]
        word = target.original_word
        count = 0
        for scan, it in self._review_rows:
            if scan is target_scan and it.original_word == word and markable(it) and it.selected:
                it.selected = False
                count += 1
        self._selection_changed()
        self.status_lbl.setText(f"{target_scan.source_path.name}에서 동일한 어휘 {count}건을 해제했습니다.")

    def _update_selected_summary(self) -> None:
        mode = MarkMode(self.mode_combo.currentData())
        track_cnt = 0
        memo_cnt = 0
        rule_mark_cnt = 0
        typo_cnt = 0
        review_cnt = 0
        space_cnt = 0
        hidden_cnt = 0
        for sr in self._scans:
            hidden_cnt += sr.count_relaxed_hidden
            if self._rules_enabled():
                rule_mark_cnt += sum(i.selected and markable(i) for i in sr.local_rule_issues)
            for item in sr.spell_issues:
                if item.action == IssueAction.WHITELIST_SKIPPED:
                    continue
                if item.kind in (IssueKind.TYPO, IssueKind.NO_SUGGESTION):
                    typo_cnt += 1
                elif item.kind == IssueKind.REVIEW_SPELLING:
                    review_cnt += 1
                elif item.kind == IssueKind.OBVIOUS_SPACING:
                    space_cnt += 1
                if not item.selected or not markable(item):
                    continue
                has_repl = bool(item.selected_replacement)
                if mode == MarkMode.HYBRID and has_repl:
                    track_cnt += 1
                else:
                    memo_cnt += 1
        total = track_cnt + memo_cnt + rule_mark_cnt
        self.kpi_sel_val.setText(f"{total}건")
        self.kpi_typo_val.setText(f"{typo_cnt}건")
        self.kpi_review_val.setText(f"{review_cnt}건")
        self.kpi_space_val.setText(f"{space_cnt}건")
        self.kpi_hidden_val.setText(f"{hidden_cnt}건")
        rule_part = f" · 기재요령 형광펜 {rule_mark_cnt}건" if rule_mark_cnt else ""
        self.review_count_lbl.setText(f"수정표시 {track_cnt}건 · 형광펜+메모 {memo_cnt}건{rule_part}")
        self.btn_apply.setToolTip(self.review_count_lbl.text() + "\n화면 밖에서 선택한 항목도 결과 사본에 포함됩니다.")
        self.tabs.setTabText(1, f"2. 수정 내용 검토 ({total})")
        all_count = sum(len(s.spell_issues) + len(s.local_rule_issues) for s in self._scans)
        outside = sum(
            x.selected and self._can_mark(x) and id(x) not in self._visible_ids
            for s in self._scans for x in (*s.spell_issues, *s.local_rule_issues)
        )
        scope = f"전체 {all_count}건" if len(self._visible_ids) == all_count else f"표시 {len(self._visible_ids)} / 전체 {all_count}건"
        self.visible_lbl.setText(scope + (f"  ·  화면 밖 선택 {outside}건" if outside else ""))
        self.visible_lbl.setToolTip(self.visible_lbl.text())
        self.visible_lbl.setStyleSheet("font-size: 13px; " + (
            "color: #904800; font-weight: bold;" if outside else "color: #536879;"
        ))
        self.selected_count.setText(f"사본 반영 선택 {total}건")
        self.selected_count.setToolTip(self.review_count_lbl.text())
        self.show_selected.setVisible(bool(outside))
        writable = any(not s.read_only_reason for s in self._scans)
        self.btn_apply.setText("저장 전 확인" if writable or not self._scans else "검토 전용")
        self.btn_apply.setVisible(writable or not self._scans)
        style = "primaryBtn" if not writable and self._scans else ""
        if self.btn_export_review.objectName() != style:
            self.btn_export_review.setObjectName(style)
            self.btn_export_review.setIcon(icon("export", "#ffffff" if style else "#006d65"))
            self.btn_export_review.style().unpolish(self.btn_export_review)
            self.btn_export_review.style().polish(self.btn_export_review)

    def _review_exports(self, scope):
        visible_officers = {id(o) for _, _, o in self._visible_officers}

        def include(item):
            if scope == "visible":
                return id(item) in self._visible_ids or id(item) in visible_officers
            if scope == "selected":
                return not isinstance(item, OfficerRecord) and item.selected and self._can_mark(item)
            if scope == "done":
                return id(item) in self._index.reviewed
            return scope == "all"

        for scan in self._scans:
            spells = [i for i in scan.spell_issues if include(i)]
            rules = [i for i in scan.local_rule_issues if include(i)]
            officers = [i for i in scan.officer_records if include(i)]
            if scope == "all" or spells or rules or officers:
                yield scan, spells, rules, officers

    def _print_review(self):
        docs = list(self._review_exports("visible"))
        if not docs:
            QMessageBox.information(self, "검토 목록", "현재 필터에 맞는 항목이 없습니다.")
            return
        try:
            print_preview(self, docs)
        except Exception as exc:
            QMessageBox.warning(self, "인쇄 미리보기 실패", str(exc))

    def _export_review(self, *, combined=False):
        from .reporter import export_review_report

        choices = {
            "현재 필터에 맞는 항목": "visible", "전체 파일의 모든 항목": "all",
            "확인을 완료한 항목": "done", "문서 반영을 선택한 항목": "selected",
        }
        selected, ok = QInputDialog.getItem(
            self, "검토 목록 엑셀로 저장", "통합 내보내기 범위" if combined else "파일별 내보내기 범위", list(choices), 0, False,
        )
        if not ok:
            return
        docs = list(self._review_exports(choices[selected]))
        if not docs:
            QMessageBox.information(self, "검토 목록", "선택한 범위의 항목이 없습니다.")
            return
        count = sum(len(s) + len(r) for _, s, r, _ in docs)
        officers = sum(len(o) for _, _, _, o in docs)
        if combined:
            from .reporter import export_combined_report

            path, _ = QFileDialog.getSaveFileName(
                self, f"{selected} · 파일 {len(docs)}개 · 지적 {count}건 · 임원기록 {officers}건",
                "통합_검토목록.xlsx", "엑셀 통합 문서 (*.xlsx)",
            )
            if not path:
                return
            try:
                saved = export_combined_report(docs, Path(path).with_suffix(".xlsx"))
            except Exception as exc:
                QMessageBox.warning(self, "통합 엑셀 저장 실패", str(exc))
                return
            QMessageBox.information(self, "통합 엑셀 저장", f"통합 검토 목록을 저장했습니다.\n{saved}")
            return
        folder = QFileDialog.getExistingDirectory(
            self, f"{selected} · 파일 {len(docs)}개 · 지적 {count}건 · 임원기록 {officers}건을 저장할 폴더",
        )
        if not folder:
            return
        written, failed = [], []
        for scan, spells, rules, records in docs:
            path = Path(folder) / f"{scan.source_path.stem}_검토목록.xlsx"
            try:
                written.append(str(export_review_report(scan, path, spells, rules, records)))
            except Exception as exc:
                failed.append(f"{scan.source_path.name} · {exc}")
        show = QMessageBox.warning if failed else QMessageBox.information
        show(self, "검토 목록 저장", f"저장 {len(written)}개 · 실패 {len(failed)}개\n" + "\n".join(failed + written))

    def _save_estimates(self):
        """Estimate edits without modifying review decisions or touching source files."""
        options = replace(
            self._scan_options or CheckOptions(), mark_mode=MarkMode(self.mode_combo.currentData()),
            apply_selected_rule_issues=self._rules_enabled(),
        )
        estimates, warnings = [], []
        for sr in self._scans:
            if sr.read_only_reason:
                estimates.append(SaveEstimate(sr.source_path, read_only_reason=sr.read_only_reason))
                continue
            selected = [x for x in (*sr.spell_issues, *sr.local_rule_issues) if x.selected and self._can_mark(x)]
            outside = sum(id(x) not in self._visible_ids for x in selected)
            originals = {
                (seg.section_name, seg.para_uid): seg.orig_para_text.replace("\n", " ")
                for para in sr.staged_paragraphs for seg in para.segments
            }
            plan = compile_review_plan(
                originals, [replace(i) for i in selected if isinstance(i, SpellIssue)],
                [replace(i) for i in selected if isinstance(i, LocalRuleIssue)],
                options, protected=set(), breaks={},
            )
            warnings.extend(f"{sr.source_path.name}   {w}" for w in plan.warnings)
            corrections = sum(len(p.corrections) for p in plan.paragraphs.values())
            memos = len({id(op.issue) for p in plan.paragraphs.values() for op in p.annotations})
            skipped = len(selected) - corrections - memos
            review_only = sum(not self._can_mark(i) for i in (*sr.spell_issues, *sr.local_rule_issues))
            estimates.append(SaveEstimate(sr.source_path, corrections, memos, skipped, review_only, outside))
        return estimates, warnings

    def _preview_apply(self):
        estimates, warnings = self._save_estimates()
        return [entry.line() for entry in estimates], warnings

    def _confirm_apply(self):
        estimates, warnings = self._save_estimates()
        dialog = SavePreviewDialog(self, estimates, warnings, len(self.student_view.drafts),
                                   self.out_dir_edit.text().strip())
        confirmed = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        return confirmed

    def _stop_apply(self):
        if self._apply_worker:
            self._apply_worker.request_cancel()
            self.btn_stop_apply.setEnabled(False)
            self.status_lbl.setText("결과 생성을 중단하는 중입니다.")

    def _start_apply(self) -> None:
        if self._busy() or self._closing or not self._scans or self._batch_cancelled or not self._confirm_apply():
            return
        out = self._collect_options()
        opts = replace(
            self._scan_options or out, output_dir=out.output_dir,
            mark_mode=out.mark_mode, generate_xlsx_report=out.generate_xlsx_report,
        )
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
        self._last_results = []
        self._row_messages.clear()
        self.result_detail.clear()
        self.result_table.setRowCount(0)
        self.result_table.setRowCount(len(self._scans))
        self._on_result_row_selected()
        for r, sr in enumerate(self._scans):
            self.result_table.setItem(r, 0, QTableWidgetItem(sr.source_path.name))
            self.result_table.setCellWidget(r, 1, _make_pill_badge("생성 중", "#eff6ff", "#1d4ed8", "#bfdbfe"))
            for c in range(2, 8):
                d = QTableWidgetItem("-")
                d.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.result_table.setItem(r, c, d)

        self.result_banner_lbl.setText("선택한 항목만 백그라운드에서 한글 수정표시 파일로 생성하고 있습니다...")
        self.result_banner_lbl.setStyleSheet("color: #1e3a8a; font-size: 15px; font-weight: bold; background: transparent;")
        self.tabs.setCurrentIndex(2)

        self._apply_worker = ApplyWorkerThread(list(self._scans), opts)
        self._apply_worker.progress_changed.connect(self._on_worker_progress)
        self._apply_worker.file_done.connect(self._on_apply_file_done)
        self._apply_worker.file_failed.connect(self._on_apply_file_failed)
        self._apply_worker.file_readonly.connect(self._on_apply_readonly)
        self._apply_worker.finished.connect(self._on_worker_finished, Qt.ConnectionType.QueuedConnection)
        self._apply_worker.start()

    @Slot(int, object)
    def _on_apply_file_done(self, row: int, res: CheckResult) -> None:
        self._row_results[row] = res
        withheld = [x for x in (*res.spell_issues, *res.local_rule_issues)
                    if x.selected and x.action == IssueAction.REPORT_ONLY]
        details = [
            f"{res.source_path.name} · {res.engine_mode} · {res.school_year}학년도 {LEVEL_NAMES.get(res.school_level, '')}",
            *res.warnings, *[f"{x.issue_id}  {x.apply_reason or '위치 미확정'}" for x in withheld],
            " · ".join(res.inspection_scope), str(res.output_hwpx_path or ""), str(res.xlsx_report_path or ""),
        ]
        self._row_messages[row] = "\n".join(filter(None, details))
        if res.warnings or withheld:
            status = "일부 완료" if withheld or any("실패" in w for w in res.warnings) else "안내 확인"
            badge = _make_pill_badge(status, "#fffbeb", "#92400e", "#fcd34d")
        else:
            badge = _make_pill_badge("완료", "#ecfdf5", "#047857", "#a7f3d0")
        badge.setToolTip(self._row_messages[row])
        self.result_table.setCellWidget(row, 1, badge)
        hm_total = res.count_highlight_memo + res.count_rule_marked
        rule_disp = (
            f"{len(res.local_rule_issues)}건 (표시 {res.count_rule_marked}건)"
            if res.count_rule_marked
            else f"{len(res.local_rule_issues)}건"
        )
        vals = [
            f"{res.count_track_changed}건",
            f"{hm_total}건",
            f"{res.count_user_skipped}건",
            f"{res.count_whitelist_skipped}건",
            rule_disp,
            f"{res.elapsed_sec:.1f}초",
        ]
        for col, txt in enumerate(vals, start=2):
            it = QTableWidgetItem(txt)
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if col == 3 and res.count_rule_marked:
                it.setToolTip(
                    f"오탈자 형광펜+메모 {res.count_highlight_memo}건 + 기재요령 형광펜+메모 {res.count_rule_marked}건"
                )
            self.result_table.setItem(row, col, it)
        if self.result_table.currentRow() < 0:
            self.result_table.selectRow(row)
        self._on_result_row_selected()

    @Slot(int, str)
    def _on_apply_readonly(self, row: int, reason: str) -> None:
        self._row_messages[row] = f"검토 전용 · {reason}\n2단계의 [검토 목록 저장 · 인쇄]를 이용하세요."
        self.result_table.setCellWidget(row, 1, _make_pill_badge("검토 전용", "#eff6ff", "#1e40af", "#bfdbfe"))
        self._on_result_row_selected()

    @Slot(int, str, str)
    def _on_apply_file_failed(self, row: int, _name: str, err: str) -> None:
        status = "취소" if err == "취소됨" else "실패"
        badge = _make_pill_badge(status, "#fef2f2", "#b91c1c", "#fecaca")
        badge.setToolTip(err)
        self._row_messages[row] = err
        self._row_results.pop(row, None)
        self.result_table.setCellWidget(row, 1, badge)
        if self.result_table.currentRow() < 0:
            self.result_table.selectRow(row)
        self._on_result_row_selected()

    def _on_all_applied(self, results: list[CheckResult], fail_count: int, fatal_error: str) -> None:
        self._last_results = list(results)
        if self._closing:
            return
        self._set_busy(False, active_tab=2)
        self.btn_apply.setEnabled(True)
        self._refresh_file_count()
        self._refresh_all()
        cancelled = sum(msg == "취소됨" for msg in self._row_messages.values())
        warned = sum(bool(r.warnings) for r in results)
        if fatal_error:
            for row, scan in enumerate(self._scans):
                if row not in self._row_messages:
                    self._on_apply_file_failed(row, scan.source_path.name, fatal_error)
        if results:
            self.btn_save_all.setEnabled(True)
            self.btn_save_zip.setEnabled(True)
            self.btn_save_all.setText(
                "HWPX 사본 다른 이름으로 저장"
                if len(results) == 1
                else f"{len(results)}개 결과 파일 한 폴더로 받기..."
            )
            self._on_result_row_selected()
            tc = sum(r.count_track_changed for r in results)
            hm = sum(r.count_highlight_memo for r in results)
            rm = sum(r.count_rule_marked for r in results)
            notes = [f"저장 {len(results)}개"]
            readonly = sum(bool(x.read_only_reason) for x in self._scans)
            if readonly:
                notes.append(f"검토 전용 {readonly}개")
            if warned:
                notes.append(f"안내 확인 {warned}개")
            if fail_count:
                notes.append(f"실패 {fail_count}개")
            if cancelled:
                notes.append(f"취소 {cancelled}개")
            notes.extend((f"수정표시 {tc}건", f"형광펜+메모 {hm}건", f"기재요령 형광펜 {rm}건"))
            self.result_banner_lbl.setText(" · ".join(notes))
            color = "#92400e" if warned or fail_count or cancelled else "#047857"
            self.result_banner_lbl.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: bold;")
            self.tabs.setTabText(2, f"3. 결과 파일 받기 ({len(results)})")
        else:
            self.result_banner_lbl.setText(f"저장한 결과가 없습니다. 실패 {fail_count}개 · 취소 {cancelled}개")
            self.result_banner_lbl.setStyleSheet("color: #b91c1c; font-size: 15px; font-weight: bold;")
        if fatal_error:
            self.result_detail.setPlainText(fatal_error)
        self._on_progress(100, self.result_banner_lbl.text())

    def _selected_result(self) -> CheckResult | None:
        return self._row_results.get(self.result_table.currentRow())

    def _on_result_row_selected(self) -> None:
        res = self._selected_result()
        self.result_detail.setPlainText(self._row_messages.get(self.result_table.currentRow(), ""))
        if res is None:
            for counter in self.result_counts:
                counter.setText("—")
        else:
            held = sum(item.selected and item.action == IssueAction.REPORT_ONLY
                       for item in (*res.spell_issues, *res.local_rule_issues))
            self.result_counts[0].setText(f"{res.count_track_changed}건")
            self.result_counts[1].setText(f"{res.count_highlight_memo + res.count_rule_marked}건")
            self.result_counts[2].setText(f"{held}건")
        hwpx = res.output_hwpx_path if res else None
        xlsx = res.xlsx_report_path if res else None
        self.btn_open_hwpx.setEnabled(bool(hwpx and hwpx.is_file()))
        self.btn_open_dir.setEnabled(bool(hwpx and hwpx.parent.is_dir()))
        self.btn_open_xlsx.setEnabled(bool(xlsx and xlsx.is_file()))

    def _save_results_to_folder_or_file(self) -> None:
        try:
            self._copy_results()
        except OSError as exc:
            QMessageBox.warning(self, "결과 복사 실패", str(exc))

    def _copy_results(self) -> None:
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
                if dst.exists() and any(
                    src.exists() and dst.samefile(src) for src in {*self._files, *(s.source_path for s in self._scans)}
                ):
                    QMessageBox.warning(self, "원본 보호", "원본 문서와 다른 이름이나 폴더를 선택하세요.")
                    return
                if dst.exists():
                    dst = _unique_dest_file(dst.parent, dst.name)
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
        try:
            self._export_zip()
        except OSError as exc:
            QMessageBox.warning(self, "ZIP 저장 실패", str(exc))

    def _export_zip(self) -> None:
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
        dst = _unique_dest_file(dst.parent, dst.name)
        with zipfile.ZipFile(dst, "x", zipfile.ZIP_DEFLATED) as zf:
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
        if res and res.output_hwpx_path and res.output_hwpx_path.is_file():
            self._safe_startfile(res.output_hwpx_path)

    def _open_selected_xlsx(self) -> None:
        res = self._selected_result()
        if res and res.xlsx_report_path and res.xlsx_report_path.exists():
            self._safe_startfile(res.xlsx_report_path)

    def _open_selected_dir(self) -> None:
        res = self._selected_result()
        if res and res.output_hwpx_path and res.output_hwpx_path.parent.is_dir():
            self._safe_startfile(res.output_hwpx_path.parent)


def configure_desktop(app: QApplication) -> None:
    # Keep the native controls and table palette consistent with the light sheet.
    # This style hint is scoped to this application.
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setStyle("Fusion")
    app.setFont(QFont("맑은 고딕", 10))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    initial_files = [Path(a) for a in args if not a.startswith("-") and Path(a).exists()]
    app = QApplication(sys.argv)
    configure_desktop(app)
    win = MainWindow(initial_files=initial_files)
    app.aboutToQuit.connect(win._shutdown)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
