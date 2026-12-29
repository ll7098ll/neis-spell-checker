"""2-Stage High-Speed Offline School-Record Pipeline with 3-Tier Hancom Engine, Page-Split Stitching & Dictionary-Free Review.

Execution Tiers (automatically selected per PC):
- Tier 1 (`COM 고속 모드`): Hancom Office COM Automation (2014 VP / NEO / 2018 / 2020 / 2022 / 2024) + Local Grammar Guard
- Tier 2 (`No-COM 호환 모드`): Direct Hwp.exe + F8 UIA + Local Grammar Guard + Pure OWPML XML Writer
- Tier 3 (`로컬 정밀 모드`): Offline Korean Grammar/Josa/Typo + Officer Verifier + Structural NEIS Rules + XML Writer
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
from pathlib import Path

from saenggibu_checker.hwp_engine import HancomSpellEngine, verify_hwpx_integrity_fast
from saenggibu_checker.hwpx_parser import (
    has_existing_track_changes,
    parse_hwpx_structure,
)
from saenggibu_checker.hwpx_writer import (
    apply_issues_to_hwpx_xml,
    apply_rule_issues_to_hwpx_xml,
)
from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues
from saenggibu_checker.models import (
    CheckOptions,
    CheckResult,
    EngineMode,
    ProgressCallback,
    ScanResult,
)
from saenggibu_checker.nocom_engine import NoComHancomEngine
from saenggibu_checker.paths import get_config_dir
from saenggibu_checker.reporter import generate_xlsx_report
from saenggibu_checker.review_rules import run_comprehensive_review_rules
from saenggibu_checker.security import (
    detect_hancom_installation,
    detect_hancom_user_dictionaries,
    sha256_file,
)
from saenggibu_checker.settings import load_app_settings
from saenggibu_checker.spacing_filter import (
    deduplicate_stage1_issues,
    detect_extra_obvious_spacing_issues,
)
from saenggibu_checker.table_stitcher import stitch_table_records
from saenggibu_checker.whitelist import WhitelistMatcher


def default_config_dir() -> Path:
    return get_config_dir()


def load_default_whitelist() -> list[str]:
    return load_app_settings().whitelist_words


def load_default_forbidden_words() -> list[str]:
    return load_app_settings().all_forbidden_words()


def cleanup_stale_scan_temps() -> int:
    """Delete any leftover `saenggibu_scan_*` temporary folders in %TEMP% (student PII hygiene)."""
    removed = 0
    tmp_root = Path(tempfile.gettempdir())
    try:
        for cand in tmp_root.glob("saenggibu_scan_*"):
            if cand.is_dir():
                try:
                    shutil.rmtree(cand)
                    removed += 1
                except Exception:
                    pass
    except Exception:
        pass
    return removed


def _unique_output_path(base_dir: Path, stem: str, suffix: str) -> Path:
    cand = base_dir / f"{stem}{suffix}"
    if not cand.exists():
        return cand
    idx = 2
    while True:
        cand = base_dir / f"{stem}_{idx}{suffix}"
        if not cand.exists():
            return cand
        idx += 1


class LocalOnlyEngine:
    """Tier 3 Pure-Local Engine when Hancom Office is not installed (offline grammar + structural rules + XML Writer)."""

    def __init__(self) -> None:
        self.hwp_version = "미설치 (로컬 정밀 모드)"

    def all_tracked_pids(self) -> set[int]:
        return set()

    def __enter__(self) -> "LocalOnlyEngine":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass

    def close(self) -> None:
        pass

    def apply_selected_issues(
        self,
        working_hwpx: Path,
        issues: list,
        options: CheckOptions,
        progress_cb: ProgressCallback | None = None,
    ) -> list[str]:
        return apply_issues_to_hwpx_xml(working_hwpx, issues, options, progress_cb=progress_cb)


EngineLike = HancomSpellEngine | NoComHancomEngine | LocalOnlyEngine


def create_best_engine(options: CheckOptions | None = None) -> EngineLike:
    """Instantiate the best available engine tier for this PC (Tier 1 COM -> Tier 2 No-COM -> Tier 3 Local)."""
    opts = options or CheckOptions()
    info = detect_hancom_installation()
    rec_mode = str(info.get("recommended_engine_mode", EngineMode.LOCAL_ONLY.value))
    exe_path = str(info.get("exe_path", "") or "")
    prod_name = str(info.get("product_name", "") or "한컴오피스 한글")
    file_ver = str(info.get("file_version", "") or "")

    if rec_mode == EngineMode.COM.value:
        eng = HancomSpellEngine(stealth=opts.stealth_background)
        try:
            eng.start(stealth=opts.stealth_background)
            return eng
        except Exception:
            eng.close()
            if not opts.allow_nocom_fallback:
                raise
            if exe_path and Path(exe_path).exists():
                return NoComHancomEngine(
                    exe_path=exe_path,
                    product_name=prod_name,
                    file_version=file_ver,
                    stealth=opts.stealth_background,
                )
            return LocalOnlyEngine()

    if rec_mode == EngineMode.NOCOM_UIA.value and opts.allow_nocom_fallback and exe_path and Path(exe_path).exists():
        return NoComHancomEngine(
            exe_path=exe_path,
            product_name=prod_name,
            file_version=file_ver,
            stealth=opts.stealth_background,
        )

    if opts.allow_nocom_fallback:
        return LocalOnlyEngine()

    eng = HancomSpellEngine(stealth=opts.stealth_background)
    eng.start(stealth=opts.stealth_background)
    return eng


def _engine_mode_label(eng: EngineLike) -> str:
    if isinstance(eng, HancomSpellEngine):
        return "COM 고속 모드"
    if isinstance(eng, NoComHancomEngine):
        return "No-COM 호환 모드"
    return "로컬 정밀 모드"


def scan_document_pipeline(
    source_path: Path,
    options: CheckOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    engine: EngineLike | None = None,
) -> ScanResult:
    """Stage 1: Scan a .hwpx/.hwp document silently in background. Cleans temp copy automatically on error."""
    opts = options or CheckOptions()
    src = Path(source_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"입력 파일을 찾을 수 없습니다: {src}")
    ext = src.suffix.lower()
    if ext not in (".hwpx", ".hwp"):
        raise ValueError(f"지원하지 않는 파일 형식입니다 ({ext}). .hwpx 또는 .hwp 파일을 넣어주세요.")

    t0 = time.perf_counter()

    def emit(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    emit(2, "원본 파일 무결성 해시 기록 및 임시 분석 사본 준비 중...")
    src_hash = sha256_file(src)

    tmp_dir = Path(tempfile.mkdtemp(prefix="saenggibu_scan_"))
    scan_hwpx = tmp_dir / f"{src.stem}.hwpx"

    settings = load_app_settings()
    udic_info = detect_hancom_user_dictionaries()
    hancom_udic_notice = str(udic_info["summary"]) if udic_info.get("found") else ""

    def _run_with(eng: EngineLike) -> tuple[list, list, list, list, list, str, bool, str, int]:
        mode_label = _engine_mode_label(eng)
        pre_warnings: list[str] = []

        if ext == ".hwpx":
            shutil.copy2(src, scan_hwpx)
        else:
            if not isinstance(eng, HancomSpellEngine):
                raise RuntimeError(
                    "현재 PC는 한컴오피스 COM 오토메이션이 미등록 상태(호환 모드)여서 구버전 .hwp 파일을 자동 변환할 수 없습니다.\n"
                    "한글에서 해당 문서를 '.hwpx' 형식으로 [다른 이름으로 저장]한 뒤 넣어주시거나, "
                    "상단 [환경 진단/복구]에서 COM 연결을 복구해 주세요."
                )
            emit(6, ".hwp 파일을 백그라운드에서 .hwpx로 변환 중...")
            eng.convert_hwp_to_hwpx(src, scan_hwpx)

        emit(12, "나이스 표 구조 분석 · 비검사 영역(봉사/동아리명) 제외 · 페이지 잘림 연결 중...")
        if has_existing_track_changes(scan_hwpx):
            pre_warnings.append(
                "주의: 입력 파일에 이미 수정표시(변경 내용 추적)가 포함되어 있습니다. "
                "중복 표시를 피하려면 원본 파일로 점검하는 것을 권장합니다."
            )

        cell_records, auto_students = parse_hwpx_structure(
            scan_hwpx,
            exclude_volunteer_all=opts.exclude_volunteer_all,
            exclude_club_names=opts.exclude_club_names,
        )
        stitched_doc = stitch_table_records(
            cell_records,
            enabled=opts.merge_split_table_cells,
            exclude_volunteer=opts.exclude_volunteer_all,
            exclude_club_names=opts.exclude_club_names,
        )

        student_names_for_wl = auto_students if opts.auto_extract_student_names else []
        # Dictionary-free by default: only apply custom user word lists if explicitly passed or enabled!
        wl_words = (
            list(opts.whitelist_words)
            if opts.whitelist_words is not None
            else (list(settings.whitelist_words) if opts.use_custom_dictionaries else [])
        )
        eng_nouns = (
            list(opts.allowed_english_nouns)
            if opts.allowed_english_nouns is not None
            else list(settings.allowed_english_nouns)
        )
        units = (
            list(opts.allowed_units)
            if opts.allowed_units is not None
            else list(settings.allowed_units)
        )
        matcher = WhitelistMatcher(
            student_names=student_names_for_wl,
            custom_words=wl_words,
            allowed_english_nouns=eng_nouns,
            allowed_units=units,
        )

        local_rule_issues = []
        officer_records = []
        if opts.enable_local_rules:
            fw_words = (
                list(opts.forbidden_words)
                if opts.forbidden_words is not None
                else (settings.all_forbidden_words() if opts.use_custom_dictionaries else [])
            )
            neg_words = (
                list(opts.negative_behavior_words)
                if opts.negative_behavior_words is not None
                else (list(settings.negative_behavior_words) if opts.use_custom_dictionaries else [])
            )
            local_rule_issues, officer_records = run_comprehensive_review_rules(
                stitched_doc.logical_records,
                stitched_paragraphs=stitched_doc.staged_paragraphs,
                auto_student_names=auto_students,
                forbidden_words=fw_words,
                allowed_english_nouns=eng_nouns,
                allowed_units=units,
                negative_behavior_words=neg_words,
                school_level=opts.school_level,
                officer_separator_pref=opts.officer_separator_pref,
                exclude_volunteer_all=opts.exclude_volunteer_all,
                exclude_club_names=opts.exclude_club_names,
                check_nominal_ending=opts.check_nominal_ending,
                check_english_limit=opts.check_english_limit,
                check_special_chars=opts.check_special_chars,
                check_negative_behavior=opts.check_negative_behavior,
                check_forbidden_words=opts.check_forbidden_words,
                check_officer_records=opts.check_officer_records,
                check_cross_student_names=opts.check_cross_student_names,
                check_byte_limit=opts.check_byte_limit,
                check_duplicates=opts.check_duplicates,
                check_punctuation_integrity=opts.check_punctuation_integrity,
            )

        if isinstance(eng, HancomSpellEngine):
            spell_issues, engine_warnings, was_cancelled = eng.scan_document(
                hwpx_path=scan_hwpx,
                options=opts,
                whitelist=matcher,
                cell_records=cell_records,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                stitched_paragraphs=stitched_doc.staged_paragraphs,
            )
        elif isinstance(eng, NoComHancomEngine):
            spell_issues, engine_warnings, was_cancelled = eng.scan_stitched_document(
                staged_paragraphs=stitched_doc.staged_paragraphs,
                cell_records=cell_records,
                options=opts,
                whitelist=matcher,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )
        else:
            emit(55, "한컴 미설치 환경: 오프라인 조사·문법·연속공백·임원기간 및 기재요령 정밀 점검 중...")
            extra_spacing = detect_extra_obvious_spacing_issues(
                cell_records,
                existing_issues=[],
                start_index=0,
                stitched_paragraphs=stitched_doc.staged_paragraphs,
                exclude_volunteer=opts.exclude_volunteer_all,
                exclude_club_names=opts.exclude_club_names,
            )
            local_grammar = detect_local_korean_grammar_issues(
                cell_records,
                extra_spacing,
                start_index=len(extra_spacing),
                stitched_paragraphs=stitched_doc.staged_paragraphs,
                whitelist=matcher,
                enable_grammar_checks=opts.check_korean_grammar_local,
                enable_punctuation_checks=opts.check_punctuation_integrity,
            )
            spell_issues = deduplicate_stage1_issues(extra_spacing + local_grammar)
            engine_warnings = [
                "한컴오피스가 설치되지 않아 로컬 정밀 모드(조사 호응·빈발 오타·연속 공백·임원 기간·구조 기재요령)로 점검했습니다."
            ]
            was_cancelled = False

        return (
            auto_students,
            local_rule_issues,
            officer_records,
            spell_issues,
            pre_warnings + engine_warnings,
            eng.hwp_version,
            was_cancelled,
            mode_label,
            stitched_doc.stitched_cell_count,
        )

    try:
        if engine is not None:
            (
                auto_students,
                local_rule_issues,
                officer_records,
                spell_issues,
                engine_warnings,
                hwp_version,
                was_cancelled,
                mode_label,
                stitched_cnt,
            ) = _run_with(engine)
        else:
            own_eng = create_best_engine(opts)
            try:
                (
                    auto_students,
                    local_rule_issues,
                    officer_records,
                    spell_issues,
                    engine_warnings,
                    hwp_version,
                    was_cancelled,
                    mode_label,
                    stitched_cnt,
                ) = _run_with(own_eng)
            finally:
                own_eng.close()
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    emit(100, "분석 완료 — 검토 화면에서 적용할 항목을 선택하세요.")
    return ScanResult(
        source_path=src,
        working_hwpx_path=scan_hwpx,
        source_sha256=src_hash,
        hwp_version=hwp_version,
        spacing_policy=opts.spacing_policy,
        auto_student_names=auto_students,
        spell_issues=spell_issues,
        local_rule_issues=local_rule_issues,
        officer_records=officer_records,
        elapsed_sec=time.perf_counter() - t0,
        warnings=engine_warnings,
        cancelled=was_cancelled,
        engine_mode=mode_label,
        stitched_cell_count=stitched_cnt,
        hancom_user_dict_notice=hancom_udic_notice,
    )


def apply_scan_result(
    scan: ScanResult,
    options: CheckOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    engine: EngineLike | None = None,
) -> CheckResult:
    """Stage 2: Apply ONLY teacher-checked spell & rule items to a fresh output copy."""
    opts = options or CheckOptions()
    t0 = time.perf_counter()

    def emit(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    out_dir = Path(opts.output_dir).resolve() if opts.output_dir else scan.source_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    out_hwpx = _unique_output_path(out_dir, f"{scan.source_path.stem}_수정표시", ".hwpx")

    shutil.copy2(scan.working_hwpx_path, out_hwpx)
    warnings = list(scan.warnings)

    if engine is not None:
        warnings.extend(
            engine.apply_selected_issues(
                working_hwpx=out_hwpx,
                issues=scan.spell_issues,
                options=opts,
                progress_cb=progress_cb,
            )
        )
    elif scan.engine_mode in ("No-COM 호환 모드", "로컬 정밀 모드", "로컬 규칙 모드"):
        warnings.extend(
            apply_issues_to_hwpx_xml(
                working_hwpx=out_hwpx,
                issues=scan.spell_issues,
                options=opts,
                progress_cb=progress_cb,
            )
        )
    else:
        own_eng = create_best_engine(opts)
        try:
            warnings.extend(
                own_eng.apply_selected_issues(
                    working_hwpx=out_hwpx,
                    issues=scan.spell_issues,
                    options=opts,
                    progress_cb=progress_cb,
                )
            )
        finally:
            own_eng.close()

    # Apply checked NEIS guideline / officer / structural issues as Highlight+Memo (zero text mutation!)
    if opts.apply_selected_rule_issues and scan.local_rule_issues:
        warnings.extend(
            apply_rule_issues_to_hwpx_xml(
                working_hwpx=out_hwpx,
                rule_issues=scan.local_rule_issues,
                progress_cb=progress_cb,
            )
        )
    elif scan.local_rule_issues:
        from saenggibu_checker.models import IssueAction

        for r in scan.local_rule_issues:
            r.action = IssueAction.USER_SKIPPED

    emit(95, "결과 HWPX 무결성(ZIP/XML) 고속 검증 중...")
    if not verify_hwpx_integrity_fast(out_hwpx):
        warnings.append("결과 HWPX 구조 검증에서 경고가 발생했습니다. 한글에서 직접 확인해 주세요.")

    src_hash_after = sha256_file(scan.source_path)
    if scan.source_sha256 != src_hash_after:
        warnings.append("치명 경고: 원본 파일 해시가 실행 전후로 달라졌습니다!")

    result = CheckResult(
        source_path=scan.source_path,
        output_hwpx_path=out_hwpx,
        source_sha256_before=scan.source_sha256,
        source_sha256_after=src_hash_after,
        hwp_version=scan.hwp_version,
        mark_mode=opts.mark_mode,
        spacing_policy=opts.spacing_policy,
        auto_student_names=scan.auto_student_names,
        spell_issues=scan.spell_issues,
        local_rule_issues=scan.local_rule_issues,
        officer_records=scan.officer_records,
        elapsed_sec=scan.elapsed_sec + (time.perf_counter() - t0),
        warnings=warnings,
        cancelled=scan.cancelled,
        engine_mode=scan.engine_mode,
        stitched_cell_count=scan.stitched_cell_count,
        hancom_user_dict_notice=scan.hancom_user_dict_notice,
    )

    if opts.generate_xlsx_report:
        emit(98, "엑셀(.xlsx) 요약 리포트 생성 중...")
        try:
            result.xlsx_report_path = generate_xlsx_report(
                result, out_hwpx.with_name(f"{out_hwpx.stem}_리포트.xlsx")
            )
        except Exception as exc:
            warnings.append(f"엑셀 리포트 생성 중 오류가 발생했습니다 (수정표시 HWPX는 정상 저장됨): {exc}")
            result.warnings = warnings

    emit(100, "수정표시 결과 파일 생성 완료!")
    return result


def cleanup_scan_temp(scan: ScanResult) -> None:
    try:
        parent = scan.working_hwpx_path.parent
        if parent.exists() and parent.name.startswith("saenggibu_scan_"):
            shutil.rmtree(parent, ignore_errors=True)
    except Exception:
        pass


def run_check_pipeline(
    source_path: Path,
    options: CheckOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    engine: EngineLike | None = None,
) -> CheckResult:
    """One-shot Stage 1 + Stage 2 sharing a SINGLE engine instance."""
    opts = options or CheckOptions()

    def scan_cb(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(int(pct * 0.65), msg)

    def apply_cb(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(65 + int(pct * 0.35), msg)

    def _exec(eng: EngineLike) -> CheckResult:
        scan = scan_document_pipeline(
            source_path=source_path,
            options=opts,
            progress_cb=scan_cb,
            cancel_event=cancel_event,
            engine=eng,
        )
        try:
            return apply_scan_result(scan, options=opts, progress_cb=apply_cb, engine=eng)
        finally:
            cleanup_scan_temp(scan)

    if engine is not None:
        return _exec(engine)
    own_eng = create_best_engine(opts)
    try:
        return _exec(own_eng)
    finally:
        own_eng.close()
