"""Searchable per-check filters and school-specific review preferences."""
from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from .desktop_style import ModernSpinBox
from .rule_catalog import RULES
from .settings import AppSettings


_TITLES = {
    "ban-cert": "시험·외부 실적", "ban-cert-test": "인증시험·인증서", "ban-license": "자격증·승품·승단",
    "ban-org": "기관·장소 이름", "ban-univ": "특정 대학", "ban-lang": "어학·한자시험",
    "ban-award": "수상 실적", "ban-parent": "친족 직업·직위", "ban-user": "학교 추가 금칙어",
    "ban-brand": "상호·서비스·주소", "ban-lecturer": "강사·인물명",
    "ban-contest": "대회 참가", "ban-paper": "논문·학회 발표", "ban-book": "출간·발간",
    "ban-ip": "지식재산권", "ban-abroad": "해외 활동 실적", "ban-abroad-w": "해외 일반 표현",
    "ban-scholar": "장학생·장학금", "ban-donate": "기부·성금", "ban-mooc": "온라인 공개강좌",
    "ban-after-subj": "방과후학교 · 교과", "ban-after-etc": "방과후학교 · 교과 외",
    "ban-gifted": "영재·발명교육", "fm-hanja": "한자 표기", "fm-period": "마침표 누락",
    "dup-self": "학생 내 동일 문장", "dup-word": "연속 단어", "dup-peer-sent": "학생 간 긴 문장",
    "calendar": "달력 날짜", "perspective": "서술 시점",
}
_EXTRAS = {
    "att-len": ("출결 분량", "출결 특기사항의 입력 분량"),
    "att-word": ("개근 관련 표현", "정근·여러 해 개근 등"),
    "att-perfect": ("개근과 출결 수치", "개근이면서 결석 등 수치가 양수인 경우"),
    "att-perfect-miss": ("개근 누락", "마감 후 · 네 항목이 모두 0인 경우"),
    "att-reason": ("결석 사유", "마감 후 · 결석 일수가 양수이고 특기사항이 비어 있는 경우"),
    "att-days": ("수업일수", "학급 대조 및 마감 후 설정한 일수와 비교"),
    "vol-len": ("봉사 내용 분량", "실적별 활동 내용"),
    "vol-eval": ("봉사 감상·평가", "객관적 활동 내용인지 확인"),
    "vol-hours": ("봉사 시간", "실적별 시간 및 같은 날의 합계"),
    "att-disease": ("건강 관련 표현", "민감 기재 · 출결 사유 노출 범위"),
    "sv-stay": ("집행정지 표현", "민감 기재 · 담당자 확인용"),
    "sv-place": ("조치 기재 영역", "민감 기재 · 저학년 및 학년 확인 필요"),
    "sv-date": ("조치 결정일", "민감 기재 · 고학년 날짜와 영역 대조"),
    "typo": ("기본 오타 목록", "내장 표기 사전 · 한글 자체 검사와 별도"),
    "typo-user": ("학교 교정어", "아래에 등록한 오표기와 교정어"),
    "josa": ("조사 호응", "로컬 받침·조사 검사"),
    "fm-space": ("문장부호 공백", "로컬 문장부호 앞뒤와 괄호 안쪽 공백"),
    "fm-space2": ("연속 공백", "로컬 두 칸 이상 공백"),
}


def rule_rows() -> dict[str, tuple[str, str]]:
    rows = {key: (_TITLES.get(key, spec.title), spec.basis) for key, spec in RULES.items()}
    return dict(sorted({**rows, **_EXTRAS}.items()))


def parse_corrections(text: str) -> dict[str, str]:
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        pair = re.split(r"\s*(?:->|→|=)\s*", line.strip())
        if (len(pair) != 2 or not all(pair) or pair[0] == pair[1]
                or not all(x.isprintable() for x in pair) or len(pair[0]) > 80 or len(pair[1]) > 120):
            raise ValueError(f"학교 교정어 {n}번째 줄을 확인하세요. 오표기 = 교정어 형식으로 각각 80자, 120자 이내로 입력하세요.")
        original, replacement = pair
        if original in out and out[original] != replacement:
            raise ValueError(f"학교 교정어 {n}번째 줄에 같은 오표기의 다른 교정어가 있습니다.")
        out[original] = replacement
    return out


def _priority(key: str) -> str:
    if key in RULES:
        return RULES[key].severity.value
    if key in {"att-reason", "att-perfect-miss", "vol-eval"}:
        return "참고"
    if key in {"att-days", "vol-hours"}:
        return "확인·참고"
    if key in {"typo", "typo-user", "josa", "fm-space", "fm-space2"}:
        return "맞춤법"
    return "확인 권장"


