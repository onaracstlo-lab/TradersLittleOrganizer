"""Review H1–H3, M1–M5 and L1–L3: real resolver/CLI and transfer regressions."""
from types import SimpleNamespace
import os
import shutil
import subprocess
import sys

import pytest
from tests.event_fixture import fixture_vocabulary, write_event_fixture
from mutagen.flac import FLAC

from tlo_event_detector import ResolvedShow, detect_event
from tlo_phase23_v2 import _apply_resolved_event, _format_show_metadata_log_lines
from tlo_inventory_update import _metadata_to_record_dict, _record_namespace_from_dict
from tlo_postprocess import _setlist_base_from_record, _generated_missing_setlist_text
from tlo_tag_lib import _base_album_for_record, _fallback_meta_log_entry
from tlo_setlist_metadata_lookup import extract_setlist_venue_location
from tlo_show_descriptor import extract_fallback_descriptor
from tests.behavior.test_build757_event_integration import record, header
from tests.behavior.test_build700_venue_punctuation_idempotency import _prepare_db, ROOT, FLAC_FIXTURE
from tests._city_fixture import city_db

pytestmark = pytest.mark.behavior
OPT_IN = SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary())


@pytest.mark.parametrize("song", ["Woodstock", "Memorial Day", "Thanksgiving Benefit", "River Festival"])
@pytest.mark.parametrize("blank", ["", "\n"])
def test_unnumbered_songs_after_place_not_events(tmp_path, song, blank):
    rec = record(tmp_path)
    before = rec.show_name
    header(tmp_path, rec, f"Artist: {rec.artist}\nDate: {rec.date}\nVenue: {rec.venue}\nLocation: {rec.location}\n{blank}First Song\n{song}\nOther Song\n")
    _apply_resolved_event(rec, OPT_IN)
    assert rec.show_name == before and not rec.event and not rec.evidence.get("event")


@pytest.mark.parametrize("title", ["Woodstock", "Memorial Day", "Thanksgiving Benefit", "Dark Star Orchestra - Tribute to the Grateful Dead", "In memory of Jerry Garcia"])
def test_weak_or_dedication_unlabelled_title_rejected(tmp_path, title):
    artist = "Dark Star Orchestra"
    show = ResolvedShow(artist, "2025-01-01", "Great Hall", "Lexington, KY")
    path = tmp_path / "info.txt"
    path.write_text(f"{artist}\n{title}\n2025-01-01\nGreat Hall\nLexington, KY\n01. Song\n", encoding="utf-8")
    assert not detect_event(show, setlist_files=(str(path),), vocabulary=fixture_vocabulary()).candidate


@pytest.mark.parametrize("venue", ["Veterans Memorial Coliseum", "Onondaga County War Memorial", "Asbury Park Convention Hall", "Festival Pier", "Henry J Kaiser Convention Center", "Horton Open Air Festival"])
def test_venue_never_competes_with_real_event(tmp_path, venue):
    rec = record(tmp_path, venue=venue)
    header(tmp_path, rec, "Event: Rex Foundation Benefit\n01. Song\n")
    _apply_resolved_event(rec, OPT_IN)
    assert rec.event == "Rex Foundation Benefit" and rec.venue == venue


@pytest.mark.parametrize("title", ["フジロック Festival", "東京 Festival", "Live", "Live Concert", "Summer Tour", "Summer Tours", "Touring Festival"])
def test_no_lossy_or_generic_event(tmp_path, title):
    rec = record(tmp_path)
    header(tmp_path, rec, f"Event: {title}\n01. Song\n")
    _apply_resolved_event(rec, OPT_IN)
    assert not rec.event


@pytest.mark.parametrize("title", ["Live Aid", "Live 8", "Festival de Montréal"])
def test_actual_named_events_and_latin_accents(tmp_path, title):
    rec = record(tmp_path)
    header(tmp_path, rec, f"Event: {title}\n01. Song\n")
    _apply_resolved_event(rec, OPT_IN)
    assert rec.event


