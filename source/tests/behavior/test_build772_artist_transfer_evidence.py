"""Regression coverage for weak artist identity and verified spaced aliases."""
from pathlib import Path

import pytest

import tlo_phase23_v2 as phase
from tlo_artist_db import load_artist_matcher, lookup_artist_master_with_status
from tlo_inventory_update import _build_single_folder_group
from tlo_rename_safety import safe_rename_target
from inventory_parser_lib import Config
from logging_lib import setup_logging
from tests.behavior.test_build771_copy_delete_identity import _matcher, _media, _run, _post

pytestmark = pytest.mark.behavior
ROOT = Path(__file__).resolve().parents[2]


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


@pytest.mark.parametrize("alias,master", [
    ("CRB", "Chris Robinson Brotherhood"),
    ("JRAD", "Joe Russo's Almost Dead"),
])
def test_verified_spaced_alias_expands_on_real_transfer(tmp_path, env, alias, master):
    config, target = env
    matcher = _matcher(master)
    matcher.exact_map[alias.casefold()] = {master}
    matcher.master_aliases[master].append(alias)
    root = tmp_path / "source"
    leaf = f"{alias} 2015-12-09"
    show = root / leaf
    _media(show, alias, leaf)
    (show / "info.txt").write_text(f"{alias}\n2015-12-09\n\n01 Song\n", encoding="utf-8")
    result = _run(config, root, target, matcher)
    assert len(result["metadata_records"]) == 1
    record = result["metadata_records"][0]
    assert record.artist == master and record.verified_rename_prefix == alias
    assert (target / f"{master} 2015-12-09" / "01.flac").exists()
    assert not show.exists()
    # Proven alias is no excuse to lose a distinct source note or date.
    assert not safe_rename_target(leaf + " (SBD)", record.show_name, artist=master,
                                  date="2015-12-09", verified_prefix=alias)[0]
    assert not safe_rename_target(leaf, f"{master} 2015-12-10", artist=master,
                                  date="2015-12-10", verified_prefix=alias)[0]


@pytest.mark.parametrize("leaf,raw", [
    ("01 - the golden unplugged album", "01"),
    ("01-Intro - May 21 & 27, 1978 US", "01-Intro"),
    ("01-Setting 1976-12-13 (Disc 1)", "01-Setting"),
    ("02-Monitor Check 1976-12-02 (Disc1)", "02-Monitor Check"),
    ("DAC008 xxxx-xx-xx Sumet Barnett Recording Studios Dallas, TX", "DAC008"),
    ("FLAC - Unsurpassed Masters Vol. 3 (1968-69)", "FLAC"),
    ("Vol. 6 (1977-79) - Unsurpassed Masters Vol. 6 (1977-79)", "Vol. 6 (1977-79)"),
])
def test_unmatched_source_identity_is_retained_unidentified(tmp_path, env, leaf, raw):
    config, target = env
    root = tmp_path / "abc-x-y-z"
    show = root / leaf
    f = _media(show, raw, leaf)
    before = f.read_bytes()
    result = _run(config, root, target, _matcher("ABC", "Rolling Stones"))
    assert not result["metadata_records"]
    assert f.read_bytes() == before and not list(target.iterdir())
    paths = _post(config, target)
    assert str(show) in Path(paths["unidentified_shows"]).read_text(encoding="utf-8")
    assert result["copy_delete_outcomes"][0]["unidentified"]


@pytest.mark.parametrize("header", [
    'ROLLING STONES - Unsurpassed Masters Vol. 3',
    'THE ROLLING STONES - "Black Limousine"',
    'ROLLING STONES Unsurpassed Masters Vol. 3',
    'Artist: Rolling Stones',
    'ROLLING STONES',
])
def test_rolling_stones_header_rescues_format_only_artist(tmp_path, env, header):
    config, target = env
    root = tmp_path / "source"
    show = root / "FLAC - Unsurpassed Masters Vol. 3 (1968-69)"
    _media(show, "FLAC", show.name)
    (show / "NOTES.txt").write_text(header + "\nUnsurpassed Masters Vol. 3\n\n01 Song\n02 Other Song\n", encoding="utf-8")
    result = _run(config, root, target, _matcher("Rolling Stones"))
    assert len(result["metadata_records"]) == 1
    record = result["metadata_records"][0]
    assert record.artist == "Rolling Stones"
    assert "Unsurpassed Masters" in record.show_name
    assert (target / "Rolling Stones - Unsurpassed Masters Vol. 3 (1968-69)" / "01.flac").is_file()
    assert not safe_rename_target(show.name, "Rolling Stones - Unsurpassed Masters Vol. 3",
                                  artist="Rolling Stones", verified_prefix="FLAC")[0]