class RuleSettingsTab(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.sections = QTabWidget()
        layout.addWidget(self.sections)
        filters = QWidget()
        self.sections.addTab(filters, "개별 기준")
        rule_layout = QVBoxLayout(filters)
        hint = QLabel("검사 묶음을 켠 경우에만 여기서 선택한 기준이 적용됩니다. 유사 표현·민감 기재·붙여넣기 흔적은 ‘학교 기준·교정어’에서 별도로 켜세요. 한글 자체 맞춤법은 별도입니다.")
        hint.setWordWrap(True)
        rule_layout.addWidget(hint)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("검사명·판정 기준·코드로 찾기")
        row.addWidget(self.search, 1)
        self.count = QLabel()
        row.addWidget(self.count)
        for caption, state in (("표시 항목 선택", True), ("표시 항목 해제", False)):
            button = QPushButton(caption)
            button.clicked.connect(lambda _, v=state: self._set_results(v))
            row.addWidget(button)
        rule_layout.addLayout(row)
        self.rows = rule_rows()
        self.table = QTableWidget(len(self.rows), 4)
        self.table.setHorizontalHeaderLabels(["검사 항목", "판정 기준", "코드", "기본 등급"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.verticalHeader().hide()
        self.table.setColumnWidth(0, 200)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(2, 136)
        self.table.setColumnWidth(3, 96)
        for i, (key, (title, note)) in enumerate(self.rows.items()):
            for j, value in enumerate((title, note, key, _priority(key))):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if j == 0:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(Qt.CheckState.Checked)
                self.table.setItem(i, j, item)
        rule_layout.addWidget(self.table)
        self.search.textChanged.connect(self._filter)
        self.table.itemChanged.connect(self._update)

        school = QWidget()
        self.sections.addTab(school, "학교 기준·교정어")
        sl = QVBoxLayout(school)
        days = QHBoxLayout()
        days.addWidget(QLabel("마감 후 수업일수 하한"))
        self.days = ModernSpinBox()
        self.days.setRange(0, 366)
        self.days.setSpecialValueText("미사용")
        self.days.setSuffix("일")
        days.addWidget(self.days)
        days.addWidget(QLabel("출결 검사를 켠 경우에만 적용"))
        days.addStretch()
        sl.addLayout(days)
        self.near = QCheckBox("긴 문장의 유사 표현 추가 비교  (같은 반·영역의 제한된 부사형 차이 · 검토 전용)")
        sl.addWidget(self.near)
        self.paste = QCheckBox("대화형 문구·붙여넣기 흔적 검토  (작성자 판정 불가)")
        self.private = QCheckBox("민감 기재 확인  (2026 초등 · 건강 관련 표현 및 조치사항 · 검토 전용)")
        sl.addWidget(self.paste)
        sl.addWidget(self.private)
        notice = QLabel("민감 기재 안내에는 원문을 싣지 않습니다. 학생 정보가 포함된 문서와 보고서의 보관·전달에 주의하세요.")
        notice.setWordWrap(True)
        sl.addWidget(notice)
        sl.addWidget(QLabel("허용 기관명  ·  줄바꿈 또는 쉼표로 구분"))
        self.orgs = QPlainTextEdit()
        self.orgs.setPlaceholderText("기관명 전체를 입력하세요.")
        sl.addWidget(self.orgs, 1)
        sl.addWidget(QLabel("학교 교정어  ·  한 줄에 한 쌍씩 입력  ·  로컬 조사·오타 검사가 켜지면 제안"))
        self.pairs = QPlainTextEdit()
        self.pairs.setPlaceholderText("예) 학습일찌 = 학습일지")
        sl.addWidget(self.pairs, 2)
        from .spelling_pairs import spelling_reference
        lookup = QWidget()
        self.sections.addTab(lookup, "기본 표기 목록")
        ll = QVBoxLayout(lookup)
        ll.addWidget(QLabel("오표기와 제안 예시입니다. 실제 검사는 문맥, 단어 경계, 허용어를 고려합니다."))
        query = QLineEdit()
        query.setPlaceholderText("오표기 또는 교정어 검색")
        ll.addWidget(query)
        examples = QPlainTextEdit()
        examples.setReadOnly(True)
        ll.addWidget(examples)
        self.examples = spelling_reference()
        query.textChanged.connect(lambda value: examples.setPlainText(
            "\n".join(x for x in self.examples if value.strip().casefold() in x.casefold())))
        examples.setPlainText("\n".join(self.examples))

    def _filter(self, text):
        for i, (key, (title, note)) in enumerate(self.rows.items()):
            self.table.setRowHidden(i, text.strip().casefold() not in f"{title} {key} {note} {_priority(key)}".casefold())
        self._update()

    def _update(self):
        count = sum(self.table.item(i, 0).checkState() == Qt.CheckState.Checked for i in range(len(self.rows)))
        self.count.setText(f"선택 {count} / {len(self.rows)}")

    def _set_results(self, on):
        for i in range(len(self.rows)):
            if not self.table.isRowHidden(i):
                self.table.item(i, 0).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def load(self, cfg: AppSettings):
        self.days.setValue(cfg.min_school_days)
        self.private.setChecked(cfg.check_private_records)
        self.paste.setChecked(cfg.check_paste_traces)
        self.near.setChecked(cfg.check_near_duplicates)
        self.orgs.setPlainText("\n".join(cfg.allowed_organizations))
        self.pairs.setPlainText("\n".join(f"{k} = {v}" for k, v in cfg.school_corrections.items()))
        self.search.clear()
        for row, key in enumerate(self.rows):
            state = Qt.CheckState.Unchecked if key in cfg.disabled_rules else Qt.CheckState.Checked
            self.table.item(row, 0).setCheckState(state)
        self._update()

    def values(self):
        try:
            pairs = parse_corrections(self.pairs.toPlainText())
        except ValueError:
            self.sections.setCurrentIndex(1)
            self.pairs.setFocus()
            raise
        return dict(
            check_near_duplicates=self.near.isChecked(),
            min_school_days=self.days.value(), check_paste_traces=self.paste.isChecked(),
            check_private_records=self.private.isChecked(),
            allowed_organizations=list(dict.fromkeys(
                s.strip() for s in re.split(r"[,\n]", self.orgs.toPlainText()) if s.strip())),
            school_corrections=pairs,
            disabled_rules=[key for row, key in enumerate(self.rows)
                            if self.table.item(row, 0).checkState() != Qt.CheckState.Checked],
        )
