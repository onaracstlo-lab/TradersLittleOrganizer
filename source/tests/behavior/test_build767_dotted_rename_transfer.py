"""Dotted trading leaves discard non-parenthesized technical tails only; failed moves are not new shows."""
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from inventory_parser_lib import Config
from logging_lib import setup_logging
from tests.venue_fixture import write_venue_catalog
from tlo_artist_db import ArtistMatcher
from tlo_bootlist_volume_policy import format_volume_path
from tlo_inventory_update import _build_single_folder_group, _metadata_to_record_dict
import tlo_inventory_update as updater
import tlo_corruption
from tlo_phase23_v2 import _extract_metadata_for_group
from tlo_rename_safety import safe_rename_target
from tlo_search_path_runner import run_search_path
from tlo_postprocess import postprocess_metadata_outputs

pytestmark = pytest.mark.behavior

ARTIST = "John Lee Hooker"
DATE = "1985-03-30"
NOTE = "sbd.gen2.davmar77.flac1648"
LEAF = f"{ARTIST} {DATE} The Stone.SF,CA.{NOTE}"
EXPECTED = f"{ARTIST} {DATE} The Stone San Francisco, CA"
MEDIA = Path(__file__).resolve().parents[1] / "fixtures" / "build543_silence.flac"


@pytest.fixture
def fixture(tmp_path):
    home = tmp_path / "home"
    db_dir = home / "TLO_DBs"
    write_venue_catalog(db_dir, "The Stone")
    source = tmp_path / "incoming"
    folder = source / LEAF
    folder.mkdir(parents=True)
    target = tmp_path / "target"
    target.mkdir()
    shutil.copyfile(MEDIA, folder / "01.flac")
    matcher = ArtistMatcher(db_path="")
    matcher.exact_map[ARTIST.casefold()] = {ARTIST}
    matcher.master_aliases[ARTIST] = [ARTIST]
    matcher.master_norms[ARTIST] = {"johnleehooker"}
    config = Config(False, True, str(home), rename_compliantly=True)
    setup_logging(config)
    yield config, matcher, source, folder, target
    config.logs._close_scope_handlers()


@pytest.mark.parametrize("header", ["", "The Stone\nSan Francisco, CA", "The Stone SF ,CA"])
def test_dotted_trading_path_drops_extraneous_note_and_preserves_place(fixture, header):
    config, matcher, _, folder, _ = fixture
    if header:
        (folder / "info.txt").write_text(f"{ARTIST}\n{DATE}\n{header}\n\n01 Song\n", encoding="utf-8")
    record, _, issues = _extract_metadata_for_group(config, _build_single_folder_group(config, str(folder)), matcher)
    assert not issues
    assert (record.venue, record.city, record.region, record.location) == (
        "The Stone", "San Francisco", "CA", "San Francisco, CA")
    assert record.show_name == EXPECTED
    assert safe_rename_target(LEAF, record.show_name, artist=ARTIST, date=DATE) == (EXPECTED, "")


@pytest.mark.parametrize("candidate", [
    EXPECTED.replace("San Francisco", "San Diego"),
    EXPECTED.replace("The Stone", "The Other Stone").replace("Stone", "Club"),
    EXPECTED.replace(DATE, "1985-03-31"),
])
def test_rename_guard_still_refuses_lost_or_changed_identity(candidate):
    assert not safe_rename_target(LEAF, candidate, artist=ARTIST, date=DATE)[0]


def test_conflicting_place_cannot_authorize_dotted_rewrite(fixture):
    config, matcher, _, folder, _ = fixture
    (folder / "info.txt").write_text(f"{ARTIST}\n{DATE}\nAnother Venue\nLos Angeles, CA\n\n01 Song\n", encoding="utf-8")
    record, _, _ = _extract_metadata_for_group(config, _build_single_folder_group(config, str(folder)), matcher)
    assert "Los Angeles" in record.location
    assert not safe_rename_target(LEAF, record.show_name, artist=ARTIST, date=DATE)[0]


@pytest.mark.parametrize("transfer", [False, True])
def test_real_inventory_rename_and_copy_delete(fixture, transfer):
    from mutagen.flac import FLAC
    config, matcher, source, folder, target = fixture
    (folder / "info.txt").write_text(f"{ARTIST}\n{DATE}\nThe Stone\nSan Francisco, CA\n\n01 Song\n", encoding="utf-8")
    if transfer:
        config.tag_copy_and_delete_path = str(target)
    result = run_search_path(config, str(source), "", 1, volume_label="TEST", log_token="1",
                             artist_matcher=matcher)
    actual = (target if transfer else source) / EXPECTED
    assert not folder.exists()
    assert actual.is_dir()
    assert len(result["metadata_records"]) == 1
    record = result["metadata_records"][0]
    assert record.main_dir_path == str(actual)
    assert record.show_name == EXPECTED
    if transfer:
        assert FLAC(actual / "01.flac")["album"] == [EXPECTED]
    assert "renamed=1 skipped=0" in (Path(config.TLOHome) / "logs" / "tags1.txt").read_text(encoding="utf-8")
    config.current_metadata_records = result["metadata_records"]
    config.current_metadata_records_ready = True
    config.current_run_log_tokens = ["1"]
    config.inventory_path_actions = [{"volume": "TEST", "action": "new",
                                      "path": str(target if transfer else source),
                                      "copy_mode": "copy-delete" if transfer else "",
                                      "copy_destination": str(target) if transfer else ""}]
    postprocess_metadata_outputs(config)
    rows = updater.read_bootlist(config.TLOHome)
    assert len(rows) == 1 and rows[0]["Show"] == EXPECTED
    assert rows[0]["VolumePath"] == format_volume_path("TEST", str(actual))


