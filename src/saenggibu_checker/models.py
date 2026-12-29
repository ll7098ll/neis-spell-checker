"""Core data models for 2-stage (Scan/Review -> Selective Apply) offline school-record spellchecker."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable


class MarkMode(str, Enum):
    """How approved spelling issues are marked in the output HWPX copy."""

    HYBRID = "hybrid"  # 대치어 있음 -> 변경 내용 추적(수정표시), 대치어 없음 -> 형광펜+메모
    HIGHLIGHT_MEMO = "highlight_memo"  # 원문 변경 0%, 모든 선택 항목에 형광펜 + 사유/추천어 메모


class SpacingPolicy(str, Enum):
    """How strictly spacing suggestions from Hancom spellchecker are surfaced."""

    SCHOOL_RELAXED = "school_relaxed"  # 생기부 맞춤: 실제 오탈자 + 두타 띄어쓰기·문장부호 공백·조사 분리만 기본 포함
    STANDARD = "standard"  # 한글 기본: 모든 붙여쓰기/띄어쓰기 제안 포함


class IssueKind(str, Enum):
    """Fine-grained classification of each detected item for teacher review."""

    TYPO = "심각한 오탈자"  # 철자/입력오타/어미·조사 오류 등 명백한 오탈자
    NO_SUGGESTION = "오탈자 의심(대치어 없음)"  # 심한 오타 등 추천어 없음
    OBVIOUS_SPACING = "연속 공백·명백한 띄어쓰기"  # 2칸 이상 연속 공백, 전각 공백, 문장부호 앞 공백, 조사·어미 분리
    STYLE_ADVISORY = "문체·표기 권고(유연 제외)"  # 순화어·외래어·문체 등 심각한 오탈자가 아닌 권고
    STRICT_SPACING = "단순 띄어쓰기(유연 제외)"  # 붙여 쓴 복합어/어절을 떼어 쓰라는 엄격한 제안


class IssueAction(str, Enum):
    """Outcome action taken when applying a reviewed issue."""

    PENDING = "검토 대기"
    TRACK_CHANGED = "수정표시"
    HIGHLIGHT_MEMO = "형광펜+메모"
    WHITELIST_SKIPPED = "화이트리스트 제외"
    USER_SKIPPED = "사용자 미선택"
    SPACING_RELAXED_SKIPPED = "생기부 띄어쓰기 완화 제외"
    REPORT_ONLY = "리포트 기록(위치 미매칭)"


@dataclass(slots=True)
class CheckOptions:
    """User-configurable options for scanning & applying fixes."""

    mark_mode: MarkMode = MarkMode.HYBRID
    spacing_policy: SpacingPolicy = SpacingPolicy.SCHOOL_RELAXED
    auto_extract_student_names: bool = True
    enable_local_rules: bool = True
    generate_xlsx_report: bool = True
    whitelist_words: list[str] | None = None
    forbidden_words: list[str] | None = None
    allowed_english_nouns: list[str] | None = None
    allowed_units: list[str] | None = None
    negative_behavior_words: list[str] | None = None
    check_nominal_ending: bool = True
    check_english_limit: bool = True
    check_special_chars: bool = True
    check_negative_behavior: bool = True
    check_forbidden_words: bool = True
    output_dir: Path | None = None
    step_timeout_sec: float = 15.0
    max_steps: int = 5000
    stealth_background: bool = True  # Run Hancom invisibly in background (zero visible window / focus steal)


@dataclass(slots=True)
class SpellIssue:
    """A single candidate finding from Hancom spellchecker or local obvious-spacing detector."""

    index: int
    original_word: str
    suggestions: list[str]
    selected_replacement: str
    category: str
    help_text: str
    context: str
    action: IssueAction = IssueAction.PENDING
    kind: IssueKind = IssueKind.TYPO
    selected: bool = True  # Checked by default for teacher review -> apply
    raw_saveblock: str = ""
    context_anchor: str = ""  # Unique single-line surrounding phrase for exact Stage-2 lookup
    staged_para_idx: int = -1  # 0-based index into Stage-1 staged narrative lines (-1 if unknown)
    staged_para_text: str = ""  # Full clean single-line text of the staged paragraph
    staged_para_dup_rank: int = 0  # 0-based rank among identical staged paragraph lines in document
    char_start: int = -1  # Exact start char offset inside staged line
    char_end: int = -1  # Exact end char offset inside staged line
    hwp_pos: tuple[int, int, int] = (0, 0, 0)  # (list_id, para_id, end_pos) in scan document
    student_hint: str = ""
    memo_attached: bool = False
    whitelist_reason: str = ""
    source_detector: str = "한글 맞춤법"  # "한글 맞춤법" | "로컬 연속공백/부호 검사"


@dataclass(slots=True)
class LocalRuleIssue:
    """A finding from 100% local deterministic school-record rules (Non-AI, No-API)."""

    rule_type: str  # "기재 금지어" | "명사형 어미" | "영문 표기" | "특수문자 지양" | "누가기록 확인"
    location: str  # 예: "김하윤 · 행동특성 및 종합의견 (표1)"
    matched_text: str
    context: str
    recommendation: str


@dataclass(slots=True)
class CellRecord:
    """Extracted text record from an HWPX table cell or body paragraph."""

    location: str
    text: str
    table_index: int | None = None
    row_index: int | None = None
    col_index: int | None = None
    student_name: str = ""
    column_role: str = ""  # e.g. "교과학습발달상황", "창의적 체험활동", "봉사활동", "행동특성 및 종합의견", "헤더", "메타"
    is_system_cell: bool = False
    is_page_continuation: bool = False  # True when row has no student name (continued from previous page)


@dataclass(slots=True)
class ScanResult:
    """Stage 1 (Scan/Analysis) result presented to the teacher before applying changes."""

    source_path: Path
    working_hwpx_path: Path  # Temporary read-only scan copy (original is NEVER touched)
    source_sha256: str
    hwp_version: str
    spacing_policy: SpacingPolicy
    auto_student_names: list[str] = field(default_factory=list)
    spell_issues: list[SpellIssue] = field(default_factory=list)
    local_rule_issues: list[LocalRuleIssue] = field(default_factory=list)
    elapsed_sec: float = 0.0
    warnings: list[str] = field(default_factory=list)
    cancelled: bool = False

    @property
    def count_selected(self) -> int:
        return sum(1 for x in self.spell_issues if x.selected and x.action != IssueAction.WHITELIST_SKIPPED)

    @property
    def count_relaxed_hidden(self) -> int:
        return sum(
            1 for x in self.spell_issues
            if x.kind in (IssueKind.STRICT_SPACING, IssueKind.STYLE_ADVISORY)
            and x.action != IssueAction.WHITELIST_SKIPPED
        )

    @property
    def count_strict_spacing(self) -> int:
        return self.count_relaxed_hidden


@dataclass(slots=True)
class CheckResult:
    """Stage 2 (Apply) final output result for one document."""

    source_path: Path
    output_hwpx_path: Path
    xlsx_report_path: Path | None = None
    source_sha256_before: str = ""
    source_sha256_after: str = ""
    hwp_version: str = ""
    mark_mode: MarkMode = MarkMode.HYBRID
    spacing_policy: SpacingPolicy = SpacingPolicy.SCHOOL_RELAXED
    auto_student_names: list[str] = field(default_factory=list)
    spell_issues: list[SpellIssue] = field(default_factory=list)
    local_rule_issues: list[LocalRuleIssue] = field(default_factory=list)
    elapsed_sec: float = 0.0
    warnings: list[str] = field(default_factory=list)
    cancelled: bool = False

    @property
    def count_track_changed(self) -> int:
        return sum(1 for x in self.spell_issues if x.action == IssueAction.TRACK_CHANGED)

    @property
    def count_highlight_memo(self) -> int:
        return sum(1 for x in self.spell_issues if x.action == IssueAction.HIGHLIGHT_MEMO)

    @property
    def count_whitelist_skipped(self) -> int:
        return sum(1 for x in self.spell_issues if x.action == IssueAction.WHITELIST_SKIPPED)

    @property
    def count_user_skipped(self) -> int:
        return sum(
            1 for x in self.spell_issues
            if x.action in (IssueAction.USER_SKIPPED, IssueAction.SPACING_RELAXED_SKIPPED)
        )

    @property
    def count_report_only(self) -> int:
        return sum(1 for x in self.spell_issues if x.action == IssueAction.REPORT_ONLY)

    @property
    def source_integrity_ok(self) -> bool:
        return bool(self.source_sha256_before) and self.source_sha256_before == self.source_sha256_after


ProgressCallback = Callable[[int, str], None]
