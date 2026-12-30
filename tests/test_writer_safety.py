"""Offline regression cases for applying a review against original coordinates."""

from pathlib import Path
import socket
from zipfile import ZipFile

from lxml import etree
import pytest

from saenggibu_checker import hwpx_writer as writer
from saenggibu_checker.hwpx_parser import parse_hwpx_structure
from saenggibu_checker.models import CheckOptions, IssueAction, LocalRuleIssue, MarkMode, RuleSeverity, SpellIssue
from saenggibu_checker.table_stitcher import resolve_issue_on_stitched_paragraph, stitch_table_records

SEC = "Contents/section0.xml"
HP = f"{{{writer.NS_HP}}}"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def block(*args, **kwargs):
        raise AssertionError("Network access is disabled for writer tests")

    monkeypatch.setattr(socket, "socket", block)


def _typo(text, needle, repl, uid=0):
    pos = text.rindex(needle)
    return SpellIssue(
        1, needle, [repl], repl, "", "", text, section_name=SEC, para_uid=uid,
        staged_para_text=text, char_start=pos, char_end=pos + len(needle),
    )


def _rule(text, needle, uid=0, severity=RuleSeverity.HIGH):
    pos = text.rindex(needle)
    return LocalRuleIssue(
        "표현", "위치", needle, text, "검토", severity=severity, selected=True,
        section_name=SEC, para_uid=uid, orig_para_text=text, char_start=pos, char_end=pos + len(needle),
    )


def _paragraphs(path):
    with ZipFile(path) as archive:
        return etree.fromstring(archive.read(SEC)).findall(HP + "p")


def _read(p, *, reject=False):
    """Independently reconstruct visible and highlighted text from simple fixtures."""
    visible, marked = [], []
    omit, pen = False, ""
    revision = "insert" if reject else "delete"
    for t in p.findall(f"./{HP}run/{HP}t"):
        if t.text:
            visible.append(t.text)
        for item in t:
            kind = etree.QName(item).localname
            if kind == revision + "Begin":
                omit = True
            elif kind == revision + "End":
                omit = False
            elif kind == "tab":
                visible.append("\t")
            elif kind == "lineBreak":
                visible.append("\n")
            elif kind == "markpenBegin":
                assert not pen
                pen = item.get("color")
            elif kind == "markpenEnd":
                assert pen
                pen = ""
            if item.tail and not omit:
                visible.append(item.tail)
                if pen:
                    marked.extend((ch, pen) for ch in item.tail)
    assert not omit and not pen
    return "".join(visible), marked


def test_same_suffix_rule_on_corrected_paragraph_does_not_jump_to_unselected_student(tmp_path):
    texts = ["앞 학생은 문제를 열심히 풀엇다.", "뒤 학생은 문제를 열심히 풀엇다."]
    path = writer.build_staging_hwpx(texts, tmp_path / "suffix.hwpx")
    spells = [_typo(t, "풀엇다", "풀었다", i) for i, t in enumerate(texts)]
    rules = [_rule(t, "문제를 열심히 풀엇다.", i) for i, t in enumerate(texts)]
    spells[0].selected = rules[0].selected = False
    assert writer.apply_review_to_hwpx_xml(path, spells, rules, CheckOptions()) == []
    first, last = _paragraphs(path)
    assert _read(first) == (texts[0], [])
    assert not first.findall(f".//{HP}fieldBegin")
    assert _read(last, reject=True)[0] == texts[1]
    assert _read(last)[0] == "뒤 학생은 문제를 열심히 풀었다."
    assert "".join(ch for ch, _ in _read(last)[1]) == "문제를 열심히 풀었다."
    assert len(last.findall(f".//{HP}fieldBegin")) == 1
    assert spells[0].action == rules[0].action == IssueAction.USER_SKIPPED
    assert spells[1].action == IssueAction.TRACK_CHANGED
    assert rules[1].action == IssueAction.HIGHLIGHT_MEMO


def test_repeated_word_after_leading_spaces_decomposed_jamo_and_emoji(tmp_path):
    raw = "     가🙂 풀엇다 풀엇다.   "
    path = writer.build_staging_hwpx([raw], tmp_path / "spaces.hwpx")
    records, _ = parse_hwpx_structure(path)
    staged, = stitch_table_records(records).staged_paragraphs
    spell = _typo(staged.virtual_text, "풀엇다", "풀었다")
    assert resolve_issue_on_stitched_paragraph(spell, staged) is spell
    assert writer.apply_review_to_hwpx_xml(path, [spell], [], CheckOptions()) == []
    p, = _paragraphs(path)
    assert _read(p)[0] == "     가🙂 풀엇다 풀었다.   "
    assert _read(p, reject=True)[0] == raw


