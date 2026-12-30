"""Synthetic scan IPC contract. No Qt application or Hancom instance required."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from saenggibu_checker.models import (
    CellRecord, CheckOptions, IssueAction, IssueKind, MarkMode, ParagraphSegment,
    RuleSeverity, SpacingPolicy, SpellIssue, StitchedParagraph,
)
from saenggibu_checker.scan_wire import decode, encode
from saenggibu_checker.whitelist import WhitelistMatcher


def test_scan_request_preserves_coordinates_types_and_shared_cells():
    cell = CellRecord("교과", "원문", paragraphs=["앞", "뒤"], header_path=("영역", "교과"))
    seg = ParagraphSegment(cell, "S", 7, "앞뒤", 1, 0, 2, source_boundaries=(0, 1, 2))
    para = StitchedParagraph("앞뒤", [seg], [(1, " ")], cell, "교과", True)
    opts = CheckOptions(
        output_dir=Path("합성 자료"), mark_mode=MarkMode.HIGHLIGHT_MEMO,
        spacing_policy=SpacingPolicy.STANDARD, school_corrections={"예시": "후보"},
        custom_char_limits={"subj": 100}, step_timeout_sec=2.25,
    )
    matcher = WhitelistMatcher(["가상"], ["예시"], ["SW"], ["cm", "kW"], ignore_numbers=False)
    data = dict(
        staged_entries=[(cell, para.virtual_text), (replace(cell), "별도 셀")], options=opts,
        whitelist=matcher, stitched_slice=[para], chunk_offset=10, chunk_dup_ranks=[1, 2],
    )
    payload = encode(data)
    assert isinstance(payload, bytes) and "합성 자료" in payload.decode("utf-8")
    assert json.loads(payload) and payload.count(b'"CellRecord"') == 2
    actual = decode(payload)
    assert vars(actual.pop("whitelist")) == vars(data.pop("whitelist"))
    assert actual == data
    assert actual["options"].mark_mode is MarkMode.HIGHLIGHT_MEMO
    assert actual["options"].spacing_policy is SpacingPolicy.STANDARD
    assert isinstance(actual["options"].output_dir, Path)
    first, second = actual["staged_entries"]
    copied = actual["stitched_slice"][0]
    assert first[0] is copied.primary_record is copied.segments[0].cell_record
    assert second[0] is not first[0]
    assert copied.segments[0].source_range(0, 2) == (0, 2)


def test_scan_reply_and_dictionary_tags_are_data():
    issue = SpellIssue(
        9, "예시", ["후보"], "후보", "표기", "확인", "문맥", action=IssueAction.USER_SKIPPED,
        kind=IssueKind.REVIEW_SPELLING, hwp_pos=(1, 2, 3), selected=False,
        segment_targets=[{"char_start": 1, "fragment_text": "예시", "other": None}],
    )
    reply = ([issue], ["경고"], False)
    back = decode(encode(reply))
    assert back == reply and type(back) is tuple
    assert back[0][0].kind is issue.kind and back[0][0].action is issue.action
    assert type(back[0][0].hwp_pos) is tuple
    ordinary = {"CellRecord": ["cell-ref", 1], (2, 3): {"가", "나"}, 5: None}
    assert decode(encode(ordinary)) == ordinary


@pytest.mark.parametrize("value", [object(), RuleSeverity.LOW, {1, 2}, lambda: None])
def test_unsupported_types_are_not_serialized(value):
    with pytest.raises(TypeError):
        encode(value)


@pytest.mark.parametrize("bad", [
    b'["os.system",["invalid"]]', b'{"__class__":"CellRecord"}', b'["CellRecord",[]]',
    b'["cell-ref",0]', b'["cell-ref",-1]', b'["dict",[[1,2],[1,3]]]',
    b'["set",[1]]', b'["whitelist",[null]]', b'["IssueKind","invalid"]', b'NaN', b'1e999', b'\xff',
])
def test_unknown_constructors_and_malformed_payloads_are_rejected(bad):
    with pytest.raises(ValueError):
        decode(bad)
