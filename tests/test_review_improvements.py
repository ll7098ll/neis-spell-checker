"""All passages in this module are synthetic. No Hancom or user files required."""
import unicodedata
from collections import Counter

import pytest

from saenggibu_checker.class_checks import split_subjects
from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues
from saenggibu_checker.models import CellRecord, RuleSeverity
from saenggibu_checker.officer_checker import analyze_officer_records
from saenggibu_checker.review_rules import compute_neis_bytes, run_comprehensive_review_rules
from saenggibu_checker.spacing_filter import detect_extra_obvious_spacing_issues
from saenggibu_checker.table_stitcher import stitch_table_records
from saenggibu_checker.whitelist import WhitelistMatcher


SUBJ = "교과학습발달상황"
CC = "자율·자치/동아리"
BEH = "행동특성 및 종합의견"


def cell(text, role=BEH, number=1, cls=1, *, state="present", sub="", system=False):
    key = f"1/{cls}/{number}"
    lines = text.splitlines()
    return CellRecord(
        location=f"{key} · {role}", text=text, student_name=f"가상학생{number}",
        student_key=key, grade="1", class_no=str(cls), student_no=str(number),
        field_key=f"{key}:{role}", field_state=state, column_role=role, sub_key=sub,
        section_name="Contents/section0.xml", paragraphs=lines, raw_paragraphs=lines,
        para_uids=[number * 20 + i for i, _ in enumerate(lines)], is_system_cell=system,
    )


def review(*cells, **opts):
    doc = stitch_table_records(list(cells))
    return run_comprehensive_review_rules(
        doc.logical_records, stitched_paragraphs=doc.staged_paragraphs, **opts,
    )[0]


def test_repeated_phrase_and_quote_use_exact_source_offsets():
    raw = "     (자율활동) 가 《Wonder》를 읽고 Wonder를 발표함. 유튜브와 유튜브를 설명함."
    rec = cell(unicodedata.normalize("NFC", raw.strip()), CC)
    rec.raw_paragraphs = [raw]
    issues = review(rec)
    eng = [i for i in issues if i.rule_id == "fm-eng"]
    assert [(i.matched_text, i.char_start) for i in eng] == [("Wonder", raw.rindex("Wonder"))]
    hits = [i for i in issues if i.matched_text == "유튜브"]
    assert [i.char_start for i in hits] == [raw.index("유튜브"), raw.rindex("유튜브")]
    assert all(i.student_key == rec.student_key and i.field_key == rec.field_key and i.basis for i in issues)
    assert all(i.orig_para_text[i.char_start:i.char_end] == i.matched_text for i in issues)


def test_repeated_sentences_across_physical_paragraphs_mark_second():
    sentence = "학생의 설명을 듣고 자신만의 방식으로 생각을 정리함."
    rec = cell(sentence + "\n" + sentence)
    duplicate, = [x for x in review(rec) if x.rule_id == "dup-self"]
    assert duplicate.para_uid == rec.para_uids[1]
    assert duplicate.char_start == 0 and duplicate.char_end == len(sentence)


def test_missing_space_typos_and_duplicate_punctuation_do_not_mask_each_other():
    rec = cell("문제를  풀엇다.. " + "풀엇다. " * 8 + "역활을 맡음. 지역활동 통역활동. 풀엇다 .")
    staged = stitch_table_records([rec]).staged_paragraphs
    spaces = detect_extra_obvious_spacing_issues([rec], [], 0, stitched_paragraphs=staged)
    grammar = detect_local_korean_grammar_issues([rec], spaces, len(spaces), stitched_paragraphs=staged)
    edits = sorted(spaces + grammar, key=lambda i: i.char_start)
    assert Counter(i.original_word for i in edits) == {"  ": 1, "풀엇다": 10, "..": 1, "역활을": 1, " .": 1}
    assert all(a.char_end <= b.char_start for a, b in zip(edits, edits[1:]))
    assert [(i.original_word, i.selected_replacement) for i in edits[:3]] == [
        ("  ", " "), ("풀엇다", "풀었다"), ("..", "."),
    ]


def test_word_exceptions_and_new_spelling_examples():
    rec = cell("모형을 만듬. 리더쉽을 발휘함. 작품을 만듦. 리더십을 발휘함. 일일히 오랫만에 알맞는 팀웍")
    edits = detect_local_korean_grammar_issues([rec], [], 0, whitelist=WhitelistMatcher(custom_words=["팀웍"]))
    assert {i.original_word: i.selected_replacement for i in edits} == {
        "만듬": "만듦", "리더쉽을": "리더십을", "일일히": "일일이", "오랫만에": "오랜만에", "알맞는": "알맞은",
    }


