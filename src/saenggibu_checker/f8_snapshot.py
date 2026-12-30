"""Short-lived, in-memory F8 data for an explicitly requested incremental review."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import os
from pathlib import Path
import time

from . import scan_wire


def dictionary_stamp() -> bytes | None:
    """Fail closed if a user dictionary cannot be enumerated or read."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    root = Path(appdata) / "HNC" / "User"
    digest = sha256()

    def failed(exc):
        if not isinstance(exc, FileNotFoundError) or Path(exc.filename) != root:
            raise exc

    try:
        for parent, folders, files in os.walk(root, onerror=failed):
            folders.sort()
            for name in sorted(files):
                path = Path(parent) / name
                if path.suffix.lower() not in (".uax", ".udc", ".dic"):
                    continue
                digest.update(str(path).encode("utf-8"))
                digest.update(b"\0")
                with path.open("rb") as stream:
                    contents = sha256()
                    for block in iter(lambda: stream.read(65536), b""):
                        contents.update(block)
                digest.update(contents.digest())
    except (OSError, UnicodeError):
        return None
    return digest.digest()


def request_key(payload) -> bytes:
    # Includes original records, stitched coordinates, overlaps, preceding
    # context, occurrence ranks, effective whitelist and all check options.
    return sha256(scan_wire.encode(payload)).digest()


@dataclass(frozen=True, slots=True)
class F8Snapshot:
    version: str
    stamp: bytes
    started: float
    # Serialize before local classification / review edits can mutate issues.
    chunks: tuple[tuple[bytes, bytes], ...] = field(repr=False)

    def current(self, version, stamp) -> bool:
        return (version not in ("", "unknown") and version == self.version
                and self.stamp == stamp and 0 <= time.monotonic() - self.started < 1800)

    def lookup(self, keys):
        lookup = dict(self.chunks)
        return {i: scan_wire.decode(lookup[key]) for i, key in enumerate(keys) if key in lookup}

    @classmethod
    def capture(cls, version, stamp, started, keys, batches):
        return cls(version, stamp, started, tuple(
            (key, scan_wire.encode(batch)) for key, batch in zip(keys, batches, strict=True)
        ))
