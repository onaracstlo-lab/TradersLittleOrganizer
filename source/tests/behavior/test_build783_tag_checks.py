"""Exercise the real container guard with the bundled synthetic audio files."""
from pathlib import Path
from types import SimpleNamespace

import mutagen
import pytest

import tlo_corruption as corruption
import tlo_tag_lib as tagger
from tlo_media_rules import COUNTED_AUDIO, TAG_WRITABLE, TagFormatError

pytestmark = pytest.mark.behavior
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "tag_undo"


@pytest.mark.parametrize("ext", ["wav", "aiff", "aif", "aac"])
def test_inventory_only(tmp_path, ext):
    path = tmp_path / ("01." + ext)
    data = b"raw AAC" if ext == "aac" else (FIXTURES / ("01." + ("aiff" if ext == "aif" else ext))).read_bytes()
    path.write_bytes(data)
    assert path.suffix in COUNTED_AUDIO - TAG_WRITABLE
    assert corruption.classify_audio_paths([str(path)], check_tag_write=True) == ([], [])
    with pytest.raises(TagFormatError):
        tagger.write_audio_tags(str(path), "Artist", "Album", "01", "Title")
    assert path.read_bytes() == data


@pytest.mark.parametrize("clean", [True, False])
@pytest.mark.parametrize("ext", ["flac", "mp3", "m4a", "ogg", "opus", "wv"])
def test_write_readback(tmp_path, ext, clean):
    path = tmp_path / ("01." + ext)
    path.write_bytes((FIXTURES / path.name).read_bytes())
    assert tagger.write_audio_tags(str(path), "Artist", "Album", "03", "Title", delete_extra_tags=clean)
    tags = mutagen.File(path, easy=True)
    for key, value in [("artist", "Artist"), ("album", "Album"), ("title", "Title")]:
        assert list(tags[key]) == [value]
    assert int(list(tags["tracknumber"])[0]) == 3


@pytest.mark.parametrize("clean,number", [(False, "09"), (True, "03")])
def test_existing_ape_track_protected(tmp_path, clean, number):
    path = tmp_path / "01.wv"
    path.write_bytes((FIXTURES / path.name).read_bytes())
    audio = mutagen.File(path)
    audio["Track"] = number
    audio.save()
    before = path.read_bytes()
    with pytest.raises(TagFormatError, match="APEv2"):
        tagger.write_audio_tags(str(path), "Artist", "Album", "03", "Title", delete_extra_tags=clean)
    assert path.read_bytes() == before


def test_container_mismatch(tmp_path, monkeypatch):
    path = tmp_path / "01.mp3"
    data = (FIXTURES / "01.flac").read_bytes()
    path.write_bytes(data)
    bad, uncertain = corruption.classify_audio_paths([str(path)], check_tag_write=True)
    assert not bad and uncertain[0][0] == str(path)
    config = SimpleNamespace(convert_shn=False, artist_in_album=False, debug=False, TLOHome=str(tmp_path))
    record = SimpleNamespace(artist="Artist", show_name="Artist - Album", album_name="Album", parentheticals="")
    group = dict(main_dir_path=str(tmp_path), main_dir_name=tmp_path.name, music_dirs=[str(tmp_path)])
    tracks = [{"normalized_number": 1, "title": "Song"}]
    monkeypatch.setattr(tagger, "_select_tracks_for_tagging", lambda *a, **kw: (tracks, "filename", ""))
    plan = tagger.build_dry_run_group_plan(config, group, None, include_tags=True, extracted=(record, [], []))
    assert plan["tags"][0]["action"] == "would not tag"
    messages = []
    stats = tagger.tag_group_with_record(config, group, record, emit=messages.append, allow_unknown_metadata=True)
    assert stats["errors"] == 1 and stats["tagged"] == 0
    assert not any("CORRUPT_TAG_WRITE" in msg for msg in messages)
    assert path.read_bytes() == data


def test_older_undo_journal(tmp_path):
    from tlo_manual_undo import _tag_files

    path = tmp_path / "01.wav"
    path.write_bytes((FIXTURES / path.name).read_bytes())
    assert not _tag_files(str(tmp_path))
    assert set(_tag_files(str(tmp_path), {path.name: {}})) == {path.name}
