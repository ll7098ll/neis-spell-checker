"""100% offline unit & regression tests (hard socket blocking proves zero network/API calls)."""

from __future__ import annotations

import os
import socket
import zipfile
from pathlib import Path

import pytest
from openpyxl import load_workbook

from saenggibu_checker.hwpx_parser import (
    is_nominal_ending_sentence,
    parse_hwpx_structure,
    run_local_rules,
)
from saenggibu_checker.models import (
    CellRecord,
    CheckResult,
    IssueAction,
    IssueKind,
    LocalRuleIssue,
    MarkMode,
    ScanResult,
    SpacingPolicy,
    SpellIssue,
)
from saenggibu_checker.reporter import generate_xlsx_report, sanitize_excel_value
from saenggibu_checker.settings import (
    AppSettings,
    DEFAULT_ALLOWED_ENGLISH_NOUNS,
    DEFAULT_ALLOWED_UNITS,
    load_app_settings,
    save_app_settings,
)
from saenggibu_checker.spacing_filter import (
    classify_spell_issue,
    default_selected_for_kind,
    detect_extra_obvious_spacing_issues,
    match_neis_system_exclusion,
)
from saenggibu_checker.whitelist import WhitelistMatcher, normalize_hwp_token


@pytest.fixture(autouse=True)
def block_all_network(monkeypatch):
    """Hard guardrail: fail immediately if any code attempts outbound network access."""

    def _forbidden_socket(*args, **kwargs):
        raise RuntimeError("NETWORK ACCESS FORBIDDEN: 100% offline mode violated!")

    monkeypatch.setattr(socket, "socket", _forbidden_socket)


def test_compose_compat_jamo_from_hancom_saveblock():
    assert normalize_hwp_token("김\u3164ㅃㅞㄺ윤") == "김쀍윤"
    assert normalize_hwp_token("\u3164ㄱㅡㄲ\u3164ㄹㅗㅎ게") == "귺롷게"
    assert normalize_hwp_token("\u3164ㅁㅏㅊ춤법이") == "맟춤법이"
    assert normalize_hwp_token("ㅋㅋㅋ") == "ㅋㅋㅋ"


def test_school_record_smart_spacing_classifier_and_no_period_regression():
    # Genuine typos -> TYPO (checked in both policies)
    assert classify_spell_issue("풀엇다", ["풀었다"]) == IssueKind.TYPO
    assert classify_spell_issue("참며하고", ["참여하고"]) == IssueKind.TYPO
    assert classify_spell_issue("맟춤법이", ["맞춤법이"]) == IssueKind.TYPO

    # Regression: trailing typo in sentence missing a period must NOT be hidden as page-split!
    assert classify_spell_issue("풀엇다", ["풀었다"], "어미 오류", "", para_text="수학 문제를 열심히 풀엇다") == IssueKind.TYPO
    tbl_rec = CellRecord(location="김하윤 · 세특", text="수학 문제를 열심히 풀엇다", table_index=1, row_index=2, col_index=3)
    assert classify_spell_issue("풀엇다", ["풀었다"], "", "", para_text="수학 문제를 열심히 풀엇다", matched_record=tbl_rec) == IssueKind.TYPO

    # Genuine mid-word page cut in a table cell (e.g. '어울') still relaxes gracefully
    cut_rec = CellRecord(location="김하윤 · 세특", text="친구들과 잘 어울", table_index=1, row_index=2, col_index=3)
    assert classify_spell_issue("어울", ["어울림"], "맞춤법", "", para_text="친구들과 잘 어울", matched_record=cut_rec) == IssueKind.STYLE_ADVISORY

    # No suggestion -> NO_SUGGESTION
    assert classify_spell_issue("귺롷게", []) == IssueKind.NO_SUGGESTION

    # Obvious spacing mistakes -> OBVIOUS_SPACING
    assert classify_spell_issue("독서  토론에서", ["독서 토론에서"]) == IssueKind.OBVIOUS_SPACING
    assert classify_spell_issue("발표함 .", ["발표함."]) == IssueKind.OBVIOUS_SPACING
    assert classify_spell_issue("학생 은", ["학생은"]) == IssueKind.OBVIOUS_SPACING
    assert classify_spell_issue("참여 함", ["참여함"]) == IssueKind.OBVIOUS_SPACING

    # Style / translation / punctuation / wording advisories -> STYLE_ADVISORY
    assert classify_spell_issue("자신의 생각을", ["제 생각을"], "맞춤법 오류", "영어 투 표현입니다.") == IssueKind.STYLE_ADVISORY
    assert classify_spell_issue("흥미를 가지고", ["흥미가 있고"], "단어 사용 오류", '"가지고"를 소유의 의미로 쓰는 것이 아니라면 적절한 우리말로 바꿔 써야 좋습니다.') == IssueKind.STYLE_ADVISORY
    assert classify_spell_issue("학급에서 해야", ["학급에서 해야."], "문장부호 오류", "종결어미 다음에는 종결형 문장부호를 써야 바릅니다.") == IssueKind.STYLE_ADVISORY
    assert classify_spell_issue("컨텐츠를", ["콘텐츠를"], "외래어 표기 오류", "외래어 표기법에 따라 '콘텐츠'로 적는 것이 좋습니다.") == IssueKind.STYLE_ADVISORY
    assert default_selected_for_kind(IssueKind.STYLE_ADVISORY, SpacingPolicy.SCHOOL_RELAXED) is False
    assert default_selected_for_kind(IssueKind.STYLE_ADVISORY, SpacingPolicy.STANDARD) is True

    # NEIS system areas -> EXCLUDED
    assert match_neis_system_exclusion("1학년  1반", "1학년  1반", None)[0] is True
    assert match_neis_system_exclusion("건강걷기부", "(건강걷기부(1-1) : 방과후학교스포츠클럽)", None)[0] is True
    vol_rec = CellRecord(location="학생 · 봉사활동 실적", text="봉사", column_role="봉사활동 실적", is_system_cell=True)
    assert match_neis_system_exclusion("환경보호", "환경보호 활동하기", vol_rec)[0] is True

    # Strict compound-split spacing -> STRICT_SPACING
    assert classify_spell_issue("수학문제를", ["수학 문제를"]) == IssueKind.STRICT_SPACING
    assert default_selected_for_kind(IssueKind.STRICT_SPACING, SpacingPolicy.SCHOOL_RELAXED) is False
    assert default_selected_for_kind(IssueKind.STRICT_SPACING, SpacingPolicy.STANDARD) is True


def test_extra_obvious_spacing_detector_and_flanked_space_replacement():
    recs = [
        CellRecord(location="표1 행2 열3 (박서준)", text="독서  토론을   진행함 . 전각\u3000공백도 있음."),
    ]
    extras = detect_extra_obvious_spacing_issues(recs, existing_issues=[], start_index=0)
    originals = [e.original_word for e in extras]
    repls = [e.selected_replacement for e in extras]
    assert "독서  토론을" in originals and "독서 토론을" in repls
    assert "전각\u3000공백도" in originals and "전각 공백도" in repls
    assert "진행함 ." in originals and "진행함." in repls

    # All emitted spans in the same line MUST be strictly disjoint
    spans = sorted((e.char_start, e.char_end) for e in extras)
    for (_, prev_e), (cur_s, _) in zip(spans, spans[1:]):
        assert prev_e <= cur_s

    # Regression: double space flanked by two F8 typos yields original='  ', replacement=' ' (truthy!)
    recs2 = [CellRecord(location="표1 행2 열3 (김철수)", text="열심히 풀엇다  틀렷다.")]
    f8_1 = SpellIssue(
        index=1, original_word="풀엇다", suggestions=["풀었다"], selected_replacement="풀었다",
        category="입력 오류", help_text="", context="열심히 풀엇다  틀렷다.",
        kind=IssueKind.TYPO, selected=True, staged_para_idx=0, char_start=4, char_end=7,
    )
    f8_2 = SpellIssue(
        index=2, original_word="틀렷다", suggestions=["틀렸다"], selected_replacement="틀렸다",
        category="입력 오류", help_text="", context="열심히 풀엇다  틀렷다.",
        kind=IssueKind.TYPO, selected=True, staged_para_idx=0, char_start=9, char_end=12,
    )
    flanked = detect_extra_obvious_spacing_issues(recs2, [f8_1, f8_2], start_index=2)
    assert len(flanked) == 1
    assert flanked[0].original_word == "  "
    assert flanked[0].selected_replacement == " "
    assert bool(flanked[0].selected_replacement) is True


def test_whitelist_student_names_and_strict_english_policy():
    matcher = WhitelistMatcher(
        student_names=["김하윤", "박쀍솔"],
        custom_words=["메이커스페이스", "에듀테크"],
        allowed_english_nouns=DEFAULT_ALLOWED_ENGLISH_NOUNS,
        allowed_units=DEFAULT_ALLOWED_UNITS,
    )
    assert matcher.match("김하윤")[0] is True
    assert matcher.match("김하윤은")[0] is True
    assert matcher.match("하윤이")[0] is True
    assert matcher.match("메이커스페이스에서")[0] is True
    assert matcher.match("2026년")[0] is True
    # Permitted generalized nouns & units
    assert matcher.match("PPT를")[0] is True
    assert matcher.match("PAPS")[0] is True
    assert matcher.match("150cm")[0] is True
    assert matcher.match("50kg을")[0] is True

    # Arbitrary/prohibited uppercase acronyms are NO LONGER blindly whitelisted!
    assert matcher.match("OECD")[0] is False
    assert matcher.match("UN")[0] is False
    assert matcher.match("TOEIC")[0] is False
    assert matcher.match("풀엇다")[0] is False


def test_nominal_ending_unicode_jongseong():
    # ㅁ (16) and ㄻ (10) and ~기. nominal endings must ALL be recognized
    for s in ("적극 참여함.", "태도가 우수함.", "핵심 원리를 앎.", "작품을 만듦.", "독서를 즐김.", "스스로 배움.", "자신감을 가짐.", "실천하기."):
        assert is_nominal_ending_sentence(s) is True, f"Failed nominal check: {s}"
    for s in ("문제를 풀었다.", "발표를 합니다.", "정말 좋아요.", "적극적으로 참여한다."):
        assert is_nominal_ending_sentence(s) is False, f"False nominal check: {s}"


