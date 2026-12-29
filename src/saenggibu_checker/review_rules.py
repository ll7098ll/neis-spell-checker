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
10. 시점(1·2인칭 혼입) 및 불가능한 달력 날짜 점검

Every finding carries exact HWPX `(section_name, para_uid, orig_para_text, char_start, char_end)`
coordinates so teachers can directly mark selected items as Highlight+Memo in the output HWPX!
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date

from saenggibu_checker.korean_checker import split_sentences_quote_aware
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
    r"|[가-힣]{0,6}교육도서관|[가-힣]{0,6}교육문화회관)"
)

FORBIDDEN_FALSE_POSITIVE_COMPOUNDS: dict[str, tuple[str, ...]] = {
    "의사": ("의사소통", "의사 소통", "의사결정", "의사 결정", "의사표현", "의사 표현", "의사전달", "의사 전달", "의사를 표현", "의사를 밝", "의사를 전달"),
    "검사": ("건강검사", "건강 검사", "적성검사", "적성 검사", "심리검사", "심리 검사", "진로검사", "진로 검사", "맞춤법 검사", "맞춤법검사", "자가검사", "성격검사", "체력검사", "시력검사", "안전검사", "학습유형검사", "검사하", "검사를 받", "검사를 통"),
    "교수": ("교수-학습", "교수학습", "교수·학습", "교수법", "교수 방법", "교수방법"),
    "사장": ("행사장", "봉사장소", "봉사 장소", "전시장", "역사장", "공사장", "경사장"),
    "학원": ("과학원", "문학원", "교육원", "어학원" if False else "장학원"),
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
    r"|은|는|이|가|을|를|와|과|의|에|로|도|만|께)(?![가-힣]))"
)

# ======================================================================
# Built-in Structural Forbidden Patterns (Zero User Dictionary Required!)
# ======================================================================
_GENERIC_UNIV_PREFIXES = {
    "일반", "국내", "해외", "유명", "여러", "각종", "주요", "해당", "관심", "목표", "희망", "우리", "모교", "인근", "지역", "종합", "전문", "사이버",
}
_UNIV_FULL_RE = re.compile(rf"(?<![가-힣])([가-힣]{{2,10}})대학교{_KO_END}")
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
_INST_SUFFIX_RE = re.compile(
    rf"(?<![가-힣A-Za-z0-9])([가-힣A-Za-z0-9]{{2,12}})(박물관|미술관|과학관|기념관|체험관|전시관|아트센터|문화센터|복지관|청소년수련관|연구소|연구원|재단|협회|학회|연맹|공사|공단|진흥원|은행|신문사|방송국|출판사|주식회사){_KO_END}"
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
    r"(?<![A-Za-z0-9])(TOEIC|TOEFL|TEPS|IELTS|OPIc|HSK|JLPT|SAT|ACT|AP|ITQ|GTQ|KCI|SCI|SCOPUS)(?![A-Za-z0-9])"
)
_GRADE_CERT_RE = re.compile(r"(?:[가-힣]{2,8}\s*)?[1-9]급\s*(?:자격|인증|취득|합격|획득)")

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
    r"|공무원|군인|경찰|소방관|기업인|사업가|대표이사|사장|임원|CEO|회사원|개발자|디자이너|기자|PD|아나운서"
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
ENGLISH_TOKEN_RE = re.compile(r"(?<![A-Za-z])([A-Za-z][A-Za-z0-9]*(?:[-'][A-Za-z0-9]+)*)(?![A-Za-z])")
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
    r"(?:하지\s*않|않고|않으며|않음|없이|극복|해결|원만하게|원만히|개선되|줄어들|나아졌|나아지|벗어나|이겨\s*내|이겨내"
    r"|잘\s*다스리|잘\s*조절|겪는\s*친구|어려워하는\s*친구|어려움을\s*도|어려움을\s*돕|부족함을\s*스스로|부족한\s*부분을\s*스스로"
    r"|갈등을\s*(?:중재|조정|대화로|원만|해결)|갈등\s*상황에서도|위축되지\s*않|불안을\s*덜어)"
)
# Clause boundary splitters so a positive first clause ('포기하지 않고 노력하나') NEVER hides a negative second clause!
_CLAUSE_SPLIT_RE = re.compile(r"(?:[,;]|(?<=[가-힣])(?:으나|지만|이나|하나|는데|지만서도)\s+|\s+(?:하지만|그러나|반면|반면에)\s+)")

