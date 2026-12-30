"""Closed JSON format for in-memory HWPX scan requests and replies."""

from __future__ import annotations

import json
import math
from dataclasses import fields
from pathlib import Path

from .models import (
    CellRecord, CheckOptions, IssueAction, IssueKind, MarkMode, ParagraphSegment,
    SpacingPolicy, SpellIssue, StitchedParagraph,
)
from .whitelist import WhitelistMatcher


_MODELS = {cls.__name__: cls for cls in (
    CellRecord, CheckOptions, ParagraphSegment, SpellIssue, StitchedParagraph,
)}
_FIELDS = {cls: tuple(f.name for f in fields(cls)) for cls in _MODELS.values()}
_ENUMS = {cls.__name__: cls for cls in (IssueAction, IssueKind, MarkMode, SpacingPolicy)}
_PATH = type(Path())
_SCALARS = (str, int, float, bool, type(None))
_WHITELIST = (
    "student_names", "custom_words", "allowed_english_lower", "allowed_units_exact", "allowed_units_lower",
)


def encode(data) -> bytes:
    """Tag containers too, so user dictionary entries cannot become type tags."""
    records: dict[int, int] = {}

    def pack(item):
        cls = type(item)
        if cls in _SCALARS:
            return item
        if cls in (list, tuple):
            return [cls.__name__, [pack(v) for v in item]]
        if cls is dict:
            return ["dict", [[pack(k), pack(v)] for k, v in item.items()]]
        if cls is set and all(type(v) is str for v in item):
            return ["set", sorted(item)]
        if cls is _PATH:
            return ["path", str(item)]
        if cls in _ENUMS.values():
            return [cls.__name__, item.value]
        if cls is WhitelistMatcher:
            return ["whitelist", [pack(getattr(item, key)) for key in _WHITELIST] + [item.ignore_numbers]]
        if cls in _FIELDS:
            if cls is CellRecord:
                # The same cell commonly occurs in staged_entries and many segments.
                key = id(item)
                if key in records:
                    return ["cell-ref", records[key]]
                records[key] = len(records)
            return [cls.__name__, [pack(getattr(item, name)) for name in _FIELDS[cls]]]
        raise TypeError("Unsupported scan IPC type")

    return json.dumps(pack(data), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def decode(data: bytes):
    """Read one payload. Never resolve class names or callables from the sender."""
    records: list[CellRecord] = []

    def unpack(item):
        if type(item) in _SCALARS:
            if type(item) is float and not math.isfinite(item):
                raise ValueError("Invalid scan number")
            return item
        if type(item) is not list or len(item) != 2 or type(item[0]) is not str:
            raise ValueError("Invalid scan item")
        tag, body = item
        if tag == "cell-ref" and type(body) is int and 0 <= body < len(records):
            return records[body]
        if tag == "path" and type(body) is str:
            return Path(body)
        if tag in _ENUMS and type(body) is str:
            return _ENUMS[tag](body)
        if type(body) is not list:
            raise ValueError("Invalid scan payload")
        if tag == "list":
            return [unpack(v) for v in body]
        if tag == "tuple":
            return tuple(unpack(v) for v in body)
        if tag == "set" and all(type(v) is str for v in body):
            return set(body)
        if tag == "dict":
            result = {}
            for pair in body:
                if type(pair) is not list or len(pair) != 2:
                    raise ValueError("Invalid dictionary entry")
                key = unpack(pair[0])
                if key in result:
                    raise ValueError("Duplicate dictionary key")
                result[key] = unpack(pair[1])
            return result
        if tag == "whitelist" and len(body) == len(_WHITELIST) + 1 and type(body[-1]) is bool:
            matcher = WhitelistMatcher(ignore_numbers=body[-1])
            for name, value in zip(_WHITELIST, body):
                words = unpack(value)
                if type(words) is not set:
                    raise ValueError("Invalid whitelist")
                setattr(matcher, name, words)
            return matcher
        cls = _MODELS.get(tag)
        if cls is not None and len(body) == len(_FIELDS[cls]):
            instance = cls(*(unpack(v) for v in body))
            if cls is CellRecord:
                records.append(instance)
            return instance
        raise ValueError("Unknown scan tag or incompatible field count")

    try:
        return unpack(json.loads(data.decode("utf-8")))
    except (TypeError, RecursionError) as exc:
        raise ValueError("Malformed scan message") from exc
