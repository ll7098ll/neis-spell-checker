"""Plan paragraph-preserving F8 scans and validate their shared boundaries."""
from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass

from .models import CellRecord, IssueAction, SpellIssue


@dataclass(frozen=True, slots=True)
class Slice:
    """Own [start, stop) and scan [first, end), in global paragraph indices."""

    start: int
    stop: int
    first: int
    end: int


class BoundaryMismatch(ValueError):
    """The caller must retry without relying on the split results."""


def partition(entries: list[tuple[CellRecord, str]], lanes: int) -> list[Slice]:
    """Balance input lengths, preferring nearby sentence ends at similar cost."""
    if lanes < 1:
        raise ValueError("검사 구간 수는 1 이상이어야 합니다.")
    count = len(entries)
    prefix = [0]
    for _, text in entries:
        prefix.append(prefix[-1] + len(text) + 2)  # CRLF between staged paragraphs

    result = []
    start = 0
    for remaining in range(min(count, lanes), 0, -1):
        first = max(0, start - 1)
        stop = count
        if remaining > 1:
            # Keep at least one whole paragraph for each subsequent worker.
            last = count - remaining + 1
            target = (prefix[count] - prefix[start]) / remaining
            center = bisect_left(prefix, prefix[start] + target, start + 1, last)

            def score(cut: int) -> tuple[float, float]:
                # A long paragraph beside the cut must be read twice. Include
                # both overlapping paragraphs in the estimate for this cut.
                left = prefix[cut + 1] - prefix[first]
                right = (prefix[count] - prefix[cut - 1]) / (remaining - 1)
                # Break near-ties in favour of less duplicate F8 work.
                repeated = prefix[cut + 1] - prefix[cut - 1]
                tail = entries[cut - 1][1].rstrip().rstrip("’”'\"」』》)]")
                penalty = 0 if tail.endswith((".", "!", "?", "。", "！", "？", "…")) else target * 0.03
                return max(left, right) + penalty + repeated * 0.1, abs(prefix[cut] - prefix[start] - target)

            # A bounded neighbourhood keeps the plan cheap even for many lanes.
            candidates = range(max(start + 1, center - 8), min(last, center + 8) + 1)
            stop = min(candidates, key=score)
        result.append(Slice(start, stop, first, min(count, stop + 1)))
        start = stop
    return result


def _position(item: SpellIssue) -> tuple[int, int]:
    if item.virtual_char_start >= 0 and item.virtual_char_end > item.virtual_char_start:
        return item.virtual_char_start, item.virtual_char_end
    return item.char_start, item.char_end


def _finding(item: SpellIssue) -> tuple:
    """Ignore UI text, worker-local indices and editable review state."""
    targets = tuple(
        (s.get("section_name"), s.get("para_uid"), s.get("char_start"), s.get("char_end"))
        for s in item.segment_targets
    ) or ((item.section_name, item.para_uid, item.char_start, item.char_end),)
    replacement = item.selected_replacement or next((s for s in item.suggestions if s), "")
    return (
        _position(item), targets, item.student_key, item.field_key, item.original_word,
        item.kind, item.action == IssueAction.WHITELIST_SKIPPED,
        replacement, frozenset(s for s in item.suggestions if s and s != replacement),
    )


