"""Synthetic coverage for local typography, collision handling and source offsets."""

from dataclasses import replace

import pytest

from saenggibu_checker import korean_checker
from saenggibu_checker.models import CellRecord, IssueAction, IssueKind, SpellIssue
from saenggibu_checker.spelling_pairs import spelling_reference
from saenggibu_checker.table_stitcher import stitch_table_records
from saenggibu_checker.whitelist import WhitelistMatcher


def check(text, *, existing=None, raw=None, clubs=(), state="present", **options):
    rec = CellRecord(
        "합성", text, column_role="행동특성 및 종합의견", section_name="Contents/section0.xml",
        student_key="1/1/1", field_key="1/1/1:a", paragraphs=[text],
        raw_paragraphs=[raw or text], para_uids=[4], club_names=list(clubs), field_state=state,
    )
    staged = stitch_table_records([rec]).staged_paragraphs
    return korean_checker.detect_local_korean_grammar_issues(
        [rec], existing or [], 0, stitched_paragraphs=staged, **options,
    )


@pytest.mark.parametrize("wrong,after,right", [
    ("장애이해교육를", " 이수함.", "장애이해교육을"),
    ("환경교육를", " 마침.", "환경교육을"),
    ("선 보다", " 더 긴 선을 그림.", "선보다"),
    ("선분 보다는", " 짧은 선분을 그림.", "선분보다는"),
    ("앞에서 부터", " 하나씩 읽음.", "앞에서부터"),
    ("운동장에서 부터는", " 걸어서 이동함.", "운동장에서부터는"),
])
def test_clear_particle_fixes_do_not_require_kiwi(wrong, after, right, monkeypatch):
    monkeypatch.setattr(korean_checker, "get_kiwi", lambda: None)
    item, = check(wrong + after)
    assert (item.original_word, item.selected_replacement) == (wrong, right)
    assert (item.rule_id, item.kind, item.selected) == ("josa", IssueKind.TYPO, True)
    assert item.student_key == "1/1/1" and item.field_key == "1/1/1:a"
    assert item.segment_targets[0]["fragment_text"] == wrong
    assert not check(wrong + after, disabled_rules=["josa"])


@pytest.mark.parametrize("wrong,right", [
    ("조리있게", "조리 있게"), ("의미있게", "의미 있게"),
    ("밤 하늘에서", "밤하늘에서"), ("일상 생활", "일상생활"),
    ("소리내어", "소리 내어"), ("아껴쓰기와", "아껴 쓰기와"),
    ("조사해보고", "조사해 보고"), ("떠올려보며", "떠올려 보며"),
    ("표현해보고", "표현해 보고"), ("탐색해보고", "탐색해 보고"),
    ("연결시켜보고", "연결시켜 보고"), ("실험해보면서", "실험해 보면서"),
    ("달걀 껍질을", "달걀 껍데기를"), ("계란 껍질이", "계란 껍데기가"),
    ("달걀 껍질의", "달걀 껍데기의"), ("계란 껍질과", "계란 껍데기와"),
    ("달걀 껍질은", "달걀 껍데기는"), ("밤 하늘에서도", "밤하늘에서도"),
])
def test_review_suggestions_keep_the_particle_and_remain_unchecked(wrong, right):
    item, = check(wrong + ".")
    assert item.original_word == wrong and item.selected_replacement == right
    assert (item.rule_id, item.kind, item.selected) == ("typo", IssueKind.REVIEW_SPELLING, False)
    assert item.char_start == 0 and item.char_end == len(wrong)
    assert not check(wrong + ".", disabled_rules=["typo"])
    assert not check(right + ".")


def test_repeated_text_quote_and_raw_offset():
    text = "‘조리있게’와 “의미있게”를 읽음. 조리있게 말함."
    raw = "   " + text
    item, = check(text, raw=raw)
    assert item.char_start == raw.rindex("조리있게")
    assert raw[item.char_start:item.char_end] == item.original_word
    assert all(not x.selected for x in check("연결시켜보고 연결시켜보고."))


@pytest.mark.parametrize("text", [
    "선을 보다. 선 보다. 선 보다도 말고 돌아옴. 그림 보다 작품을 정리함.",
    "앞에서부터 뒤까지 선보다 길게 그림.",
    "일상생활에서 의미 있게 표현해 보고 달걀 껍데기를 분리함.",
    "조사해보고서. 조리있게끔. 밤 하늘빛. 일상 생활지도. 아껴쓰기부.",
    "'선 보다 더'와 「앞에서 부터」를 인용함. 《밤 하늘》을 읽음.",
    "‘조사해보고’를 인용함. (아껴쓰기) 캠페인에 참여함.",
    "행사명: 아껴쓰기. 아껴쓰기 캠페인에 참여함.",
])
def test_context_and_compound_boundaries(text):
    assert not check(text)


