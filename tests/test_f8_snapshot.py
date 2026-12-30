"""A dictionary fingerprint must detect changes even at the same file size."""
from saenggibu_checker import f8_snapshot


def test_dictionary_stamp_is_sensitive_to_contents_and_names(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    folder = tmp_path / "HNC" / "User" / "test"
    empty = f8_snapshot.dictionary_stamp()
    assert empty
    folder.mkdir(parents=True)
    path = folder / "custom.UAX"
    path.write_bytes(b"school")
    first = f8_snapshot.dictionary_stamp()
    assert first and first != empty
    path.write_bytes(b"second")
    second = f8_snapshot.dictionary_stamp()
    assert second and second != first
    (folder / "other.txt").write_bytes(b"irrelevant")
    assert f8_snapshot.dictionary_stamp() == second
    path.rename(folder / "other.dic")
    assert f8_snapshot.dictionary_stamp() not in (None, empty, second)


def test_incomplete_dictionary_information_disables_reuse(monkeypatch, tmp_path):
    monkeypatch.delenv("APPDATA", raising=False)
    assert f8_snapshot.dictionary_stamp() is None
    monkeypatch.setenv("APPDATA", str(tmp_path))

    def denied(root, onerror):
        onerror(PermissionError("inaccessible test dictionary"))

    monkeypatch.setattr(f8_snapshot.os, "walk", denied)
    assert f8_snapshot.dictionary_stamp() is None
