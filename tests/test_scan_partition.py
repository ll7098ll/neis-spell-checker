"""Synthetic F8 plans and results, without a running Hancom instance."""
from dataclasses import FrozenInstanceError, replace
from random import Random

import pytest

from saenggibu_checker.models import CellRecord, IssueAction, IssueKind, SpellIssue
from saenggibu_checker.scan_partition import BoundaryMismatch, Slice, merge, partition, spacing_context


def entries(*texts):
    return [(CellRecord("합성", t), t) for t in texts]


def hit(idx, start=2, **changes):
    item = SpellIssue(
        index=11, original_word="웬지", suggestions=["왠지"], selected_replacement="왠지",
        category="오류", help_text="", context="", staged_para_idx=idx,
        char_start=start, char_end=start + 2, student_key=f"1/1/{idx}", field_key=f"{idx}:1",
    )
    return replace(item, **changes)


def test_empty_single_and_excess_lanes():
    assert partition([], 2) == [] and merge([], []) == []
    assert partition(entries("가", "나"), 1) == [Slice(0, 2, 0, 2)]
    tiny = partition(entries("가", "나"), 3)
    assert tiny == [Slice(0, 1, 0, 2), Slice(1, 2, 0, 2)]
    with pytest.raises(FrozenInstanceError):
        tiny[0].stop = 2
    with pytest.raises(ValueError):
        partition(entries("가"), 0)


def test_balances_text_and_prefers_nearby_sentence_boundaries():
    uniform = entries(*(["가" * 340] * 24))
    assert partition(uniform, 2) == [Slice(0, 12, 0, 13), Slice(12, 24, 11, 24)]
    uneven = entries(*(["가" * 100] * 10 + ["나" * 10] * 100))
    assert 10 <= partition(uneven, 2)[0].stop <= 20
    # Avoid forcing the other worker to reread the longest paragraph.
    huge = entries(*(["가" * 15] * 9 + ["다" * 3000] + ["나" * 15] * 10))
    assert partition(huge, 2)[0].stop not in (9, 10)
    nearby = entries(*(["가" * 100] * 100))
    nearby[48] = entries("가" * 98 + ".”")[0]
    assert partition(nearby, 2)[0].stop == 49


def test_synthetic_uneven_sizes_cover_every_paragraph_once():
    rng = Random(914)
    for size in (1, 2, 3, 7, 41, 113):
        rows = entries(*("가" * rng.randrange(2000) for _ in range(size)))
        for lanes in (1, 2, 3, 4, size + 1):
            plan = partition(rows, lanes)
            assert len(plan) == min(size, lanes)
            assert [i for p in plan for i in range(p.start, p.stop)] == list(range(size))
            batches = []
            for p in plan:
                assert p.first == max(0, p.start - 1) and p.end == min(p.stop + 1, size)
                batches.append([hit(i) for i in reversed(range(p.first, p.end))])
            assert [i.staged_para_idx for i in merge(plan, batches)] == list(range(size))


PAIR = [Slice(0, 3, 0, 4), Slice(3, 6, 2, 6)]


def test_owner_state_survives_ui_noise_duplicates_and_result_reordering():
    a = hit(2, 9, selected=False, reviewed=True, suggestions=["왠지", "예시", "보기"])
    b = hit(2, 1)
    c = hit(3, index=3, selected=False, action=IssueAction.USER_SKIPPED)
    shadow = replace(a, index=92, help_text="설명", context="다른 앞문장", hwp_pos=(0, 0, 25),
                     selected=True, reviewed=False, suggestions=["왠지", "보기", "예시"])
    result = merge(PAIR, [[a, b, hit(3)], [shadow, hit(2, 1), c, shadow]])
    assert result == [b, a, c]
    assert result[1] is a and result[2] is c
    assert not a.selected and a.reviewed and a.index == 11
    assert c.action == IssueAction.USER_SKIPPED


def test_stitched_virtual_order_and_source_segment_mismatch():
    segment = dict(section_name="section1", para_uid=3, char_start=9, char_end=11)
    early = hit(3, 9, virtual_char_start=1, virtual_char_end=3, segment_targets=[segment])
    late = hit(3, 0, virtual_char_start=14, virtual_char_end=16)
    assert merge(PAIR, [[early, late], [late, early]]) == [early, late]
    moved = replace(early, segment_targets=[dict(segment, para_uid=4)])
    with pytest.raises(BoundaryMismatch):
        merge(PAIR, [[early], [moved]])


