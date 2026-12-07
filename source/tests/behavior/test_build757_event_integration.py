"""Post-resolution event evidence and regression guardrails."""
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest
from tests.event_fixture import fixture_vocabulary

from tlo_event_detector import ResolvedShow, detect_event
from tlo_models import ShowMetadata
from tlo_phase23_v2 import _apply_resolved_event, _format_show_metadata_log_lines
from tlo_postprocess import _metadata_record_to_postprocess_dict, _setlist_base_from_record
from tlo_setlist_metadata_lookup import extract_setlist_venue_location
from tlo_tag_lib import _base_album_for_record

pytestmark = pytest.mark.behavior


def record(tmp_path, artist="Todd Rundgren", date="2019-06-23",
           venue="House of Blues", location="Dallas, TX", suffix=""):
    leaf = " ".join([artist, date, venue, location, suffix]).strip()
    return ShowMetadata(1, leaf, str(tmp_path / leaf), "", 1,
                        artist=artist, date=date, venue=venue, location=location,
                        parentheticals=suffix, show_name=leaf)


def header(tmp_path, rec, text):
    path = tmp_path / "info.txt"
    path.write_text(text, encoding="utf-8")
    rec.setlist_file = str(path)


@pytest.mark.parametrize("label", ["", "Event: ", "Festival: ", "Tour: "])
@pytest.mark.parametrize("tour", ["Individualist Tour 2019", "Touring Festival", "Summer Tours"])
def test_no_tour_extraction(tmp_path, label, tour):
    rec = record(tmp_path)
    before = rec.show_name
    header(tmp_path, rec, f"Todd Rundgren\n2019-06-23\n{label}{tour}\nHouse of Blues\nDallas, TX\nFloor, 60' from stage, slightly right of center\n01. Song\n")
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert rec.show_name == before
    assert not rec.event and not rec.evidence.get("event")
    assert (rec.artist, rec.date, rec.venue, rec.location) == ("Todd Rundgren", "2019-06-23", "House of Blues", "Dallas, TX")


def test_recording_positions_are_not_geography(tmp_path):
    rec = record(tmp_path)
    header(tmp_path, rec, "Artist: Todd Rundgren\nDate: 2019-06-23\nVenue: House of Blues\nCity: Floor, 60' from stage, slightly right of center\nLocation: 60 feet from stage, TX\n01. Song\n")
    result = extract_setlist_venue_location(rec.setlist_file, str(tmp_path))
    assert not result.city and not result.location
    assert result.venue == "House of Blues"


@pytest.mark.parametrize("artist,date,venue,location,suffix", [
    ("Todd Rundgren", "2018-09-20", "Austin City Limits", "Austin, TX", "(3TEN ACL Live aud mk4 16-44.1)"),
    ("R.E.M.", "1986-10-31", "Patrick Gymnasium, University of Vermont", "Burlington, VT", "(AUD) (@ Roy L. Patrick Memorial Gym)"),
])
def test_technical_parentheticals(tmp_path, artist, date, venue, location, suffix):
    rec = record(tmp_path, artist, date, venue, location, suffix)
    before = rec.show_name
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert not rec.event and rec.show_name == before


def test_horton_keeps_location_and_suffix(tmp_path):
    rec = record(tmp_path, "Rory Gallagher", "1978-07-04", "Horton Open Air Festival", "Horton, Norway", "(78m)")
    rec.main_dir_name = "Rory Gallagher 1978-07-04 Horton Open Air Festival AUD(78m)Horton, Norway"
    before = rec.show_name
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert rec.event == "Horton Open Air Festival"
    assert rec.location == "Horton, Norway"
    assert rec.show_name == before


def test_benefit_compilation_keeps_artist_and_suffix(tmp_path):
    rec = record(tmp_path, "Benefit", "2010-10-24", "Shoreline Amphitheater", "Mountain View, CA", "(24) (mtx) (late) (early)")
    header(tmp_path, rec, "Bridge School Benefit\nOct 24, 2010\nShoreline Amphitheater\nMountain View, CA\n01. Song\n")
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert rec.event == "Bridge School Benefit"
    assert rec.artist == "Benefit"
    assert rec.show_name == "Benefit 2010-10-24 Bridge School Benefit Shoreline Amphitheater Mountain View, CA (24) (mtx) (late) (early)"
    assert any(line == "EVENT: Bridge School Benefit" for line in _format_show_metadata_log_lines(rec, []))
    assert "BridgeSchoolBenefit" in _setlist_base_from_record(_metadata_record_to_postprocess_dict(rec))
    assert "Bridge School Benefit" in _base_album_for_record(SimpleNamespace(compliant=False), rec)


