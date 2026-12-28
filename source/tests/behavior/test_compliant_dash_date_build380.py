"""Album dates remain literal in Compliant mode."""


import os
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.behavior


def _matcher():
    from tlo_artist_db import ArtistMatcher

    matcher = ArtistMatcher(db_path="")
    matcher.exact_map = {
        "the georgia satellites": {"The Georgia Satellites"},
        "georgia satellites": {"The Georgia Satellites"},
    }
    matcher.master_aliases = {
        "The Georgia Satellites": ["The Georgia Satellites", "Georgia Satellites"],
    }
    matcher.master_norms = {
        "The Georgia Satellites": {"thegeorgiasatellites", "georgiasatellites"},
    }
    return matcher


def _config():
    return SimpleNamespace(
        compliant=True,
        current_volume_label="",
        current_slam="",
        compliant_artist_mode="master",
        etree_lookup=False,
        setlistfm_lookup=False,
    )


def _group(folder_name: str):
    path = os.path.join(os.sep, "x", "G", "Georgia Satellites", folder_name)
    return {
        "group_number": 1,
        "main_dir_name": folder_name,
        "main_dir_path": path,
        "setlist_file": "",
        "music_file_count": 4,
        "setlist_files": [],
        "music_dirs": [path],
        "music_files": [],
        "music_sample_files": [],
        "flac_tag_samples": [],
        "flac_tag_artist_values": [],
        "flac_tag_album_values": [],
        "flac_tag_albumartist_values": [],
        "flac_tag_date_values": [],
    }


@pytest.mark.parametrize("tail", [
    "Santa Cruz  01-17-87", "Santa Cruz 1987-01-17", "1987-01-17 Santa Cruz",
    "Santa Cruz 1987-01-17 (FM)", "Santa Cruz 1987", "Tour 1977-1980", "Live - 1987-01-17 Show",
])
def test_compliant_dash_album_dates(tail):
    import tlo_phase23_v2 as phase
    import tlo_inventory_update as updater
    name = "The Georgia Satellites - " + tail
    record, matches, issues = phase._extract_metadata_for_group(_config(), _group(name), _matcher())
    assert not issues and not matches and not record.date
    assert record.artist == "The Georgia Satellites"
    assert record.album_name == tail and record.show_name == name
    assert not record.venue and not record.location
    assert updater._parse_compliant_name(name)["album_name"] == tail