def test_five_official_neis_rules_and_exceptions():
    cfg = AppSettings.defaults()
    recs = [
        # 1) 교과 세특: nominal ending violation, allowed vs disallowed English, special chars, prohibited terms, edu exception
        CellRecord(
            location="김하윤 · 교과학습발달상황 (표1)",
            column_role="교과학습발달상황",
            text=(
                "원리를 앎. 모형을 만듦. PPT와 PAPS 활동에서 150cm 및 50kg 측정함. "
                "수업 중 Presentation 발표를 했다. "
                "(소수)÷(소수)를 풀고 ○,△,□ 모양을 그려 3+5=8을 설명함. "
                "유튜브와 엔트리, HSK, UN, OECD, 백남준 아트센터, 한국민속촌, 서울대를 언급함. "
                "경북교육청과 김천교육지원청, 과학교육원 행사에 학급 임원으로서 참여하여 의사소통과 건강검사, 교수-학습을 즐김. "
                "fun한 분위기에서 산만하지 않음."
            ),
        ),
        # 2) 행동특성 및 종합의견: negative behavior triggers 누가기록 확인!
        CellRecord(
            location="김하윤 · 행동특성 및 종합의견 (표1)",
            column_role="행동특성 및 종합의견",
            text="수업 중 다소 산만한 모습을 보이고 친구와 갈등이 있어 지속적인 지도가 필요함.",
        ),
        # 3) 봉사활동 실적 (system cell): concrete venue/organization names are ALLOWED!
        CellRecord(
            location="김하윤 · 봉사활동 실적 (표1)",
            column_role="봉사활동 실적",
            text="굿네이버스 김천지부 (2시간)",
            is_system_cell=True,
        ),
    ]

    issues = run_local_rules(
        recs,
        forbidden_words=cfg.all_forbidden_words(),
        allowed_english_nouns=cfg.allowed_english_nouns,
        allowed_units=cfg.allowed_units,
        negative_behavior_words=cfg.negative_behavior_words,
    )

    by_type: dict[str, list[LocalRuleIssue]] = {}
    for it in issues:
        by_type.setdefault(it.rule_type, []).append(it)

    # Rule 1: 기재 금지어
    fw_matched = {x.matched_text for x in by_type.get("기재 금지어", [])}
    for must_catch in ("유튜브", "엔트리", "HSK", "UN", "OECD", "백남준 아트센터", "한국민속촌", "서울대"):
        assert must_catch in fw_matched, f"Missed forbidden term: {must_catch}"
    # Compound false positives & edu institutions & volunteer 실적 venue MUST NOT fire!
    for must_not in ("의사", "검사", "교수", "임원", "학원", "굿네이버스"):
        assert must_not not in fw_matched, f"False positive forbidden term: {must_not}"

    # Rule 2: 명사형 어미 (caught '발표를 했다.', did NOT flag '원리를 앎.' / '모형을 만듦.' / '즐김.')
    nom_hits = by_type.get("명사형 어미", [])
    assert len(nom_hits) == 1 and "했다." in nom_hits[0].matched_text

    # Rule 3: 영문 표기 ('Presentation', 'fun' caught; 'PPT', 'PAPS', 'cm', 'kg' allowed; 'UN'/'OECD'/'HSK' not double-flagged)
    eng_hits = {x.matched_text for x in by_type.get("영문 표기", [])}
    assert "Presentation" in eng_hits
    assert "fun" in eng_hits
    for allowed in ("PPT", "PAPS", "cm", "kg", "UN", "OECD", "HSK"):
        assert allowed not in eng_hits

    # Rule 4: 특수문자 지양 (÷, ○, △, □, +, = caught; normal punctuation like (),·.- not caught)
    sym_hits = "".join(x.matched_text for x in by_type.get("특수문자 지양", []))
    for sym in ("÷", "○", "△", "□", "+", "="):
        assert sym in sym_hits

    # Rule 5: 누가기록 확인 (ONLY fired on 행동특성 및 종합의견, NOT on 교과 세특!)
    beh_hits = by_type.get("누가기록 확인", [])
    assert len(beh_hits) >= 2
    assert all("행동특성" in x.location for x in beh_hits)