def test_competing_candidates_never_change_name(tmp_path):
    rec = record(tmp_path)
    before = rec.show_name
    header(tmp_path, rec, "Event: River Festival\nEvent: Valley Festival\n01. Song\n")
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert not rec.event and rec.show_name == before
    assert len(rec.evidence["event"]) == 2
    assert not rec.show_in_conflict  # core metadata conflict state unchanged


@pytest.mark.parametrize("attr,value", [("album_name", "Festival compilation"),
                                         ("descriptor", "Festival anthology"),
                                         ("show_in_conflict", True),
                                         ("date", "xxxx-xx-xx")])
def test_existing_album_compilation_or_conflict_untouched(tmp_path, attr, value):
    rec = record(tmp_path)
    setattr(rec, attr, value)
    header(tmp_path, rec, "Event: River Festival\n01. Song\n")
    before = rec.show_name
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert not rec.event and rec.show_name == before
    assert getattr(rec, attr) == value


def test_resolved_inputs_immutable_and_tracks_ignored(tmp_path):
    frozen = ResolvedShow("Artist", "2000-01-01", "Venue", "City, TX")
    with pytest.raises(FrozenInstanceError):
        frozen.location = "Other"
    path = tmp_path / "info.txt"
    path.write_text("Artist\n2000-01-01\nVenue\nCity, TX\n01. Song\nEvent: Fake Festival\n", encoding="utf-8")
    assert not detect_event(frozen, setlist_files=(str(path),), vocabulary=fixture_vocabulary()).candidate


def test_missing_geo_does_not_trigger_rename(tmp_path):
    rec = record(tmp_path, location="")
    header(tmp_path, rec, "Event: River Festival\n01. Song\n")
    before = rec.show_name
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert not rec.event and rec.show_name == before
    assert rec.evidence["event"]


@pytest.mark.parametrize("artist,date,venue,location,event,leaf_suffix,extra", [
    ("Todd Rundgren", "2019-06-23", "House of Blues", "Dallas, TX", "", "", "Individualist Tour 2019\nFloor, 60' from stage, slightly right of center"),
    ("Benefit", "2010-10-24", "Shoreline Amphitheater", "Mountain View, CA", "Bridge School Benefit", "", "Event: Bridge School Benefit"),
    ("Various Artists", "2025-06-01", "Great Hall", "Lexington, KY", "River Festival", "", "Event: River Festival"),
    ("Todd Rundgren", "2018-09-20", "Austin City Limits", "Austin, TX", "", " (3TEN ACL Live aud mk4 16-44.1)", ""),
    ("R.E.M.", "1986-10-31", "Patrick Gymnasium, University of Vermont", "Burlington, VT", "", " (AUD) (@ Roy L. Patrick Memorial Gym)", ""),
    ("Rory Gallagher", "1978-07-04", "Horton Open Air Festival", "Horton, Norway", "Horton Open Air Festival", "", ""),
])
def test_normal_pipeline_with_real_sqlite_fixture(tmp_path, artist, date, venue, location, event, leaf_suffix, extra):
    from tests.behavior.test_build589_setlist_folder_artist_agreement import _config, _group
    from tests.venue_fixture import write_venue_catalog
    from tests._city_fixture import city_db
    from tlo_artist_db import ArtistMatcher
    from tlo_phase23_v2 import _extract_metadata_for_group
    from tlo_rename_safety import safe_rename_target

    matcher = ArtistMatcher(db_path="", exact_map={artist.casefold(): {artist}},
                            master_aliases={artist: [artist]}, master_norms={artist: {artist.casefold()}})
    write_venue_catalog(tmp_path, venue + "\n")
    city, region = location.split(", ")
    city_db(tmp_path / "cities.sqlite", [(city, region, ())])
    leaf = f"{artist} {date} {venue} {location}{leaf_suffix}"
    if artist == "Rory Gallagher":
        leaf = f"{artist} {date} {venue} AUD(78m){location}"
    text = f"Artist: {artist}\nDate: {date}\nVenue: {venue}\nLocation: {location}\n{extra}\n01. Song\n"
    config = _config(tmp_path)
    config.add_identified_events = True
    config.event_vocabulary = fixture_vocabulary()
    result, _, unresolved = _extract_metadata_for_group(config, _group(tmp_path, leaf, text), matcher)
    assert (result.artist, result.date, result.venue, result.location, result.event) == (artist, date, venue, location, event)
    assert not unresolved
    if leaf_suffix:
        assert result.show_name.endswith(leaf_suffix)
    if artist == "Rory Gallagher":
        assert result.show_name.endswith("Horton, Norway (AUD) (78m)")
        assert safe_rename_target(leaf, result.show_name, artist=artist, date=date)[0] == result.show_name
    if event and event != venue:
        assert result.show_name.count(event) == 1
        assert safe_rename_target(leaf, result.show_name, artist=artist, date=date)[0] == result.show_name


