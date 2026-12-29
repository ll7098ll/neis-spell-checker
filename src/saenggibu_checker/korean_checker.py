"""100% Offline, Dictionary-Free Korean Grammar, Josa Harmony & Anti-User-Dict Typo Guard.

Runs completely independently of Hancom Office's personal PC User Dictionary (`%APPDATA%\\HNC\\User\\...\\Dics`):
1. Hangul jongseong (batchim) particle harmony checker (`은/는`, `이/가`, `을/를`, `과/와`, `으로/로`)
   verified via `kiwipiepy` morphological tagging & contrastive log-probability scoring (zero false positives
   on intact lexical nouns/adverbs like `가을`, `진로`, `서로`, `스스로`, `마음을`!).
2. High-certainty Korean phonological/morphological typo guard (dropped `ㅆ` past-tense batchim like
   `풀엇다`/`틀렷습니다`/`햇다`, unambiguous spelling confusions like `되서`→`돼서`, `역활`→`역할`, `몇일`→`며칠`,
   `할께`→`할게`, `맟춤법`→`맞춤법`, `참며하`→`참여하`, etc.) so errors are NEVER missed even if accidentally
   added to a PC's Hancom User Dictionary or on Hancom-free Tier 3 PCs.
3. Invisible Unicode whitespace (`\\u00A0`, `\\u200B`, `\\uFEFF`), full-width punctuation, and duplicate
   punctuation (`..`, `,,`, `.,`, `,.`) auto-fix detector.
4. Quote- and date-aware Korean sentence splitter (`split_sentences_quote_aware`).
"""

from __future__ import annotations

import re
import threading

from saenggibu_checker.models import (
    CellRecord,
    IssueAction,
    IssueKind,
    SpellIssue,
    StitchedParagraph,
)
from saenggibu_checker.neis_filter import find_club_protected_spans
from saenggibu_checker.officer_checker import find_officer_protected_spans
from saenggibu_checker.spacing_filter import compute_para_dup_ranks
from saenggibu_checker.whitelist import WhitelistMatcher, strip_token_punctuation

_KIWI_LOCK = threading.Lock()
_KIWI_INSTANCE = None
_KIWI_TRIED = False


def get_kiwi():
    """Lazy thread-safe singleton for 100% offline `kiwipiepy.Kiwi` (returns None if unavailable)."""
    global _KIWI_INSTANCE, _KIWI_TRIED
    if _KIWI_TRIED:
        return _KIWI_INSTANCE
    with _KIWI_LOCK:
        if _KIWI_TRIED:
            return _KIWI_INSTANCE
        _KIWI_TRIED = True
        try:
            from kiwipiepy import Kiwi

            _KIWI_INSTANCE = Kiwi()
        except Exception:
            _KIWI_INSTANCE = None
    return _KIWI_INSTANCE


def _hangul_jongseong(ch: str) -> int:
    """Return Hangul jongseong index (0=no batchim, 8='ㄹ', 1..27=batchim), or -1 if not Hangul syllable."""
    if not ch or not ("가" <= ch <= "힣"):
        return -1
    return (ord(ch) - 0xAC00) % 28


def split_sentences_quote_aware(text: str) -> list[str]:
    """Split Korean narrative text into sentences WITHOUT breaking inside quotes, parens, or date ranges.

    Fixes false nominal-ending splits on direct quotations like:
      `"나는 할 수 있다."라고 말하며 발표함.` -> stays 1 intact sentence!
      `1학기 학급회장(2025.03.01.-2025.08.18.)으로 활동함. 원리를 앎.` -> 2 clean sentences!
      `발표를 했다. (소수)÷(소수)를 설명함.` -> 2 clean sentences!
    """
    if not text or not text.strip():
        return []

    out: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        out.extend(_split_line_pure_python(line))
    return out


