"""Synthetic sentence-level regressions. No input files or external engines."""
import pytest

from saenggibu_checker import class_checks, review_rules
from saenggibu_checker.models import CellRecord, RuleSeverity


SUBJ = "교과학습발달상황"
BEH = "행동특성 및 종합의견"
BASE = "관찰 기록을 바탕으로 다양한 동물의 성장 단계를 정확하게 구분하고 친구들에게 변화 과정을 그림과 글로 알기 쉽게 설명함."
VARIANT = BASE.replace("정확하게", "정확히")


def cell(text, number=1, *, role=BEH, cls="1", state="present"):
    key = f"3/{cls}/{number}"
    lines = text.splitlines()
    return CellRecord(
        location=key, text=text, grade="3", class_no=cls, student_no=str(number),
        student_key=key, field_key=f"{key}:{role}", field_state=state,
        column_role=role, section_name="Contents/section0.xml",
        raw_paragraphs=lines, paragraphs=lines, para_uids=[number * 10 + i for i in range(len(lines))],
    )


def hits(rule, *records, **options):
    result, _ = review_rules.run_comprehensive_review_rules(list(records), **options)
    return [x for x in result if x.rule_id == rule]


@pytest.mark.parametrize("fallback", [False, True])
def test_personal_assertions_are_reviewed_in_context(monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(review_rules, "get_kiwi", lambda: None)
    text = (
        "‘나는 해낼 수 있다.’라고 말함. 나는 끝까지 노력함. 내가 역할을 맡음. "
        "저는 제가 맡은 일을 끝까지 해냈습니다. 제가 친구를 도왔습니다. "
        "나의 꿈은 과학자임. 내 기분이 무척 좋았다. 저의 장래 희망은 화가입니다. "
        "내가 가장 좋아하는 과목은 과학이다. 나는 새 학기에 새 목표를 세웠다."
    )
    record = cell(text)
    results = hits("perspective", record)
    assert [i.matched_text for i in results] == [
        "나는", "내가", "저는", "제가", "나의", "내", "저의", "내가", "나는",
    ]
    assert results[0].char_start == text.index("나는 끝까지")
    assert all(text[i.char_start:i.char_end] == i.matched_text and not i.selected for i in results)
    assert not hits("perspective", record, check_perspective=False)
    assert not hits("perspective", record, disabled_rules=["perspective"])


@pytest.mark.parametrize("fallback", [False, True])
def test_embedded_voice_titles_and_hypotheticals(monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(review_rules, "get_kiwi", lambda: None)
    examples = [
        "우리 반 친구들과 서로 배려함. 기한 내 과제를 제출하였다.",
        "내가 만든 작품을 소개함. 내가 읽은 책의 줄거리를 발표하였다.",
        "내가 할 수 있는 일을 찾아 실천함. 내가 아는 내용을 친구들과 나눔.",
        "나의 꿈을 소개함. 내 몸을 건강하게 돌보는 방법을 설명하였다.",
        "나의 작은 습관이 환경에 미치는 영향을 그림으로 표현함.",
        "내가 주인공이 되어 일기를 작성함. 만약 내가 주인공이라면 어떻게 행동할지 상상함.",
        "나는 누구인가를 주제로 토론함. 나는 할 수 있다는 자신감을 보임.",
        "제가 하겠다고 대답함. 〈나는 할 수 있다〉를 읽음. 활동명: 저는 과학자입니다.",
        "소리가 나는 물건과 하늘을 나는 새를 관찰함. 다리를 저는 강아지를 도움.",
        "“나는 " + "앞으로도 " * 25 + "노력하겠습니다.”라고 다짐함.",
    ]
    assert not hits("perspective", cell("\n".join(examples), role=SUBJ))


@pytest.mark.parametrize("extended", [False, True])
@pytest.mark.parametrize("root", ["정확", "자세", "꼼꼼"])
def test_single_adverb_variant_keeps_exact_text_and_is_review_only(extended, root):
    first = BASE.replace("정확", root)
    second = VARIANT.replace("정확", root).replace("관찰 기록", "관찰기록")
    a = cell("과학: " + first, role=SUBJ)
    b = cell("과학： " + second, 2, role=SUBJ)
    pair = hits("dup-near", a, b, check_near_duplicates=True, check_extended_duplicates=extended)
    assert len(pair) == 2 and pair[0].group_id == pair[1].group_id
    assert [i.matched_text for i in pair] == [first, second]
    assert all(i.orig_para_text[i.char_start:i.char_end] == i.matched_text for i in pair)
    assert all(i.review_only and i.apply_reason and not i.selected and i.subject == "과학"
               and i.severity == RuleSeverity.LOW for i in pair)


def test_near_comparison_does_not_change_exact_groups_or_run_when_off(monkeypatch):
    rows = cell(BASE), cell(BASE, 2), cell(VARIANT, 3)
    standard = hits("dup-peer-sent", *rows, check_near_duplicates=True)
    assert len(standard) == 2

    def unexpected(*args):
        pytest.fail("Optional comparison ran while disabled")

    monkeypatch.setattr(class_checks, "_near_duplicates", unexpected)
    ordinary = hits("dup-peer-sent", *rows)
    assert [(i.group_id, i.student_key) for i in standard] == [(i.group_id, i.student_key) for i in ordinary]
    assert not hits("dup-near", *rows, check_near_duplicates=True, check_duplicates=False)
    assert not hits("dup-near", *rows, check_near_duplicates=True, disabled_rules=["dup-near"])


def test_near_comparison_requires_two_students_and_one_change_within_scope():
    for first, second in [
        (cell(BASE), cell(BASE, 2)),
        (cell(BASE), cell(VARIANT)),
        (cell(BASE), cell(VARIANT, 2, cls="2")),
        (cell(BASE), cell(VARIANT, 2, state="uncertain")),
        (cell(BASE), cell(VARIANT, 2, role="자율활동")),
        (cell(BASE, role=SUBJ), cell(VARIANT, 2, role=SUBJ)),
        (cell("과학: " + BASE, role=SUBJ), cell("국어: " + VARIANT, 2, role=SUBJ)),
        (cell("문제를 정확하게 해결함."), cell("문제를 정확히 해결함.", 2)),
        (cell("1회 " + BASE), cell("2회 " + VARIANT, 2)),
        (cell(BASE), cell(VARIANT.replace("구분하고", "구분하지 못하고"), 2)),
        (cell(BASE), cell(VARIANT.replace("정확히", "자세히"), 2)),
        (cell(BASE.replace("알기 쉽게", "자세하게")), cell(VARIANT.replace("알기 쉽게", "자세히"), 2)),
    ]:
        assert not hits("dup-near", first, second, check_near_duplicates=True)
