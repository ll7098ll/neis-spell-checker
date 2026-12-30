"""Synthetic cases from the rule comparison, without Hans scripts or documents."""
import pytest

from saenggibu_checker.models import CellRecord, RuleSeverity
from saenggibu_checker.review_rules import run_comprehensive_review_rules


SUBJ = "교과학습발달상황"
BEH = "행동특성 및 종합의견"
CC = "창의적 체험활동"


def check(*texts, role=BEH, **options):
    cells = []
    for n, text in enumerate(texts, 1):
        lines = text.splitlines()
        cells.append(CellRecord(
            "합성", text, column_role=role, grade="1", class_no="1", student_no=str(n),
            student_key=f"1/1/{n}", field_key=f"1/1/{n}:body", section_name="Contents/section0.xml",
            paragraphs=lines, para_uids=[n * 20 + i for i in range(len(lines))],
        ))
    return run_comprehensive_review_rules(cells, school_year=2026, school_level="elementary", **options)[0]


@pytest.mark.parametrize("code,text", [
    ("ban-lang", "한자 3급을 취득함."), ("ban-lang", "DSD에 응시함."),
    ("ban-award", "시낭송 대회에서 우승함."), ("ban-award", "금메달을 획득함."),
    ("ban-contest", "독서 골든벨에 참가함."), ("ban-cert-test", "인증서를 받음."),
    ("ban-cert-test", "인증 시험에 합격함."), ("ban-license", "승단 심사를 마침."),
    ("ban-license", "DIAT를 취득함."), ("ban-paper", "학회에서 발표함."),
    ("ban-book", "동화집을 출간함."), ("ban-ip", "지식재산권을 등록함."),
    ("ban-abroad", "교환 학생으로 활동함."), ("ban-abroad", "어학연수에 참가함."),
    ("ban-abroad-w", "외국에서 공연함."), ("ban-abroad-w", "해외에서 생활함."),
    ("ban-parent", "아버지가 식당을 운영함."),
    ("ban-scholar", "장학생으로 선정됨."), ("ban-univ", "해솔대학원에서 체험함."),
    ("ban-lecturer", "작가와의 만남에 참여함."), ("ban-donate", "성금 모금에 참여함."),
    ("ban-after-etc", "방과후 활동에 참여함."), ("ban-gifted", "영재학교에 다님."),
    ("ban-org", "해솔소방서에서 발표함."), ("ban-org", "해솔도서관에 방문함."),
    ("fm-symbol", "배우고 실천함!"), ("fm-ending", "오늘 학습 목표 달성."),
    ("fm-period", "조별 활동에 참여함"), ("fm-date", "2026년 3월 1일에 참여함."),
    ("cc-officer", "학급 부장으로 활동함."), ("cc-officer", "학급 회장"),
])
def test_additional_examples(code, text):
    hit, = [i for i in check(text) if i.rule_id == code]
    assert hit.matched_text == text[hit.char_start:hit.char_end]
    assert hit.field_key and hit.student_key


def test_decimal_division_flags_operator_in_context_for_optional_memo():
    text = "실험 과정에서 (소수)÷(소수)를 분석함."
    hit, = [i for i in check(text, role=SUBJ) if i.rule_id == "fm-symbol"]
    assert hit.matched_text == text[hit.char_start:hit.char_end] == "÷"
    assert "(소수)÷(소수)" in hit.context
    assert hit.severity == RuleSeverity.MEDIUM
    assert not hit.selected and not hit.review_only


def test_context_and_review_only():
    assert not check("해외 문화를 탐구함. 부모님의 의사를 존중함. 지식재산권 등록 절차를 배움.")
    assert not check("학급 회장을 도와줌. 회장 선거에 참여함. 수상 안전을 익힘.")
    assert not check("‘할 수 있다!’라고 말함. 1~3쪽을 읽음. 학교도서관에서 독서함.")
    assert not check("해솔소방서에 방문함.", allowed_organizations=["해솔 소방서"])
    assert not check("**관찰 요약**")
    issue, = check("**관찰 요약**", check_paste_traces=True)
    assert issue.rule_id == "ban-ai" and issue.review_only and not issue.selected
    assert check("외국에서 공연함.")[0].severity == RuleSeverity.LOW
    assert check("K-MOOC를 수강함.", role="출결 특기사항")[0].rule_id == "ban-mooc"


