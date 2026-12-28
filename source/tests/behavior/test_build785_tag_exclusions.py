"""Inventory-only audio must never reach a tag probe or tag writer."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from mutagen.flac import FLAC

import tlo_corruption as corruption
import tlo_tag_lib as tagger
from tlo_media_rules import COUNTED_AUDIO, TAG_WRITABLE

pytestmark = pytest.mark.behavior
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "tag_undo" / "01.flac"


def _show(tmp_path, names):
    files = [tmp_path / name for name in names]
    original = {}
    for path in files:
        data = FIXTURE.read_bytes() if path.suffix.lower() == ".flac" else b"inventory-only fixture"
        path.write_bytes(data)
        if path.suffix.lower() != ".flac":
            original[path] = data
    setlist = tmp_path / "info.txt"
    setlist.write_text("".join(f"{i:02d} Song {i}\n" for i in range(1, len(files) + 1)), encoding="utf-8")
    group = {"main_dir_path": str(tmp_path), "music_dirs": [str(tmp_path)], "music_files": [str(p) for p in files],
             "setlist_file": str(setlist)}
    record = SimpleNamespace(artist="Artist", show_name="Artist - Album", album_name="Album", parentheticals="")
    config = SimpleNamespace(convert_shn=False, artist_in_album=False, debug=False, TLOHome=str(tmp_path))
    return group, record, config, original


@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("deep", [False, True])
def test_mixed_show_skips_before_writer_and_probe(tmp_path, monkeypatch, clean, deep):
    group, record, config, original = _show(tmp_path, ["01.WAV", "02.flac", "03.SHNF", "04.flac"])
    config.delete_extra_tags = clean
    probed, decoded, written = [], [], []
    probe = corruption._validate_tag_write_round_trip
    writer = tagger.write_audio_tags
    def guarded_probe(path):
        assert Path(path).suffix.lower() in TAG_WRITABLE
        probed.append(path)
        return probe(path)
    def guarded_writer(path, *args, **kwargs):
        assert Path(path).suffix.lower() in TAG_WRITABLE
        written.append(path)
        return writer(path, *args, **kwargs)
    monkeypatch.setattr(corruption, "_validate_tag_write_round_trip", guarded_probe)
    monkeypatch.setattr(corruption, "_deep_audio_stream_status", lambda path: decoded.append(path) or True)
    monkeypatch.setattr(tagger, "write_audio_tags", guarded_writer)
    assessment = corruption.assess_group_corruption(group, check_tag_write=True, deep_audio_check=deep)
    assert assessment.corruption_percent == 0
    assert len(assessment.audio_files) == 4
    messages = []
    stats = tagger.tag_group_with_record(config, group, record, emit=messages.append)
    expected = [str(tmp_path / "02.flac"), str(tmp_path / "04.flac")]
    assert probed == written == expected
    assert len(decoded) == (4 if deep else 0)
    assert stats["tagged"] == 2 and stats["errors"] == stats["skipped"] == 0
    assert len([message for message in messages if message.startswith("TAG_EXCLUDED:")]) == 2
    for i in (2, 4):
        tags = FLAC(tmp_path / f"{i:02d}.flac")
        assert tags["title"] == [f"Song {i}"]
        assert tags["tracknumber"] == [f"{i:02d}"]
    assert all(path.read_bytes() == data for path, data in original.items())


def test_inventory_only_show_never_selects_tracks_or_writes(tmp_path, monkeypatch):
    group, record, config, original = _show(
        tmp_path, [f"{i:02d}{ext}" for i, ext in enumerate(sorted(COUNTED_AUDIO - TAG_WRITABLE), 1)]
    )
    def unexpected(*args, **kwargs):
        pytest.fail("No tag or title-selection work for inventory-only audio")
    monkeypatch.setattr(tagger, "_select_tracks_for_tagging", unexpected)
    monkeypatch.setattr(tagger, "write_audio_tags", unexpected)
    monkeypatch.setattr(tagger, "_check_tag_format", unexpected)
    messages = []
    stats = tagger.tag_group_with_record(config, group, record, emit=messages.append)
    assert stats["tagged"] == stats["errors"] == stats["skipped"] == 0
    assert len([message for message in messages if message.startswith("TAG_EXCLUDED:")]) == len(original)
    plan = tagger.build_dry_run_group_plan(config, group, None, include_tags=True, extracted=(record, [], []))
    assert not plan["issues"]
    assert {tag["source_path"] for tag in plan["tags"]} == {str(p) for p in original}
    assert all(tag["action"] in {"would not tag", "would skip"} for tag in plan["tags"])


def test_dry_run_preserves_positions_without_probing_unsupported(tmp_path, monkeypatch):
    group, record, config, original = _show(tmp_path, ["01.aiff", "02.flac", "03.aac"])
    check = tagger._check_tag_format
    def guarded_check(path, *args, **kwargs):
        assert Path(path).suffix.lower() in TAG_WRITABLE
        return check(path, *args, **kwargs)
    monkeypatch.setattr(tagger, "_check_tag_format", guarded_check)
    monkeypatch.setattr(tagger, "write_audio_tags", lambda *a, **k: pytest.fail("Preview must not write"))
    plan = tagger.build_dry_run_group_plan(config, group, None, include_tags=True, extracted=(record, [], []))
    assert not plan["issues"]
    tags = plan["tags"]
    assert [tag["action"] for tag in tags] == ["would not tag", "would tag", "would not tag"]
    assert tags[1]["track"] == "02" and tags[1]["title"] == "Song 2"
    assert all(path.read_bytes() == data for path, data in original.items())