def test_narrative_context_and_options():
    safe = cell('도움이 필요한 친구를 도와줌. 선생님께 "내가 하겠다."라고 말함. 부모님의 의사를 존중함.')
    assert not review(safe)
    risky = cell("집중에 어려움이 있어 지도가 필요함. 아버지가 의사임. 내가 역할을 맡음.")
    assert {"behavior", "ban-parent", "perspective"} <= {i.rule_id for i in review(risky)}
    assert not review(risky, check_negative_behavior=False, check_perspective=False, check_forbidden_words=False)


def test_order_and_calendar_are_distinct():
    assert not review(cell("([정상]) 2024년 2월 29일에 참여함."))
    issues = review(cell("([)] 2025년 2월 29일과 2026/3/1에 참여함."))
    assert {"fm-pair", "calendar", "fm-date"} == {x.rule_id for x in issues}
    assert not review(cell("2025년 2월 29일에 참여함."), check_calendar=False)


def test_officer_formats_context_and_class_boundaries():
    good = "1학기 학급회장(2026.03.01.-2026.08.18.)으로 학급 회의를 이끎."
    changed = good.replace("08.18.", "08.23.")
    rows = [
        cell(good), cell(changed, number=2, cls=2), cell("전입 후 " + changed, number=3),
        cell("학급 회장을 도와 일을 나눔.", number=4),
        cell(good.replace("(", "[").replace(")", "]"), number=5),
        cell(good.replace("2026.03.01.-2026.08.18.", "2025년 2월 29일 ~ 2025년 8월 18일"), number=6),
        cell(good.replace("2026.08.18.", "08.18."), number=7),
    ]
    officers, _ = analyze_officer_records(rows)
    by_key = {o.student_key: o for o in officers}
    assert len(by_key) == 6 and rows[3].student_key not in by_key
    assert all(by_key[r.student_key].status == "정상" for r in rows[:3])
    assert all(by_key[r.student_key].status == "확인 필요" for r in rows[4:])
    assert any("달력" in msg for msg in by_key[rows[5].student_key].notes)


def test_subject_split_limits_and_english_exceptions():
    text = "국어: " + "가" * 501 + ".\n느낀 점: 발표함.\n수학： " + "나" * 501 + ".\n영어: Wonder를 발표함."
    ss = split_subjects(text)
    assert [x.name for x in ss] == ["국어", "수학", "영어"]
    assert all(text[x.start:x.end] == x.body for x in ss)
    assert "느낀 점" in ss[0].body
    assert compute_neis_bytes("가A1\n") == compute_neis_bytes("가A1\r\n") == 6
    row = cell(text, SUBJ)
    assert not review(row, school_level="elementary", school_year=2026)
    over = review(row, school_level="elementary", school_year=2026, custom_char_limits={"subj": 900})
    assert len(over) == 1 and over[0].rule_id == "len-custom" and over[0].review_only
    assert any(i.rule_id == "len-bytes" for i in review(row, school_level="high", school_year=2026))
    assert not review(cell("가" * 550 + ".", "특기사항", sub="진로활동"))


def test_only_confirmed_empty_fields_and_subjects_are_reported():
    cells = [
        cell("", BEH, 1, state="empty", system=True),
        cell("", SUBJ, 2, state="uncertain", system=True),
        cell("", "출결 특기사항", 3, state="empty", system=True),
        cell("국어: 관찰함.\n수학:", SUBJ, 4),
    ]
    hits = review(*cells)
    assert [(x.rule_id, x.severity) for x in hits] == [
        ("miss-field", RuleSeverity.LOW), ("miss-subject", RuleSeverity.LOW),
    ]
    assert all(not x.selected and x.review_only and x.apply_reason for x in hits)
    assert not review(*cells, check_missing=False)


@pytest.mark.parametrize(("total", "readable", "have", "expected"), [
    (20, 20, 11, 0), (20, 20, 12, 8), (20, 17, 12, 0), (2, 2, 1, 0),
])
def test_subject_stats_require_roster_coverage(total, readable, have, expected):
    cells = [cell("국어: 발표함." + ("\n수학: 계산함." if i <= have else ""), SUBJ, i,
                  state="present" if i <= readable else "uncertain") for i in range(1, total + 1)]
    missing = [x for x in review(*cells, school_level="elementary", school_year=2026) if x.rule_id == "miss-subject"]
    assert len(missing) == expected
    assert all("20명 중 12명" in i.recommendation and i.subject == "수학" for i in missing)


