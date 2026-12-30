"""2-Stage High-Speed Offline School-Record Pipeline with 3-Tier Hancom Engine, Page-Split Stitching & Dictionary-Free Review.

Execution Tiers (automatically selected per PC):
- Tier 1 (`COM 고속 모드`): Hancom Office COM Automation (2014 VP / NEO / 2018 / 2020 / 2022 / 2024) + Local Grammar Guard
- Tier 2 (`No-COM 호환 모드`): Direct Hwp.exe + F8 UIA + Local Grammar Guard + Pure OWPML XML Writer
- Tier 3 (`로컬 정밀 모드`): Offline Korean Grammar/Josa/Typo + Officer Verifier + Structural NEIS Rules + XML Writer
"""

from __future__ import annotations

import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from typing import BinaryIO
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
    apply_review_to_hwpx_xml,
)
from saenggibu_checker.korean_checker import detect_local_korean_grammar_issues
from saenggibu_checker.models import (
    CheckOptions,
    CheckResult,
    EngineMode,
    IssueAction,
    ProgressCallback,
    ScanResult,
)
from saenggibu_checker.nocom_engine import NoComHancomEngine
from saenggibu_checker.paths import get_config_dir
from saenggibu_checker.record_checks import check_structured_records
from .private_checks import private_findings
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


_sessions: dict[Path, BinaryIO] = {}
_session_lock = threading.Lock()


def _lock_owner(fp: BinaryIO) -> None:
    fp.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _new_session() -> Path:
    path = Path(tempfile.mkdtemp(prefix="saenggibu_scan_v2_"))
    marker = path / ".owner"
    try:
        with _session_lock:
            fp = marker.open("x+b")
            try:
                _lock_owner(fp)
                fp.write(path.name.encode("ascii"))
                fp.flush()
                _sessions[path] = fp
            except BaseException:
                fp.close()
                raise
    except BaseException:
        shutil.rmtree(path, ignore_errors=True)
        raise
    return path


def _release_session(path: Path) -> None:
    with _session_lock:
        fp = _sessions.pop(path, None)
        if fp is not None:
            fp.close()
            shutil.rmtree(path, ignore_errors=True)