def _split_line_pure_python(line: str) -> list[str]:
    sents: list[str] = []
    buf: list[str] = []
    depth_paren = 0
    in_dquote = False
    in_squote = False
    n = len(line)
    i = 0
    while i < n:
        ch = line[i]
        buf.append(ch)
        if ch in "([‘“「『《":
            depth_paren += 1
        elif ch in ")]’”」』》":
            depth_paren = max(0, depth_paren - 1)
        elif ch == '"':
            in_dquote = not in_dquote
        elif ch == "'":
            in_squote = not in_squote

        if ch in ".!?" and depth_paren == 0 and not in_dquote and not in_squote:
            prev_digit = i > 0 and line[i - 1].isdigit()
            next_digit = i + 1 < n and line[i + 1].isdigit()
            next_space = i + 1 < n and line[i + 1].isspace()
            # Protect spaced dates like '2025. 3. 1.' from splitting after '2025.' or '3.'
            spaced_date_cont = prev_digit and next_space and bool(re.match(r"^\s*\d{1,2}\.", line[i + 1:]))
            if not (prev_digit and next_digit) and not spaced_date_cont and next_space:
                sent = "".join(buf).strip()
                if sent:
                    sents.append(sent)
                buf = []
        i += 1
    rem = "".join(buf).strip()
    if rem:
        sents.append(rem)
    return sents


# ======================================================================
# 1. Batchim-based Korean Particle (조사) Harmony Checker (Kiwi-verified)
# ======================================================================
_HANGUL_WORD_RE = re.compile(r"[가-힣]{2,}")
_JOSA_TAGS = {"JKS", "JKO", "JKB", "JX", "JC"}
_NOUN_LIKE_TAGS = {"NNG", "NNP", "NNB", "NP", "NR", "XR", "SL", "SN", "XSN"}
_VERB_ADJ_TAGS = {"VV", "VA", "VX", "VCP", "VCN"}


def _candidate_josa_fix(word: str) -> tuple[str, str, str] | None:
    """If `word` ends in a particle contradicting its preceding Hangul syllable's batchim,
    return `(fixed_word, wrong_josa, right_josa)`, else None.
    """
    if len(word) < 2:
        return None

    # Check 2-char particle '으로' first (must be preceded by non-ㄹ batchim; NO batchim or ㄹ -> '로'!)
    if len(word) >= 3 and word.endswith("으로"):
        prev_ch = word[-3]
        jong = _hangul_jongseong(prev_ch)
        if jong in (0, 8):  # No batchim or ㄹ batchim -> should be '로'
            return f"{word[:-2]}로", "으로", "로"
        return None

    last_ch = word[-1]
    prev_ch = word[-2]
    jong = _hangul_jongseong(prev_ch)
    if jong < 0:
        return None

    # Single-char particle mismatches
    if last_ch == "은" and jong == 0:
        return f"{word[:-1]}는", "은", "는"
    if last_ch == "는" and jong != 0:
        return f"{word[:-1]}은", "는", "은"
    if last_ch == "을" and jong == 0:
        return f"{word[:-1]}를", "을", "를"
    if last_ch == "를" and jong != 0:
        return f"{word[:-1]}을", "를", "을"
    if last_ch == "과" and jong == 0:
        return f"{word[:-1]}와", "과", "와"
    if last_ch == "와" and jong != 0:
        return f"{word[:-1]}과", "와", "과"
    if last_ch == "이" and jong == 0:
        return f"{word[:-1]}가", "이", "가"
    if last_ch == "가" and jong != 0:
        return f"{word[:-1]}이", "가", "이"
    if last_ch == "로" and jong not in (0, 8):
        return f"{word[:-1]}으로", "로", "으로"

    return None


def _tokens_covering_span(tokens, s: int, e: int) -> list:
    return [t for t in tokens if t.start < e and (t.start + t.len) > s]


