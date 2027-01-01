"""Check the release metadata without creating or running an executable."""

import sys

import pytest

from saenggibu_checker import __version__
from tools.windows_version import project_version, windows_version, write_version_file


def test_release_version_matches_app():
    assert project_version() == __version__
    assert windows_version("1.22.65535") == (1, 22, 65535, 0)


@pytest.mark.parametrize("version", ["0.5", "0.5.4rc1", "1.2.3.4", "1.-1.2", "1.65536.3"])
def test_invalid_windows_version_is_rejected(version):
    with pytest.raises(ValueError):
        windows_version(version)


@pytest.mark.skipif(sys.platform != "win32", reason="PyInstaller version resources need Windows")
def test_pyinstaller_version_file_round_trip(tmp_path):
    from PyInstaller.utils.win32 import versioninfo as vi

    path = tmp_path / "build" / "점검기_v2.5.4_검수.txt"
    write_version_file(path, "2.5.4")
    source = vi.load_version_info_from_text_file(path)
    resource = vi.VSVersionInfo()
    resource.fromRaw(source.toRaw())
    fixed = resource.ffi
    assert fixed.fileVersionMS == fixed.productVersionMS == (2 << 16 | 5)
    assert fixed.fileVersionLS == fixed.productVersionLS == (4 << 16)
    table, = resource.kids[0].kids
    assert table.name == "041204B0"
    assert resource.kids[1].kids[0].kids == [0x0412, 1200]
    fields = {item.name: item.val for item in table.kids}
    assert fields["ProductVersion"] == fields["FileVersion"] == "2.5.4"
    assert fields["ProductName"] == "학교생활기록부 점검기"
    assert fields["CompanyName"] == "ll7098ll"
    assert fields["OriginalFilename"] == "점검기_v2.5.4_검수.exe"
    assert fields["FileDescription"].startswith("학교생활기록부")
