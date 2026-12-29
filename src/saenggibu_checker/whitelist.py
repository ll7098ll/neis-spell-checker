"""Deterministic token matcher for student names, dynamic cell club names, permitted units, and optional custom terms.

Zero user-dictionary requirement:
- Automatically protects extracted student names (with Korean particles) WITHOUT ever swallowing
  a genuine typo in a multi-word phrase (e.g. '김하윤 풀엇다' -> '김하윤 풀었다' is NEVER hidden!).
- Guards 2-syllable given-name matching (`name[1:]`) against common Korean nouns so students
  named e.g. '이진로' or '김태도' never suppress checks on '진로'/'태도'.
- Dynamically protects club / sports-club names extracted from the student's own table row/header.
"""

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
    "이는",
    "이가",
    "이를",
    "이의",
    "이와",
    "이야",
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

# Common 2-syllable Korean nouns/words that must NOT be auto-whitelisted via 3-char student `name[1:]`
_COMMON_2CHAR_NOUNS_GUARD: set[str] = {
    "진로", "태도", "마음", "사랑", "성장", "지각", "수업", "활동", "영어", "수학",
    "국어", "과학", "사회", "도덕", "음악", "미술", "체육", "독서", "발표", "토론",
    "협동", "배려", "성실", "책임", "창의", "탐구", "실천", "노력", "계획", "목표",
    "경험", "생각", "의견", "이해", "표현", "문제", "해결", "과정", "결과", "내용",
    "자료", "정보", "문화", "역사", "자연", "환경", "안전", "건강", "생활", "학교",
    "학급", "친구", "선생", "동생", "가족", "우리", "모두", "서로", "항상", "자주",
    "매우", "기초", "기본", "능동", "적극", "긍정", "자신", "감정", "소통", "관계",
    "질문", "대답", "정리", "요약", "분석", "비교", "관찰", "실험", "측정", "제작",
    "작품", "연습", "경기", "규칙", "질서", "예절", "봉사", "나눔", "희망", "미래",
    "보람", "하늘", "바다", "별빛", "가을", "겨울", "여름", "아침", "저녁", "하루",
    "소리", "도전", "열정", "소망", "기쁨", "우정", "지혜", "은혜", "유리", "보석",
    "나라", "바른", "노을", "구름", "햇살", "새벽", "열매", "나무", "바람", "향기",
    "미소", "행복", "평화", "자유", "정의", "용기", "신뢰", "존중", "공감", "연대",
    "도움", "약속", "추억", "기억", "모습", "성격", "실력", "능력", "재능", "관심", "흥미", "집중",
}


def _josa_conflicts_with_batchim(stem_last_char: str, suffix: str) -> bool:
    """Return True if `suffix` is a batchim-sensitive Korean particle contradicting `stem_last_char`
    (e.g. '소리'+'을', '도전'+'를'), so genuine josa typos are NEVER hidden by a 2-char student given name!
    """
    if not stem_last_char or not suffix or not ("가" <= stem_last_char <= "힣"):
        return False
    jong = (ord(stem_last_char) - 0xAC00) % 28
    if suffix in ("은", "을", "과", "이", "이는", "이가", "이를", "이의", "이와", "이야", "아") and jong == 0:
        return True
    if suffix in ("는", "를", "와", "가", "야") and jong != 0:
        return True
    if suffix == "으로" and jong in (0, 8):
        return True
    if suffix == "로" and jong not in (0, 8):
        return True
    return False

# Common trailing punctuation / brackets around a flagged token
STRIP_PUNCT_RE = re.compile(
    r"^[\s\"'‘’“”\(\)\[\]<>「」『』,.;:!?·•\-–—]+|[\s\"'‘’“”\(\)\[\]<>「」『』,.;:!?·•\-–—]+$"
)