def test_update_paths_keep_event_descriptor_and_evidence(tmp_path):
    rec = record(tmp_path)
    header(tmp_path, rec, "Event: All Good Music Festival; Day 2\n01. Song\n")
    _apply_resolved_event(rec, OPT_IN)
    rec.descriptor_source = "test-source"
    data = _metadata_to_record_dict(rec)
    restored = _record_namespace_from_dict(data)
    assert restored.event == rec.event == "All Good Music Festival; Day 2"
    assert restored.descriptor_source == rec.descriptor_source
    assert restored.show_name == rec.show_name
    assert _base_album_for_record(SimpleNamespace(compliant=False), restored) == _base_album_for_record(SimpleNamespace(compliant=False), rec)
    assert "Event: " + rec.event in _generated_missing_setlist_text(data)
    assert _setlist_base_from_record(data) == _setlist_base_from_record(_metadata_to_record_dict(rec))
    assert "EVENT: " + rec.event in _fallback_meta_log_entry(restored)
    assert any(line.startswith("EVIDENCE_EVENT:") for line in _format_show_metadata_log_lines(restored, []))
    assert any(line.startswith("EVENT_ADD:") for line in restored.observations)


@pytest.mark.parametrize("title", ["Jazz Fest - Day 2", "Farm Aid - 30th Anniversary", "All Good Music Festival; Day 2", "Bonnaroo; Which Stage"])
def test_punctuation_and_existing_identity_preserved_with_conflict(tmp_path, title):
    rec = record(tmp_path)
    header(tmp_path, rec, f"Event: {title}\n01. Song\n")
    _apply_resolved_event(rec, OPT_IN)
    expected = rec.show_name
    assert rec.event == title
    again = record(tmp_path)
    again.main_dir_name = expected
    header(tmp_path, again, "Event: Other Festival\n01. Song\n")
    _apply_resolved_event(again, SimpleNamespace(event_vocabulary=fixture_vocabulary()))
    assert (again.event, again.show_name) == (title, expected)


@pytest.mark.parametrize("label,title", [("Title", "Europe Tour Rehearsals"), ("Program", "The Tour Diaries Radio Special")])
def test_tour_named_compilation_descriptor_preserved(tmp_path, label, title):
    path = tmp_path / "info.txt"
    path.write_text(f"{label}: {title}\n01. Song\n", encoding="utf-8")
    assert extract_fallback_descriptor(setlist_file=str(path), artist="Various Artists").value == title


def test_catalog_confirmed_label_location_not_event_as_venue(tmp_path):
    city_db(tmp_path / "cities.sqlite", [("Newport", "RI", ()), ("Champaign", "IL", ())])
    from tests.venue_fixture import write_venue_catalog
    write_venue_catalog(tmp_path, "Memorial Stadium\n")
    p = tmp_path / "info.txt"
    p.write_text("Artist: Grateful Dead\nDate: 1985-01-01\nEvent: Farm Aid, Memorial Stadium, Champaign, IL\n01. Song\n", encoding="utf-8")
    result = extract_setlist_venue_location(str(p), str(tmp_path))
    assert result.location == "Champaign IL" and result.venue == "Memorial Stadium"
    p.write_text("Artist: Various Artists\nDate: 1985-01-01\nFestival: Newport Folk Festival, Newport, RI\n01. Song\n", encoding="utf-8")
    result = extract_setlist_venue_location(str(p), str(tmp_path))
    assert result.location == "Newport RI" and not result.venue


def test_evidence_only_default_and_path_length_guard(tmp_path):
    rec = record(tmp_path)
    header(tmp_path, rec, "Event: River Festival\n01. Song\n")
    before = rec.show_name
    _apply_resolved_event(rec, SimpleNamespace(event_vocabulary=fixture_vocabulary()))
    assert not rec.event and rec.show_name == before and rec.evidence["event"]
    rec.main_dir_path = str(tmp_path / ("a" * 220) / rec.main_dir_name)
    _apply_resolved_event(rec, OPT_IN)
    assert not rec.event and rec.show_name == before
    assert any("too long" in note for note in rec.observations)


