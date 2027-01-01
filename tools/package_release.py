"""Inspect a Windows build before signing, or package a tested PyInstaller EXE."""

from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
from pathlib import Path, PurePosixPath
import platform
import sys
import tomllib
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from PyInstaller.archive.readers import ArchiveReadError, CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
DEFAULT_EXE = ROOT / "dist_onefile" / f"학교생활기록부_점검기_v{VERSION}_UI2.exe"
PACKAGE = f"neis-spell-checker-v{VERSION}-UI2-win-x64.zip"
DOCS = (
    "처음_사용하기.html", "README.md", "CHANGELOG.md", "LICENSE", "CODE_SIGNING.md",
    "assets/checker.ico", "assets/README.md",
    "docs/USER_GUIDE.md", "docs/NEIS_RULES_GUIDE.md", "docs/ARCHITECTURE.md",
    "docs/VERIFICATION.md", "docs/PRIVACY.md", "docs/RELEASING.md", "docs/THIRD_PARTY.md",
    "docs/images/start.png", "docs/images/review.png",
    "docs/images/compact.png", "docs/images/student.png", "docs/images/contact.png",
    "tools/licenses/GPL-3.0-only.txt", "tools/licenses/LGPL-3.0-only.txt",
)
DISTRIBUTIONS = (
    "colorama", "comtypes", "et_xmlfile", "kiwipiepy", "kiwipiepy_model",
    "lxml", "numpy", "openpyxl", "pyinstaller", "pywin32", "tqdm", "uiautomation",
)
QT = ("PySide6", "PySide6_Addons", "PySide6_Essentials", "PySide6_Pdf", "shiboken6")
DEFAULTS = ("config/whitelist_default.txt", "config/forbidden_words_default.txt")
PRIVATE_SUFFIXES = {
    ".hwp", ".hwpx", ".hwt", ".hml", ".xls", ".xlsx", ".xlsm", ".xlsb", ".pdf",
    ".csv", ".tsv", ".doc", ".docx", ".log", ".zip", ".7z", ".rar",
}


def checked_path(name: str) -> PurePosixPath:
    """Require a relative, unambiguous Windows extraction path."""
    name = name.replace("\\", "/")
    if ":" in name or any(not part or part.endswith((".", " ")) for part in name.split("/")):
        raise ValueError("Unsafe archive path")
    return PurePosixPath(name)


def inspect_binary(exe: Path) -> None:
    """Only the standard public build with both default dictionaries is supported."""
    if not exe.is_file() or exe.suffix.lower() != ".exe":
        raise ValueError("--exe must be an existing PyInstaller executable")
    with exe.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("Missing Windows executable header")
    archive = CArchiveReader(str(exe))
    for key, kind in (("app_entry", "s"), ("PYZ.pyz", "z")):
        if key not in archive.toc or archive.toc[key][-1] != kind:
            raise ValueError(f"Expected PyInstaller component: {key}")
    entries = {}
    for key in archive.toc:
        path = checked_path(key.casefold())
        name = path.as_posix()
        if name in entries:
            raise ValueError("Duplicate bundle path")
        entries[name] = key
        if (
            path.name in {"settings.json", "filepathcheckermodule.dll", ".env"}
            or path.name.startswith(".env.")
            or (path.suffix in PRIVATE_SUFFIXES and name != "base_library.zip")
            or ("config" in path.parts and name not in DEFAULTS)
        ):
            # Even a rejected file's name may identify a student. Keep it out of CI logs.
            raise ValueError("Unexpected document, settings or private module in bundle")
    for name in DEFAULTS:
        if name not in entries:
            raise ValueError(f"Missing bundled dictionary: {name}")
        if archive.extract(entries[name]) != (ROOT / name).read_bytes():
            raise ValueError(f"Bundled dictionary differs from source: {name}")


def notices() -> dict[str, bytes]:
    """Keep the notices shipped in the installed wheels, including nested notices."""
    base = Path(sys.base_prefix)
    for license_file in (base / "LICENSE.txt", base / "LICENSE"):
        if license_file.is_file() and license_file.stat().st_size:
            break
    else:
        raise FileNotFoundError(f"Python license missing from {base}. Use a complete CPython distribution.")
    result = {"licenses/Python/LICENSE.txt": license_file.read_bytes()}
    versions = [f"Python {platform.python_version()}"]
    for package in DISTRIBUTIONS + QT:
        dist = metadata.distribution(package)
        versions.append(f"{package} {dist.version}")
        if package in QT:  # See tools/licenses and docs/THIRD_PARTY.md.
            continue
        prefix = f"licenses/{package}/"
        for file in dist.files or ():
            _, sep, name = file.as_posix().partition(".dist-info/")
            if not sep or not name.lower().startswith(("licenses/", "licen", "copying", "notice", "authors")):
                continue
            name = checked_path(name.removeprefix("licenses/")).as_posix()
            result[prefix + name] = file.read_binary()
        if not any(key.startswith(prefix) for key in result):
            raise ValueError(f"No notices found for {package}")
    result["licenses/versions.txt"] = ("\n".join(versions) + "\n").encode()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, default=DEFAULT_EXE)
    parser.add_argument("--output", type=Path, default=ROOT / "dist_onefile" / f"v{VERSION}")
    parser.add_argument("--inspect-only", action="store_true",
                        help="Check the EXE's bundled files and dictionaries without writing a release.")
    args = parser.parse_args()
    if sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"}:
        parser.error("Use the Windows x64 build environment.")
    try:
        exe = args.exe.resolve(strict=True)
        inspect_binary(exe)
    except (OSError, ValueError, ArchiveReadError) as error:
        parser.error(str(error))
    if args.inspect_only:
        print("PyInstaller bundle and default dictionaries checked.")
        return
    files = {name: (ROOT / name).read_bytes() for name in DOCS}
    files.update(notices())
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    package, sums = out / PACKAGE, out / "SHA256SUMS.txt"
    if package.exists() or sums.exists():
        parser.error("Output exists. Choose a new directory with --output.")
    with exe.open("rb") as source:
        expected = hashlib.file_digest(source, "sha256").hexdigest()
    with ZipFile(package, "x", compression=ZIP_DEFLATED) as z:
        z.write(exe, DEFAULT_EXE.name, compress_type=ZIP_STORED)
        for name, data in files.items():
            z.writestr(name, data)
    with ZipFile(package) as z:
        if z.namelist() != [DEFAULT_EXE.name, *files] or z.testzip() is not None:
            raise ValueError("Unexpected package content or CRC mismatch")
        with z.open(DEFAULT_EXE.name) as binary:
            if hashlib.file_digest(binary, "sha256").hexdigest() != expected:
                raise ValueError("EXE hash mismatch")
    with package.open("rb") as archive:
        digest = hashlib.file_digest(archive, "sha256").hexdigest()
    checks = f"{digest}  {PACKAGE}\n{expected}  {DEFAULT_EXE.name}\n"
    with sums.open("x", encoding="utf-8", newline="\n") as target:
        target.write(checks)
    print(f"{out} ({len(files) + 1} entries)\n{checks}")


if __name__ == "__main__":
    main()