@pytest.mark.parametrize("body", [
    'Transfer notes mention Rolling Stones as an influence.\n01 Song\n02 Song',
    'ROLLING STONES with The Other Band\n01 Song\n02 Song',
    'ROLLING STONES - recording\nTHE OTHER BAND - recording\n01 Song\n02 Song',
    '01 Track One\n02 Track Two\nROLLING STONES - unrelated notes',
])
def test_artist_header_rescue_rejects_prose_tracklist_and_conflicting_artists(tmp_path, body):
    setlist = tmp_path / "NOTES.txt"
    setlist.write_text(body, encoding="utf-8")
    matcher = _matcher("Rolling Stones", "The Other Band")
    assert not phase._unique_setlist_artist_header_prefix(str(setlist), matcher)


def test_verified_setlist_name_can_rescue_numeric_artist(tmp_path, env):
    config, _ = env
    show = tmp_path / "01 - the golden unplugged album"
    _media(show, "01", "Unknown")
    (show / "Radiohead - the golden unplugged album.txt").write_text("01 Song\n02 Song\n", encoding="utf-8")
    group = _build_single_folder_group(config, str(show))
    record, _, _ = phase._extract_metadata_for_group(config, group, _matcher("Radiohead"))
    assert record.artist == "Radiohead"


@pytest.mark.requires_reference_db("artists.sqlite")
def test_real_catalog_alias_lookup_and_spaced_rename(tmp_path, env):
    config, _ = env
    config.artist_sqlite_db_file = str(ROOT / "TLO_DBs" / "artists.sqlite")
    matcher = load_artist_matcher(config)
    assert lookup_artist_master_with_status("CRB", matcher) == ("matched", ["Chris Robinson Brotherhood"])
    # Do not bake a mutable master database's omitted alias into a test.
    # Verify the real master independently, then add the user's confirmed alias
    # to the in-memory fixture to exercise the normal matching/renaming workflow.
    assert lookup_artist_master_with_status("Joe Russo's Almost Dead", matcher)[0] == "matched"
    for alias, master in (("CRB", "Chris Robinson Brotherhood"), ("JRAD", "Joe Russo's Almost Dead")):
        matcher.exact_map[alias.casefold()] = {master}
        matcher.master_aliases[master].append(alias)
        show = tmp_path / f"{alias} 2015-12-09"
        _media(show, alias, show.name)
        (show / "info.txt").write_text(f"{alias}\n2015-12-09\n\n01 Song\n", encoding="utf-8")
        record, _, _ = phase._extract_metadata_for_group(config, _build_single_folder_group(config, str(show)), matcher)
        assert record.artist == master and record.verified_rename_prefix == alias


def test_genuine_unlisted_artist_with_independent_setlist_is_not_blocked(tmp_path, env):
    config, target = env
    root = tmp_path / "source"
    artist = "Unlisted Jazz Quartet"
    leaf = artist + " 2015-12-09 Test Hall Boston, MA"
    show = root / leaf
    _media(show, artist, leaf)
    (show / "info.txt").write_text(
        f"{artist}\nTest Hall\nBoston, MA\n2015-12-09\n\n01 Song\n02 Other Song\n",
        encoding="utf-8",
    )
    result = _run(config, root, target, _matcher("Rolling Stones"))
    assert len(result["metadata_records"]) == 1
    assert result["metadata_records"][0].artist == artist
    assert not show.exists()


def test_ambiguous_alias_cannot_authorize_transfer(tmp_path, env):
    config, target = env
    root = tmp_path / "source"
    show = root / "CRB 2015-12-09"
    audio = _media(show, "CRB", show.name)
    original = audio.read_bytes()
    matcher = _matcher("Chris Robinson Brotherhood", "Other Artist")
    matcher.exact_map["crb"] = {"Chris Robinson Brotherhood", "Other Artist"}
    result = _run(config, root, target, matcher)
    assert not result["metadata_records"]
    assert audio.read_bytes() == original
    assert not list(target.iterdir())