def test_duplicates_preserve_each_position_without_combining_classes():
    sentence = "학생들의 다양한 의견을 듣고 각각의 근거를 분류해 발표 자료를 스스로 구성하고 수정함."
    rows = [cell("국어: " + sentence, SUBJ, i) for i in range(1, 5)]
    rows[1].student_name = rows[0].student_name
    hits = review(rows[0], rows[1], cell(rows[0].text, SUBJ, 3, cls=2))
    assert Counter(i.rule_id for i in hits) == {"dup-peer-field": 2, "dup-peer-sent": 2, "dup-peer-subj": 2}
    assert len({i.group_id for i in hits}) == 3
    assert not any(i.rule_id == "dup-peer-sent" for i in review(*rows))
    expanded = review(*rows, check_extended_duplicates=True)
    assert sum(i.rule_id == "dup-peer-extra" for i in expanded) == 4
    cycle = cell("국어: 첫 자료를 읽음. 다음 자료를 정리함. 첫 자료를 읽음. 다음 자료를 정리함.", SUBJ)
    assert any(i.rule_id == "dup-self-subj" and "2회" in i.recommendation for i in review(cycle))


def test_club_rules_and_contextual_candidates():
    opts = dict(school_level="elementary", school_year=2026, check_club_records=True)
    for length in (30, 31):
        row = cell("(나무 : 자율동아리) " + "가" * (length - 3), CC, system=True)
        assert len(review(row, **opts)) == int(length == 31)
    assert not review(cell("(축구부 : 방과후학교스포츠클럽)", CC), **opts)
    hits = review(cell("방과후학교 프로그램에 참여함. K-MOOC를 수강함. ① 漢을 씀.", SUBJ), **opts)
    assert {"ban-after-subj", "ban-mooc", "fm-hanja", "fm-symbol"} <= {i.rule_id for i in hits}
    assert not any(x.rule_id == "fm-eng" for x in hits)
    assert not review(cell("방과 후 친구와 전국 대회 규칙을 분석함. 해외 문화를 탐구함.", SUBJ), **opts)


def test_perspective_filters_verb_modifiers():
    rec = cell('소리가 나는 물건과 하늘을 나는 새를 관찰함. "나는 해낼 수 있다."라고 말함. 나는 끝까지 노력함.')
    hit, = [x for x in review(rec) if x.rule_id == "perspective"]
    assert hit.char_start == rec.text.rindex("나는")


def test_empty_subject_row_does_not_duplicate_class_inference():
    rows = [
        cell("국어: 자료를 정리함.\n수학: 규칙을 탐색함.", SUBJ, 1),
        cell("국어: 책을 읽음.\n수학: 셈을 익힘.", SUBJ, 2),
        cell("그림을 감상함.", SUBJ, 3, sub="국어"),
        cell("", SUBJ, 3, sub="수학", state="empty", system=True),
        cell("", "동아리명", 3, state="empty", system=True),
    ]
    missing, = [x for x in review(*rows, school_level="elementary", school_year=2026) if x.rule_id.startswith("miss")]
    assert missing.subject == "수학" and missing.student_key == "1/1/3"
    assert "본문이 비어" in missing.recommendation
    assert not review(*rows[:-2], school_level="high", school_year=2026)
    assert not review(*rows[:-2], school_level="elementary", school_year=2025)


def test_unidentified_class_does_not_trigger_stats():
    rows = [cell("국어: 자료를 정리함." + ("\n수학: 활동에 참여함." if n < 3 else ""), SUBJ, n)
            for n in (1, 2, 3)]
    for row in rows:
        row.student_key = "unknown/1/" + row.student_no
    assert not review(*rows, school_level="elementary", school_year=2026)


def test_same_name_is_only_a_prompt_and_other_classes_are_not_searched():
    a, b = cell("학생 활동을 도와줌.", number=1), cell("학교 행사에 참여함.", number=2)
    a.student_name = b.student_name = "김가람"
    c, d = cell("김가람 학생과 최하늘 학생을 도움.", number=3), cell("책을 읽음.", cls=2)
    d.student_name = "최하늘"
    hit, = [x for x in review(a, b, c, d) if x.rule_id in ("name-ambiguous", "dup-name")]
    assert hit.matched_text == "김가람" and hit.rule_id == "name-ambiguous"
    assert hit.student_key == c.student_key and not hit.selected


def test_officer_nonstandard_calendar_checked_once():
    bad = cell("1학기 학급회장(2025년 2월 29일 ~ 2025년 8월 18일)으로 회의를 이끎.", CC)
    issues = review(bad)
    assert [x.rule_id for x in issues] == ["cc-officer"]
    assert "달력" in issues[0].recommendation