@pytest.mark.parametrize("title,accepted", [("Bridge School Benefit", True), ("Jazz Fest - Day 2", True),
    ("All Good Music Festival; Day 2", True), ("Woodstock", False), ("Memorial Day", False),
    ("フジロック Festival", False)])
def test_four_real_cli_passes_preserve_folder_album_and_inventory(tmp_path, title, accepted):
    home = tmp_path / "home"
    home.mkdir()
    music = tmp_path / "music"
    music.mkdir()
    base = "Grateful Dead 1977-05-08 Barton Hall, Cornell University Ithaca, NY"
    folder = music / base
    folder.mkdir()
    heading = "Artist: Grateful Dead\nDate: 1977-05-08\nVenue: Barton Hall, Cornell University\nLocation: Ithaca, NY\n"
    content = heading + (f"Event: {title}\n01. Song\n" if accepted or "Festival" in title else f"\nFirst Song\n{title}\nOther Song\n")
    (folder / "info.txt").write_text(content, encoding="utf-8")
    shutil.copy2(FLAC_FIXTURE, folder / "01.flac")
    _prepare_db(home)
    write_event_fixture(home)
    city_db(home / "TLO_DBs" / "cities.sqlite", [("Ithaca", "NY", ())])
    from tlo_volume_label import resolve_volume_label
    actual_label = resolve_volume_label(str(music)).label
    search = f"[{actual_label or 'TLO_TEST_VOLUME'}] {music}"
    expected = base.replace("1977-05-08 ", "1977-05-08 " + title + " ", 1) if accepted else base
    for extra in [("--rename-compliantly", "--tag-during-inventory", "--add-identified-events"),
                  ("--rename-compliantly", "--tag-during-inventory", "--add-identified-events"),
                  ("--tag-during-inventory",), ()]:
        run = subprocess.run([sys.executable, str(ROOT / "tlo-gi.py"), "--TLOHome", str(home),
                              "--search-path", search, *extra], cwd=ROOT,
                             env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, text=True,
                             capture_output=True, timeout=80, check=False)
        assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
        files = list(music.rglob("01.flac"))
        assert len(files) == 1 and files[0].parent.name == expected
        assert FLAC(files[0])["album"] == [expected]
        assert (home / "bootlist.csv").read_text(encoding="utf-8").splitlines()[2].startswith(expected + "^")


def test_add_shows_preview_execution_and_search_agree(tmp_path):
    from inventory_parser_lib import Config
    from tlo_inventory_update import process_new_shows, read_bootlist
    from tlo_ux import preview_add_shows, format_preview
    from tlo_postprocess import setlist_filename_from_show_name

    home = tmp_path / "home"
    home.mkdir()
    _prepare_db(home)
    write_event_fixture(home)
    city_db(home / "TLO_DBs" / "cities.sqlite", [("Ithaca", "NY", ())])
    base = "Grateful Dead 1977-05-08 Barton Hall, Cornell University Ithaca, NY"
    expected = base.replace("1977-05-08 ", "1977-05-08 Jazz Fest - Day 2 ")
    folder = home / "readyForXfer" / base
    folder.mkdir(parents=True)
    shutil.copy2(FLAC_FIXTURE, folder / "01.flac")
    (folder / "info.txt").write_text("Artist: Grateful Dead\nDate: 1977-05-08\nVenue: Barton Hall, Cornell University\nLocation: Ithaca, NY\nEvent: Jazz Fest - Day 2\n01. Song\n", encoding="utf-8")
    config = Config(debug=False, silent=True, TLOHome=str(home), rename_compliantly=True,
                    add_identified_events=True, tag_during_inventory=True)
    preview = preview_add_shows(config, mode="new", search_path=str(folder.parent), check_duplicates=False)
    assert expected in format_preview(preview) and "EVENT_ADD: Jazz Fest - Day 2" in format_preview(preview)
    assert folder.is_dir() and not (home / "bootlist.csv").exists()
    result = process_new_shows(config, "[TEST] /music", check_duplicates=False, search_path=str(folder.parent))
    assert result["staged"] == 1, result
    staged = home / "staged" / expected
    assert staged.is_dir()
    assert FLAC(staged / "01.flac")["album"] == [expected]
    rows = read_bootlist(str(home))
    assert rows[0]["Show"] == expected
    name = setlist_filename_from_show_name(expected)
    assert (home / "setlists" / name).is_file()


