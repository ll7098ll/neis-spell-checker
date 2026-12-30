"""Conservative, offline spelling suggestions for elementary school narratives."""
from __future__ import annotations

import re
from functools import lru_cache
from collections.abc import Iterator, Mapping

# A stem may be followed by a Korean inflection. Other entries must end at
# a boundary or a known particle, never in the middle of a compound word.
_NOUNS = """
됌 됨   됀 된   돼어 되어   돼는 되는   했슴 했음   했읍니다 했습니다
할려고 하려고   설겆이 설거지   댓가 대가   갯수 개수   촛점 초점
제작년 재작년   쉽상 십상   통채 통째   눈쌀 눈살   번번히 번번이
따뜻히 따뜻이   가까히 가까이   높히 높이   깊히 깊이   꾸준이 꾸준히
더우기 더욱이   옳바른 올바른   걸맞는 걸맞은   익숙치 익숙지   넉넉치 넉넉지
베품 베풂   눈에띠는 눈에띄는   띄어난 뛰어난
어울어짐 어우러짐   어떡게 어떻게   희노애락 희로애락   분명이 분명히   뚜렷히 뚜렷이
서슴치 서슴지   장난장이 장난쟁이   확율 확률   뒷풀이 뒤풀이   윗층 위층   윗쪽 위쪽
뒷편 뒤편   햇님 해님   등교길 등굣길   노래말 노랫말   존대말 존댓말   혼자말 혼잣말
나무잎 나뭇잎   나무가지 나뭇가지   꼭지점 꼭짓점   자리수 자릿수   최대값 최댓값
최소값 최솟값   덧샘 덧셈   뺄샘 뺄셈   곱샘 곱셈   나눗샘 나눗셈   떡볶기 떡볶이
찌게 찌개   숨박꼭질 숨바꼭질   소꼽놀이 소꿉놀이   윳놀이 윷놀이   재기차기 제기차기
술레 술래   파트너쉽 파트너십   레크레이션 레크리에이션   에니메이션 애니메이션
케릭터 캐릭터   켐페인 캠페인   플랭카드 플래카드   발란스 밸런스   데이타 데이터
센타 센터   텔레비젼 텔레비전   비젼 비전   쥬니어 주니어   쟝르 장르   챠트 차트
쉐프 셰프   싸이클 사이클   써클 서클   심포지움 심포지엄   나레이션 내레이션
클라이막스 클라이맥스   뱃지 배지   매니아 마니아   배드민튼 배드민턴   플룻 플루트
바이얼린 바이올린   템버린 탬버린   훌라우프 훌라후프   리모콘 리모컨   스폰지 스펀지
커텐 커튼   타올 타월   컨텐츠 콘텐츠   프리젠테이션 프레젠테이션   스케쥴 스케줄
워크샵 워크숍   로보트 로봇   디지탈 디지털   팜플렛 팸플릿   레포트 리포트
앙케이트 앙케트   초콜렛 초콜릿   쥬스 주스   화이팅 파이팅   케잌 케이크
악세사리 액세서리   컨셉 콘셉트   타겟 타깃   미스테리 미스터리   넌센스 난센스
부페 뷔페   까페 카페   테잎 테이프   쇼파 소파
"""
_STEMS = """
희안 희한   두두러 두드러   으젓 의젓   돗보 돋보   깨닳 깨달   치뤘 치렀
바꼈 바뀌었   사겼 사귀었   열심이하 열심히하   열심이함 열심히함
"""
# Context-dependent pairs are always left unchecked, including when Hancom
# separately proposes an automatic replacement of that same word.
_REVIEW = """
모듬 모둠   금새 금세   설레임 설렘   뒤쳐짐 뒤처짐   문안함 무난함   들어남 드러남
그럼으로 그러므로   되어짐 됨   이끔 이끎   낳아짐 나아짐   예기를 얘기를
회손 훼손   카운셀 카운슬   가르켜 가르쳐   건들이 건드리   당췌 당최
"""
_PHRASES = {
    "않함": "안 함", "할수": "할 수", "그리고나서": "그리고 나서",
    "눈에띠는": "눈에 띄는", "미소를띄고": "미소를 띠고", "역할을맞아": "역할을 맡아",
    "열심이함": "열심히 함", "열심이하": "열심히 하", "않되": "안 되",
    "삼가하": "삼가", "흥미를돋구": "흥미를 돋우", "역할을 맞아": "역할을 맡아",
    "미소를 띄고": "미소를 띠고", "눈에 띠는": "눈에 띄는", "흥미를 돋구": "흥미를 돋우",
}
_ENDINGS = {"됬": "됐", "되요": "돼요", "됀": "된", "돼는": "되는", "돼어": "되어"}


