"""Command-line interface for saenggibu-checker (check / doctor) — for development & batch automation."""

from __future__ import annotations

import argparse
from pathlib import Path

from saenggibu_checker.korean_checker import get_kiwi
from saenggibu_checker.models import CheckOptions, MarkMode, SpacingPolicy
from saenggibu_checker.pipeline import LocalOnlyEngine, create_best_engine, run_check_pipeline
from saenggibu_checker.security import detect_hancom_installation
from saenggibu_checker.settings import load_app_settings
from saenggibu_checker.whitelist import load_word_list_file


def _cmd_doctor() -> int:
    info = detect_hancom_installation()
    cfg = load_app_settings()
    kiwi_ok = get_kiwi() is not None
    print("=== 학교생활기록부 오탈자 점검기 환경 진단 (100% 오프라인 · 탈사용자사전) ===")
    print(f"  종합 상태                  : {info['status']} — {info['summary']}")
    print(f"  감지된 한컴오피스          : {info['product_name'] or '미설치'} ({info['file_version'] or '-'})")
    print(f"  Hwp.exe 경로               : {info['exe_path'] or '-'}")
    print(f"  COM 자동화 등록 여부       : {'OK' if info['com_registered'] else '미등록'} ({info['prog_id'] or '-'} / {info['clsid'] or '-'})")
    print(f"  추천 실행 모드             : {info['recommended_engine_mode']}")
    print(f"  한컴 PC 사용자 사전 진단   : {info.get('user_dict_summary', '-')}")
    print(f"  오프라인 형태소 엔진(Kiwi) : {'활성 (조사·문법 독립 보완 ON)' if kiwi_ok else '미설치 (규칙 폴백)'}")
    if info.get("legacy_conflict_dirs"):
        print(f"  구버전 잔여 폴더 감지      : {', '.join(info['legacy_conflict_dirs'])}")
    print(f"  보안 모듈 상태             : {'OK' if info['security_module_ok'] else 'WARN'} ({info['security_module_detail']})")
    print(f"  일람표 잘림 자동 연결      : {'ON' if cfg.merge_split_table_cells else 'OFF'}")
    print(f"  봉사·동아리명 자동 제외    : 봉사 {'ON' if cfg.exclude_volunteer_all else 'OFF'} / 동아리·스포츠클럽명 {'ON' if cfg.exclude_club_names else 'OFF'}")
    print(f"  임원기록 기간·표기 검증    : {'ON' if cfg.check_officer_records else 'OFF'} (연결기호: {cfg.officer_separator_pref})")
    print(f"  앱 사용자 사전 모드        : {'사용 (고급)' if cfg.use_custom_dictionaries else '미사용 (사전 0% 구조·문맥 모드)'}")
    return 0 if (info["com_registered"] or info["exe_path"] or kiwi_ok) else 1