# ======================================================================
# Perspective (1st/2nd Person), Reduplication & Invalid Dates
# ======================================================================
_FIRST_SECOND_PERSON_RE = re.compile(r"(?<![가-힣])(저는|제가|내가|나는|우리\s*반|저희\s*반|선생님께)(?![가-힣])")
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
    """Compute official NEIS byte count (UTF-8: Hangul/non-ASCII 3B, ASCII 1B, newline 2B)."""
    total = 0
    for ch in text or "":
        if ch == "\n":
            total += 2
        elif ch == "\r":
            continue
        elif ord(ch) < 128:
            total += 1
        else:
            total += 3
    return total


def _byte_limit_for_record(rec: CellRecord, school_level: str) -> tuple[int, str] | None:
    """Return `(max_bytes, domain_label)` for known NEIS narrative columns (handles merged creative columns!)."""
    role = re.sub(r"\s+", "", rec.column_role or "")
    if not role or role in ("본문", "메타", "헤더"):
        return None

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

    if len(found_areas) >= 2:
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


def _resolve_rule_coords(
    rec: CellRecord,
    stitched_by_rec: dict[int, list[StitchedParagraph]],
    matched_text: str,
) -> tuple[str, int, str, int, int, int, list[dict]]:
    """Map a matched rule snippet back to exact original HWPX coords + multi-segment targets when boundary-straddling."""
    if not matched_text:
        return rec.section_name, (rec.para_uids[0] if rec.para_uids else -1), "", 0, -1, -1, []

    for sp in stitched_by_rec.get(id(rec), []):
        idx = sp.virtual_text.find(matched_text)
        if idx >= 0 and sp.segments:
            end = idx + len(matched_text)
            seg_targets: list[dict] = []
            for seg in sp.segments:
                ov_s = max(idx, seg.virtual_start)
                ov_e = min(end, seg.virtual_end)
                if ov_s < ov_e:
                    o_s = seg.orig_offset + (ov_s - seg.virtual_start)
                    o_e = seg.orig_offset + (ov_e - seg.virtual_start)
                    seg_targets.append({
                        "section_name": seg.section_name,
                        "para_uid": seg.para_uid,
                        "orig_para_text": seg.orig_para_text,
                        "orig_dup_rank": seg.orig_dup_rank,
                        "char_start": o_s,
                        "char_end": o_e,
                        "fragment_text": sp.virtual_text[ov_s:ov_e],
                    })
            if seg_targets:
                t0 = seg_targets[0]
                return (
                    t0["section_name"],
                    t0["para_uid"],
                    t0["orig_para_text"],
                    t0["orig_dup_rank"],
                    t0["char_start"],
                    t0["char_end"],
                    seg_targets if len(seg_targets) > 1 else [],
                )

    for p_txt, p_uid in zip(rec.paragraphs, rec.para_uids):
        idx = p_txt.find(matched_text)
        if idx >= 0:
            return rec.section_name, p_uid, p_txt, 0, idx, idx + len(matched_text), []

    return rec.section_name, (rec.para_uids[0] if rec.para_uids else -1), "", 0, -1, -1, []


