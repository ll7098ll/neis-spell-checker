"""Real Hancom Office End-to-End Integration Tests (100% Offline, Stealth Background, 2-Stage Review->Apply).

Verifies:
1. Hard socket block -> zero outbound network/API calls.
2. Stealth background execution -> Hancom main frame stays invisible & existing Hwp.exe untouched.
3. School-record relaxed spacing policy & 5 official NEIS local rules.
4. Selective review/apply -> ONLY teacher-checked items get native Track Changes / Highlight+Memo.
5. Exact 1:1 paragraph binding -> identical sentences across students or repeated words in one paragraph
   NEVER modify an unchecked student/occurrence!
6. Original file SHA-256 untouched, zero zombie Hwp.exe processes, zero leftover %TEMP% scan dirs.
7. Legacy .hwp auto-conversion works end-to-end.
"""

from __future__ import annotations

import socket
import tempfile
import time
import zipfile
from pathlib import Path

import pytest
from lxml import etree

from saenggibu_checker.hwp_engine import HancomSpellEngine
from saenggibu_checker.models import CheckOptions, IssueAction, IssueKind, MarkMode, SpacingPolicy
from saenggibu_checker.pipeline import (
    apply_scan_result,
    cleanup_scan_temp,
    run_check_pipeline,
    scan_document_pipeline,
)
from saenggibu_checker.security import detect_hancom_installation, get_running_hwp_pids

pytestmark = pytest.mark.skipif(
    not detect_hancom_installation()["com_registered"],
    reason="Hancom Office COM (HWPFrame.HwpObject) is not installed on this machine.",
)


@pytest.fixture(autouse=True)
def block_all_network(monkeypatch):
    def _forbidden_socket(*args, **kwargs):
        raise RuntimeError("NETWORK ACCESS FORBIDDEN during E2E Hancom test!")

    monkeypatch.setattr(socket, "socket", _forbidden_socket)


def _build_dummy_school_record(dst: Path, fmt: str = "HWPX") -> Path:
    """Create a realistic NEIS-style school record table using headless Hancom COM."""
    rows = [
        ("번호", "성명", "행동특성 및 종합의견", "세부능력 및 특기사항"),
        ("1", "김쀍윤", "수업 중 다소 산만하여 지도가 필요함.", "김쀍윤 학생은 수학문제를 매우열심히 풀엇다. 수업에 적극적으로 참며하고 귺롷게 발표함."),
        ("2", "박서준", "친구들과 원만한 관계를 유지함.", "독서  토론에서 핵심 근거를 정리하여 발표함. 맟춤법이 틀렷습니다."),
        ("3", "이도현", "책임감이 강하고 성실함.", "실험 과정에서 (소수)÷(소수)를 분석함. 서울대 진학을 희망함."),
    ]
    with HancomSpellEngine(stealth=True) as eng:
        hwp = eng._hwp
        assert hwp is not None
        t_act = hwp.CreateAction("TableCreate")
        t_set = t_act.CreateSet()
        t_act.GetDefault(t_set)
        t_set.SetItem("Rows", len(rows))
        t_set.SetItem("Cols", 4)
        t_act.Execute(t_set)

        for r_i, row in enumerate(rows):
            for c_i, val in enumerate(row):
                eng._insert_text(val)
                if not (r_i == len(rows) - 1 and c_i == 3):
                    hwp.HAction.Run("TableRightCell")

        hwp.SaveAs(str(dst.resolve()), fmt, "")
    return dst


def _inspect_hwpx_marks(hwpx_path: Path) -> dict[str, int | list[str]]:
    with zipfile.ZipFile(hwpx_path, "r") as zf:
        sec = etree.fromstring(zf.read("Contents/section0.xml"))
        hdr = etree.fromstring(zf.read("Contents/header.xml"))

    deletes = [el for el in sec.iter() if etree.QName(el).localname == "deleteBegin"]
    inserts = [el for el in sec.iter() if etree.QName(el).localname == "insertBegin"]
    markpens = [el for el in sec.iter() if etree.QName(el).localname == "markpenBegin"]
    memos = [
        el for el in sec.iter()
        if etree.QName(el).localname == "fieldBegin" and el.get("type") == "MEMO"
    ]
    hdr_tcs = [el for el in hdr.iter() if etree.QName(el).localname == "trackChange"]

    deleted_texts: list[str] = []
    for el in deletes:
        if el.tail:
            deleted_texts.append(el.tail)

    return {
        "delete_count": len(deletes),
        "insert_count": len(inserts),
        "markpen_count": len(markpens),
        "memo_count": len(memos),
        "header_tc_count": len(hdr_tcs),
        "deleted_texts": deleted_texts,
    }


