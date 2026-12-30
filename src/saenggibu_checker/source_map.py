"""Convert a normalized paragraph back to original HWPX text boundaries."""
from __future__ import annotations

from unicodedata import normalize

from saenggibu_checker.whitelist import compose_compat_jamo_to_hangul


def paragraph_view(raw: str, normalized: str) -> tuple[str, int, tuple[int, ...]]:
    """Return inspection text, leading offset, optional raw boundaries.

    Most paragraphs only require a leading offset. For decomposed syllables
    use the same composition as the parser and consume an exact source slice.
    Keep unsupported sequences verbatim instead of estimating an index.
    """
    leading = len(raw) - len(raw.lstrip())
    stripped = raw.strip()
    if stripped == normalized:
        return normalized, leading, ()
    pos = leading
    end = leading + len(stripped)
    edges = [pos]
    for ch in normalized:
        if pos < end and raw[pos] == ch:
            pos += 1
        else:
            for stop in range(pos + 1, min(pos + 8, end) + 1):
                if normalize("NFC", compose_compat_jamo_to_hangul(raw[pos:stop])) == ch:
                    pos = stop
                    break
            else:
                return stripped, leading, ()
        edges.append(pos)
    if pos != end:
        return stripped, leading, ()
    return normalized, leading, tuple(edges)