def test_safety_skipped_copy_delete_does_not_inventory_unmoved_source(fixture, monkeypatch):
    config, matcher, source, folder, target = fixture
    config.tag_copy_and_delete_path = str(target)
    monkeypatch.setattr(tlo_corruption, "handle_group_corruption",
                        lambda *a, **k: SimpleNamespace(unverifiable=True, show_removed=False))
    result = run_search_path(config, str(source), "", 1, volume_label="TEST", log_token="1",
                             artist_matcher=matcher)
    assert folder.is_dir() and not list(target.iterdir())
    assert not result["metadata_records"]
    logs = Path(config.TLOHome) / "logs"
    assert "COPY_DELETE_FAILED_NOT_INVENTORIED" in (logs / "conf1.log").read_text(encoding="utf-8")
    assert LEAF not in (logs / "meta1.log").read_text(encoding="utf-8")
    config.current_metadata_records = result["metadata_records"]
    config.current_metadata_records_ready = True
    config.current_run_log_tokens = ["1"]
    config.inventory_path_actions = [{"volume": "TEST", "action": "new", "path": str(target),
                                      "copy_mode": "copy-delete", "copy_destination": str(target)}]
    # An unrelated existing row must remain, even when no transfer succeeds.
    existing = {"Show": "Existing Show", "VolumePath": format_volume_path("TEST", str(target / "Existing Show"))}
    updater.write_bootlist(config.TLOHome, [existing])
    postprocess_metadata_outputs(config)
    assert updater.read_bootlist(config.TLOHome) == [existing]
    assert not list((Path(config.TLOHome) / "setlists").glob("*.txt"))


def test_copy_delete_conflicting_batch_not_inventoried(fixture):
    config, matcher, source, folder, target = fixture
    config.tag_copy_and_delete_path = str(target)
    # Two folders resolve to the same Show; different FLAC basenames and
    # unknown track evidence leave the relationship unresolved.
    other = source / EXPECTED
    other.mkdir()
    (other / "99.flac").write_bytes(b"unverified other recording")
    result = run_search_path(config, str(source), "", 1, volume_label="TEST", log_token="1",
                             artist_matcher=matcher)
    assert folder.is_dir() and other.is_dir() and not list(target.iterdir())
    assert not result["metadata_records"]


def test_add_new_shows_uses_actual_canonical_staged_folder(fixture, monkeypatch):
    config, matcher, source, folder, _ = fixture
    # Keep the exercise independent of the external artist master.
    monkeypatch.setattr(updater, "prepare_updater_config", lambda c: c)
    monkeypatch.setattr(updater, "load_artist_matcher", lambda c: matcher)
    result = updater.process_new_shows(config, "[TEST]", False, str(source))
    assert result["staged"] == 1 and result["errors"] == 0, result
    actual = Path(config.TLOHome) / "staged" / EXPECTED
    assert not folder.exists() and actual.is_dir()
    rows = updater.read_bootlist(config.TLOHome)
    assert rows[0]["Show"] == EXPECTED and rows[0]["VolumePath"].endswith(EXPECTED)


def test_add_new_shows_rename_helper_preserves_setlist_path(fixture):
    config, matcher, _, folder, _ = fixture
    (folder / "info.txt").write_text(f"{ARTIST}\n{DATE}\nThe Stone\nSan Francisco, CA\n\n01 Song\n", encoding="utf-8")
    record, _, _ = _extract_metadata_for_group(config, _build_single_folder_group(config, str(folder)), matcher)
    row = _metadata_to_record_dict(record)
    new = updater._rename_add_shows_folder_compliantly(config, str(folder), row)
    assert Path(new).name == EXPECTED
    assert row["setlist_file"] == str(Path(new) / "info.txt")


@pytest.mark.parametrize("suffix", ["(sbd.gen2.davmar77.flac1648)", "(24-48) (late)", "(original source 1234)"])
def test_real_parentheticals_are_preserved(fixture, suffix):
    config, matcher, _, folder, _ = fixture
    renamed = folder.with_name(folder.name + " " + suffix)
    folder.rename(renamed)
    record, _, issues = _extract_metadata_for_group(config, _build_single_folder_group(config, str(renamed)), matcher)
    assert not issues
    assert suffix in record.show_name
    assert safe_rename_target(renamed.name, record.show_name, artist=ARTIST, date=DATE)[0]
    assert not safe_rename_target(renamed.name, EXPECTED, artist=ARTIST, date=DATE)[0]


def test_unrecognized_nontechnical_tail_not_discarded_by_guard():
    assert not safe_rename_target(LEAF.replace(NOTE, "special.show.1234.flac1648"),
                                  EXPECTED, artist=ARTIST, date=DATE)[0]
