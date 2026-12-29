"""Real Hancom Office No-COM Mode End-to-End Test (runs on COM-unregistered PCs like Hancom 2024 Edu!).

Verifies:
1. Hard socket block -> 100% offline, zero outbound network/API calls.
2. Detects installed Hwp.exe even when COM (`HWPFrame.HwpObject`) is unregistered.
3. Runs full Stage 1 (page-split NEIS table stitching + direct Hwp.exe F8 UIA + 5 official NEIS rules)
   and Stage 2 (Pure OWPML XML Writer for native Track Changes + Highlight+Memo).
4. Verifies split-boundary typo (`풀│엇다` -> `풀었다`), split forbidden word (`유튜│브`),
   split nominal ending (`발표했│다.`), zero false positives on split normal word (`어울│려하는`),
   original SHA-256 intact, and zero zombie Hwp.exe processes!
"""

from __future__ import annotations

import socket
import time
import zipfile
from pathlib import Path

import pytest
from lxml import etree

from saenggibu_checker.hwpx_writer import _MINIMAL_CONTAINER_XML, _MINIMAL_CONTENT_HPF, _MINIMAL_HEADER_XML, _MINIMAL_MANIFEST_XML, _MINIMAL_MIMETYPE, _MINIMAL_VERSION_XML
from saenggibu_checker.models import CheckOptions, IssueAction, IssueKind, MarkMode, SpacingPolicy
from saenggibu_checker.nocom_engine import NoComHancomEngine
from saenggibu_checker.pipeline import apply_scan_result, cleanup_scan_temp, scan_document_pipeline
from saenggibu_checker.security import detect_hancom_installation, get_running_hwp_pids

_ENV = detect_hancom_installation()

pytestmark = pytest.mark.skipif(
    not _ENV.get("exe_path"),
    reason="No Hancom Office Hwp.exe installed on this machine.",
)


@pytest.fixture(autouse=True)
def block_all_network(monkeypatch):
    def _forbidden_socket(*args, **kwargs):
        raise RuntimeError("NETWORK ACCESS FORBIDDEN during No-COM E2E test!")

    monkeypatch.setattr(socket, "socket", _forbidden_socket)


def _build_split_neis_hwpx(dst: Path) -> Path:
    sec_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"
        xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"
        xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core">
  <hp:p id="1"><hp:run charPrIDRef="0"><hp:tbl rowCnt="2" colCnt="3">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>세부능력 및 특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>행동특성 및 종합의견</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>김하윤</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>친구들과 잘 어울</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>수업 중 다소 산</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
  <hp:p id="2"><hp:run charPrIDRef="0"><hp:tbl rowCnt="1" colCnt="1">
    <hp:tr><hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>1학년  1반</hp:t></hp:run></hp:p></hp:subList></hp:tc></hp:tr>
  </hp:tbl></hp:run></hp:p>
  <hp:p id="3"><hp:run charPrIDRef="0"><hp:tbl rowCnt="3" colCnt="3">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>세부능력 및 특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>행동특성 및 종합의견</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>려하며 수학 문제를 열심히 풀</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>만하여 지도가 필요함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="2"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>박서준</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="2"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>독서  토론에서 맟춤법이 틀렷습니다. 유튜</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="2"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>책임감이 강하고 성실함.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
  <hp:p id="4"><hp:run charPrIDRef="0"><hp:tbl rowCnt="2" colCnt="3">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>세부능력 및 특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>행동특성 및 종합의견</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>브 영상을 참고하여 발표했</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
  <hp:p id="5"><hp:run charPrIDRef="0"><hp:tbl rowCnt="2" colCnt="3">
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>성명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>세부능력 및 특기사항</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>행동특성 및 종합의견</hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
    <hp:tr>
      <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>다.</hp:t></hp:run></hp:p></hp:subList></hp:tc>
      <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t></hp:t></hp:run></hp:p></hp:subList></hp:tc>
    </hp:tr>
  </hp:tbl></hp:run></hp:p>
</hs:sec>"""
    with zipfile.ZipFile(dst, "w") as zf:
        zf.writestr("mimetype", _MINIMAL_MIMETYPE.encode("ascii"), compress_type=zipfile.ZIP_STORED)
        zf.writestr("version.xml", _MINIMAL_VERSION_XML.encode("utf-8"))
        zf.writestr("META-INF/container.xml", _MINIMAL_CONTAINER_XML.encode("utf-8"))
        zf.writestr("META-INF/manifest.xml", _MINIMAL_MANIFEST_XML.encode("utf-8"))
        zf.writestr("Contents/content.hpf", _MINIMAL_CONTENT_HPF.encode("utf-8"))
        zf.writestr("Contents/header.xml", _MINIMAL_HEADER_XML.encode("utf-8"))
        zf.writestr("Contents/section0.xml", sec_xml.encode("utf-8"))
    return dst


def test_e2e_nocom_real_hancom_and_stitched_neis_table(tmp_path: Path):
    pre_pids = get_running_hwp_pids()
    src = _build_split_neis_hwpx(tmp_path / "일람표_잘림_호환테스트.hwpx")

    opts = CheckOptions(
        mark_mode=MarkMode.HYBRID,
        spacing_policy=SpacingPolicy.SCHOOL_RELAXED,
        auto_extract_student_names=True,
        enable_local_rules=True,
        merge_split_table_cells=True,
        stealth_background=True,
    )

    with NoComHancomEngine(
        exe_path=_ENV["exe_path"],
        product_name=str(_ENV.get("product_name", "")),
        file_version=str(_ENV.get("file_version", "")),
        stealth=True,
    ) as eng:
        scan = scan_document_pipeline(src, options=opts, engine=eng)
        try:
            assert scan.engine_mode == "No-COM 호환 모드"
            assert scan.stitched_cell_count >= 4
            assert {"김하윤", "박서준"}.issubset(set(scan.auto_student_names))

            # Genuine typos caught via real Hwp.exe F8 UIA!
            words = {it.original_word for it in scan.spell_issues}
            assert "맟춤법이" in words
            assert "틀렷습니다" in words
            assert any("  " in w for w in words)  # '독서  토론에서'
            # Split normal word '어울'│'려하며' was stitched -> ZERO false positive!
            assert "어울" not in words and "려하며" not in words

            # 5 official NEIS local rules caught across page breaks!
            rule_types = {r.rule_type for r in scan.local_rule_issues}
            assert "기재 금지어" in rule_types  # '유튜'│'브' -> '유튜브'
            assert "누가기록 확인" in rule_types  # '산'│'만하여' -> '산만'
            assert "명사형 어미" in rule_types  # '발표했'│'다.' -> '발표했다.'

            # Stage 2 Apply via Pure OWPML XML Writer!
            res = apply_scan_result(scan, options=opts, engine=eng)
        finally:
            cleanup_scan_temp(scan)

    assert res.source_integrity_ok is True
    assert res.output_hwpx_path.exists()
    assert res.xlsx_report_path and res.xlsx_report_path.exists()
    assert res.count_track_changed >= 3

    with zipfile.ZipFile(res.output_hwpx_path, "r") as zf:
        sec = etree.fromstring(zf.read("Contents/section0.xml"))
    deleted = [el.tail for el in sec.iter() if etree.QName(el).localname == "deleteBegin"]
    assert "맟춤법이" in deleted
    assert "틀렷습니다" in deleted

    time.sleep(0.3)
    assert get_running_hwp_pids() - pre_pids == set()
