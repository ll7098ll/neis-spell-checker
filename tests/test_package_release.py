"""Exercise the pre-signing checks and ZIP writer without building the application."""

import hashlib
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from tools import package_release as release


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    exe = tmp_path / "checked.exe"
    exe.write_bytes(b"MZ-test")
    dictionaries = {
        name.replace("/", "\\"): (release.ROOT / name).read_bytes() for name in release.DEFAULTS
    }
    toc = {key: ("b",) for key in (*dictionaries, "base_library.zip")}
    toc.update({"app_entry": ("s",), "PYZ.pyz": ("z",)})
    reader = SimpleNamespace(toc=toc, extract=dictionaries.__getitem__)
    monkeypatch.setattr(release, "CArchiveReader", lambda filename: reader)
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["package_release.py", "--exe", str(exe), "--output", str(out)])
    return SimpleNamespace(exe=exe, out=out, toc=toc, dictionaries=dictionaries)


def test_inspection_only_never_packages(bundle):
    sys.argv.append("--inspect-only")
    release.main()
    assert not bundle.out.exists()


@pytest.mark.parametrize("name", [
    "reports/학생자료.HWPX", "data/a.XLSX", "a.csv", "a.pdf", "data/res.zip", "a.LOG",
    "config/extra.txt", "SETTINGS.json", "assets\\FilePathCheckerModule.dll", ".env.local",
    "C:\\data", "../outside", "/absolute", "dir/./file", "share/records.csv. ",
    "config/WHITELIST_DEFAULT.txt",  # duplicates a bundled Windows path
])
def test_inspection_rejects_unexpected_files_without_logging_names(bundle, capsys, name):
    bundle.toc[name] = ("b",)
    sys.argv.append("--inspect-only")
    with pytest.raises(SystemExit) as error:
        release.main()
    assert error.value.code != 0
    assert name not in capsys.readouterr().err
    assert not bundle.out.exists()


def test_both_default_dictionaries_must_match(bundle):
    key = next(iter(bundle.dictionaries))
    bundle.dictionaries[key] = b"not the default"
    with pytest.raises(ValueError, match="differs"):
        release.inspect_binary(bundle.exe)
    del bundle.toc[key]
    with pytest.raises(ValueError, match="Missing bundled dictionary"):
        release.inspect_binary(bundle.exe)


def test_invalid_executable_is_not_packaged(bundle):
    del bundle.toc["app_entry"]
    with pytest.raises(SystemExit):
        release.main()
    assert not bundle.out.exists()
    bundle.exe.write_bytes(b"not an executable")
    with pytest.raises(ValueError, match="header"):
        release.inspect_binary(bundle.exe)


def test_python_license_is_required(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path))
    monkeypatch.setattr(release, "DISTRIBUTIONS", ())
    monkeypatch.setattr(release, "QT", ())
    with pytest.raises(FileNotFoundError, match="Python license"):
        release.notices()
    (tmp_path / "LICENSE").write_bytes(b"Python")
    assert release.notices()["licenses/Python/LICENSE.txt"] == b"Python"


def test_release_includes_notices_and_hashes_of_exact_checked_bytes(bundle, monkeypatch):
    monkeypatch.setattr(release, "notices", lambda: {"licenses/example/NOTICE": b"example"})
    release.main()
    package = bundle.out / release.PACKAGE
    with ZipFile(package) as archive:
        assert archive.testzip() is None
        assert archive.read(release.DEFAULT_EXE.name) == bundle.exe.read_bytes()
        assert archive.read("licenses/example/NOTICE") == b"example"
        for name in ("LICENSE", "CODE_SIGNING.md"):
            assert archive.read(name) == (release.ROOT / name).read_bytes()
        assert "docs/SIGNPATH_APPLICATION.md" not in archive.namelist()
    checks = (bundle.out / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    assert checks == [
        f"{hashlib.sha256(package.read_bytes()).hexdigest()}  {package.name}",
        f"{hashlib.sha256(bundle.exe.read_bytes()).hexdigest()}  {release.DEFAULT_EXE.name}",
    ]
    with pytest.raises(SystemExit):
        release.main()