def test_e2e_two_stage_review_and_relaxed_spacing(tmp_path: Path):
    """Test Stage 1 stealth scan + school-record relaxed spacing + 5 NEIS rules + selective Stage 2 apply."""
    pre_pids = get_running_hwp_pids()
    src = _build_dummy_school_record(tmp_path / "1학년_종합일람표.hwpx", fmt="HWPX")

    opts = CheckOptions(
        mark_mode=MarkMode.HYBRID,
        spacing_policy=SpacingPolicy.SCHOOL_RELAXED,
        auto_extract_student_names=True,
        enable_local_rules=True,
        stealth_background=True,
    )

    scan = scan_document_pipeline(src, options=opts)
    try:
        assert {"김쀍윤", "박서준", "이도현"}.issubset(set(scan.auto_student_names))

        by_word = {x.original_word: x for x in scan.spell_issues}

        assert by_word["수학문제를"].kind == IssueKind.STRICT_SPACING
        assert by_word["수학문제를"].selected is False
        assert by_word["매우열심히"].kind == IssueKind.STRICT_SPACING
        assert by_word["매우열심히"].selected is False

        assert by_word["풀엇다"].kind == IssueKind.TYPO and by_word["풀엇다"].selected is True
        assert by_word["참며하고"].kind == IssueKind.TYPO and by_word["참며하고"].selected is True
        assert by_word["맟춤법이"].kind == IssueKind.TYPO and by_word["맟춤법이"].selected is True
        assert by_word["틀렷습니다"].kind == IssueKind.TYPO and by_word["틀렷습니다"].selected is True
        assert by_word["귺롷게"].kind == IssueKind.NO_SUGGESTION and by_word["귺롷게"].selected is True

        double_sp = [x for x in scan.spell_issues if "  " in x.original_word]
        assert len(double_sp) >= 1
        assert all(x.kind == IssueKind.OBVIOUS_SPACING and x.selected is True for x in double_sp)

        kim_hits = [x for x in scan.spell_issues if "김쀍윤" in x.original_word]
        assert all(x.action == IssueAction.WHITELIST_SKIPPED and x.selected is False for x in kim_hits)

        # Simulate teacher UNCHECKING '틀렷습니다'
        by_word["틀렷습니다"].selected = False

        res = apply_scan_result(scan, options=opts)
    finally:
        cleanup_scan_temp(scan)

    assert res.source_integrity_ok is True
    assert res.output_hwpx_path.exists()
    assert res.xlsx_report_path and res.xlsx_report_path.exists()

    xml_stats = _inspect_hwpx_marks(res.output_hwpx_path)
    deleted = xml_stats["deleted_texts"]

    assert "풀엇다" in deleted
    assert "참며하고" in deleted
    assert "맟춤법이" in deleted
    assert any("  " in d for d in deleted)

    assert "수학문제를" not in deleted
    assert "매우열심히" not in deleted
    assert "틀렷습니다" not in deleted

    assert xml_stats["markpen_count"] >= 1
    assert xml_stats["memo_count"] >= 1

    # Official NEIS local rules caught 명사형 어미, 기재 금지어(서울대), 특수문자 지양(÷), 누가기록 확인(산만)!
    rule_types = {r.rule_type for r in res.local_rule_issues}
    assert {"명사형 어미", "기재 금지어", "특수문자 지양", "누가기록 확인"}.issubset(rule_types)

    time.sleep(0.3)
    assert get_running_hwp_pids() - pre_pids == set()


def test_e2e_highlight_memo_only_standard_spacing(tmp_path: Path):
    pre_pids = get_running_hwp_pids()
    src = _build_dummy_school_record(tmp_path / "원문보존_테스트.hwpx", fmt="HWPX")

    opts = CheckOptions(
        mark_mode=MarkMode.HIGHLIGHT_MEMO,
        spacing_policy=SpacingPolicy.STANDARD,
        auto_extract_student_names=True,
        enable_local_rules=False,
        generate_xlsx_report=False,
        stealth_background=True,
    )
    res = run_check_pipeline(src, options=opts)

    assert res.source_integrity_ok is True
    xml_stats = _inspect_hwpx_marks(res.output_hwpx_path)
    assert xml_stats["delete_count"] == 0
    assert xml_stats["insert_count"] == 0
    assert xml_stats["markpen_count"] >= 6
    assert xml_stats["memo_count"] >= 6

    time.sleep(0.3)
    assert get_running_hwp_pids() - pre_pids == set()


def test_e2e_legacy_hwp_auto_conversion(tmp_path: Path):
    pre_pids = get_running_hwp_pids()
    src_hwp = _build_dummy_school_record(tmp_path / "구버전_일람표.hwp", fmt="HWP")
    assert src_hwp.exists()

    res = run_check_pipeline(
        src_hwp,
        options=CheckOptions(
            mark_mode=MarkMode.HYBRID,
            spacing_policy=SpacingPolicy.SCHOOL_RELAXED,
            stealth_background=True,
        ),
    )
    assert res.source_integrity_ok is True
    assert res.output_hwpx_path.suffix == ".hwpx"
    assert res.count_track_changed >= 4

    time.sleep(0.3)
    assert get_running_hwp_pids() - pre_pids == set()


