"""Rule metadata and positional input shared by cell, class and officer checks."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from saenggibu_checker.models import CellRecord, LocalRuleIssue, RuleSeverity, StitchedParagraph
from saenggibu_checker.table_stitcher import stitch_table_records

if TYPE_CHECKING:
    from saenggibu_checker.class_checks import SubjectSpan


@dataclass(frozen=True, slots=True)
class RuleSpec:
    title: str
    basis: str
    severity: RuleSeverity = RuleSeverity.MEDIUM


HIGH = RuleSeverity.HIGH
LOW = RuleSeverity.LOW
_FORMAT = "서술 형식 점검"
_COMPARE = "같은 반 기록 비교 · 참고 기준"
RULES = {
    "cc-officer": RuleSpec("임원기록 표기", "임원 소속·임기·형식 대조"),
    "cc-club": RuleSpec("동아리 기재", "2026 초등 기재요령 81–82쪽"),
    "dup-name": RuleSpec("타 학생 이름 혼입", "학급 명단 대조", HIGH),
    "own-name": RuleSpec("본인 이름 확인", "학급 명단 대조", LOW),
    "name-ambiguous": RuleSpec("동명이인 확인", "같은 반 학생 번호 대조", LOW),
    "ban-univ": RuleSpec("기재 금지어", "특정 대학명과 진학 관련 문맥 확인"),
    "ban-org": RuleSpec("기재 금지어", "기관명·특정 장소명 확인"),
    "ban-award": RuleSpec("기재 금지어", "대회·수상 실적 표현 확인"),
    "ban-cert": RuleSpec("기재 금지어", "기타 시험·자격 및 외부 실적 표현 확인"),
    "ban-cert-test": RuleSpec("기재 금지어", "인증시험·인증서 관련 실적 확인"),
    "ban-license": RuleSpec("기재 금지어", "자격증 취득·승품·승단 등 관련 표현 확인"),
    "ban-lang": RuleSpec("기재 금지어", "어학·한자시험 응시 및 취득 관련 표현 확인"),
    "ban-abroad-w": RuleSpec("기재 내용 확인", "해외 활동 실적과 일반 학습 문맥 구별", LOW),
    "ban-ai": RuleSpec("붙여넣기 흔적 확인", "서식 기호·대화형 문구 확인", LOW),
    "ban-brand": RuleSpec("기재 금지어", "상호·서비스명·주소 확인"),
    "ban-lecturer": RuleSpec("기재 금지어", "강사명·특정 인물명 확인"),
    "ban-parent": RuleSpec("기재 금지어", "친족과 직업·직위의 관계 확인"),
    "ban-user": RuleSpec("기재 금지어", "학교 추가 금칙어"),
    "ban-contest": RuleSpec("기재 내용 확인", "대회와 경연 참가 여부"),
    "ban-paper": RuleSpec("기재 내용 확인", "논문 게재 또는 학회 발표 여부"),
    "ban-book": RuleSpec("기재 내용 확인", "출간 실적과 수업 활동의 구별"),
    "ban-ip": RuleSpec("기재 내용 확인", "지식재산권 출원·등록 여부"),
    "ban-abroad": RuleSpec("기재 내용 확인", "국외 활동·교환 학생·어학연수 실적"),
    "ban-scholar": RuleSpec("기재 내용 확인", "장학금·장학생 선발 여부"),
    "ban-donate": RuleSpec("기재 내용 확인", "단순 기부와 교육활동의 구별"),
    "ban-mooc": RuleSpec("기재 내용 확인", "온라인 공개강좌 표기 확인"),
    "ban-after-subj": RuleSpec("기재 내용 확인", "교과 영역 내 방과후학교 실적", HIGH),
    "ban-after-etc": RuleSpec("기재 내용 확인", "교과 외 영역 내 방과후학교 실적"),
    "ban-gifted": RuleSpec("기재 내용 확인", "영재·발명교육 이수 내용의 위치와 기관명 확인"),
    "fm-ending": RuleSpec("명사형 어미", _FORMAT, HIGH),
    "fm-period": RuleSpec("명사형 어미", "문단 끝 문장부호 확인", HIGH),
    "fm-eng": RuleSpec("영문 표기", _FORMAT),
    "fm-hanja": RuleSpec("한자 표기", _FORMAT),
    "fm-symbol": RuleSpec("특수문자 지양", _FORMAT),
    "fm-pair": RuleSpec("괄호·따옴표 짝", "괄호·따옴표 열림 순서 확인", HIGH),
    "fm-date": RuleSpec("날짜 형식", "날짜 표기 확인"),
    "behavior": RuleSpec("누가기록 확인", "학교 자체 누가기록 기준 확인"),
    "len-bytes": RuleSpec("바이트 초과", "기존 학교급별 입력 분량 추정", HIGH),
    "len-custom": RuleSpec("학교 분량 기준", "학교 자체 글자 수 기준"),
    "dup-word": RuleSpec("중복 표현", "연속 단어 대조", HIGH),
    "dup-self": RuleSpec("중복 표현", "같은 학생의 문장 반복", HIGH),
    "dup-self-subj": RuleSpec("과목 내용 반복", "같은 학생의 과목별 본문 비교"),
    "dup-peer-sent": RuleSpec("중복 표현", "같은 반 2~3명의 40자 이상 문장 공유 · 참고 기준", LOW),
    "dup-peer-extra": RuleSpec("공통 문장 추가 확인", "10자 이상 문장 공유 · 참고 기준", LOW),
    "dup-near": RuleSpec("유사 문장 대조", "같은 반·같은 영역에서 공백 외에 부사 한 곳만 다른 40자 이상 문장", LOW),
    "dup-peer-subj": RuleSpec("과목 전체 동일", _COMPARE),
    "dup-peer-field": RuleSpec("영역 전체 동일", _COMPARE),
    "miss-field": RuleSpec("빈 영역", "실제로 출력된 빈 셀 확인", LOW),
    "miss-subject": RuleSpec("교과 누락 확인", "교과명·본문 대조", LOW),
    "perspective": RuleSpec("시점·날짜 확인", "학생 본인의 진술처럼 읽히는 서술의 문맥 확인"),
    "calendar": RuleSpec("시점·날짜 확인", "달력 날짜 검증", HIGH),
}


@dataclass(slots=True)
class RecordView:
    """All offsets index the same text. Synthetic line joins have no XML extent."""

    rec: CellRecord
    text: str
    paragraphs: list[tuple[int, StitchedParagraph]]
    subjects: list[SubjectSpan] = field(default_factory=list)

    def targets(self, start: int, end: int) -> list[dict]:
        if not 0 <= start < end <= len(self.text):
            return []
        targets = []
        for base, para in self.paragraphs:
            if base >= end:
                break
            if base + len(para.virtual_text) <= start:
                continue
            for seg in para.segments:
                left = max(start - base, seg.virtual_start)
                right = min(end - base, seg.virtual_end)
                if left >= right:
                    continue
                a, b = seg.source_range(left, right)
                if (seg.para_uid < 0 or not seg.section_name
                        or not 0 <= a < b <= len(seg.orig_para_text)):
                    return []
                targets.append(dict(
                    section_name=seg.section_name, para_uid=seg.para_uid,
                    orig_para_text=seg.orig_para_text, orig_dup_rank=seg.orig_dup_rank,
                    char_start=a, char_end=b, fragment_text=seg.orig_para_text[a:b],
                ))
        return targets

    def finding(
        self,
        rule_id: str,
        message: str,
        start: int = -1,
        end: int = -1,
        *,
        context: str = "",
        label: str = "",
        severity: RuleSeverity | None = None,
        selected: bool | None = None,
        group_id: str = "",
        subject: str = "",
        report_reason: str = "",
    ) -> LocalRuleIssue:
        rec = self.rec
        spec = RULES[rule_id]
        severity = severity or spec.severity
        targets = self.targets(start, end)
        if not subject and start >= 0:
            subject = next((s.name for s in self.subjects if s.start <= start < s.end), "")
        if rec.field_state == "uncertain":
            report_reason = "학생 또는 영역 판독이 불확실합니다."
        if not targets and not report_reason:
            report_reason = "원문 위치를 확인할 수 없습니다."
        item = LocalRuleIssue(
            rule_type=spec.title, rule_id=rule_id, basis=spec.basis,
            location=rec.location, student_name=rec.student_name,
            student_key=rec.student_key, field_key=rec.field_key,
            matched_text=label or (self.text[start:end] if start >= 0 else ""),
            context=context or (self.text[max(0, start - 16):end + 16] if start >= 0 else ""),
            recommendation=message, severity=severity,
            selected=not report_reason and (severity == HIGH if selected is None else selected),
            group_id=group_id, subject=subject,
            review_only=bool(report_reason), apply_reason=report_reason,
        )
        if targets:
            t = targets[0]
            item.section_name, item.para_uid = t["section_name"], t["para_uid"]
            item.orig_para_text, item.orig_dup_rank = t["orig_para_text"], t["orig_dup_rank"]
            item.char_start, item.char_end = t["char_start"], t["char_end"]
            if len(targets) > 1 or t["fragment_text"] != item.matched_text:
                item.segment_targets = targets
        return item


def record_views(
    records: list[CellRecord],
    staged: list[StitchedParagraph] | None,
    *,
    exclude_volunteer: bool = True,
    exclude_club_names: bool = True,
) -> list[RecordView]:
    """Mirror the spellchecker's prefixes, page joins, and normalization exactly."""
    if staged is None:
        staged = stitch_table_records(
            records, enabled=False, exclude_volunteer=exclude_volunteer,
            exclude_club_names=exclude_club_names,
        ).staged_paragraphs
    by_record: dict[int, list[StitchedParagraph]] = defaultdict(list)
    for sp in staged:
        by_record[id(sp.primary_record)].append(sp)
    result = []
    for rec in records:
        if rec.is_system_cell and rec.field_state == "present":
            continue
        offset = 0
        parts = []
        for sp in by_record.get(id(rec), []):
            parts.append((offset, sp))
            offset += len(sp.virtual_text) + 1
        result.append(RecordView(rec, "\n".join(p.virtual_text for _, p in parts), parts))
    return result
