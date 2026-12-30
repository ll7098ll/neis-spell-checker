"""Compile teacher selections against one immutable snapshot of HWPX paragraphs.

Offsets are Python string indices, half-open, in active untrimmed paragraph text.
A paragraph UID is meaningful only inside its source section. Never search other
paragraphs when a candidate disagrees with the source.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from saenggibu_checker.models import (
    CheckOptions, IssueAction, IssueKind, LocalRuleIssue, MarkMode, RuleSeverity, SpellIssue,
)

ParagraphKey = tuple[str, int]
Issue = SpellIssue | LocalRuleIssue


@dataclass(slots=True)
class PlannedSegmentOp:
    """One concrete edit operation mapped to a single original HWPX paragraph."""

    issue: Issue
    section_name: str
    para_uid: int
    orig_para_text: str
    orig_dup_rank: int
    char_start: int
    char_end: int
    original_fragment: str
    replacement_fragment: str
    use_track: bool
    memo_text: str = ""
    location: str = ""

    @property
    def key(self) -> ParagraphKey:
        return self.section_name, self.para_uid


def _build_memo_body(issue: SpellIssue, side_note: str = "") -> str:
    has_repl = bool(issue.selected_replacement)
    orig_disp = issue.display_original or issue.original_word
    if has_repl:
        repl_label = "공백 1칸" if issue.selected_replacement == " " else issue.selected_replacement
        header = "[페이지 연결 오탈자]" if issue.is_stitched_boundary else "[오탈자 점검]"
        body = f"{header} '{orig_disp}' → '{repl_label}'\n유형: {issue.category or issue.kind.value}"
        if side_note:
            body += f"\n연결 안내: {side_note}"
        if issue.help_text:
            body += f"\n도움말: {issue.help_text[:180]}"
        return body
    header = "[페이지 연결 오탈자 의심 · 대치어 없음]" if issue.is_stitched_boundary else "[오탈자 의심 · 대치어 없음]"
    body = (
        f"{header}\n원문: '{orig_disp}'\n"
        f"유형: {issue.category or '맞춤법 오류'}\n"
        "안내: 대치어가 제시되지 않은 오류입니다. 직접 확인 후 수정하세요."
    )
    if side_note:
        body += f"\n연결 안내: {side_note}"
    return body


def plan_issue_apply_ops(issue: SpellIssue, mark_mode: MarkMode) -> list[PlannedSegmentOp]:
    """Translate a reviewed `SpellIssue` into 1..N exact original-paragraph edit operations.

    For boundary-straddling issues (e.g. `풀│엇다` -> `풀었다`):
    - If `HYBRID` and ONLY one fragment mutated (e.g. prefix `'풀'` unchanged -> `'엇다'->'었다'`,
      or suffix `'춤법'` unchanged -> `'맟'->'맞'`), emit a SINGLE native Track Change on the mutated side!
    - If BOTH fragments mutated across the boundary (e.g. `'되│었' -> '됐'`) or `HIGHLIGHT_MEMO` / no replacement,
      emit paired Highlight+Memo ops on BOTH fragments with cross-referenced memos!
    """
    has_repl = bool(issue.selected_replacement)
    want_track = mark_mode == MarkMode.HYBRID and has_repl

    targets = issue.segment_targets or []

    # Case 1: Single-segment or non-stitched issue
    if len(targets) <= 1:
        if targets:
            t0 = targets[0]
            return [
                PlannedSegmentOp(
                    issue=issue,
                    section_name=str(t0.get("section_name", issue.section_name)),
                    para_uid=int(t0.get("para_uid", issue.para_uid)),
                    orig_para_text=str(t0.get("orig_para_text", issue.staged_para_text)),
                    orig_dup_rank=int(t0.get("orig_dup_rank", issue.staged_para_dup_rank)),
                    char_start=int(t0.get("char_start", issue.char_start)),
                    char_end=int(t0.get("char_end", issue.char_end)),
                    original_fragment=str(t0.get("fragment_text", issue.original_word)),
                    replacement_fragment=issue.selected_replacement,
                    use_track=want_track,
                    memo_text="" if want_track else _build_memo_body(issue),
                    location=str(t0.get("location", issue.student_hint)),
                )
            ]
        return [
            PlannedSegmentOp(
                issue=issue,
                section_name=issue.section_name,
                para_uid=issue.para_uid,
                orig_para_text=issue.staged_para_text,
                orig_dup_rank=issue.staged_para_dup_rank,
                char_start=issue.char_start,
                char_end=issue.char_end,
                original_fragment=issue.original_word,
                replacement_fragment=issue.selected_replacement,
                use_track=want_track,
                memo_text="" if want_track else _build_memo_body(issue),
                location=issue.student_hint,
            )
        ]

    # Case 2: Straddles a page-split boundary (2+ segments)
    if want_track and len(targets) == 2:
        t_left, t_right = targets[0], targets[1]
        left_frag = str(t_left.get("fragment_text", ""))
        right_frag = str(t_right.get("fragment_text", ""))
        repl = issue.selected_replacement
        glue = str(t_left.get("glue_after", ""))

        # Check if ONLY right fragment changed (left_frag + glue preserved verbatim at start of repl)
        left_prefix = left_frag + glue
        if left_prefix and repl.startswith(left_prefix):
            new_right = repl[len(left_prefix):]
            if new_right and new_right != right_frag:
                return [
                    PlannedSegmentOp(
                        issue=issue,
                        section_name=str(t_right.get("section_name", "")),
                        para_uid=int(t_right.get("para_uid", -1)),
                        orig_para_text=str(t_right.get("orig_para_text", "")),
                        orig_dup_rank=int(t_right.get("orig_dup_rank", 0)),
                        char_start=int(t_right.get("char_start", -1)),
                        char_end=int(t_right.get("char_end", -1)),
                        original_fragment=right_frag,
                        replacement_fragment=new_right,
                        use_track=True,
                        location=str(t_right.get("location", issue.student_hint)),
                    )
                ]

        # Check if ONLY left fragment changed (glue + right_frag preserved verbatim at end of repl)
        right_suffix = glue + right_frag
        if right_suffix and repl.endswith(right_suffix):
            new_left = repl[: len(repl) - len(right_suffix)]
            if new_left and new_left != left_frag:
                return [
                    PlannedSegmentOp(
                        issue=issue,
                        section_name=str(t_left.get("section_name", "")),
                        para_uid=int(t_left.get("para_uid", -1)),
                        orig_para_text=str(t_left.get("orig_para_text", "")),
                        orig_dup_rank=int(t_left.get("orig_dup_rank", 0)),
                        char_start=int(t_left.get("char_start", -1)),
                        char_end=int(t_left.get("char_end", -1)),
                        original_fragment=left_frag,
                        replacement_fragment=new_left,
                        use_track=True,
                        location=str(t_left.get("location", issue.student_hint)),
                    )
                ]

    # Fallback (both fragments changed OR HIGHLIGHT_MEMO OR no replacement): Highlight+Memo on EVERY fragment!
    ops: list[PlannedSegmentOp] = []
    for idx_t, t in enumerate(targets):
        frag = str(t.get("fragment_text", ""))
        if not frag:
            continue
        if idx_t == 0:
            note = "다음 페이지 시작 조각과 이어져 검출됨"
        elif idx_t == len(targets) - 1:
            note = "이전 페이지 끝 조각과 이어져 검출됨"
        else:
            note = "이전·다음 페이지 조각과 이어져 검출됨"
        ops.append(
            PlannedSegmentOp(
                issue=issue,
                section_name=str(t.get("section_name", "")),
                para_uid=int(t.get("para_uid", -1)),
                orig_para_text=str(t.get("orig_para_text", "")),
                orig_dup_rank=int(t.get("orig_dup_rank", 0)),
                char_start=int(t.get("char_start", -1)),
                char_end=int(t.get("char_end", -1)),
                original_fragment=frag,
                replacement_fragment="",
                use_track=False,
                memo_text=_build_memo_body(issue, side_note=note),
                location=str(t.get("location", issue.student_hint)),
            )
        )
    return ops


_PEN = {
    RuleSeverity.HIGH: "#FFCDD2",
    RuleSeverity.MEDIUM: "#FFE0B2",
    RuleSeverity.LOW: "#E1F5FE",
}
_PEN_PRIORITY = tuple(_PEN.values()) + ("#FFFF00",)


@dataclass
class ParagraphPlan:
    corrections: list[PlannedSegmentOp] = field(default_factory=list)
    annotations: list[PlannedSegmentOp] = field(default_factory=list)

    def accepted_text(self, original: str) -> str:
        """Construct the expected text independently of the XML implementation."""
        parts: list[str] = []
        cursor = 0
        for op in self.corrections:  # disjoint and ordered by start
            parts.extend((original[cursor:op.char_start], op.replacement_fragment))
            cursor = op.char_end
        parts.append(original[cursor:])
        return "".join(parts)

    def map_annotation(self, op: PlannedSegmentOp) -> tuple[int, int]:
        """Map original annotation boundaries into the active (corrected) text.

        A boundary inside a replaced word includes the whole replacement. There
        is no reliable letter-to-letter correspondence within a replacement.
        """
        start, end = op.char_start, op.char_end
        delta = 0
        for edit in self.corrections:
            lo, hi = edit.char_start, edit.char_end
            if lo >= op.char_end:
                break
            change = len(edit.replacement_fragment) - (hi - lo)
            if hi <= op.char_start:
                start += change
            elif lo < op.char_start:
                start = lo + delta
            if hi <= op.char_end:
                end += change
            else:
                end = lo + delta + len(edit.replacement_fragment)
            delta += change
        return start, end

    def highlights(self) -> list[tuple[int, int, str]]:
        """Produce disjoint colored intervals. Keep each original memo separately."""
        events: dict[int, list[tuple[str, int]]] = defaultdict(list)
        for op in self.annotations:
            start, end = self.map_annotation(op)
            color = _PEN[op.issue.severity] if isinstance(op.issue, LocalRuleIssue) else "#FFFF00"
            events[start].append((color, 1))
            events[end].append((color, -1))
        active = dict.fromkeys(_PEN_PRIORITY, 0)
        result: list[tuple[int, int, str]] = []
        prev = 0
        for at in sorted(events):
            color = next((c for c, count in active.items() if count), None)
            if color:
                result.append((prev, at, color))
            for c, change in events[at]:
                active[c] += change
            prev = at
        return result


@dataclass
class ReviewPlan:
    paragraphs: dict[ParagraphKey, ParagraphPlan] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def skip(self, issue: Issue, reason: str) -> None:
        issue.action = IssueAction.REPORT_ONLY
        issue.apply_reason = reason
        self.warnings.append(f"HWPX 표시 생략 ({issue.issue_id or '선택 항목'}). {reason}")

    def finish(self, *, saved: bool) -> None:
        """Only claim success after verification and atomic publication."""
        for para in self.paragraphs.values():
            for op in para.corrections + para.annotations:
                issue = op.issue
                if not saved:
                    issue.action = IssueAction.REPORT_ONLY
                    issue.apply_reason = "결과 파일 검증 또는 저장에 실패했습니다."
                elif op.use_track:
                    issue.action = IssueAction.TRACK_CHANGED
                else:
                    issue.action = IssueAction.HIGHLIGHT_MEMO
                    if isinstance(issue, SpellIssue):
                        issue.memo_attached = True


def _rule_ops(issue: LocalRuleIssue) -> list[PlannedSegmentOp]:
    memo = (
        f"[기재요령 · {issue.rule_type} ({issue.severity.value})]\n"
        f"감지 표현: '{issue.matched_text}'\n안내: {issue.recommendation}"
    )
    if not issue.segment_targets:
        return [PlannedSegmentOp(
            issue, issue.section_name, issue.para_uid, issue.orig_para_text, issue.orig_dup_rank,
            issue.char_start, issue.char_end, issue.matched_text, "", False, memo,
        )]
    return [
        PlannedSegmentOp(
            issue, t["section_name"], t["para_uid"], t["orig_para_text"], t.get("orig_dup_rank", 0),
            t["char_start"], t["char_end"], t["fragment_text"], "", False, memo,
        )
        for t in issue.segment_targets
    ]


def _validate(
    op: PlannedSegmentOp,
    originals: dict[ParagraphKey, str],
    protected: set[ParagraphKey],
    legacy: bool,
) -> str:
    if type(op.para_uid) is not int or op.key not in originals:
        return "원본 구역이나 문단 번호를 확인할 수 없습니다."
    if op.key in protected:
        return "기존 변경 추적이 있는 문단입니다. 한글에서 변경 내용을 먼저 검토해 주세요."
    raw = originals[op.key]
    expected = op.orig_para_text.replace("\n", " ")
    fragment = op.original_fragment.replace("\n", " ")
    if not fragment:
        return "표시할 원문이 없습니다."
    if expected != raw:
        if not legacy or expected or op.issue.segment_targets:
            return "검사 당시의 원문과 대상 문단이 일치하지 않습니다."
        # Older direct API calls had only a UID and a context string. They
        # never enter the combined pipeline. Require a unique context inside
        # that exact paragraph when no full paragraph was supplied.
        context = op.issue.context
        if context and raw.count(context) == 1 and context.count(fragment) == 1:
            op.char_start = raw.index(context) + context.index(fragment)
            op.char_end = op.char_start + len(fragment)
    start, end = op.char_start, op.char_end
    if type(start) is not int or type(end) is not int or not (0 <= start < end <= len(raw)):
        return "원본 문단 범위를 벗어난 위치입니다."
    if raw[start:end] != fragment:
        return "지정한 위치의 원문이 검사 결과와 일치하지 않습니다."
    return ""


def _conflicts(ops: list[PlannedSegmentOp]) -> set[int]:
    """Block both sides of an ambiguous edit. Never let selection order decide."""
    conflicts: set[int] = set()
    furthest: PlannedSegmentOp | None = None
    for op in sorted(ops, key=lambda item: item.char_start):
        if furthest is not None and op.char_start < furthest.char_end:
            conflicts.update((id(furthest.issue), id(op.issue)))
        if furthest is None or op.char_end > furthest.char_end:
            furthest = op
    return conflicts


def compile_review_plan(
    originals: dict[ParagraphKey, str],
    issues: list[SpellIssue],
    rules: list[LocalRuleIssue],
    options: CheckOptions,
    *,
    protected: set[ParagraphKey],
    breaks: dict[ParagraphKey, set[int]],
    legacy: bool = False,
) -> ReviewPlan:
    plan = ReviewPlan()
    pending: list[PlannedSegmentOp] = []
    corrections: dict[ParagraphKey, list[PlannedSegmentOp]] = defaultdict(list)
    for issue in [*issues, *rules]:
        is_spell = isinstance(issue, SpellIssue)
        if is_spell:
            issue.memo_attached = False
            if issue.action == IssueAction.WHITELIST_SKIPPED:
                continue
        if not issue.selected or (not is_spell and not options.apply_selected_rule_issues):
            issue.action = IssueAction.USER_SKIPPED
            if is_spell and issue.kind in (IssueKind.STRICT_SPACING, IssueKind.STYLE_ADVISORY, IssueKind.REPEATED_TERM):
                issue.action = IssueAction.SPACING_RELAXED_SKIPPED
            if not issue.review_only:
                issue.apply_reason = ""
            continue
        if issue.review_only:
            plan.skip(issue, issue.apply_reason or "검토 전용 항목입니다.")
            continue
        issue.action = IssueAction.PENDING
        issue.apply_reason = ""
        try:
            # A partial segment must never inherit coordinates from a
            # different fragment or from the virtual paragraph.
            required = {"section_name", "orig_para_text", "fragment_text"}
            if any(
                not all(isinstance(t.get(k), str) and t[k] for k in required)
                or any(type(t.get(k)) is not int for k in ("para_uid", "char_start", "char_end"))
                for t in issue.segment_targets
            ):
                plan.skip(issue, "원본 구간의 좌표 또는 원문이 누락되었습니다.")
                continue
            ops = plan_issue_apply_ops(issue, options.mark_mode) if is_spell else _rule_ops(issue)
            # Even when changing only one side of a page break, verify both
            # fragments. A missing segment invalidates the entire issue.
            refs = ops
            if is_spell and len(issue.segment_targets) > 1:
                refs = plan_issue_apply_ops(issue, MarkMode.HIGHLIGHT_MEMO)
            if not ops or (issue.segment_targets and len(refs) != len(issue.segment_targets)):
                plan.skip(issue, "원본 문단 일부의 좌표가 없습니다.")
                continue
            reason = next((error for ref in refs if (error := _validate(ref, originals, protected, legacy))), "")
            if reason:
                plan.skip(issue, reason)
                continue
            if any(breaks.get(op.key, set()).issuperset(range(op.char_start, op.char_end)) for op in ops):
                plan.skip(issue, "제어 문자만 있는 범위에는 표시할 수 없습니다.")
                continue
            if any(op.use_track and any(op.char_start <= b < op.char_end for b in breaks.get(op.key, ())) for op in ops):
                # XML tabs and line breaks have layout properties and cannot be
                # replaced by plain text without changing the document structure.
                for op in ops:
                    op.use_track = False
                    op.memo_text = _build_memo_body(issue)
                issue.apply_reason = "탭이나 강제 줄바꿈을 보존하기 위해 메모로 표시했습니다."
                plan.warnings.append(issue.apply_reason)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            plan.skip(issue, "검사 결과에 유효한 원문 좌표가 없습니다.")
            continue
        pending.extend(ops)
        for op in ops:
            if op.use_track:
                corrections[op.key].append(op)

    conflicts = {ix for items in corrections.values() for ix in _conflicts(items)}
    for op in pending:
        if id(op.issue) in conflicts:
            if op.issue.action != IssueAction.REPORT_ONLY:
                plan.skip(op.issue, "선택한 교정 범위가 겹칩니다. 한 가지 교정만 선택해 주세요.")
            continue
        para = plan.paragraphs.setdefault(op.key, ParagraphPlan())
        (para.corrections if op.use_track else para.annotations).append(op)
    for para in plan.paragraphs.values():
        para.corrections.sort(key=lambda item: item.char_start)
    return plan
