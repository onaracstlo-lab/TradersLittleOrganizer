"""Incident regressions: storage names, recording collisions, transfer outcomes."""
import json
from pathlib import Path
import shutil

import pytest
from mutagen.flac import FLAC

from inventory_parser_lib import Config
from logging_lib import setup_logging
from tlo_artist_db import ArtistMatcher
from tlo_models import ShowMetadata
from tlo_inventory_update import _build_single_folder_group
from tlo_postprocess import postprocess_metadata_outputs
from tlo_search_path_runner import run_search_path
import tlo_phase23_v2 as phase

pytestmark = pytest.mark.behavior
MEDIA = Path(__file__).resolve().parents[1] / "fixtures" / "build543_silence.flac"


def _matcher(*artists):
    matcher = ArtistMatcher(db_path="")
    for artist in artists:
        matcher.exact_map[artist.casefold()] = {artist}
        matcher.master_aliases[artist] = [artist]
        matcher.master_norms[artist] = {artist.casefold().replace(" ", "")}
    return matcher


def _media(folder, artist, album, filename="01.flac"):
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / filename
    shutil.copyfile(MEDIA, f)
    tags = FLAC(f)
    tags["artist"] = artist
    tags["album"] = album
    tags["title"] = "Song"
    tags.save()
    return f


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    config = Config(False, True, str(home), rename_compliantly=True)
    setup_logging(config)
    yield config, target
    config.logs._close_scope_handlers()


@pytest.mark.parametrize("container", ["abc-x-y-z", "ABC - x-y-z", "ABC-x-y-z (box)"])
@pytest.mark.parametrize("leaf,artist,date", [
    ("Keith Richards 1992-12-09", "Keith Richards", "1992-12-09"),
    ("Return to Forever 1975-10-xx", "Return to Forever", "1975-10-xx"),
    ("Airto Moreira 1972-09-15 (2023 kw rem)", "Airto Moreira", "1972-09-15"),
    ("Rolling Stones 1978-11-24", "Rolling Stones", "1978-11-24"),
])
def test_dated_show_and_existing_tags_outrank_collection_dash(tmp_path, env, container, leaf, artist, date):
    config, _ = env
    root = tmp_path / container
    path = root / "boots" / leaf
    _media(path, artist, leaf)
    group = _build_single_folder_group(config, str(path))
    group["search_root"] = str(root)
    record, _, issues = phase._extract_metadata_for_group(config, group, _matcher("ABC", artist))
    assert record.artist == artist
    assert record.date == date
    assert record.show_name.startswith(artist + " " + date)
    assert not issues
    assert not any("abc-x-y-z" in c.source.casefold() and "string_dash" in c.source for c in record.evidence.get("artist", []))


def test_genuine_album_and_artist_date_directory_still_work(tmp_path, env):
    config, _ = env
    root = tmp_path / "Music"
    matcher = _matcher("ABC", "Van Morrison")
    album = root / "Van Morrison-Astral Weeks Live"
    _media(album, "Van Morrison", "Astral Weeks Live")
    group = _build_single_folder_group(config, str(album))
    group["search_root"] = str(root)
    record, _, _ = phase._extract_metadata_for_group(config, group, matcher)
    assert record.show_name == "Van Morrison - Astral Weeks Live"
    dated = root / "Van Morrison" / "1980-01-02"
    _media(dated, "Van Morrison", "Van Morrison 1980-01-02")
    group = _build_single_folder_group(config, str(dated))
    group["search_root"] = str(root)
    record, _, _ = phase._extract_metadata_for_group(config, group, matcher)
    assert record.artist == "Van Morrison" and record.date == "1980-01-02"


def _run(config, root, target, matcher):
    config.tag_copy_and_delete_path = str(target)
    result = run_search_path(config, str(root), "", 1, volume_label="CASE", log_token="1", artist_matcher=matcher)
    config.current_metadata_records = result["metadata_records"]
    config.current_metadata_records_ready = True
    config.current_run_log_tokens = ["1"]
    return result


