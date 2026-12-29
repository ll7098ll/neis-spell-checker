"""Command-line interface for saenggibu-checker (check / doctor) — for development & batch automation."""

from __future__ import annotations

import argparse
from pathlib import Path

from saenggibu_checker.hwp_engine import HancomSpellEngine
from saenggibu_checker.models import CheckOptions, MarkMode, SpacingPolicy
from saenggibu_checker.pipeline import run_check_pipeline
from saenggibu_checker.security import detect_hancom_installation
from saenggibu_checker.settings import load_app_settings
from saenggibu_checker.whitelist import load_word_list_file


def _cmd_doctor() -> int:
    info = detect_hancom_installation()
    cfg = load_app_settings()
    print("=== 학교생활기록부 오탈자 점검기 환경 진단 (100% 오프라인) ===")
    print(f"  한컴오피스 COM 등록 여부   : {'OK' if info['com_registered'] else 'FAIL'} ({info['clsid']})")
    print(f"  보안 모듈 상태             : {'OK' if info['security_module_ok'] else 'WARN'} ({info['security_module_detail']})")
    print(f"  기재 금지어 사전 단어 수   : {len(cfg.all_forbidden_words())}개")
    print(f"  허용 영문·단위 사전 수     : 영문 {len(cfg.allowed_english_nouns)}개 / 단위 {len(cfg.allowed_units)}개")
    print(f"  화이트리스트 단어 수       : {len(cfg.whitelist_words)}개")
    print(f"  부정적 행동특성 키워드 수  : {len(cfg.negative_behavior_words)}개")
    return 0 if info["com_registered"] else 1


def _cmd_check(args: argparse.Namespace) -> int:
    cfg = load_app_settings()
    wl = load_word_list_file(Path(args.whitelist)) if args.whitelist else cfg.whitelist_words
    fw = load_word_list_file(Path(args.forbidden)) if args.forbidden else cfg.all_forbidden_words()

    opts = CheckOptions(
        mark_mode=MarkMode(args.mode),
        spacing_policy=SpacingPolicy(args.spacing),
        auto_extract_student_names=not args.no_auto_students,
        enable_local_rules=not args.no_local_rules,
        generate_xlsx_report=not args.no_xlsx,
        whitelist_words=wl,
        forbidden_words=fw,
        allowed_english_nouns=cfg.allowed_english_nouns,
        allowed_units=cfg.allowed_units,
        negative_behavior_words=cfg.negative_behavior_words,
        check_nominal_ending=cfg.check_nominal_ending,
        check_english_limit=cfg.check_english_limit,
        check_special_chars=cfg.check_special_chars,
        check_negative_behavior=cfg.check_negative_behavior,
        check_forbidden_words=cfg.check_forbidden_words,
        output_dir=Path(args.output_dir) if args.output_dir else None,
    )

    def on_progress(pct: int, msg: str) -> None:
        print(f"[{pct:3d}%] {msg}")

    with HancomSpellEngine(stealth=opts.stealth_background) as shared_engine:
        for target in args.files:
            p = Path(target)
            print(f"\n>>> 점검 시작: {p}")
            res = run_check_pipeline(p, options=opts, progress_cb=on_progress, engine=shared_engine)
            print(f"  결과 HWPX   : {res.output_hwpx_path}")
            if res.xlsx_report_path:
                print(f"  Excel 리포트: {res.xlsx_report_path}")
            print(
                f"  요약        : 수정표시 {res.count_track_changed}건 | "
                f"형광펜+메모 {res.count_highlight_memo}건 | "
                f"화이트리스트 제외 {res.count_whitelist_skipped}건 | "
                f"기재요령 점검 {len(res.local_rule_issues)}건 | "
                f"{res.elapsed_sec:.1f}초"
            )
            if res.warnings:
                for w in res.warnings:
                    print(f"  [경고] {w}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="saenggibu-checker",
        description="학교생활기록부 HWPX 오탈자·기재요령 자동 점검기 (100% 오프라인 · AI/외부 API 없음)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="현재 PC의 한컴오피스 COM 및 보안 모듈 상태 진단")

    p_chk = sub.add_parser("check", help="하나 이상의 .hwpx/.hwp 파일 오탈자·기재요령 점검 및 수정표시 적용")
    p_chk.add_argument("files", nargs="+", help="점검할 .hwpx 또는 .hwp 파일 경로")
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
    p_chk.add_argument("--output-dir", default=None, help="결과 저장 폴더 (미지정 시 원본 파일 폴더)")
    p_chk.add_argument("--whitelist", default=None, help="사용자 화이트리스트 .txt 파일 경로")
    p_chk.add_argument("--forbidden", default=None, help="기재 금지어 사전 .txt 파일 경로")
    p_chk.add_argument("--no-auto-students", action="store_true", help="표에서 학생명 자동 제외 비활성화")
    p_chk.add_argument("--no-local-rules", action="store_true", help="생기부 5대 기재요령 점검 비활성화")
    p_chk.add_argument("--no-xlsx", action="store_true", help="Excel 리포트 생성 생략")

    args = parser.parse_args(argv)
    if args.command == "doctor":
        return _cmd_doctor()
    return _cmd_check(args)


if __name__ == "__main__":
    raise SystemExit(main())