def _parse(text: str) -> dict[str, str]:
    words = iter(text.split())
    return dict(zip(words, words, strict=True))


_STEM_MAP = _parse(_STEMS)
_CAUTION = _parse(_REVIEW)
_BUILTINS = {**_parse(_NOUNS), **_STEM_MAP, **_CAUTION, **_PHRASES}
_LEFT = r"(?<![가-힣a-zA-Z0-9])"
_RIGHT = r"(?![가-힣a-zA-Z0-9])"
_PARTICLE = (
    r"(?:들)?(?:에게서|에서는|에서|에는|에도|에|에게|께서|께|은|는|이|가|을|를|의|"
    r"와|과|도|만|이나|나|부터|까지|처럼|보다|마다|조차|으로서|으로써|으로|로|하고|"
    r"이라며|이라서|라고|이라고|이며|이고|이지만|이다|입니다|임|인|인데|일|적인|적)?"
)
_STEM_KEYS = frozenset(_STEM_MAP) | {
    "흥미를돋구", "흥미를 돋구", "삼가하", "않되", "건들이", "가르켜", "할수",
}
_REVIEW_KEYS = frozenset(_CAUTION) | frozenset(_PHRASES) | {
    "깨닳", "떡볶기", "덧샘", "찌게", "분명이", "높히", "깊히", "통채", "번번히",
}


@lru_cache(maxsize=8)
def _pattern(keys: tuple[str, ...], builtin: bool) -> re.Pattern[str]:
    def choices(items):
        return "|".join(re.escape(k) for k in sorted(items, key=len, reverse=True))

    stems = [w for w in keys if builtin and w in _STEM_KEYS]
    nouns = [w for w in keys if w not in _STEM_KEYS or not builtin]
    parts = []
    if nouns:
        parts.append(r"(?P<noun>" + choices(nouns) + ")" + _PARTICLE + _RIGHT)
    if stems:
        parts.append(r"(?P<stem>" + choices(stems) + r")[가-힣]*" + _RIGHT)
    return re.compile(_LEFT + "(?:" + "|".join(parts) + ")")


_END_RE = re.compile(_LEFT + r"[가-힣]{0,12}?(?P<suffix>됬[가-힣]*|되요|됀|돼는|돼어)" + _RIGHT)


def suggestions(text: str, school: Mapping[str, str] | None = None) -> Iterator[tuple[int, int, str, bool]]:
    """Yield span and replacement including the original particle or inflection."""
    builtin = school is None
    pairs = _BUILTINS if builtin else school
    if not pairs:
        return
    for m in _pattern(tuple(k for k in pairs if k), builtin).finditer(text):
        if not m.lastgroup:
            continue
        key = m.group(m.lastgroup)
        if builtin and key == "할수" and not re.fullmatch(r"할수(?:있[가-힣]*|없[가-힣]*|도|는|가)?", m[0]):
            continue
        if builtin and key == "할수" and m[0].startswith(("할수있", "할수없")):
            yield *m.span(), "할 수 " + m[0][2:], True
            continue
        if builtin and key == "깨닳" and m[0].startswith("깨닳음"):
            yield *m.span(), "깨달음" + m[0][3:], False
            continue
        fixed = pairs[key] + m[0][len(key):]
        if builtin and key == "않되":
            fixed = {"않되요": "안 돼요", "않되서": "안 돼서", "않되면": "안 되면"}.get(m[0], fixed)
        if fixed != m[0]:
            yield *m.span(), fixed, builtin and key in _REVIEW_KEYS
    if builtin:
        for m in _END_RE.finditer(text):
            if m[0] == "안되요":  # handled by the spaced contraction rule
                continue
            suffix = m["suffix"]
            key = "됬" if suffix.startswith("됬") else suffix
            yield *m.span(), m[0][:-len(suffix)] + _ENDINGS[key] + suffix[len(key):], False


def spelling_reference() -> list[str]:
    from .korean_checker import _UNAMBIGUOUS_TYPO_RULES
    from .local_typography import typography_reference
    lines = [f"{a} → {b}" + ("  (문맥 확인)" if a in _REVIEW_KEYS else "")
             for a, b in {**_BUILTINS, **_ENDINGS}.items()]
    lines.extend(desc for _, _, desc in _UNAMBIGUOUS_TYPO_RULES)
    lines.extend(typography_reference())
    return sorted(set(lines))