def _verify_josa_error_with_kiwi(
    kiwi,
    line_text: str,
    w_start: int,
    w_end: int,
    orig_word: str,
    fixed_word: str,
    wrong_josa: str,
    right_josa: str,
) -> bool:
    """Confirm with `kiwipiepy` that `orig_word -> fixed_word` is a genuine batchim-josa error
    with virtually zero false positives on intact words (가을, 진로, 서로, 스스로, 높은, 있는, ...).
    """
    if kiwi is None:
        return False

    # Build a crisp local context window around [w_start, w_end)
    win_s = max(0, line_text.rfind(" ", 0, max(0, w_start - 10)))
    if win_s > 0:
        win_s += 1
    win_e = line_text.find(" ", min(len(line_text), w_end + 12))
    if win_e < 0:
        win_e = len(line_text)

    orig_win = line_text[win_s:win_e]
    rel_s = w_start - win_s
    rel_e = w_end - win_s
    fixed_win = orig_win[:rel_s] + fixed_word + orig_win[rel_e:]

    try:
        orig_toks, orig_score = kiwi.analyze(orig_win)[0]
        fixed_toks, fixed_score = kiwi.analyze(fixed_win)[0]
    except Exception:
        return False

    o_span = _tokens_covering_span(orig_toks, rel_s, rel_e)
    f_span = _tokens_covering_span(fixed_toks, rel_s, rel_s + len(fixed_word))
    if not o_span or not f_span:
        return False

    # Guard 1: If Kiwi recognizes `orig_word` itself as a SINGLE intact lexical token (e.g. 가을, 진로, 서로, 스스로, 바로, 마음) -> NOT an error!
    if len(o_span) == 1 and o_span[0].start == rel_s and o_span[0].len == len(orig_word):
        return False

    # Guard 2: `fixed_word` MUST cleanly end with a genuine JOSA token matching `right_josa` attached to a noun-like stem!
    f_last = f_span[-1]
    if f_last.tag not in _JOSA_TAGS or f_last.form != right_josa:
        return False
    if len(f_span) < 2 or f_span[-2].tag not in _NOUN_LIKE_TAGS:
        return False

    # Case 1 (Direct Josa Tag Violation): Kiwi explicitly parsed `orig_word` as [noun-like, wrong_josa(J*)]!
    # Catches '연필으로', '책를', '독서록를' immediately even when LM score diff is small/0!
    o_last = o_span[-1]
    if (
        len(o_span) >= 2
        and o_last.tag in _JOSA_TAGS
        and o_last.form == wrong_josa
        and o_span[-2].tag in _NOUN_LIKE_TAGS
    ):
        # Make sure the score didn't drop dramatically (sanity guard)
        if fixed_score >= orig_score - 1.5:
            return True

    # Guard 3: If `orig_word` is parsed as a normal verb/adjective conjugation (e.g. 높은, 있는, 가는, 없이, 같이, 다가가는) -> skip!
    if any(t.tag in _VERB_ADJ_TAGS for t in o_span) and not any(t.tag == "VCP" and t.len == 0 for t in o_span):
        # Allow through ONLY if score jump is massive (e.g. '보고서을' mis-parsed as 보+고서+을 -> diff +26.9!)
        if fixed_score - orig_score < 12.0:
            return False

    # Case 2 (Contrastive Score Breakthrough): Replacing wrong particle with batchim-matching particle
    # dramatically improves morphological probability (e.g. 보고서을 +26.9, 발표은 +15.6, 교과서과 +16.0)
    if fixed_score - orig_score >= 6.5:
        return True

    return False


# ======================================================================
# 2. High-Certainty Anti-User-Dict Typo Guard (Independent of Hancom F8!)
# ======================================================================
# Safe past-tense ㅅ-instead-of-ㅆ endings (explicitly excludes real verbs '빼앗다', '잇다', '무엇')
_DROPPED_SS_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"(?<![가-힣])([가-힣]+?)(엇)(다|습니다|음|으며|으나|는데|고|지만|어)(?![가-힣])"), "었", "과거 시제 어미 '었' 받침 오타"),
    (re.compile(r"(?<![가-힣])([가-힣]+?)(앗)(다|습니다|음|으며|으나|는데|고|지만|아)(?![가-힣])"), "았", "과거 시제 어미 '았' 받침 오타"),
    (re.compile(r"(?<![가-힣])([가-힣]+?)(엿)(다|습니다|음|으며|으나|는데|고|지만|어)(?![가-힣])"), "였", "과거 시제 어미 '였' 받침 오타"),
    (re.compile(r"(?<![가-힣])([가-힣]*?)(햇)(다|습니다|음|으며|으나|는데|고|지만|어)(?![가-힣])"), "했", "과거 시제 '했' 받침 오타"),
    (re.compile(r"(?<![가-힣])([가-힣]*?)(됏)(다|습니다|음|으며|으나|는데|고|지만|어)(?![가-힣])"), "됐", "과거 시제 '됐' 받침 오타"),
    (re.compile(r"(?<![가-힣])([가-힣]*?)(봣)(다|습니다|음|으며|으나|는데|고|지만)(?![가-힣])"), "봤", "과거 시제 '봤' 받침 오타"),
    (re.compile(r"(?<![가-힣])([가-힣]*?)(갓)(다|습니다|음|으며|으나|는데)(?![가-힣])"), "갔", "과거 시제 '갔' 받침 오타"),
    (re.compile(r"(?<![가-힣])([가-힣]*?)(왓)(다|습니다|음|으며|으나|는데)(?![가-힣])"), "왔", "과거 시제 '왔' 받침 오타"),
    (re.compile(r"(?<![가-힣])([가-힣]+?)(렷)(다|습니다|음|으며|으나|는데|고|지만)(?![가-힣])"), "렸", "과거 시제 '렸' 받침 오타"),
)
_DROPPED_SS_EXCEPTIONS = {"빼앗다", "빼앗고", "빼앗아", "빼앗음", "빼앗으며", "빼앗으나", "빼앗는데", "빼앗습니다", "빼앗지만"}