def test_upgrade_existing_bootlist_identity_protected_before_mutation(tmp_path):
    from tlo_inventory_update import write_bootlist
    from tlo_storage_identities import stored_path
    from tlo_event_detector import event_component
    rec = record(tmp_path)
    rec.volume_label = "TEST"
    before = rec.show_name
    write_bootlist(str(tmp_path), [{"Show": before, "VolumePath": "[TEST] " + stored_path(str(tmp_path), "TEST", rec.main_dir_path)}])
    header(tmp_path, rec, "Event: River Festival\n01. Song\n")
    _apply_resolved_event(rec, SimpleNamespace(TLOHome=str(tmp_path), event_vocabulary=fixture_vocabulary(), add_identified_events=True))
    assert rec.show_name == before and not rec.event and rec.evidence["event"]
    assert any("existing inventory protected" in note for note in rec.observations)
    assert event_component("River Festival", before) == "River Festival"


def test_prior_event_from_tag_only_run_survives_missing_or_conflicting_setlist(tmp_path):
    from tlo_inventory_update import write_bootlist
    from tlo_storage_identities import stored_path
    rec = record(tmp_path)
    rec.volume_label = "TEST"
    expected = rec.show_name.replace(rec.date + " ", rec.date + " Jazz Fest - Day 2 ", 1)
    write_bootlist(str(tmp_path), [{"Show": expected, "VolumePath": "[TEST] " + stored_path(str(tmp_path), "TEST", rec.main_dir_path)}])
    config = SimpleNamespace(TLOHome=str(tmp_path), event_vocabulary=fixture_vocabulary(), add_identified_events=False)
    _apply_resolved_event(rec, config)
    assert (rec.show_name, rec.event) == (expected, "Jazz Fest - Day 2")
    again = record(tmp_path)
    again.volume_label = "TEST"
    header(tmp_path, again, "Event: Other Festival\n01. Song\n")
    _apply_resolved_event(again, config)
    assert (again.show_name, again.event) == (expected, "Jazz Fest - Day 2")


def test_labelled_geography_cannot_follow_track_or_supply_competing_cities(tmp_path):
    city_db(tmp_path / "cities.sqlite", [("Newport", "RI", ()), ("Champaign", "IL", ())])
    path = tmp_path / "info.txt"
    prefix = "Artist: Grateful Dead\nDate: 1985-01-01\n"
    for suffix in ("01. Song\nEvent: Farm Aid, Champaign, IL\n",
                   "Event: Farm Aid, Champaign, IL\nFestival: Newport Folk Festival, Newport, RI\n01. Song\n"):
        path.write_text(prefix + suffix, encoding="utf-8")
        assert not extract_setlist_venue_location(str(path), str(tmp_path)).location


@pytest.mark.parametrize("header_text", ["Tour: Individualist Tour 2019", "Tour: Fall Tour Soundcheck", "Individualist Tour 2019"])
def test_plain_tour_annotations_not_descriptors(tmp_path, header_text):
    path = tmp_path / "info.txt"
    path.write_text(header_text + "\n\n01. Song\n", encoding="utf-8")
    assert extract_fallback_descriptor(setlist_file=str(path), artist="Todd Rundgren") is None


def test_tour_named_soundcheck_filename_remains_descriptor(tmp_path):
    path = tmp_path / "Fall Tour 1985 Soundcheck.txt"
    path.write_text("01. Song\n", encoding="utf-8")
    result = extract_fallback_descriptor(setlist_file=str(path), artist="Various Artists")
    assert result.value == "Fall Tour Soundcheck" and result.source == "setlist-filename"
