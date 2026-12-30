"""Persistent per-user rule settings for dictionary-free school-record checking.

Stores everything in `<config_dir>/settings.json` (with atomic writes).
By default (`use_custom_dictionaries=False`, `setup_completed=True`), the checker runs cleanly
with ZERO user-dictionary setup required! Legacy custom dictionary fields remain supported
only as an optional advanced override.
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from saenggibu_checker.paths import get_config_dir
from saenggibu_checker.whitelist import normalize_hwp_token

SETTINGS_VERSION = 6

# Built-in reference presets (only used when user explicitly enables optional custom overrides or in legacy tests)
DEFAULT_FORBIDDEN_CATEGORIES: dict[str, list[str]] = {
    "대학명": [
        "서울대", "연세대", "고려대", "카이스트", "KAIST", "포스텍", "POSTECH",
        "의대", "치대", "한의대", "약대", "수의대", "서울교대", "사범대",
    ],
    "국제기구·기관·장소명": [
        "유네스코", "UNESCO", "OECD", "UN", "굿네이버스", "유니세프", "UNICEF",
        "월드비전", "초록우산", "적십자", "세이브더칠드런", "커리어넷",
        "백남준 아트센터", "백남준아트센터", "한국민속촌", "에버랜드", "롯데월드",
        "국립중앙박물관", "국립과천과학관",
    ],
    "상호·플랫폼·SW명": [
        "유튜브", "YouTube", "줌", "Zoom", "엔트리", "스크래치", "Scratch",
        "카훗", "Kahoot", "패들렛", "Padlet", "캔바", "Canva", "미리캔버스",
        "챗GPT", "ChatGPT", "네이버", "구글", "구글 클래스룸", "카카오톡",
        "인스타그램", "틱톡", "로블록스", "마인크래프트", "아두이노",
        "마이크로비트", "노션", "Notion", "티처블머신",
    ],
    "수상·인증시험·사교육·강사·부모직업": [
        "대회 수상", "교외상", "수상", "입상", "대상 수상", "최우수상", "우수상",
        "장려상", "금상", "은상", "동상", "공인어학시험", "토익", "TOEIC",
        "토플", "TOEFL", "텝스", "TEPS", "HSK", "JLPT", "한국사능력검정",
        "한자급수", "모의고사", "학원", "과외", "선행학습", "특목고", "자사고",
        "장학금", "특허 출원", "논문 등재", "KCI", "SCI", "SCOPUS", "강사",
        "부모님", "아버지", "어머니", "변호사", "판사", "의사", "검사", "교수", "사장",
    ],
}

# Generalized English nouns explicitly permitted by NEIS guidelines
DEFAULT_ALLOWED_ENGLISH_NOUNS: list[str] = [
    "CEO", "PD", "UCC", "IT", "POP", "CF", "TV", "PAPS", "SNS", "PPT",
]

# Scientific / SI measurement units permitted in school records
DEFAULT_ALLOWED_UNITS: list[str] = [
    "cm", "mm", "m", "km", "g", "kg", "mg", "ml", "mL", "L", "cc",
    "Hz", "dB", "W", "kW", "V", "A", "cal", "kcal", "GB", "MB", "KB",
]

# Optional legacy whitelist presets (NOT applied by default when use_custom_dictionaries=False)
DEFAULT_WHITELIST_WORDS: list[str] = [
    "리터러시", "진로체험", "창의적체험활동", "세특", "행특", "창체",
    "학생자치회", "또래상담", "멘토링", "포트폴리오", "인포그래픽", "카드뉴스",
    "브레인스토밍", "마인드맵", "피드백", "워크북", "플립러닝", "하브루타",
    "메이커스페이스", "에듀테크",
]

# Optional legacy negative behavior keywords (core rules run via polarity/pattern engine without this!)
DEFAULT_NEGATIVE_BEHAVIOR_WORDS: list[str] = [
    "산만", "충동", "갈등", "다툼", "공격", "거친", "불성실", "소극적", "위축",
    "주의가 필요", "지도가 필요", "개선이 필요", "규칙을 어기", "지각이 잦",
    "결석이 잦", "감정 조절", "충돌", "고집", "방해", "무기력", "불안", "거부",
    "다소 미흡", "어려움을 겪", "부족함", "부족한 편",
]


def _dedupe_clean(words: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in words:
        w = normalize_hwp_token(str(raw or ""))
        if not w or w.startswith("#"):
            continue
        key = w.lower() if w.isascii() else w
        if key not in seen:
            seen.add(key)
            out.append(w)
    return out


@dataclass
class AppSettings:
    """Unified user settings focusing on structural NEIS rules (zero user-dictionary requirement)."""

    version: int = SETTINGS_VERSION
    setup_completed: bool = True  # No mandatory first-run dictionary popup!
    use_custom_dictionaries: bool = False  # OFF by default: run purely on structural/contextual rules!
    school_level: str = "elementary"  # "elementary" | "middle" | "high"
    officer_separator_pref: str = "auto"  # "auto" | "-" | "~"
    exclude_volunteer_all: bool = True
    exclude_club_names: bool = True
    forbidden_categories: dict[str, list[str]] = field(
        default_factory=lambda: copy.deepcopy(DEFAULT_FORBIDDEN_CATEGORIES)
    )
    allowed_english_nouns: list[str] = field(
        default_factory=lambda: list(DEFAULT_ALLOWED_ENGLISH_NOUNS)
    )
    allowed_units: list[str] = field(
        default_factory=lambda: list(DEFAULT_ALLOWED_UNITS)
    )
    whitelist_words: list[str] = field(
        default_factory=lambda: list(DEFAULT_WHITELIST_WORDS)
    )
    negative_behavior_words: list[str] = field(
        default_factory=lambda: list(DEFAULT_NEGATIVE_BEHAVIOR_WORDS)
    )
    check_nominal_ending: bool = True
    check_english_limit: bool = True
    check_special_chars: bool = True
    check_negative_behavior: bool = True
    check_forbidden_words: bool = True
    check_officer_records: bool = True
    check_cross_student_names: bool = True
    check_korean_grammar_local: bool = True
    check_byte_limit: bool = True
    check_duplicates: bool = True
    check_punctuation_integrity: bool = True
    merge_split_table_cells: bool = True
    apply_selected_rule_issues: bool = True

    school_year: int = 2026
    check_missing: bool = True
    check_extended_duplicates: bool = True
    check_additional_rules: bool = True
    check_perspective: bool = True
    check_calendar: bool = True
    check_attendance: bool = False
    check_volunteer_records: bool = False
    check_club_records: bool = False
    year_end: bool = False
    custom_char_limits: dict[str, int] = field(default_factory=dict)
    allowed_organizations: list[str] = field(default_factory=list)
    school_corrections: dict[str, str] = field(default_factory=dict)
    disabled_rules: list[str] = field(default_factory=list)
    min_school_days: int = 0
    check_private_records: bool = False
    check_paste_traces: bool = False
    check_near_duplicates: bool = False

    @classmethod
    def defaults(cls, setup_completed: bool = True) -> "AppSettings":
        return cls(setup_completed=setup_completed)

    def all_forbidden_words(self) -> list[str]:
        flat: list[str] = []
        for words in self.forbidden_categories.values():
            flat.extend(words)
        return _dedupe_clean(flat)

    def to_dict(self) -> dict:
        return {
            "version": SETTINGS_VERSION,
            **self.review_options(),
            "setup_completed": bool(self.setup_completed),
            "use_custom_dictionaries": bool(self.use_custom_dictionaries),
            "school_level": str(self.school_level or "high"),
            "officer_separator_pref": str(self.officer_separator_pref or "auto"),
            "exclude_volunteer_all": bool(self.exclude_volunteer_all),
            "exclude_club_names": bool(self.exclude_club_names),
            "forbidden_categories": {
                k: _dedupe_clean(v) for k, v in self.forbidden_categories.items()
            },
            "allowed_english_nouns": _dedupe_clean(self.allowed_english_nouns),
            "allowed_units": _dedupe_clean(self.allowed_units),
            "whitelist_words": _dedupe_clean(self.whitelist_words),
            "negative_behavior_words": _dedupe_clean(self.negative_behavior_words),
            "check_nominal_ending": bool(self.check_nominal_ending),
            "check_english_limit": bool(self.check_english_limit),
            "check_special_chars": bool(self.check_special_chars),
            "check_negative_behavior": bool(self.check_negative_behavior),
            "check_forbidden_words": bool(self.check_forbidden_words),
            "check_officer_records": bool(self.check_officer_records),
            "check_cross_student_names": bool(self.check_cross_student_names),
            "check_korean_grammar_local": bool(self.check_korean_grammar_local),
            "check_byte_limit": bool(self.check_byte_limit),
            "check_duplicates": bool(self.check_duplicates),
            "check_punctuation_integrity": bool(self.check_punctuation_integrity),
            "merge_split_table_cells": bool(self.merge_split_table_cells),
            "apply_selected_rule_issues": bool(self.apply_selected_rule_issues),
        }

    def review_options(self) -> dict:
        return {
            "school_year": self.school_year,
            "custom_char_limits": dict(self.custom_char_limits),
            "allowed_organizations": list(self.allowed_organizations),
            "school_corrections": dict(self.school_corrections),
            "disabled_rules": list(self.disabled_rules),
            "min_school_days": self.min_school_days,
            "check_private_records": self.check_private_records,
            "check_paste_traces": self.check_paste_traces,
            "check_near_duplicates": self.check_near_duplicates,
            "check_missing": self.check_missing,
            "check_extended_duplicates": self.check_extended_duplicates,
            "check_additional_rules": self.check_additional_rules,
            "check_perspective": self.check_perspective,
            "check_calendar": self.check_calendar,
            "check_attendance": self.check_attendance,
            "check_volunteer_records": self.check_volunteer_records,
            "check_club_records": self.check_club_records,
            "year_end": self.year_end,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AppSettings":
        raw_cats = data.get("forbidden_categories")
        if isinstance(raw_cats, dict) and raw_cats:
            cats = {
                str(k): _dedupe_clean(list(v))
                for k, v in raw_cats.items()
                if isinstance(v, list)
            }
        elif isinstance(raw_cats, dict) and "forbidden_categories" in data:
            cats = {}
        else:
            cats = copy.deepcopy(DEFAULT_FORBIDDEN_CATEGORIES)

        school_lv = str(data.get("school_level", cls.school_level))
        if school_lv not in ("elementary", "middle", "high"):
            school_lv = cls.school_level

        off_sep = str(data.get("officer_separator_pref", "auto"))
        if off_sep not in ("auto", "-", "~"):
            off_sep = "auto"

        year = str(data.get("school_year", 2026))
        limits = data.get("custom_char_limits")
        corrections = data.get("school_corrections")
        days = data.get("min_school_days")

        def strings(key: str) -> list[str]:
            values = data.get(key)
            return _dedupe_clean([v for v in values if isinstance(v, str)]) if isinstance(values, list) else []

        return cls(
            version=SETTINGS_VERSION,
            allowed_organizations=strings("allowed_organizations"),
            disabled_rules=strings("disabled_rules"),
            min_school_days=days if type(days) is int and 0 <= days <= 366 else 0,
            check_private_records=data.get("check_private_records") is True,
            check_paste_traces=data.get("check_paste_traces") is True,
            check_near_duplicates=data.get("check_near_duplicates") is True,
            school_corrections={
                k.strip(): v.strip() for k, v in (corrections if isinstance(corrections, dict) else {}).items()
                if isinstance(k, str) and isinstance(v, str) and 0 < len(k.strip()) <= 80 and
                0 < len(v.strip()) <= 120 and k.strip() != v.strip() and k.isprintable() and v.isprintable()
            },
            school_year=int(year) if year.isascii() and year.isdigit() and len(year) == 4 else 2026,
            custom_char_limits={
                k: v for k, v in (limits if isinstance(limits, dict) else {}).items()
                if k in {"subj", "cc", "beh"} and type(v) is int and v > 0
            },
            check_missing=bool(data.get("check_missing", cls.check_missing)),
            check_extended_duplicates=bool(data.get("check_extended_duplicates", cls.check_extended_duplicates)),
            check_additional_rules=bool(data.get("check_additional_rules", cls.check_additional_rules)),
            check_perspective=bool(data.get("check_perspective", cls.check_perspective)),
            check_calendar=bool(data.get("check_calendar", cls.check_calendar)),
            check_attendance=bool(data.get("check_attendance", cls.check_attendance)),
            check_volunteer_records=bool(data.get("check_volunteer_records", cls.check_volunteer_records)),
            check_club_records=bool(data.get("check_club_records", cls.check_club_records)),
            year_end=bool(data.get("year_end", cls.year_end)),
            setup_completed=bool(data.get("setup_completed", True)),
            use_custom_dictionaries=bool(data.get("use_custom_dictionaries", False)),
            school_level=school_lv,
            officer_separator_pref=off_sep,
            exclude_volunteer_all=bool(data.get("exclude_volunteer_all", True)),
            exclude_club_names=bool(data.get("exclude_club_names", True)),
            forbidden_categories=cats,
            allowed_english_nouns=_dedupe_clean(
                data.get("allowed_english_nouns", DEFAULT_ALLOWED_ENGLISH_NOUNS)
            ),
            allowed_units=_dedupe_clean(
                data.get("allowed_units", DEFAULT_ALLOWED_UNITS)
            ),
            whitelist_words=_dedupe_clean(
                data.get("whitelist_words", DEFAULT_WHITELIST_WORDS)
            ),
            negative_behavior_words=_dedupe_clean(
                data.get("negative_behavior_words", DEFAULT_NEGATIVE_BEHAVIOR_WORDS)
            ),
            check_nominal_ending=bool(data.get("check_nominal_ending", True)),
            check_english_limit=bool(data.get("check_english_limit", True)),
            check_special_chars=bool(data.get("check_special_chars", True)),
            check_negative_behavior=bool(data.get("check_negative_behavior", True)),
            check_forbidden_words=bool(data.get("check_forbidden_words", True)),
            check_officer_records=bool(data.get("check_officer_records", True)),
            check_cross_student_names=bool(data.get("check_cross_student_names", True)),
            check_korean_grammar_local=bool(data.get("check_korean_grammar_local", True)),
            check_byte_limit=bool(data.get("check_byte_limit", True)),
            check_duplicates=bool(data.get("check_duplicates", True)),
            check_punctuation_integrity=bool(data.get("check_punctuation_integrity", True)),
            merge_split_table_cells=bool(data.get("merge_split_table_cells", True)),
            apply_selected_rule_issues=bool(data.get("apply_selected_rule_issues", True)),
        )


def settings_file_path(config_dir: Path | None = None) -> Path:
    cfg = config_dir if config_dir is not None else get_config_dir()
    cfg.mkdir(parents=True, exist_ok=True)
    return cfg / "settings.json"


def load_app_settings(config_dir: Path | None = None) -> AppSettings:
    """Load persisted settings.json, returning ready-to-run dictionary-free defaults if missing."""
    path = settings_file_path(config_dir)
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                return AppSettings.from_dict(raw)
        except Exception:
            pass
    return AppSettings.defaults(setup_completed=True)


def save_app_settings(settings: AppSettings, config_dir: Path | None = None) -> Path:
    """Atomically save settings.json."""
    path = settings_file_path(config_dir)
    tmp_path = path.with_suffix(".json.tmp")
    payload = json.dumps(settings.to_dict(), ensure_ascii=False, indent=2) + "\n"
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, path)
    return path