# Unambiguous Korean spelling errors (100% non-standard regardless of context)
_UNAMBIGUOUS_TYPO_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"맟춤법"), "맞춤법", "철자 오타 ('맟춤법' → '맞춤법')"),
    (re.compile(r"맟추"), "맞추", "철자 오타 ('맟추-' → '맞추-')"),
    (re.compile(r"맟춰"), "맞춰", "철자 오타 ('맟춰' → '맞춰')"),
    (re.compile(r"참며하"), "참여하", "철자 오타 ('참며하-' → '참여하-')"),
    (re.compile(r"참며함"), "참여함", "철자 오타 ('참며함' → '참여함')"),
    (re.compile(r"참며했"), "참여했", "철자 오타 ('참며했-' → '참여했-')"),
    (re.compile(r"참며율"), "참여율", "철자 오타 ('참며율' → '참여율')"),
    (re.compile(r"안되서(?![가-힣])"), "안 돼서", "어미 축약 오타 ('안되서' → '안 돼서')"),
    (re.compile(r"안되요(?![가-힣])"), "안 돼요", "어미 축약 오타 ('안되요' → '안 돼요')"),
    (re.compile(r"(?<![가-힣])([가-힣]{0,4})되서(?![가-힣])"), r"\1돼서", "어미 축약 오타 ('-되서' → '-돼서')"),
    (re.compile(r"(?<![가-힣])([가-힣]*?[할갈볼줄올될])께(?![가-힣])"), r"\1게", "어미 표기 오타 ('-ㄹ께' → '-ㄹ게')"),
    (re.compile(r"(?<![가-힣])몇일"), "며칠", "맞춤법 오타 ('몇일' → '며칠')"),
    (re.compile(r"어떻해"), "어떡해", "맞춤법 오타 ('어떻해' → '어떡해')"),
    (re.compile(r"역활"), "역할", "철자 오타 ('역활' → '역할')"),
    (re.compile(r"어의없"), "어이없", "철자 오타 ('어의없-' → '어이없-')"),
    (re.compile(r"(?<![가-힣])금새(?![가-힣])"), "금세", "맞춤법 오타 ('금새' → '금세')"),
    (re.compile(r"설레임"), "설렘", "맞춤법 오타 ('설레임' → '설렘')"),
    (re.compile(r"설레여"), "설레어", "어미 활용 오타 ('설레여' → '설레어')"),
    (re.compile(r"(?<![가-힣])일찍히(?![가-힣])"), "일찍이", "부사 표기 오타 ('일찍히' → '일찍이')"),
    (re.compile(r"(?<![가-힣])깨끗히(?![가-힣])"), "깨끗이", "부사 표기 오타 ('깨끗히' → '깨끗이')"),
    (re.compile(r"(?<![가-힣])곰곰히(?![가-힣])"), "곰곰이", "부사 표기 오타 ('곰곰히' → '곰곰이')"),
    (re.compile(r"(?<![가-힣])깊숙히(?![가-힣])"), "깊숙이", "부사 표기 오타 ('깊숙히' → '깊숙이')"),
    (re.compile(r"(?<![가-힣])느긋히(?![가-힣])"), "느긋이", "부사 표기 오타 ('느긋히' → '느긋이')"),
    (re.compile(r"(?<![가-힣])반듯히(?![가-힣])"), "반듯이", "부사 표기 오타 ('반듯히' → '반듯이')"),
    (re.compile(r"(?<![가-힣])웬지(?![가-힣])"), "왠지", "맞춤법 오타 ('웬지' → '왠지')"),
    (re.compile(r"(?<![가-힣])왠만"), "웬만", "맞춤법 오타 ('왠만-' → '웬만-')"),
    (re.compile(r"(?<![가-힣])문안히(?![가-힣])"), "무난히", "철자 오타 ('문안히' → '무난히')"),
)