def _detect_pattern_forbidden(
    clean_text: str,
    club_names: list[str],
    extra_forbidden_words: list[str],
) -> list[tuple[int, int, str, str, RuleSeverity]]:
    """Run dictionary-free structural & contextual prohibited-content detection.

    Returns list of `(start, end, matched_text, recommendation, severity)`.
    """
    hits: list[tuple[int, int, str, str, RuleSeverity]] = []
    claimed: list[tuple[int, int]] = []
    club_set = {c.strip() for c in club_names if c.strip()}

    def _add(s: int, e: int, matched: str, rec_msg: str, sev: RuleSeverity) -> None:
        if not matched or _overlaps_any_span(s, e, claimed):
            return
        if _is_inside_edu_institution(clean_text, s, e):
            return
        if matched in club_set or any(cn and len(cn) >= 2 and matched in cn for cn in club_set):
            return
        claimed.append((s, e))
        hits.append((s, e, matched, rec_msg, sev))

    # 1) Universities (full '...대학교', abbreviations, '...여대/교대/의대/...', context '...대')
    for m in _UNIV_FULL_RE.finditer(clean_text):
        prefix = m.group(1)
        if prefix in _GENERIC_UNIV_PREFIXES:
            continue
        _add(m.start(), m.end(), m.group(0), "특정 대학명 기재는 금지되어 있습니다. 일반화된 진로/학문 표현으로 수정하세요.", RuleSeverity.HIGH)

    for m in _UNIV_KNOWN_KO_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "특정 대학명 기재는 금지되어 있습니다. 대학명을 삭제하거나 일반화하세요.", RuleSeverity.HIGH)

    for m in _UNIV_KNOWN_EN_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "특정 대학명 기재는 금지되어 있습니다. 대학명을 삭제하거나 일반화하세요.", RuleSeverity.HIGH)

    for m in _UNIV_SHORT_SUFFIX_RE.finditer(clean_text):
        w = m.group(1)
        if _is_false_positive_compound(clean_text, w[-2:], m.start(), m.end()):
            continue
        if w.endswith("교대") and re.match(r"^\s*(?:근무|로|하)", clean_text[m.end():m.end() + 4]):
            continue
        if len(w) <= 2 and w in ("예대", "미대", "음대", "체대", "외대") and not re.search(r"진학|입학|지망|희망|학과|전공|대학|준비", clean_text[max(0, m.start() - 10):m.end() + 12]):
            continue
        _add(m.start(), m.end(), w, "대학·단과대 명칭 기재 금지 여부를 확인하세요.", RuleSeverity.HIGH)

    for m in _UNIV_CTX_RE.finditer(clean_text):
        w = m.group(1)
        if w in _NON_UNIV_DAE:
            continue
        _add(m.start(), m.end(), w, "특정 대학명 기재가 의심됩니다. 대학명을 삭제하거나 일반화하세요.", RuleSeverity.HIGH)

    # 2) External institutions, venues, corporations & international orgs
    for m in _CORP_MARK_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "특정 기업·상호명 기재는 금지되어 있습니다.", RuleSeverity.HIGH)

    for m in _INTL_ORG_KO_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "국제기구·외부 기관·특정 장소명 기재 금지 여부를 확인하세요. (교육부·교육청 소속기관 제외)", RuleSeverity.HIGH)

    for m in _INTL_ORG_EN_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "국제기구·외부 기관·특정 장소명 기재 금지 여부를 확인하세요. (교육부·교육청 소속기관 제외)", RuleSeverity.HIGH)

    for m in _INST_SPACED_RE.finditer(clean_text):
        prefix = m.group(1)
        if prefix in _GENERIC_INST_PREFIXES:
            continue
        _add(m.start(), m.end(), m.group(0), "특정 외부 기관·장소명 기재 금지 여부를 확인하세요. (교육부·교육청 소속기관 및 교내 일반명사 제외)", RuleSeverity.MEDIUM)

    for m in _INST_SUFFIX_RE.finditer(clean_text):
        prefix = m.group(1)
        if prefix in _GENERIC_INST_PREFIXES or any(prefix.endswith(gp) for gp in ("학교", "교내", "학급", "우리", "가상", "모의", "어린이", "청소년")):
            continue
        _add(m.start(), m.end(), m.group(0), "특정 외부 기관·장소·기업명 기재 금지 여부를 확인하세요. (교육부·교육청 소속기관 제외)", RuleSeverity.MEDIUM)

    # 3) Awards, rankings, competitions, certifications & private education
    for m in _AWARD_COMPETITION_RE.finditer(clean_text):
        w = m.group(0)
        if w in ("수상", "동상", "금상") and _is_false_positive_compound(clean_text, w, m.start(), m.end()):
            continue
        _add(m.start(), m.end(), w, "교내·교외 대회 수상실적 및 서열(등수·상장) 기재는 금지되어 있습니다.", RuleSeverity.HIGH)

    for m in _CERT_PRIV_KO_RE.finditer(clean_text):
        w = m.group(0)
        if w == "학원" and _is_false_positive_compound(clean_text, "학원", m.start(), m.end()):
            continue
        _add(m.start(), m.end(), w, "공인어학시험·자격증·모의고사·사교육·특목고/자사고·논문/특허 등 기재 금지 항목입니다.", RuleSeverity.HIGH)

    for m in _CERT_PRIV_EN_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "공인어학시험·자격증·모의고사·사교육·특목고/자사고·논문/특허 등 기재 금지 항목입니다.", RuleSeverity.HIGH)

    for m in _GRADE_CERT_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "자격증·급수 취득 및 인증시험 결과 기재는 금지되어 있습니다.", RuleSeverity.HIGH)

    # 4) Commercial brands / platforms / SW / URLs
    for m in _URL_DOMAIN_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "특정 웹사이트 주소(URL)·도메인 기재는 금지되어 있습니다.", RuleSeverity.HIGH)

    for m in _BRAND_SW_KO_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "특정 상호·플랫폼·SW명 기재는 금지되어 있습니다. 일반화된 표현(예: 동영상 플랫폼, 블록 코딩 도구 등)으로 바꾸세요.", RuleSeverity.HIGH)

    for m in _BRAND_SW_EN_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "특정 상호·플랫폼·SW명 기재는 금지되어 있습니다. 일반화된 표현(예: 동영상 플랫폼, 블록 코딩 도구 등)으로 바꾸세요.", RuleSeverity.HIGH)

    for m in _ZOOM_KO_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "특정 화상회의 플랫폼('줌') 명칭 기재는 지양/금지됩니다. '화상 회의 도구' 등으로 일반화하세요.", RuleSeverity.HIGH)

    # 5) Family + Occupation/Status Co-occurrence (zero false positives on '부모님께 감사' or '장래희망이 의사'!)
    for sent in split_sentences_quote_aware(clean_text):
        f_matches = list(_FAMILY_TERM_RE.finditer(sent))
        if not f_matches:
            continue
        o_matches = list(_OCCUPATION_STATUS_RE.finditer(sent))
        if not o_matches:
            continue
        sent_base = clean_text.find(sent)
        if sent_base < 0:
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
                    _add(
                        s_pos,
                        e_pos,
                        clean_text[s_pos:e_pos],
                        "부모·친인척의 사회·경제적 지위(직업·직위·직장) 암시 기재는 금지되어 있습니다.",
                        RuleSeverity.HIGH,
                    )

    # 6) External instructor / named individual + title
    for m in _INSTRUCTOR_RE.finditer(clean_text):
        _add(m.start(), m.end(), m.group(0), "외부 강사명·강사 초빙 관련 특정인 기재 금지 여부를 확인하세요.", RuleSeverity.MEDIUM)

    for m in _NAMED_PERSON_TITLE_RE.finditer(clean_text):
        name_p = m.group(1)
        if name_p in _NAMED_PERSON_SKIP_PREFIX or name_p.endswith(("학교", "학급", "과목", "교과", "교육")):
            continue
        _add(m.start(), m.end(), m.group(0), "특정 인물(강사·교수·대표 등) 실명 기재 금지 여부를 확인하세요. (도서 저자명 제외)", RuleSeverity.MEDIUM)

    # 7) Optional caller-supplied extra forbidden words (advanced override / legacy test compatibility)
    for raw_fw in extra_forbidden_words:
        fw = normalize_hwp_token(raw_fw)
        if not fw:
            continue
        # Guard '줌' verb false positive even if explicitly passed!
        if fw == "줌":
            for m in _ZOOM_KO_RE.finditer(clean_text):
                _add(m.start(), m.end(), m.group(0), "사용자 추가 금지어('줌')가 감지되었습니다.", RuleSeverity.HIGH)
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
            _add(
                m.start(),
                m.end(),
                m.group(0),
                "대학·기관·상호·수상·인증시험·강사명 등 기재 금지 사항에 해당하는지 확인하세요. (교육부·교육청 소속기관 제외)",
                RuleSeverity.HIGH,
            )

    return hits


