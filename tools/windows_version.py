"""Read the release version or write a PyInstaller version file for <exe stem>.txt."""

import argparse
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PRODUCT = "학교생활기록부 점검기"
AUTHOR = "ll7098ll"


def project_version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]


def windows_version(version: str) -> tuple[int, int, int, int]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Expected a major.minor.patch release version")
    major, minor, patch = map(int, version.split("."))
    if max(major, minor, patch) > 65535:
        raise ValueError("Windows version components must fit in 16 bits")
    return major, minor, patch, 0


def write_version_file(output: Path, version: str) -> None:
    from PyInstaller.utils.win32 import versioninfo as vi

    numeric = windows_version(version)
    fields = {
        "CompanyName": AUTHOR,
        "FileDescription": "학교생활기록부 오탈자 및 기재요령 점검 프로그램",
        "FileVersion": version,
        "InternalName": output.stem,
        "LegalCopyright": f"Copyright (c) 2026-2027 {AUTHOR}",
        "OriginalFilename": f"{output.stem}.exe",
        "ProductName": PRODUCT,
        "ProductVersion": version,
    }
    language, codepage = 0x0412, 1200  # Korean, UTF-16
    table = vi.StringTable(
        f"{language:04X}{codepage:04X}",
        [vi.StringStruct(key, value) for key, value in fields.items()],
    )
    resource = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=numeric, prodvers=numeric),
        kids=[
            vi.StringFileInfo([table]),
            vi.VarFileInfo([vi.VarStruct("Translation", [language, codepage])]),
        ],
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(str(resource), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write <exe stem>.txt instead of printing the version")
    args = parser.parse_args()
    version = project_version()
    if args.output:
        write_version_file(args.output, version)
    else:
        windows_version(version)
        print(version)