def test_exceptions_school_overrides_and_grammar_option():
    matcher = WhitelistMatcher(student_names=["밤", "하늘", "하늘"], custom_words=["일상 생활", "환경교육"])
    assert not check("밤 하늘. 일상 생활. 환경교육를. 소리내어.", whitelist=matcher, clubs=["소리내어"])
    assert not check("소리내어.", clubs=["소리내어"])
    assert not check("소리내어. 앞에서 부터 시작함.", enable_grammar_checks=False)
    item, = check("일상 생활을 관찰함.", school_corrections={"일상 생활": "일상"})
    assert item.rule_id == "typo-user" and item.selected_replacement == "일상을"
    assert any("아껴 쓰기" in row for row in spelling_reference())


def hancom(w):
    return SpellIssue(
        index=1, original_word=w, suggestions=["종전 제안"], selected_replacement="종전 제안",
        category="권고", kind=IssueKind.STRICT_SPACING, selected=False, context="", help_text="",
        staged_para_idx=0, char_start=0, char_end=len(w), student_key="1/1/1", field_key="1/1/1:a",
    )


@pytest.mark.parametrize("wrong,right,code,selected", [
    ("장애이해교육를", "장애이해교육을", "josa", True),
    ("연필으로", "연필로", "josa", True),
    ("앞에서 부터", "앞에서부터", "josa", True),
    ("소리내어", "소리 내어", "typo", False),
    ("연결시켜보고", "연결시켜 보고", "typo", False),
])
def test_f8_same_span_uses_local_decision(wrong, right, code, selected):
    item = hancom(wrong)
    item.selected = not selected
    assert not check(wrong + ".", existing=[item])
    assert (item.rule_id, item.selected_replacement, item.selected) == (code, right, selected)
    assert item.suggestions == [right, "종전 제안"]
    assert "한글" in item.source_detector and "로컬" in item.source_detector
    if not selected:
        assert item.kind == IssueKind.REVIEW_SPELLING
    earlier = hancom(wrong)
    assert not check(wrong + ".", existing=[earlier], disabled_rules=[code])
    assert not earlier.rule_id


def test_f8_spacing_only_suggestion_and_virtual_offset():
    old = hancom("소리내어")
    old.virtual_char_start, old.virtual_char_end = 0, 4
    old.char_start, old.char_end = 3, 7
    old.selected_replacement = "소리 내어"
    old.suggestions = [old.selected_replacement]
    old.selected = True
    assert not check("소리내어.", raw="   소리내어.", existing=[old])
    assert old.rule_id == "typo" and not old.selected
    assert old.suggestions == ["소리 내어"] and old.kind == IssueKind.REVIEW_SPELLING
    assert (old.char_start, old.char_end) == (3, 7)


def test_no_promotion_when_identity_source_or_range_does_not_match():
    w = "장애이해교육를"
    uncertain, = check(w + ".", state="uncertain")
    assert uncertain.review_only and not uncertain.selected
    old = hancom(w)
    assert not check(w + ".", state="uncertain", existing=[old])
    assert not old.selected and not old.rule_id
    for change in (
        {"student_key": "1/2/1"}, {"field_key": "1/1/1:b"}, {"char_end": len(w) - 1},
        {"review_only": True}, {"reviewed": True}, {"action": IssueAction.WHITELIST_SKIPPED},
        {"action": IssueAction.USER_SKIPPED}, {"original_word": "다름"}, {"rule_id": "typo-user"},
    ):
        old = replace(hancom(w), **change)
        assert not check(w + ".", existing=[old])
        assert old.selected_replacement == "종전 제안" and not old.selected


def test_kiwi_is_lazy_and_repeated_windows_are_cached_per_scan(monkeypatch):
    calls = []
    kiwi = korean_checker.get_kiwi()
    assert kiwi is not None

    class Meter:
        def analyze(self, text):
            calls.append(text)
            return kiwi.analyze(text)

    monkeypatch.setattr(korean_checker, "get_kiwi", lambda: Meter())
    assert len(check("환경교육를 시작함.")) == 1 and not calls
    assert not check("가을. 서로. 스스로.")
    assert len(calls) == len(set(calls))
    assert len(check("연필으로 그림.")) == 1
    first = len(calls)
    assert len(check("연필으로 그림.")) == 1
    assert len(calls) > first
