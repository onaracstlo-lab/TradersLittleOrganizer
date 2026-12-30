"""Missing venue does not erase a country-qualified location or permit unrelated lookup metadata."""
from pathlib import Path
from types import SimpleNamespace

import pytest

import tlo_phase23_v2 as phase
from tlo_models import ShowMetadata
from tlo_setlist_metadata_lookup import _SupportData, _parse_location_from_text, extract_setlist_venue_location
from tlo_setlistfm_lookup import SetlistFMResult
from tlo_etree_lookup import PerformanceResult
from tlo_tag_lib import prepare_inventory_tagging_target
from tests.behavior.test_build771_copy_delete_identity import _matcher
from tests._city_fixture import city_db

pytestmark = pytest.mark.behavior


@pytest.mark.parametrize("country", ["Holland", "The Netherlands", "Netherlands"])
@pytest.mark.parametrize("catalog", [False, True])
@pytest.mark.parametrize("layout", ["before", "after", "date_first", "explicit", "omitted"])
def test_unknown_venue_keeps_anchored_country(tmp_path, country, catalog, layout):
    if catalog:
        city_db(tmp_path / "cities.sqlite", [("Amsterdam", "Netherlands", ()), ("Holland", "MI", ())])
    place = f"Amsterdam, {country}"
    header = {
        "before": f"Rockpile\nUnknown\n{place}\nFebruary 14, 1977",
        "after": f"Rockpile\n{place}\nUnknown\nFebruary 14, 1977",
        "date_first": f"Rockpile\nFebruary 14, 1977\nUnknown\n{place}",
        "explicit": f"Artist: Rockpile\nVenue: Unknown\nLocation: {place}\nDate: February 14, 1977",
        "omitted": f"Rockpile\n{place}\nFebruary 14, 1977",
    }[layout]
    path = tmp_path / "info.txt"
    path.write_text(header + "\n\nFM > Cassette\n\n01 Example track\n", encoding="utf-8")
    result = extract_setlist_venue_location(str(path), str(tmp_path))
    assert (result.artist, result.venue, result.city, result.region, result.country) == (
        "Rockpile", "", "Amsterdam", "", "Netherlands")


def test_holland_michigan_is_a_city(tmp_path):
    city_db(tmp_path / "cities.sqlite", [("Holland", "MI", ())])
    assert _parse_location_from_text("Holland, MI", _SupportData(str(tmp_path)))[:3] == ("Holland", "MI", "USA")


@pytest.mark.parametrize("country", ["Holland", "The Netherlands", "Netherlands"])
def test_path_country_anchor(country):
    assert phase._extract_anchor_at_end("Amsterdam, " + country) == ("Netherlands", "Amsterdam")


def _fm(city, country, venue):
    return SetlistFMResult("Rockpile", "1977-02-14", venue, f"{city}, {country}", city,
                           "", "", country, "", "", "", ("01 Example track",))


@pytest.mark.parametrize("online", ["none", "conflicting", "agreeing"])
def test_rockpile_inventory_and_physical_rename(tmp_path, monkeypatch, online):
    folder = tmp_path / "Rockpile 1977-02-14"
    folder.mkdir()
    info = folder / "Rockpile_Amsterdam_2-14-77.txt"
    info.write_text("Rockpile\nUnknown\nAmsterdam, Holland\nFebruary 14, 1977\n\n01 Example track\n", encoding="utf-8")
    (folder / "01.flac").write_bytes(b"untouched")
    config = SimpleNamespace(compliant=False, rename_compliantly=True, tlo_dbs_dir=str(tmp_path),
                             TLOHome=str(tmp_path), current_slam="", current_volume_label="",
                             etree_lookup=True, setlistfm_lookup=online != "none")
    monkeypatch.setattr(phase, "lookup_venue_and_location", lambda *a, **k: [])
    remote = _fm("London", "United Kingdom", "BBC Studios") if online == "conflicting" else _fm("Amsterdam", "The Netherlands", "Example Hall")
    monkeypatch.setattr(phase, "lookup_setlistfm_venue_and_location", lambda *a, **k: [remote])
    group = dict(group_number=1, main_dir_name=folder.name, main_dir_path=str(folder),
                 setlist_file=str(info), setlist_files=[str(info)], music_dirs=[str(folder)], music_file_count=1)
    record, _, issues = phase._extract_metadata_for_group(config, group, _matcher("Rockpile"))
    venue = "Example Hall" if online == "agreeing" else ""
    expected = f"Rockpile 1977-02-14 {venue + ' ' if venue else ''}Amsterdam, Netherlands"
    assert not issues
    assert (record.venue, record.city, record.country, record.show_name) == (venue, "Amsterdam", "Netherlands", expected)
    if online == "conflicting":
        assert any("withheld venue/location" in x for x in record.observations)
        assert record.setlistfm_setlist_candidates
    _, record = prepare_inventory_tagging_target(config, group, record)
    assert Path(record.main_dir_path).name == expected
    assert not folder.exists()
    assert Path(record.main_dir_path, info.name).is_file()
    assert Path(record.main_dir_path, "01.flac").read_bytes() == b"untouched"


@pytest.mark.parametrize("source", ["etree", "setlistfm"])
@pytest.mark.parametrize("city,country,accepted", [
    ("Amsterdam", "Holland", True),
    ("London", "United Kingdom", False),
    ("Amsterdam", "USA", False),
])
def test_online_place_tuple_guard(source, city, country, accepted):
    r = ShowMetadata(1, "Rockpile 1977-02-14", "/unused", "", 1, artist="Rockpile",
                     date="1977-02-14", city="Amsterdam", country="Netherlands", location="Amsterdam, Netherlands")
    evidence, observations = {}, []
    cfg = SimpleNamespace(etree_lookup=True, setlistfm_lookup=True)
    if source == "etree":
        result = PerformanceResult(1, "Rockpile", 2, r.date, r.date, "", "Example Hall", city, country, 1977)
        applied = phase._apply_etree_lookup_to_record(cfg, r, evidence, observations, prefetched=[result])
    else:
        applied = phase._apply_setlistfm_lookup_to_record(cfg, r, evidence, observations, prefetched=[_fm(city, country, "Example Hall")])
    assert applied is accepted
    assert r.venue == ("Example Hall" if accepted else "")
    assert (r.city, r.country, r.location) == ("Amsterdam", "Netherlands", "Amsterdam, Netherlands")
    if not accepted:
        assert any("withheld venue/location" in x for x in observations)


def test_online_city_substring_is_not_same_city():
    record = ShowMetadata(1, "Band", "/unused", "", 1, city="York", country="England", location="York, England")
    observations = []
    assert not phase._apply_online_fields_fill_blanks(record, {}, observations, "setlist.fm", 90,
                                                     "Example Hall", "New York", "", "England", "New York, England")
    assert not record.venue and record.location == "York, England"
    assert any("withheld venue/location" in item for item in observations)