def test_multiple_clubs_and_subjects():
    text = "활동함. (독서부 : 자율동아리) 책 읽기 (축구부 : 방과후학교스포츠클럽) 연습함."
    hits = [i for i in check(text, role=CC, check_club_records=True) if i.rule_id == "cc-club"]
    assert len(hits) == 1 and "축구부" in hits[0].matched_text and hits[0].review_only
    rows = ["국어: 자료를 정리함.\n생태전환교육: 관찰함."] * 2 + ["국어: 자료를 정리함."]
    missing, = [i for i in check(*rows, role=SUBJ) if i.rule_id == "miss-subject"]
    assert missing.subject == "생태전환교육" and missing.student_key == "1/1/3"


def test_extended_duplicates_preserve_raw_subject_offsets():
    a = "국어: 배운 내용을 꾸준히 정리함."
    b = "수학: 배운내용을 꾸준히 정리함."
    assert not check(a, b, role=SUBJ)
    hits = check(a, b, role=SUBJ, check_extended_duplicates=True)
    assert {i.rule_id for i in hits} == {"dup-peer-extra"}
    assert len(hits) == 2 and hits[0].group_id == hits[1].group_id
    assert [i.matched_text for i in hits] == [a[4:], b[4:]]
    hits = check(a + "\n" + b, role=SUBJ, check_extended_duplicates=True)
    duplicate, = [i for i in hits if i.rule_id == "dup-self"]
    assert duplicate.matched_text == b[4:]


def test_disabling_one_rule_does_not_claim_its_span():
    assert [i.rule_id for i in check("ChatGPT를 활용함.")] == ["ban-brand"]
    assert [i.rule_id for i in check("ChatGPT를 활용함.", disabled_rules=["ban-brand"])] == ["fm-eng"]
    assert [i.rule_id for i in check("해외 캠프에 참가함.", disabled_rules=["ban-abroad"])] == ["ban-abroad-w"]
    assert [i.rule_id for i in check("2026/2/29에 활동함.", disabled_rules=["calendar"])] == ["fm-date"]
    assert [i.rule_id for i in check("2026/2/29에 활동함.", disabled_rules=["fm-date"])] == ["calendar"]
    assert not check("학급 회장", disabled_rules=["cc-officer"])
    period = "학급 회장(2026.02.29.-2026.08.19.)으로 봉사함."
    assert [i.rule_id for i in check(period, disabled_rules=["cc-officer"])] == ["calendar"]
    assert not check("**관찰 요약**", check_paste_traces=True, disabled_rules=["ban-ai"])
    assert [i.rule_id for i in check("시낭송 대회에서 우승함.", disabled_rules=["ban-award"])] == ["ban-contest"]


def test_optional_peer_categories_can_be_toggled_separately():
    row = "여러 친구들의 주장을 자세히 듣고 그 근거를 찾아 발표 자료를 스스로 구성하여 토의에 참여함."
    for enabled, disabled in (("dup-peer-sent", "dup-peer-extra"), ("dup-peer-extra", "dup-peer-sent")):
        hits = check(row, row, check_extended_duplicates=True, disabled_rules=[disabled, "dup-peer-field"])
        assert [i.rule_id for i in hits] == [enabled, enabled]


def test_new_classification_uses_the_same_switch_for_related_forms():
    for code, text in [
        ("ban-scholar", "장학금을 받음."), ("ban-paper", "논문 등재 실적을 발표함."),
        ("ban-ip", "특허 출원 실적을 발표함."), ("ban-lang", "토익에 응시함."),
    ]:
        assert [i.rule_id for i in check(text)] == [code]
        assert not check(text, disabled_rules=[code])
