"""Student review labels, independent of widgets and editing decisions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .models import IssueAction, IssueKind, LocalRuleIssue, RuleSeverity, SpellIssue

if TYPE_CHECKING:
    from .review_panel import ReviewIndex


@dataclass(frozen=True, slots=True)
class Guide:
    area: str
    original: str
    replacement: str
    reason: str
    tag: str
    priority: int


_SPELL = {
    IssueKind.TYPO: ("오탈자", 0, "원문과 교정어를 대조해 잘못 쓴 글자를 확인하세요."),
    IssueKind.OBVIOUS_SPACING: ("띄어쓰기", 0, "불필요한 공백이나 잘못 띄어 쓴 곳을 확인하세요."),
    IssueKind.REVIEW_SPELLING: ("표기 확인", 1, "문맥을 보고 원문과 제안 중 적절한 표기를 판단하세요."),
    IssueKind.NO_SUGGESTION: ("오탈자 의심", 1, "교정어가 없습니다. 원문에서 표기가 맞는지 확인하세요."),
    IssueKind.REPEATED_TERM: ("반복어 확인", 2, "반복해서 쓰인 표현입니다. 학교에서 쓰는 용어인지 확인하세요."),
    IssueKind.STYLE_ADVISORY: ("문체 권고", 2, "문맥에 더 자연스러운 표현이 있는지 살펴보세요."),
    IssueKind.STRICT_SPACING: ("띄어쓰기 권고", 2, "문맥에 따라 띄어 쓸지 판단하세요."),
}
_PRIORITY = {RuleSeverity.HIGH: 0, RuleSeverity.MEDIUM: 1, RuleSeverity.LOW: 2}

# Explanations for *existing* dictionary suggestions only. Keep detector output,
# school dictionaries and teacher-entered replacements independent of this copy.
_SPELLING_NOTES = {
    "갯수": ("개수", "수를 셀 때 쓰는 ‘개수’에는 사이시옷이 없습니다."),
    "뚜렷히": ("뚜렷이", "‘뚜렷하다’의 부사형은 ‘뚜렷이’입니다."),
    "모듬": ("모둠", "함께 활동하는 작은 집단을 가리킬 때는 ‘모둠’을 씁니다."),
    "배드민튼": ("배드민턴", "셔틀콕을 주고받는 운동의 한글 표기는 ‘배드민턴’입니다."),
    "금새": ("금세", "‘지금 바로’라는 뜻이면 ‘금세’를 씁니다."),
    "꾸준이": ("꾸준히", "‘꾸준하다’의 부사형은 ‘꾸준히’입니다."),
    "할수": ("할 수", "가능성을 나타내는 ‘수’는 앞말과 띄어 씁니다."),
    "역할을 맞아": ("역할을 맡아", "일을 책임진다는 뜻의 ‘맡다’가 맞는지 확인하세요."),
    "설레임": ("설렘", "마음이 들뜨는 뜻이면 ‘설레다’의 명사형 ‘설렘’을 씁니다."),
}


def explanation(issue: SpellIssue | LocalRuleIssue, guide: Guide) -> str:
    """Show a specific reason when the intact suggestion and its source support it."""
    if (isinstance(issue, SpellIssue) and guide.priority < 3
            and guide.reason in {"문맥에 맞는지 직접 확인하세요.", "기본 표기 목록에 따른 제안입니다."}
            and guide.replacement in issue.suggestions):
        for original, (replacement, note) in _SPELLING_NOTES.items():
            if (issue.original_word.startswith(original)
                    and guide.replacement == replacement + issue.original_word[len(original):]):
                return note
    return guide.reason


_UNRESOLVED = "영역 미확정"
_META = {"본문", "메타", "헤더", "번호", "학번", "성명", "이름", "항목성명", "과목", "영역", "구분"}
_LOCATION = re.compile(r"(?:표|행|열|문단)\d+|\d+(?:행|열|쪽)|Contents/section", re.I)


def _area(index: ReviewIndex, issue: SpellIssue | LocalRuleIssue) -> str:
    # Technical locations and student hints are not reliable field labels.
    rec = index.records.get(id(issue))
    if rec is None or rec.field_state == "uncertain":
        return _UNRESOLVED
    # A missing-subject finding may refer to a subject absent from this row.
    explicit = issue.subject if isinstance(issue, LocalRuleIssue) else ""
    subject = explicit or index.subject_for_issue.get(id(issue)) or rec.sub_key
    parts = []
    for field in (rec.column_role, subject):
        label = " ".join(field.split())
        key = label.replace(" ", "")
        if (not key or key in _META or key.isdigit() or _LOCATION.search(key)
                or (rec.student_name and rec.student_name.replace(" ", "") in key)):
            continue
        # ‘과학’ also occurs across the word boundary in ‘교과학습발달상황’.
        if not any(key == piece.replace(" ", "") for part in parts for piece in part.split("·")):
            parts.append(label)
    return " · ".join(parts) or _UNRESOLVED


def _rule_tag(issue: LocalRuleIssue) -> str:
    if issue.rule_id == "dup-near":
        return "유사 문장 확인"
    if (issue.rule_id.startswith("dup-peer-") or issue.rule_id in {"dup-self", "dup-self-subj", "dup-word"}
            or issue.rule_type == "중복 표현"):
        return "중복 확인"
    return issue.severity.value


def guidance(index: ReviewIndex, issue: SpellIssue | LocalRuleIssue) -> Guide:
    """Describe the current issue without guessing a replacement or changing its state."""
    area = _area(index, issue)
    if isinstance(issue, SpellIssue):
        tag, priority, fallback = _SPELL[issue.kind]
        reason = issue.help_text.strip() or fallback
        if issue.action == IssueAction.WHITELIST_SKIPPED:
            tag, priority = "자동 제외", 3
            reason = issue.whitelist_reason.strip() or "허용 목록에 등록된 표현입니다."
        return Guide(area, issue.display_original or issue.original_word,
                     issue.selected_replacement, reason, tag, priority)
    reason = issue.recommendation.strip() or f"원문에서 {issue.rule_type} 항목을 확인하세요."
    return Guide(area, issue.matched_text, "", reason, _rule_tag(issue), _PRIORITY[issue.severity])