def merge(slices: list[Slice], batches: list[list[SpellIssue]]) -> list[SpellIssue]:
    """Keep each owning worker's objects only if all shared findings agree."""
    if len(slices) != len(batches):
        raise BoundaryMismatch("검사 구간 수와 결과 수가 다릅니다.")
    count = slices[-1].stop if slices else 0
    expected = 0
    previous = {}
    result = []
    for part, issues in zip(slices, batches):
        if (part.start != expected or part.start >= part.stop or part.stop > count
                or part.first != max(0, part.start - 1) or part.end != min(count, part.stop + 1)):
            raise BoundaryMismatch("검사 구간이 올바르게 연결되지 않았습니다.")
        # Compare both paragraphs at each cut, including the case where
        # one side reported no findings. A one-paragraph lane shares both cuts.
        shared = {i: set() for i in (part.first, part.start, part.stop - 1, part.end - 1)}
        for item in issues:
            i = item.staged_para_idx
            if type(i) is not int or not part.first <= i < part.end:
                raise BoundaryMismatch("검사 결과가 입력 문단 범위를 벗어났습니다.")
            if i in shared:
                shared[i].add(_finding(item))
            if part.start <= i < part.stop:
                result.append(item)
        if part.start and any(previous[i] != shared[i] for i in (part.start - 1, part.start)):
            raise BoundaryMismatch("경계 문단의 맞춤법 검사 결과가 일치하지 않습니다.")
        previous = shared
        expected = part.stop

    def order(item: SpellIssue) -> tuple[int, bool, int]:
        start, _ = _position(item)
        return item.staged_para_idx, start < 0, start

    return sorted(result, key=order)


_WORD = re.compile(r"[가-힣A-Za-z0-9]+")


def _spacing_forms(text):
    """Keys for earlier spaced and joined spellings, including differing particles."""
    spaced, joined = set(), set()
    previous = None
    for match in _WORD.finditer(text):
        word = match.group().casefold()
        if previous and text[previous.end():match.start()].isspace():
            left = previous.group().casefold()
            for width in (max(1, 3 - len(left)), 2, len(word)):
                spaced.add((left, word[:width]))
        for split in range(1, min(len(word), 32)):
            for width in (max(1, 3 - split), 2, len(word)):
                joined.add((word[:split], word[split:split + width]))
        previous = match
    return spaced, joined


def spacing_context(entries, slices):
    """Replay original paragraphs that establish a spelling used in a later slice.

    The F8 checker can suggest spacing based on earlier occurrences anywhere
    in the document. A boundary paragraph alone cannot supply that context.
    Only replay the first source paragraph per form, in original order. Never
    construct phrases or include these warm-up hits in a user's results.
    """
    if len(slices) < 2:
        return {}
    sources, units = _compact_sources(entries)
    result = {}
    for part in slices:
        context = {units[origin][0] for row in sources[part.first:part.end]
                   for opposite, origin in row if opposite < part.first}
        result[part.first] = [entries[i][1] for i in sorted(context)]
    return result


def _word_loads(words, sources, *, context_words, parents):
    """Costs for owning [start, stop), including both neighbours and each replay once."""
    count = len(words)
    loads = []
    for start in range(count):
        first = max(0, start - 1)
        replayed = set()
        paragraphs = set()
        row = [0] * (count + 1)
        body = replay = full = 0
        for i in range(first, count):
            body += words[i]
            for opposite, origin in sources[i]:
                if opposite < first and origin not in replayed:
                    replayed.add(origin)
                    replay += context_words[origin]
                    if parents[origin] not in paragraphs:
                        paragraphs.add(parents[origin])
                        full += words[parents[origin]]
            # At stop == i, paragraph i is the right-hand overlap.
            # Too many sentence rows require the full-paragraph fallback.
            row[i] = body + (full if len(replayed) > first else replay)
        row[count] = row[count - 1]  # no right-hand overlap at the end of the document
        loads.append(row)
    return loads


def _balance_weights(entries, lanes, startup_words):
    """Bound the quadratic table to typical class sizes and space-delimited prose."""
    if startup_words < 0:
        raise ValueError("검사 시작 지연에 해당하는 어절 수는 0 이상이어야 합니다.")
    count = len(entries)
    if lanes < 2 or lanes > 8 or count < max(24, lanes * 4) or count > 512:
        return None
    lengths = [len(text) for _, text in entries]
    words = [len(text.split()) for _, text in entries]
    if (min(lengths) == max(lengths) or max(words) <= 1
            or sum(lengths) > min(250_000, 32 * sum(words))):
        return None
    return words


