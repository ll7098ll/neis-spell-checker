"""Within-file subject and class comparisons. All positions refer to the source view."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass

from saenggibu_checker.korean_checker import sentence_ranges
from saenggibu_checker.models import CellRecord, LocalRuleIssue, RuleSeverity
from saenggibu_checker.rule_catalog import RecordView


@dataclass(frozen=True, slots=True)
class SubjectSpan:
    name: str
    body: str
    start: int
    end: int


_SUBJECT = (
    r"국어|수학|영어|사회|과학|도덕|실과|체육|음악|미술|역사|한국사|정보|"
    r"바른생활|슬기로운생활|즐거운생활|안전한생활|통합교과|통합|"
    r"기술[·・]?가정|한문|진로와직업|학교자율시간|창의적체험활동|"
    r"통합과학|통합사회|과학탐구실험|물리학|화학|생명과학|지구과학|"
    # Locally defined curriculum titles, without treating notes such as
    # "느낀 점:" or "활동 내용:" as additional subjects.
    r"[가-힣A-Za-z·]{2,18}(?:교육|탐구|교과|프로젝트)"
)
_KNOWN_SUBJECT = re.compile(rf"(?:{_SUBJECT})(?:[ⅠⅡⅢIV1-3]+)?")
_SUBJECT_HEADER = re.compile(r"(?m)^[ \t]*([^:：.\n]{1,45}?)[ \t]*[:：][ \t]*")


def split_subjects(text: str, sub_key: str = "") -> list[SubjectSpan]:
    """Take a row subject first, then known line-initial subject labels only."""
    labels = []
    for m in _SUBJECT_HEADER.finditer(text):
        label = m[1].strip()
        tokens = re.split(r"[,/·ㆍ・･，]", re.sub(r"\s+", "", label))
        if _KNOWN_SUBJECT.fullmatch(subject_key(label)) or all(_KNOWN_SUBJECT.fullmatch(t) for t in tokens):
            labels.append((m.start(), m.end(), label))
    if sub_key and (not labels or labels[0][0] or
                    re.sub(r"\s+", "", labels[0][2]) != re.sub(r"\s+", "", sub_key)):
        return [SubjectSpan(sub_key.strip(), text, 0, len(text))]
    if not labels:
        return [SubjectSpan("", text, 0, len(text))]
    if labels[0][0]:
        labels.insert(0, (0, 0, ""))
    spans = []
    for i, (_, start, name) in enumerate(labels):
        end = labels[i + 1][0] if i + 1 < len(labels) else len(text)
        end = start + len(text[start:end].rstrip())
        spans.append(SubjectSpan(name, text[start:end], start, end))
    return spans


def domain(rec: CellRecord) -> str:
    """Map recognized narrative columns, excluding attendance, notes and metadata."""
    role = re.sub(r"\s+", "", rec.column_role)
    sub = re.sub(r"\s+", "", rec.sub_key)
    if (any(k in role for k in ("출결", "결석", "봉사활동", "비고", "동아리명", "부서명", "클럽명"))
            or "봉사" in sub or role in ("헤더", "메타", "번호", "성명", "과목", "영역", "구분")):
        return ""
    if any(k in role for k in ("행특", "행동특성", "종합의견")):
        return "beh"
    if any(k in role or k in sub for k in ("동아리", "창의적체험", "창체", "자율활동", "자율·자치", "진로활동")):
        return "cc"
    if any(k in role for k in ("세부능력", "교과학습", "성취수준", "세특")):
        return "subj"
    if role == "특기사항" and _KNOWN_SUBJECT.fullmatch(sub):
        return "subj"
    return ""


def subject_key(name: str) -> str:
    return re.sub(r"\s+", "", name)


def comparable_class(rec: CellRecord) -> tuple[str, str] | None:
    if rec.field_state == "uncertain" or rec.student_key.startswith("unknown/"):
        return None
    if rec.grade and rec.class_no and rec.student_key:
        return rec.grade, rec.class_no
    # Backward-compatible calls with manually constructed CellRecords.
    if not rec.student_key and rec.student_name:
        return rec.grade, rec.class_no
    return None


def _normal(s: str, compact: bool = False) -> str:
    return ("" if compact else " ").join(unicodedata.normalize("NFC", s).split())


def _sentence_key(s: str, extended: bool) -> str:
    if not extended:
        return _normal(s)
    # Keep decimal separators and internal date punctuation significant.
    return _normal(s, True).rstrip(".")


def _group_id(rule: str, key: tuple) -> str:
    digest = hashlib.sha256(repr(key).encode("utf-8")).hexdigest()[:12]
    return f"{rule}-{digest}"


@dataclass(slots=True)
class _Entry:
    view: RecordView
    start: int
    end: int
    subject: str = ""

    @property
    def student(self) -> str:
        return self.view.rec.student_key or self.view.rec.student_name


def _check_repetition(view: RecordView, subjects: list[SubjectSpan], seen: dict[str, str],
                      extended: bool) -> list[LocalRuleIssue]:
    issues = []
    for subject in subjects:
        if not subject.name or len(subject.body.replace(" ", "")) < 10:
            continue
        key = _normal(subject.body, extended)
        seq = [(a, b, _sentence_key(subject.body[a:b], extended)) for a, b in sentence_ranges(subject.body)]
        for count in (4, 3, 2):
            size, rem = divmod(len(seq), count)
            if size and not rem and all(q[2] == seq[i % size][2] for i, q in enumerate(seq)):
                issues.append(view.finding(
                    "dup-self-subj", f"'{subject.name}' 과목의 {size}개 문장이 {count}회 반복됩니다.",
                    subject.start + seq[size][0], subject.end, subject=subject.name,
                ))
                break
        if key in seen and seen[key] != subject.name:
            issues.append(view.finding(
                "dup-self-subj", f"'{seen[key]}'와 '{subject.name}' 과목의 본문이 같습니다.",
                subject.start, subject.end, subject=subject.name,
            ))
        seen[key] = subject.name
    return issues


def _sentences(view: RecordView, extended: bool):
    """Split subject bodies separately, keeping absolute source offsets."""
    if extended and view.subjects:
        for subject in view.subjects:
            for a, b in sentence_ranges(subject.body):
                yield subject.start + a, subject.start + b, subject.name
    else:
        for a, b in sentence_ranges(view.text):
            name = next((s.name for s in view.subjects if a < s.end and b > s.start), "")
            yield a, b, name


_ADVERB_VARIANTS = re.compile(r"(?<!\w)(정확|자세|꼼꼼)(하게|히)(?!\w)")


def _near_duplicates(views: list[RecordView]):
    """Index one adverb at a time. Never chain matches through a second difference."""
    candidates = defaultdict(list)
    for view in views:
        rec = view.rec
        cls = comparable_class(rec)
        area = domain(rec)
        if (not area or not cls or not all(cls) or not rec.student_key
                or rec.field_state != "present" or not _ADVERB_VARIANTS.search(view.text)):
            continue
        for start, end, name in _sentences(view, extended=True):
            if area == "subj" and not name:
                continue
            sentence = _normal(view.text[start:end])
            if len(sentence.replace(" ", "").rstrip(".!?")) < 40:
                continue
            # Keep numbers, punctuation, polarity, topic and all other wording.
            # Skip pathological runs of repeated adverbs and oversized paragraphs.
            if len(sentence) > 1500:
                continue
            matches = list(_ADVERB_VARIANTS.finditer(sentence))
            if len(matches) > 4:
                continue
            for m in matches:
                # Detect the adverb *before* ignoring whitespace so variants
                # embedded in another word never become standalone hits.
                key = (cls, area, subject_key(rec.column_role), subject_key(name or rec.sub_key),
                       sentence[:m.start()].replace(" ", ""), m[1], sentence[m.end():].replace(" ", ""))
                candidates[key].append((m[2], _Entry(view, start, end, name)))
    for key, items in candidates.items():
        students = {entry.student for _, entry in items}
        if len(students) < 2:
            continue
        variants = defaultdict(set)
        for ending, entry in items:
            variants[ending].add(entry.student)
        if len(variants) < 2:
            continue
        group = _group_id("dup-near", key)
        for ending, entry in items:
            if variants["히" if ending == "하게" else "하게"] == {entry.student}:
                continue
            yield entry.view.finding(
                "dup-near", f"같은 반 {len(students)}명의 문장이 공백 외에 부사 한 곳만 다릅니다. 개별 기록을 대조하세요.",
                entry.start, entry.end, group_id=group, subject=entry.subject,
                report_reason="표현이 비슷한 문장을 비교하는 참고 항목입니다.",
            )


def _missing_subjects(
    students: set[str],
    subject_views: dict[str, RecordView],
    known: dict[str, set[str]],
    named: dict[str, set[str]],
) -> list[LocalRuleIssue]:
    readable = len(subject_views)
    if readable < 3 or readable * 10 < len(students) * 9:
        return []
    counts = Counter(name for student in subject_views for name in known[student])
    issues = []
    for student, view in subject_views.items():
        for name, count in sorted(counts.items()):
            if count * 5 < readable * 3 or name in named[student]:
                continue
            issues.append(view.finding(
                "miss-subject",
                f"같은 반 판독 가능 {readable}명 중 {count}명에게 '{name}' 기록이 있습니다. "
                f"이 학생의 과목 누락 여부를 확인하세요. 비교에서 제외한 인원은 {len(students) - readable}명입니다.",
                subject=name, label=name, report_reason="학급별 과목 구성에 따른 참고 정보입니다.",
            ))
    return issues


def class_checks(
    views: list[RecordView],
    records: list[CellRecord],
    *,
    check_duplicates: bool,
    check_missing: bool,
    extended: bool,
    year_end: bool,
    infer_class_subjects: bool,
    disabled: frozenset[str] = frozenset(),
    check_near_duplicates: bool = False,
) -> list[LocalRuleIssue]:
    issues = []
    students = defaultdict(set)
    for rec in records:
        if rec.grade and rec.class_no and rec.student_key and not rec.student_key.startswith("unknown/"):
            students[rec.grade, rec.class_no].add(rec.student_key)
    subject_views = defaultdict(dict)
    known = defaultdict(set)
    named = defaultdict(set)
    empty_subjects = {}
    unparsed = set()
    subject_bodies = defaultdict(dict)
    buckets = defaultdict(list)
    self_sentences = defaultdict(set)
    area_rows = defaultdict(list)
    extended_peers = extended and "dup-peer-extra" not in disabled
    for view in views:
        rec, text = view.rec, view.text
        kind = domain(rec)
        student = rec.student_key or rec.student_name
        cls = comparable_class(rec)
        if rec.field_state == "uncertain":
            if kind == "subj":
                unparsed.add(student)
            continue
        if check_missing and rec.field_state == "empty" and kind and rec.student_key:
            if kind == "subj" and rec.sub_key:
                key = subject_key(rec.sub_key)
                named[student].add(key)
                empty_subjects[student, key] = (view, rec.sub_key)
                continue
            issues.append(view.finding(
                "miss-field", f"'{rec.column_role}'에 입력된 내용이 없습니다. 작성 상태를 확인하세요.",
                label="빈칸", subject=rec.sub_key, report_reason="빈칸은 보고서에서만 확인할 수 있습니다.",
                severity=RuleSeverity.MEDIUM if year_end else RuleSeverity.LOW,
            ))
        if not text or not kind:
            continue
        subjects = view.subjects
        if check_missing and kind == "subj":
            for sub in subjects:
                if not sub.name:
                    continue
                key = subject_key(sub.name)
                named[student].add(key)
                if student and cls and rec.student_key:
                    subject_views[cls][student] = view
                if sub.body.strip():
                    known[student].add(key)
                else:
                    empty_subjects[student, key] = (view, sub.name)
        if not check_duplicates:
            continue
        if kind == "subj" and "dup-self-subj" not in disabled:
            issues.extend(_check_repetition(view, subjects, subject_bodies[student] if student else {}, extended))
        role = kind if extended else re.sub(r"\s+", "", rec.column_role)
        can_compare = bool(student and cls is not None)
        seen = self_sentences[cls, student, kind] if extended and can_compare else set()
        for a, b, name in _sentences(view, extended):
            sentence = text[a:b]
            key = _sentence_key(sentence, extended)
            own_key = ("" if extended else name, key)
            if "dup-self" not in disabled and len(key) >= (10 if extended else 20):
                if own_key in seen:
                    issues.append(view.finding(
                        "dup-self", "같은 학생의 기록 안에서 문장이 반복됐습니다.", a, b, subject=name,
                        severity=RuleSeverity.MEDIUM if extended else RuleSeverity.HIGH,
                    ))
                seen.add(own_key)
            if not can_compare:
                continue
            if extended_peers and len(key) >= 10:
                buckets["dup-peer-extra", (cls, role, key)].append(_Entry(view, a, b, name))
            elif not extended and len(key) >= 40:
                buckets["dup-peer-sent", (cls, role, key)].append(_Entry(view, a, b, name))
        if can_compare and extended and not extended_peers and "dup-peer-sent" not in disabled:
            # Turning off just the optional peer check must preserve the
            # ordinary 40-character buckets, including their original labels.
            original_role = re.sub(r"\s+", "", rec.column_role)
            for a, b, name in _sentences(view, False):
                exact = _normal(text[a:b])
                if len(exact) >= 40:
                    buckets["dup-peer-sent", (cls, original_role, exact)].append(_Entry(view, a, b, name))
        if not student or cls is None:
            continue
        if extended and rec.sub_key:
            area_rows[cls, role, student].append(_Entry(view, 0, len(text), rec.sub_key))
        elif not rec.sub_key and len(_normal(text, True)) >= 30:
            key = (cls, role, subject_key(rec.sub_key), _normal(text, extended))
            buckets["dup-peer-field", key].append(_Entry(view, 0, len(text), rec.sub_key))
        for sub in subjects:
            if sub.name and len(_normal(sub.body, True)) >= 10:
                key = (cls, subject_key(sub.name), _normal(sub.body, extended))
                buckets["dup-peer-subj", key].append(_Entry(view, sub.start, sub.end, sub.name))
    # A set of row subjects represents the entire area only when compared
    # together. Keep one source location per row rather than constructing
    # a virtual range that could cross students.
    for (cls, role, student), entries in area_rows.items():
        if student in unparsed or len(entries) < 2:
            continue
        rows = tuple(sorted((subject_key(e.subject), _normal(e.view.text, True)) for e in entries))
        if sum(len(s) for _, s in rows) >= 30:
            buckets["dup-peer-field", (cls, role, rows)].extend(entries)
    for (student, key), (view, label) in empty_subjects.items():
        if key in known[student]:
            continue
        issues.append(view.finding(
            "miss-subject", f"'{label}' 교과명만 있고 본문이 비어 있습니다.",
            subject=label, label=label, report_reason="교과 본문이 비어 있습니다.",
            severity=RuleSeverity.MEDIUM if year_end else RuleSeverity.LOW,
        ))
    if check_missing and infer_class_subjects:
        for cls, readable in subject_views.items():
            valid = {s: view for s, view in readable.items() if s not in unparsed}
            issues.extend(_missing_subjects(students[cls], valid, known, named))

    for (rule, key), entries in buckets.items():
        distinct = {entry.student for entry in entries}
        count = len(distinct)
        if count < 2 or (rule == "dup-peer-sent" and count > 3):
            continue
        # Keep the standard category for exact long matches. A match made
        # possible only by normalization stays in the optional category.
        if rule == "dup-peer-extra" and count <= 3 and "dup-peer-sent" not in disabled:
            forms = {_normal(e.view.text[e.start:e.end]) for e in entries}
            if len(forms) == 1 and len(next(iter(forms))) >= 40:
                rule = "dup-peer-sent"
        if rule in disabled:
            continue
        group = _group_id(rule, key)
        label = {
            "dup-peer-sent": "40자 이상 문장", "dup-peer-extra": "문장",
            "dup-peer-subj": "과목 본문 전체", "dup-peer-field": "영역 본문 전체",
        }[rule]
        if extended:
            label += " (공백 차이 제외)" if rule != "dup-peer-extra" else " (공백·끝 마침표 차이 제외)"
        for entry in entries:
            issues.append(entry.view.finding(
                rule, f"같은 반 {count}명의 기록에서 {label} 일치가 확인됩니다. 학생별 기록을 대조하세요.",
                entry.start, entry.end, group_id=group, subject=entry.subject,
            ))
    if check_duplicates and check_near_duplicates and "dup-near" not in disabled:
        issues.extend(_near_duplicates(views))
    return issues