@pytest.mark.parametrize("idx", [2, 3])
@pytest.mark.parametrize("change", [
    {"kind": IssueKind.NO_SUGGESTION}, {"original_word": "웬데"}, {"char_start": 3},
    {"virtual_char_start": 5, "virtual_char_end": 7}, {"field_key": "다른 필드"},
    {"student_key": "1/2/7"}, {"selected_replacement": "다름"},
    {"suggestions": ["다름"]}, {"action": IssueAction.WHITELIST_SKIPPED},
])
def test_either_side_of_boundary_must_agree(idx, change):
    with pytest.raises(BoundaryMismatch):
        merge(PAIR, [[hit(idx)], [hit(idx, **change)]])


def test_absent_hits_and_three_way_overlap():
    plan = partition(entries("가", "나", "다"), 3)
    assert merge(plan, [[], [], []]) == []
    assert merge(plan, [[hit(1)], [hit(1)], [hit(1)]]) == [hit(1)]
    for lane in range(3):
        batches = [[hit(1)], [hit(1)], [hit(1)]]
        batches[lane] = []
        with pytest.raises(BoundaryMismatch):
            merge(plan, batches)


@pytest.mark.parametrize("batches", [
    [[]], [[], [], []], [[hit(-1)], []], [[hit(4)], []], [[], [hit(1)]], [[], [hit(6)]],
])
def test_rejects_out_of_slice_hits_and_missing_batches(batches):
    with pytest.raises(BoundaryMismatch):
        merge(PAIR, batches)


def test_rejects_disconnected_plans():
    for changes in (dict(first=3), dict(start=4), dict(start=2), dict(stop=3)):
        with pytest.raises(BoundaryMismatch):
            merge([PAIR[0], replace(PAIR[1], **changes)], [[], []])


@pytest.mark.parametrize("earlier,later", [
    ("입체 도형을", "입체도형의"),
    ("입체도형은", "입체 도형과"),
    ("입체  도형에서도", "입체도형을"),
    ("‘입체\t도형’", "입체도형에서는"),
    ("밤 하늘을", "밤하늘에서"),
    ("책읽기에", "책 읽기를"),
    ("AI 교육과", "ai교육을"),
])
def test_spacing_replays_distant_original_despite_changed_particle(earlier, later):
    first = f"{earlier} 관찰함."
    rows = entries(first, "준비.", "시작.", "중간.", f"{later} 확인함.", "완료.")
    assert spacing_context(rows, PAIR) == {0: [], 2: [first]}
    assert spacing_context(rows, partition(rows, 1)) == {}


def test_context_covers_overlap_and_keeps_earliest_sources_once_in_document_order():
    plan = [Slice(0, 5, 0, 6), Slice(5, 8, 4, 8)]
    rows = entries(
        "입체 도형을 관찰함.", "일상생활과", "입체 도형을 관찰함.", "준비.",
        "입체도형의", "진행.", "일상 생활을", "입체도형에서는",
    )
    # The first example is relevant even for the overlap immediately before
    # the second worker's own range. Repeated keys must not replay it twice.
    assert spacing_context(rows, plan) == {0: [], 4: [rows[0][1], rows[1][1]]}
    rows[-1] = entries("완료.")[0]
    assert spacing_context(rows, plan)[4] == [rows[0][1], rows[1][1]]


@pytest.mark.parametrize("texts", [
    ("입체도형을", "가.", "나.", "다.", "입체도형의", "끝."),
    ("입체, 도형을", "가.", "나.", "다.", "입체도형의", "끝."),
    ("입체", "도형을", "나.", "다.", "입체도형의", "끝."),
    ("가.", "나.", "입체 도형을", "다.", "입체도형의", "끝."),
    ("가.", "나.", "입체도형의", "다.", "입체 도형을", "끝."),
])
def test_context_never_synthesizes_forms_or_replays_current_and_future_lines(texts):
    assert spacing_context(entries(*texts), PAIR) == {0: [], 2: []}


@pytest.mark.parametrize("first,changed,last", [
    ("입체 도형을", "입체도형의", "입체 도형을"),
    ("신체활동을", "신체 활동에", "신체활동은"),
])
def test_context_preserves_the_first_spelling_when_the_document_switches_back(first, changed, last):
    rows = entries(first, changed, "관찰함.", "참여함.", last, "설명함.")
    assert spacing_context(rows, PAIR)[2] == [first]