@pytest.mark.parametrize("invalid", ["uid", "section", "paragraph", "start", "end", "only", "missing"])
def test_reject_stale_or_missing_coordinates_without_changing_archive(tmp_path, invalid):
    text = "겹친 문장. 같은 표현."
    path = writer.build_staging_hwpx([text, "다른 문장. 같은 표현."], tmp_path / "stale.hwpx")
    before = path.read_bytes()
    rule = _rule(text, "같은 표현")
    spell = _typo(text, "같은 표현", "교정")
    for issue in [rule, spell]:
        if invalid == "uid":
            issue.para_uid = 999
        elif invalid == "section":
            issue.section_name = "Contents/section9.xml"
        elif invalid == "paragraph":
            issue.para_uid = 1
        elif invalid == "start":
            issue.char_start -= 1
        elif invalid == "end":
            issue.char_end += 1
        elif invalid == "only":
            issue.review_only = True
        elif invalid == "missing":
            rule.orig_para_text = spell.staged_para_text = ""
    warnings = writer.apply_review_to_hwpx_xml(path, [spell], [rule], CheckOptions())
    assert len(warnings) == 2
    assert all("같은 표현" not in w for w in warnings)
    assert rule.action == spell.action == IssueAction.REPORT_ONLY
    assert rule.apply_reason and spell.apply_reason
    assert path.read_bytes() == before


def test_highlight_ranges_keep_every_memo_and_follow_multiple_length_changes(tmp_path):
    text = "가나다라마바"
    path = writer.build_staging_hwpx([text], tmp_path / "merge.hwpx")
    spells = [_typo(text, "가", "첫번째"), _typo(text, "다라", "둘")]
    rules = [_rule(text, "나다", severity=RuleSeverity.LOW), _rule(text, "라마"), _rule(text, "라마")]
    assert writer.apply_review_to_hwpx_xml(path, spells, rules, CheckOptions()) == []
    p, = _paragraphs(path)
    assert _read(p) == ("첫번째나둘마바", [("나", "#E1F5FE"), ("둘", "#FFCDD2"), ("마", "#FFCDD2")])
    assert _read(p, reject=True)[0] == text
    memos = p.findall(f".//{HP}fieldBegin")
    assert len(memos) == len({m.get("fieldid") for m in memos}) == 3
    assert all(r.action == IssueAction.HIGHLIGHT_MEMO for r in rules)


def test_conflicting_corrections_are_both_blocked_but_unrelated_edit_applies(tmp_path):
    text = "가나다라마"
    path = writer.build_staging_hwpx([text], tmp_path / "conflict.hwpx")
    issues = [_typo(text, "가나", "다"), _typo(text, "나다", "나"), _typo(text, "라마", "끝")]
    warnings = writer.apply_review_to_hwpx_xml(path, issues, [], CheckOptions())
    assert len(warnings) == 2
    assert all(i.action == IssueAction.REPORT_ONLY and "겹" in i.apply_reason for i in issues[:2])
    assert issues[2].action == IssueAction.TRACK_CHANGED
    assert _read(_paragraphs(path)[0])[0] == "가나다끝"


def _multi_run(path: Path):
    xml = f"""<sec xmlns:hp="{writer.NS_HP}"><hp:p>
       <hp:run charPrIDRef="1"><hp:t>앞<hp:tab width="300"/>풀</hp:t></hp:run>
       <hp:run charPrIDRef="2"><hp:t>엇다<hp:lineBreak/>뒤</hp:t></hp:run>
       </hp:p></sec>"""
    with ZipFile(path, "w") as archive:
        archive.writestr("Contents/header.xml", writer._MINIMAL_HEADER_XML.encode())
        archive.writestr(SEC, xml.encode())
        archive.writestr("BinData/picture.png", b"opaque asset")
    return path


def test_preserve_controls_and_run_styles_when_rejecting_changes(tmp_path):
    path = _multi_run(tmp_path / "runs.hwpx")
    text = "앞 풀엇다 뒤"
    spell = _typo(text, "풀엇다", "풀었다")
    rule = _rule(text, "엇다 뒤")
    assert writer.apply_review_to_hwpx_xml(path, [spell], [rule], CheckOptions()) == []
    p, = _paragraphs(path)
    assert _read(p)[0] == "앞\t풀었다\n뒤"
    assert _read(p, reject=True)[0] == "앞\t풀엇다\n뒤"
    assert p.find(f".//{HP}tab").get("width") == "300"
    deleted = [(e.getparent().getparent().get("charPrIDRef"), e.tail) for e in p.iter(HP + "deleteBegin")]
    assert deleted == [("1", "풀"), ("2", "엇다")]
    with ZipFile(path) as archive:
        assert archive.read("BinData/picture.png") == b"opaque asset"


