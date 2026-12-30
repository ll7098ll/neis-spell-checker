"""Optional, read-only review cues. Store no matched passage on a private finding."""
from __future__ import annotations

import re
from datetime import date

from .class_checks import domain
from .models import CellRecord, CheckOptions, LocalRuleIssue, RuleSeverity


_HEALTH = re.compile(
    r"우울증|조울증|공황장애|불안장애|ADHD|주의력결핍|틱장애|뚜렛|자폐|정신건강의학|정신과진료|"
    r"심리치료|암수술|암치료|백혈병|뇌전증|당뇨|결핵|자해|자살|거식증|폭식증|생리통|임신", re.I,
)
_ACTION = re.compile(r"학교폭력예방및대책에관한법률|학교폭력(?:대책심의위원회|가해학생|조치(?:사항|결정|상황))")
_STAY = re.compile(r"집행정지")
_DATE = re.compile(r"\((\d{4})\.(\d{2})\.(\d{2})\.\)")
PRIVATE_IDS = {"att-disease", "sv-stay", "sv-date", "sv-place"}


def sensitive_text(*texts: str) -> bool:
    """Avoid echoing recognizable cues even through a second, unrelated issue."""
    for text in texts:
        if text:
            compact = "".join(text.split())
            if _ACTION.search(compact) or _STAY.search(compact) or _HEALTH.search(compact):
                return True
    return False


def _valid_date(text: str) -> bool:
    for found in _DATE.finditer(text):
        try:
            date(*map(int, found.groups()))
        except ValueError:
            continue
        return True
    return False


def private_findings(records: list[CellRecord], opts: CheckOptions) -> list[LocalRuleIssue]:
    if not opts.check_private_records or opts.school_level != "elementary" or opts.school_year != 2026:
        return []
    found = []
    seen = set()
    for rec in records:
        if not rec.student_key or rec.field_state != "present" or not rec.text:
            continue
        kind = domain(rec)
        note = "출결" in rec.column_role and "특기사항" in rec.column_role
        if not kind and not note and "봉사" not in rec.column_role:
            continue
        text = "".join(rec.text.split())

        def prompt(code: str, msg: str, basis: str) -> None:
            key = (rec.student_key, rec.field_key or rec.location, code)
            if key in seen or code in opts.disabled_rules:
                return
            seen.add(key)
            found.append(LocalRuleIssue(
                rule_id=code, rule_type="민감 기재 확인", severity=RuleSeverity.MEDIUM,
                student_key=rec.student_key, student_name=rec.student_name,
                field_key=rec.field_key, location=rec.location, matched_text="", context="",
                basis=basis, recommendation=msg, selected=False, review_only=True,
                apply_reason="검토 전용 · 원문은 문서에서 확인하세요.",
            ))

        if note and _HEALTH.search(text):
            prompt("att-disease", "출결 사유에 개인의 건강 정보가 필요한 범위만 담겼는지 확인하세요.",
                   "2026 초등 기재요령 58쪽 · 개인정보 검토")
        if _STAY.search(text):
            prompt("sv-stay", "집행정지 관련 표현이 있습니다. 담당자와 결정 내용·적용 시점을 대조하세요.",
                   "담당자 확인용 문구 검색")
        if not (note or kind):
            continue
        for m in _ACTION.finditer(text):
            area = text[m.start():m.end()+145]
            if rec.grade in {"1", "2", "3"}:
                prompt("sv-place", "학년 및 학적 변동을 확인하고 해당 내용의 입력 영역을 대조하세요.",
                       "2026 초등 기재요령 61~65쪽")
            elif rec.grade in {"4", "5", "6"}:
                if kind in {"cc", "subj"} or not _valid_date(area):
                    prompt("sv-date", "결정일 표기와 조치에 맞는 입력 영역을 함께 확인하세요.",
                           "2026 초등 기재요령 66~67쪽")
            else:
                prompt("sv-place", "학년 정보가 불명확합니다. 학년과 조치 기재 영역을 직접 확인하세요.",
                       "2026 초등 기재요령 61~67쪽")
    return found
