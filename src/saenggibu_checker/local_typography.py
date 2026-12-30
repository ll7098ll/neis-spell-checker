"""Local spacing and usage prompts for Korean school narratives.

All offsets are in the supplied text. Only particle spacing with a clear
grammatical cue is eligible for preselection. The second set is for review.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from .whitelist import KOREAN_PARTICLES

_LEFT = r"(?<![가-힣a-zA-Z0-9])"
_RIGHT = r"(?![가-힣a-zA-Z0-9])"
_PAIRS = (
    ("'", "'"), ('"', '"'), ("‘", "’"), ("“", "”"), ("「", "」"),
    ("『", "』"), ("《", "》"), ("〈", "〉"), ("【", "】"),
)
_QUOTED = re.compile("|".join(
    re.escape(left) + "[^" + re.escape(right) + r"\n]+" + re.escape(right)
    for left, right in _PAIRS
))
_LABEL_PREFIX = re.compile(
    r"(?:활동명|동아리명|부서명|행사명|프로그램명|수업명|주제|제목|작품명|표어)\s*[:：]\s*$"
)
_LABEL_AFTER = re.compile(
    r"^\s*(?:동아리|캠페인|경연|대회|행사|프로그램|프로젝트|실천\s*주간|표어|활동명|읽기\s*활동)"
)
_LABEL_BRACKETS = re.compile(r"[\[(][^()\[\]\n]{1,40}[)\]]")


def quotation_ranges(text: str) -> list[tuple[int, int]]:
    return [m.span() for m in _QUOTED.finditer(text)]


def is_activity_label(text: str, start: int, end: int) -> bool:
    if _LABEL_PREFIX.search(text[max(0, start - 24):start]) or _LABEL_AFTER.match(text[end:end + 20]):
        return True
    return any(a.start() <= start and a.end() >= end for a in
               _LABEL_BRACKETS.finditer(text, max(0, start - 42), end + 42))


# A detached 보다 can be a verb. Limit the suggestion to explicit
# comparisons and to nouns used as measurements, shapes, or reference points.
_COMPARISON = re.compile(
    _LEFT + r"(?P<base>선|직선|곡선|선분|점|도형|그림|길이|높이|크기|무게|기준|예상|어제|작년|처음)"
    r" (?P<josa>보다(?:는|도)?)"
    r"(?= +(?:더(?:욱)?(?:\s|$)|덜\s|훨씬|조금\s+더|길[고게다어]|긴\s|"
    r"[짧높낮넓좁많적작][고게다은아어이음지으]|크[고게다]|큰\s|빠르|빠른|느린))"
)
_START_POINT = re.compile(
    _LEFT + r"(?P<base>[가-힣]{1,14}에서|처음|지금|오늘|내일|어제|아침|저녁|다음|지난주)"
    r" (?P<josa>부터(?:는|도|만)?|부턴)" + _RIGHT
)


def particle_spacing(text: str) -> Iterator[tuple[int, int, str, str]]:
    """Do not consume the following word when the particle is detached."""
    for pattern in (_COMPARISON, _START_POINT):
        for m in pattern.finditer(text):
            yield m.start(), m.end(), m["base"] + m["josa"], (
                f"조사 '{m['josa']}'는 앞말에 붙여 씁니다."
            )


_PARTICLE_FORMS = set(KOREAN_PARTICLES) | {
    "으로서", "으로써", "으로부터", "에서도", "에선", "에서부터", "로는", "로서", "로써",
    "이다", "이며", "이고", "이라는", "이어서", "이라서", "이라며", "뿐", "만의",
}
_PARTICLE = r"(?P<particle>(?:" + "|".join(sorted(_PARTICLE_FORMS, key=lambda s: (-len(s), s))) + r")?)"
_REVIEW_NOUNS = {
    "밤 하늘": "밤하늘",
    "일상 생활": "일상생활",
    "아껴쓰기": "아껴 쓰기",
    "계란 껍질": "계란 껍데기",
    "달걀 껍질": "달걀 껍데기",
}
_NOUN = re.compile(_LEFT + "(?P<noun>" + "|".join(_REVIEW_NOUNS) + ")" + _PARTICLE + _RIGHT)
_EGG_PARTICLES = {
    "을": "를", "이": "가", "은": "는", "과": "와", "과는": "와는",
    "으로": "로", "으로는": "로는", "으로써": "로써", "으로서": "로서",
    "으로부터": "로부터", "이나": "나", "이랑": "랑",
    "이라고": "라고", "이라는": "라는", "이라서": "라서", "이라며": "라며", "이야": "야",
}
_MODIFIER = re.compile(
    _LEFT + r"(?P<base>조리|의미)(?P<verb>있(?:게|는|고|어|으며|음|다|도록|어서))" + _RIGHT
)
_SOUND = re.compile(_LEFT + r"소리(?P<verb>내(?:어|어서|며|고|는|기|도록))" + _RIGHT)
_AUXILIARY = re.compile(
    _LEFT + r"(?P<base>[가-힣]{2,10}(?:해|시켜)|떠올려)"
    r"(?P<aux>보(?:고자|고|며|면서|니|는|기|지|아|면|게|려고)|본|봄|보았(?:음|다|고)|봤(?:음|다|고))"
    + _RIGHT
)
_REVIEW_SPACE = "단어 경계와 문맥을 확인한 후 띄어쓰기를 선택하세요."
_REVIEW_AUX = "시도하는 뜻의 보조 용언 ‘보다’인지 살펴보고 띄어쓰기를 확인하세요."
_REVIEW_EGG = "알의 단단한 겉부분을 가리키면 ‘껍데기’가 알맞습니다. 관찰한 대상을 확인하세요."


def review_spacing(text: str) -> Iterator[tuple[int, int, str, str]]:
    """Keep an attached particle in the original range and the suggested text."""
    for m in _NOUN.finditer(text):
        noun = m["noun"]
        particle = m["particle"]
        egg = noun.endswith("껍질")
        if egg:
            particle = _EGG_PARTICLES.get(particle, particle)
        yield m.start(), m.end(), _REVIEW_NOUNS[noun] + particle, _REVIEW_EGG if egg else _REVIEW_SPACE
    for pattern in (_MODIFIER, _SOUND, _AUXILIARY):
        for m in pattern.finditer(text):
            auxiliary = pattern is _AUXILIARY
            boundary = m.start("aux" if auxiliary else "verb")
            yield (m.start(), m.end(), text[m.start():boundary] + " " + text[boundary:m.end()],
                   _REVIEW_AUX if auxiliary else _REVIEW_SPACE)


def typography_reference() -> list[str]:
    pairs = {**_REVIEW_NOUNS, "조리있게": "조리 있게", "의미있게": "의미 있게",
             "소리내어": "소리 내어", "조사해보고": "조사해 보고", "떠올려보며": "떠올려 보며",
             "표현해보고": "표현해 보고", "탐색해보고": "탐색해 보고", "연결시켜보고": "연결시켜 보고"}
    return [f"{a} → {b}  (문맥 확인)" for a, b in pairs.items()] + [
        "비교 표현에서 선 보다 → 선보다", "앞에서 부터 → 앞에서부터",
    ]
