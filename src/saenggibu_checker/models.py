"""Core data models for 2-stage (Scan/Review -> Selective Apply) offline school-record spellchecker."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .f8_snapshot import F8Snapshot


class MarkMode(str, Enum):
    """How approved spelling issues are marked in the output HWPX copy."""

    HYBRID = "hybrid"  # 대치어 있음 -> 변경 내용 추적(수정표시), 대치어 없음 -> 형광펜+메모
    HIGHLIGHT_MEMO = "highlight_memo"  # 원문 변경 0%, 모든 선택 항목에 형광펜 + 사유/추천어 메모


class SpacingPolicy(str, Enum):
    """How strictly spacing suggestions from Hancom spellchecker are surfaced."""

    SCHOOL_RELAXED = "school_relaxed"  # 생기부 맞춤: 실제 오탈자 + 연속 공백·문장부호 공백·조사 분리만 기본 포함
    STANDARD = "standard"  # 한글 기본: 모든 붙여쓰기/띄어쓰기 제안 포함


class RuleSeverity(str, Enum):
    """Three-tier review priority for structural & NEIS guideline findings."""

    HIGH = "필수 수정"
    MEDIUM = "확인 권장"
    LOW = "참고"


class IssueKind(str, Enum):
    """Fine-grained classification of each detected item for teacher review."""

    REVIEW_SPELLING = "표기 확인"
    TYPO = "심각한 오탈자"  # 철자/입력오타/어미·조사 오류 등 명백한 오탈자
    NO_SUGGESTION = "오탈자 의심(대치어 없음)"  # 심한 오타 등 추천어 없음
    OBVIOUS_SPACING = "연속 공백·명백한 띄어쓰기"  # 2칸 이상 연속 공백, 전각/숨은 공백, 문장부호 앞 공백, 조사·어미 분리
    REPEATED_TERM = "문서 반복 미등재어(참고)"  # 학급 문서에 3회 이상 반복 등장한 미등재어(학교 특색 용어 추정)
    STYLE_ADVISORY = "문체·표기 권고(유연 제외)"  # 순화어·외래어·문체 등 심각한 오탈자가 아닌 권고
    STRICT_SPACING = "단순 띄어쓰기(유연 제외)"  # 붙여 쓴 복합어/어절을 떼어 쓰라는 엄격한 제안


class IssueAction(str, Enum):
    """Outcome action taken when applying a reviewed issue."""

    PENDING = "검토 대기"
    TRACK_CHANGED = "수정표시"
    HIGHLIGHT_MEMO = "형광펜+메모"
    WHITELIST_SKIPPED = "자동 제외"
    USER_SKIPPED = "사용자 미선택"
    SPACING_RELAXED_SKIPPED = "생기부 띄어쓰기 완화 제외"
    REPORT_ONLY = "리포트 기록(위치 미매칭)"


class HancomStatus(str, Enum):
    """Detected Hancom Office installation & COM registration state."""

    COM_READY = "com_ready"  # Hancom installed & COM registered normally
    EXE_ONLY_NO_COM = "exe_only_no_com"  # Hwp.exe exists (e.g. 2024 Edu) but COM key missing
    COM_BROKEN_PATH = "com_broken_path"  # COM key exists but points to deleted/stale Hwp.exe
    NOT_INSTALLED = "not_installed"  # No Hancom Office found on this PC


class EngineMode(str, Enum):
    """Active execution tier chosen for scanning & applying fixes."""

    COM = "com"  # Tier 1: Hancom COM Automation (all versions 2014~2024)
    NOCOM_UIA = "nocom_uia"  # Tier 2: Direct Hwp.exe + F8 UIA + Pure OWPML XML Writer
    LOCAL_ONLY = "local_only"  # Tier 3: Pure local grammar/rules + spacing + XML Writer


@dataclass(slots=True)
class HancomCapabilities:
    """Version & capability profile detected for the active Hancom environment."""

    status: HancomStatus = HancomStatus.NOT_INSTALLED
    engine_mode: EngineMode = EngineMode.LOCAL_ONLY
    product_name: str = ""
    version_raw: str = ""
    major_version: int = 0
    prog_id: str = ""
    exe_path: str = ""
    supports_is_track_change: bool = False
    supports_track_change_action: bool = False
    supports_hwpx_io: bool = False
    supports_multi_instance: bool = False
    supports_field_memo: bool = True
    supports_markpen: bool = True


@dataclass(slots=True)
class CheckOptions:
    """User-configurable options for scanning & applying fixes."""

    mark_mode: MarkMode = MarkMode.HYBRID
    spacing_policy: SpacingPolicy = SpacingPolicy.SCHOOL_RELAXED
    auto_extract_student_names: bool = True
    enable_local_rules: bool = True
    generate_xlsx_report: bool = True
    merge_split_table_cells: bool = True  # Automatically stitch NEIS page-split table cells
    allow_nocom_fallback: bool = True  # Allow Tier 2 (No-COM Hwp.exe + XML Writer) / Tier 3 local mode
    school_level: str = "high"  # "elementary" | "middle" | "high"
    officer_separator_pref: str = "auto"  # "auto" (doc consistency) | "-" | "~"
    exclude_volunteer_all: bool = True  # Skip volunteer columns/tables/lines completely
    exclude_club_names: bool = True  # Skip club & school-sports-club names/headers (keep narrative!)
    use_custom_dictionaries: bool = False  # Default OFF: run cleanly with zero user dictionary!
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
    check_officer_records: bool = True
    check_cross_student_names: bool = True
    check_korean_grammar_local: bool = True
    check_byte_limit: bool = True
    check_duplicates: bool = True
    check_punctuation_integrity: bool = True
    apply_selected_rule_issues: bool = True  # Mark checked LocalRuleIssues as Highlight+Memo in HWPX
    output_dir: Path | None = None
    step_timeout_sec: float = 15.0
    max_steps: int = 5000
    stealth_background: bool = True  # Request background Hancom spell checking
    school_year: int = 2026
    check_missing: bool = True
    check_extended_duplicates: bool = False
    check_additional_rules: bool = True
    check_perspective: bool = True
    check_calendar: bool = True
    check_attendance: bool = False
    check_volunteer_records: bool = False
    check_club_records: bool = False
    year_end: bool = False
    custom_char_limits: dict[str, int] = field(default_factory=dict)
    allowed_organizations: list[str] = field(default_factory=list)
    school_corrections: dict[str, str] = field(default_factory=dict)
    disabled_rules: list[str] = field(default_factory=list)
    min_school_days: int = 0
    check_private_records: bool = False
    check_paste_traces: bool = False
    check_near_duplicates: bool = False


@dataclass(slots=True)
class SpellIssue:
    """A single candidate finding from Hancom spellchecker or local grammar/spacing detectors."""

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
    char_start: int = -1  # Exact start char offset inside staged/original line
    char_end: int = -1  # Exact end char offset inside staged/original line
    virtual_char_start: int = -1  # Exact start offset inside StitchedParagraph.virtual_text (preserved after resolution!)
    virtual_char_end: int = -1  # Exact end offset inside StitchedParagraph.virtual_text (preserved after resolution!)
    hwp_pos: tuple[int, int, int] = (0, 0, 0)  # (list_id, para_id, end_pos) in scan document
    student_hint: str = ""
    memo_attached: bool = False
    whitelist_reason: str = ""
    source_detector: str = "한글 맞춤법"  # "한글 맞춤법" | "한글 맞춤법(호환)" | "로컬 문법·조사 검사" | "로컬 연속공백/부호 검사"
    section_name: str = ""  # Source HWPX section XML name (e.g. "Contents/section0.xml")
    para_uid: int = -1  # 0-based global <hp:p> index inside section_name for exact XML writing
    is_stitched_boundary: bool = False  # True when issue straddles a page-split join boundary
    display_original: str = ""  # Optional display string with visual marker (e.g. "풀│엇다")
    segment_targets: list[dict] = field(default_factory=list)
    issue_id: str = ""
    apply_reason: str = ""
    student_key: str = ""
    field_key: str = ""
    review_only: bool = False
    reviewed: bool = False
    rule_id: str = ""


@dataclass(slots=True)
class LocalRuleIssue:
    """A finding from 100% local deterministic school-record rules (Non-AI, No-API)."""

    rule_type: str  # "기재 금지어" | "임원기록 표기" | "타 학생 이름 혼입" | "명사형 어미" | "영문 표기" | "특수문자 지양" | "누가기록 확인" | "괄호·따옴표 짝" | "바이트 초과" | "중복 표현" | "시점·날짜 확인"
    location: str  # 예: "김하윤 · 행동특성 및 종합의견 (표1)"
    matched_text: str
    context: str
    recommendation: str
    severity: RuleSeverity = RuleSeverity.MEDIUM
    selected: bool = False  # Checked when teacher wants Highlight+Memo directly in output HWPX
    action: IssueAction = IssueAction.PENDING
    student_name: str = ""
    section_name: str = ""
    para_uid: int = -1
    orig_para_text: str = ""
    orig_dup_rank: int = 0
    char_start: int = -1
    char_end: int = -1
    segment_targets: list[dict] = field(default_factory=list)
    issue_id: str = ""
    apply_reason: str = ""
    student_key: str = ""
    field_key: str = ""
    review_only: bool = False
    rule_id: str = ""
    group_id: str = ""
    basis: str = ""
    subject: str = ""
    reviewed: bool = False


@dataclass(slots=True)
class OfficerRecord:
    """One student officer/council entry extracted for class-wide period & format verification."""

    student_name: str
    location: str
    role_text: str
    period_text: str  # Raw period string inside parentheses, or "(기간 미기재)"
    semester_hint: str = "미상"  # "1학기" | "2학기" | "연간" | "미상"
    start_date: str = ""  # Normalized "YYYY-MM-DD" if valid
    end_date: str = ""  # Normalized "YYYY-MM-DD" if valid
    separator: str = ""  # "-" | "~" | ""
    status: str = "정상"  # "정상" | "확인 필요"
    notes: list[str] = field(default_factory=list)
    context: str = ""
    student_key: str = ""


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
    section_name: str = ""
    paragraphs: list[str] = field(default_factory=list)  # Direct <hp:p> normalized lines inside this cell
    para_uids: list[int] = field(default_factory=list)  # Global <hp:p> indices in section_name
    para_leading_spaces: list[bool] = field(default_factory=list)  # Raw leading whitespace flag per <hp:p>
    para_trailing_spaces: list[bool] = field(default_factory=list)  # Raw trailing whitespace flag per <hp:p>
    sub_key: str = ""  # Subject/area key on same row (e.g. "국어", "수학") to prevent cross-subject merges
    header_signature: str = ""  # Compact signature of table header columns
    is_first_data_row: bool = False
    is_last_data_row: bool = False
    club_names: list[str] = field(default_factory=list)  # Dynamically extracted club/sports-club names for this row/cell
    student_key: str = ""
    grade: str = ""
    class_no: str = ""
    student_no: str = ""
    field_key: str = ""
    field_state: str = "present"
    raw_paragraphs: list[str] = field(default_factory=list)
    header_path: tuple[str, ...] = ()


@dataclass(slots=True)
class ParagraphSegment:
    """One original HWPX paragraph slice contributing to a (possibly stitched) staged line."""

    cell_record: CellRecord
    section_name: str
    para_uid: int
    orig_para_text: str
    orig_dup_rank: int
    virtual_start: int
    virtual_end: int
    orig_offset: int = 0  # Offset into orig_para_text where this slice begins
    # Raw offsets for each virtual boundary, only when normalization changed lengths.
    source_boundaries: tuple[int, ...] = ()

    def source_range(self, start: int, end: int) -> tuple[int, int]:
        if not self.virtual_start <= start <= end <= self.virtual_end:
            raise ValueError("원문 조각 범위를 벗어났습니다.")
        lo, hi = start - self.virtual_start, end - self.virtual_start
        if self.source_boundaries:
            return self.source_boundaries[lo], self.source_boundaries[hi]
        return self.orig_offset + lo, self.orig_offset + hi

    def virtual_range(self, start: int, end: int) -> tuple[int, int]:
        if self.source_boundaries:
            lo = max(0, bisect_right(self.source_boundaries, start) - 1)
            hi = min(len(self.source_boundaries) - 1, bisect_left(self.source_boundaries, end))
        else:
            lo, hi = start - self.orig_offset, end - self.orig_offset
        return self.virtual_start + lo, self.virtual_start + hi


@dataclass(slots=True)
class StitchedParagraph:
    """Logical single-line paragraph produced from 1 or more page-split HWPX paragraph segments."""

    virtual_text: str
    segments: list[ParagraphSegment]
    join_boundaries: list[tuple[int, str]]  # [(offset_in_virtual_text, glue_str "" or " ")]
    primary_record: CellRecord
    location_label: str
    is_stitched: bool = False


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
    officer_records: list[OfficerRecord] = field(default_factory=list)
    elapsed_sec: float = 0.0
    warnings: list[str] = field(default_factory=list)
    cancelled: bool = False
    engine_mode: str = "COM 고속 모드"
    stitched_cell_count: int = 0
    hancom_user_dict_notice: str = ""
    records: list[CellRecord] = field(default_factory=list, repr=False)
    school_level: str = "high"
    school_year: int = 2026
    inspection_scope: list[str] = field(default_factory=list)

    staged_paragraphs: list[StitchedParagraph] = field(default_factory=list, repr=False)
    working_sha256: str = ""
    options_snapshot: CheckOptions | None = None
    read_only_reason: str = ""
    f8_snapshot: F8Snapshot | None = field(default=None, repr=False, compare=False)

    @property
    def count_selected(self) -> int:
        return sum(1 for x in self.spell_issues if x.selected and x.action != IssueAction.WHITELIST_SKIPPED)

    @property
    def count_selected_rules(self) -> int:
        return sum(1 for r in self.local_rule_issues if r.selected)

    @property
    def count_relaxed_hidden(self) -> int:
        return sum(
            1 for x in self.spell_issues
            if x.kind in (IssueKind.STRICT_SPACING, IssueKind.STYLE_ADVISORY, IssueKind.REPEATED_TERM)
            and x.action != IssueAction.WHITELIST_SKIPPED
        )

    @property
    def count_strict_spacing(self) -> int:
        return self.count_relaxed_hidden


@dataclass(slots=True)
class CheckResult:
    """Stage 2 (Apply) final output result for one document."""

    source_path: Path
    output_hwpx_path: Path | None
    xlsx_report_path: Path | None = None
    source_sha256_before: str = ""
    source_sha256_after: str = ""
    hwp_version: str = ""
    mark_mode: MarkMode = MarkMode.HYBRID
    spacing_policy: SpacingPolicy = SpacingPolicy.SCHOOL_RELAXED
    auto_student_names: list[str] = field(default_factory=list)
    spell_issues: list[SpellIssue] = field(default_factory=list)
    local_rule_issues: list[LocalRuleIssue] = field(default_factory=list)
    officer_records: list[OfficerRecord] = field(default_factory=list)
    elapsed_sec: float = 0.0
    warnings: list[str] = field(default_factory=list)
    cancelled: bool = False
    engine_mode: str = "COM 고속 모드"
    stitched_cell_count: int = 0
    hancom_user_dict_notice: str = ""
    records: list[CellRecord] = field(default_factory=list, repr=False)
    school_level: str = "high"
    school_year: int = 2026
    inspection_scope: list[str] = field(default_factory=list)

    @property
    def count_track_changed(self) -> int:
        return sum(1 for x in self.spell_issues if x.action == IssueAction.TRACK_CHANGED)

    @property
    def count_highlight_memo(self) -> int:
        return sum(1 for x in self.spell_issues if x.action == IssueAction.HIGHLIGHT_MEMO)

    @property
    def count_rule_marked(self) -> int:
        return sum(1 for r in self.local_rule_issues if r.action == IssueAction.HIGHLIGHT_MEMO)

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
        return sum(1 for x in (*self.spell_issues, *self.local_rule_issues) if x.action == IssueAction.REPORT_ONLY)

    @property
    def source_integrity_ok(self) -> bool:
        return bool(self.source_sha256_before) and self.source_sha256_before == self.source_sha256_after


ProgressCallback = Callable[[int, str], None]