def _post(config, target):
    config.inventory_path_actions = [{"volume": "CASE", "action": "new", "path": str(target),
                                      "copy_mode": "copy-delete", "copy_destination": str(target)}]
    return postprocess_metadata_outputs(config)


def test_actual_copy_delete_never_retags_as_storage_artist(tmp_path, env):
    config, target = env
    root = tmp_path / "abc-x-y-z"
    artists = [("Keith Richards", "1992-12-09"), ("Leon Russell", "1970-12-04")]
    for artist, day in artists:
        show = root / "boots" / f"{artist} {day}"
        _media(show, artist, show.name)
        (show / "info.txt").write_text(f"{artist}\n{day}\n\n01 Song\n", encoding="utf-8")
    result = _run(config, root, target, _matcher("ABC", *(a for a, _ in artists)))
    assert len(result["metadata_records"]) == 2
    assert {r.artist for r in result["metadata_records"]} == {a for a, _ in artists}
    for a, day in artists:
        assert not (root / "boots" / f"{a} {day}").exists()
        assert FLAC(target / f"{a} {day}" / "01.flac")["artist"] == [a]
    paths = _post(config, target)
    assert "ABC - x-y-z" not in Path(paths["bootlist_csv"]).read_text(encoding="utf-8")


def _fake_metadata(group, same=False, unresolved=False):
    leaf = group["main_dir_name"]
    artist = "Artist" if same else ("Opening Artist" if leaf.startswith("Opening") else "Main Artist")
    show = f"{artist} 2000-01-01 Venue"
    r = ShowMetadata(group["group_number"], leaf, group["main_dir_path"], group["setlist_file"], group["music_file_count"],
                     artist=artist, date="2000-01-01", venue="Venue", show_name="" if unresolved else show,
                     show_in_conflict=unresolved, volume_label="CASE", music_dirs=group["music_dirs"],
                     flac_tag_artist_values=group.get("flac_tag_artist_values", []),
                     flac_tag_album_values=group.get("flac_tag_album_values", []))
    return r, [], ["unable to create show name"] if unresolved else []


