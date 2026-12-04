"""Real header layouts from clean3; independent of external SQLite masters."""
from types import SimpleNamespace

import pytest

import tlo_phase23_v2 as phase
from tlo_models import ShowMetadata
from tlo_rename_safety import safe_rename_target
from tlo_setlist_metadata_lookup import extract_setlist_venue_location
from tests.behavior.test_build771_copy_delete_identity import _matcher, _media, _run

pytestmark = pytest.mark.behavior


@pytest.mark.parametrize("header", [
    "James Taylor 1986-05-31 Dana Auditorium Charlotte, NC",
    "James Taylor - Dana Auditorium, Charlotte, NC - May 31, 1986",
    "1986-05-31 James Taylor, Dana Auditorium, Charlotte, NC",
    "James Taylor @ Dana Auditorium, Charlotte, NC (5/31/1986)",
])
def test_inline_header_tuple(tmp_path, header):
    p = tmp_path / "info.txt"
    p.write_text(header + "\n01 Song\n02 Other", encoding="utf-8")
    result = phase._coherent_setlist_header(str(p), _matcher("James Taylor"), SimpleNamespace(tlo_dbs_dir=""))
    assert (result.artist, result.venue, result.city, result.region) == ("James Taylor", "Dana Auditorium", "Charlotte", "NC")
    assert phase._coherent_setlist_header(str(p), _matcher("James Taylor"), SimpleNamespace(tlo_dbs_dir=""), "1986-06-01") is None


@pytest.mark.parametrize("venue,city,country", [
    ("Matrix", "Bochum", "Germany"),
    ("The Rock Temple", "Kerkrade", "The Netherlands"),
])
def test_plural_explicit_artist_and_city(tmp_path, venue, city, country):
    p = tmp_path / "info.txt"
    p.write_text(f"Artists: TESLA\nCity: {city}\nCountry: {country}\nVenue: {venue}\nDate: June 30th, 2009\nSource: Audience recording\n01 Song\n02 Song", encoding="utf-8")
    result = extract_setlist_venue_location(str(p), "")
    assert (result.artist, result.venue, result.city) == ("TESLA", venue, city)
    assert result.country == country.removeprefix("The ")


@pytest.mark.parametrize("current,lines,expected", [
    ("xxxx-xx-xx", "Richard Thompson Band\nMcCarter Theater\nPrinceton, NJ\nNov 2, 1999", "1999-11-02"),
    ("xxxx-xx-xx", "Zobo Funn Band\nNite Court\nIthaca, NY\n1977", "1977-xx-xx"),
    ("", "George Thorogood & The Destroyers\nMusic Hall, Cleveland, Ohio\n1977\nSource: FM\nTraders Den - May 10, 2021", "1977-xx-xx"),
    ("1977-xx-xx", "Artist\n1978-12-01", "1977-xx-xx"),
    ("xxxx-xx-xx", "Artist\n1977-01-02\n1977-01-03", "xxxx-xx-xx"),
])
def test_date_refinement_and_upload_exclusion(tmp_path, current, lines, expected):
    p = tmp_path / "info.txt"
    p.write_text(lines, encoding="utf-8")
    record = ShowMetadata(1,"folder",str(tmp_path),str(p),1,date=current)
    phase._refine_performance_date_from_setlist(record, {}, [])
    assert record.date == expected


@pytest.mark.parametrize("source,target,allowed", [
    ("01 1986-05-31 Dana Auditorium Charlotte, NC", "James Taylor 1986-05-31 Dana Auditorium Charlotte, NC", True),
    ("2000-01-31 2000-01-31 Wetlands New York, NY (flac)", "Blue Floyd 2000-01-31 Wetlands New York, NY (flac)", True),
    ("James Taylor 1986-05-31 Dana Auditorium Charlotte, NC (AUD)", "James Taylor 1986-05-31 Dana Auditorium Charlotte, NC", False),
    ("James Taylor 1986-05-31 Dana Auditorium Charlotte, NC 12345", "James Taylor 1986-05-31 Dana Auditorium Charlotte, NC", False),
    ("James Taylor 1986-05-30 Dana Auditorium Charlotte, NC", "James Taylor 1986-05-31 Dana Auditorium Charlotte, NC", False),
])
def test_rename_proof_never_discards_distinct_identifiers(source, target, allowed):
    artist, day = ("Blue Floyd","2000-01-31") if "Blue Floyd" in target else ("James Taylor","1986-05-31")
    assert bool(safe_rename_target(source,target,artist=artist,date=day,verified_setlist_artist=True)[0]) == allowed


def test_tesla_transfer_with_placeholder(tmp_path):
    from inventory_parser_lib import Config
    from logging_lib import setup_logging
    home = tmp_path / "home"; home.mkdir()
    destination = tmp_path / "dest"; destination.mkdir()
    root = tmp_path / "source"
    folder = root / "D1T01 2009-06-30 Bochum, Germany"
    _media(folder,"D1T01",folder.name)
    (folder / "Info.txt").write_text("Artists: TESLA\nCity: Bochum\nCountry: Germany\nVenue: Matrix\nDate: June 30th, 2009\nSource: Audience recording\n01 Song\n02 Song\n",encoding="utf-8")
    config = Config(False, True, str(home), rename_compliantly=True)
    setup_logging(config)
    try:
        result = _run(config,root,destination,_matcher("Tesla"))
        record = result["metadata_records"][0]
        assert (record.artist,record.venue,record.city)==("Tesla","Matrix","Bochum")
        assert (destination / "Tesla 2009-06-30 Matrix Bochum, Germany" / "01.flac").exists()
        assert not folder.exists()
    finally:
        config.logs._close_scope_handlers()
