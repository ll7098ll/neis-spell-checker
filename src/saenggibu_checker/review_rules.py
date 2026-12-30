"""100% Local, Dictionary-Free Structural & Contextual NEIS School-Record Review Engine.

Works accurately even with COMPLETELY EMPTY user dictionaries (`forbidden_words=[]`,
`negative_behavior_words=[]`, `whitelist_words=[]`):
1. 타 학생 이름 혼입 감지 (Cross-student copy-paste contamination using auto-extracted class roster)
2. 기재 금지어 — 구조·접미사·문맥 결합 엔진 (대학명, 외부 기관/장소, 수상/서열/인증시험,
   부모·친인척 직업 Co-occurrence, 외부 강사/특정 인명, 상호·플랫폼·URL; 교육청·일상복합어·'보여 줌' 자동 예외)
3. 명사형 어미 종결 고도화 + 마침표 누락 (인용문 내부 마침표 보호로 오탐 제거)
4. 영문 표기 제한 (영어 교과·화학식·수학기호·도서명 인용·허용 명사/단위·동적 동아리명 자동 예외)
5. 특수문자 지양 (수학·도형·장식 기호 및 이모지 검출)
6. [행동특성 및 종합의견] 부정적 행동특성 누가기록 확인 (긍정 전환/부정 반전 문맥 필터 + 구문 패턴)
7. 괄호·따옴표 짝 불일치
8. 나이스 영역별 바이트(UTF-8) 용량 초과 점검
9. 복붙·중복 문장 및 연접 어휘 반복 감지
10. 서술 시점과 불가능한 달력 날짜 점검

Text findings refer to a precise HWPX source range. Missing fields, aggregate
statistics and unverified ranges remain review-only.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from datetime import date

from saenggibu_checker.class_checks import class_checks, domain, split_subjects
from saenggibu_checker.korean_checker import get_kiwi, sentence_ranges
from saenggibu_checker.rule_catalog import RecordView, record_views
from saenggibu_checker.models import (
    CellRecord,
    LocalRuleIssue,
    OfficerRecord,
    RuleSeverity,
    StitchedParagraph,
)
from saenggibu_checker.neis_filter import (
    detect_area_tag_in_line,
    strip_neis_system_lines,
)
from saenggibu_checker.officer_checker import (
    analyze_officer_records,
    find_officer_protected_spans,
)
from saenggibu_checker.settings import (
    DEFAULT_ALLOWED_ENGLISH_NOUNS,
    DEFAULT_ALLOWED_UNITS,
)
from saenggibu_checker.whitelist import (
    KOREAN_PARTICLES,
    _COMMON_2CHAR_NOUNS_GUARD,
    normalize_hwp_token,
)

# ======================================================================
# Nominal Ending Patterns
# ======================================================================
POLITE_OR_PLAIN_ENDING_RE = re.compile(
    r"(?:습니다|ㅂ니다|니다|었다|았다|였다|했다|한다|된다|있다|없다|이다|갔다|왔다|봤다|줬다|겠다"
    r"|다|요|죠|네요|까요|나요|구나|군)[.!?]$"
)


def is_nominal_ending_sentence(sentence: str) -> bool:
    """Return True if sentence ends with a Korean nominal ending (~함., ~임., ~앎., ~만듦., ~즐김., ~기.)."""
    s = sentence.strip().rstrip("\"'”’)]」』")
    if not s.endswith(".") or len(s) < 2:
        return False
    last_ch = s[-2]
    if last_ch == "기" and len(s) >= 3 and "가" <= s[-3] <= "힣":
        return True
    if "가" <= last_ch <= "힣":
        jong = (ord(last_ch) - 0xAC00) % 28
        if jong in (10, 16):  # ㄻ (10) or ㅁ (16)
            return True
    return False


# ======================================================================
# Official Education Institution Exception & Everyday Compound Guards
# ======================================================================
EDU_INSTITUTION_ALLOW_RE = re.compile(
    r"(?:대한민국\s*)?(?:교육부|[가-힣]{0,5}교육청|[가-힣]{0,5}교육지원청"
    r"|[가-힣]{0,6}과학교육원|[가-힣]{0,6}교육연수원|[가-힣]{0,6}교육과학연구원"
    r"|[가-힣]{0,6}교육정보원|[가-힣]{0,6}유아교육진흥원|[가-힣]{0,6}학생교육원"
    r"|[가-힣]{0,6}학생교육문화원|[가-힣]{0,6}학생수련원|[가-힣]{0,6}교육연구원"
    r"|[가-힣]{0,6}교육도서관|[가-힣]{0,6}교육문화회관|[가-힣]{0,6}학생교육문화관"
    r"|국립특수교육원|국립국제교육원|국사편찬위원회|대한민국학술원|[가-힣]{0,6}교육연구정보원)"
)

FORBIDDEN_FALSE_POSITIVE_COMPOUNDS: dict[str, tuple[str, ...]] = {
    "의사": ("의사소통", "의사 소통", "의사결정", "의사 결정", "의사표현", "의사 표현", "의사전달", "의사 전달", "의사를 표현", "의사를 밝", "의사를 전달"),
    "검사": ("건강검사", "건강 검사", "적성검사", "적성 검사", "심리검사", "심리 검사", "진로검사", "진로 검사", "맞춤법 검사", "맞춤법검사", "자가검사", "성격검사", "체력검사", "시력검사", "안전검사", "학습유형검사", "검사하", "검사를 받", "검사를 통"),
    "교수": ("교수-학습", "교수학습", "교수·학습", "교수법", "교수 방법", "교수방법"),
    "사장": ("행사장", "봉사장소", "봉사 장소", "전시장", "역사장", "공사장", "경사장"),
    "학원": ("과학원", "문학원", "교육원", "장학원"),
    "수상": ("수상 안전", "수상안전", "수상 스포츠", "수상스포츠", "수상 구조", "수상구조", "수상 레저", "수상레저", "수상 생태", "수상생태", "수상 교통"),
    "동상": ("동상 예방", "동상예방", "이순신 동상", "위인 동상", "동상을 세", "동상 건립"),
    "금상": ("금상첨화",),
    "의대": ("회의대", "논의대", "창의대"),
    "치대": ("가치대", "설치대", "위치대"),
    "약대": ("공약대", "조약대", "도약대"),
    "외대": ("제외대", "예외대"),
    "체대": ("단체대", "매체대", "주체대", "기체대", "액체대", "고체대", "물체대"),
    "교대": ("교대근무", "교대 근무", "교대로", "교대하"),
    "판사": ("비판사", "심판사"),
}

# Korean right-boundary helper: matches end-of-word OR common attached Korean postposition ending at a word boundary!
_KO_END = (
    r"(?=$|[^가-힣]|(?:에서는|에서도|으로는|에게는|로부터|이라는|이라고|에게서"
    r"|께서|에서|으로|에게|한테|부터|까지|처럼|보다|이나|이며|이고|이라|이랑|하고|와는|과는"
    r"|은|는|이|가|을|를|와|과|의|에|로|도|만|께|임|인|이다|이며|임을|이신|이심|이었음)(?![가-힣]))"
)

# ======================================================================
# Built-in Structural Forbidden Patterns (Zero User Dictionary Required!)
# ======================================================================
_GENERIC_UNIV_PREFIXES = {
    "일반", "국내", "해외", "유명", "여러", "각종", "주요", "해당", "관심", "목표", "희망", "우리", "모교", "인근", "지역", "종합", "전문", "사이버",
}
_UNIV_FULL_RE = re.compile(rf"(?<![가-힣A-Za-z])([가-힣A-Za-z]{{2,12}})대학[교원]{_KO_END}")
_UNIV_SHORT_SUFFIX_RE = re.compile(
    rf"(?<![가-힣])([가-힣]{{0,5}}(?:여대|교대|과기대|공대|의대|치대|한의대|약대|수의대|사범대|외대|체대|예대|음대|미대)){_KO_END}"
)
_UNIV_KNOWN_KO_RE = re.compile(
    rf"(?<![가-힣])("
    r"서울대|연세대|고려대|서강대|성균관대|한양대|중앙대|경희대|시립대|건국대|동국대|홍익대|숙명여대|이화여대"
    r"|부산대|경북대|전남대|전북대|충남대|충북대|강원대|제주대|인하대|아주대|단국대|국민대|숭실대|세종대|명지대|가천대"
    r"|카이스트|포스텍|유니스트|디지스트|지스트|교원대"
    rf"){_KO_END}"
)
_UNIV_KNOWN_EN_RE = re.compile(
    r"(?<![A-Za-z0-9])(KAIST|POSTECH|UNIST|DGIST|GIST|KENTECH|MIT|UCLA|SNU)(?![A-Za-z0-9])"
)
_UNIV_CTX_RE = re.compile(r"(?<![가-힣])([가-힣]{2,4}대)(?=\s*(?:입학|진학|합격|탐방|견학|캠프|교수|박사|주최|주관|부설|캠퍼스|학과))")
_NON_UNIV_DAE = {"세대", "시대", "초대", "기대", "거대", "막대", "최대", "확대", "증대", "광대", "상대", "반대", "연대", "부대", "무대", "교대", "대대", "소대", "중대", "함대", "군대", "등대", "침대", "온대", "열대", "한대", "지대"}

# External Institution / Venue / Corporation structural suffix patterns
_GENERIC_INST_PREFIXES = {
    "학교", "교내", "학급", "교실", "우리", "여러", "지역", "인근", "주변", "다양한", "각종", "관련", "해당",
    "가상", "미래", "온라인", "디지털", "작은", "어린이", "청소년", "학생", "생태", "역사", "자연",
    "미술", "과학", "생활", "진로", "문화", "예술", "환경", "안전", "건강", "독서", "수학", "영어",
    "국어", "사회", "음악", "체육", "마을", "동네", "공공", "전통", "현대", "민속", "세계", "우주",
    "곤충", "공룡", "바다", "해양", "동물", "식물", "화석", "천문", "로봇", "코딩", "창의", "탐구",
    "모의", "미니", "사이버", "스마트", "에코", "그린", "힐링", "행복", "꿈", "희망",
    "도로", "건축", "토목", "건설", "보수", "방음", "인테리어", "중앙", "시중", "저축", "칭찬",
    "시간", "생명", "종자", "혈액", "기후", "동화", "감정", "추억", "산업", "염색", "종이", "원단",
}
_NEW_INST_SUFFIX = (
    r"도서관|소방서|경찰서|우체국|시청|구청|군청|주민센터|행정복지센터|병원|마트"
    r"|수련원|수련관|교육원|회관|문화원|센터"
)
_INST_SUFFIX_RE = re.compile(
    rf"(?<![가-힣A-Za-z0-9])([가-힣A-Za-z0-9]{{2,12}}?)"
    rf"(박물관|미술관|과학관|기념관|체험관|전시관|아트센터|문화센터|복지관|청소년수련관"
    rf"|연구소|연구원|재단|협회|학회|연맹|공사|공단|진흥원|은행|신문사|방송국|출판사|주식회사|{_NEW_INST_SUFFIX}){_KO_END}"
)
_INST_SPACED_RE = re.compile(
    rf"(?<![가-힣])([가-힣]{{2,8}})\s+(아트센터|문화센터|박물관|미술관|과학관|기념관|체험관|복지관|연구소|연구원|재단){_KO_END}"
)
_CORP_MARK_RE = re.compile(r"(?:㈜|\(주\))\s*[가-힣A-Za-z0-9]{1,12}")
_INTL_ORG_KO_RE = re.compile(
    rf"(?<![가-힣])("
    r"유네스코|유니세프|굿네이버스|월드비전|초록우산|적십자|세이브더칠드런|커리어넷"
    r"|한국민속촌|에버랜드|롯데월드|서울랜드|코엑스|킨텍스|벡스코|예술의전당"
    rf"){_KO_END}"
)
_INTL_ORG_EN_RE = re.compile(
    r"(?<![A-Za-z0-9])(UNESCO|OECD|UN|UNICEF|WHO|FAO|WTO|IMF)(?![A-Za-z0-9])"
)

# Awards, rankings, competitions, certifications & private education
# Strict Hangul word boundaries prevent false positives on everyday words like 활동상/임금상승/성장원리/영상장비/검은상자/수상가옥!
_AWARD_COMPETITION_RE = re.compile(
    rf"(?:"
    r"제?\d+회\s*[가-힣A-Za-z0-9·\s]{1,14}(?:대회|경시대회|경시|올림피아드|콩쿠르|공모전)"
    r"|(?:전국|교외|외부|국제|시·?도|광역)\s*[가-힣\s]{0,12}(?:대회|경시대회|올림피아드|콩쿠르|공모전)"
    r"|(?<!\d)[1-3](?:등|위)(?:\s*(?:을|를|에|으로|수상|입상|차지|기록|달성|획득))"
    rf"|(?<![가-힣])(?:최우수상|우수상|장려상|금상|은상|동상|특별상|입선|장원|교외상|표창장?|메달|상장|대상\s*수상|대회\s*수상|(?:수상|입상)(?:함|했|하였|하여|하고|하)?){_KO_END}"
    r")"
)
_CERT_PRIV_KO_RE = re.compile(
    rf"(?<![가-힣])("
    r"공인어학시험|토익|토플|텝스|아이엘츠|오픽|한국사능력검정|한자급수|컴퓨터활용능력|컴활|정보처리기능사"
    r"|자격증|모의고사|학원|과외|선행학습|특목고|자사고|장학금|특허\s*출원|논문\s*등재"
    rf"){_KO_END}"
)
_CERT_PRIV_EN_RE = re.compile(
    r"(?<![A-Za-z0-9])((?i:TOEIC|TOEFL|TEPS|IELTS|OPIc|HSK|JLPT|ITQ|DIAT|GTQ)|SAT|ACT|AP|KCI|SCI|SCOPUS)(?![A-Za-z0-9])"
)
_GRADE_CERT_RE = re.compile(r"(?:[가-힣]{2,8}\s*)?[1-9]급(?:을|에)?\s*(?:자격|인증|취득|합격|획득)")
_LANG_EXAMS = frozenset((
    "공인어학시험", "토익", "토플", "텝스", "아이엘츠", "오픽", "한자급수",
    "TOEIC", "TOEFL", "TEPS", "IELTS", "OPIC", "HSK", "JLPT",
))
_LICENSE_EXAMS = frozenset((
    "ITQ", "DIAT", "GTQ", "한국사능력검정", "컴퓨터활용능력", "컴활", "정보처리기능사", "자격증",
))


def _exam_rule(word: str) -> str:
    code = word.upper()
    if word == "장학금":
        return "ban-scholar"
    if word.startswith("논문"):
        return "ban-paper"
    if word.startswith("특허"):
        return "ban-ip"
    if code in _LANG_EXAMS or word.startswith("한자"):
        return "ban-lang"
    if code in _LICENSE_EXAMS or word.startswith(("한국사", "컴퓨터활용능력")):
        return "ban-license"
    return "ban-cert"

# Commercial brands / platforms / SW (built-in MOE examples + URL/domain + MixedCase brand pattern)
_BRAND_SW_KO_RE = re.compile(
    rf"(?<![가-힣])("
    r"유튜브|엔트리|스크래치|카훗|패들렛|캔바|미리캔버스|챗GPT|챗지피티|네이버|구글\s*클래스룸|구글"
    r"|카카오톡|카톡|인스타그램|인스타|틱톡|로블록스|마인크래프트|아두이노|마이크로비트|노션|티처블머신"
    r"|클래스팅|하이클래스|띵커벨|멘티미터|망고보드|파워포인트|포토샵|프리미어|피그마"
    r"|디스코드|코파일럿|제미나이|클로드|아이패드|맥북|갤럭시탭"
    rf"){_KO_END}"
)
_BRAND_SW_EN_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"YouTube|Zoom|Scratch|Kahoot|Padlet|Canva|ChatGPT|TikTok|Roblox|Minecraft|Arduino|Notion|PowerPoint|Figma|iPad|MacBook"
    r")(?![A-Za-z0-9])"
)
# Safe Zoom ('줌') matcher: NEVER false-positives on Korean verb '보여 줌.', '알려 줌.', '도와 줌.'!
_ZOOM_KO_RE = re.compile(
    r"(?<![가-힣])줌(?=\s*(?:\(Zoom\)|으로|을|에서|화상|수업|회의|미팅|링크|접속|플랫폼|프로그램|앱))"
)
_URL_DOMAIN_RE = re.compile(
    r"(?:https?://\S+|www\.\S+|(?<![A-Za-z0-9])[A-Za-z0-9\-]{2,}\.(?:com|co\.kr|kr|net|org|io|app|ai)(?![A-Za-z0-9]))",
    re.IGNORECASE,
)

# Family + Occupation Co-occurrence (zero false positive on '부모님께 감사함' or '장래희망이 의사임'!)
_FAMILY_TERM_RE = re.compile(
    rf"(?<![가-힣])(부모님|부모|아버지|어머니|아빠|엄마|부친|모친|조부모|할아버지|할머니|친척|삼촌|외삼촌|이모|고모|큰아버지|작은아버지|보호자|학부모){_KO_END}"
)
_OCCUPATION_STATUS_RE = re.compile(
    rf"(?<![가-힣A-Za-z])(변호사|판사|검사|한의사|치과의사|의사|약사|수의사|간호사|교수|박사|변리사|회계사|세무사|건축가"
    r"|교사|교장|교감|공무원|군인|경찰|소방관|기업인|사업가|대표이사|사장|임원|CEO|회사원|개발자|디자이너|기자|PD|아나운서"
    rf"|법원|검찰|병원|대기업|회사|사업을?\s*운영|근무|재직|출신|직장){_KO_END}"
)

# External instructor / named person + title
_INSTRUCTOR_RE = re.compile(
    rf"(?:(?:외부|초청|전문|초빙|방과후)\s*강사(?:님)?|(?<![가-힣])강사(?:님)?{_KO_END})"
)
_NAMED_PERSON_TITLE_RE = re.compile(
    rf"(?<![가-힣])([가-힣]{{2,4}})\s+(강사|교수|박사|대표|원장|관장)(?:님)?{_KO_END}"
)
_NAMED_PERSON_SKIP_PREFIX = {"담임", "선생", "학생", "우리", "학급", "학교", "학년", "전교", "전문", "외부", "초청", "대학", "연구", "미래", "사회", "교육", "학부모", "동아리", "모둠"}

# ======================================================================
# English Limit & Math/Science/Book Exceptions
# ======================================================================
ENGLISH_TOKEN_RE = re.compile(r"(?<![A-Za-z])([234][Dd]|[A-Za-z][A-Za-z0-9]*(?:[-'][A-Za-z0-9]+)*)(?![A-Za-z])")
_SCI_CHEM_ALLOW_RE = re.compile(
    r"^(?:H2O|CO2|O2|N2|H2|O3|NaCl|HCl|NaOH|CaCO3|NH3|CH4|NO2|SO2|pH|DNA|RNA|mRNA|ATP|ADP|Rh|UV|LED|LCD|OLED|CPU|GPU|RAM|ROM|SSD|USB|HDMI|Wi-?Fi|HTML|CSS|SQL|JSON|XML|PDF|QR|3D|2D|4D|VR|AR|XR|AI|SW|IoT|ICT|STEAM|STEM|ESG|SDGs?|OECD|BMI|CPR|AED|SOS)$",
    re.IGNORECASE,
)
_EXTRA_ALLOWED_UNITS = {"s", "min", "h", "hr", "ppm", "ppb", "bpm", "mol", "Pa", "kPa", "hPa", "N", "J", "kJ", "Wh", "kWh", "mA", "kV", "MHz", "GHz", "TB", "px", "fps", "dpi"}

# ======================================================================
# Discouraged Special Characters & Emojis
# ======================================================================
DISCOURAGED_SYMBOL_RE = re.compile(
    r"[+×÷=≠≤≥±√∞∴∵∠⊥∥○△□◇◎●▲■◆★☆♥♡※▶▷◀◁☞◈▣▦→←↑↓↔♣♠♦▼▽]|->|=>|[\U0001F300-\U0001FAFF]"
)

# ======================================================================
# Negative Behavior Polarity Engine (Zero User Dictionary Required!)
# ======================================================================
_NEG_BEHAVIOR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:주의|지도|개선|관심|도움|보완|관찰|상담)(?:이|가)\s*(?:필요|요구)"),
    re.compile(r"(?:집중|조절|참여|적응|소통|준수|표현|관계\s*형성)(?:에|하는\s*데|하기)\s*(?:어려움|미흡|부족|힘들어)"),
    re.compile(r"(?:규칙을\s*어기|지각이\s*잦|결석이\s*잦|이탈이\s*잦|감정\s*기복|감정\s*조절|다소\s*미흡|어려움을\s*겪|부족한\s*편|부족함)"),
    re.compile(r"(?<![가-힣])(산만|충동|공격적?|거친|불성실|소극적|위축|무기력|고집|방해|불안|거부|충돌|다툼|갈등|욕설|따돌림|거짓말)"),
)
_POSITIVE_RESOLUTION_RE = re.compile(
    r"(?:하지\s*않|않고|않으며|않음|없이|극복|해결(?!\s*(?:과정|방법|방안|능력|과제|전략|책))|원만하게|원만히|개선되|줄어들|나아졌|나아지|벗어나|이겨\s*내|이겨내"
    r"|잘\s*다스리|잘\s*조절|겪는\s*친구|(?:도움|지원|관심)이\s*필요한\s*친구|어려워하는\s*친구|어려움을\s*도|어려움을\s*돕|부족함을\s*스스로|부족한\s*부분을\s*스스로"
    r"|갈등을\s*(?:중재|조정|대화로|원만|해결)|갈등\s*상황에서도|위축되지\s*않|불안을\s*덜어)"
)
# Clause boundary splitters so a positive first clause ('포기하지 않고 노력하나') NEVER hides a negative second clause!
_CLAUSE_SPLIT_RE = re.compile(r"(?:[,;]|(?<=[가-힣])(?:으나|지만|이나|하나|는데|지만서도)\s+|\s+(?:하지만|그러나|반면|반면에)\s+)")

# ======================================================================
# Narrative perspective, reduplication and invalid dates
# ======================================================================
_FIRST_PERSON = re.compile(r"(?<!\w)(?:저는|제가|내가|나는|나의|저의|내)(?!\w)")
_ACTIVITY_TITLE = re.compile(
    r"(?:이?라는|이?란)\s*(?:주제|제목|이름|책|그림책|이야기|동시|노래|동화|문장|문구|활동|작품)"
    r"|(?:을|를)\s*(?:주제|제목|소재|화제)로|(?:라고|다고|냐고|자고|겠다며)\s*"
    r"(?:말|외치|써|쓰|적|대답|표현|발표|이야기|소개|설명|다짐|질문|묻|답|읽)"
    r"|(?:라는|다는|냐는|자는)\s*(?:생각|자신감|말|표현|내용|질문|문구|글|다짐|태도)"
    r"|^(?:누구인가|누구일까|어떤\s*사람인지|주인공\s+활동[을에])"
)
_HYPOTHETICAL = re.compile(
    r"만약|가정하|가정해|상상해\s*보|(?:주인공|등장인물|인물)[이가]\s*되[어었]"
    r"|(?:라면|다면|였으면|었으면|았으면|일\s*경우)(?=\s|[,.?!]|$)"
)
_FIRST_PERSON_TOPIC = re.compile(r"^(?:[가-힣]{1,10}(?<![을를])\s+)?[가-힣]{1,12}(?:은|는|엔|론|이|가)\s")
_RELATIVE_PREDICATE = re.compile(
    r"(?:하는|하고픈|싶은|있는|없는|보는|아는|만든|맡은|읽은|고른|배운|느낀|지은|"
    r"해야\s*할|할\s*수\s*있[는을]|할\s*일|했던|[가-힣]{1,12}한)\s"
)
_LEARNING_ACTION = re.compile(r"(?:소개|설명|발표|표현|탐색|비교|조사|관찰|표시|기록|작성|정리)(?:했|하|함)")
_ADJACENT_DUP_WORD_RE = re.compile(r"(?<![가-힣])([가-힣]{2,8})\s+\1(?![가-힣])")
_NATURAL_REDUPLICATIVES = {"하나", "차근", "서로", "각자", "하루", "조금", "때로", "가끔", "점점", "차츰", "모두", "다시"}
_KOREAN_DATE_RE = re.compile(r"(?:(?P<y>20\d{2})\s*년\s*)?(?P<m>\d{1,2})\s*월\s*(?P<d>\d{1,2})\s*일")

# Bracket / Quote pairs to validate balance
_BRACKET_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("(", ")", "소괄호 ()"),
    ("[", "]", "대괄호 []"),
    ("‘", "’", "작은따옴표 ‘’"),
    ("“", "”", "큰따옴표 “”"),
    ("「", "」", "낫표 「」"),
    ("『", "』", "겹낫표 『』"),
    ("《", "》", "겹화살괄호 《》"),
)


def compute_neis_bytes(text: str) -> int:
    """Estimate the NEIS length, counting a real Enter once, including CRLF."""
    value = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return sum(1 if ch.isascii() else 3 for ch in value)


def _byte_limit_for_record(rec: CellRecord, school_level: str) -> tuple[int, str] | None:
    """Return `(max_bytes, domain_label)` for known NEIS narrative columns (handles merged creative columns!)."""
    role = re.sub(r"\s+", "", rec.column_role or "")
    if not role or role in ("본문", "메타", "헤더"):
        return None

    if any(k in role for k in ("출결", "봉사활동", "결석")):
        return None
    if rec.sub_key in ("자율활동", "자율·자치활동", "동아리활동", "진로활동"):
        role = rec.sub_key
    has_jayul = "자율" in role
    has_club = "동아리" in role
    has_jinro = "진로" in role
    domain_cnt = int(has_jayul) + int(has_club) + int(has_jinro)
    if domain_cnt >= 2:
        total_lim = (1500 if has_jayul else 0) + (1500 if has_club else 0) + (2100 if has_jinro else 0)
        parts = [lbl for flag, lbl in ((has_jayul, "자율·자치"), (has_club, "동아리"), (has_jinro, "진로")) if flag]
        return total_lim, f"{'/'.join(parts)}(통합)"
    if has_jinro:
        return 2100, "진로활동"
    if has_jayul:
        return 1500, "자율·자치활동"
    if has_club:
        return 1500, "동아리활동"
    if any(k in role for k in ("행동특성", "종합의견", "행특")):
        return 1500, "행동특성 및 종합의견"
    if any(k in role for k in ("세부능력", "교과학습", "특기사항")):
        # Elementary school often groups multiple subjects into 1 cell when sub_key is absent
        if school_level == "elementary" and not rec.sub_key:
            return 3000, "교과학습발달상황(초등 통합)"
        return 1500, "교과학습발달상황(세특)"
    return None


def _check_neis_byte_limits(
    rec: CellRecord,
    clean_text: str,
    school_level: str,
    *,
    exclude_volunteer: bool = True,
    exclude_club_names: bool = True,
) -> list[tuple[int, int, str]]:
    """Return `[(actual_bytes, max_bytes, domain_label), ...]` for any NEIS byte-limit overflow.

    For merged creative-activity cells containing explicit area tags (`(자율·자치활동)`, `(동아리활동)`, `(진로활동)`),
    splits and checks each domain against its official individual limit (1500B / 1500B / 2100B).
    Otherwise checks `clean_text` against the combined column limit!
    """
    raw_lines = (rec.text or "").splitlines()
    buckets: dict[str, list[str]] = {}
    cur_area = ""
    found_areas: set[str] = set()
    for ln in raw_lines:
        area = detect_area_tag_in_line(ln)
        if area in ("자율", "동아리", "진로"):
            cur_area = area
            found_areas.add(area)
        elif area == "봉사":
            cur_area = "봉사"
            continue
        if cur_area in ("자율", "동아리", "진로"):
            buckets.setdefault(cur_area, []).append(ln)

    if found_areas:
        area_limits = {"자율": (1500, "자율·자치활동"), "동아리": (1500, "동아리활동"), "진로": (2100, "진로활동")}
        overflows: list[tuple[int, int, str]] = []
        for area_k in ("자율", "동아리", "진로"):
            if area_k not in buckets:
                continue
            cleaned_part = strip_neis_system_lines(
                "\n".join(buckets[area_k]),
                exclude_volunteer=exclude_volunteer,
                exclude_club_names=exclude_club_names,
                column_role="동아리활동" if area_k == "동아리" else area_k,
            )
            max_b, dom_label = area_limits[area_k]
            actual_b = compute_neis_bytes(cleaned_part)
            if actual_b > max_b:
                overflows.append((actual_b, max_b, dom_label))
        return overflows

    lim_info = _byte_limit_for_record(rec, school_level)
    if lim_info is None:
        return []
    max_b, dom_label = lim_info
    actual_b = compute_neis_bytes(clean_text)
    if actual_b > max_b:
        return [(actual_b, max_b, dom_label)]
    return []


def _is_inside_edu_institution(text: str, start: int, end: int) -> bool:
    for m in EDU_INSTITUTION_ALLOW_RE.finditer(text):
        if m.start() <= start and end <= m.end():
            return True
    return False


def _is_false_positive_compound(text: str, kw: str, start: int, end: int) -> bool:
    compounds = FORBIDDEN_FALSE_POSITIVE_COMPOUNDS.get(kw)
    if not compounds:
        return False
    win_s = max(0, start - 6)
    win_e = min(len(text), end + 6)
    window = text[win_s:win_e]
    rel_s = start - win_s
    rel_e = end - win_s
    for comp in compounds:
        idx = window.find(comp)
        while idx != -1:
            if idx <= rel_s and rel_e <= idx + len(comp):
                return True
            idx = window.find(comp, idx + 1)
    return False


def _is_behavior_column(rec: CellRecord) -> bool:
    compact_role = re.sub(r"\s+", "", rec.column_role or "")
    return any(k in compact_role for k in ("행동특성", "종합의견", "행특"))


def _is_english_subject(rec: CellRecord) -> bool:
    sk = re.sub(r"\s+", "", rec.sub_key or "")
    role = re.sub(r"\s+", "", rec.column_role or "")
    return "영어" in sk or "영어" in role or "english" in sk.lower()


def _find_quoted_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pat in (
        re.compile(r"《[^》\n]{1,60}》"),
        re.compile(r"『[^』\n]{1,60}』"),
        re.compile(r"「[^」\n]{1,60}」"),
        re.compile(r"“[^”\n]{1,80}”"),
        re.compile(r"‘[^’\n]{1,80}’"),
        re.compile(r'"[^"\n]{1,80}"'),
        re.compile(r"'[^'\n]{1,80}'"),
    ):
        for m in pat.finditer(text):
            spans.append((m.start(), m.end()))
    return spans


def _inside_any_span(s: int, e: int, spans: list[tuple[int, int]]) -> bool:
    return any(qs <= s and e <= qe for qs, qe in spans)


def _overlaps_any_span(s: int, e: int, spans: list[tuple[int, int]]) -> bool:
    return any(s < qe and e > qs for qs, qe in spans)


def _detect_pattern_forbidden(
    clean_text: str,
    club_names: list[str],
    extra_forbidden_words: list[str],
    allowed_orgs: frozenset[str] = frozenset(),
    disabled: frozenset[str] = frozenset(),
) -> list[tuple[int, int, str, str, RuleSeverity]]:
    """Run dictionary-free structural & contextual prohibited-content detection.

    Returns list of `(start, end, rule_id, recommendation, severity)`.
    """
    hits: list[tuple[int, int, str, str, RuleSeverity]] = []
    claimed: list[tuple[int, int]] = []
    club_set = {c.strip() for c in club_names if c.strip()}

    def _add(code: str, s: int, e: int, matched: str, rec_msg: str, sev: RuleSeverity) -> None:
        if code in disabled or not matched or _overlaps_any_span(s, e, claimed):
            return
        if _is_inside_edu_institution(clean_text, s, e):
            return
        if code in {"ban-org", "ban-user"} and re.sub(r"\s+", "", matched).casefold() in allowed_orgs:
            return
        if matched in club_set or any(cn and len(cn) >= 2 and matched in cn for cn in club_set):
            return
        claimed.append((s, e))
        hits.append((s, e, code, rec_msg, sev))

    # 1) Universities (full '...대학교', abbreviations, '...여대/교대/의대/...', context '...대')
    for m in _UNIV_FULL_RE.finditer(clean_text):
        prefix = m.group(1)
        if prefix in _GENERIC_UNIV_PREFIXES:
            continue
        _add("ban-univ", m.start(), m.end(), m.group(0), "특정 대학명 기재는 금지되어 있습니다. 일반화된 진로/학문 표현으로 수정하세요.", RuleSeverity.HIGH)

    for m in _UNIV_KNOWN_KO_RE.finditer(clean_text):
        _add("ban-univ", m.start(), m.end(), m.group(0), "특정 대학명 기재는 금지되어 있습니다. 대학명을 삭제하거나 일반화하세요.", RuleSeverity.HIGH)

    for m in _UNIV_KNOWN_EN_RE.finditer(clean_text):
        _add("ban-univ", m.start(), m.end(), m.group(0), "특정 대학명 기재는 금지되어 있습니다. 대학명을 삭제하거나 일반화하세요.", RuleSeverity.HIGH)

    for m in _UNIV_SHORT_SUFFIX_RE.finditer(clean_text):
        w = m.group(1)
        if _is_false_positive_compound(clean_text, w[-2:], m.start(), m.end()):
            continue
        if w.endswith("교대") and re.match(r"^\s*(?:근무|로|하)", clean_text[m.end():m.end() + 4]):
            continue
        if len(w) <= 2 and w in ("예대", "미대", "음대", "체대", "외대") and not re.search(r"진학|입학|지망|희망|학과|전공|대학|준비", clean_text[max(0, m.start() - 10):m.end() + 12]):
            continue
        _add("ban-univ", m.start(), m.end(), w, "대학·단과대 명칭 기재 금지 여부를 확인하세요.", RuleSeverity.HIGH)

    for m in _UNIV_CTX_RE.finditer(clean_text):
        w = m.group(1)
        if w in _NON_UNIV_DAE:
            continue
        _add("ban-univ", m.start(), m.end(), w, "특정 대학명 기재가 의심됩니다. 대학명을 삭제하거나 일반화하세요.", RuleSeverity.HIGH)

    # 2) External institutions, venues, corporations & international orgs
    for m in _CORP_MARK_RE.finditer(clean_text):
        _add("ban-org", m.start(), m.end(), m.group(0), "특정 기업·상호명 기재는 금지되어 있습니다.", RuleSeverity.HIGH)

    for m in _INTL_ORG_KO_RE.finditer(clean_text):
        _add("ban-org", m.start(), m.end(), m.group(0), "국제기구·외부 기관·특정 장소명 기재 금지 여부를 확인하세요. (교육부·교육청 소속기관 제외)", RuleSeverity.HIGH)

    for m in _INTL_ORG_EN_RE.finditer(clean_text):
        _add("ban-org", m.start(), m.end(), m.group(0), "국제기구·외부 기관·특정 장소명 기재 금지 여부를 확인하세요. (교육부·교육청 소속기관 제외)", RuleSeverity.HIGH)

    for m in _INST_SPACED_RE.finditer(clean_text):
        prefix = m.group(1)
        if prefix in _GENERIC_INST_PREFIXES:
            continue
        _add("ban-org", m.start(), m.end(), m.group(0), "특정 외부 기관·장소명 기재 금지 여부를 확인하세요. (교육부·교육청 소속기관 및 교내 일반명사 제외)", RuleSeverity.MEDIUM)

    for m in _INST_SUFFIX_RE.finditer(clean_text):
        prefix = m.group(1)
        if m[0].endswith(("영재교육원", "발명교육센터")):
            continue  # Subject-specific gifted education check below.
        if m[2] in ("센터", "마트", "시청", "병원", "교육원", "수련원", "도서관") and (
            prefix in ("동물", "종합", "대학", "시립", "국립", "공립", "사립", "전문", "응급", "가까운",
                       "교통", "지원", "고객", "체력", "보건", "평생", "상담", "장애인", "진로체험")
            or prefix.endswith(("영상", "방송", "비디오", "프로그램", "자료", "동영상"))
        ):
            continue
        if prefix in _GENERIC_INST_PREFIXES or any(prefix.endswith(gp) for gp in ("학교", "교내", "학급", "우리", "가상", "모의", "어린이", "청소년")):
            continue
        _add("ban-org", m.start(), m.end(), m.group(0), "특정 외부 기관·장소·기업명 기재 금지 여부를 확인하세요. (교육부·교육청 소속기관 제외)", RuleSeverity.MEDIUM)

    # 3) Awards, rankings, competitions, certifications & private education
    for m in _AWARD_COMPETITION_RE.finditer(clean_text):
        w = m.group(0)
        if w in ("수상", "동상", "금상") and _is_false_positive_compound(clean_text, w, m.start(), m.end()):
            continue
        if re.match(r"^\s*(?:규칙|개념|유래|역사|절차|사례)\s*(?:을|를|에)", clean_text[m.end():]):
            continue
        _add("ban-award", m.start(), m.end(), w, "교내·교외 대회 수상실적 및 서열(등수·상장) 기재는 금지되어 있습니다.", RuleSeverity.HIGH)

    for m in _CERT_PRIV_KO_RE.finditer(clean_text):
        w = m.group(0)
        if w == "학원" and _is_false_positive_compound(clean_text, "학원", m.start(), m.end()):
            continue
        if re.match(r"^\s*(?:방법|절차|개념|역사|사례|과정)\s*(?:을|를|에)", clean_text[m.end():]):
            continue
        _add(_exam_rule(w), m.start(), m.end(), w, "시험·자격 또는 외부 실적 기재 여부를 확인하세요.", RuleSeverity.HIGH)

    for m in _CERT_PRIV_EN_RE.finditer(clean_text):
        _add(_exam_rule(m[0]), m.start(), m.end(), m[0], "시험·자격 또는 외부 실적에 해당하는지 문맥을 확인하세요.", RuleSeverity.HIGH)

    for m in _GRADE_CERT_RE.finditer(clean_text):
        _add(_exam_rule(m[0]), m.start(), m.end(), m[0], "자격증·급수 취득 및 인증시험 결과 기재 여부를 확인하세요.", RuleSeverity.HIGH)

    # 4) Commercial brands / platforms / SW / URLs
    for m in _URL_DOMAIN_RE.finditer(clean_text):
        _add("ban-brand", m.start(), m.end(), m.group(0), "특정 웹사이트 주소(URL)·도메인 기재는 금지되어 있습니다.", RuleSeverity.HIGH)

    for m in _BRAND_SW_KO_RE.finditer(clean_text):
        _add("ban-brand", m.start(), m.end(), m.group(0), "특정 상호·플랫폼·SW명 기재는 금지되어 있습니다. 일반화된 표현(예: 동영상 플랫폼, 블록 코딩 도구 등)으로 바꾸세요.", RuleSeverity.HIGH)

    for m in _BRAND_SW_EN_RE.finditer(clean_text):
        _add("ban-brand", m.start(), m.end(), m.group(0), "특정 상호·플랫폼·SW명 기재는 금지되어 있습니다. 일반화된 표현(예: 동영상 플랫폼, 블록 코딩 도구 등)으로 바꾸세요.", RuleSeverity.HIGH)

    for m in _ZOOM_KO_RE.finditer(clean_text):
        _add("ban-brand", m.start(), m.end(), m.group(0), "특정 화상회의 플랫폼('줌') 명칭 기재는 지양/금지됩니다. '화상 회의 도구' 등으로 일반화하세요.", RuleSeverity.HIGH)

    # 5) Family + Occupation/Status Co-occurrence (zero false positives on '부모님께 감사' or '장래희망이 의사'!)
    for sent_base, sent_end in sentence_ranges(clean_text):
        sent = clean_text[sent_base:sent_end]
        f_matches = list(_FAMILY_TERM_RE.finditer(sent))
        if not f_matches:
            continue
        o_matches = list(_OCCUPATION_STATUS_RE.finditer(sent))
        if not o_matches:
            continue
        for fm in f_matches:
            fam_w = fm.group(1)
            fam_after = sent[fm.end(): fm.end() + 12]
            # Guard: school parent events ('학부모 공개수업', '학부모 총회', '학부모 상담') are NOT socio-economic status leaks!
            if fam_w == "학부모" and re.match(r"^\s*(?:공개\s*수업|총회|상담|참여|초청|교육|연수|모임|회)", fam_after):
                continue
            for om in o_matches:
                if abs(fm.start() - om.start()) <= 32:
                    occ_w = om.group(1)
                    if _is_false_positive_compound(sent, occ_w, om.start(), om.end()):
                        continue
                    occ_before = sent[max(0, om.start() - 8): om.start()]
                    occ_after = sent[om.end(): om.end() + 12]
                    between = sent[min(fm.end(), om.end()):max(fm.start(), om.start())]
                    if re.search(r"[,;]|장래\s*희망|진로\s*희망|꿈(?:은|이)|목표(?:는|가)", between):
                        continue
                    if occ_w == "의사" and re.match(
                        r"^(?:를|가|에|를\s*서로)?\s*(?:존중|반영|확인|표현|전달|밝|묻|물|따라|소통|결정)", occ_after
                    ):
                        continue
                    # Guard: student's own school officer role ('학급 임원', '전교 임원')
                    if occ_w == "임원" and re.search(r"(?:학급|전교|학년|학생|자치회|어린이회)\s*$", occ_before):
                        continue
                    # Guard: career/field experience ('직장 체험', '법원 견학/역할')
                    if occ_w == "직장" and re.match(r"^\s*(?:체험|탐방|견학|예절)", occ_after):
                        continue
                    if occ_w == "법원" and re.match(r"^\s*(?:의\s*역할|역할|견학|모의|재판)", occ_after):
                        continue
                    # Guard: medical visit / hospitalization ('병원에 입원/진료/계실 때')
                    if occ_w == "병원" and re.match(r"^(?:에|에서|을)?\s*(?:입원|진료|치료|방문|계실|계신|가서|갔|다녀)", occ_after):
                        continue
                    s_pos = sent_base + min(fm.start(), om.start())
                    e_pos = sent_base + max(fm.end(), om.end())
                    _add("ban-parent",
                        s_pos,
                        e_pos,
                        clean_text[s_pos:e_pos],
                        "부모·친인척의 사회·경제적 지위(직업·직위·직장) 암시 기재는 금지되어 있습니다.",
                        RuleSeverity.HIGH,
                    )

    # 6) External instructor / named individual + title
    for m in _INSTRUCTOR_RE.finditer(clean_text):
        _add("ban-lecturer", m.start(), m.end(), m.group(0), "외부 강사명·강사 초빙 관련 특정인 기재 금지 여부를 확인하세요.", RuleSeverity.MEDIUM)

    for m in _NAMED_PERSON_TITLE_RE.finditer(clean_text):
        name_p = m.group(1)
        if name_p in _NAMED_PERSON_SKIP_PREFIX or name_p.endswith(("학교", "학급", "과목", "교과", "교육")):
            continue
        _add("ban-lecturer", m.start(), m.end(), m.group(0), "특정 인물(강사·교수·대표 등) 실명 기재 금지 여부를 확인하세요. (도서 저자명 제외)", RuleSeverity.MEDIUM)

    # 7) Optional caller-supplied extra forbidden words (advanced override / legacy test compatibility)
    for raw_fw in extra_forbidden_words:
        fw = normalize_hwp_token(raw_fw)
        if not fw:
            continue
        # Guard '줌' verb false positive even if explicitly passed!
        if fw == "줌":
            for m in _ZOOM_KO_RE.finditer(clean_text):
                _add("ban-user", m.start(), m.end(), m.group(0), "사용자 추가 금지어('줌')가 감지되었습니다.", RuleSeverity.HIGH)
            continue
        # Skip standalone family/occupation words that are now safely handled by co-occurrence unless non-standard
        if fw in ("의사", "검사", "교수", "사장", "변호사", "판사", "부모님", "아버지", "어머니"):
            continue
        pat = (
            re.compile(rf"(?<![A-Za-z0-9]){re.escape(fw)}(?![A-Za-z0-9])", re.IGNORECASE)
            if fw.isascii()
            else re.compile(re.escape(fw), re.IGNORECASE)
        )
        for m in pat.finditer(clean_text):
            if _is_false_positive_compound(clean_text, fw, m.start(), m.end()):
                continue
            _add("ban-user",
                m.start(),
                m.end(),
                m.group(0),
                "대학·기관·상호·수상·인증시험·강사명 등 기재 금지 사항에 해당하는지 확인하세요. (교육부·교육청 소속기관 제외)",
                RuleSeverity.HIGH,
            )

    return hits



# New matches are prompts to check context. Do not treat learning about a
# process (e.g. how to register an invention) as evidence of participation.
_STUDY_CONTEXT = re.compile(
    r"^\s*(?:의\s*)?(?:과정|절차|방법|의미|개념|규칙|유래|역사|제도|사례|원리|종류|장단점|문화|지리|풍습)"
    r"|^(?:에\s*(?:대해|관해)|을|를)?\s*(?:학습|알아보|조사|탐구|비교하|분석하|이해하|설명하|살펴보)"
)
_ADDITIONAL_CONTENT = (
    ("ban-lang", re.compile(
        r"(?<![A-Za-z0-9])(?:JPT|DELF|DALF|TESTDAF|DSH|DSD|ZD|TORFL|DELE)(?![A-Za-z0-9])"
        r"[^.\n]{0,12}?(?:응시|참가|취득|합격|성적|점수|인증)"
        r"|(?:한자\s*(?:(?:능력|자격)?\s*검정(?:\s*시험)?|급수|[1-8]급)|실용\s*한자|상무\s*한검|상공회의소\s*한자)"
        r"[^.\n]{0,12}?(?:응시|참가|취득|합격|성적|점수|인증)", re.I), "어학·한자시험 관련 실적"),
    ("ban-cert-test", re.compile(
        r"(?:인증\s*시험|인증제|검정\s*시험)(?:에|에서|을|를)?\s*(?:응시|참가|참여|합격|통과|성적|치[름렀])"
        r"|인증서(?:를)?\s*(?:받|발급받|수여받|취득|획득)"), "인증시험 참여 또는 인증서 취득"),
    ("ban-license", re.compile(
        r"(?:승품|승단)(?:\s*심사)?(?:를|에|을)?\s*(?:마[치침쳤]|응시|통과|취득|합격|참가|함|했)"
        r"|(?<!\d)[1-9]\s*(?:품|단)(?:을|에)?\s*(?:취득|획득|합격|승급)"
        r"|(?:워드\s*프로세서|컴퓨터\s*활용\s*능력|한국사\s*능력\s*검정)(?:\s*(?:시험|자격|[1-9]급))?"
        r"(?:을|에|를)?\s*(?:응시|취득|합격|획득)"), "자격 시험·승품·승단 실적"),
    ("ban-award", re.compile(
        r"(?<![가-힣])(?:준?우승(?:함|했|하|을|하여|으로)?|[금은동]메달|감사장|공로상|모범상|선행상|인기상|임명장)"
        r"(?=$|[^가-힣]|[을를이와과에의]|했|하여|하고)"), "수상·메달·순위 또는 표창 관련 표현"),
    ("ban-contest", re.compile(
        r"(?:대회|경연|경시|공모전|선발전|콩쿠르|올림피아드|토너먼트|골든벨)"
        r"(?:에|에서)?\s*(?:직접\s*)?(?:참가|참여|출전|입상|수상|준?우승|[금은동]메달)"), "대회 참가 기록"),
    ("ban-paper", re.compile(
        r"(?:소?논문|학회지|학술지)(?:에|를|을)?\s*(?:투고|게재|등재|발표)"
        r"|학회(?:에서|에)?\s*(?:(?:연구\s*결과|논문|자료)(?:를|을)?\s*)?발표"), "논문 투고·학회 발표 실적"),
    ("ban-book", re.compile(
        r"(?:도서|책|시집|작품집|동화집|수필집|문집|그림집|소설집)(?:를|을)?\s*(?:직접\s*)?"
        r"(?:출간|출판|발간|펴냄|펴냈|펴내)"), "도서 발간 실적"),
    ("ban-ip", re.compile(
        r"(?:특허|실용신안|상표|디자인|지식\s*재산권)(?:를|을)?\s*(?:출원|등록)"), "지식재산권 출원·등록 실적"),
    ("ban-abroad", re.compile(
        r"(?:(?:해외|국외)\s*(?:봉사|연수|캠프|탐방|체험|여행|유학|대회|활동)|어학\s*연수|교환\s*학생)"
        r"(?:활동)?(?:를|을|에|으로|로|에서)?\s*(?:다녀|참가|참여|수료|진행|활동|선발|선정|떠[난남]|함|했)"),
        "해외 활동 실적"),
    ("ban-abroad-w", re.compile(
        r"(?<![가-힣])(?:해외|국외|외국에서|유학)(?!생|자|파|교|설|사상|\s*(?:문화|언어|풍습|사례|자료|교류|뉴스|사정|지리))"
        r"(?=[^.\n]{0,18}(?:체류|여행|참가|참여|수료|유학|공연|활동|연수|봉사|거주|다녀|출전|이수|떠[난남]"
        r"|작품을\s*발표|발표회에|생활|공부|관람|견학|연주|머무|지내|지낸|다녔|방문|배웠|경험을\s*쌓))"
        r"|(?<![가-힣])유학(?:을\s*다녀|을\s*떠[난남]|을\s*감|을\s*갔|을\s*함|함)"),
        "해외 활동 실적과 일반 학습 내용의 구분"),
    ("ban-parent", re.compile(
        r"(?:아버지|어머니|아빠|엄마|부모님?|보호자|친척|할머니|할아버지|삼촌|이모|고모)"
        r"(?:(?:가|는|께서)\s*(?:직접\s*)?(?:식당|가게|농장|사업체|회사|병원)(?:을|를)?\s*(?:운영|경영)"
        r"|의\s*(?:식당|가게|농장|사업체|회사)(?:에서|을|를|에|으로))"), "가족의 직장·사업 관련 표현"),
    ("ban-scholar", re.compile(
        r"장학생(?:으로|에)?\s*(?:선발|선정|뽑|추천|채택)|장학\s*증서(?:를)?\s*(?:받|수여받|취득)"), "장학 혜택"),
    ("ban-donate", re.compile(
        r"(?:현금|성금|성품|금품|물품|기부금)(?:를|을)?\s*(?:기부|기증|모금|전달|기탁)"
        r"|모금(?:\s*활동)?에\s*참여"), "단순 금품 기부와 교육활동의 구분"),
    ("ban-lecturer", re.compile(
        r"작가와의\s*만남|명사\s*초청|초청\s*강연|외부\s*특강"), "특정 강사 실명이나 소속 노출 여부"),
    ("ban-mooc", re.compile(r"(?<![A-Za-z])(?:K-?MOOC|MOOC|KOCW)(?![A-Za-z])", re.I), "온라인 공개강좌 관련 기록"),
)
_AFTER_SCHOOL = re.compile(
    r"방과\s*후\s*학교(?!\s*스포츠\s*클럽)"
    r"|방과\s*후\s*(?:교실|프로그램|수업|활동)(?:에|을|에서)?\s*(?:참여|참가|수강|이수)"
)
_GIFTED = re.compile(r"(?P<org>[가-힣]{2,12})?(?:영재\s*교육원|발명\s*교육\s*센터|영재\s*학급|영재\s*학교|발명\s*교실)")
# The output deliberately describes the text, never its author or provenance.
_PASTE_TRACE = re.compile(
    r"(?m)^[ \t]*#{2,6}(?=[ \t])|\*\*[^*\n]{1,160}\*\*|도움이\s*되셨(?:길|으면|나요|기를)"
    r"|(?:아래|다음)(?:와|과)?\s*같(?:습니다|이\s*(?:정리|작성)해\s*드리)"
    r"|생성형\s*AI가\s*(?:작성|생성)한?\s*(?:초안|답변|문구|내용|글)?"
)
_HANJA = re.compile(r"[㐀-䶿一-鿿豈-﫿]+")
_LIST_MARK = re.compile(r"(?m)^[ \t]*(?P<mark>[-*•∙▪◦]|\(?\d{1,2}[.)])(?=[ \t])|[①-⑳㈀-㈞✔✓☑]")
_EXTRA_SYMBOL = re.compile(r"[!?]+|…+|\.{3,}|\^{2,}|[ㄱ-ㅎㅏ-ㅣ]{2,}|[♪♬❍❤⇨⇒▸▹]|[~∼～]+")
_REVIEW_ENDING = re.compile(
    r"(?:하고|하며|했으며|하였으며|하도록|함으로써|하면서|었고|였고|하였고|하여|했고|하였으나|하고자"
    r"|달성|발표|참여|실천|해결|관찰|노력|향상|완료|제출|수행|우수|탁월|배려|우승|참가|협력|정리|표현|학습|이수|선정|수상|성장|발전)\.$"
)
_RANGE_SYMBOL = re.compile(r"^[~∼～]$")


def _is_range_marker(text: str, m: re.Match[str]) -> bool:
    if not _RANGE_SYMBOL.fullmatch(m[0]):
        return False
    left = text[max(0, m.start() - 12):m.start()].rstrip()
    right = text[m.end():m.end() + 12].lstrip()
    return bool(re.search(r"\d(?:\.|년|월|일|학년|학기|시간|시|분|쪽|명)?$", left)
                and re.match(r"\d", right))
_DATE_LITERAL = re.compile(r"(?<!\d)(?P<y>\d{4})\s*[./-]\s*(?P<m>\d{1,2})\s*[./-]\s*(?P<d>\d{1,2})(?!\d)\.?")
_CLUB_ENTRY = re.compile(
    r"\(\s*(?P<name>[^():：\n]+(?:\([^()\n]+\))?)\s*[:：]\s*"
    r"(?P<type>자율\s*동아리|학교\s*교육\s*계획에\s*따른\s*청소년\s*단체|방과\s*후\s*학교\s*스포츠\s*클럽)"
    r"\s*\)(?:\s*\(\d+(?:\.\d+)?\s*시간\))?"
)
_OTHER_CLUB_START = re.compile(r"\((?:[^()\n]{1,38}[:：][^()\n]{1,38}|[^()\n]{1,38}(?:부|클럽|동아리|단))\)")


def _club_checks(records: list[CellRecord]) -> list[LocalRuleIssue]:
    """Club labels may already be excluded from narrative staging. Do not edit them."""
    issues = []
    for rec in records:
        if rec.field_state != "present" or domain(rec) != "cc":
            continue
        for line_no, line in enumerate(rec.text.splitlines(), start=1):
            labels = list(_CLUB_ENTRY.finditer(line))
            for index, m in enumerate(labels):
                end = labels[index + 1].start() if index + 1 < len(labels) else len(line)
                other = _OTHER_CLUB_START.search(line, m.end(), end)
                body = line[m.end():other.start() if other else end].rstrip(" \t,;·/")
                if not body.strip():
                    continue
                if re.sub(r"\s+", "", m["type"]) == "자율동아리":
                    length = len(m["name"].strip() + body)
                    if length <= 30:
                        continue
                    msg = f"자율동아리명과 소개가 공백을 포함해 {length}자입니다. 30자 기준을 확인하세요."
                else:
                    msg = f"{m['type']} 명칭 뒤에 활동 서술이 있는지 확인하세요."
                issues.append(RecordView(rec, "", []).finding(
                    "cc-club", msg, label=f"{line_no}번째 줄 · {m['name'].strip()} · {m['type']}",
                    context=(m[0] + body)[:80], report_reason="동아리 명칭은 본문 교정에서 제외합니다.",
                ))
    return issues


def _bracket_errors(text: str):
    labels = {a: label for a, _, label in _BRACKET_PAIRS}
    closing = {b: a for a, b, _ in _BRACKET_PAIRS}
    stack = []
    double_quote = None
    for idx, ch in enumerate(text):
        if ch in labels:
            stack.append((ch, idx))
        elif ch in closing:
            if stack and stack[-1][0] == closing[ch]:
                stack.pop()
            else:
                yield idx, f"{labels[closing[ch]]}의 열림 또는 닫힘 순서가 맞지 않습니다."
        elif ch == '"':
            double_quote = idx if double_quote is None else None
    for ch, idx in stack:
        yield idx, f"{labels[ch]}의 닫힘 문자를 확인하세요."
    if double_quote is not None:
        yield double_quote, "큰따옴표의 짝을 확인하세요."


def _calendar_checks(view: RecordView, officer_spans: list[tuple[int, int]], check_format: bool,
                     *, full_korean_dates: bool = False, validate_date: bool = True):
    for pattern in (_KOREAN_DATE_RE, _DATE_LITERAL):
        for m in pattern.finditer(view.text):
            if _overlaps_any_span(*m.span(), officer_spans):
                continue
            if validate_date:
                try:
                    # A missing year does not rule out February 29.
                    date(int(m["y"] or 2024), int(m["m"]), int(m["d"]))
                except ValueError:
                    yield view.finding("calendar", f"실제 달력에 없는 날짜입니다. '{m[0]}' 표기를 확인하세요.", *m.span())
                    continue
            full_date = pattern is _DATE_LITERAL or (full_korean_dates and m["y"])
            if check_format and full_date and not re.fullmatch(r"\d{4}\.\d{2}\.\d{2}\.", m[0]):
                yield view.finding("fm-date", "날짜를 연.월.일. 형식으로 통일할지 확인하세요.", *m.span())


def _original_records(view: RecordView) -> list[CellRecord]:
    unique = {id(seg.cell_record): seg.cell_record for _, sp in view.paragraphs for seg in sp.segments}
    return list(unique.values()) or [view.rec]


def _check_length(
    view: RecordView, level: str, year: int | None, limits: dict[str, int],
    exclude_volunteer: bool, exclude_club_names: bool,
):
    rec, text = view.rec, view.text
    kind = domain(rec)
    char_limit = limits.get(kind, 0)
    if char_limit > 0:
        value = "\n".join(x.body for x in split_subjects(text, rec.sub_key)) if kind == "subj" else text
        # Page joins may insert a virtual separator not present in the document.
        chars = len(value) - sum(len(glue) for _, sp in view.paragraphs for _, glue in sp.join_boundaries)
        if chars > char_limit:
            yield view.finding(
                "len-custom", f"학교 자체 기준 {char_limit}자를 {chars - char_limit}자 초과했습니다.",
                label=f"{chars}자 / {char_limit}자", report_reason="영역 전체 글자 수 통계입니다.",
            )
    # 2026 elementary narrative fields have no separate fixed byte cap.
    if level == "elementary" and year == 2026:
        return
    parts = _original_records(view)
    if len(parts) > 1 and kind == "cc":
        rec = replace(rec, text="\n".join(r.text for r in parts))
    for actual, limit, label in _check_neis_byte_limits(
        rec, text, level, exclude_volunteer=exclude_volunteer, exclude_club_names=exclude_club_names,
    ):
        yield view.finding(
            "len-bytes", f"{label} 입력 분량이 기존 기준({limit}바이트)을 {actual - limit}바이트 초과했습니다.",
            label=f"{actual}B / {limit}B", context=text[:60],
            report_reason="영역 전체의 예상 바이트 수입니다.",
        )


def _additional_content(text: str, kind: str, disabled: frozenset[str]):
    for rule, pattern, label in _ADDITIONAL_CONTENT:
        if rule in disabled or (rule == "ban-cert-test" and kind == "vol"):
            continue
        for m in pattern.finditer(text):
            if _STUDY_CONTEXT.match(text[m.end():m.end() + 20]):
                continue
            yield rule, m, f"{label}에 해당하는지 문맥을 확인하세요."
    for m in _AFTER_SCHOOL.finditer(text):
        if kind == "subj":
            yield "ban-after-subj", m, "교과 본문에 방과후학교 프로그램 실적이 포함됐는지 확인하세요."
        elif kind in {"cc", "beh"}:
            yield "ban-after-etc", m, "정규 교육과정 외 방과후학교 활동을 기재했는지 확인하세요."
    for m in _GIFTED.finditer(text):
        if kind != "subj":
            yield "ban-gifted", m, "영재교육·발명교육 이수 내용이 관련 교과 영역에 있는지 확인하세요."
        elif m["org"]:
            yield "ban-gifted", m, "구체적인 영재교육·발명교육 기관명이 포함됐는지 확인하세요."


def _behavior_checks(view: RecordView, spans: list[tuple[int, int]], extra: list[str]):
    for a, b in spans:
        sent = view.text[a:b]
        start = 0
        for stop in [*_CLAUSE_SPLIT_RE.finditer(sent), None]:
            end = stop.start() if stop else len(sent)
            clause = sent[start:end]
            if not _POSITIVE_RESOLUTION_RE.search(clause):
                found = set()
                for pat in (*_NEG_BEHAVIOR_PATTERNS, *(re.compile(re.escape(k)) for k in extra)):
                    for m in pat.finditer(clause):
                        if m.span() in found:
                            continue
                        found.add(m.span())
                        yield view.finding(
                            "behavior", "관찰 문맥을 살펴보고 학교의 누가기록 기준에 따라 확인하세요.",
                            a + start + m.start(), a + start + m.end(), context=sent[:80],
                        )
            if stop:
                start = stop.end()


def _verb_modifier(text: str, start: int, end: int) -> bool:
    """Distinguish '소리가 나는' / '하늘을 나는' / '다리를 저는' from pronouns."""
    left = max(text.rfind(".", 0, start), text.rfind("\n", 0, start), start - 80) + 1
    if re.search(r"(?:소리|냄새|차이|결과|생각|신|화|빛|땀|향기|열)[이가]\s+$|(?:하늘을|다리를)\s+$",
                 text[left:start]):
        return True
    if text[start:end] == "나는" and re.match(
        r"\s*(?:새|비행기|나비|곤충|드론)[를을의가와]\s*[^.!?\n]{0,24}(?:관찰|비교|제작|구별|만들|만듦)",
        text[end:end + 50],
    ):
        return True
    kiwi = get_kiwi()
    if kiwi is not None:
        try:
            tokens = kiwi.tokenize(text[left:end + 40])
            return any(t.start == start - left and t.tag.startswith("VV") for t in tokens)
        except Exception:
            pass
    # In the absence of morphology, an unmarked noun before '나는' in
    # the middle of a longer clause can be e.g. ' ... 향 나는 꽃'.
    prefix = text[left:start].rstrip()
    return (len(prefix.split()) > 2 and bool(re.search(r"[가-힣]$", prefix))
            and not prefix.endswith(("에", "는", "은", "로", "서", "고", "면", "때", "후", "중")))


def _attributive_clause(tail: str) -> bool:
    """Detect embedded subjects in observations such as '내가 만든 것을 소개함'."""
    if _RELATIVE_PREDICATE.search(tail[:60]):
        return True
    kiwi = get_kiwi()
    if kiwi is not None:
        try:
            tokens = kiwi.tokenize(tail[:80])
            return any(t.tag == "ETM" and tokens[i - 1].tag.startswith(("VV", "VX", "XSV", "EP"))
                       for i, t in enumerate(tokens) if i)
        except Exception:
            pass
    # Without morphology prefer short, explicit assertions over guessing
    # which noun a longer instructional clause modifies.
    return len(tail.split()) > 5


def _perspective_spans(text: str, sentences: list[tuple[int, int]], quoted: list[tuple[int, int]]):
    """Return one source anchor per sentence only when it reads as a personal assertion."""
    if not _FIRST_PERSON.search(text):
        return
    # The general quote finder limits short title spans. Student quotations
    # can be longer, and activity names also use brackets or angle brackets.
    protected = quoted + [m.span() for m in re.finditer(
        r'“[^”\n]+”|‘[^’\n]+’|"[^"\n]+"|《[^》\n]+》|「[^」\n]+」|『[^』\n]+』|'
        r"〈[^〉\n]+〉|<[^>\n]+>|\[[^\]\n]+\]|\([^()\n]+\)|'[^'\n]+'", text,
    )]
    for start, end in sentences:
        for m in _FIRST_PERSON.finditer(text, start, end):
            if _inside_any_span(*m.span(), protected):
                continue
            prefix = text[start:m.start()].strip()
            tail = text[m.end():end].strip()
            if not tail or tail.endswith("?"):
                continue
            if (_HYPOTHETICAL.search(prefix[-15:] + tail[:60]) or _ACTIVITY_TITLE.search(tail)
                    or re.search(r"(?:주제|제목|활동명|단원명|노래|문장|작품명)\s*[:：]\s*$", prefix)):
                continue
            pronoun = m[0]
            if pronoun in ("나는", "저는") and _verb_modifier(text, *m.span()):
                continue
            body = tail.rstrip(".!…").rstrip()
            finite = bool(re.search(r"(?:[가-힣]다|[가-힣]요|[가-힣]죠|구나|할게|했어)$", body))
            if not finite and (body.endswith(("기", "사람", "마음", "꿈", "이름"))
                               or not is_nominal_ending_sentence(body + ".")):
                continue
            if pronoun in ("내", "나의", "저의"):
                # '기한 내', '학교 내' and unmarked objects like '내 몸을
                # 그려 봄' are common in teacher descriptions.
                if pronoun == "내" and prefix and not prefix.endswith((":", "：", ",")):
                    continue
                # '나의 ...이 ...을 발표함' can be the subject of an
                # embedded clause inside a teacher's description.
                if not _FIRST_PERSON_TOPIC.match(body) or _LEARNING_ACTION.search(body):
                    continue
                if not finite and not re.search(r"(?:임|싶음|느낌|함|좋음|바람)$", body):
                    continue
            elif pronoun in ("내가", "제가"):
                assertion = finite or re.search(r"[가-힣]+[은는]\s+\S+임$", body)
                if (not assertion or _LEARNING_ACTION.search(body)) and _attributive_clause(body):
                    continue
            yield m.span()
            break


def _roster_id(rec: CellRecord):
    if rec.student_key.startswith("unknown/"):
        return ("unknown", rec.student_key.split("/")[1])
    return rec.grade, rec.class_no


def run_comprehensive_review_rules(
    records: list[CellRecord],
    *,
    stitched_paragraphs: list[StitchedParagraph] | None = None,
    auto_student_names: list[str] | None = None,
    forbidden_words: list[str] | None = None,
    allowed_english_nouns: list[str] | None = None,
    allowed_units: list[str] | None = None,
    allowed_organizations: list[str] | None = None,
    negative_behavior_words: list[str] | None = None,
    school_level: str = "high",
    officer_separator_pref: str = "auto",
    exclude_volunteer_all: bool = True,
    exclude_club_names: bool = True,
    check_nominal_ending: bool = True,
    check_english_limit: bool = True,
    check_special_chars: bool = True,
    check_negative_behavior: bool = True,
    check_forbidden_words: bool = True,
    check_officer_records: bool = True,
    check_cross_student_names: bool = True,
    check_byte_limit: bool = True,
    check_duplicates: bool = True,
    check_punctuation_integrity: bool = True,
    school_year: int | None = None,
    year_end: bool = False,
    check_missing: bool = True,
    check_extended_duplicates: bool = False,
    check_near_duplicates: bool = False,
    check_additional_rules: bool = True,
    check_perspective: bool = True,
    check_calendar: bool = True,
    check_club_records: bool = False,
    check_paste_traces: bool = False,
    disabled_rules: list[str] | None = None,
    custom_char_limits: dict[str, int] | None = None,
) -> tuple[list[LocalRuleIssue], list[OfficerRecord]]:
    """Run all dictionary-free structural, contextual & officer school-record checks.

    Returns `(local_rule_issues, officer_records)`.
    """

    issues: list[LocalRuleIssue] = []
    officer_records: list[OfficerRecord] = []
    disabled = frozenset(disabled_rules or ())
    # Suppress disabled rules *before* claiming a span. Otherwise an
    # inactive brand rule, for instance, can still hide the English check.
    check_officer_records = check_officer_records and "cc-officer" not in disabled
    views = record_views(
        records, stitched_paragraphs, exclude_volunteer=exclude_volunteer_all,
        exclude_club_names=exclude_club_names,
    )
    for view in views:
        if domain(view.rec) == "subj":
            view.subjects = split_subjects(view.text, view.rec.sub_key)

    if check_officer_records:
        officer_records, off_issues = analyze_officer_records(
            records, views=views, preferred_sep=officer_separator_pref,
        )
        issues.extend(off_issues)
    elementary_2026 = school_level == "elementary" and school_year == 2026
    if check_club_records and elementary_2026 and "cc-club" not in disabled:
        physical = {id(rec): rec for rec in records if rec.is_system_cell}
        for view in views:
            for rec in _original_records(view):
                physical[id(rec)] = rec
        issues.extend(_club_checks(list(physical.values())))

    eng_allow = {
        normalize_hwp_token(w).lower()
        for w in (allowed_english_nouns if allowed_english_nouns is not None else DEFAULT_ALLOWED_ENGLISH_NOUNS)
    }
    units_raw = allowed_units if allowed_units is not None else DEFAULT_ALLOWED_UNITS
    units = {normalize_hwp_token(u).lower() for u in (*units_raw, *_EXTRA_ALLOWED_UNITS)}
    extra_fw = [normalize_hwp_token(w) for w in (forbidden_words or []) if normalize_hwp_token(w)]
    allowed_orgs = frozenset(re.sub(r"\s+", "", normalize_hwp_token(w)).casefold()
                             for w in (allowed_organizations or []) if w.strip())
    extra_neg = [normalize_hwp_token(w) for w in (negative_behavior_words or []) if normalize_hwp_token(w)]

    rosters = defaultdict(set)
    identities = defaultdict(set)
    for rec in records:
        if rec.student_name and rec.field_state != "uncertain":
            name = normalize_hwp_token(rec.student_name)
            rosters[_roster_id(rec)].add(name)
            if rec.student_key:
                identities[_roster_id(rec), name].add(rec.student_key)
    # For callers that supplied a separate list without grade/class metadata.
    if len(rosters) == 1 and not identities:
        for name in auto_student_names or []:
            rosters[next(iter(rosters))].add(normalize_hwp_token(name))
    particles = "|".join(re.escape(p) for p in KOREAN_PARTICLES)
    name_patterns = {
        name: re.compile(rf"(?<![가-힣]){re.escape(name)}(?=$|[^가-힣]|학생|(?:{particles})(?![가-힣]))")
        for names in rosters.values() for name in names
        if len(name) >= 2 and name not in _COMMON_2CHAR_NOUNS_GUARD
    }

    for view in views:
        rec, text = view.rec, view.text
        if not text:
            continue
        kind = domain(rec)
        subjects = view.subjects
        quoted = _find_quoted_spans(text)
        officer = find_officer_protected_spans(text)
        sentences = list(sentence_ranges(text))

        if check_cross_student_names and rec.student_name:
            for name in sorted(rosters[_roster_id(rec)]):
                if name not in name_patterns:
                    continue
                own = name == normalize_hwp_token(rec.student_name)
                ambiguous = len(identities[_roster_id(rec), name]) > 1
                if own and not check_additional_rules:
                    continue
                for m in name_patterns[name].finditer(text):
                    if _inside_any_span(*m.span(), quoted):
                        continue
                    if ambiguous:
                        issues.append(view.finding(
                            "name-ambiguous", "같은 반에 동명이인이 있습니다. 이름만으로 구분하기 어려워 번호 대조가 필요합니다.",
                            *m.span(),
                        ))
                        continue
                    issues.append(view.finding(
                        "own-name" if own else "dup-name",
                        "학생 본인의 이름이 서술에 필요한지 확인하세요." if own else
                        f"다른 학생의 성명 '{name}'이 들어 있습니다. 복사·붙여넣기 오기재 여부를 확인하세요.",
                        *m.span(),
                    ))

        forbidden_spans = []
        if check_paste_traces and kind and "ban-ai" not in disabled:
            for m in _PASTE_TRACE.finditer(text):
                if not _inside_any_span(*m.span(), quoted):
                    issues.append(view.finding(
                        "ban-ai", "서식 기호나 대화형 안내 문구가 본문에 남았는지 확인하세요.", *m.span(),
                        report_reason="붙여넣기 후 서식·문구 확인용입니다.",
                    ))
        if check_forbidden_words:
            clubs = rec.club_names if exclude_club_names else []
            for a, b, code, msg, severity in _detect_pattern_forbidden(text, clubs, extra_fw, allowed_orgs, disabled):
                forbidden_spans.append((a, b))
                issues.append(view.finding(code, msg, a, b, severity=severity))
            # Only inspect text retained during staging. Do not re-enable a
            # volunteer table the user excluded from narrative checks.
            additional_kind = kind
            if "출결" in rec.column_role and "특기사항" in rec.column_role:
                additional_kind = "note"
            elif "봉사" in rec.column_role and not exclude_volunteer_all:
                additional_kind = "vol"
            if check_additional_rules and additional_kind and elementary_2026:
                for code, m, msg in _additional_content(text, additional_kind, disabled):
                    if (code not in disabled and not _overlaps_any_span(*m.span(), forbidden_spans)
                            and not _inside_any_span(*m.span(), quoted)):
                        forbidden_spans.append(m.span())
                        issues.append(view.finding(code, msg, *m.span()))

        if check_nominal_ending:
            for a, b in sentences:
                sentence = text[a:b]
                if len(sentence) < 6 or is_nominal_ending_sentence(sentence):
                    continue
                if _inside_any_span(a, b, quoted) or _inside_any_span(a, b, officer):
                    continue
                if POLITE_OR_PLAIN_ENDING_RE.search(sentence):
                    issues.append(view.finding(
                        "fm-ending", "서술이 명사형 어미(~함., ~임., ~앎., ~만듦. 등)로 끝났는지 확인하세요.",
                        max(a, b - 12), b, context=sentence[:80],
                    ))
                elif (kind and check_additional_rules and _REVIEW_ENDING.search(sentence)
                      and not _inside_any_span(b - 2, b, quoted)):
                    issues.append(view.finding(
                        "fm-ending", "나열하거나 연결한 표현으로 끝났습니다. 문장의 종결 형식을 확인하세요.",
                        max(a, b - 12), b, context=sentence[:80], severity=RuleSeverity.MEDIUM,
                    ))
                elif (len(sentence) >= (8 if kind and check_additional_rules else 12)
                      and "가" <= sentence[-1] <= "힣"
                      and (b == len(text) or text[b] == "\n")
                      and not rec.is_page_continuation and rec.field_state == "present"
                      and not re.fullmatch(r"(?:해당\s*사항|활동\s*내용이|특이사항)\s*없음", sentence)):
                    issues.append(view.finding(
                        "fm-period", "문단 끝 마침표가 누락되었거나 문장이 중간에 잘렸는지 확인하세요.",
                        max(a, b - 12), b, context=sentence[-60:],
                        severity=RuleSeverity.MEDIUM if len(sentence) < 12 else RuleSeverity.HIGH,
                    ))

        if check_english_limit and "fm-eng" not in disabled and not _is_english_subject(rec):
            club_names = {cn.lower() for cn in rec.club_names if cn} if exclude_club_names else set()
            for m in ENGLISH_TOKEN_RE.finditer(text):
                a, b = m.span(1)
                tok = m[1]
                if _overlaps_any_span(a, b, forbidden_spans) or _inside_any_span(a, b, quoted):
                    continue
                if any(sub.start <= a < sub.end and "영어" in sub.name for sub in subjects):
                    continue
                if tok.lower() in eng_allow or any(tok.lower() in name for name in club_names):
                    continue
                if _SCI_CHEM_ALLOW_RE.match(tok):
                    continue
                before, after = text[max(0, a - 8):a], text[b:b + 2]
                if tok.lower() in units and (len(tok) >= 2 or re.search(r"\d\s?$", before)):
                    continue
                if tok.upper() in ("A", "B", "AB", "O", "RH") and after.startswith(("+", "-")):
                    continue
                if len(tok) <= 3 and (
                    after.startswith(("형", "축", "급", "군", "조", "열", "행"))
                    or re.search(r"(?:비타민|삼각형|사각형|선분|직선|반직선|평면|각|점|변|꼭짓점|함수|변수|집합)\s*$", before)
                ):
                    continue
                issues.append(view.finding(
                    "fm-eng", "한글 표기 가능 여부를 확인하세요. 외국인 성명·주소·도서명·허용 단위 등은 예외입니다.",
                    a, b,
                ))

        if check_special_chars:
            for m in DISCOURAGED_SYMBOL_RE.finditer(text):
                if m[0] == "+" and re.search(r"(?<![A-Za-z])(?:RH|AB|A|B|O)$", text[:m.start()], re.I):
                    continue
                issues.append(view.finding("fm-symbol", "특수문자·도형·수학 기호·이모지 사용이 필요한지 확인하세요.", *m.span()))
            if check_additional_rules and kind:
                for code, pattern in (("fm-hanja", _HANJA), ("fm-symbol", _LIST_MARK), ("fm-symbol", _EXTRA_SYMBOL)):
                    for m in pattern.finditer(text):
                        if (not _inside_any_span(*m.span(), quoted)
                                and not _overlaps_any_span(*m.span(), officer)
                                and not _is_range_marker(text, m)):
                            issues.append(view.finding(
                                code, "한글 표기 또는 문단 구분 기호 사용 여부를 확인하세요.",
                                *(m.span("mark") if m.lastgroup == "mark" else m.span()),
                            ))

        if check_negative_behavior and "behavior" not in disabled and _is_behavior_column(rec):
            issues.extend(_behavior_checks(view, sentences, extra_neg))

        if check_punctuation_integrity and "fm-pair" not in disabled:
            for idx, msg in _bracket_errors(text):
                issues.append(view.finding("fm-pair", msg, idx, idx + 1))

        if check_byte_limit:
            issues.extend(_check_length(
                view, school_level, school_year, custom_char_limits or {},
                exclude_volunteer_all, exclude_club_names,
            ))

        if check_duplicates and "dup-word" not in disabled:
            for m in _ADJACENT_DUP_WORD_RE.finditer(text):
                if m[1] not in _NATURAL_REDUPLICATIVES:
                    issues.append(view.finding("dup-word", f"'{m[1]}'이 연속으로 입력됐습니다.", *m.span()))

        if check_perspective and "perspective" not in disabled:
            for a, b in _perspective_spans(text, sentences, quoted):
                issues.append(view.finding(
                    "perspective", "학생 본인의 진술처럼 읽힐 수 있습니다. 인용 또는 활동명인지, 교사의 관찰 문장인지 대조하세요.",
                    a, b,
                ))
        if check_calendar:
            issues.extend(_calendar_checks(
                view, officer if check_officer_records else [], check_additional_rules and "fm-date" not in disabled,
                full_korean_dates=bool(elementary_2026 and kind), validate_date="calendar" not in disabled,
            ))

    if check_duplicates or check_missing:
        issues.extend(class_checks(
            views, records, check_duplicates=check_duplicates, check_missing=check_missing,
            extended=check_extended_duplicates, year_end=year_end, infer_class_subjects=elementary_2026,
            disabled=disabled, check_near_duplicates=check_near_duplicates,
        ))
    return [i for i in issues if i.rule_id not in disabled], officer_records