def run_comprehensive_review_rules(
    records: list[CellRecord],
    *,
    stitched_paragraphs: list[StitchedParagraph] | None = None,
    auto_student_names: list[str] | None = None,
    forbidden_words: list[str] | None = None,
    allowed_english_nouns: list[str] | None = None,
    allowed_units: list[str] | None = None,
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
) -> tuple[list[LocalRuleIssue], list[OfficerRecord]]:
    """Run all dictionary-free structural, contextual & officer school-record checks.

    Returns `(local_rule_issues, officer_records)`.
    """
    issues: list[LocalRuleIssue] = []
    officer_records: list[OfficerRecord] = []

    stitched_by_rec: dict[int, list[StitchedParagraph]] = {}
    for sp in (stitched_paragraphs or []):
        stitched_by_rec.setdefault(id(sp.primary_record), []).append(sp)

    # 0) Officer records (임원기록 기간·소속·날짜·교차대조 검증)
    if check_officer_records:
        officer_records, off_issues = analyze_officer_records(
            records,
            stitched_paragraphs=stitched_paragraphs,
            preferred_sep=officer_separator_pref,
        )
        issues.extend(off_issues)

    # Prepare allowed English/units sets (official defaults + any optional extra items)
    eng_allow = {
        normalize_hwp_token(w).lower()
        for w in (allowed_english_nouns if allowed_english_nouns is not None else DEFAULT_ALLOWED_ENGLISH_NOUNS)
        if normalize_hwp_token(w)
    }
    units_raw = allowed_units if allowed_units is not None else DEFAULT_ALLOWED_UNITS
    units_exact = {normalize_hwp_token(u) for u in units_raw if normalize_hwp_token(u)} | _EXTRA_ALLOWED_UNITS
    units_lower = {u.lower() for u in units_exact}

    extra_fw = [normalize_hwp_token(w) for w in (forbidden_words or []) if normalize_hwp_token(w)]
    extra_neg = [normalize_hwp_token(w) for w in (negative_behavior_words or []) if normalize_hwp_token(w)]

    roster = [normalize_hwp_token(n) for n in (auto_student_names or []) if len(normalize_hwp_token(n)) >= 2]
    # Collect verbatim sentences across students for copy-paste duplicate detection
    cross_sent_map: dict[tuple[str, str], list[tuple[CellRecord, str]]] = defaultdict(list)

    for rec in records:
        if rec.is_system_cell:
            continue

        clean_text = strip_neis_system_lines(
            rec.text,
            exclude_volunteer=exclude_volunteer_all,
            exclude_club_names=exclude_club_names,
            column_role=rec.column_role,
        )
        if not clean_text:
            continue

        quoted_spans = _find_quoted_spans(clean_text)
        officer_spans = find_officer_protected_spans(clean_text)

        def _emit_rule(
            rule_type: str,
            matched_text: str,
            context: str,
            recommendation: str,
            severity: RuleSeverity,
            default_selected: bool | None = None,
        ) -> None:
            sn, uid, orig_p, dup_r, cs, ce, seg_targets = _resolve_rule_coords(rec, stitched_by_rec, matched_text)
            issues.append(
                LocalRuleIssue(
                    rule_type=rule_type,
                    location=rec.location,
                    matched_text=matched_text,
                    context=context,
                    recommendation=recommendation,
                    severity=severity,
                    selected=(severity == RuleSeverity.HIGH) if default_selected is None else default_selected,
                    student_name=rec.student_name,
                    section_name=sn,
                    para_uid=uid,
                    orig_para_text=orig_p,
                    orig_dup_rank=dup_r,
                    char_start=cs,
                    char_end=ce,
                    segment_targets=seg_targets,
                )
            )

        # --------------------------------------------------------------
        # Rule A: Cross-Student Name Contamination (타 학생 이름 혼입 감지 — 사전 0%!)
        # --------------------------------------------------------------
        if check_cross_student_names and rec.student_name and len(roster) >= 2:
            cur_st = normalize_hwp_token(rec.student_name)
            for other in roster:
                if other == cur_st:
                    continue
                if len(other) == 2 and other in _COMMON_2CHAR_NOUNS_GUARD:
                    continue
                pat_other = re.compile(rf"(?<![가-힣]){re.escape(other)}(?![가-힣])|(?<![가-힣]){re.escape(other)}(?=(?:학생|{'|'.join(KOREAN_PARTICLES)}))")
                m_o = pat_other.search(clean_text)
                if m_o:
                    s, e = m_o.start(), m_o.end()
                    ctx_s, ctx_e = max(0, s - 16), min(len(clean_text), e + 16)
                    _emit_rule(
                        "타 학생 이름 혼입",
                        m_o.group(0),
                        clean_text[ctx_s:ctx_e],
                        f"'{cur_st}' 학생 기록에 다른 학생('{other}') 성명이 포함되어 있습니다. 복사·붙여넣기 오기재 여부를 반드시 확인하세요.",
                        RuleSeverity.HIGH,
                    )

        # --------------------------------------------------------------
        # Rule B: Forbidden Terms — Structural & Contextual Engine
        # --------------------------------------------------------------
        forbidden_spans: list[tuple[int, int]] = []
        if check_forbidden_words:
            for s, e, matched, rec_msg, sev in _detect_pattern_forbidden(clean_text, rec.club_names, extra_fw):
                forbidden_spans.append((s, e))
                ctx_s, ctx_e = max(0, s - 15), min(len(clean_text), e + 15)
                _emit_rule("기재 금지어", matched, clean_text[ctx_s:ctx_e], rec_msg, sev)

        # --------------------------------------------------------------
        # Rule C: Nominal Sentence Endings (Quote-Aware) + Missing Final Period
        # --------------------------------------------------------------
        sentences = split_sentences_quote_aware(clean_text)
        if check_nominal_ending and len(clean_text) >= 8:
            for s_idx, sent in enumerate(sentences):
                s = sent.strip()
                if len(s) < 6:
                    continue
                if is_nominal_ending_sentence(s):
                    continue
                if POLITE_OR_PLAIN_ENDING_RE.search(s):
                    _emit_rule(
                        "명사형 어미",
                        s[-12:],
                        s[:80],
                        "서술형 문장은 명사형 어미(~함., ~임., ~앎., ~만듦. 등)로 종결해야 합니다.",
                        RuleSeverity.HIGH,
                    )
                elif (
                    s_idx == len(sentences) - 1
                    and len(s) >= 12
                    and not re.search(r"[.!?…\"'”’)\]」』]$", s)
                    and "가" <= s[-1] <= "힣"
                    and not rec.is_page_continuation
                ):
                    # Missing trailing period / truncated sentence at end of narrative cell!
                    _emit_rule(
                        "명사형 어미",
                        s[-12:],
                        s[-60:],
                        "문장 끝 마침표('.')가 누락되었거나 문장이 중간에 잘린 것으로 보입니다. 끝맺음을 확인하세요.",
                        RuleSeverity.HIGH,
                    )

        # --------------------------------------------------------------
        # Rule D: Hangul-First / English Restriction (Subject & Science/Book Aware)
        # --------------------------------------------------------------
        if check_english_limit and not _is_english_subject(rec):
            club_lower = {c.lower() for c in rec.club_names if c}
            for m in ENGLISH_TOKEN_RE.finditer(clean_text):
                s, e = m.start(1), m.end(1)
                tok = m.group(1)
                if _overlaps_any_span(s, e, forbidden_spans):
                    continue
                if tok.lower() in eng_allow or tok.lower() in club_lower:
                    continue
                if any(tok.lower() in cn for cn in club_lower):
                    continue
                if _SCI_CHEM_ALLOW_RE.match(tok):
                    continue
                # Book/work title inside quotes -> allowed by NEIS guidelines
                if _inside_any_span(s, e, quoted_spans):
                    continue
                # Measurement unit exception (multi-char unit or digit-prefixed 1-char unit)
                preceded_by_digit = (s > 0 and clean_text[s - 1].isdigit()) or (
                    s > 1 and clean_text[s - 1] == " " and clean_text[s - 2].isdigit()
                )
                is_unit_match = (tok in units_exact) or (tok.lower() in units_lower)
                if is_unit_match and (len(tok) >= 2 or preceded_by_digit):
                    continue
                # Blood types ('A형', 'AB형'), vitamins ('비타민 C'), geometry/math vars ('점 A', '선분 AB', '삼각형 ABC', 'x축')
                after_char = clean_text[e:e + 2]
                before_win = clean_text[max(0, s - 6):s]
                if len(tok) <= 3 and (
                    after_char.startswith(("형", "축", "급", "군", "조", "열", "행"))
                    or re.search(r"(?:비타민|삼각형|사각형|선분|직선|반직선|평면|각|점|변|꼭짓점|함수|변수|집합)\s*$", before_win)
                ):
                    continue

                ctx_s, ctx_e = max(0, s - 14), min(len(clean_text), e + 14)
                _emit_rule(
                    "영문 표기",
                    tok,
                    clean_text[ctx_s:ctx_e],
                    "생기부는 한글 입력 원칙입니다. 외국인 성명·도로명 주소·도서/저자명·허용 명사/단위가 아니면 한글로 바꾸세요.",
                    RuleSeverity.MEDIUM,
                )

        # --------------------------------------------------------------
        # Rule E: Discouraged Special Characters & Emojis
        # --------------------------------------------------------------
        if check_special_chars:
            for m in DISCOURAGED_SYMBOL_RE.finditer(clean_text):
                s, e = m.start(), m.end()
                sym = m.group(0)
                if sym == "+" and s > 0 and clean_text[max(0, s - 2):s].upper() in ("RH", "A", "B", "O"):
                    continue
                ctx_s, ctx_e = max(0, s - 14), min(len(clean_text), e + 14)
                _emit_rule(
                    "특수문자 지양",
                    sym,
                    clean_text[ctx_s:ctx_e],
                    "특수문자·수학기호(+×÷=)·도형기호(○△□)·화살표·이모지 사용은 지양합니다. 한글로 풀어 쓰세요.",
                    RuleSeverity.MEDIUM,
                )

        # --------------------------------------------------------------
        # Rule F: [행동특성 및 종합의견] Negative Behavior Polarity & 누가기록 확인 (Clause-Aware!)
        # --------------------------------------------------------------
        if check_negative_behavior and _is_behavior_column(rec):
            reported_neg: set[str] = set()
            for sent in sentences:
                # Evaluate positive-resolution / negation PER CLAUSE so a positive first clause
                # ('포기하지 않고 끝까지 노력하나') NEVER masks a negative second clause ('감정 조절에 어려움이 있어 지도가 필요함')!
                clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(sent) if c.strip()] or [sent]
                for clause in clauses:
                    if _POSITIVE_RESOLUTION_RE.search(clause):
                        continue
                    for pat in _NEG_BEHAVIOR_PATTERNS:
                        for m in pat.finditer(clause):
                            kw = m.group(0).strip()
                            if kw and kw not in reported_neg:
                                reported_neg.add(kw)
                                _emit_rule(
                                    "누가기록 확인",
                                    kw,
                                    sent[:80],
                                    "[행동특성 및 종합의견] 부정적 행동특성 입력 시 누가기록이 필수입니다. 누가기록 작성 여부를 확인하세요.",
                                    RuleSeverity.MEDIUM,
                                )
                    for nw in extra_neg:
                        if nw in clause and nw not in reported_neg:
                            reported_neg.add(nw)
                            _emit_rule(
                                "누가기록 확인",
                                nw,
                                sent[:80],
                                "[행동특성 및 종합의견] 부정적 행동특성 입력 시 누가기록이 필수입니다. 누가기록 작성 여부를 확인하세요.",
                                RuleSeverity.MEDIUM,
                            )

        # --------------------------------------------------------------
        # Rule G: Bracket & Quote Pair Integrity (괄호·따옴표 짝 불일치)
        # --------------------------------------------------------------
        if check_punctuation_integrity:
            for op, cl, label in _BRACKET_PAIRS:
                cnt_op = clean_text.count(op)
                cnt_cl = clean_text.count(cl)
                if cnt_op != cnt_cl:
                    bad_char = op if cnt_op > cnt_cl else cl
                    idx_b = clean_text.rfind(bad_char) if cnt_op > cnt_cl else clean_text.find(bad_char)
                    ctx_s, ctx_e = max(0, idx_b - 16), min(len(clean_text), idx_b + 18)
                    _emit_rule(
                        "괄호·따옴표 짝",
                        clean_text[max(0, idx_b - 4): min(len(clean_text), idx_b + 5)],
                        clean_text[ctx_s:ctx_e],
                        f"{label}의 열림({cnt_op}개)과 닫힘({cnt_cl}개) 짝이 맞지 않습니다.",
                        RuleSeverity.HIGH,
                    )
            cnt_dq = clean_text.count('"')
            if cnt_dq % 2 != 0:
                idx_dq = clean_text.rfind('"')
                ctx_s, ctx_e = max(0, idx_dq - 16), min(len(clean_text), idx_dq + 18)
                _emit_rule(
                    "괄호·따옴표 짝",
                    clean_text[max(0, idx_dq - 4): min(len(clean_text), idx_dq + 5)],
                    clean_text[ctx_s:ctx_e],
                    f'큰따옴표("")가 홀수({cnt_dq}개)로 입력되어 짝이 맞지 않습니다.',
                    RuleSeverity.HIGH,
                )

        # --------------------------------------------------------------
        # Rule H: NEIS UTF-8 Byte Limit Check (나이스 바이트 초과 — 영역별 분리/통합 지원)
        # --------------------------------------------------------------
        if check_byte_limit:
            for actual_b, max_b, dom_label in _check_neis_byte_limits(
                rec,
                clean_text,
                school_level,
                exclude_volunteer=exclude_volunteer_all,
                exclude_club_names=exclude_club_names,
            ):
                _emit_rule(
                    "바이트 초과",
                    f"{actual_b}B / {max_b}B",
                    clean_text[:60],
                    f"{dom_label} 나이스 입력 한도({max_b}바이트)를 {actual_b - max_b}바이트 초과했습니다.",
                    RuleSeverity.HIGH,
                    default_selected=False,
                )

        # --------------------------------------------------------------
        # Rule I: Intra-cell Duplicates & Cross-student Copy-Paste Collection
        # --------------------------------------------------------------
        if check_duplicates:
            # 1) Adjacent duplicate Hangul word ('적극적으로 적극적으로', '매우 매우')
            for m in _ADJACENT_DUP_WORD_RE.finditer(clean_text):
                w = m.group(1)
                if w in _NATURAL_REDUPLICATIVES:
                    continue
                s, e = m.start(), m.end()
                ctx_s, ctx_e = max(0, s - 12), min(len(clean_text), e + 12)
                _emit_rule(
                    "중복 표현",
                    m.group(0),
                    clean_text[ctx_s:ctx_e],
                    f"동일한 어휘('{w}')가 연속으로 중복 입력되었습니다.",
                    RuleSeverity.HIGH,
                )

            # 2) Same sentence repeated verbatim inside the SAME student's cell
            seen_in_cell: set[str] = set()
            for sent in sentences:
                norm_s = re.sub(r"\s+", " ", sent).strip()
                if len(norm_s) >= 20:
                    if norm_s in seen_in_cell:
                        _emit_rule(
                            "중복 표현",
                            norm_s[:24],
                            norm_s[:80],
                            "같은 학생 기록 안에 완전히 동일한 문장이 중복 입력되었습니다.",
                            RuleSeverity.HIGH,
                        )
                    else:
                        seen_in_cell.add(norm_s)
                if len(norm_s) >= 40 and rec.student_name:
                    col_k = re.sub(r"\s+", "", rec.column_role or "")
                    cross_sent_map[(col_k, norm_s)].append((rec, sent))

        # --------------------------------------------------------------
        # Rule J: 1st/2nd Person Perspective Leak & Impossible Calendar Dates
        # --------------------------------------------------------------
        for m in _FIRST_SECOND_PERSON_RE.finditer(clean_text):
            s, e = m.start(1), m.end(1)
            if _inside_any_span(s, e, quoted_spans):
                continue
            ctx_s, ctx_e = max(0, s - 14), min(len(clean_text), e + 14)
            _emit_rule(
                "시점·날짜 확인",
                m.group(1),
                clean_text[ctx_s:ctx_e],
                "생기부는 교사 관찰 3인칭 시점으로 작성해야 합니다. 1·2인칭 표현('저는/제가/내가/우리 반' 등)이 혼입되지 않았는지 확인하세요.",
                RuleSeverity.MEDIUM,
            )

        for m in _KOREAN_DATE_RE.finditer(clean_text):
            s, e = m.start(), m.end()
            if _inside_any_span(s, e, officer_spans):
                continue
            # Use leap year (2024) when year is omitted so valid '2월 29일' NEVER false-positives!
            y_val = int(m.group("y")) if m.group("y") else 2024
            m_val = int(m.group("m"))
            d_val = int(m.group("d"))
            try:
                date(y_val, m_val, d_val)
            except ValueError:
                ctx_s, ctx_e = max(0, s - 12), min(len(clean_text), e + 12)
                _emit_rule(
                    "시점·날짜 확인",
                    m.group(0),
                    clean_text[ctx_s:ctx_e],
                    f"실제 달력에 존재하지 않는 날짜('{m.group(0)}')입니다. 오기 여부를 확인하세요.",
                    RuleSeverity.HIGH,
                )

    # Cross-student verbatim long-sentence copy-paste detection (ONLY 2~3 students sharing exact >=40-char sentence!)
    if check_duplicates:
        for (_col_k, norm_s), entries in cross_sent_map.items():
            distinct_students = list(dict.fromkeys(r.student_name for r, _ in entries if r.student_name))
            if 2 <= len(distinct_students) <= 3:
                names_str = ", ".join(distinct_students)
                for rec, orig_sent in entries:
                    sn, uid, orig_p, dup_r, cs, ce, seg_targets = _resolve_rule_coords(rec, stitched_by_rec, orig_sent[:28])
                    issues.append(
                        LocalRuleIssue(
                            rule_type="중복 표현",
                            location=rec.location,
                            matched_text=orig_sent[:24],
                            context=orig_sent[:80],
                            recommendation=f"다른 학생({names_str})과 40자 이상 완전히 동일한 문장이 발견되었습니다. 복붙 오기재 여부를 확인하세요.",
                            severity=RuleSeverity.MEDIUM,
                            selected=False,
                            student_name=rec.student_name,
                            section_name=sn,
                            para_uid=uid,
                            orig_para_text=orig_p,
                            orig_dup_rank=dup_r,
                            char_start=cs,
                            char_end=ce,
                            segment_targets=seg_targets,
                        )
                    )

    return issues, officer_records
