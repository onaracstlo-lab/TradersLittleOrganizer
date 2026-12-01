"""Narrow, opt-in reverse artist identification; providers are mocked, not live."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.venue_fixture import write_venue_catalog
from tlo_artist_db import ArtistMatcher
from tlo_etree_lookup import PerformanceResult, ETreeDBError
from tlo_setlistfm_lookup import SetlistFMResult, SetlistFMError
from tlo_models import ShowMetadata
from tlo_venue_matcher import key
import tlo_etree_lookup as etree
import tlo_setlistfm_lookup as sfm
import tlo_phase23_v2 as phase


pytestmark = pytest.mark.behavior
DAY = "2002-03-24"
ARTIST = "Robert Walter's 20th Congress"
VENUE = "Stella Blue"
CITY = "Asheville"


def etree_result(artist=ARTIST, venue=VENUE, city=CITY, state="NC"):
    return PerformanceResult(1, artist, 2, DAY, DAY, "", venue, city, state, 2002)


def sfm_result(artist=ARTIST, venue=VENUE, city=CITY, state="NC"):
    return SetlistFMResult(artist, "24-03-2002", venue, f"{city}, {state}", city,
                          state, state, "United States", "US", "https://example.invalid/show", "")


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    db = write_venue_catalog(tmp_path, VENUE)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO names VALUES(?,?,?,?,?,?,?)",
                     ("Stella Blues", key("Stella Blues"), VENUE, VENUE, "strong", "alias", ""))
        conn.execute("INSERT INTO names VALUES(?,?,?,?,?,?,?)",
                     ("Old Stella", key("Old Stella"), "Old Stella", VENUE, "strong", "historical", ""))
    matcher = ArtistMatcher(db_path="")
    matcher.exact_map = {ARTIST.casefold(): {ARTIST}, "other artist": {"Other Artist"},
                         "rw2c": {ARTIST, "Other Artist"}}
    matcher.master_aliases = {ARTIST: [ARTIST, "rw2c"], "Other Artist": ["Other Artist", "rw2c"]}
    matcher.master_norms = {ARTIST: {key(ARTIST), "rw2c"}, "Other Artist": {"otherartist", "rw2c"}}
    config = SimpleNamespace(compliant=False, thorough_setlist_matching=True, etree_lookup=True,
                             setlistfm_lookup=True, tlo_dbs_dir=str(tmp_path),
                             current_slam="", current_volume_label="", debug=False,
                             setlistfm_run_id="fixture", TLOHome=str(tmp_path))
    e = Mock(return_value=[etree_result()])
    f = Mock(return_value=[sfm_result()])
    monkeypatch.setattr(phase, "lookup_etree_artists_by_date_venue", e)
    monkeypatch.setattr(phase, "lookup_setlistfm_artists_by_date_venue", f)
    return config, matcher, e, f


def record(**kwargs):
    value = ShowMetadata(1, f"Unknown {DAY} {VENUE} {CITY}, NC", "", "", 0,
                         date=DAY, venue=VENUE, city=CITY, region="NC", location=f"{CITY}, NC")
    return replace(value, **kwargs)


def apply(fixture, r, conflicts=None):
    config, matcher, _, _ = fixture
    evidence, notes = {}, []
    if conflicts is None:
        conflicts = []
    ok = phase._apply_reverse_artist_lookup(config, r, matcher, evidence, conflicts, notes)
    return ok, evidence, notes


@pytest.mark.parametrize("changed", [
    {"artist": "Existing Artist"}, {"date": "2002-03-xx"}, {"date": "2002-02-31"},
    {"venue": "Unrecognized place"}, {"album_name": "Album"}, {"descriptor": "Compilation"},
])
def test_invalid_or_already_identified_no_requests(fixture, changed):
    r = record(**changed)
    assert not apply(fixture, r)[0]
    fixture[2].assert_not_called()
    fixture[3].assert_not_called()


@pytest.mark.parametrize("changed", [
    {"compliant": True}, {"thorough_setlist_matching": False},
    {"etree_lookup": False, "setlistfm_lookup": False},
])
def test_disabled_modes_no_requests(fixture, changed):
    for name, value in changed.items():
        setattr(fixture[0], name, value)
    assert not apply(fixture, record())[0]
    fixture[2].assert_not_called()
    fixture[3].assert_not_called()


def test_both_services_agree_and_preserve_place_suffix(fixture):
    r = record(parentheticals="(AUD) (24-48)")
    ok, evidence, notes = apply(fixture, r)
    assert ok and r.artist == ARTIST
    assert r.venue == VENUE and r.location == f"{CITY}, NC"
    assert r.parentheticals == "(AUD) (24-48)"
    assert evidence["artist"][0].source == "reverse_date_venue_lookup"
    assert any("accepted" in note for note in notes)
    assert fixture[2].call_count == fixture[3].call_count == 1
    # Completed results reused within one run; normal setlist.fm rate args kept.
    assert apply(fixture, record())[0]
    assert fixture[2].call_count == fixture[3].call_count == 1
    assert fixture[3].call_args.kwargs["run_id"] == "fixture"


def test_single_provider_singleton_is_not_enough(fixture):
    fixture[0].setlistfm_lookup = False
    r = record()
    assert not apply(fixture, r)[0] and not r.artist
    fixture[3].assert_not_called()


def test_missing_geography_leaves_candidate_unresolved(fixture):
    r = record(city="", region="", location="")
    ok, _, notes = apply(fixture, r)
    assert not ok and not r.artist and any("insufficient" in note for note in notes)


def test_competing_performers_are_not_arbitrarily_selected(fixture):
    fixture[3].return_value = [sfm_result(), sfm_result("Other Artist")]
    r = record()
    assert not apply(fixture, r)[0] and not r.artist


def test_local_collision_can_be_resolved_by_one_enabled_provider(fixture):
    fixture[0].setlistfm_lookup = False
    r = record()
    conflicts = [f"artist query collision for String1: rw2c: {ARTIST} | Other Artist"]
    assert apply(fixture, r, conflicts)[0]
    assert r.artist == ARTIST and not conflicts
    fixture[3].assert_not_called()


def test_unrelated_conflict_not_cleared_or_queried(fixture):
    for conflicts in (["date conflict across path parts"], ["artist conflict across subdirectory matches: A | B"]):
        r = record()
        assert not apply(fixture, r, conflicts)[0] and conflicts
    fixture[2].assert_not_called()
    fixture[3].assert_not_called()


def test_alias_retry_only_after_miss_and_never_historical(fixture):
    fixture[2].side_effect = lambda day, venue, city: [etree_result(venue="Stella Blues")] if venue == "Stella Blues" else []
    r = record()
    assert apply(fixture, r)[0] and r.artist == ARTIST and r.venue == VENUE
    assert [c.args[1] for c in fixture[2].call_args_list] == [VENUE, "Stella Blues"]
    fixture[3].assert_called_once()


@pytest.mark.parametrize("remote", [etree_result(city="Raleigh"), etree_result(state="SC"),
                                   etree_result(venue="Old Stella")])
def test_remote_place_must_agree_and_historical_names_not_equivalent(fixture, remote):
    fixture[2].return_value = [remote]
    r = record()
    assert not apply(fixture, r)[0] and not r.artist


def test_incomplete_provider_does_not_prove_uniqueness_or_get_cached(fixture):
    fixture[3].side_effect = SetlistFMError("incomplete")
    r = record()
    assert not apply(fixture, r)[0] and not r.artist
    fixture[3].side_effect = None
    assert apply(fixture, r)[0] and r.artist == ARTIST
    assert fixture[2].call_count == 1 and fixture[3].call_count == 2


def test_new_artist_not_in_db_can_be_reported(fixture):
    fixture[2].return_value = [etree_result("Brand New Band")]
    fixture[3].return_value = [sfm_result("Brand New Band")]
    r = record()
    assert apply(fixture, r)[0] and r.artist_not_in_database == "Brand New Band"


@pytest.mark.parametrize("leaf", [
    f"zzzzz {DAY} {VENUE} {CITY}, NC (AUD)", f"{DAY} {VENUE} {CITY}, NC (AUD)",
])
def test_full_noncompliant_extraction(fixture, leaf):
    config, matcher, _, _ = fixture
    directory = Path(config.TLOHome) / leaf
    directory.mkdir()
    group = dict(group_number=1, main_dir_name=leaf, main_dir_path=str(directory),
                 music_file_count=1, music_files=[], music_dirs=[str(directory)])
    r, _, issues = phase._extract_metadata_for_group(config, group, matcher)
    assert r.artist == ARTIST and r.date == DAY and r.venue == VENUE
    assert r.show_name == f"{ARTIST} {DAY} {VENUE} {CITY}, NC (AUD)"
    assert not issues



def test_explicit_selected_venue_not_in_catalog_can_be_used(fixture, tmp_path):
    config, matcher, e, f = fixture
    venue = "New Live Music Room"
    e.return_value = [etree_result(venue=venue)]
    f.return_value = [sfm_result(venue=venue)]
    path = tmp_path / "undated trade"
    path.mkdir()
    info = path / "info.txt"
    info.write_text(f"Date: {DAY}\nVenue: {venue}\nLocation: {CITY}, NC\n01. Example title\n", encoding="utf-8")
    group = dict(group_number=1, main_dir_name=path.name, main_dir_path=str(path),
                 setlist_file=str(info), setlist_files=[str(info)], music_file_count=1, music_dirs=[str(path)])
    r, _, issues = phase._extract_metadata_for_group(config, group, matcher)
    assert r.artist == ARTIST and r.venue == venue and r.date == DAY and not issues


def test_etree_service_failure_still_allows_setlistfm_diagnostic(fixture):
    fixture[2].side_effect = ETreeDBError("unavailable")
    r = record()
    ok, _, notes = apply(fixture, r)
    assert not ok and not r.artist
    fixture[3].assert_called_once()
    assert any("setlist.fm: 1 candidate" in note for note in notes)


def test_country_normalized_for_explicit_US_place(fixture):
    r = record(country="USA")
    assert apply(fixture, r)[0]


def test_etree_client_exact_query_and_result_validation(monkeypatch):
    node = dict(id=2, date="03/24/02", venue=VENUE, city=CITY, state="NC",
                isCompilation=False, artist={"id": 1, "name": ARTIST})
    response = {"performances": {"edges": [{"node": node}], "totalCount": 1,
                                 "pageInfo": {"hasNextPage": False}}}
    request = Mock(return_value=response)
    monkeypatch.setattr(etree, "graphql_request", request)
    assert etree.lookup_artists_by_date_venue(DAY, VENUE, CITY)[0].artist == ARTIST
    query, args = request.call_args.args
    assert "performances(filter:" in query and "artist { id name }" in query
    assert args["venue"] == VENUE and args["city"] == CITY and args["first"] == 100
    assert {DAY, "03/24/02", "3/24/2002"} <= set(args["dates"])
    assert "date: {in: $dates}" in query
    response["performances"]["pageInfo"]["hasNextPage"] = True
    with pytest.raises(ETreeDBError, match="incomplete"):
        etree.lookup_artists_by_date_venue(DAY, VENUE, CITY)
    response["performances"]["pageInfo"]["hasNextPage"] = False
    node["isCompilation"] = True
    with pytest.raises(ETreeDBError, match="compilation"):
        etree.lookup_artists_by_date_venue(DAY, VENUE, CITY)


def test_setlistfm_client_pagination_and_no_artist_parameter(monkeypatch):
    item = {"id": "a", "artist": {"name": ARTIST}, "eventDate": "24-03-2002",
            "venue": {"name": VENUE, "city": {"name": CITY, "stateCode": "NC",
                                              "country": {"code": "US", "name": "United States"}}}}
    request = Mock(side_effect=[{"total": 2, "page": 1, "setlist": [item]},
                               {"total": 2, "page": 2, "setlist": [dict(item, id="b")]}])
    monkeypatch.setattr(sfm, "api_get", request)
    assert len(sfm.lookup_artists_by_date_venue(DAY, VENUE, CITY, api_key="x", run_id="r")) == 2
    for i, call in enumerate(request.call_args_list, 1):
        assert call.args[1] == {"date": "24-03-2002", "venueName": VENUE, "cityName": CITY, "p": str(i)}
        assert call.kwargs["run_id"] == "r"
    request.side_effect = [{"total": 3, "page": 1, "setlist": [item]},
                           {"total": 3, "page": 2, "setlist": [dict(item, id="b")]}]
    with pytest.raises(SetlistFMError, match="incomplete"):
        sfm.lookup_artists_by_date_venue(DAY, VENUE, CITY, api_key="x")
