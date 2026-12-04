import json

from av1_scout.handbrake import (build_command, custom_presets, output_path, parse_progress,
                                 unique_output)


def test_parse_progress_full_line():
    line = "Encoding: task 1 of 1, 12.34 % (45.67 fps, avg 50.10 fps, ETA 00h12m34s)"
    assert parse_progress(line) == (12.34, 50.1, 754)


def test_parse_progress_without_eta():
    assert parse_progress("Encoding: task 1 of 1, 0.00 %") == (0.0, None, None)


def test_parse_progress_uses_latest_line():
    text = "Encoding: task 1 of 1, 1.00 %\rEncoding: task 1 of 1, 2.50 %\r"
    assert parse_progress(text)[0] == 2.5


def test_parse_progress_ignores_other_output():
    assert parse_progress("hb_scan: path=/x") is None


def test_output_path_keeps_structure():
    assert output_path("/lib/Show/S1/ep.mp4", "/lib", "/mnt/done", "MKV", True) == "/mnt/done/Show/S1/ep.mkv"


def test_output_path_flat():
    assert output_path("/lib/Show/S1/ep.mp4", "/lib", "/mnt/done", "MP4", False) == "/mnt/done/ep.mp4"


def test_unique_output_never_repeats():
    taken = {"/a/x.mkv"}
    assert unique_output("/a/x.mkv", taken) == "/a/x (2).mkv"
    assert unique_output("/a/x.mkv", taken) == "/a/x (3).mkv"
    assert unique_output("/a/y.mkv", taken) == "/a/y.mkv"


def test_build_command_imports_presets_file():
    cmd = build_command("hb", "in.mkv", "out.mkv.part", "My Preset", "MKV", "/p.json")
    assert cmd[:3] == ["hb", "--preset-import-file", "/p.json"]
    assert cmd[-2:] == ["-f", "av_mkv"]
    assert "-Z" in cmd and "My Preset" in cmd


def test_custom_presets_skips_builtin_and_walks_folders(tmp_path):
    data = {"PresetList": [
        {"Folder": True, "PresetName": "Mine", "ChildrenArray": [
            {"PresetName": "AV1 CQ30", "Type": 1}, {"PresetName": "Builtin copy", "Type": 0}]},
        {"PresetName": "Top level", "Type": 1}]}
    f = tmp_path / "presets.json"
    f.write_text(json.dumps(data))
    assert [p.name for p in custom_presets(str(f))] == ["AV1 CQ30", "Top level"]


def test_custom_presets_bad_file(tmp_path):
    f = tmp_path / "presets.json"
    f.write_text("not json")
    assert custom_presets(str(f)) == []
    assert custom_presets(str(tmp_path / "missing.json")) == []
