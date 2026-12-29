"""Runtime resource path helpers supporting dev mode AND single-file (--onefile) distribution.

In single-file frozen (.exe) mode:
- Persistent user-editable config (whitelist / forbidden words) and extracted security DLL
  are stored under `%LOCALAPPDATA%\\SaenggibuChecker\\` so they survive PyInstaller temp cleanup,
  never clutter the user's Desktop, and work even if the .exe is run from a read-only folder.
- If a user explicitly places a `config/` folder next to the .exe, that takes precedence.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_base_dir() -> Path:
    """Directory containing the executable (or project root in dev mode)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def bundle_dir() -> Path:
    """Read-only directory where PyInstaller unpacks bundled data files."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")).resolve()
    return app_base_dir()


def persistent_app_data_dir() -> Path:
    """Stable per-user directory for persistent config & registered security DLL."""
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        root = Path(local_app) / "SaenggibuChecker"
    else:
        root = Path.home() / ".saenggibu_checker"
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_config_dir() -> Path:
    """Return writable config directory, seeding default dictionaries on first run."""
    if is_frozen():
        local_override = app_base_dir() / "config"
        cfg = local_override if local_override.exists() else (persistent_app_data_dir() / "config")
    else:
        cfg = app_base_dir() / "config"

    cfg.mkdir(parents=True, exist_ok=True)
    bundled_cfg = bundle_dir() / "config"
    if bundled_cfg.exists() and bundled_cfg.resolve() != cfg.resolve():
        for fname in ("whitelist_default.txt", "forbidden_words_default.txt"):
            src = bundled_cfg / fname
            dst = cfg / fname
            if src.exists() and not dst.exists():
                shutil.copy2(src, dst)
    return cfg


def ensure_persistent_asset(filename: str) -> Path | None:
    """Ensure a bundled asset (e.g. FilePathCheckerModule.dll) exists at a stable non-temp path."""
    # 1) Direct sibling assets folder (dev mode or custom override)
    for direct in (app_base_dir() / "assets" / filename, app_base_dir() / filename):
        if direct.exists():
            return direct.resolve()

    # 2) Stable %LOCALAPPDATA%\SaenggibuChecker\assets\<filename> (critical for --onefile!)
    stable_dst = persistent_app_data_dir() / "assets" / filename
    bundled_src = bundle_dir() / "assets" / filename
    if bundled_src.exists():
        stable_dst.parent.mkdir(parents=True, exist_ok=True)
        if not stable_dst.exists() or stable_dst.stat().st_size != bundled_src.stat().st_size:
            shutil.copy2(bundled_src, stable_dst)
        return stable_dst.resolve()

    if stable_dst.exists():
        return stable_dst.resolve()
    return None


def get_asset_candidates(filename: str) -> list[Path]:
    """Return ordered stable candidate paths for a bundled asset file."""
    cands: list[Path] = []
    stable = ensure_persistent_asset(filename)
    if stable is not None:
        cands.append(stable)
    for p in (
        app_base_dir() / "assets" / filename,
        app_base_dir() / filename,
    ):
        if p not in cands:
            cands.append(p)
    return cands