# Pure numeric/date/count tokens (does NOT blindly whitelist arbitrary English acronyms!)
NUMERIC_TOKEN_RE = re.compile(
    r"^\d+(?:[.,:/\-~%℃년월일시분초학반번점회차명개권편호]+\d*)*$"
)

# Parenthesized NEIS date range (e.g. "(2025.03.01.-2025.08.18.)") — verified by officer_checker, NOT spell typo
DATE_RANGE_TOKEN_RE = re.compile(
    r"^[\(\[]?\d{2,4}\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}\.?\s*[\-~–—]\s*\d{2,4}\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}\.?[\)\]]?$"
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
    """Matches flagged tokens against student names (with particles), dynamic club names, permitted units/English,
    and optional custom terms without ever swallowing real typos inside multi-word phrases."""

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
                    return True, f"허용 영문 제외 ({eng})"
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

    def _match_single_word(
        self,
        cleaned: str,
        *,
        has_suggestion: bool = False,
        dynamic_club_names: set[str] | None = None,
    ) -> tuple[bool, str]:
        """Match a single word/token cleanly."""
        if not cleaned:
            return False, ""

        if self.ignore_numbers and (NUMERIC_TOKEN_RE.match(cleaned) or DATE_RANGE_TOKEN_RE.match(cleaned)):
            return True, "숫자/날짜/단위 자동 제외"

        # 0. Permitted English nouns / units
        ok_eng, eng_reason = self._is_allowed_english_or_unit(cleaned)
        if ok_eng:
            return True, eng_reason

        # 0.5. Dynamic club / sports-club name extracted from this student's cell/row
        if dynamic_club_names:
            for cn in dynamic_club_names:
                if not cn:
                    continue
                if cleaned == cn:
                    return True, f"동아리·스포츠클럽명 자동 제외 ({cn})"
                if len(cn) >= 2 and cleaned.startswith(cn):
                    suffix = cleaned[len(cn):]
                    if suffix in KOREAN_PARTICLES or suffix in ("활동", "활동에", "활동에서", "활동을", "부원", "부원으로"):
                        return True, f"동아리·스포츠클럽명+조사 자동 제외 ({cn})"

        # 1. Exact or particle-suffixed student name match
        if cleaned in self.student_names:
            return True, f"학생 성명 자동 제외 ({cleaned})"

        for name in self.student_names:
            if len(name) >= 2 and cleaned.startswith(name):
                suffix = cleaned[len(name):]
                if suffix in KOREAN_PARTICLES or suffix in ("학생", "학생은", "학생이", "학생의", "학생을", "학생과"):
                    return True, f"학생 성명+조사 자동 제외 ({name})"
            # Conservative 2-char given-name guard: NEVER suppress common 2-char Korean nouns OR batchim-mismatched josa typos!
            if len(name) == 3:
                given = name[1:]
                if given not in _COMMON_2CHAR_NOUNS_GUARD and cleaned.startswith(given):
                    suffix = cleaned[2:]
                    if suffix == "" or suffix in KOREAN_PARTICLES:
                        if suffix and _josa_conflicts_with_batchim(given[-1], suffix):
                            continue
                        if not has_suggestion or suffix in ("이", "이는", "이가", "이를", "이의", "이와", "이야", "아", "야", "은", "는", "가", "를", "의"):
                            return True, f"학생 이름(성 생략) 자동 제외 ({name})"

        # 2. Optional user custom whitelist term
        if cleaned in self.custom_words:
            return True, f"예외 단어 제외 ({cleaned})"

        for term in self.custom_words:
            if len(term) >= 2 and cleaned.startswith(term):
                suffix = cleaned[len(term):]
                if suffix in KOREAN_PARTICLES:
                    return True, f"예외 단어+조사 제외 ({term})"

        return False, ""

    def match(
        self,
        raw_token: str,
        *,
        suggestions: list[str] | None = None,
        dynamic_club_names: list[str] | set[str] | None = None,
    ) -> tuple[bool, str]:
        """Return `(is_whitelisted, reason)`.

        Multi-word phrases (e.g. `'김하윤 풀엇다'` -> `'김하윤 풀었다'`) are NEVER hidden wholesale
        just because one token is a student name or exception term: we verify that ONLY the protected
        token itself is what changed (or that all tokens in a no-suggestion phrase are protected/benign)!
        """
        raw_norm = normalize_hwp_token(raw_token)
        if not raw_norm:
            return False, ""

        # Check raw date range before punctuation strip removes outer parens
        if self.ignore_numbers and DATE_RANGE_TOKEN_RE.match(raw_norm):
            return True, "날짜·기간 표기 자동 제외"

        cleaned = strip_token_punctuation(raw_norm)
        if not cleaned:
            return False, ""

        club_set = {strip_token_punctuation(c) for c in (dynamic_club_names or []) if strip_token_punctuation(c)}
        first_sugg = normalize_hwp_token(suggestions[0]) if suggestions else ""
        has_sugg = bool(first_sugg)

        parts = cleaned.split()
        if len(parts) == 1:
            return self._match_single_word(cleaned, has_suggestion=has_sugg, dynamic_club_names=club_set)

        # Multi-word phrase handling (BUG FIX: never swallow real typos sitting next to a protected token!)
        # 1) Whole phrase exact match (e.g. "김하윤 학생" or multi-word club/custom phrase)
        if cleaned in self.custom_words:
            return True, f"예외 구절 제외 ({cleaned})"
        if cleaned in club_set:
            return True, f"동아리·스포츠클럽명 자동 제외 ({cleaned})"

        # 2) If a replacement suggestion exists, compare changed word(s) between original and suggestion
        if first_sugg:
            sugg_parts = [strip_token_punctuation(p) for p in first_sugg.split() if strip_token_punctuation(p)]
            orig_parts = [strip_token_punctuation(p) for p in parts if strip_token_punctuation(p)]
            # If word counts match, check ONLY the tokens that actually mutated!
            if len(orig_parts) == len(sugg_parts):
                changed_orig = [o for o, s in zip(orig_parts, sugg_parts) if o != s]
                if not changed_orig:
                    return False, ""
                reasons: list[str] = []
                for co in changed_orig:
                    ok, rsn = self._match_single_word(co, has_suggestion=True, dynamic_club_names=club_set)
                    if not ok:
                        # A non-protected token actually mutated (e.g. '풀엇다'->'풀었다') -> DO NOT HIDE!
                        return False, ""
                    reasons.append(rsn)
                return True, reasons[0]

            # Word count changed (spacing split/merge): only skip if ALL tokens in orig_parts are protected
            # or it's specifically "<student_name> 학생" / "<student_name> <particle>"
            if len(orig_parts) == 2 and orig_parts[1] in ("학생", "학생은", "학생이", "학생의", "학생을"):
                ok0, rsn0 = self._match_single_word(orig_parts[0], has_suggestion=True, dynamic_club_names=club_set)
                if ok0:
                    return True, rsn0
            # Never hide multi-word spacing/typo phrases containing non-protected words!
            return False, ""

        # 3) No suggestion offered: skip ONLY if every token is protected (or student_name + '학생')
        if len(parts) == 2 and strip_token_punctuation(parts[1]) in ("학생", "학생은", "학생이", "학생의", "학생을"):
            ok0, rsn0 = self._match_single_word(strip_token_punctuation(parts[0]), has_suggestion=False, dynamic_club_names=club_set)
            if ok0:
                return True, rsn0

        all_reasons: list[str] = []
        for p in parts:
            pc = strip_token_punctuation(p)
            ok, rsn = self._match_single_word(pc, has_suggestion=False, dynamic_club_names=club_set)
            if not ok:
                return False, ""
            all_reasons.append(rsn)
        return (True, all_reasons[0]) if all_reasons else (False, "")