def test_e2e_no_double_modification_on_repeated_and_adjacent_errors(tmp_path: Path):
    """Regression test: repeated typos/spaces, adjacent multi-spaces, typo+space, and re-runs NEVER double-modify!"""
    pre_pids = get_running_hwp_pids()
    src = tmp_path / "중복수정방지_테스트.hwpx"

    with HancomSpellEngine(stealth=True) as eng:
        assert eng._hwp is not None
        txt = (
            "첫 번째 학생은 수학 문제를 열심히 풀엇다.\r\n"
            "두 번째 학생도 수학 문제를 열심히 풀엇다.\r\n"
            "세 번째 학생은 수학 문제를 열심히 풀엇다.\r\n"
            "네 번째 학생은 독서  토론을   진행함.\r\n"
            "다섯 번째 학생은 의견을 발표함  .\r\n"
            "여섯 번째 학생은 적극적으로 참여함.  배구형 경기를 즐김.\r\n"
            "일곱 번째 학생은 적극적으로 참여함.  배구형 경기를 즐김.\r\n"
        )
        eng._hwp.SetTextFile(txt, "TEXT", "")
        eng._hwp.SaveAs(str(src.resolve()), "HWPX", "")
        eng._hwp.Clear(1)

    opts = CheckOptions(
        mark_mode=MarkMode.HYBRID,
        spacing_policy=SpacingPolicy.SCHOOL_RELAXED,
        generate_xlsx_report=False,
        stealth_background=True,
    )
    res = run_check_pipeline(src, options=opts)
    assert res.source_integrity_ok is True
    assert res.warnings == []

    with zipfile.ZipFile(res.output_hwpx_path, "r") as zf:
        sec = etree.fromstring(zf.read("Contents/section0.xml"))

    accepted_paras: list[str] = []
    for p_el in sec.xpath("./*[local-name()='p']"):
        acc: list[str] = []
        in_del = 0
        in_ins = 0
        for t in p_el.xpath("./*[local-name()='run']/*[local-name()='t']"):
            if t.text and in_del == 0:
                acc.append(t.text)
            for sub in t:
                ln = etree.QName(sub).localname
                if ln == "deleteBegin":
                    assert in_del == 0 and in_ins == 0, "Nested deleteBegin detected!"
                    in_del += 1
                elif ln == "deleteEnd":
                    in_del -= 1
                elif ln == "insertBegin":
                    assert in_del == 0 and in_ins == 0, "Nested insertBegin detected!"
                    in_ins += 1
                elif ln == "insertEnd":
                    in_ins -= 1
                if sub.tail and in_del == 0:
                    acc.append(sub.tail)
        line = "".join(acc).strip()
        if line:
            accepted_paras.append(line)

    assert accepted_paras == [
        "첫 번째 학생은 수학 문제를 열심히 풀었다.",
        "두 번째 학생도 수학 문제를 열심히 풀었다.",
        "세 번째 학생은 수학 문제를 열심히 풀었다.",
        "네 번째 학생은 독서 토론을 진행함.",
        "다섯 번째 학생은 의견을 발표함.",
        "여섯 번째 학생은 적극적으로 참여함. 배구형 경기를 즐김.",
        "일곱 번째 학생은 적극적으로 참여함. 배구형 경기를 즐김.",
    ]

    res2 = run_check_pipeline(res.output_hwpx_path, options=opts)
    assert res2.count_track_changed == 0
    assert any("이미 수정표시" in w for w in res2.warnings)

    time.sleep(0.3)
    assert get_running_hwp_pids() - pre_pids == set()


