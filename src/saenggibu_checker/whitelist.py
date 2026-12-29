"""Deterministic whitelist & Korean josa (particle) matcher for student names, school terms, and permitted English/units."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

# Common Korean postpositions (조사) that attach to student names or proper nouns
KOREAN_PARTICLES: tuple[str, ...] = (
    "에게는",
    "에서도",
    "에서는",
    "으로는",
    "로부터",
    "이라는",
    "이라고",
    "에게서",
    "처럼",
    "까지",
    "부터",
    "보다",
    "에게",
    "한테",
    "에서",
    "으로",
    "이나",
    "이며",
    "이고",
    "이라",
    "이랑",
    "하고",
    "와는",
    "과는",
    "의",
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "와",
    "과",
    "도",
    "만",
    "로",
    "에",
    "께",
    "야",
    "아",
    "님",
)

# Common trailing punctuation / brackets around a flagged token
STRIP_PUNCT_RE = re.compile(
    r"^[\s\"'‘’“”\(\)\[\]<>「」『』,.;:!?·•\-–—]+|[\s\"'‘’“”\(\)\[\]<>「」『』,.;:!?·•\-–—]+$"
)

# Pure numeric/date/count tokens (does NOT blindly whitelist arbitrary English acronyms!)
NUMERIC_TOKEN_RE = re.compile(
    r"^\d+(?:[.,:/\-~%℃년월일시분초학반번점회차명개권편호]+\d*)*$"
)

# HWP saveblock sometimes emits Hangul Filler (U+3164) + compatibility jamo for rare syllables
HANGUL_FILLER = "\u3164"

# Compatibility Jamo -> Conjoining Jamo (Choseong / Jungseong / Jongseong) tables
_COMPAT_CHO: dict[str, str] = {
    "ㄱ": "\u1100", "ㄲ": "\u1101", "ㄴ": "\u1102", "ㄷ": "\u1103", "ㄸ": "\u1104",
    "ㄹ": "\u1105", "ㅁ": "\u1106", "ㅂ": "\u1107", "ㅃ": "\u1108", "ㅅ": "\u1109",
    "ㅆ": "\u110A", "ㅇ": "\u110B", "ㅈ": "\u110C", "ㅉ": "\u110D", "ㅊ": "\u110E",
    "ㅋ": "\u110F", "ㅌ": "\u1110", "ㅍ": "\u1111", "ㅎ": "\u1112",
}
_COMPAT_JUNG: dict[str, str] = {
    "ㅏ": "\u1161", "ㅐ": "\u1162", "ㅑ": "\u1163", "ㅒ": "\u1164", "ㅓ": "\u1165",
    "ㅔ": "\u1166", "ㅕ": "\u1167", "ㅖ": "\u1168", "ㅗ": "\u1169", "ㅘ": "\u116A",
    "ㅙ": "\u116B", "ㅚ": "\u116C", "ㅛ": "\u116D", "ㅜ": "\u116E", "ㅝ": "\u116F",
    "ㅞ": "\u1170", "ㅟ": "\u1171", "ㅠ": "\u1172", "ㅡ": "\u1173", "ㅢ": "\u1174",
    "ㅣ": "\u1175",
}
_COMPAT_JONG: dict[str, str] = {
    "ㄱ": "\u11A8", "ㄲ": "\u11A9", "ㄳ": "\u11AA", "ㄴ": "\u11AB", "ㄵ": "\u11AC",
    "ㄶ": "\u11AD", "ㄷ": "\u11AE", "ㄹ": "\u11AF", "ㄺ": "\u11B0", "ㄻ": "\u11B1",
    "ㄼ": "\u11B2", "ㄽ": "\u11B3", "ㄾ": "\u11B4", "ㄿ": "\u11B5", "ㅀ": "\u11B6",
    "ㅁ": "\u11B7", "ㅂ": "\u11B8", "ㅄ": "\u11B9", "ㅅ": "\u11BA", "ㅆ": "\u11BB",
    "ㅇ": "\u11BC", "ㅈ": "\u11BD", "ㅊ": "\u11BE", "ㅋ": "\u11BF", "ㅌ": "\u11C0",
    "ㅍ": "\u11C1", "ㅎ": "\u11C2",
}


def compose_compat_jamo_to_hangul(text: str) -> str:
    """Recompose Hangul compatibility jamo sequences emitted by Hancom COM saveblock.

    Example: '김ㅤㅃㅞㄺ윤' -> '김쀍윤', 'ㅤㄱㅡㄲㅤㄹㅗㅎ게' -> '귺롷게', 'ㅤㅁㅏㅊ춤법이' -> '맟춤법이'.
    Standalone jamo like 'ㅋㅋㅋ' remain intact.
    """
    if not text:
        return ""
    s = text.replace(HANGUL_FILLER, "")
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch in _COMPAT_CHO and i + 1 < n and s[i + 1] in _COMPAT_JUNG:
            cho = _COMPAT_CHO[ch]
            jung = _COMPAT_JUNG[s[i + 1]]
            if i + 2 < n and s[i + 2] in _COMPAT_JONG:
                next_is_jung = (i + 3 < n and s[i + 3] in _COMPAT_JUNG)
                if not next_is_jung:
                    jong = _COMPAT_JONG[s[i + 2]]
                    out.append(unicodedata.normalize("NFC", cho + jung + jong))
                    i += 3
                    continue
            out.append(unicodedata.normalize("NFC", cho + jung))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def normalize_hwp_preserve_spaces(text: str) -> str:
    """Normalize NFC Hangul & compatibility jamo from Hancom while PRESERVING leading/trailing/internal spaces."""
    if not text:
        return ""
    cleaned = text.replace("\r", "").replace("\n", "")
    cleaned = compose_compat_jamo_to_hangul(cleaned)
    return unicodedata.normalize("NFC", cleaned)


def normalize_hwp_token(text: str) -> str:
    """Normalize text extracted from Hancom saveblock/UIA to clean NFC Korean text."""
    if not text:
        return ""
    cleaned = text.replace("\r", "").replace("\n", " ")
    cleaned = compose_compat_jamo_to_hangul(cleaned)
    cleaned = unicodedata.normalize("NFC", cleaned).strip()
    return cleaned


def strip_token_punctuation(token: str) -> str:
    return STRIP_PUNCT_RE.sub("", normalize_hwp_token(token))


def load_word_list_file(path: Path) -> list[str]:
    """Load non-empty, non-comment lines from a UTF-8 word list file."""
    if not path.exists():
        return []
    words: list[str] = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        words.append(normalize_hwp_token(line))
    return words


def save_word_list_file(path: Path, words: list[str], header_comment: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if header_comment:
        for h in header_comment.splitlines():
            lines.append(f"# {h}" if not h.startswith("#") else h)
    seen: set[str] = set()
    for w in words:
        nw = normalize_hwp_token(w)
        if nw and nw not in seen:
            seen.add(nw)
            lines.append(nw)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class WhitelistMatcher:
    """Matches flagged tokens against student names (with particles), user terms, and permitted English/units."""

    def __init__(
        self,
        student_names: list[str] | None = None,
        custom_words: list[str] | None = None,
        allowed_english_nouns: list[str] | None = None,
        allowed_units: list[str] | None = None,
        ignore_numbers: bool = True,
    ) -> None:
        self.student_names: set[str] = {
            strip_token_punctuation(w) for w in (student_names or []) if strip_token_punctuation(w)
        }
        self.custom_words: set[str] = {
            strip_token_punctuation(w) for w in (custom_words or []) if strip_token_punctuation(w)
        }
        self.allowed_english_lower: set[str] = {
            strip_token_punctuation(w).lower()
            for w in (allowed_english_nouns or [])
            if strip_token_punctuation(w)
        }
        self.allowed_units_exact: set[str] = {
            strip_token_punctuation(w)
            for w in (allowed_units or [])
            if strip_token_punctuation(w)
        }
        self.allowed_units_lower: set[str] = {u.lower() for u in self.allowed_units_exact}
        self.ignore_numbers = ignore_numbers

    def _is_allowed_english_or_unit(self, token: str) -> tuple[bool, str]:
        # Strip trailing Korean particle after English/unit (e.g., "PPT를", "150cm로", "SNS에서")
        m_eng = re.match(r"^([A-Za-z][A-Za-z0-9\-]*)([가-힣]*)$", token)
        if m_eng:
            eng, suffix = m_eng.group(1), m_eng.group(2)
            if not suffix or suffix in KOREAN_PARTICLES:
                if eng.lower() in self.allowed_english_lower:
                    return True, f"허용 영문 사전 제외 ({eng})"
                if len(eng) >= 2 and (eng in self.allowed_units_exact or eng.lower() in self.allowed_units_lower):
                    return True, f"허용 단위 제외 ({eng})"

        # Digit + unit (+ optional particle), e.g., "150cm", "3.5kg을", "100m", "2L"
        m_num_unit = re.match(r"^\d+(?:[.,~/-]\d+)*([A-Za-z]+)([가-힣]*)$", token)
        if m_num_unit:
            unit, suffix = m_num_unit.group(1), m_num_unit.group(2)
            if not suffix or suffix in KOREAN_PARTICLES:
                if unit in self.allowed_units_exact or unit.lower() in self.allowed_units_lower:
                    return True, f"허용 단위 제외 ({unit})"

        return False, ""

    def match(self, raw_token: str) -> tuple[bool, str]:
        """Return (is_whitelisted, reason)."""
        cleaned = strip_token_punctuation(raw_token)
        if not cleaned:
            return False, ""

        if self.ignore_numbers and NUMERIC_TOKEN_RE.match(cleaned):
            return True, "숫자/날짜/단위 자동 제외"

        # 0. Permitted English nouns / units (from user-configured dictionary)
        ok_eng, eng_reason = self._is_allowed_english_or_unit(cleaned)
        if ok_eng:
            return True, eng_reason

        # 1. Exact or particle-suffixed student name match
        if cleaned in self.student_names:
            return True, f"학생 성명 자동 제외 ({cleaned})"

        for name in self.student_names:
            if len(name) >= 2 and cleaned.startswith(name):
                suffix = cleaned[len(name):]
                if suffix in KOREAN_PARTICLES or suffix in ("학생", "학생은", "학생이", "학생의", "학생을"):
                    return True, f"학생 성명+조사 자동 제외 ({name})"
            if len(name) == 3 and cleaned.startswith(name[1:]):
                suffix = cleaned[2:]
                if suffix == "" or suffix in KOREAN_PARTICLES:
                    return True, f"학생 이름(성 생략) 자동 제외 ({name})"

        # 2. Exact or particle-suffixed custom whitelist term
        if cleaned in self.custom_words:
            return True, f"사용자 사전 제외 ({cleaned})"

        for term in self.custom_words:
            if len(term) >= 2 and cleaned.startswith(term):
                suffix = cleaned[len(term):]
                if suffix in KOREAN_PARTICLES:
                    return True, f"사용자 사전+조사 제외 ({term})"

        # 3. Sub-word token check for multi-word phrases (e.g., "김하윤 학생")
        parts = cleaned.split()
        if len(parts) > 1:
            for part in parts:
                p_clean = strip_token_punctuation(part)
                if p_clean in self.student_names:
                    return True, f"학생 성명 포함 구절 제외 ({p_clean})"
                if p_clean in self.custom_words:
                    return True, f"사용자 사전 포함 구절 제외 ({p_clean})"

        return False, ""
