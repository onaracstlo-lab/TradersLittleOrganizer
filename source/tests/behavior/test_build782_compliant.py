"""One folder identity across inventory, Add Shows, Manual Updates and Tag."""
from types import SimpleNamespace

import pytest

import tlo_inventory_update as update
import tlo_manual_updates as manual
import tlo_phase23_v2 as phase
import tlo_tag_lib as tags
pytestmark = pytest.mark.behavior


def extract(name, **options):
    config = SimpleNamespace(compliant=True, **options)
    group = dict(group_number=1, main_dir_name=name, main_dir_path=name)
    return config, phase._extract_metadata_for_group(config, group, None)


@pytest.mark.parametrize("include", [True, False])
@pytest.mark.parametrize("tail", [" - Live 1985-06-05 Houston (FM)", " 1985-06-05 Rockefellers Houston, TX (FM)"])
def test_compliant_identity(include, tail):
    name = "The_Band" + tail
    config, (record, dates, issues) = extract(name, artist_in_album=include, proper_grammar=True)
    assert not issues
    expected = tail[3:] if tail.startswith(" - ") else name
    assert record.show_name == name
    assert record.artist == "The_Band"
    assert record.album_name == tags._album_for_record(config, record) == expected
    saved = update._record_dict_for_new_folder(config, name, record, None)
    assert saved["album_name"] == expected
    manual_row = manual._apply_manual_name_tag_identity({}, name, compliant=True)
    assert manual_row["album_name"] == expected and manual_row["artist"] == record.artist
    if dates:
        assert record.date == "1985-06-05"
        assert (record.venue, record.location) == ("Rockefellers", "Houston, TX")
    else:
        assert not record.date and not record.venue and not record.location


@pytest.mark.parametrize("name", ["Artist-Title", "Artist -Title", "Artist- Title", "Artist\t-\tTitle",
    "Artist 1999-01-01", "Artist 19990101 Hall", "Artist 1999.01.01 Hall", "Artist 1999-1-01 Hall",
    "Artist 198x-02-xx Hall", "Artist 1999-xx-01 Hall", "Artist 1999-02-29 Hall", "1988",
    "Artist May 12 1998 Hall", "Artist 1999-01-01-02 Hall", "Artist 1999-2000 Hall"])
def test_invalid_is_unidentified(name):
    _, (record, dates, issues) = extract(name)
    assert issues and not dates and not record.artist and not record.album_name
    assert phase._record_is_unidentified_for_mutation(record, issues)


@pytest.mark.parametrize("date", ["xxxx-xx-xx", "19xx-xx-xx", "199X-XX-XX", "1990-0x-xx", "1990-04-1x"])
def test_normal_placeholders(date):
    name = f"Artist {date} Hall - Early"
    _, (record, _, issues) = extract(name)
    assert not issues and record.date == date.lower()
    assert record.album_name == name


def test_online_and_thorough_preserve_album(monkeypatch):
    calls = []
    def etree(config, record, *args):
        calls.append("etree")
        record.venue = "Online Hall"
        return True
    def fm(*args):
        calls.append("fm")
        return True
    monkeypatch.setattr(phase, "_apply_etree_lookup_to_record", etree)
    monkeypatch.setattr(phase, "_apply_setlistfm_lookup_to_record", fm)
    name = "Band 2001-02-03 Local Hall"
    config, (record, _, _) = extract(name, thorough_setlist_matching=True, etree_lookup=True, setlistfm_lookup=True)
    assert calls == ["etree", "fm"]
    assert tags._album_for_record(config, record) == name
    monkeypatch.setattr(tags, "_select_tracks_for_tagging_thorough", lambda *args: ([{"title":"Track"}], "thorough", None))
    assert tags._select_tracks_for_tagging(config, {}, ["01.flac"], record=record)[1] == "thorough"
    extract("Band - Live 2001-02-03", etree_lookup=True, setlistfm_lookup=True)
    assert calls == ["etree", "fm"]


def test_duplicate_keys(monkeypatch):
    rows = [{"Show": title} for title in ["Band 2001-02-03 Hall", "Band - Live 2001-02-03", "Band - Live"]]
    monkeypatch.setattr(update, "read_bootlist", lambda home: rows)
    for name, expected in [("Band 2001-02-03 Theater", rows[:1]), ("Band - Live 2001-02-03", rows[1:2]),
                           ("Band 2001-02-03", []), ("Band-Live", [])]:
        assert update.find_compliant_potential_duplicate_rows("", name, None)[0] == expected


def test_add_shows_retains_setlistfm_candidates():
    name = "The Band 1976-11-25 Winterland San Francisco, CA"
    config, (record, _, _) = extract(name)
    record.setlistfm_setlist_candidates = [{"venue": "Winterland", "setlists": ["01 Track"]}]
    data = update._record_dict_for_new_folder(config, name, record, None)
    restored = update._record_namespace_from_dict(data)
    assert restored.setlistfm_setlist_candidates == record.setlistfm_setlist_candidates
    assert tags._album_for_record(config, restored) == name


def test_invalid_manual_destination_is_rejected_before_move(tmp_path):
    source = tmp_path / "Original"
    source.mkdir()
    config = SimpleNamespace(compliant=True, TLOHome=str(tmp_path / "home"))
    with pytest.raises(manual.ManualUpdateError, match="Compliant"):
        manual.apply_folder_manual_update(config, str(source), "Band 1971-03-04")
    assert source.is_dir() and not (tmp_path / "Band 1971-03-04").exists()


def test_add_shows_holds_bad_names_before_duplicate_or_tagging(tmp_path, monkeypatch):
    folder = tmp_path / "Band-Album"
    folder.mkdir()
    config, (rec, _, _) = extract(folder.name)
    config.TLOHome = str(tmp_path)
    monkeypatch.setattr(update, "identify_folder", lambda *a, **kw: rec)
    monkeypatch.setattr(update, "find_potential_duplicate_rows_for_folder", lambda *a: pytest.fail("duplicate check"))
    _, _, blocked, error = update.prepare_add_shows_relationships(config, [str(folder)], None)[str(folder)]
    assert blocked and not error