@pytest.mark.parametrize("deep_result", ["disabled", "healthy", "corrupt"])
def test_identified_unverified_recordings_both_move_without_mutation(tmp_path, env, monkeypatch, deep_result):
    config, target = env
    root = tmp_path / "source"
    originals = []
    for i, leaf in enumerate(("Artist 2000-01-01 Venue A", "Artist 2000-01-01 Venue B")):
        f = _media(root / leaf, "Artist", f"Original edition {i}", filename=f"Edition {i}.flac")
        originals.append((leaf, f.name, f.read_bytes()))
    monkeypatch.setattr(phase, "_extract_metadata_for_group", lambda c, g, m: _fake_metadata(g, same=True))
    # No tag-write corruption probe or destructive corruption policy is
    # allowed on either preserve-only recording, even when set to delete.
    import tlo_corruption
    config.corrupt_files = "delete"
    config.corrupt_folders = "all"
    monkeypatch.setattr(tlo_corruption, "handle_group_corruption",
                        lambda *a, **k: pytest.fail("preserve-only transfer invoked mutating corruption handler"))
    config.deep_audio_check = deep_result != "disabled"
    calls = []
    def assess(group, *, check_tag_write, deep_audio_check):
        assert deep_audio_check and not check_tag_write
        calls.append(group["main_dir_path"])
        return tlo_corruption.CorruptionAssessment(
            corrupt_files=list(group["music_files"]) if deep_result == "corrupt" else [])
    monkeypatch.setattr(tlo_corruption, "assess_group_corruption", assess)
    result = _run(config, root, target, _matcher("Artist"))
    assert len(calls) == (0 if deep_result == "disabled" else 2)
    if deep_result == "corrupt":
        assert not result["metadata_records"] and not list(target.iterdir())
        assert all((root / leaf / filename).read_bytes() == before for leaf, filename, before in originals)
        assert {row["status"] for row in result["copy_delete_outcomes"]} == {"skipped"}
        return
    assert len(result["metadata_records"]) == 2
    assert len({r.show_name for r in result["metadata_records"]}) == 2
    assert all(r.relationship_kind == "uncertain" for r in result["metadata_records"])
    for leaf, filename, before in originals:
        assert not (root / leaf).exists()
        assert (target / leaf / filename).read_bytes() == before
    paths = _post(config, target)
    outcomes = [json.loads(line) for line in Path(paths["copy_delete_issues"]).read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    assert len(outcomes) == 2 and {r["status"] for r in outcomes} == {"moved_untagged"}
    assert not Path(paths["unidentified_shows"]).read_text(encoding="utf-8").strip()


def test_skipped_unidentified_has_no_catalog_row_but_is_reported(tmp_path, env, monkeypatch):
    config, target = env
    root = tmp_path / "source"
    source = root / "unknown"
    before = _media(source, "Mystery", "Original").read_bytes()
    monkeypatch.setattr(phase, "_extract_metadata_for_group", lambda c, g, m: _fake_metadata(g, unresolved=True))
    result = _run(config, root, target, _matcher("Artist"))
    assert not result["metadata_records"] and (source / "01.flac").read_bytes() == before
    assert not list(target.iterdir())
    paths = _post(config, target)
    assert str(source) in Path(paths["unidentified_shows"]).read_text(encoding="utf-8")
    report = Path(paths["copy_delete_issues"]).read_text(encoding="utf-8")
    assert '"status": "skipped"' in report and "unable to create show name" in report
    assert "unknown" not in Path(paths["bootlist_csv"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("child_unresolved", [False, True])
def test_independent_nested_child_precedes_parent_or_blocks_it(tmp_path, env, monkeypatch, child_unresolved):
    config, target = env
    config.rename_compliantly = False
    root = tmp_path / "source"
    parent = root / "Main Artist 2000-01-01 Venue"
    child = parent / "Opening Artist 2000-01-01 Venue"
    _media(parent, "Main Artist", parent.name)
    _media(child, "Opening Artist", child.name)
    monkeypatch.setattr(phase, "_extract_metadata_for_group",
                        lambda c, g, m: _fake_metadata(g, unresolved=child_unresolved and g["main_dir_name"].startswith("Opening")))
    result = _run(config, root, target, _matcher("Main Artist", "Opening Artist"))
    if child_unresolved:
        assert parent.is_dir() and child.is_dir() and not list(target.iterdir())
        assert not result["metadata_records"]
        assert any("ancestor retained" in row["reason"] for row in result["copy_delete_outcomes"])
    else:
        assert not parent.exists() and len(result["metadata_records"]) == 2
        assert (target / parent.name / "01.flac").is_file()
        assert (target / child.name / "01.flac").is_file()
        assert not (target / parent.name / child.name).exists()
        assert not any(row["status"] == "skipped" for row in result["copy_delete_outcomes"])


@pytest.mark.parametrize("parent,child", [
    ("R.E.M. 2008-07-27 Paleo Festival Nyon, Switzerland", "Work Samples"),
    ("Railroad Earth 2011-01-23 Historic Rialto Theatre Tucson, AZ", "GAT_2011-01-23_EndOfSet"),
    ("Rolling Stones - Look What We Have Done", "more mono version"),
    ("Rolling Stones - L'Affaire De Bruxelles", "Bonus - KRW transfer"),
])
def test_named_supplements_attach_to_actual_audio_owner(tmp_path, env, parent, child):
    config, _ = env
    root = tmp_path / "source"
    show = root / parent
    f1 = _media(show, "Artist", parent)
    f2 = _media(show / child, "Artist", parent)
    config.current_search_path = str(root)
    config.logs.start_search_path(str(root), 1, log_token="1")
    Path(config.logs.paths.complete_paths).write_text(f"{f1}\n{f2}\n", encoding="utf-8")
    groups = phase._build_groups_from_search_path(config, str(root))
    assert len(groups) == 1
    assert groups[0]["main_dir_path"] == str(show)
    assert groups[0]["music_file_count"] == 2