def test_change_across_tab_becomes_memo_not_a_destructive_edit(tmp_path):
    path = _multi_run(tmp_path / "controls.hwpx")
    spell = _typo("앞 풀엇다 뒤", "앞 풀", "앞풀")
    warnings = writer.apply_review_to_hwpx_xml(path, [spell], [], CheckOptions())
    assert warnings and "탭" in spell.apply_reason
    assert spell.memo_attached and spell.action == IssueAction.HIGHLIGHT_MEMO
    assert _read(_paragraphs(path)[0])[0] == "앞\t풀엇다\n뒤"


def test_invalid_page_fragment_blocks_entire_selection(tmp_path):
    path = writer.build_staging_hwpx(["앞", "엇다"], tmp_path / "split.hwpx")
    before = path.read_bytes()
    spell = _typo("풀엇다", "풀엇다", "풀었다")
    rule = _rule("풀엇다", "풀엇다")
    spell.segment_targets = rule.segment_targets = [
        dict(section_name=SEC, para_uid=i, orig_para_text=word, fragment_text=word, char_start=0, char_end=len(word))
        for i, word in enumerate(["풀", "엇다"])
    ]
    assert len(writer.apply_review_to_hwpx_xml(path, [spell], [rule], CheckOptions())) == 2
    assert rule.action == spell.action == IssueAction.REPORT_ONLY
    assert path.read_bytes() == before


def test_guard_existing_revisions_and_annotation_only_mode(tmp_path):
    text = "원문"
    path = writer.build_staging_hwpx([text], tmp_path / "memo.hwpx")
    spell = _typo(text, text, "제안")
    assert writer.apply_review_to_hwpx_xml(path, [spell], [], CheckOptions(mark_mode=MarkMode.HIGHLIGHT_MEMO)) == []
    assert _read(_paragraphs(path)[0])[0] == text
    assert spell.memo_attached
    path = writer.build_staging_hwpx([text], tmp_path / "tracked.hwpx")
    assert writer.apply_review_to_hwpx_xml(path, [spell], [], CheckOptions()) == []
    before = path.read_bytes()
    revised = _typo("제안", "제안", "중복 교정")
    assert writer.apply_review_to_hwpx_xml(path, [revised], [], CheckOptions())
    assert revised.action == IssueAction.REPORT_ONLY
    assert path.read_bytes() == before


def test_verification_failure_never_publishes_candidate(tmp_path, monkeypatch):
    path = writer.build_staging_hwpx(["첫 문단", "둘째 문단"], tmp_path / "protected.hwpx")
    before = path.read_bytes()
    spell = _typo("첫 문단", "첫", "첫째")
    render = writer._render_plan

    def damage_other_paragraph(plan, header, sections, paragraphs, progress_cb):
        render(plan, header, sections, paragraphs, progress_cb)
        paragraphs[SEC, 1].find(f"./{HP}run/{HP}t").text = "오류"

    monkeypatch.setattr(writer, "_render_plan", damage_other_paragraph)
    with pytest.raises(RuntimeError, match="검증"):
        writer.apply_review_to_hwpx_xml(path, [spell], [], CheckOptions())
    assert path.read_bytes() == before
    assert spell.action == IssueAction.REPORT_ONLY and spell.apply_reason
    assert not list(tmp_path.glob("*.hwpx.tmp"))


@pytest.mark.parametrize("tag, attr", [("insertBegin", "TcId"), ("fieldEnd", "beginIDRef"), ("markpenBegin", "color")])
def test_broken_xml_references_or_pen_are_not_reported_as_success(tmp_path, monkeypatch, tag, attr):
    raw = "낱말을 풀엇다."
    path = writer.build_staging_hwpx([raw], tmp_path / "refs.hwpx")
    before = path.read_bytes()
    spell = _typo(raw, "풀엇다", "풀었다")
    rule = _rule(raw, "낱말")
    render = writer._render_plan

    def break_markup(plan, header, sections, paragraphs, progress_cb):
        render(plan, header, sections, paragraphs, progress_cb)
        paragraphs[SEC, 0].find(f".//{HP}{tag}").set(attr, "invalid")

    monkeypatch.setattr(writer, "_render_plan", break_markup)
    with pytest.raises(RuntimeError):
        writer.apply_review_to_hwpx_xml(path, [spell], [rule], CheckOptions())
    assert path.read_bytes() == before
    assert spell.action == rule.action == IssueAction.REPORT_ONLY


def test_missing_segment_key_cannot_fall_back_to_virtual_coordinates(tmp_path):
    path = writer.build_staging_hwpx(["원문"], tmp_path / "missing.hwpx")
    before = path.read_bytes()
    spell = _typo("원문", "원문", "교정")
    spell.segment_targets = [{"para_uid": 0, "section_name": SEC, "fragment_text": "원문"}]
    assert writer.apply_review_to_hwpx_xml(path, [spell], [], CheckOptions())
    assert spell.action == IssueAction.REPORT_ONLY and spell.apply_reason
    assert path.read_bytes() == before