# ======================================================================
# 3. Invisible Unicode Characters & Duplicate/Full-Width Punctuation
# ======================================================================
_INVISIBLE_SPACE_RE = re.compile(r"[\u00A0\u200B\u200C\u200D\uFEFF]+")
_FULLWIDTH_PUNCT_MAP = str.maketrans({"！": "!", "？": "?", "，": ",", "．": ".", "（": "(", "）": ")"})
_FULLWIDTH_PUNCT_RE = re.compile(r"[！？，．（）]+")
_DUP_PUNCT_RE = re.compile(r"(?<!\.)\.\.(?!\.)|,,|\.,|,\.")


def _spans_overlap(a_s: int, a_e: int, b_s: int, b_e: int) -> bool:
    return a_s < b_e and a_e > b_s


def detect_local_korean_grammar_issues(
    cell_records: list[CellRecord],
    existing_issues: list[SpellIssue],
    start_index: int,
    *,
    stitched_paragraphs: list[StitchedParagraph] | None = None,
    whitelist: WhitelistMatcher | None = None,
    enable_grammar_checks: bool = True,
    enable_punctuation_checks: bool = True,
) -> list[SpellIssue]:
    """Run independent 100% offline Korean grammar, josa harmony, anti-user-dict typo & invisible-char checks.

    Never duplicates spans already flagged by Hancom F8, and always protects officer period blocks,
    student names, and dynamic cell club names!
    """
    from saenggibu_checker.table_stitcher import resolve_issue_on_stitched_paragraph

    if not enable_grammar_checks and not enable_punctuation_checks:
        return []

    stitched_by_idx: dict[int, StitchedParagraph] = {}
    if stitched_paragraphs is not None:
        raw_staged: list[tuple[CellRecord, str]] = [
            (sp.primary_record, sp.virtual_text) for sp in stitched_paragraphs
        ]
        for i, sp in enumerate(stitched_paragraphs):
            stitched_by_idx[i] = sp
    else:
        raw_staged = []
        for rec in cell_records:
            if rec.is_system_cell:
                continue
            for ln in (rec.text or "").splitlines():
                s = ln.strip()
                if s:
                    raw_staged.append((rec, s))

    dup_ranks = compute_para_dup_ranks(raw_staged)
    by_para: dict[int, list[SpellIssue]] = {}
    for ex in existing_issues:
        if ex.staged_para_idx >= 0:
            by_para.setdefault(ex.staged_para_idx, []).append(ex)

    kiwi = get_kiwi() if enable_grammar_checks else None
    found: list[SpellIssue] = []
    idx = start_index

    for p_idx, (rec, line_text) in enumerate(raw_staged):
        if not line_text:
            continue
        st_para = stitched_by_idx.get(p_idx)
        loc_label = st_para.location_label if st_para is not None else rec.location
        dup_rank = dup_ranks[p_idx]

        # Track occupied spans from Hancom F8 using VIRTUAL-TEXT coordinates (NEVER orig-offset shifted coords!)
        occupied: list[tuple[int, int]] = []
        for ex in by_para.get(p_idx, []):
            es = ex.virtual_char_start if ex.virtual_char_start >= 0 else ex.char_start
            ee = ex.virtual_char_end if ex.virtual_char_end > 0 else ex.char_end
            if es >= 0 and ee > es:
                occupied.append((es, ee))

        officer_spans = find_officer_protected_spans(line_text)
        club_spans = find_club_protected_spans(line_text, column_role=rec.column_role)

        def _is_blocked(s: int, e: int) -> bool:
            if any(_spans_overlap(s, e, os, oe) for os, oe in occupied):
                return True
            if any(os <= s and e <= oe for os, oe in officer_spans):
                return True
            if any(cs <= s and e <= ce for cs, ce in club_spans):
                return True
            return False

        def _emit(
            s: int,
            e: int,
            orig: str,
            repl: str,
            cat: str,
            help_txt: str,
            kind: IssueKind,
            detector: str,
        ) -> None:
            nonlocal idx
            if not orig or orig == repl or _is_blocked(s, e):
                return
            occupied.append((s, e))
            ctx_s = max(0, s - 14)
            ctx_e = min(len(line_text), e + 14)
            anchor = line_text[max(0, s - 8):e]
            idx += 1
            cand = SpellIssue(
                index=idx,
                original_word=orig,
                suggestions=[repl] if repl != "" else [],
                selected_replacement=repl,
                category=cat,
                help_text=help_txt,
                context=line_text[ctx_s:ctx_e],
                kind=kind,
                selected=True,
                raw_saveblock=orig,
                context_anchor=anchor,
                staged_para_idx=p_idx,
                staged_para_text=line_text,
                staged_para_dup_rank=dup_rank,
                char_start=s,
                char_end=e,
                student_hint=loc_label,
                source_detector=detector,
            )
            if st_para is not None:
                resolved = resolve_issue_on_stitched_paragraph(cand, st_para)
                if resolved is not None:
                    found.append(resolved)
            else:
                found.append(cand)

        if enable_grammar_checks:
            # 1) Unambiguous dropped-ㅆ past tense typos (independent of Hancom User Dictionary!)
            for pat, repl_mid, desc in _DROPPED_SS_RULES:
                for m in pat.finditer(line_text):
                    full_w = m.group(0)
                    if full_w in _DROPPED_SS_EXCEPTIONS or full_w.startswith(("빼앗", "되빼앗")):
                        continue
                    fixed_w = f"{m.group(1)}{repl_mid}{m.group(3)}"
                    _emit(
                        m.start(),
                        m.end(),
                        full_w,
                        fixed_w,
                        "어미 오타(로컬 보완)",
                        f"{desc}: '{full_w}' → '{fixed_w}' (한글 사용자 사전과 무관하게 검출됨)",
                        IssueKind.TYPO,
                        "로컬 문법·조사 검사",
                    )

            # 2) Unambiguous non-standard spelling confusions (expand to full whitespace-delimited token for clean replace)
            for pat, repl_pat, desc in _UNAMBIGUOUS_TYPO_RULES:
                for m in pat.finditer(line_text):
                    s, e = m.start(), m.end()
                    orig_sub = m.group(0)
                    fixed_sub = pat.sub(repl_pat, orig_sub)
                    if fixed_sub == orig_sub:
                        continue
                    # Expand to word bounds so Stage-2 Track Changes replaces the clean whole word
                    ws = s
                    while ws > 0 and "가" <= line_text[ws - 1] <= "힣":
                        ws -= 1
                    we = e
                    while we < len(line_text) and "가" <= line_text[we] <= "힣":
                        we += 1
                    full_orig = line_text[ws:we]
                    full_fixed = line_text[ws:s] + fixed_sub + line_text[e:we]
                    _emit(
                        ws,
                        we,
                        full_orig,
                        full_fixed,
                        "맞춤법 오타(로컬 보완)",
                        f"{desc} (한글 사용자 사전과 무관하게 검출됨)",
                        IssueKind.TYPO,
                        "로컬 문법·조사 검사",
                    )

            # 3) Batchim-based Korean josa harmony check (Kiwi morphological + contrastive score verified)
            if kiwi is not None:
                for m in _HANGUL_WORD_RE.finditer(line_text):
                    w = m.group(0)
                    ws, we = m.start(), m.end()
                    if _is_blocked(ws, we):
                        continue
                    # Skip student names & dynamic club names cleanly
                    if whitelist is not None:
                        is_wl, _ = whitelist.match(w, dynamic_club_names=rec.club_names)
                        if is_wl:
                            continue
                    cand_fix = _candidate_josa_fix(w)
                    if cand_fix is None:
                        continue
                    fixed_w, wrong_j, right_j = cand_fix
                    if _verify_josa_error_with_kiwi(kiwi, line_text, ws, we, w, fixed_w, wrong_j, right_j):
                        _emit(
                            ws,
                            we,
                            w,
                            fixed_w,
                            "조사 호응 오류",
                            f"앞 글자 받침에 맞지 않는 조사('{wrong_j}')입니다. '{fixed_w}'(조사 '{right_j}')로 고치세요.",
                            IssueKind.TYPO,
                            "로컬 문법·조사 검사",
                        )

        if enable_punctuation_checks:
            # 4) Invisible Unicode spaces (NBSP / zero-width) — clamp 1-char anchor expansion so adjacent matches never block each other!
            for m in _INVISIBLE_SPACE_RE.finditer(line_text):
                s, e = m.start(), m.end()
                raw_ch = m.group(0)
                ls = max(0, s - 1)
                re_e = min(len(line_text), e + 1)
                for os_i, oe_i in occupied:
                    if _spans_overlap(ls, s, os_i, oe_i):
                        ls = max(ls, min(s, oe_i))
                    if _spans_overlap(e, re_e, os_i, oe_i):
                        re_e = min(re_e, max(e, os_i))
                orig_p = line_text[ls:re_e]
                if "\u00A0" in raw_ch:
                    fixed_p = line_text[ls:s] + " " + line_text[e:re_e]
                    _emit(
                        ls,
                        re_e,
                        orig_p,
                        fixed_p,
                        "비표준 공백(NBSP)",
                        "복사·붙여넣기 과정에서 들어간 줄바꿈 없는 특수 공백(NBSP)입니다. 일반 공백으로 정리하세요.",
                        IssueKind.OBVIOUS_SPACING,
                        "로컬 연속공백/부호 검사",
                    )
                else:
                    fixed_p = line_text[ls:s] + line_text[e:re_e]
                    _emit(
                        ls,
                        re_e,
                        orig_p,
                        fixed_p,
                        "숨은 제어문자(폭 없는 공백)",
                        "보이지 않는 유니코드 제로폭 공백이 포함되어 있습니다. 제거하세요.",
                        IssueKind.OBVIOUS_SPACING,
                        "로컬 연속공백/부호 검사",
                    )

            # 5) Full-width punctuation (！ ？ ， ． （ ）)
            for m in _FULLWIDTH_PUNCT_RE.finditer(line_text):
                s, e = m.start(), m.end()
                orig_p = m.group(0)
                fixed_p = orig_p.translate(_FULLWIDTH_PUNCT_MAP)
                _emit(
                    s,
                    e,
                    orig_p,
                    fixed_p,
                    "전각 문장부호",
                    f"전각 문장부호('{orig_p}')가 입력되었습니다. 표준 반각 부호('{fixed_p}')로 바꾸세요.",
                    IssueKind.OBVIOUS_SPACING,
                    "로컬 연속공백/부호 검사",
                )

            # 6) Duplicate / mistyped punctuation ('..', ',,', '.,', ',.')
            for m in _DUP_PUNCT_RE.finditer(line_text):
                s, e = m.start(), m.end()
                raw_dup = m.group(0)
                # Guard: Korean date list punctuation like '2025.03.01., 2025.04.02.' is valid!
                if raw_dup == ".," and re.search(r"(?:20\d{2}\.\s*\d{1,2}\.\s*\d{1,2}|\d{1,2}\.\s*\d{1,2})\.$", line_text[: s + 1]):
                    continue
                ls = max(0, s - 2)
                orig_p = line_text[ls:e]
                repl_punct = "," if raw_dup == ",," else "."
                fixed_p = line_text[ls:s] + repl_punct
                _emit(
                    ls,
                    e,
                    orig_p,
                    fixed_p,
                    "중복 문장부호",
                    f"문장부호('{raw_dup}')가 중복 입력되었습니다. '{repl_punct}' 하나로 정리하세요.",
                    IssueKind.OBVIOUS_SPACING,
                    "로컬 연속공백/부호 검사",
                )

    return found