def cleanup_stale_scan_temps() -> int:
    """Reclaim abandoned sessions only if their ownership lock can be acquired."""
    removed = 0
    root = Path(tempfile.gettempdir()).resolve()
    with _session_lock:
        for path in root.glob("saenggibu_scan_v2_*"):
            try:
                if path in _sessions or not path.is_dir() or path.resolve() != path:
                    continue
                marker = path / ".owner"
                if marker.is_symlink() or not marker.is_file():
                    continue
                with marker.open("r+b") as fp:
                    _lock_owner(fp)
                    if fp.read(128) != path.name.encode("ascii"):
                        continue
                shutil.rmtree(path)
                removed += 1
            except (OSError, UnicodeError):
                continue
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

    def new_com():
        if opts.stealth_background:
            from .isolated_hancom import IsolatedHancomEngine
            return IsolatedHancomEngine()
        return HancomSpellEngine(stealth=False)

    compatibility = NoComHancomEngine
    if opts.stealth_background:
        from .isolated_hancom import IsolatedNoComEngine
        compatibility = IsolatedNoComEngine

    if rec_mode == EngineMode.COM.value:
        eng = new_com()
        try:
            eng.start(stealth=opts.stealth_background)
            return eng
        except Exception:
            eng.close()
            if not opts.allow_nocom_fallback:
                raise
            if exe_path and Path(exe_path).exists():
                return compatibility(
                    exe_path=exe_path,
                    product_name=prod_name,
                    file_version=file_ver,
                    stealth=opts.stealth_background,
                )
            return LocalOnlyEngine()

    if rec_mode == EngineMode.NOCOM_UIA.value and opts.allow_nocom_fallback and exe_path and Path(exe_path).exists():
        return compatibility(
            exe_path=exe_path,
            product_name=prod_name,
            file_version=file_ver,
            stealth=opts.stealth_background,
        )

    if opts.allow_nocom_fallback:
        return LocalOnlyEngine()

    eng = new_com()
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
    opts = deepcopy(options or CheckOptions())
    src = Path(source_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"입력 파일을 찾을 수 없습니다: {src}")
    ext = src.suffix.lower()
    read_only = ext in (".xlsx", ".xlsm", ".pdf")
    if not read_only and ext not in (".hwpx", ".hwp"):
        raise ValueError(f"지원하지 않는 파일 형식입니다 ({ext}). HWPX, HWP, XLSX, XLSM, PDF를 지원합니다.")

    t0 = time.perf_counter()

    def emit(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    emit(2, "원본 파일 무결성 해시 기록 및 임시 분석 사본 준비 중...")
    src_hash = sha256_file(src)

    settings = load_app_settings()
    udic_info = detect_hancom_user_dictionaries()
    hancom_udic_notice = str(udic_info["summary"]) if udic_info.get("found") else ""

    tmp_dir = _new_session()
    scan_hwpx = tmp_dir / ("inspection" + (ext if read_only else ".hwpx"))

    def _run_with(eng: EngineLike) -> ScanResult:
        mode_label = _engine_mode_label(eng)
        pre_warnings: list[str] = []

        if ext == ".hwpx" or read_only:
            shutil.copyfile(src, scan_hwpx)
            if sha256_file(scan_hwpx) != src_hash:
                raise RuntimeError("분석 중 원본이 변경되었습니다. 다시 분석해 주세요.")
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
        has_changes = not read_only and has_existing_track_changes(scan_hwpx)
        if has_changes:
            pre_warnings.append("이미 수정표시가 있는 파일은 검토만 가능합니다. 원본을 다시 분석해 주세요.")

        if read_only:
            from saenggibu_checker.read_only_inputs import parse_read_only

            cell_records, auto_students = parse_read_only(scan_hwpx, opts, pre_warnings)
        else:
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

        if opts.school_level != "elementary" and any(
            r.column_role == "메타" and r.text.strip().endswith("초등학교") for r in cell_records
        ):
            pre_warnings.append("초등학교 표지가 감지됐습니다. 1단계 학교급이 초등학교인지 확인하고 다시 분석하세요.")
        if not stitched_doc.staged_paragraphs:
            pre_warnings.append("판독한 서술 문단이 없습니다. 자료의 양식과 검사 제외 설정을 확인하세요.")
        if not auto_students and any(r.table_index is not None and r.column_role != "메타" for r in cell_records):
            pre_warnings.append("학생 명단을 인식하지 못해 학생 간 대조가 제한됩니다.")
        unknown = {r.field_key for r in cell_records if r.field_state == "uncertain" and not r.is_system_cell}
        if unknown and ext != ".pdf":
            pre_warnings.append(f"학생 귀속이 불명확한 셀 {len(unknown)}개는 검토 전용으로 남겼습니다.")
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

        def local_rules():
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
                    school_year=opts.school_year,
                    check_missing=opts.check_missing,
                    check_extended_duplicates=opts.check_extended_duplicates,
                    check_near_duplicates=opts.check_near_duplicates,
                    check_additional_rules=opts.check_additional_rules,
                    allowed_organizations=opts.allowed_organizations,
                    check_paste_traces=opts.check_paste_traces,
                    disabled_rules=opts.disabled_rules,
                    check_perspective=opts.check_perspective,
                    check_calendar=opts.check_calendar,
                    check_club_records=opts.check_club_records,
                    year_end=opts.year_end,
                    custom_char_limits=opts.custom_char_limits,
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

                local_rule_issues.extend(check_structured_records(cell_records, opts, pre_warnings))
                local_rule_issues.extend(private_findings(cell_records, opts))
                local_rule_issues = [item for item in local_rule_issues if item.rule_id not in opts.disabled_rules]
                if "cc-officer" in opts.disabled_rules:
                    officer_records = []
            return local_rule_issues, officer_records

        def hancom_scan():
            if cancel_event and cancel_event.is_set():
                return [], [], True
            if isinstance(eng, HancomSpellEngine):
                return eng.scan_document(
                    hwpx_path=scan_hwpx,
                    options=opts,
                    whitelist=matcher,
                    cell_records=cell_records,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                    stitched_paragraphs=stitched_doc.staged_paragraphs,
                )
            if isinstance(eng, NoComHancomEngine):
                return eng.scan_stitched_document(
                    staged_paragraphs=stitched_doc.staged_paragraphs,
                    cell_records=cell_records,
                    options=opts,
                    whitelist=matcher,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                )
            raise TypeError("지원하지 않는 한글 검사 방식입니다.")

        if cancel_event and cancel_event.is_set():
            local_rule_issues, officer_records = [], []
            spell_issues, engine_warnings, was_cancelled = [], [], True
        elif isinstance(eng, (HancomSpellEngine, NoComHancomEngine)):
            # COM must remain on its original thread. Only CPU-side checks
            # read the parsed records in the background, never the live UI.
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="record-rules") as pool:
                pending = pool.submit(local_rules)
                spell_issues, engine_warnings, was_cancelled = hancom_scan()
                local_rule_issues, officer_records = pending.result()
        else:
            local_rule_issues, officer_records = local_rules()
            emit(55, "오프라인 조사·문법·연속공백·임원기간 및 기재요령 정밀 점검 중...")
            extra_spacing = detect_extra_obvious_spacing_issues(
                cell_records,
                existing_issues=[],
                start_index=0,
                stitched_paragraphs=stitched_doc.staged_paragraphs,
                exclude_volunteer=opts.exclude_volunteer_all,
                disabled_rules=opts.disabled_rules,
                exclude_club_names=opts.exclude_club_names,
            )
            local_grammar = detect_local_korean_grammar_issues(
                cell_records,
                extra_spacing,
                start_index=len(extra_spacing),
                stitched_paragraphs=stitched_doc.staged_paragraphs,
                whitelist=matcher,
                school_corrections=opts.school_corrections,
                disabled_rules=opts.disabled_rules,
                enable_grammar_checks=opts.check_korean_grammar_local,
                enable_punctuation_checks=opts.check_punctuation_integrity,
            )
            spell_issues = deduplicate_stage1_issues(extra_spacing + local_grammar)
            engine_warnings = [
                "한글 맞춤법 검사를 사용하지 않고 로컬 검사로 점검했습니다."
            ]
            was_cancelled = False

        staged = stitched_doc.staged_paragraphs
        spell_issues = [item for item in spell_issues if item.rule_id not in opts.disabled_rules]
        for i, issue in enumerate(spell_issues, 1):
            issue.index = i
            issue.issue_id = f"S{i:05d}"
            if 0 <= issue.staged_para_idx < len(staged):
                record = staged[issue.staged_para_idx].primary_record
                issue.student_key = record.student_key
                issue.field_key = record.field_key
        for i, issue in enumerate(local_rule_issues, 1):
            issue.issue_id = f"R{i:05d}"
        reason = ""
        if read_only:
            reason = f"{ext[1:].upper()}는 원문 검토 및 Excel 보고서만 지원합니다."
        elif has_changes:
            reason = "기존 수정표시 보호를 위해 검토 전용으로 열었습니다."
        elif not staged:
            reason = "판독 가능한 서술 문단이 없어 문서 반영을 생략했습니다."
        for issue in (*spell_issues, *local_rule_issues):
            if issue.field_key in unknown:
                issue.apply_reason = "학생을 확정할 수 없는 행입니다."
                issue.review_only = True
            if issue.para_uid < 0 and not issue.segment_targets:
                issue.review_only = True
                issue.apply_reason = issue.apply_reason or "원문 위치가 없는 검토 항목입니다."
            if reason or issue.review_only:
                issue.selected = False
                issue.review_only = True
                if reason:
                    issue.apply_reason = issue.apply_reason or reason
        was_cancelled = was_cancelled or bool(cancel_event and cancel_event.is_set())
        scope = [
            f"학생 식별 {len({r.student_key for r in cell_records if r.student_key and r.field_state != 'uncertain'})}명"
            if auto_students else "학생 명단 없음 · 학생 간 비교 제외",
            f"서술 문단 {len(staged)}개",
            "봉사 서술 제외" if opts.exclude_volunteer_all else "봉사 서술 포함",
            "동아리명 제외" if opts.exclude_club_names else "동아리명 포함",
            "학년말 마감 후" if opts.year_end else "작성 중",
        ]
        if opts.disabled_rules:
            scope.append("제외한 세부 규칙 " + ", ".join(sorted(set(opts.disabled_rules))))
        if opts.school_corrections and opts.check_korean_grammar_local and "typo-user" not in opts.disabled_rules:
            scope.append(f"학교 교정어 {len(opts.school_corrections)}건")
        if opts.enable_local_rules and opts.check_duplicates:
            if opts.check_extended_duplicates and "dup-peer-extra" not in opts.disabled_rules:
                scope.append("짧은 문장·4명 이상 중복 포함")
            if opts.check_near_duplicates and "dup-near" not in opts.disabled_rules:
                scope.append("유사 표현 추가 비교")
        if opts.enable_local_rules and opts.check_paste_traces:
            scope.append("복사·붙여넣기 흔적 확인")
        if not opts.enable_local_rules:
            scope.append("기재요령 검사 꺼짐")
        elif opts.school_level == "elementary" and opts.school_year == 2026:
            if opts.min_school_days and opts.year_end and opts.check_attendance and "att-days" not in opts.disabled_rules:
                scope.append(f"최소 수업일수 {opts.min_school_days}일")
            for label, enabled in (("민감 기재", opts.check_private_records), ("출결", opts.check_attendance), ("봉사 실적", opts.check_volunteer_records),
                                   ("동아리 유형", opts.check_club_records)):
                scope.append(f"{label} 검사 {'켜짐' if enabled else '꺼짐'}")
        elif opts.check_attendance or opts.check_volunteer_records or opts.check_club_records:
            pre_warnings.append("출결·봉사 실적·동아리 유형 추가 검사는 2026학년도 초등 기준에서만 지원됩니다.")
        emit(100, "분석 취소" if was_cancelled else "분석 완료 — 검토 화면에서 적용할 항목을 선택하세요.")
        return ScanResult(
            source_path=src, working_hwpx_path=scan_hwpx, source_sha256=src_hash,
            working_sha256=sha256_file(scan_hwpx), hwp_version=eng.hwp_version,
            spacing_policy=opts.spacing_policy, auto_student_names=auto_students,
            spell_issues=spell_issues, local_rule_issues=local_rule_issues,
            officer_records=officer_records, elapsed_sec=time.perf_counter() - t0,
            warnings=pre_warnings + engine_warnings, cancelled=was_cancelled,
            engine_mode=mode_label, stitched_cell_count=stitched_doc.stitched_cell_count,
            hancom_user_dict_notice=hancom_udic_notice, staged_paragraphs=staged,
            records=stitched_doc.logical_records, school_level=opts.school_level, school_year=opts.school_year,
            inspection_scope=scope, options_snapshot=opts,
            read_only_reason=reason,
        )

    try:
        if read_only:
            return _run_with(LocalOnlyEngine())
        if engine is not None:
            return _run_with(engine)
        own_eng = create_best_engine(opts)
        try:
            return _run_with(own_eng)
        finally:
            own_eng.close()
    except BaseException:
        _release_session(tmp_dir)
        raise