def test_e2e_exact_paragraph_binding_on_duplicate_unchecked_first(tmp_path: Path):
    """Regression test: unchecking Student 1 and checking Student 2 with identical phrases modifies ONLY Student 2!
    Also verifies identical byte-for-byte paragraphs and duplicate typos within the SAME paragraph!
    """
    pre_pids = get_running_hwp_pids()
    pre_temps = set(Path(tempfile.gettempdir()).glob("saenggibu_scan_*"))
    src = tmp_path / "중복문구_선택정확도.hwpx"

    with HancomSpellEngine(stealth=True) as eng:
        assert eng._hwp is not None
        txt = (
            "학생1은 문제를 열심히 풀엇다.\r\n"
            "학생2는 문제를 열심히 풀엇다.\r\n"
            "문제를 열심히 풀엇다.\r\n"
            "문제를 열심히 풀엇다.\r\n"
            "한 문단에서 풀엇다. 또 풀엇다.\r\n"
        )
        eng._hwp.SetTextFile(txt, "TEXT", "")
        eng._hwp.SaveAs(str(src.resolve()), "HWPX", "")
        eng._hwp.Clear(1)

    opts = CheckOptions(
        mark_mode=MarkMode.HYBRID,
        spacing_policy=SpacingPolicy.SCHOOL_RELAXED,
        generate_xlsx_report=False,
        stealth_background=True,
    )
    scan = scan_document_pipeline(src, options=opts)
    try:
        hits = [x for x in scan.spell_issues if x.original_word == "풀엇다"]
        assert len(hits) == 6, f"Expected 6 hits for '풀엇다', got {len(hits)}"
        # Para 0 (학생1): UNCHECK!  Para 1 (학생2): CHECK!
        hits[0].selected = False
        hits[1].selected = True
        # Para 2 (identical copy #0): UNCHECK!  Para 3 (identical copy #1): CHECK!
        hits[2].selected = False
        hits[3].selected = True
        # Para 4 (same para 1st '풀엇다'): UNCHECK!  (same para 2nd '풀엇다'): CHECK!
        hits[4].selected = False
        hits[5].selected = True

        res = apply_scan_result(scan, options=opts)
    finally:
        cleanup_scan_temp(scan)

    assert res.warnings == []
    assert res.count_track_changed == 3

    with zipfile.ZipFile(res.output_hwpx_path, "r") as zf:
        sec = etree.fromstring(zf.read("Contents/section0.xml"))

    para_accepted: list[str] = []
    para_has_del: list[bool] = []
    for p_el in sec.xpath("./*[local-name()='p']"):
        acc: list[str] = []
        in_del = 0
        for t in p_el.xpath("./*[local-name()='run']/*[local-name()='t']"):
            if t.text and in_del == 0:
                acc.append(t.text)
            for sub in t:
                ln = etree.QName(sub).localname
                if ln == "deleteBegin":
                    in_del += 1
                elif ln == "deleteEnd":
                    in_del -= 1
                if sub.tail and in_del == 0:
                    acc.append(sub.tail)
        line = "".join(acc).strip()
        if line:
            para_accepted.append(line)
            para_has_del.append(bool(p_el.xpath(".//*[local-name()='deleteBegin']")))

    assert para_has_del == [False, True, False, True, True]
    assert para_accepted == [
        "학생1은 문제를 열심히 풀엇다.",       # Untouched!
        "학생2는 문제를 열심히 풀었다.",       # Modified!
        "문제를 열심히 풀엇다.",               # Untouched identical copy #0!
        "문제를 열심히 풀었다.",               # Modified identical copy #1!
        "한 문단에서 풀엇다. 또 풀었다.",      # ONLY 2nd occurrence in same para modified!
    ]

    time.sleep(0.3)
    assert get_running_hwp_pids() - pre_pids == set()
    assert set(Path(tempfile.gettempdir()).glob("saenggibu_scan_*")) - pre_temps == set()


def test_generated_edits_survive_hancom_accept_and_reject(tmp_path: Path):
    """Reopen a synthetic file with Hancom, resolve edits and inspect the resaved document."""
    from saenggibu_checker.pipeline import LocalOnlyEngine
    from saenggibu_checker.hwpx_parser import parse_hwpx_structure

    if get_running_hwp_pids():
        pytest.skip("A private Hancom session is required.")
    src = tmp_path / "source.hwpx"
    initial = "오늘 문제를 풀엇다."
    corrected = "오늘 문제를 풀었다."
    with HancomSpellEngine(stealth=True) as engine:
        hwp = engine._hwp
        assert hwp.SetTextFile(initial, "TEXT", "")
        assert hwp.SaveAs(str(src), "HWPX", "")
        hwp.Clear(1)
        del hwp
    result = run_check_pipeline(src, options=CheckOptions(
        generate_xlsx_report=False, enable_local_rules=False,
    ), engine=LocalOnlyEngine())
    assert result.count_track_changed == 1
    for command, expected in (("TrackChangeApplyAll", corrected), ("TrackChangeCancelAll", initial)):
        target = tmp_path / (command + ".hwpx")
        with HancomSpellEngine(stealth=True) as engine:
            hwp = engine._hwp
            assert engine._open_with_security_guard(result.output_hwpx_path, "HWPX")
            # Limit confirmation handling to the specific edit action in this test.
            previous = hwp.SetMessageBoxMode(0x00010010)
            try:
                hwp.HAction.Run(command)
            finally:
                hwp.SetMessageBoxMode(previous)
            assert hwp.SaveAs(str(target), "HWPX", "")
            hwp.Clear(1)
            del hwp
        records, _ = parse_hwpx_structure(target)
        assert [r.text for r in records if not r.is_system_cell] == [expected]
        stats = _inspect_hwpx_marks(target)
        assert stats["delete_count"] == stats["insert_count"] == 0