def test_hwpx_parser_rowspan_and_narrative_column_priority(tmp_path: Path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"
        xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">
  <hp:p id="1"><hp:run><hp:t>앞부분<hp:tab/>뒷부분</hp:t></hp:run></hp:p>
  <hp:p id="2"><hp:run><hp:tbl rowCnt="3" colCnt="4">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>봉사활동 특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>평가결과</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>결과</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:cellSpan colSpan="1" rowSpan="2"/><hp:subList><hp:p><hp:run><hp:t>김하윤</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>봉사에 적극 참며함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>문제를 열심히 풀엇다.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>0</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>맟춤법이 틀린 첫 단어임.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>탐구력이 우수함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>1</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
</hs:sec>"""
    hwpx = tmp_path / "rowspan_cols.hwpx"
    with zipfile.ZipFile(hwpx, "w") as zf:
        zf.writestr("Contents/section0.xml", xml.encode("utf-8"))

    recs, students = parse_hwpx_structure(hwpx)
    assert students == ["김하윤"]
    # Body tab preserved as space
    assert any(r.text == "앞부분 뒷부분" for r in recs)

    # Volunteer columns ('봉사활동 특기사항') are now excluded by default per NEIS & user guidelines;
    # narrative column '평가결과' is NOT system; exact attendance '결과' IS system!
    vol_note = [r for r in recs if "봉사에 적극" in r.text][0]
    eval_res = [r for r in recs if "문제를 열심히" in r.text][0]
    att_res = [r for r in recs if r.column_role == "결과" and r.text == "0"][0]
    assert vol_note.is_system_cell is True
    assert eval_res.is_system_cell is False
    assert att_res.is_system_cell is True

    # rowSpan=2 propagated student_name to row 2 & kept is_page_continuation=False!
    row2_rec = [r for r in recs if "맟춤법이" in r.text][0]
    assert row2_rec.student_name == "김하윤"
    assert row2_rec.is_page_continuation is False
    assert classify_spell_issue("맟춤법이", ["맞춤법이"], "입력 오류", "", para_text=row2_rec.text, matched_record=row2_rec) == IssueKind.TYPO


def test_settings_persistence_and_first_run_flag(tmp_path: Path):
    s0 = load_app_settings(config_dir=tmp_path)
    assert s0.setup_completed is True  # Ready to run immediately without dictionary setup wizard!
    assert s0.use_custom_dictionaries is False  # Dictionary-free default!
    assert s0.exclude_volunteer_all is True
    assert s0.exclude_club_names is True
    assert s0.check_officer_records is True

    s0.school_level = "elementary"
    s0.officer_separator_pref = "-"
    s0.allowed_english_nouns.append("STEAM")
    save_app_settings(s0, config_dir=tmp_path)

    s1 = load_app_settings(config_dir=tmp_path)
    assert s1.school_level == "elementary"
    assert s1.officer_separator_pref == "-"
    assert "STEAM" in s1.allowed_english_nouns


def test_offline_xlsx_report_control_char_and_formula_safety(tmp_path: Path):
    src = tmp_path / "orig.hwpx"
    out = tmp_path / "orig_수정표시.hwpx"
    src.write_bytes(b"dummy")
    out.write_bytes(b"dummy2")

    assert sanitize_excel_value("test\x0bctrl") == "testctrl"
    assert sanitize_excel_value("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert sanitize_excel_value("-") == "-"

    res = CheckResult(
        source_path=src,
        output_hwpx_path=out,
        source_sha256_before="abc",
        source_sha256_after="abc",
        hwp_version="10, 0, 0, 14939",
        mark_mode=MarkMode.HYBRID,
        auto_student_names=["김쀍윤", "박서준"],
        spell_issues=[
            SpellIssue(
                index=1,
                original_word="풀엇다",
                suggestions=["풀었다"],
                selected_replacement="풀었다",
                category="어미 오류",
                help_text="어미\x0b오류\x0c도움말",
                context="=3+5 문제를 풀엇다.",
                action=IssueAction.TRACK_CHANGED,
                kind=IssueKind.TYPO,
                student_hint="김쀍윤 · 교과학습발달상황 (표1)",
            ),
            SpellIssue(
                index=2,
                original_word="  ",
                suggestions=[" "],
                selected_replacement=" ",
                category="연속 공백(2칸)",
                help_text="단일 띄어쓰기",
                context="풀엇다  틀렷다",
                action=IssueAction.TRACK_CHANGED,
                kind=IssueKind.OBVIOUS_SPACING,
                student_hint="김쀍윤 · 교과학습발달상황 (표1)",
            ),
        ],
        local_rule_issues=[
            LocalRuleIssue(
                rule_type="누가기록 확인",
                location="박서준 · 행동특성 및 종합의견 (표1)",
                matched_text="산만",
                context="수업 중 다소 산만함.",
                recommendation="누가기록 확인",
            )
        ],
        elapsed_sec=2.1,
    )

    xlsx_p = generate_xlsx_report(res, tmp_path / "report.xlsx")
    assert xlsx_p.exists() and xlsx_p.stat().st_size > 2000
    wb = load_workbook(xlsx_p)
    assert wb.sheetnames == ["요약", "맞춤법 오탈자", "생기부 기재요령 점검"]
    ws_sp = wb["맞춤법 오탈자"]
    assert ws_sp.cell(3, 5).value == "공백 1칸"


def test_gui_streamlined_and_setup_wizard_headless(tmp_path: Path):
    """Verify streamlined 3-stage MainWindow, live mode_combo sync, space-only count, and SetupRulesDialog."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    from saenggibu_checker.gui import MainWindow, SetupRulesDialog

    f1 = tmp_path / "1반_종합일람표.hwpx"
    f2 = tmp_path / "2반_종합일람표.hwpx"
    f1.write_bytes(b"a")
    f2.write_bytes(b"b")

    app = QApplication.instance() or QApplication([])
    win = MainWindow(initial_files=[f1, f2], skip_initial_setup=True)
    assert win.tabs.count() == 3
    assert win.spacing_combo.count() == 2
    assert win.mode_combo.count() == 2  # Streamlined: HYBRID & HIGHLIGHT_MEMO only!
    assert not hasattr(win, "log_box")  # Developer console removed!
    assert not hasattr(win, "chk_html")  # HTML report removed!
    assert win.file_list.count() == 2
    assert "2개" in win.btn_scan.text()

    # Verify space-only replacement (' ') counts as 수정표시 (not 형광펜+메모!) and mode_combo updates live!
    s1 = ScanResult(
        source_path=f1,
        working_hwpx_path=tmp_path / "w1.hwpx",
        source_sha256="h1",
        hwp_version="10.0",
        spacing_policy=SpacingPolicy.SCHOOL_RELAXED,
        spell_issues=[
            SpellIssue(
                index=1, original_word="  ", suggestions=[" "], selected_replacement=" ",
                category="연속 공백(2칸)", help_text="", context="풀엇다  틀렷다",
                kind=IssueKind.OBVIOUS_SPACING, selected=True,
            ),
        ],
    )
    win._on_all_scanned([s1], [])
    assert "수정표시 1건" in win.review_count_lbl.text()
    assert "공백 1칸" in win.review_table.item(0, 5).text()

    win.mode_combo.setCurrentIndex(1)  # Switch to HIGHLIGHT_MEMO
    app.processEvents()
    assert "형광펜+메모 1건" in win.review_count_lbl.text()

    # Verify streamlined 2-tab SetupRulesDialog opens cleanly and collects user edits
    dlg = SetupRulesDialog(AppSettings.defaults(), first_run=False)
    assert dlg.tabs.count() == 2
    assert win.rule_tabs.count() == 2  # Subtab A (기재요령) + Subtab B (임원기록 기간 대조표)
    collected = dlg._collect_settings()
    assert collected.setup_completed is True
    assert collected.use_custom_dictionaries is False
    assert collected.check_officer_records is True
    dlg.close()

    win.close()
    app.processEvents()


def test_hancom_version_parser_and_legacy_track_change_safety():
    from saenggibu_checker.hwp_engine import HancomSpellEngine
    from saenggibu_checker.security import parse_hancom_version_info

    assert parse_hancom_version_info("8, 0, 0, 123") == (8, "한컴오피스 2010")
    assert parse_hancom_version_info("9.0.0.100") == (9, "한컴오피스 2014")
    assert parse_hancom_version_info("9.6.1.500") == (9, "한컴오피스 NEO")
    assert parse_hancom_version_info("10, 0, 0, 14939") == (10, "한컴오피스 2018")
    assert parse_hancom_version_info("11.0.0.4500") == (11, "한컴오피스 2020")
    assert parse_hancom_version_info("12.0.0.3200") == (12, "한컴오피스 2022")
    assert parse_hancom_version_info("13.0.0.564") == (13, "한컴오피스 2024")

    # Simulate legacy Hancom 2014 / NEO / unpatched 2018 where IsTrackChange attribute DOES NOT EXIST!
    class _FakeLegacyHAction:
        def __init__(self):
            self.calls = []
        def Run(self, name):
            self.calls.append(name)
            return True

    class _FakeLegacyHwp:
        Version = "9, 6, 1, 500"
        def __init__(self):
            self.HAction = _FakeLegacyHAction()

    eng = HancomSpellEngine(stealth=True)
    eng._hwp = _FakeLegacyHwp()
    eng.hwp_version = eng._hwp.Version
    eng._probe_capabilities("HWPFrame.HwpObject", spawned_fresh_pid=False)
    assert eng.capabilities.major_version == 9
    assert eng.capabilities.product_name == "한컴오피스 NEO"
    assert eng.capabilities.supports_is_track_change is False
    assert eng.capabilities.supports_track_change_action is True
    assert eng.capabilities.supports_multi_instance is False

    # Must NEVER raise AttributeError on IsTrackChange!
    assert eng._set_track_change(False) is False
    assert eng._set_track_change(True) is True
    assert eng._hwp.HAction.calls == ["MenuExTrackChange"]
    assert eng._set_track_change(False) is False
    assert eng._hwp.HAction.calls == ["MenuExTrackChange", "MenuExTrackChange"]


def test_neis_multipage_table_stitching_and_five_rules_across_splits(tmp_path: Path):
    from saenggibu_checker.hwpx_writer import apply_issues_to_hwpx_xml, plan_issue_apply_ops
    from saenggibu_checker.models import CheckOptions
    from saenggibu_checker.table_stitcher import (
        resolve_issue_on_stitched_paragraph,
        stitch_table_records,
    )

    # Realistic 3-table (2-page + 1x1 meta box) NEIS 일람표 with:
    # - Student '김하윤': split mid-word ('어울'│'려하는'), split typo ('풀'│'엇다'),
    #   split forbidden word ('유튜'│'브'), split nominal ending ('발표했'│'다.'),
    #   word-boundary wrap ('문제를'│'열심히'), AND simultaneous 2nd column split ('산'│'만하여')!
    # - Student '박서준': two different subjects ('국어' vs '수학') -> MUST NOT merge!
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"
        xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">
  <hp:p id="1"><hp:run><hp:tbl rowCnt="2" colCnt="4">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>과목</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>세부능력 및 특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>행동특성 및 종합의견</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>김하윤</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>수학</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>친구들과 잘 어울</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>수업 중 다소 산</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
  <hp:p id="2"><hp:run><hp:tbl rowCnt="1" colCnt="1">
    <hp:tr><hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>1학년  1반</hp:t></hp:run></hp:p></hp:subList></hp:tc></hp:tr>
  </hp:tbl></hp:run></hp:p>
  <hp:p id="3"><hp:run><hp:tbl rowCnt="4" colCnt="4">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>과목</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>세부능력 및 특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>행동특성 및 종합의견</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>려하는 태도로 유튜</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>만하여 지도가 필요함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="2"/><hp:cellSpan colSpan="1" rowSpan="2"/><hp:subList><hp:p><hp:run><hp:t>박서준</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>국어</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>독서 토론을 진행함</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>성실함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="3"/><hp:subList><hp:p><hp:run><hp:t>수학</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="3"/><hp:subList><hp:p><hp:run><hp:t>문제를 열심히 풀</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="3"/><hp:subList><hp:p><hp:run><hp:t>배려심이 깊음.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
  <hp:p id="4"><hp:run><hp:tbl rowCnt="2" colCnt="4">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>과목</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>세부능력 및 특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>행동특성 및 종합의견</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>박서준</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>수학</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>엇다. 의견을 발표했</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
  <hp:p id="5"><hp:run><hp:tbl rowCnt="2" colCnt="4">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>과목</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>세부능력 및 특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>행동특성 및 종합의견</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>다. 브로 발표함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
</hs:sec>"""

    header_xml = """<?xml version="1.0" encoding="UTF-8"?>
<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" version="1.5" secCnt="1">
  <hh:refList/>
</hh:head>"""

    hwpx = tmp_path / "split_neis.hwpx"
    with zipfile.ZipFile(hwpx, "w") as zf:
        zf.writestr("mimetype", b"application/hwp+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("Contents/header.xml", header_xml.encode("utf-8"))
        zf.writestr("Contents/section0.xml", xml.encode("utf-8"))

    recs, students = parse_hwpx_structure(hwpx)
    assert students == ["김하윤", "박서준"]

    stitched = stitch_table_records(recs, enabled=True)
    # 1) 김하윤 세특 (표1→표3) + 김하윤 행특 (표1→표3) + 박서준 수학 3-page chain (표3→표4→표5)
    assert stitched.stitched_cell_count == 4

    vtexts = [sp.virtual_text for sp in stitched.staged_paragraphs]
    assert "친구들과 잘 어울려하는 태도로 유튜" in vtexts
    assert "수업 중 다소 산만하여 지도가 필요함." in vtexts
    assert "문제를 열심히 풀엇다. 의견을 발표했다. 브로 발표함." in vtexts
    # 국어 and 수학 of 박서준 MUST remain separate!
    assert "독서 토론을 진행함" in vtexts

    # 2) Run 5 official NEIS local rules on stitched logical records
    cfg = AppSettings.defaults()
    rule_hits = run_local_rules(
        stitched.logical_records,
        forbidden_words=cfg.all_forbidden_words(),
        allowed_english_nouns=cfg.allowed_english_nouns,
        allowed_units=cfg.allowed_units,
        negative_behavior_words=cfg.negative_behavior_words,
    )
    # '산'│'만하여' caught as 누가기록 확인 under 김하윤 (NOT '이전 학생 이어짐'!)
    beh = [r for r in rule_hits if r.rule_type == "누가기록 확인"]
    assert any("김하윤" in r.location and "산만" in r.matched_text for r in beh)
    # '발표했'│'다.' caught as 명사형 어미 under 박서준 (3-page chain!)
    nom = [r for r in rule_hits if r.rule_type == "명사형 어미"]
    assert any("박서준" in r.location and "발표했다." in r.matched_text for r in nom)

    # 3) Boundary typo resolution: '풀'│'엇다' -> '풀었다'
    park_sp = [sp for sp in stitched.staged_paragraphs if "풀엇다" in sp.virtual_text][0]
    p_start = park_sp.virtual_text.index("풀엇다")
    raw_hit = SpellIssue(
        index=1, original_word="풀엇다", suggestions=["풀었다"], selected_replacement="풀었다",
        category="어미 오류", help_text="", context="열심히 풀엇다.",
        kind=IssueKind.TYPO, selected=True, char_start=p_start, char_end=p_start + 3,
    )
    resolved = resolve_issue_on_stitched_paragraph(raw_hit, park_sp)
    assert resolved is not None
    assert resolved.is_stitched_boundary is True
    assert resolved.display_original == "풀│엇다"
    assert len(resolved.segment_targets) == 2

    # Smart single-side Track Change: prefix '풀' is unchanged -> mutates ONLY '엇다'->'었다' on Page 2!
    ops = plan_issue_apply_ops(resolved, MarkMode.HYBRID)
    assert len(ops) == 1
    assert ops[0].use_track is True
    assert ops[0].original_fragment == "엇다"
    assert ops[0].replacement_fragment == "었다"

    # Both-sides mutated boundary typo ('풀│엇다' -> '해결했다') -> paired Highlight+Memo on BOTH halves!
    resolved.selected_replacement = "해결했다"
    ops_both = plan_issue_apply_ops(resolved, MarkMode.HYBRID)
    assert len(ops_both) == 2
    assert all(not op.use_track and op.memo_text for op in ops_both)

    # Restore single-side fix and apply directly with pure OWPML XML Writer!
    resolved.selected_replacement = "풀었다"
    out_hwpx = tmp_path / "split_neis_out.hwpx"
    out_hwpx.write_bytes(hwpx.read_bytes())
    warns = apply_issues_to_hwpx_xml(out_hwpx, [resolved], CheckOptions(mark_mode=MarkMode.HYBRID))
    assert warns == []
    assert resolved.action == IssueAction.TRACK_CHANGED

    # Verify XML contains native Track Changes on '엇다'->'었다' without corrupting '풀'
    from lxml import etree
    with zipfile.ZipFile(out_hwpx, "r") as zf:
        sec_out = etree.fromstring(zf.read("Contents/section0.xml"))
        hdr_out = etree.fromstring(zf.read("Contents/header.xml"))
    dels = [el.tail for el in sec_out.iter() if etree.QName(el).localname == "deleteBegin"]
    inss = [el.tail for el in sec_out.iter() if etree.QName(el).localname == "insertBegin"]
    tcs = [el for el in hdr_out.iter() if etree.QName(el).localname == "trackChange"]
    assert dels == ["엇다"]
    assert inss == ["었다"]
    assert len(tcs) == 2


def test_synthetic_word_boundary_wrap_suppression_and_nocom_word_extraction():
    from saenggibu_checker.models import ParagraphSegment, StitchedParagraph
    from saenggibu_checker.nocom_engine import extract_flagged_word_from_context
    from saenggibu_checker.table_stitcher import resolve_issue_on_stitched_paragraph

    r1 = CellRecord(location="김하윤 · 세특 (표1)", text="수학 문제를", table_index=1, row_index=2, col_index=2)
    r2 = CellRecord(location="이전 학생 이어짐 · 세특 (표2)", text="열심히 풀엇다.", table_index=2, row_index=2, col_index=2)
    sp = StitchedParagraph(
        virtual_text="수학 문제를열심히 풀엇다.",
        segments=[
            ParagraphSegment(r1, "Contents/section0.xml", 1, "수학 문제를", 0, 0, 6, 0),
            ParagraphSegment(r2, "Contents/section0.xml", 2, "열심히 풀엇다.", 0, 6, 14, 0),
        ],
        join_boundaries=[(6, "")],
        primary_record=r1,
        location_label="김하윤 · 세특 (표1→표2 연결)",
        is_stitched=True,
    )

    # Pure space insertion right at synthetic boundary 6 ('문제를열심히' -> '문제를 열심히') -> SUPPRESSED!
    fake_wrap = SpellIssue(
        index=1, original_word="문제를열심히", suggestions=["문제를 열심히"], selected_replacement="문제를 열심히",
        category="띄어쓰기", help_text="", context="수학 문제를열심히",
        kind=IssueKind.STRICT_SPACING, selected=False, char_start=3, char_end=9,
    )
    assert resolve_issue_on_stitched_paragraph(fake_wrap, sp) is None

    # No-COM Jamo-level flagged word extraction from Hancom dialog context snippets
    assert extract_flagged_word_from_context("열심히 풀엇다.", ["풀었다"]) == "풀엇다"
    assert extract_flagged_word_from_context("토론에서 맟춤법이 틀렷습니다.", ["맞춤법이"]) == "맟춤법이"
    assert extract_flagged_word_from_context("적극적으로 귺롷게 발표함.", []) == "귺롷게"
    assert extract_flagged_word_from_context("학생은 수학문제를 풀었다.", ["수학 문제를"]) == "수학문제를"


# ======================================================================
# NEW: Dictionary-Free Review Engine, Officer Verifier, NEIS Exclusions & Local Grammar Guard Tests
# ======================================================================
def test_empty_dictionary_structural_and_contextual_rules():
    """Verify full NEIS review accuracy with COMPLETELY EMPTY user dictionaries (`forbidden=[]`, `neg=[]`, `wl=[]`)."""
    from saenggibu_checker.review_rules import run_comprehensive_review_rules

    long_over_bytes = "적극적으로 탐구 활동에 참여하여 원리를 이해함. " * 35  # > 1500 UTF-8 bytes
    recs = [
        # 1) 교과 세특 (김하윤): patterns, co-occurrence, quotes, English exceptions, cross-student name, brackets, duplicates
        CellRecord(
            location="김하윤 · 교과학습발달상황 (표1)",
            student_name="김하윤",
            column_role="교과학습발달상황",
            sub_key="과학",
            text=(
                "한양대학교와 성균관대 캠프에 참여하고 삼성연구소 및 (주)미래로봇을 방문함. "
                "전국 수학 올림피아드에서 1등 수상을 하고 한국사 1급 취득 및 토익을 준비함. "
                "유튜브와 줌으로 수업하고 https://example.com 사이트를 참고함. "
                "친구를 도와 줌. 원리를 보여 줌. "
                "부모님께 감사하는 마음을 가지며 장래희망이 의사임. "
                "아버지가 공무원으로 근무하여 사회 문제에 관심이 많음. "
                "\"나는 할 수 있다.\"라고 말하며 발표함. "
                "CO2와 H2O 실험에서 pH를 측정하고 삼각형 ABC와 x축, 비타민 C, A형을 분석하며 《Wonder》를 읽음. "
                "영어 단어 Presentation을 외우고 박서준 학생의 자료를 정리함. "
                "적극적으로 적극적으로 발표하며 (괄호가 열려 있음. 2월 30일에 실험함."
            ),
        ),
        # 2) 영어 과목 세특: English restriction MUST NOT fire!
        CellRecord(
            location="김하윤 · 교과학습발달상황 (표1)",
            student_name="김하윤",
            column_role="교과학습발달상황",
            sub_key="영어",
            text="Presentation과 Debate 활동에 적극 참여하며 English essay를 작성함.",
        ),
        # 3) 행동특성: positive resolution MUST NOT false-positive, genuine negative MUST fire!
        CellRecord(
            location="김하윤 · 행동특성 및 종합의견 (표1)",
            student_name="김하윤",
            column_role="행동특성 및 종합의견",
            text=(
                "수업 중 산만하지 않고 집중하며 친구와의 갈등을 원만하게 해결함. "
                "불안을 극복하고 어려움을 겪는 친구를 도왔음."
            ),
        ),
        CellRecord(
            location="박서준 · 행동특성 및 종합의견 (표1)",
            student_name="박서준",
            column_role="행동특성 및 종합의견",
            text="감정 조절에 어려움을 보이며 수업 집중에 미흡하여 지속적인 지도가 필요함.",
        ),
        # 4) 바이트 초과 + 마침표 누락 + 1인칭 시점 혼입
        CellRecord(
            location="박서준 · 자율·자치활동 (표1)",
            student_name="박서준",
            column_role="자율·자치활동",
            text=long_over_bytes + "저는 학급 행사에 적극 참여함",
        ),
    ]

    issues, _ = run_comprehensive_review_rules(
        recs,
        auto_student_names=["김하윤", "박서준"],
        forbidden_words=[],         # EMPTY user forbidden dictionary!
        negative_behavior_words=[], # EMPTY user negative behavior dictionary!
    )

    by_type: dict[str, list[LocalRuleIssue]] = {}
    for it in issues:
        by_type.setdefault(it.rule_type, []).append(it)

    # 1) Forbidden structural patterns (with EMPTY user dictionary!)
    fw_hits = [x.matched_text for x in by_type.get("기재 금지어", [])]
    fw_joined = " | ".join(fw_hits)
    for expected in ("한양대학교", "성균관대", "삼성연구소", "(주)미래로봇", "올림피아드", "1등 수상", "한국사 1급 취득", "토익", "유튜브", "줌", "https://example.com"):
        assert expected in fw_joined, f"Expected forbidden pattern {expected!r} in {fw_hits}"
    # Family + Occupation Co-occurrence caught '아버지...공무원', NEVER false-positived on '부모님께 감사' or '장래희망이 의사'!
    assert any("아버지" in h and "공무원" in h for h in fw_hits), f"Missed family+occ co-occurrence: {fw_hits}"
    assert not any("부모님" in h for h in fw_hits), f"False positive on '부모님께 감사': {fw_hits}"
    assert not any(h == "의사" for h in fw_hits), f"False positive on student's own career '의사': {fw_hits}"
    # Korean verb '도와 줌.' / '보여 줌.' MUST NOT trigger Zoom!
    zoom_hits = [x for x in by_type.get("기재 금지어", []) if x.matched_text == "줌"]
    assert len(zoom_hits) == 1 and "줌으로" in zoom_hits[0].context

    # 2) Cross-student name contamination caught '박서준' inside 김하윤's record!
    cross_hits = by_type.get("타 학생 이름 혼입", [])
    assert len(cross_hits) == 1 and cross_hits[0].matched_text == "박서준"

    # 3) Quote-aware nominal endings: '"나는 할 수 있다."라고 말하며 발표함.' did NOT fire; missing period fired!
    nom_hits = by_type.get("명사형 어미", [])
    assert not any("할 수 있다" in x.context for x in nom_hits)
    assert any("마침표" in x.recommendation for x in nom_hits)

    # 4) English exceptions: 과학 기호/도서명/영어 과목 skipped; Presentation in 과학 caught!
    eng_hits = {x.matched_text for x in by_type.get("영문 표기", [])}
    assert "Presentation" in eng_hits
    for exempt in ("CO2", "H2O", "pH", "ABC", "x", "C", "A", "Wonder", "Debate", "English", "essay"):
        assert exempt not in eng_hits, f"Unexpected English false positive: {exempt}"

    # 5) Negative behavior polarity: 김하윤 positive-resolution cell -> 0 hits; 박서준 negative cell -> caught!
    neg_hits = by_type.get("누가기록 확인", [])
    assert not any("김하윤" in x.location for x in neg_hits), f"Positive-resolution false positive: {neg_hits}"
    assert any("박서준" in x.location for x in neg_hits)

    # 6) Bracket mismatch, byte limit overflow, adjacent duplicate word, 1st-person leak, impossible date
    assert any("소괄호" in x.recommendation for x in by_type.get("괄호·따옴표 짝", []))
    assert any("1500바이트" in x.recommendation for x in by_type.get("바이트 초과", []))
    assert any("적극적으로 적극적으로" in x.matched_text for x in by_type.get("중복 표현", []))
    assert any(x.matched_text == "저는" for x in by_type.get("시점·날짜 확인", []))
    assert any("2월 30일" in x.matched_text for x in by_type.get("시점·날짜 확인", []))


def test_officer_record_protection_and_six_period_checks():
    """Verify officer titles/periods are excluded from F8 typos while all 6 NEIS officer checks + class cross-check work."""
    from saenggibu_checker.officer_checker import (
        analyze_officer_records,
        is_officer_protected_token,
    )

    # 1) F8 spellcheck protection on officer titles & period blocks
    valid_line = "1학기 학급회장(2025.03.01.-2025.08.18.)으로서 학급 회의를 성실히 진행함."
    assert is_officer_protected_token("학급회장(2025.03.01.-2025.08.18.)", valid_line)[0] is True
    assert is_officer_protected_token("2025.03.01.-", valid_line)[0] is True
    assert is_officer_protected_token("학급회장", valid_line)[0] is True
    # Narrative text OUTSIDE the officer span is NOT protected!
    assert is_officer_protected_token("성실히", valid_line)[0] is False

    # 2) Six official officer checks + class-wide cross-consistency
    recs = [
        # Student 1 (valid 1학기)
        CellRecord(
            location="김하윤 · 자율·자치활동 (표1)",
            student_name="김하윤",
            column_role="자율·자치활동",
            text="1학기 학급회장(2025.03.01.-2025.08.18.)으로서 학급 회의를 주관하고 의견을 수렴함.",
        ),
        # Student 2 (valid 1학기 — establishes majority 03.01.-08.18. & '-')
        CellRecord(
            location="이도현 · 자율·자치활동 (표1)",
            student_name="이도현",
            column_role="자율·자치활동",
            text="1학기 학급 부회장(2025.03.01.-2025.08.18.)으로 활동하며 학급 환경 정리를 이끎.",
        ),
        # Student 3 (class-wide date mismatch + mixed separator '~'!)
        CellRecord(
            location="박서준 · 자율·자치활동 (표1)",
            student_name="박서준",
            column_role="자율·자치활동",
            text="1학기 학급 총무(2025.03.01.~2025.08.15.)로서 학급 행사를 지원함.",
        ),
        # Student 4 (missing scope + bad date padding/dot + invalid Feb 29 in 2025!)
        CellRecord(
            location="최유진 · 자율·자치활동 (표1)",
            student_name="최유진",
            column_role="자율·자치활동",
            text="1학기 회장(2025.2.29-2025.8.18)으로 회의를 진행함.",
        ),
        # Student 5 (missing period completely + non-officer mention '회장 선거' must NOT false-positive!)
        CellRecord(
            location="정민호 · 자율·자치활동 (표1)",
            student_name="정민호",
            column_role="자율·자치활동",
            text="2학기 학급 부회장으로 선출되어 학급 규칙을 정리함. 학급 회장 선거에 참여하여 투표함.",
        ),
        # Student 6 (semester mismatch: '1학기' with full-year end 2026.02.28.)
        CellRecord(
            location="한지우 · 자율·자치활동 (표1)",
            student_name="한지우",
            column_role="자율·자치활동",
            text="1학기 전교 학생자치회 회장(2025.03.01.-2026.02.28.)으로서 전교 행사를 기획함.",
        ),
    ]

    officer_recs, off_issues = analyze_officer_records(recs, preferred_sep="auto")
    # Exactly 6 officer entries extracted ('학급 회장 선거에 참여' was properly ignored!)
    assert len(officer_recs) == 6
    by_student = {o.student_name: o for o in officer_recs}
    assert by_student["김하윤"].status == "정상"
    assert by_student["이도현"].status == "정상"

    # 박서준: class-wide date mismatch (08.15 vs 08.18) + mixed separator ('~' vs '-')
    assert by_student["박서준"].status == "확인 필요"
    park_notes = " ".join(by_student["박서준"].notes)
    assert "다릅니다" in park_notes and "혼용" in park_notes

    # 최유진: missing scope + invalid Feb 29 + format errors
    choi_notes = " ".join(by_student["최유진"].notes)
    assert "소속 구분" in choi_notes
    assert "존재하지 않는 날짜" in choi_notes
    assert "0패딩" in choi_notes

    # 정민호: period missing
    assert "재임 기간 괄호 표기가 누락" in " ".join(by_student["정민호"].notes)

    # 한지우: 1학기 vs 2026.02.28 semester mismatch
    assert "1학기" in " ".join(by_student["한지우"].notes) and "겹칩니다" in " ".join(by_student["한지우"].notes)

    assert len(off_issues) == 4  # Only the 4 problematic students emit LocalRuleIssue!


def test_neis_club_sportsclub_volunteer_exclusions_and_offset_preservation(tmp_path: Path):
    """Verify volunteer tables/cols & club/sports-club names are skipped while teacher narrative keeps exact offsets!"""
    from saenggibu_checker.neis_filter import strip_neis_line_with_offset
    from saenggibu_checker.table_stitcher import stitch_table_records

    # 1) Inline prefix stripping preserves exact orig_offset & extracts club name!
    raw1 = "(보드게임부) 친구들과 전략을 풀엇다."
    clean1, off1, clubs1 = strip_neis_line_with_offset(raw1)
    assert clean1 == "친구들과 전략을 풀엇다."
    assert raw1[off1:off1 + len(clean1)] == clean1
    assert clubs1 == ["보드게임부"]

    raw2 = "(K-POP댄스부)(17시간) 음악에 맞춰 표현함."
    clean2, off2, clubs2 = strip_neis_line_with_offset(raw2)
    assert clean2 == "음악에 맞춰 표현함."
    assert raw2[off2:off2 + len(clean2)] == clean2
    assert clubs2 == ["K-POP댄스부"]

    # Regression: leading '(자율활동) ' area tag MUST keep the narrative after it (NOT delete whole line!)
    raw3 = "(자율활동) 학급 회의에 적극 참여함."
    clean3, off3, _ = strip_neis_line_with_offset(raw3)
    assert clean3 == "학급 회의에 적극 참여함."
    assert raw3[off3:off3 + len(clean3)] == clean3

    # Standalone club / sports-club / volunteer lines are completely skipped
    assert strip_neis_line_with_offset("(건강걷기부(1-1) : 방과후학교스포츠클럽)")[0] == ""
    assert strip_neis_line_with_offset("학교스포츠클럽(배드민턴, 17시간)")[0] == ""
    assert strip_neis_line_with_offset("(봉사활동) 교내 환경정화 (2시간)")[0] == ""

    # 2) Full HWPX table with volunteer column, club-name column & club narrative column
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"
        xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">
  <hp:p id="1"><hp:run><hp:tbl rowCnt="2" colCnt="4">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>동아리명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>동아리활동</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>봉사활동실적</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>김하윤</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>AI·SW탐구반</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>(AI·SW탐구반) 알고리즘 문제를 풀엇다.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>굿네이버스 환경캠페인 (2시간)</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
</hs:sec>"""
    hwpx = tmp_path / "neis_clubs_vol.hwpx"
    with zipfile.ZipFile(hwpx, "w") as zf:
        zf.writestr("Contents/section0.xml", xml.encode("utf-8"))

    recs, _ = parse_hwpx_structure(hwpx)
    club_col_rec = [r for r in recs if r.column_role == "동아리명"][0]
    vol_rec = [r for r in recs if r.column_role == "봉사활동실적"][0]
    narr_rec = [r for r in recs if r.column_role == "동아리활동"][0]
    assert club_col_rec.is_system_cell is True
    assert vol_rec.is_system_cell is True
    assert narr_rec.is_system_cell is False
    assert "AI·SW탐구반" in narr_rec.club_names

    stitched = stitch_table_records(recs)
    assert len(stitched.staged_paragraphs) == 1
    sp = stitched.staged_paragraphs[0]
    assert sp.virtual_text == "알고리즘 문제를 풀엇다."
    assert sp.segments[0].orig_offset == len("(AI·SW탐구반) ")


def test_whitelist_multiword_bugfix_and_repeated_term_consensus():
    """Verify multi-word phrase typo next to student name is NOT swallowed, 2-char common noun is guarded,
    and 3+ identical unknown words are grouped automatically without a user dictionary."""
    from saenggibu_checker.spacing_filter import mark_document_repeated_terms

    matcher = WhitelistMatcher(student_names=["김하윤", "이진로"], custom_words=[])
    # BUG FIX: '김하윤 풀엇다' -> '김하윤 풀었다' MUST NOT be hidden!
    assert matcher.match("김하윤 풀엇다", suggestions=["김하윤 풀었다"])[0] is False
    # Exact student name alone or with '학생' IS still excluded
    assert matcher.match("김하윤 학생", suggestions=["김하윤 학생"])[0] is False or matcher.match("김하윤 학생")[0] is True
    assert matcher.match("김하윤")[0] is True
    # Guard: student '이진로' MUST NOT exclude common 2-char noun '진로'!
    assert matcher.match("진로", suggestions=["진로"])[0] is False
    assert matcher.match("이진로")[0] is True
    # Dynamic club name protection (zero user dictionary!)
    assert matcher.match("뉴스포츠클럽에서", dynamic_club_names=["뉴스포츠클럽"])[0] is True

    # Document-level Consensus: 3 identical no-suggestion unknown words -> REPEATED_TERM (unchecked!)
    rep_issues = [
        SpellIssue(
            index=i + 1, original_word="그린스마트스쿨", suggestions=[], selected_replacement="",
            category="맞춤법", help_text="", context="그린스마트스쿨 활동",
            kind=IssueKind.NO_SUGGESTION, selected=True,
        )
        for i in range(3)
    ]
    mark_document_repeated_terms(rep_issues, SpacingPolicy.SCHOOL_RELAXED, min_count=3)
    assert all(x.kind == IssueKind.REPEATED_TERM and x.selected is False for x in rep_issues)


def test_offline_korean_grammar_josa_and_anti_user_dict_typos():
    """Verify 100% offline josa harmony & anti-user-dict typo detection independent of Hancom F8."""
    from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues

    recs = [
        CellRecord(
            location="김하윤 · 교과학습발달상황 (표1)",
            student_name="김하윤",
            column_role="교과학습발달상황",
            text=(
                "보고서을 작성하고 연필으로 책를 정리하며 발표은 잘함. 교과서과 공책을 챙김.\n"
                "문제를 열심히 풀엇다. 역활을 맡아 되서 기쁨. 몇일 동안 맟춤법이 틀렷습니다.\n"
                "가을에 진로에 관심이 많으며 서로 스스로 마음을 열고 학생이 높은 목표를 향해 빼앗다 잇다.\n"
                "숨은\u00A0공백과 제로폭\u200B문자 및 중복.. 부호와 전각！"
            ),
        )
    ]

    hits = detect_local_korean_grammar_issues(recs, existing_issues=[], start_index=0)
    by_orig = {h.original_word: h.selected_replacement for h in hits}

    # Batchim josa harmony errors caught cleanly!
    assert by_orig.get("보고서을") == "보고서를"
    assert by_orig.get("연필으로") == "연필로"
    assert by_orig.get("책를") == "책을"
    assert by_orig.get("발표은") == "발표는"
    assert by_orig.get("교과서과") == "교과서와"

    # Anti-Hancom-user-dict typos caught independently!
    assert by_orig.get("풀엇다") == "풀었다"
    assert by_orig.get("역활을") == "역할을"
    assert by_orig.get("되서") == "돼서"
    assert by_orig.get("몇일") == "며칠"
    assert by_orig.get("맟춤법이") == "맞춤법이"
    assert by_orig.get("틀렷습니다") == "틀렸습니다"

    # Valid words MUST NOT false-positive!
    for valid in ("가을에", "진로에", "서로", "스스로", "마음을", "학생이", "높은", "빼앗다", "잇다"):
        assert valid not in by_orig, f"False positive on valid Korean word: {valid}"

    # Invisible chars, full-width & duplicate punctuation caught!
    assert any("\u00A0" in k for k in by_orig)
    assert any("\u200B" in k for k in by_orig)
    assert any(".." in k for k in by_orig)
    assert "！" in by_orig


def test_hwpx_rule_highlight_memo_and_officer_excel_sheet(tmp_path: Path):
    """Verify selected LocalRuleIssues are written as color-coded Highlight+Memo in HWPX without altering text,
    and OfficerRecord audit sheet is exported to Excel."""
    from lxml import etree
    from saenggibu_checker.hwpx_writer import apply_rule_issues_to_hwpx_xml, build_staging_hwpx
    from saenggibu_checker.models import OfficerRecord, RuleSeverity

    hwpx = build_staging_hwpx(["1학기 회장(2025.3.1-2025.8.18)으로서 서울대 캠프에 참여함."], tmp_path / "rule_mark.hwpx")
    rules = [
        LocalRuleIssue(
            rule_type="임원기록 표기",
            location="김하윤 · 자율·자치활동",
            matched_text="1학기 회장(2025.3.1-2025.8.18)",
            context="1학기 회장(2025.3.1-2025.8.18)으로서",
            recommendation="소속 구분 및 0패딩·마침표 확인",
            severity=RuleSeverity.HIGH,
            selected=True,
            section_name="Contents/section0.xml",
            para_uid=0,
            char_start=0,
            char_end=28,
        ),
        LocalRuleIssue(
            rule_type="기재 금지어",
            location="김하윤 · 자율·자치활동",
            matched_text="서울대",
            context="서울대 캠프에 참여함.",
            recommendation="특정 대학명 기재 금지",
            severity=RuleSeverity.HIGH,
            selected=True,
            section_name="Contents/section0.xml",
            para_uid=0,
            char_start=32,
            char_end=35,
        ),
    ]

    warns = apply_rule_issues_to_hwpx_xml(hwpx, rules)
    assert warns == []
    assert all(r.action == IssueAction.HIGHLIGHT_MEMO for r in rules)

    with zipfile.ZipFile(hwpx, "r") as zf:
        sec = etree.fromstring(zf.read("Contents/section0.xml"))
    markpens = [el for el in sec.iter() if etree.QName(el).localname == "markpenBegin"]
    memos = [el for el in sec.iter() if etree.QName(el).localname == "fieldBegin" and el.get("type") == "MEMO"]
    deletes = [el for el in sec.iter() if etree.QName(el).localname == "deleteBegin"]
    assert len(markpens) == 2
    assert len(memos) == 2
    assert len(deletes) == 0  # Zero text mutation!

    # Excel report includes Sheet 4: 임원기록 기간 대조
    res = CheckResult(
        source_path=hwpx,
        output_hwpx_path=hwpx,
        source_sha256_before="a",
        source_sha256_after="a",
        local_rule_issues=rules,
        officer_records=[
            OfficerRecord(
                student_name="김하윤",
                location="김하윤 · 자율·자치활동",
                role_text="1학기 회장",
                period_text="2025.3.1-2025.8.18",
                semester_hint="1학기",
                status="확인 필요",
                notes=["소속 구분 누락"],
            )
        ],
    )
    xlsx_p = generate_xlsx_report(res, tmp_path / "rule_report.xlsx")
    wb = load_workbook(xlsx_p)
    assert wb.sheetnames == ["요약", "맞춤법 오탈자", "생기부 기재요령 점검", "임원기록 기간 대조"]
    assert wb["임원기록 기간 대조"].cell(2, 2).value == "김하윤"


def test_full_pipeline_tier3_empty_dictionary_end_to_end(tmp_path: Path):
    """End-to-end offline Stage 1 + Stage 2 test using LocalOnlyEngine with ZERO user dictionary:
    - Volunteer column & club/sports-club names excluded
    - Officer record protected from spell typos while period/scope errors are audited & highlighted in HWPX
    - Batchim josa & anti-user-dict typos Track-Changed in HWPX
    - Cross-student name contamination & structural forbidden words Highlight+Memo marked in HWPX
    - 4-sheet Excel report generated with intact source SHA-256!
    """
    from lxml import etree
    from saenggibu_checker.hwpx_writer import (
        _MINIMAL_CONTAINER_XML,
        _MINIMAL_CONTENT_HPF,
        _MINIMAL_HEADER_XML,
        _MINIMAL_MANIFEST_XML,
        _MINIMAL_MIMETYPE,
        _MINIMAL_VERSION_XML,
    )
    from saenggibu_checker.models import CheckOptions
    from saenggibu_checker.pipeline import (
        LocalOnlyEngine,
        apply_scan_result,
        cleanup_scan_temp,
        scan_document_pipeline,
    )

    sec_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"
        xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"
        xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core">
  <hp:p id="1"><hp:run charPrIDRef="0"><hp:tbl rowCnt="3" colCnt="5">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>자율·자치활동</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>동아리활동</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>봉사활동실적</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="4" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>행동특성 및 종합의견</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>김하윤</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>1학기 학급회장(2025.03.01.-2025.08.18.)으로서 보고서을 작성하고 문제를 풀엇다.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>(K-POP댄스부)(17시간) 박서준 학생의 작품을 함께 감상함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>유니세프 캠페인 참여 (2시간)</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="4" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>산만하지 않고 집중하며 갈등을 원만하게 해결함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="2"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>박서준</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="2"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>1학기 회장(2025.3.1-2025.8.18)으로 한양대학교 탐방을 다녀옴.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="2"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>(건강걷기부(1-1) : 방과후학교스포츠클럽)</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="2"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>교내 환경정화 (1시간)</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="4" rowAddr="2"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>수업 중 다소 산만하여 지속적인 지도가 필요함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
</hs:sec>"""

    src = tmp_path / "종합일람표_사전없음.hwpx"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("mimetype", _MINIMAL_MIMETYPE.encode("ascii"), compress_type=zipfile.ZIP_STORED)
        zf.writestr("version.xml", _MINIMAL_VERSION_XML.encode("utf-8"))
        zf.writestr("META-INF/container.xml", _MINIMAL_CONTAINER_XML.encode("utf-8"))
        zf.writestr("META-INF/manifest.xml", _MINIMAL_MANIFEST_XML.encode("utf-8"))
        zf.writestr("Contents/content.hpf", _MINIMAL_CONTENT_HPF.encode("utf-8"))
        zf.writestr("Contents/header.xml", _MINIMAL_HEADER_XML.encode("utf-8"))
        zf.writestr("Contents/section0.xml", sec_xml.encode("utf-8"))

    opts = CheckOptions(
        mark_mode=MarkMode.HYBRID,
        spacing_policy=SpacingPolicy.SCHOOL_RELAXED,
        use_custom_dictionaries=False,
        whitelist_words=[],
        forbidden_words=[],
        negative_behavior_words=[],
        apply_selected_rule_issues=True,
        generate_xlsx_report=True,
    )

    eng = LocalOnlyEngine()
    scan = scan_document_pipeline(src, options=opts, engine=eng)
    try:
        # 1) Offline Korean grammar & anti-user-dict typos caught!
        spell_by_orig = {x.original_word: x.selected_replacement for x in scan.spell_issues}
        assert spell_by_orig.get("보고서을") == "보고서를"
        assert spell_by_orig.get("풀엇다") == "풀었다"

        # 2) Officer records audited cleanly (김하윤 정상, 박서준 확인 필요)
        assert len(scan.officer_records) == 2
        off_by_st = {o.student_name: o for o in scan.officer_records}
        assert off_by_st["김하윤"].status == "정상"
        assert off_by_st["박서준"].status == "확인 필요"

        # 3) Structural rules caught cross-student name, university, officer error, negative behavior —
        #    while EXCLUDING volunteer ('유니세프'), club names ('K-POP댄스부', '건강걷기부'), & positive resolution!
        rule_types = {r.rule_type for r in scan.local_rule_issues}
        assert {"타 학생 이름 혼입", "기재 금지어", "임원기록 표기", "누가기록 확인"}.issubset(rule_types)
        assert not any("유니세프" in r.matched_text for r in scan.local_rule_issues)
        assert not any("K-POP" in r.matched_text for r in scan.local_rule_issues)
        assert not any("건강걷기" in r.matched_text for r in scan.local_rule_issues)
        assert not any(r.rule_type == "누가기록 확인" and "김하윤" in r.location for r in scan.local_rule_issues)

        res = apply_scan_result(scan, options=opts, engine=eng)
    finally:
        cleanup_scan_temp(scan)

    assert res.source_integrity_ok is True
    assert res.count_track_changed >= 2  # '보고서을'->'보고서를', '풀엇다'->'풀었다'
    assert res.count_rule_marked >= 3    # '박서준'(혼입), '한양대학교', '1학기 회장(2025.3.1-2025.8.15)'
    assert res.xlsx_report_path and res.xlsx_report_path.exists()

    wb = load_workbook(res.xlsx_report_path)
    assert wb.sheetnames == ["요약", "맞춤법 오탈자", "생기부 기재요령 점검", "임원기록 기간 대조"]

    with zipfile.ZipFile(res.output_hwpx_path, "r") as zf:
        sec_out = etree.fromstring(zf.read("Contents/section0.xml"))
    dels = [el.tail for el in sec_out.iter() if etree.QName(el).localname == "deleteBegin"]
    inss = [el.tail for el in sec_out.iter() if etree.QName(el).localname == "insertBegin"]
    markpens = [el for el in sec_out.iter() if etree.QName(el).localname == "markpenBegin"]
    memos = [el for el in sec_out.iter() if etree.QName(el).localname == "fieldBegin" and el.get("type") == "MEMO"]
    assert "보고서을" in dels and "보고서를" in inss
    assert "풀엇다" in dels and "풀었다" in inss
    assert len(markpens) >= 3 and len(memos) >= 3


# ======================================================================
# Comprehensive Regression Suite (All 15 Audited Bugs + Club Filter Fix)
# ======================================================================
def test_regression_contextual_club_names_linebreak_and_volunteer_safety(tmp_path: Path):
    from saenggibu_checker.neis_filter import is_neis_system_line, strip_neis_line_with_offset
    from saenggibu_checker.table_stitcher import stitch_table_records

    # 1) Suffix-free creative club name '(탐구새싹이1)' in merged '자율·자치/동아리' column
    raw_club = "(탐구새싹이1) 구운 계란 껍질을 조심스럽게 관찰함."
    clean_c, off_c, clubs_c = strip_neis_line_with_offset(raw_club, column_role="자율·자치/동아리")
    assert clean_c == "구운 계란 껍질을 조심스럽게 관찰함."
    assert raw_club[off_c : off_c + len(clean_c)] == clean_c
    assert clubs_c == ["탐구새싹이1"]

    # Digit after suffix '(축구부1)' works even without club column hint
    clean_s, off_s, clubs_s = strip_neis_line_with_offset("(축구부1) 패스 연습을 함.")
    assert clean_s == "패스 연습을 함." and clubs_s == ["축구부1"]

    # Guards: math expressions, officer/semester parens & narrative parens with postpositions are NOT stripped
    assert strip_neis_line_with_offset("(소수)÷(소수)를 계산함.", column_role="자율·자치/동아리")[0] == "(소수)÷(소수)를 계산함."
    assert strip_neis_line_with_offset("(1학기) 학급 회의를 주관함.", column_role="자율·자치/동아리")[0] == "(1학기) 학급 회의를 주관함."
    assert strip_neis_line_with_offset("(학생자치회) 활동에 참여함.", column_role="자율·자치/동아리")[0] == "(학생자치회) 활동에 참여함."

    # 2) Multi-line cell ending in sports club line MUST NOT be marked system cell!
    multi_txt = "(자율·자치활동) 학급 회의를 주관하며 문제를 풀엇다.\n(동아리활동) (건강걷기부(1-1) : 방과후학교스포츠클럽)"
    assert is_neis_system_line(multi_txt, column_role="자율·자치/동아리") is False

    # 3) Narrative ending with '(17시간)' MUST NOT be wiped as volunteer; '(2시간)' in ctx MUST NOT hide real typo!
    assert strip_neis_line_with_offset("방과후 독서 프로그램에 적극 참며함(17시간)")[0] == "방과후 독서 프로그램에 적극 참며함(17시간)"
    assert match_neis_system_exclusion("참며함", "심폐소생술 교육(2시간)에 참며함.", None)[0] is False
    # Respects exclude_club_names=False option
    assert match_neis_system_exclusion("건강걷기부", "(건강걷기부(1-1) : 방과후학교스포츠클럽)", None, exclude_club_names=False)[0] is False

    # 4) Intra-paragraph <hp:lineBreak/> before (동아리활동) / (탐구새싹이1) keeps exact orig_offset & avoids fake double space!
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"
        xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">
  <hp:p id="1"><hp:run><hp:tbl rowCnt="2" colCnt="2">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>자율·자치/동아리</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>한하준</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>학교폭력 예방교육에 참여함. <hp:lineBreak/>(탐구새싹이1) 구운 계란 껍질을 관찰함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
</hs:sec>"""
    hwpx = tmp_path / "club_linebreak.hwpx"
    with zipfile.ZipFile(hwpx, "w") as zf:
        zf.writestr("Contents/section0.xml", xml.encode("utf-8"))

    recs, students = parse_hwpx_structure(hwpx)
    assert students == ["한하준"]
    st = stitch_table_records(recs)
    vtexts = [sp.virtual_text for sp in st.staged_paragraphs]
    assert vtexts == ["학교폭력 예방교육에 참여함.", "구운 계란 껍질을 관찰함."]
    # Verify exact orig_offset into flattened orig_para_text for second slice!
    seg1 = st.staged_paragraphs[1].segments[0]
    assert seg1.orig_para_text[seg1.orig_offset : seg1.orig_offset + len("구운 계란 껍질을 관찰함.")] == "구운 계란 껍질을 관찰함."
    assert "탐구새싹이1" in st.staged_paragraphs[1].primary_record.club_names
    # No false continuous-space hit around <hp:lineBreak/>!
    assert detect_extra_obvious_spacing_issues(recs, [], 0, stitched_paragraphs=st.staged_paragraphs) == []


def test_regression_nocom_word_extraction_and_dedup_staging():
    from saenggibu_checker.models import CheckOptions, ParagraphSegment, StitchedParagraph
    from saenggibu_checker.nocom_engine import (
        build_unique_staging_plan,
        expand_nocom_hit_to_paragraphs,
        extract_flagged_word_from_context,
    )

    # 1) Exact screenshot regression: 1 word -> 3 words MUST NOT grab ')' + next word '구운'!
    assert extract_flagged_word_from_context("(탐구새싹이1) 구운 계란 껍질을 조심스럽게", ["탐구 새싹이 1"]) == "탐구새싹이1"
    # 2) Converse: 3 words -> 1 word merge!
    assert extract_flagged_word_from_context("학생은 학교 폭력 예방 교육을 받음.", ["학교폭력예방"]) == "학교 폭력 예방"
    # 3) First-word & last-word no-suggestion typos (not blindly picking center token!)
    assert extract_flagged_word_from_context("귺롷게 발표를 진행함.", [], para_text="귺롷게 발표를 진행함.") == "귺롷게"
    assert extract_flagged_word_from_context("발표를 진행 귺롷게.", [], para_text="발표를 진행 귺롷게.") == "귺롷게"

    # 4) Deduplicated No-COM staging expands a single hit accurately across 5 consecutive identical students!
    shared_txt = "학교폭력 예방교육을 열심히 풀엇다."
    st_paras = []
    for i in range(5):
        rec = CellRecord(location=f"학생{i+1} · 자율활동 (표1)", student_name=f"학생{i+1}", column_role="자율활동", text=shared_txt, section_name="Contents/section0.xml", paragraphs=[shared_txt], para_uids=[i + 1])
        seg = ParagraphSegment(rec, "Contents/section0.xml", i + 1, shared_txt, i, 0, len(shared_txt), 0)
        st_paras.append(StitchedParagraph(shared_txt, [seg], [], rec, rec.location, False))

    unique_staged, vmap = build_unique_staging_plan(st_paras)
    assert len(unique_staged) == 1
    assert vmap[shared_txt] == [0, 1, 2, 3, 4]

    expanded = expand_nocom_hit_to_paragraphs(
        display_word="풀엇다",
        suggestions=["풀었다"],
        category="어미 오류",
        help_text="",
        context=shared_txt,
        char_s=shared_txt.index("풀엇다"),
        char_e=shared_txt.index("풀엇다") + 3,
        anchor="열심히 풀엇다",
        target_indices=vmap[shared_txt],
        staged_paragraphs=st_paras,
        options=CheckOptions(),
        whitelist=WhitelistMatcher(),
        start_index=0,
    )
    assert len(expanded) == 5
    assert [e.para_uid for e in expanded] == [1, 2, 3, 4, 5]
    assert [e.student_hint for e in expanded] == [f"학생{i+1} · 자율활동 (표1)" for i in range(5)]


def test_regression_virtual_vs_orig_coords_and_stitched_rule_coords():
    from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues
    from saenggibu_checker.review_rules import run_comprehensive_review_rules
    from saenggibu_checker.table_stitcher import (
        resolve_issue_on_stitched_paragraph,
        stitch_table_records,
    )

    # 1) Stripped prefix shifts orig_offset by +7: virtual coords MUST prevent false suppression & duplication!
    rec = CellRecord(
        location="김하윤 · 자율활동 (표1)",
        text="(자율활동) 보고서을 작성하고 문제를 풀엇다.",
        paragraphs=["(자율활동) 보고서을 작성하고 문제를 풀엇다."],
        para_uids=[0],
        section_name="Contents/section0.xml",
    )
    doc = stitch_table_records([rec])
    sp = doc.staged_paragraphs[0]
    f8_1 = resolve_issue_on_stitched_paragraph(
        SpellIssue(index=1, original_word="보고서을", suggestions=["보고서를"], selected_replacement="보고서를", category="조사", help_text="", context="", kind=IssueKind.TYPO, selected=True, staged_para_idx=0, char_start=0, char_end=4),
        sp,
    )
    f8_2 = resolve_issue_on_stitched_paragraph(
        SpellIssue(index=2, original_word="작성하고", suggestions=["작성함"], selected_replacement="작성함", category="test", help_text="", context="", kind=IssueKind.TYPO, selected=True, staged_para_idx=0, char_start=5, char_end=9),
        sp,
    )
    assert f8_1 is not None and f8_2 is not None
    assert (f8_1.virtual_char_start, f8_1.virtual_char_end) == (0, 4)
    assert (f8_1.char_start, f8_1.char_end) == (7, 11)

    kg = detect_local_korean_grammar_issues([rec], [f8_1, f8_2], 2, stitched_paragraphs=doc.staged_paragraphs)
    caught_words = [x.original_word for x in kg]
    assert "풀엇다" in caught_words
    assert "보고서을" not in caught_words

    # 2) Stitched logical_rec preserves exact para_uid & char_start for LocalRuleIssue!
    r1 = CellRecord(location="김하윤 · 자율 (표1)", student_name="김하윤", column_role="자율활동", table_index=1, row_index=1, col_index=2, is_last_data_row=True, section_name="Contents/section0.xml", text="서울대 캠프를", paragraphs=["서울대 캠프를"], para_uids=[10])
    r2 = CellRecord(location="이어짐 · 자율 (표2)", student_name="", column_role="자율활동", table_index=2, row_index=1, col_index=2, is_page_continuation=True, is_first_data_row=True, section_name="Contents/section0.xml", text="다녀왔다.", paragraphs=["다녀왔다."], para_uids=[20])
    sdoc = stitch_table_records([r1, r2])
    r_issues, _ = run_comprehensive_review_rules(sdoc.logical_records, stitched_paragraphs=sdoc.staged_paragraphs)
    snu = [x for x in r_issues if x.matched_text == "서울대"][0]
    assert snu.para_uid == 10 and snu.char_start == 0 and snu.char_end == 3


def test_regression_memo_para_uid_stability_and_reapply_action_reset(tmp_path: Path):
    from lxml import etree
    from saenggibu_checker.hwpx_writer import (
        apply_issues_to_hwpx_xml,
        apply_rule_issues_to_hwpx_xml,
        build_staging_hwpx,
    )
    from saenggibu_checker.models import CheckOptions, RuleSeverity

    p = build_staging_hwpx(["문단0 귺롷게 오타.", "문단1 서울대 탐방.", "문단2 서울대 견학."], tmp_path / "memo_uid.hwpx")
    sp = SpellIssue(
        index=1, original_word="귺롷게", suggestions=[], selected_replacement="",
        category="오타", help_text="", context="", kind=IssueKind.NO_SUGGESTION, selected=True,
        section_name="Contents/section0.xml", para_uid=0, char_start=4, char_end=7,
    )
    rl = LocalRuleIssue(
        rule_type="기재 금지어", location="문단2", matched_text="서울대",
        context="문단2 서울대 견학.", recommendation="특정 대학명 기재 금지",
        severity=RuleSeverity.HIGH, selected=True, section_name="Contents/section0.xml",
        para_uid=2, orig_para_text="문단2 서울대 견학.", char_start=4, char_end=7,
    )

    apply_issues_to_hwpx_xml(p, [sp], CheckOptions(mark_mode=MarkMode.HYBRID))
    apply_rule_issues_to_hwpx_xml(p, [rl])
    assert rl.action == IssueAction.HIGHLIGHT_MEMO

    with zipfile.ZipFile(p, "r") as zf:
        sec = etree.fromstring(zf.read("Contents/section0.xml"))
    marked_paras = [
        "".join(el.itertext())
        for el in sec
        if el.tag.endswith("}p") and any(c.tag.endswith("markpenBegin") for c in el.iter())
    ]
    assert any("문단2" in t and "서울대" in t for t in marked_paras)
    assert not any("문단1" in t for t in marked_paras)

    # Re-apply after unchecking rule MUST reset stale HIGHLIGHT_MEMO -> USER_SKIPPED!
    rl.selected = False
    p2 = build_staging_hwpx(["문단0 귺롷게 오타.", "문단1 서울대 탐방.", "문단2 서울대 견학."], tmp_path / "memo_uid2.hwpx")
    apply_rule_issues_to_hwpx_xml(p2, [rl])
    assert rl.action == IssueAction.USER_SKIPPED


def test_regression_parser_multicultural_names_multirow_headers_and_headerless_cont(tmp_path: Path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"
        xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">
  <hp:p id="1"><hp:run><hp:tbl rowCnt="4" colCnt="4">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="2"/><hp:subList><hp:p><hp:run><hp:t>이름</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="2"/><hp:subList><hp:p><hp:run><hp:t>동아리명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>봉사활동</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>동아리</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="1"/><hp:subList><hp:p><hp:run><hp:t>특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>응우옌민수</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>탐구새싹이1</hp:t></hp:run></hp:p><hp:p><hp:run><hp:t>건강걷기부(1-1)</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>교내 봉사 열심히 함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="2"/><hp:subList><hp:p><hp:run><hp:t>실험에 적극 참여함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="3"/><hp:subList><hp:p><hp:run><hp:t>김하윤(전입)</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="3"/><hp:subList><hp:p><hp:run><hp:t>책사랑</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="3"/><hp:subList><hp:p><hp:run><hp:t>봉사 기록.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="3"/><hp:subList><hp:p><hp:run><hp:t>독서를 즐김.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
  <hp:p id="2"><hp:run><hp:tbl rowCnt="1" colCnt="4">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>박서준</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>코딩메이커</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>봉사 이어짐.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="3" rowAddr="0"/><hp:subList><hp:p><hp:run><hp:t>코드를 작성함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
</hs:sec>"""
    hwpx = tmp_path / "parser_regressions.hwpx"
    with zipfile.ZipFile(hwpx, "w") as zf:
        zf.writestr("Contents/section0.xml", xml.encode("utf-8"))

    recs, students = parse_hwpx_structure(hwpx)
    assert students == ["응우옌민수", "김하윤", "박서준"]

    # Volunteer > 특기사항 MUST stay excluded as system cell on BOTH tables (including headerless table 2!)
    vol_cells = [r for r in recs if "봉사" in r.text and r.column_role != "헤더"]
    assert len(vol_cells) == 3 and all(r.is_system_cell for r in vol_cells)

    # Multicultural & (전입) student rows are NEVER treated as page continuations, and multi-line clubs split properly
    minsu_narr = [r for r in recs if "실험에 적극" in r.text][0]
    assert minsu_narr.student_name == "응우옌민수"
    assert minsu_narr.is_page_continuation is False
    assert set(minsu_narr.club_names) == {"탐구새싹이1", "건강걷기부"}

    hayoon_narr = [r for r in recs if "독서를 즐김" in r.text][0]
    assert hayoon_narr.student_name == "김하윤" and hayoon_narr.is_page_continuation is False

    # Headerless table 2 inherited column schema properly!
    seojun_narr = [r for r in recs if "코드를 작성함" in r.text][0]
    assert seojun_narr.student_name == "박서준" and "동아리" in seojun_narr.column_role


def test_regression_officer_merged_col_rules_grammar_and_whitelist():
    from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues
    from saenggibu_checker.officer_checker import analyze_officer_records
    from saenggibu_checker.review_rules import _byte_limit_for_record, run_comprehensive_review_rules

    # 1) Officer checks work inside merged '자율·자치/동아리' + catch Korean date format & 1학기 Dec mismatch
    r_off1 = CellRecord(location="한하준 · 자율·자치/동아리 (표1)", student_name="한하준", column_role="자율·자치/동아리", text="1학기 회장(2025.3.1-2025.12.31)으로 학급 회의를 이끎.")
    r_off2 = CellRecord(location="김하윤 · 자율·자치/동아리 (표1)", student_name="김하윤", column_role="자율·자치/동아리", text="1학기 학급회장(2025년 3월 1일 ~ 8월 18일)으로 활동함.")
    offs, off_iss = analyze_officer_records([r_off1, r_off2])
    assert len(offs) == 2 and len(off_iss) == 2
    assert "소속 구분" in " ".join(offs[0].notes) and "겹칩니다" in " ".join(offs[0].notes)
    assert "한글/비표준" in " ".join(offs[1].notes)

    # 2) Merged creative column byte limits (3000B / 5100B + per-area split when area tags exist)
    assert _byte_limit_for_record(r_off1, "elementary") == (3000, "자율·자치/동아리(통합)")
    r_m3 = CellRecord(location="x", column_role="자율·자치/동아리/진로", text="x")
    assert _byte_limit_for_record(r_m3, "elementary") == (5100, "자율·자치/동아리/진로(통합)")
    r_per_area = CellRecord(
        location="한하준 · 자율·자치/동아리/진로",
        student_name="한하준",
        column_role="자율·자치/동아리/진로",
        text="(자율·자치활동) " + ("학급 활동에 성실히 참여함. " * 45) + "\n(동아리활동) (탐구새싹이1) 구운 계란을 관찰함.",
    )
    area_iss, _ = run_comprehensive_review_rules([r_per_area], school_level="elementary")
    assert any(x.rule_type == "바이트 초과" and "자율·자치활동" in x.recommendation for x in area_iss)

    # 3) Zero false positives on award-substring words, everyday compounds, family events & leap-year Feb 29!
    clean_rec = CellRecord(
        location="김하윤 · 교과학습발달상황",
        student_name="김하윤",
        column_role="교과학습발달상황",
        text=(
            "활동상의 어려움을 극복하고 행동상의 변화를 보임. 임금상승과 중앙은행의 역할을 탐구함. "
            "식물의 성장원리를 조사하고 영상장비를 활용함. 검은상자 속 물체를 추리하고 동상이몽을 이해함. "
            "수상가옥과 도로공사 현장을 조사하고 교실박물관을 꾸밈. "
            "학부모 공개수업에서 학급 임원으로서 발표함. 할머니께서 병원에 입원하셨을 때 편지를 씀. "
            "부모님과 함께 직장 체험에 참여함. 2월 29일에 자료를 정리함."
        ),
    )
    fp_iss, _ = run_comprehensive_review_rules([clean_rec], forbidden_words=[], negative_behavior_words=[])
    assert [x for x in fp_iss if x.rule_type == "기재 금지어"] == []
    assert [x for x in fp_iss if x.rule_type == "시점·날짜 확인"] == []

    # 4) Clause-aware negative behavior + ASCII straight quote imbalance
    neg_rec = CellRecord(
        location="박서준 · 행동특성 및 종합의견",
        student_name="박서준",
        column_role="행동특성 및 종합의견",
        text='포기하지 않고 끝까지 노력하나 감정 조절에 어려움이 있어 지속적인 지도가 필요함. "열심히 함.',
    )
    neg_iss, _ = run_comprehensive_review_rules([neg_rec], forbidden_words=[], negative_behavior_words=[])
    assert any(x.rule_type == "누가기록 확인" for x in neg_iss)
    assert any(x.rule_type == "괄호·따옴표 짝" and "큰따옴표" in x.recommendation for x in neg_iss)

    # 5) Local Korean grammar false positives fixed + compound -되서 + adjacent NBSPs + date '.,' guard
    g_rec = CellRecord(
        location="한하준 · 자율활동",
        text="부모님께 문안하고 효도를 실천함. 빼앗지만 않으면 됨. 2025.03.01., 2025.04.02.에 실시된 행사가 완성되서 기쁨. a\u00A0b\u00A0c",
    )
    g_hits = detect_local_korean_grammar_issues([g_rec], [], 0)
    g_origs = {h.original_word: h.selected_replacement for h in g_hits}
    assert "빼앗지만" not in g_origs and "문안하고" not in g_origs
    assert not any(".," in k for k in g_origs)
    assert g_origs.get("완성되서") == "완성돼서"
    assert sum(1 for h in g_hits if h.category == "비표준 공백(NBSP)") == 2

    # 6) Whitelist dead-code particles fixed & 2-char student given names NEVER suppress real josa typos!
    wl = WhitelistMatcher(student_names=["김하윤", "김소리", "박도전"])
    assert wl.match("하윤이는")[0] is True
    assert wl.match("소리을")[0] is False
    assert wl.match("도전를")[0] is False

    # 7) Spacing: 1-char normal nouns ('한 번', '그 중') are STRICT_SPACING, not OBVIOUS_SPACING!
    assert classify_spell_issue("한 번", ["한번"]) == IssueKind.STRICT_SPACING
    assert classify_spell_issue("그 중", ["그중"]) == IssueKind.STRICT_SPACING
    assert classify_spell_issue("학생 은", ["학생은"]) == IssueKind.OBVIOUS_SPACING

    # 8) Sanitize Hancom 2024 bundled strict-spacing split inside OBVIOUS_SPACING under SCHOOL_RELAXED
    from saenggibu_checker.spacing_filter import sanitize_obvious_spacing_suggestions
    s_clean = sanitize_obvious_spacing_suggestions(
        "참여함.  배구형", ["참여함. 배 구형"], IssueKind.OBVIOUS_SPACING, SpacingPolicy.SCHOOL_RELAXED
    )
    assert s_clean[0] == "참여함. 배구형"
    assert "참여함. 배 구형" in s_clean
    # Detached particle merge + double space is still preserved!
    s_det = sanitize_obvious_spacing_suggestions(
        "학생 이  풀음", ["학생이 풀음"], IssueKind.OBVIOUS_SPACING, SpacingPolicy.SCHOOL_RELAXED
    )
    assert s_det == ["학생이 풀음"]


def test_regression_gui_rule_count_sync_and_settings_deletion_persistence(tmp_path: Path):
    # 1) Deleting a forbidden word in custom settings MUST persist across reload!
    s = AppSettings.defaults()
    s.use_custom_dictionaries = True
    s.forbidden_categories = {"사용자 추가 금지어": ["서울대"]}
    save_app_settings(s, config_dir=tmp_path)
    reloaded = load_app_settings(config_dir=tmp_path)
    assert reloaded.all_forbidden_words() == ["서울대"]
    assert "유튜브" not in reloaded.all_forbidden_words()

    # 2) GUI Tab 2 file filter syncs rule/officer tables & Tab 3 includes count_rule_marked!
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    from saenggibu_checker.gui import MainWindow
    from saenggibu_checker.models import OfficerRecord, RuleSeverity

    f1 = tmp_path / "1-1.hwpx"
    f2 = tmp_path / "1-2.hwpx"
    f1.write_bytes(b"a")
    f2.write_bytes(b"b")

    app = QApplication.instance() or QApplication([])
    win = MainWindow(initial_files=[f1, f2], skip_initial_setup=True)
    assert win.result_table.horizontalHeaderItem(5).text() == "자동 제외"

    r1 = LocalRuleIssue(rule_type="기재 금지어", location="A", matched_text="서울대", context="서울대", recommendation="금지", severity=RuleSeverity.HIGH, selected=True, action=IssueAction.HIGHLIGHT_MEMO)
    r2 = LocalRuleIssue(rule_type="기재 금지어", location="B", matched_text="유튜브", context="유튜브", recommendation="금지", severity=RuleSeverity.HIGH, selected=True, action=IssueAction.HIGHLIGHT_MEMO)
    o1 = OfficerRecord(student_name="김하윤", location="A", role_text="1학기 학급회장", period_text="2025.03.01.-2025.08.18.")
    o2 = OfficerRecord(student_name="박서준", location="B", role_text="1학기 학급회장", period_text="2025.03.01.-2025.08.18.")
    sc1 = ScanResult(source_path=f1, working_hwpx_path=tmp_path / "w1.hwpx", source_sha256="1", hwp_version="13", spacing_policy=SpacingPolicy.SCHOOL_RELAXED, local_rule_issues=[r1], officer_records=[o1])
    sc2 = ScanResult(source_path=f2, working_hwpx_path=tmp_path / "w2.hwpx", source_sha256="2", hwp_version="13", spacing_policy=SpacingPolicy.SCHOOL_RELAXED, local_rule_issues=[r2], officer_records=[o2])

    win._on_all_scanned([sc1, sc2], [])
    assert win.rule_table.rowCount() == 2
    assert win.officer_table.rowCount() == 2
    # Select file 1 only -> rule_table & officer_table filter down to 1 row!
    win.flt_file_combo.setCurrentIndex(1)
    app.processEvents()
    assert win.rule_table.rowCount() == 1
    assert win.officer_table.rowCount() == 1

    # Tab 3 result summary reflects count_rule_marked!
    res1 = CheckResult(source_path=f1, output_hwpx_path=f1, local_rule_issues=[r1])
    win.result_table.setRowCount(1)
    win._on_apply_file_done(0, res1)
    win._on_all_applied([res1], 0, "")
    assert "1건" in win.result_table.item(0, 3).text()
    assert "기재요령 형광펜 1건" in win.result_banner_lbl.text()

    win.close()
    app.processEvents()
