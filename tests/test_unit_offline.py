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

    # Narrative columns '봉사활동 특기사항' and '평가결과' are NOT system cells; exact '결과' IS system cell!
    vol_note = [r for r in recs if "봉사에 적극" in r.text][0]
    eval_res = [r for r in recs if "문제를 열심히" in r.text][0]
    att_res = [r for r in recs if r.column_role == "결과" and r.text == "0"][0]
    assert vol_note.is_system_cell is False
    assert eval_res.is_system_cell is False
    assert att_res.is_system_cell is True

    # rowSpan=2 propagated student_name to row 2 & kept is_page_continuation=False!
    row2_rec = [r for r in recs if "맟춤법이" in r.text][0]
    assert row2_rec.student_name == "김하윤"
    assert row2_rec.is_page_continuation is False
    assert classify_spell_issue("맟춤법이", ["맞춤법이"], "입력 오류", "", para_text=row2_rec.text, matched_record=row2_rec) == IssueKind.TYPO


def test_settings_persistence_and_first_run_flag(tmp_path: Path):
    s0 = load_app_settings(config_dir=tmp_path)
    assert s0.setup_completed is False
    assert "서울대" in s0.all_forbidden_words()
    assert "엔트리" in s0.all_forbidden_words()
    assert "엔트리" not in s0.whitelist_words

    s0.setup_completed = True
    s0.allowed_english_nouns.append("STEAM")
    save_app_settings(s0, config_dir=tmp_path)

    s1 = load_app_settings(config_dir=tmp_path)
    assert s1.setup_completed is True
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

    # Verify SetupRulesDialog opens cleanly and collects user edits
    dlg = SetupRulesDialog(AppSettings.defaults(), first_run=True)
    assert dlg.tabs.count() == 4
    collected = dlg._collect_settings()
    assert collected.setup_completed is True
    assert "유튜브" in collected.all_forbidden_words()
    dlg.close()

    win.close()
    app.processEvents()
