"""Optional 2026 elementary checks on table data, separate from spelling.

These checks never write to number cells or manufacture a text range for a
missing field. Only the report and review UI receive their findings.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
import re

from saenggibu_checker.class_checks import domain
from saenggibu_checker.models import CellRecord, CheckOptions, LocalRuleIssue, RuleSeverity

_ATT_KEYS = {"수업일수": "days", "결석일수": "abs", "결석": "abs", "지각": "late",
             "조퇴": "early", "결과": "skip"}
_EVENTS = ("abs", "late", "early", "skip")
_HOURS = re.compile(r"\(\s*(\d+(?:\.\d+)?)\s*시간\s*\)\s*$")
_DAY = re.compile(r"(?<!\d)(\d{4})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})(?!\d)[.일]?")
_PERFECT = re.compile(r"(?:^|[,\s·])개근(?=$|[,\s.·])")
_PERFECT_WORDING = re.compile(r"정근|[1-6]\s*년\s*개근|개근상")
_EVALUATION = re.compile(
    r"느낌|느꼈|깨달|깨닫|보람|뿌듯|성장함|배움|알게\s*됨|태도를|마음을\s*(?:가짐|기름)|기름\.?$|함양"
)


def _role(r: CellRecord) -> str:
    return re.sub(r"\s+", "", r.column_role)


def _att_key(r: CellRecord) -> str:
    role = _role(r)
    path = [re.sub(r"\s+", "", x) for x in r.header_path]
    if "특기사항" in role and ("출결" in role or any(s.startswith("출결") for s in path)):
        return "note"
    for item in [role, *reversed(path)]:
        if item in _ATT_KEYS:
            return _ATT_KEYS[item]
    return ""


def _finding(r: CellRecord, rule: str, message: str, basis: str,
             severity: RuleSeverity = RuleSeverity.MEDIUM) -> LocalRuleIssue:
    return LocalRuleIssue(
        rule_type="출결 확인" if rule.startswith("att-") else "봉사 실적 확인",
        rule_id=rule, student_key=r.student_key, student_name=r.student_name,
        field_key=r.field_key, location=r.location, basis=basis, matched_text="",
        context="", recommendation=message, selected=False, severity=severity,
        review_only=True, apply_reason="여러 항목을 대조하는 검토 전용 지적입니다.",
    )


def _number(cells: list[CellRecord], *, grouped: bool = False) -> int | None:
    # Missing, conflicting and unrecognized values are distinct from a valid zero.
    values = []
    seen = set()
    for r in cells:
        path = [re.sub(r"\s+", "", h) for h in r.header_path]
        if any("출석인정" in h or h == "인정" for h in path):
            continue
        if r.col_index in seen:
            return None
        seen.add(r.col_index)
        text = r.text.strip()
        if re.fullmatch(r"\d{1,3}", text):
            values.append(int(text))
        elif grouped and len(cells) == 1 and re.fullmatch(r"\d{1,3}(?:\s+\d{1,3}){2}", text):
            # Some exports put the three categories in a single multiline cell.
            values.extend(int(x) for x in text.split())
        else:
            return None
    return sum(values) if values else None


def _attendance(rows: dict[str, list[CellRecord]], year_end: bool, warnings: list[str], min_days: int):
    classes = defaultdict(list)
    result = []
    count_missing = 0
    guide = "2026 초등 기재요령 59쪽"
    checked_days = set()
    for key, records in rows.items():
        fields = defaultdict(list)
        for r in records:
            if tag := _att_key(r):
                fields[tag].append(r)
            elif domain(r) in ("beh", "cc") and _PERFECT_WORDING.search(r.text):
                result.append(_finding(r, "att-word", "해당 학년의 개근 표기인지 확인하세요.", guide))
        notes = fields["note"]
        counts = [_number(fields[tag], grouped=True) for tag in _EVENTS]
        days = _number(fields["days"])
        if days is not None and not key.startswith("unknown/"):
            classes[key.rsplit("/", 1)[0]].append((fields["days"][0], days))
        if year_end and len(fields["days"]) == 1:
            day_cell = fields["days"][0]
            if not day_cell.text.strip():
                result.append(_finding(day_cell, "att-days", "수업일수가 비어 있습니다. 마감 여부를 확인하세요.",
                                       "수업일수 입력 확인"))
            elif days is not None and min_days > 0 and days < min_days:
                checked_days.add(key)
                result.append(_finding(day_cell, "att-days",
                                       f"수업일수가 {days}일로 설정한 {min_days}일보다 적습니다. 전입·위탁 여부를 확인하세요.",
                                       "학교 설정 수업일수 기준", RuleSeverity.LOW))
        unique_note = len({r.col_index for r in notes}) == 1
        if not unique_note or any(v is None for v in counts):
            count_missing += 1
        if not unique_note:
            continue
        note = "\n".join(c.text for c in notes).strip()
        first = notes[0]
        if len(note) > 500:
            result.append(_finding(first, "att-len", f"출결 특기사항이 {len(note)}자입니다. 500자 기준을 확인하세요.",
                                   "2026 초등 기재요령 150쪽"))
        special = bool(_PERFECT_WORDING.search(note))
        if special:
            result.append(_finding(first, "att-word", "해당 학년의 개근 표기인지 확인하세요.", guide))
        perfect = bool(_PERFECT.search(note)) and not special
        if perfect and any(v is not None and v > 0 for v in counts):
            result.append(_finding(first, "att-perfect", "개근 표기와 출결 수치가 다릅니다. 출석인정 처리를 확인하세요.", guide))
        elif year_end and not special and not perfect and all(v == 0 for v in counts):
            result.append(_finding(first, "att-perfect-miss", "마감과 예외 대상 여부를 확인한 뒤 개근 입력을 확인하세요.",
                                   guide, RuleSeverity.LOW))
        if year_end and counts[0] and not note:
            result.append(_finding(first, "att-reason", "결석 유형과 학교 기준에 따른 사유 입력 여부를 확인하세요.",
                                   "2026 초등 기재요령 58쪽", RuleSeverity.LOW))
    for members in classes.values():
        common = Counter(v for _, v in members).most_common()
        if len(members) < 3 or common[0][1] <= len(members) / 2:
            continue
        for rec, days in members:
            if days != common[0][0] and rec.student_key not in checked_days:
                result.append(_finding(rec, "att-days", "학급 다수와 수업일수가 다릅니다. 전입·위탁 여부를 확인하세요.",
                                       "학급 내 수업일수 비교", RuleSeverity.LOW))
    if count_missing:
        warnings.append(f"출결 수치 또는 특기사항 열이 불완전한 {count_missing}명은 일부 출결 대조를 생략했습니다.")
    return result


def _volunteer_entries(records: list[CellRecord]):
    """Hold one line for a possible continuation. Hours are not required for a text check."""
    pending = None
    for r in records:
        if "봉사" not in _role(r) or not r.text.strip():
            continue
        if any(k in _role(r) for k in ("주관기관", "장소", "누계시간")):
            continue
        for i, line in enumerate(r.text.splitlines()):
            text = line.strip()
            if not text:
                continue
            anchor = r
            if pending is not None:
                prev, prefix = pending
                if i == 0 and r.is_page_continuation and r.col_index == prev.col_index and not _DAY.search(text):
                    text, anchor = prefix + text, prev
                else:
                    yield prev, prefix
                pending = None
            if _HOURS.search(text):
                yield anchor, text
            else:
                pending = anchor, text
    if pending is not None:
        yield pending


def _volunteer(rows: dict[str, list[CellRecord]], warnings: list[str]):
    result = []
    unclear = undated = found = 0
    for records in rows.values():
        totals: dict[date, Decimal] = defaultdict(Decimal)
        first = {}
        for r, text in _volunteer_entries(records):
            found += 1
            hm = _HOURS.search(text)
            body = text[:hm.start()].strip() if hm else text
            dates = list(_DAY.finditer(body))
            aggregate = len(dates) > 1 or re.search(r"[~∼]|(?:\.|일)\s*[-–]|합계|총계|누계|합산", body)
            day = None
            if len(dates) == 1 and not aggregate:
                try:
                    day = date(*map(int, dates[0].groups()))
                except ValueError:
                    pass
            if hm and day is not None:
                totals[day] += Decimal(hm[1])
                first.setdefault(day, r)
            elif hm:
                undated += 1
                if not aggregate and Decimal(hm[1]) > 8:
                    result.append(_finding(r, "vol-hours",
                                           f"한 건에 {hm[1]}시간으로 기재했습니다. 여러 날의 합산인지 확인하세요.",
                                           "2026 초등 기재요령 84쪽", RuleSeverity.LOW))
            else:
                unclear += 1
            if dates:
                body = body[dates[-1].end():].strip() if dates[0].start() == 0 else ""
            if not body or re.search(r"\t|\||(?:기관|장소)\s*[:：]", body):
                unclear += int(hm is not None)
                continue
            if len(body) > 50:
                result.append(_finding(r, "vol-len", f"실적별 활동내용이 {len(body)}자입니다. 50자 기준을 확인하세요.",
                                       "2026 초등 기재요령 150쪽"))
            if _EVALUATION.search(body):
                result.append(_finding(r, "vol-eval", "활동내용에 감상이나 평가 표현이 있는지 확인하세요.",
                                       "2026 초등 기재요령 83쪽", RuleSeverity.LOW))
        for day, total in totals.items():
            if total > 8:
                result.append(_finding(first[day], "vol-hours", f"{day:%Y.%m.%d.} 실적 합계 {total}시간입니다. "
                                       "같은 날의 수업시수와 인정 시간을 확인하세요.", "2026 초등 기재요령 84쪽"))
    if not found:
        warnings.append("봉사 실적을 확인할 수 있는 기록이 없습니다.")
    if undated or unclear:
        warnings.append(f"봉사 실적 중 일자 미확정 {undated}건은 일별 합산에서 제외했습니다. "
                        f"시간 또는 내용 경계 미확정 {unclear}건은 직접 확인해 주세요.")
    if found > 0:
        warnings.append("봉사 시간은 일자가 분명한 실적만 합산했습니다. 당일 수업시수는 별도 확인이 필요합니다.")
    return result


def check_structured_records(records: list[CellRecord], options: CheckOptions, warnings: list[str]) -> list[LocalRuleIssue]:
    """Read structured columns without adding them to the spellchecker's input."""
    if options.school_level != "elementary" or options.school_year != 2026:
        return []
    rows = defaultdict(list)
    for r in records:
        if r.student_key and r.field_state != "uncertain":
            rows[r.student_key].append(r)
    result = []
    if options.check_attendance:
        result.extend(_attendance(rows, options.year_end, warnings, options.min_school_days))
    if options.check_volunteer_records:
        result.extend(_volunteer(rows, warnings))
    return [item for item in result if item.rule_id not in options.disabled_rules]
