"""In-memory decisions for a repeat scan of unchanged source files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .models import LocalRuleIssue, ScanResult, SpellIssue
from .review_panel import ReviewIndex, markable


@dataclass(frozen=True)
class _Decision:
    reviewed: bool
    selected: bool | None
    replacement: str | None


def _anchor(issue: SpellIssue | LocalRuleIssue):
    """Use exact source coordinates, never a row number, name or transient ID."""
    if not issue.student_key or not issue.field_key:
        return None
    if isinstance(issue, SpellIssue):
        label = ("spell", issue.rule_id, issue.kind, issue.source_detector, issue.category, tuple(issue.suggestions))
        original = issue.original_word
    else:
        label = ("rule", issue.rule_id, issue.rule_type, issue.severity, issue.subject, issue.recommendation)
        original = issue.matched_text
    if issue.segment_targets:
        positions = tuple(
            (s.get("section_name"), s.get("para_uid"), s.get("char_start"), s.get("char_end"), s.get("fragment_text"))
            for s in issue.segment_targets
        )
    else:
        positions = ((issue.section_name, issue.para_uid, issue.char_start, issue.char_end, original),)
    for section, uid, start, end, text in positions:
        if not section or not text or not all(type(v) is int for v in (uid, start, end)):
            return None
        if uid < 0 or not 0 <= start < end or end - start != len(text):
            return None
    return issue.student_key, issue.field_key, label, original, positions


def _unique_anchors(scan: ScanResult):
    result = {}
    for issue in (*scan.spell_issues, *scan.local_rule_issues):
        anchor = _anchor(issue)
        if anchor is not None:
            result[anchor] = issue if anchor not in result else None
    return ((key, issue) for key, issue in result.items() if issue is not None)


class ReviewMemory:
    """Retain only matching decisions for files still in the queue, never the scans."""

    def __init__(self):
        self._saved: dict[Path, tuple[str, dict[tuple, _Decision]]] = {}

    @staticmethod
    def _can_edit(scan, item):
        if scan.read_only_reason or not markable(item):
            return False
        return isinstance(item, SpellIssue) or not scan.options_snapshot or scan.options_snapshot.apply_selected_rule_issues

    def remember(self, files: list[Path], scans: list[ScanResult], index: ReviewIndex):
        keep = set(files)
        self._saved = {path: state for path, state in self._saved.items() if path in keep}
        for scan in scans:
            if scan.source_path not in keep or not scan.source_sha256 or scan.cancelled:
                continue
            decisions = {}
            for key, item in _unique_anchors(scan):
                editable = self._can_edit(scan, item)
                reviewed = id(item) in index.reviewed
                replacement = item.selected_replacement if isinstance(item, SpellIssue) else None
                if not reviewed and (
                    not editable or index.initial_decisions.get(id(item)) == (item.selected, replacement)
                ):
                    # A scan's defaults must not override a new spacing policy.
                    continue
                decisions[key] = _Decision(
                    reviewed,
                    item.selected if editable else None,
                    replacement if editable else None,
                )
            self._saved[scan.source_path] = scan.source_sha256, decisions

    def restore(self, scans: list[ScanResult], index: ReviewIndex) -> int:
        count = 0
        for scan in scans:
            if scan.cancelled:
                continue
            saved = self._saved.pop(scan.source_path, None)
            if not saved or saved[0] != scan.source_sha256 or not saved[1]:
                continue
            for key, item in _unique_anchors(scan):
                decision = saved[1].get(key)
                if not decision:
                    continue
                if decision.reviewed:
                    index.set_reviewed(item, True)
                if decision.selected is not None and self._can_edit(scan, item):
                    item.selected = decision.selected
                    if isinstance(item, SpellIssue) and decision.replacement is not None:
                        item.selected_replacement = decision.replacement
                elif not decision.reviewed:
                    continue
                count += 1
        return count
