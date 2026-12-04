import os

import pytest

from av1_scout import scanner


def fake_probe(path, timeout=60):
    name = os.path.basename(path)
    codec = "av1" if name.startswith("av1") else "hevc" if name.startswith("hevc") else "h264"
    return codec, 1920, 1080, 60.0


def make(base, rel, size):
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    lib = tmp_path / "lib"
    make(lib, "A/S1/av1_1.mkv", 100)
    make(lib, "A/S1/h264_1.mkv", 300)
    make(lib, "A/notes.txt", 5)
    make(lib, "B/hevc_1.mp4", 200)
    return lib


def test_scan_rolls_up_folder_stats(lib, monkeypatch):
    monkeypatch.setattr(scanner, "probe", fake_probe)
    res = scanner.scan(str(lib), workers=2)
    root = res.folders[str(lib)]
    assert (root.files, root.media, root.size) == (4, 3, 605)
    assert dict(root.codecs) == {"av1": 1, "h264": 1, "hevc": 1}
    assert root.non_av1_size == 500
    a = res.folders[str(lib / "A")]
    assert (a.files, a.media, a.size, a.non_av1_size) == (3, 2, 405, 300)


def test_second_scan_uses_cache(lib, monkeypatch):
    calls = []

    def counting(path, timeout=60):
        calls.append(path)
        return fake_probe(path)

    monkeypatch.setattr(scanner, "probe", counting)
    scanner.scan(str(lib), workers=2)
    assert len(calls) == 3
    scanner.scan(str(lib), workers=2)
    assert len(calls) == 3


def test_unreadable_files_are_retried_not_cached(lib, monkeypatch):
    calls = []

    def flaky(path, timeout=60):
        calls.append(path)
        return ("error", 0, 0, 0.0) if path.endswith("hevc_1.mp4") else fake_probe(path)

    monkeypatch.setattr(scanner, "probe", flaky)
    res = scanner.scan(str(lib), workers=2)
    assert res.folders[str(lib)].codecs["error"] == 1
    assert res.folders[str(lib)].non_av1_size == 300      # unreadable files never count as convertible
    scanner.scan(str(lib), workers=2)
    assert sum(p.endswith("hevc_1.mp4") for p in calls) == 2


def test_changed_file_is_reprobed(lib, monkeypatch):
    calls = []

    def counting(path, timeout=60):
        calls.append(path)
        return fake_probe(path)

    monkeypatch.setattr(scanner, "probe", counting)
    scanner.scan(str(lib), workers=2)
    make(lib, "B/hevc_1.mp4", 250)                         # new size -> cache miss
    scanner.scan(str(lib), workers=2)
    assert len(calls) == 4


def test_human_size():
    assert scanner.human_size(512) == "512 B"
    assert scanner.human_size(1536) == "1.5 KB"
    assert scanner.human_size(5 * 1024 ** 4) == "5.0 TB"


def test_pretty_codec():
    assert scanner.pretty_codec("hevc") == "HEVC"
    assert scanner.pretty_codec("h264") == "H.264"
    assert scanner.pretty_codec("somecodec") == "SOMECODEC"
