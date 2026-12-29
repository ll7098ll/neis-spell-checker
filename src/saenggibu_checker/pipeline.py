"""2-Stage High-Speed Offline School-Record Pipeline with reusable Hancom engine pooling & zero temp-file leaks."""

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
    run_local_rules,
)
from saenggibu_checker.models import (
    CheckOptions,
    CheckResult,
    ProgressCallback,
    ScanResult,
)
from saenggibu_checker.paths import get_config_dir
from saenggibu_checker.reporter import generate_xlsx_report
from saenggibu_checker.security import sha256_file
from saenggibu_checker.settings import load_app_settings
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


def scan_document_pipeline(
    source_path: Path,
    options: CheckOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    engine: HancomSpellEngine | None = None,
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

    def _run_with(eng: HancomSpellEngine) -> tuple[list, list, list, list, str, bool]:
        if ext == ".hwpx":
            shutil.copy2(src, scan_hwpx)
        else:
            emit(6, ".hwp 파일을 백그라운드에서 .hwpx로 변환 중...")
            eng.convert_hwp_to_hwpx(src, scan_hwpx)

        emit(12, "나이스 표 구조 분석 및 학생 이름·기재요령 점검 중...")
        pre_warnings: list[str] = []
        if has_existing_track_changes(scan_hwpx):
            pre_warnings.append(
                "주의: 입력 파일에 이미 수정표시(변경 내용 추적)가 포함되어 있습니다. "
                "중복 표시를 피하려면 원본 파일로 점검하는 것을 권장합니다."
            )
        cell_records, auto_students = parse_hwpx_structure(scan_hwpx)

        student_names_for_wl = auto_students if opts.auto_extract_student_names else []
        wl_words = (
            list(opts.whitelist_words)
            if opts.whitelist_words is not None
            else list(settings.whitelist_words)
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
        if opts.enable_local_rules:
            fw_words = (
                list(opts.forbidden_words)
                if opts.forbidden_words is not None
                else settings.all_forbidden_words()
            )
            neg_words = (
                list(opts.negative_behavior_words)
                if opts.negative_behavior_words is not None
                else list(settings.negative_behavior_words)
            )
            local_rule_issues = run_local_rules(
                cell_records,
                forbidden_words=fw_words,
                allowed_english_nouns=eng_nouns,
                allowed_units=units,
                negative_behavior_words=neg_words,
                check_nominal_ending=opts.check_nominal_ending,
                check_english_limit=opts.check_english_limit,
                check_special_chars=opts.check_special_chars,
                check_negative_behavior=opts.check_negative_behavior,
                check_forbidden_words=opts.check_forbidden_words,
            )

        spell_issues, engine_warnings, was_cancelled = eng.scan_document(
            hwpx_path=scan_hwpx,
            options=opts,
            whitelist=matcher,
            cell_records=cell_records,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        return (
            auto_students,
            local_rule_issues,
            spell_issues,
            pre_warnings + engine_warnings,
            eng.hwp_version,
            was_cancelled,
        )

    try:
        if engine is not None:
            auto_students, local_rule_issues, spell_issues, engine_warnings, hwp_version, was_cancelled = _run_with(engine)
        else:
            with HancomSpellEngine(stealth=opts.stealth_background) as own_eng:
                auto_students, local_rule_issues, spell_issues, engine_warnings, hwp_version, was_cancelled = _run_with(own_eng)
    except BaseException:
        # Zero student PII leftover in %TEMP% on any failure or interrupt!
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
        elapsed_sec=time.perf_counter() - t0,
        warnings=engine_warnings,
        cancelled=was_cancelled,
    )


def apply_scan_result(
    scan: ScanResult,
    options: CheckOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    engine: HancomSpellEngine | None = None,
) -> CheckResult:
    """Stage 2: Apply ONLY teacher-checked items to a fresh output copy. Reuses `engine` if supplied."""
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
    else:
        with HancomSpellEngine(stealth=opts.stealth_background) as own_eng:
            warnings.extend(
                own_eng.apply_selected_issues(
                    working_hwpx=out_hwpx,
                    issues=scan.spell_issues,
                    options=opts,
                    progress_cb=progress_cb,
                )
            )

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
        elapsed_sec=scan.elapsed_sec + (time.perf_counter() - t0),
        warnings=warnings,
        cancelled=scan.cancelled,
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
    engine: HancomSpellEngine | None = None,
) -> CheckResult:
    """One-shot Stage 1 + Stage 2 sharing a SINGLE Hancom engine instance (zero restart overhead!)."""
    opts = options or CheckOptions()

    def scan_cb(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(int(pct * 0.65), msg)

    def apply_cb(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(65 + int(pct * 0.35), msg)

    def _exec(eng: HancomSpellEngine) -> CheckResult:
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
    with HancomSpellEngine(stealth=opts.stealth_background) as own_eng:
        return _exec(own_eng)