def _claim_output(temp: Path, target: Path) -> None:
    """Publish to this exact name or fail without modifying a competing result."""
    if os.name == "nt":
        temp.rename(target)  # Windows refuses to overwrite an existing target.
    else:
        os.link(temp, target)


def _publish(temp: Path, folder: Path, stem: str, suffix: str) -> Path:
    """Atomically claim a new name. Never overwrite another job's result."""
    while True:
        target = _unique_output_path(folder, stem, suffix)
        try:
            _claim_output(temp, target)
            return target
        except FileExistsError:
            continue


def apply_scan_result(
    scan: ScanResult,
    options: CheckOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    engine: EngineLike | None = None,
    cancel_event: threading.Event | None = None,
) -> CheckResult:
    """Apply one immutable plan to a private copy, publish only verified output."""
    opts = deepcopy(options or scan.options_snapshot or CheckOptions())
    t0 = time.perf_counter()

    def guard() -> None:
        if scan.cancelled or (cancel_event is not None and cancel_event.is_set()):
            raise InterruptedError("사용자가 작업을 취소했습니다.")

    def emit(pct: int, msg: str) -> None:
        guard()
        if progress_cb:
            progress_cb(pct, msg)
        guard()

    guard()
    if scan.read_only_reason:
        raise ValueError(scan.read_only_reason)
    if sha256_file(scan.source_path) != scan.source_sha256:
        raise ValueError("분석 후 원본이 변경되었습니다. 다시 분석해 주세요.")
    out_dir = Path(opts.output_dir).resolve() if opts.output_dir else scan.source_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    warnings = list(scan.warnings)
    spells, rules = deepcopy(scan.spell_issues), deepcopy(scan.local_rule_issues)
    with tempfile.TemporaryDirectory(prefix=".neis-output-", dir=out_dir) as td:
        staged = Path(td) / "result.hwpx"
        shutil.copyfile(scan.working_hwpx_path, staged)
        if scan.working_sha256 and sha256_file(staged) != scan.working_sha256:
            raise ValueError("분석 사본이 변경되었습니다. 다시 분석해 주세요.")
        warnings.extend(apply_review_to_hwpx_xml(staged, spells, rules, opts, progress_cb=emit))
        emit(95, "선택한 원문 위치 및 HWPX 구조 검증 중...")
        if not verify_hwpx_integrity_fast(staged):
            raise ValueError("결과 HWPX 구조 검증에 실패하여 저장을 중단했습니다.")
        pending = [x for x in (*spells, *rules) if x.selected and x.action == IssueAction.PENDING]
        if pending:
            raise RuntimeError(f"선택 {len(pending)}건의 처리 결과를 확인할 수 없습니다.")
        held = sum(x.selected and x.action == IssueAction.REPORT_ONLY for x in (*spells, *rules))
        if held:
            warnings.append(f"선택한 항목 중 {held}건이 보류되었습니다. 상세 사유를 확인하세요.")

        result = CheckResult(
            source_path=scan.source_path,
            output_hwpx_path=None,
            source_sha256_before=scan.source_sha256,
            source_sha256_after=scan.source_sha256,
            hwp_version=scan.hwp_version,
            mark_mode=opts.mark_mode,
            spacing_policy=scan.spacing_policy,
            auto_student_names=scan.auto_student_names,
            spell_issues=spells,
            local_rule_issues=rules,
            records=scan.records,
            inspection_scope=scan.inspection_scope,
            school_level=scan.school_level,
            school_year=scan.school_year,
            officer_records=scan.officer_records,
            elapsed_sec=scan.elapsed_sec + (time.perf_counter() - t0),
            warnings=warnings,
            cancelled=scan.cancelled,
            engine_mode=scan.engine_mode,
            stitched_cell_count=scan.stitched_cell_count,
            hancom_user_dict_notice=scan.hancom_user_dict_notice,
        )

        # Keep both files private through report generation. Cancellation or
        # a source edit during this phase must not publish a partial result.
        stem = f"{scan.source_path.stem}_수정표시"
        while True:
            guard()
            target = _unique_output_path(out_dir, stem, ".hwpx")
            result.output_hwpx_path = target
            report = None
            report_error = ""
            if opts.generate_xlsx_report:
                emit(98, "엑셀(.xlsx) 요약 리포트 생성 중...")
                try:
                    report = generate_xlsx_report(result, Path(td) / "report.xlsx", guard=guard)
                except InterruptedError:
                    raise
                except Exception as exc:
                    report_error = str(exc) or type(exc).__name__
            guard()
            result.source_sha256_after = sha256_file(scan.source_path)
            if not result.source_integrity_ok:
                raise ValueError("저장 중 원본이 변경되어 결과를 확정하지 않았습니다.")
            guard()
            try:
                _claim_output(staged, target)
            except FileExistsError:
                # The workbook summary includes the actual output path.
                continue
            break
        if report is not None:
            try:
                result.xlsx_report_path = _publish(report, out_dir, f"{target.stem}_리포트", ".xlsx")
            except Exception as exc:
                report_error = str(exc) or type(exc).__name__
        if report_error:
            warnings.append(f"엑셀 리포트 생성 실패 (HWPX는 저장됨) — {report_error}")

    for old, new in zip((*scan.spell_issues, *scan.local_rule_issues), (*spells, *rules)):
        old.action, old.apply_reason = new.action, new.apply_reason
        if hasattr(old, "memo_attached"):
            old.memo_attached = new.memo_attached
    result.elapsed_sec = scan.elapsed_sec + (time.perf_counter() - t0)
    if progress_cb:
        progress_cb(100, "저장 완료 · 보류 항목 확인 필요" if held else "수정표시 결과 파일 생성 완료!")
    return result