def _cmd_check(args: argparse.Namespace) -> int:
    cfg = load_app_settings()
    for path in (args.whitelist, args.forbidden):
        if path and not Path(path).is_file():
            raise ValueError(f"추가 사전 파일이 없습니다 — {path}")
    review = cfg.review_options()
    if args.min_school_days is not None and not 0 <= args.min_school_days <= 366:
        raise ValueError("수업일수 기준은 0~366 사이로 지정하세요.")
    review["disabled_rules"] = list(dict.fromkeys([*cfg.disabled_rules, *args.disable_rule]))
    for key in review:
        override = getattr(args, key, None)
        if override is not None:
            review[key] = override
    wl = load_word_list_file(Path(args.whitelist)) if args.whitelist else (cfg.whitelist_words if cfg.use_custom_dictionaries else [])
    fw = load_word_list_file(Path(args.forbidden)) if args.forbidden else (cfg.all_forbidden_words() if cfg.use_custom_dictionaries else [])

    opts = CheckOptions(
        mark_mode=MarkMode(args.mode),
        spacing_policy=SpacingPolicy(args.spacing),
        auto_extract_student_names=not args.no_auto_students,
        enable_local_rules=not args.no_local_rules,
        generate_xlsx_report=not args.no_xlsx,
        merge_split_table_cells=cfg.merge_split_table_cells and not args.no_merge_splits,
        **review,
        school_level=args.school_level or cfg.school_level,
        officer_separator_pref=cfg.officer_separator_pref,
        exclude_volunteer_all=cfg.exclude_volunteer_all,
        exclude_club_names=cfg.exclude_club_names,
        use_custom_dictionaries=bool(args.whitelist or args.forbidden or cfg.use_custom_dictionaries),
        whitelist_words=wl,
        forbidden_words=fw,
        allowed_english_nouns=cfg.allowed_english_nouns,
        allowed_units=cfg.allowed_units,
        negative_behavior_words=cfg.negative_behavior_words if cfg.use_custom_dictionaries else [],
        check_nominal_ending=cfg.check_nominal_ending,
        check_english_limit=cfg.check_english_limit,
        check_special_chars=cfg.check_special_chars,
        check_negative_behavior=cfg.check_negative_behavior,
        check_forbidden_words=cfg.check_forbidden_words,
        check_officer_records=cfg.check_officer_records,
        check_cross_student_names=cfg.check_cross_student_names,
        check_korean_grammar_local=cfg.check_korean_grammar_local,
        check_byte_limit=cfg.check_byte_limit,
        check_duplicates=cfg.check_duplicates,
        check_punctuation_integrity=cfg.check_punctuation_integrity,
        apply_selected_rule_issues=cfg.apply_selected_rule_issues,
        output_dir=Path(args.output_dir) if args.output_dir else None,
    )

    def on_progress(pct: int, msg: str) -> None:
        print(f"[{pct:3d}%] {msg}")

    read_only = all(Path(f).suffix.lower() in (".xlsx", ".xlsm", ".pdf") for f in args.files)
    shared_engine = LocalOnlyEngine() if args.local_only or read_only else create_best_engine(opts)
    failed = False
    try:
        for target in args.files:
            p = Path(target)
            print(f"\n>>> 점검 시작: {p}")
            try:
                res = run_check_pipeline(p, options=opts, progress_cb=on_progress, engine=shared_engine)
            except Exception as exc:
                print(f"  [실패] {exc}")
                failed = True
                continue
            print(f"  실행 모드   : {res.engine_mode} ({res.hwp_version})")
            if res.output_hwpx_path:
                print(f"  결과 HWPX   : {res.output_hwpx_path}")
            else:
                print("  원문 검토 전용")
            if res.count_report_only or (opts.generate_xlsx_report and not res.xlsx_report_path):
                failed = True
            if res.xlsx_report_path:
                print(f"  Excel 리포트: {res.xlsx_report_path}")
            print(
                f"  요약        : 수정표시 {res.count_track_changed}건 | "
                f"오탈자 형광펜+메모 {res.count_highlight_memo}건 | "
                f"기재요령 형광펜+메모 {res.count_rule_marked}건 | "
                f"임원기록 {len(res.officer_records)}건 | "
                f"페이지 잘림 연결 {res.stitched_cell_count}건 | "
                f"기재요령 점검 {len(res.local_rule_issues)}건 | "
                f"{res.elapsed_sec:.1f}초"
            )
            if res.warnings:
                for w in res.warnings:
                    print(f"  [경고] {w}")
    finally:
        shared_engine.close()
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="saenggibu-checker",
        description="학교생활기록부 오탈자·기재요령 오프라인 점검기",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="현재 PC의 한컴오피스(COM/호환 모드), 사용자 사전 및 오프라인 엔진 진단")

    p_chk = sub.add_parser("check", help="HWPX/HWP 수정표시, XLSX/XLSM/PDF 읽기 전용 점검")
    p_chk.add_argument("files", nargs="+", help="점검할 .hwpx, .hwp, .xlsx, .xlsm 또는 .pdf 파일 경로")
    p_chk.add_argument(
        "--mode",
        choices=[m.value for m in MarkMode],
        default=MarkMode.HYBRID.value,
        help="표시 방식: hybrid(수정표시+대치어없음 메모), highlight_memo(원문보존 형광펜+메모)",
    )
    p_chk.add_argument(
        "--spacing",
        choices=[s.value for s in SpacingPolicy],
        default=SpacingPolicy.SCHOOL_RELAXED.value,
        help="띄어쓰기 기준: school_relaxed(생기부 유연 맞춤), standard(한글 표준 전체)",
    )
    p_chk.add_argument(
        "--school-level",
        choices=["elementary", "middle", "high"],
        default=None,
        help="학교급 (바이트 한도 기준: elementary/middle/high)",
    )
    p_chk.add_argument("--local-only", action="store_true", help="한글을 실행하지 않고 로컬 검사만 수행")
    p_chk.add_argument("--school-year", type=int, help="기재요령 적용 학년도")
    p_chk.add_argument("--min-school-days", type=int, help="학년말 수업일수 참고 기준 (0~366, 0은 미사용)")
    p_chk.add_argument("--disable-rule", action="append", default=[], help="검사에서 제외할 세부 규칙 ID (여러 번 지정 가능)")
    for opt, label in (("check-private-records", "민감 기재 위치 확인 (검토 전용)"),
                       ("check-paste-traces", "붙여넣기 흔적 확인"), ("year-end", "학년말 마감 후 점검"), ("check-missing", "빈칸·과목 누락"),
                       ("check-near-duplicates", "같은 반의 긴 문장에서 제한된 부사형 차이 대조"),
                       ("check-extended-duplicates", "10자 이상과 4명 이상 공통 문장 추가 대조"),
                       ("check-attendance", "출결 대조"), ("check-volunteer-records", "봉사 실적 확인"),
                       ("check-club-records", "동아리 유형 확인"), ("check-calendar", "달력 날짜"),
                       ("check-additional-rules", "추가 기재 표현"), ("check-perspective", "서술 시점")):
        p_chk.add_argument("--" + opt, action=argparse.BooleanOptionalAction, default=None, help=label)
    p_chk.add_argument("--output-dir", default=None, help="결과 저장 폴더 (미지정 시 원본 파일 폴더)")
    p_chk.add_argument("--whitelist", default=None, help="(선택) 추가 예외 단어 .txt 파일 경로")
    p_chk.add_argument("--forbidden", default=None, help="(선택) 추가 기재 금지어 .txt 파일 경로")
    p_chk.add_argument("--no-auto-students", action="store_true", help="표에서 학생명 자동 제외 비활성화")
    p_chk.add_argument("--no-local-rules", action="store_true", help="생기부 구조·기재요령 점검 비활성화")
    p_chk.add_argument("--no-merge-splits", action="store_true", help="일람표 페이지 잘림 자동 연결 비활성화")
    p_chk.add_argument("--no-xlsx", action="store_true", help="Excel 리포트 생성 생략")

    args = parser.parse_args(argv)
    if args.command == "doctor":
        return _cmd_doctor()
    try:
        return _cmd_check(args)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
