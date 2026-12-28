"""Thresholds include all real audio and count inventory-only formats as good."""
from pathlib import Path
from types import SimpleNamespace

import pytest

import tlo_corruption as corruption
import tlo_tag_lib as tagger
from tlo_media_rules import COUNTED_AUDIO, TAG_WRITABLE

pytestmark = pytest.mark.behavior


@pytest.mark.parametrize("deep", [False, True])
@pytest.mark.parametrize("policy,threshold,action", [
    ("all", 100, "trash_corrupt_files"),
    ("threshold", 50, "trash_corrupt_files"),
    ("threshold", 25, "trash_folder_threshold"),
])
def test_mixed_formats_threshold(tmp_path, monkeypatch, deep, policy, threshold, action):
    files = [tmp_path / name for name in ("01.flac", "02.wav", "03.aiff", "04.shn")]
    for path in files:
        path.write_bytes(b"fixture")
    (tmp_path / "setlist.txt").write_text("Example", encoding="utf-8")
    (tmp_path / "video.mp4").write_bytes(b"video")
    (tmp_path / "._05.flac").write_bytes(b"sidecar")
    # Simulate a failed tag probe and even a failed deep decode for unsupported audio.
    def bad_tag(path):
        assert Path(path).suffix == ".flac"
        raise ValueError("corrupt")
    monkeypatch.setattr(corruption, "_validate_tag_write_round_trip", bad_tag)
    monkeypatch.setattr(corruption, "_deep_audio_stream_status", lambda _: False)
    group = {"music_dirs": [str(tmp_path)], "music_files": [str(files[0])]}
    assessment = corruption.assess_group_corruption(
        group, "delete", policy, threshold, check_tag_write=True, deep_audio_check=deep,
    )
    assert set(assessment.audio_files) == {str(p) for p in files}
    assert assessment.corruption_percent == 25.0
    assert assessment.action == action
    assert assessment.corrupt_files == ([str(p) for p in files] if deep else [str(files[0])])
    assert not assessment.unverifiable


def test_inventory_only_formats_count_as_good_without_tag_probe(tmp_path, monkeypatch):
    for suffix in COUNTED_AUDIO - TAG_WRITABLE:
        (tmp_path / ("01" + suffix)).write_bytes(b"fixture")
    monkeypatch.setattr(corruption, "_preflight_audio_read", lambda _: pytest.fail("No tagging for inventory-only formats"))
    monkeypatch.setattr(corruption, "_validate_tag_write_round_trip", lambda _: pytest.fail("No tag writer"))
    assessment = corruption.assess_group_corruption(
        {"music_dirs": [str(tmp_path)]}, "delete", "threshold", 0, check_tag_write=True
    )
    assert len(assessment.audio_files) == len(COUNTED_AUDIO - TAG_WRITABLE)
    assert assessment.corruption_percent == 0
    assert not assessment.corrupt_files
    assert assessment.action == "none"


def test_direct_folder_threshold_counts_untaggable_audio(tmp_path, monkeypatch):
    first, second = tmp_path / "CD1", tmp_path / "CD2"
    first.mkdir()
    second.mkdir()
    for folder, names in [(first, ("01.flac", "02.wav")), (second, ("01.flac", "02.flac", "03.flac"))]:
        for name in names:
            (folder / name).write_bytes(b"fixture")
    monkeypatch.setattr(corruption, "_validate_tag_write_round_trip",
                        lambda path: (_ for _ in ()).throw(ValueError("bad")) if Path(path).parent == first else None)
    group = {"main_dir_path": str(tmp_path), "music_dirs": [str(first), str(second)]}
    for threshold, expected in [(51, []), (50, [str(first)])]:
        assessment = corruption.assess_group_corruption(
            group, "delete", "threshold", threshold, check_tag_write=True
        )
        assert assessment.corruption_percent == 20
        assert assessment.action == "trash_corrupt_files"
        assert assessment.folder_candidates == expected


@pytest.mark.parametrize("threshold,expected", [(34, "trash_corrupt_files"), (33, "trash_folder_threshold")])
def test_late_tag_failure_rescans_all_music(tmp_path, monkeypatch, threshold, expected):
    bad = tmp_path / "01.flac"
    for path in (bad, tmp_path / "02.wav", tmp_path / "03.wma"):
        path.write_bytes(b"fixture")
    group = {"main_dir_path": str(tmp_path), "music_dirs": [str(tmp_path)], "music_files": [str(bad)]}
    config = SimpleNamespace(
        logs=object(), corrupt_files="delete", corrupt_folders="threshold",
        corrupt_folder_threshold=threshold,
    )
    record = SimpleNamespace(main_dir_path=str(tmp_path))
    captured = []
    def capture(_config, _group, _record, assessment):
        captured.append(assessment)
        return SimpleNamespace(show_removed=False)
    monkeypatch.setattr(corruption, "apply_corruption_assessment", capture)
    tagger._apply_confirmed_tag_write_failures(config, group, record, [str(bad)], [])
    assessment = captured[0]
    assert len(assessment.audio_files) == 3
    assert assessment.corruption_percent == pytest.approx(100 / 3)
    assert assessment.action == expected


def test_deep_failure_on_inventory_only_audio_can_trigger_individual_policy(tmp_path, monkeypatch):
    path = tmp_path / "01.wav"
    path.write_bytes(b"fixture")
    monkeypatch.setattr(corruption, "_deep_audio_stream_status", lambda _: False)
    assessment = corruption.assess_group_corruption(
        {"music_dirs": [str(tmp_path)]}, "delete", "all", 100, deep_audio_check=True,
    )
    assert assessment.corrupt_files == [str(path)]
    assert assessment.corruption_percent == 0
    assert assessment.action == "trash_corrupt_files"
    assert not assessment.folder_candidates


def test_apply_mixed_folder_retains_inventory_only_files(tmp_path, monkeypatch):
    folder = tmp_path / "Artist - Album"
    folder.mkdir()
    bad = folder / "01.flac"
    good = folder / "02.aiff"
    for path in (bad, good):
        path.write_bytes(b"fixture")
    monkeypatch.setattr(corruption, "_validate_tag_write_round_trip", lambda _: (_ for _ in ()).throw(ValueError("bad")))
    moved = []
    def trash(path):
        moved.append(path)
        Path(path).rename(tmp_path / Path(path).name)
    monkeypatch.setattr(corruption, "move_to_trash", trash)
    logs = SimpleNamespace(conflicts=lambda *args: None, tag=lambda *args: None)
    group = {"main_dir_path": str(folder), "music_dirs": [str(folder)], "music_files": [str(bad)]}
    record = SimpleNamespace(main_dir_path=str(folder), setlist_file="")
    outcome = corruption.handle_group_corruption(
        SimpleNamespace(logs=logs), group, record,
        corrupt_files="delete", corrupt_folders="all", check_tag_write=True,
    )
    assert not outcome.show_removed
    assert not outcome.unverifiable
    assert moved == [str(bad)]
    assert good.is_file()
    assert record.music_file_count == 1
