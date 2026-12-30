from dataclasses import FrozenInstanceError, replace
from types import SimpleNamespace

import pytest

from saenggibu_checker.models import (
    CellRecord, IssueAction, IssueKind, LocalRuleIssue, RuleSeverity, SpellIssue,
)
from saenggibu_checker.review_guidance import Guide, guidance


def _index(issue, *, role="교과학습발달상황", row="", subject="", state="present"):
    rec = CellRecord(
        location="테스트학생 · 표1 2행", text="", student_name="테스트학생",
        column_role=role, sub_key=row, field_state=state,
    )
    return SimpleNamespace(records={id(issue): rec}, subject_for_issue={id(issue): subject})


def _spell(**changes):
    return replace(SpellIssue(1, "풀엇다", ["풀었다"], "풀었다", "", "", ""), **changes)


def _rule(**changes):
    return replace(LocalRuleIssue("기재 금지어", "표1 2행", "표현", "", "근거를 확인하세요."), **changes)


def test_current_word_and_teacher_choice_are_displayed_without_changing_review_state():
    item = _spell(
        display_original="풀│엇다", selected_replacement="풀어냈다", help_text="  어미를 확인하세요.  ",
        selected=False, review_only=True, reviewed=True,
    )
    before = replace(item)
    index = _index(item, subject="수학")
    guide = guidance(index, item)
    assert guide == Guide("교과학습발달상황 · 수학", "풀│엇다", "풀어냈다", "어미를 확인하세요.", "오탈자", 0)
    assert item == before
    with pytest.raises(FrozenInstanceError):
        guide.tag = "다른 표시"
    item.selected_replacement = ""
    assert guidance(index, item).replacement == ""  # Do not silently use the first suggestion.


def test_spacing_preserves_literal_whitespace():
    item = _spell(kind=IssueKind.OBVIOUS_SPACING, original_word="  ", selected_replacement=" ")
    guide = guidance(_index(item), item)
    assert (guide.original, guide.replacement, guide.priority, guide.tag) == ("  ", " ", 0, "띄어쓰기")


@pytest.mark.parametrize(("kind", "priority"), [
    (IssueKind.REVIEW_SPELLING, 1), (IssueKind.NO_SUGGESTION, 1),
    (IssueKind.STRICT_SPACING, 2), (IssueKind.STYLE_ADVISORY, 2), (IssueKind.REPEATED_TERM, 2),
])
def test_advisories_do_not_claim_confirmed_typos(kind, priority):
    item = _spell(kind=kind, selected_replacement="", help_text="  ")
    guide = guidance(_index(item), item)
    assert guide.tag != "오탈자"
    assert guide.priority == priority and guide.reason.strip()
    if kind == IssueKind.REVIEW_SPELLING:
        assert guide.tag == "표기 확인"


def test_only_automatic_exclusions_use_whitelist_priority():
    item = _spell(action=IssueAction.WHITELIST_SKIPPED, whitelist_reason="학교 고유명사", help_text="설명")
    index = _index(item)
    guide = guidance(index, item)
    assert (guide.tag, guide.priority, guide.reason) == ("자동 제외", 3, "학교 고유명사")
    item.action = IssueAction.USER_SKIPPED
    assert guidance(index, item).priority == 0


@pytest.mark.parametrize(("severity", "priority"), [
    (RuleSeverity.HIGH, 0), (RuleSeverity.MEDIUM, 1), (RuleSeverity.LOW, 2),
])
def test_local_rule_recommendation_is_not_a_replacement(severity, priority):
    item = _rule(severity=severity, subject="국어")
    guide = guidance(_index(item, row="국어", subject="국어"), item)
    assert guide == Guide("교과학습발달상황 · 국어", "표현", "", item.recommendation, severity.value, priority)


@pytest.mark.parametrize(("rule_id", "tag"), [
    ("dup-peer-sent", "중복 확인"), ("dup-self-subj", "중복 확인"),
    ("dup-near", "유사 문장 확인"), ("dup-name", "확인 권장"),
])
def test_duplicate_tag_is_specific_to_actual_duplicates(rule_id, tag):
    item = _rule(rule_id=rule_id, rule_type="대조")
    assert guidance(_index(item), item).tag == tag


def test_subject_comes_from_the_finding_without_duplicating_a_field_label():
    item = _rule(rule_id="miss-subject", subject="바른 생활")
    assert guidance(_index(item, row="국어"), item).area == "교과학습발달상황 · 바른 생활"
    assert guidance(_index(item, role="바른생활 · 특기사항"), item).area == "바른생활 · 특기사항"
    word = _spell()
    assert guidance(_index(word, role="창의적 체험활동", row="진로활동"), word).area == "창의적 체험활동 · 진로활동"


@pytest.mark.parametrize("role", ["", "메타", "본문", "표 1 2행", "PDF 2쪽", "테스트학생 · 국어", "항목 성명"])
def test_missing_or_unreliable_labels_never_use_student_or_technical_location(role):
    item = _spell(student_hint="테스트학생 · 표1 2행")
    index = _index(item, role=role)
    assert guidance(index, item).area == "영역 미확정"
    index.records.clear()
    assert guidance(index, item).area == "영역 미확정"
    assert guidance(_index(item, state="uncertain", subject="국어"), item).area == "영역 미확정"