def cleanup_scan_temp(scan: ScanResult) -> None:
    _release_session(scan.working_hwpx_path.parent)


def run_check_pipeline(
    source_path: Path,
    options: CheckOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    engine: EngineLike | None = None,
) -> CheckResult:
    """One-shot review with HWPX output, or an Excel-only report on read-only input."""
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
            if scan.read_only_reason:
                from saenggibu_checker.reporter import make_review_result, export_review_report
                def guard() -> None:
                    if scan.cancelled or (cancel_event and cancel_event.is_set()):
                        raise InterruptedError("사용자가 작업을 취소했습니다.")

                guard()
                res = make_review_result(scan, scan.spell_issues, scan.local_rule_issues, scan.officer_records)
                if opts.generate_xlsx_report:
                    path = (opts.output_dir or scan.source_path.parent) / f"{scan.source_path.stem}_검토_리포트.xlsx"
                    res.xlsx_report_path = export_review_report(
                        scan, path, scan.spell_issues, scan.local_rule_issues, scan.officer_records, guard=guard
                    )
                if progress_cb:
                    progress_cb(100, "검토 전용 점검 완료")
                return res
            return apply_scan_result(scan, options=opts, progress_cb=apply_cb, engine=eng, cancel_event=cancel_event)
        finally:
            cleanup_scan_temp(scan)

    if Path(source_path).suffix.lower() in (".pdf", ".xlsx", ".xlsm"):
        return _exec(LocalOnlyEngine())
    if engine is not None:
        return _exec(engine)
    own_eng = create_best_engine(opts)
    try:
        return _exec(own_eng)
    finally:
        own_eng.close()