def _optimal_plan(loads, lanes, startup_words):
    count = len(loads)
    # For each prefix retain the smallest possible peak. A later worker's
    # cost depends only on its own range, not on how the prefix was divided.
    peaks = {0: 0}
    for lane in range(lanes):
        following = {}
        last = count - (lanes - lane - 1)
        delay = lane * startup_words
        for start, peak in peaks.items():
            row = loads[start]
            for stop in range(start + 1 if lane < lanes - 1 else count, last + 1):
                cost = max(peak, row[stop] + delay)
                if stop not in following or cost < following[stop]:
                    following[stop] = cost
        peaks = following

    # Among all plans meeting this peak, minimize the total duplicated work.
    limit = peaks[count]
    paths = {0: (0, ())}
    for lane in range(lanes):
        following = {}
        last = count - (lanes - lane - 1)
        delay = lane * startup_words
        for start, (total, cuts) in paths.items():
            row = loads[start]
            for stop in range(start + 1 if lane < lanes - 1 else count, last + 1):
                if row[stop] + delay > limit:
                    break  # extending a fixed start can only add words
                cost = total + row[stop]
                if stop not in following or cost < following[stop][0]:
                    following[stop] = cost, (*cuts, stop)
        paths = following
    cuts = (0, *paths[count][1])
    return [Slice(a, b, max(0, a - 1), min(count, b + 1)) for a, b in zip(cuts, cuts[1:])]


_AMBIGUOUS_BOUNDARY = re.compile(
    r"""["'‘’“”「」『』《》〈〉【】()\[\]{}<>（）…\r\n]|(?<![가-힣])[.!?]|[.!?](?![ \t]|$)"""
)


def _replay_units(text):
    """Keep uncertain punctuation, quoted speech, dates and fragments intact."""
    if _AMBIGUOUS_BOUNDARY.search(text) or not text.rstrip().endswith((".", "!", "?")):
        return [text]
    return re.split(r"(?<=[.!?])[ \t]+(?=\S)", text)


def _compact_sources(entries):
    # Track occurrences by sentence, but test eligibility by paragraph.
    # For A -> B -> A, even within a single source paragraph, replay A.
    # Replaying just the opposite B can introduce a false spacing suggestion.
    first_spaced, first_joined = {}, {}
    units = []
    sources = []
    for i, (_, text) in enumerate(entries):
        earlier = set()
        for sentence in _replay_units(text):
            unit = len(units)
            units.append((i, sentence))
            spaced, joined = _spacing_forms(sentence)
            for forms, own, other in ((spaced, first_spaced, first_joined), (joined, first_joined, first_spaced)):
                for key in forms:
                    origin = own.setdefault(key, unit)
                    opposite = other.get(key)
                    if opposite is not None and units[opposite][0] < i:
                        earlier.add((units[opposite][0], min(origin, opposite)))
        sources.append(earlier)
    return sources, units


def compact_plan(
    entries: list[tuple[CellRecord, str]], lanes: int, *, startup_words: int = 0,
) -> tuple[list[Slice], dict[int, list[str]]]:
    """Keep every input paragraph and shorten only the duplicate context prefix."""
    words = _balance_weights(entries, lanes, startup_words)
    if lanes < 2 or len(entries) < 2:
        return partition(entries, lanes), {}
    sources, units = _compact_sources(entries)
    if words is None:
        slices = partition(entries, lanes)
    else:
        replay = [len(text.split()) for _, text in units]
        loads = _word_loads(words, sources, context_words=replay, parents=[p for p, _ in units])
        slices = _optimal_plan(loads, lanes, startup_words)

    contexts = {}
    for part in slices:
        needed = {origin for row in sources[part.first:part.end]
                  for opposite, origin in row if opposite < part.first}
        if len(needed) > part.first:
            # The worker subtracts the prefix length from the global offset.
            # Keep it nonnegative even for several hits in one early paragraph.
            paragraphs = sorted({units[i][0] for i in needed})
            contexts[part.first] = [entries[i][1] for i in paragraphs]
        else:
            contexts[part.first] = [units[i][1] for i in sorted(needed)]
    return slices, contexts