def test_nested_recording_note_not_event(tmp_path):
    rec = record(tmp_path, suffix="(AUD (River Festival))")
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert not rec.event


def test_unknown_date_compilation_descriptor_is_preserved(tmp_path):
    from tlo_show_descriptor import extract_fallback_descriptor

    path = tmp_path / "info.txt"
    path.write_text("Event: Individualist Tour 2019\nCollection: Festival Compilation\n01. Song\n", encoding="utf-8")
    result = extract_fallback_descriptor(setlist_file=str(path), artist="Various Artists")
    assert result.value == "Festival Compilation"


def test_unresolved_compilation_keeps_candidate_as_evidence_only(tmp_path):
    rec = record(tmp_path, artist="", date="2010-10-24", venue="Shoreline Amphitheater", location="Mountain View, CA")
    rec.show_name = ""
    header(tmp_path, rec, "Bridge School Benefit\n2010-10-24\n01. Song\n")
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert not rec.artist and not rec.show_name and not rec.event
    assert rec.evidence["event"][0].value == "Bridge School Benefit"


def test_mismatched_setlist_explicit_date_cannot_add_event(tmp_path):
    rec = record(tmp_path)
    header(tmp_path, rec, "Event: River Festival\nDate: 2018-06-23\n01. Song\n")
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert not rec.event


def test_embedded_recording_duration_is_losslessly_preserved(tmp_path):
    from tlo_phase23_v2 import _protect_embedded_recording_duration
    from tlo_rename_safety import safe_rename_target

    rec = record(tmp_path, "Rory Gallagher", "1978-07-04", "Horton Open Air Festival", "Horton, Norway")
    rec.main_dir_name = "Rory Gallagher 1978-07-04 Horton Open Air Festival AUD(78m)Horton, Norway"
    _protect_embedded_recording_duration(rec)
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert rec.show_name == "Rory Gallagher 1978-07-04 Horton Open Air Festival Horton, Norway (AUD) (78m)"
    assert safe_rename_target(rec.main_dir_name, rec.show_name, artist=rec.artist, date=rec.date)[0] == rec.show_name


def test_event_and_tour_labels_cannot_supply_geography(tmp_path):
    rec = record(tmp_path)
    header(tmp_path, rec, "Artist: Todd Rundgren\nDate: 2019-06-23\nVenue: House of Blues\nTour: Summer Tour, CA\nEvent: River Festival, TX\n01. Song\n")
    result = extract_setlist_venue_location(rec.setlist_file, str(tmp_path))
    assert result.venue == "House of Blues"
    assert not result.location


def test_event_log_roundtrip_and_generated_header(tmp_path):
    from logging_lib import logs_dir_for_home
    from pathlib import Path
    from tlo_postprocess import _parse_show_metadata_logs, _generated_missing_setlist_text

    rec = record(tmp_path)
    header(tmp_path, rec, "Event: River Festival\n01. Song\n")
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    logs = Path(logs_dir_for_home(str(tmp_path)))
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "metaN.log").write_text("\n".join(_format_show_metadata_log_lines(rec, [])) + "\n", encoding="utf-8")
    parsed = _parse_show_metadata_logs(str(tmp_path), ["N"])[0]
    assert parsed["event"] == "River Festival"
    assert parsed["location"] == "Dallas, TX"
    assert parsed["show_name"] == rec.show_name
    assert "Event: River Festival" in _generated_missing_setlist_text(parsed)


def test_unbounded_folder_text_cannot_replace_resolved_place(tmp_path):
    rec = record(tmp_path)
    rec.main_dir_name = "Todd Rundgren 2019-06-23 River Festival Other Venue Houston, TX"
    before = rec.show_name
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert rec.show_name == before and not rec.event


def test_bounded_folder_residual_can_supply_event(tmp_path):
    rec = record(tmp_path)
    rec.main_dir_name = "Todd Rundgren 2019-06-23 River Festival House of Blues Dallas, TX"
    _apply_resolved_event(rec, SimpleNamespace(add_identified_events=True, event_vocabulary=fixture_vocabulary()))
    assert rec.event == "River Festival"
    assert rec.show_name == rec.main_dir_name
