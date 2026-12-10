"""Resolved Show is the rename contract, not an input to another parser."""
from pathlib import Path
from types import SimpleNamespace
import shutil

import pytest

from inventory_parser_lib import Config
from logging_lib import setup_logging
from tlo_artist_db import load_artist_matcher, lookup_artist_master_with_status
from tlo_inventory_update import _rename_add_shows_folder_compliantly, read_bootlist
from tlo_search_path_runner import run_search_path
from tlo_postprocess import postprocess_metadata_outputs
from tlo_bootlist_volume_policy import format_volume_path
from tlo_rename_safety import resolved_show_target
from tlo_tag_lib import prepare_inventory_tagging_target, prepare_inventory_copy_delete_target
from tlo_text_utils import split_trailing_parenthetical_groups

pytestmark = pytest.mark.behavior

ARTIST = 'Bob Marley & The Wailers'
LEAF = 'bmw1973-11-23 Leeds,EN.sbd.jones.daniel.flac2496'
EXPECTED = ARTIST + ' 1973-11-23 Leeds Polytechnic Leeds, England'
MEDIA = Path(__file__).resolve().parents[1] / 'fixtures' / 'build543_silence.flac'
DB = Path(__file__).resolve().parents[2] / 'TLO_DBs'


@pytest.mark.requires_reference_db('artists.sqlite', 'cities.sqlite', 'venues.sqlite')
@pytest.mark.parametrize('suffix', ['', ' (SBD) [24-96] (transfer [Jones])'])
def test_reported_bmw_extract_and_rename(tmp_path, suffix, monkeypatch):
    cfg = Config(False, True, str(tmp_path / 'home'), rename_compliantly=True)
    setup_logging(cfg)
    cfg.tlo_dbs_dir = str(DB)
    cfg.artist_sqlite_db_file = str(DB / 'artists.sqlite')
    cfg.etree_lookup = True
    from tlo_etree_lookup import PerformanceResult
    import tlo_phase23_v2 as phase
    calls = []
    def provider(artist, date, **kwargs):
        calls.append((artist, date))
        assert artist == ARTIST and date == "1973-11-23"
        return [PerformanceResult(1, ARTIST, 1, date, date, "", "Leeds Polytechnic", "Leeds", "England", 1973)]
    monkeypatch.setattr(phase, "lookup_venue_and_location", provider)
    try:
        matcher = load_artist_matcher(cfg)
        for alias in ('bmw', ARTIST, 'Bob Marley and the Wailers'):
            assert lookup_artist_master_with_status(alias, matcher) == ('matched', [ARTIST])
        incoming = tmp_path / "incoming"
        folder = incoming / (LEAF + suffix)
        folder.mkdir(parents=True)
        shutil.copyfile(MEDIA, folder / 'bmw1973-11-23t01.flac')
        (folder / 'info.txt').write_text(ARTIST + '\n1973-11-23\nLeeds Polytechnic\nLeeds, England\n\n01 Song\n', encoding='utf-8')
        result = run_search_path(cfg, str(incoming), "", 1, volume_label="TEST", log_token="1", artist_matcher=matcher)
        assert all(call == (ARTIST, "1973-11-23") for call in calls)
        # The complete setlist already resolves all fields; a provider call is optional.
        assert len(result["metadata_records"]) == 1
        record = result["metadata_records"][0]
        assert record.artist == ARTIST
        assert Path(record.main_dir_path).name == record.show_name == EXPECTED + suffix
        assert not folder.exists()
        assert Path(record.main_dir_path, 'info.txt').is_file()
        cfg.current_metadata_records = result["metadata_records"]
        cfg.current_metadata_records_ready = True
        cfg.current_run_log_tokens = ["1"]
        cfg.inventory_path_actions = [{"volume": "TEST", "action": "new", "path": str(incoming), "copy_mode": "", "copy_destination": ""}]
        postprocess_metadata_outputs(cfg)
        rows = read_bootlist(cfg.TLOHome)
        assert len(rows) == 1 and rows[0]["Show"] == EXPECTED + suffix
        assert rows[0]["VolumePath"] == format_volume_path("TEST", record.main_dir_path)
    finally:
        cfg.logs._close_scope_handlers()


@pytest.mark.parametrize('name,artist,date', [(EXPECTED, ARTIST, '1973-11-23'),
    (ARTIST + ' xxxx-xx-xx Leeds', ARTIST, 'xxxx-xx-xx'),
    (ARTIST + ' - Unreleased', ARTIST, ''), ('Leeds Polytechnic', '', '')])
@pytest.mark.parametrize('mode', ['inventory', 'add', 'transfer'])
def test_resolved_show_is_physical_leaf(tmp_path, name, artist, date, mode):
    suffix = ' (SBD) [24-96] (transfer [Jones])'
    source = tmp_path / (LEAF + suffix)
    source.mkdir()
    shutil.copyfile(MEDIA, source / '01.flac')
    group = {'main_dir_path': str(source), 'main_dir_name': source.name, 'music_dirs': [str(source)]}
    fields = dict(show_name=name, artist=artist, date=date, parentheticals='', main_dir_path=str(source), main_dir_name=source.name)
    record = SimpleNamespace(**fields)
    target = tmp_path / 'target'
    target.mkdir()
    cfg = SimpleNamespace(rename_compliantly=True, tag_copy_during_inventory=False, tag_copy_and_delete_path=str(target), TLOHome=str(tmp_path / 'home'))
    assert resolved_show_target(record, source.name) == (name + suffix, '')
    if mode == 'add':
        path = _rename_add_shows_folder_compliantly(cfg, str(source), fields)
        show = fields['show_name']
    else:
        prepare = prepare_inventory_tagging_target if mode == 'inventory' else prepare_inventory_copy_delete_target
        _, record = prepare(cfg, group, record)
        path, show = record.main_dir_path, record.show_name
    assert Path(path).name == show == name + suffix
    assert not source.exists()
    assert Path(path, '01.flac').is_file()


def test_mixed_terminal_groups():
    assert split_trailing_parenthetical_groups('Artist (live) name [x (y)] (z [w])') == ('Artist (live) name', ('[x (y)]', '(z [w])'))
    assert split_trailing_parenthetical_groups('Artist [bad)') == ('Artist [bad)', ())


def test_destination_collision_uses_actual_name_without_overwrite(tmp_path):
    existing = tmp_path / EXPECTED
    existing.mkdir()
    (existing / '01.flac').write_bytes(b'existing')
    source = tmp_path / LEAF
    source.mkdir()
    (source / '01.flac').write_bytes(b'incoming recording')
    group = {'main_dir_path': str(source), 'main_dir_name': source.name, 'music_dirs': [str(source)]}
    record = SimpleNamespace(show_name=EXPECTED, artist=ARTIST, date='1973-11-23', parentheticals='', main_dir_path=str(source), main_dir_name=source.name)
    _, record = prepare_inventory_tagging_target(SimpleNamespace(rename_compliantly=True, tag_copy_during_inventory=False), group, record)
    assert Path(record.main_dir_path).name == record.show_name == EXPECTED + ' (collision1)'
    assert (existing / '01.flac').read_bytes() == b'existing'
    assert Path(record.main_dir_path, '01.flac').read_bytes() == b'incoming recording'


def test_add_shows_staging_collision_uses_compliant_suffix(tmp_path):
    from tlo_inventory_update import move_folder_to
    source = tmp_path / 'incoming' / EXPECTED
    source.mkdir(parents=True)
    (source / '01.flac').write_bytes(b'incoming recording')
    stage = tmp_path / 'staged'
    (stage / EXPECTED).mkdir(parents=True)
    (stage / EXPECTED / '01.flac').write_bytes(b'existing')
    target = Path(move_folder_to(str(source), str(stage), compliant_name=True))
    assert target.name == EXPECTED + ' (collision1)'
    assert (target / '01.flac').read_bytes() == b'incoming recording'
    assert (stage / EXPECTED / '01.flac').read_bytes() == b'existing'


@pytest.mark.requires_reference_db('artists.sqlite')
def test_etree_completion_uses_resolved_artist_master(tmp_path, monkeypatch):
    import tlo_phase23_v2 as phase
    from tlo_etree_lookup import PerformanceResult
    from tlo_models import ShowMetadata
    cfg = Config(False, True, str(tmp_path / 'home'), rename_compliantly=True)
    cfg.tlo_dbs_dir = str(DB)
    cfg.artist_sqlite_db_file = str(DB / 'artists.sqlite')
    cfg.etree_lookup = True
    matcher = load_artist_matcher(cfg)
    status, masters = lookup_artist_master_with_status('bmw', matcher)
    assert status == 'matched' and masters == [ARTIST]
    folder = tmp_path / (LEAF + ' [24-96]')
    folder.mkdir()
    (folder / '01.flac').write_bytes(b'fixture')
    record = ShowMetadata(1, folder.name, str(folder), '', 1, artist=masters[0], date='1973-11-23')
    calls = []
    def provider(artist, date, **kwargs):
        calls.append((artist, date))
        return [PerformanceResult(1, ARTIST, 1, date, date, '', 'Leeds Polytechnic', 'Leeds', 'England', 1973)]
    monkeypatch.setattr(phase, 'lookup_venue_and_location', provider)
    assert phase._apply_etree_lookup_to_record(cfg, record, {}, [])
    assert calls == [(ARTIST, '1973-11-23')]
    record.show_name = phase._build_show_name(record)
    assert record.show_name == EXPECTED
    group = {'main_dir_path': str(folder), 'main_dir_name': folder.name, 'music_dirs': [str(folder)]}
    _, record = prepare_inventory_tagging_target(cfg, group, record)
    assert record.show_name == Path(record.main_dir_path).name == EXPECTED + ' [24-96]'


def test_portable_artist_projection_is_idempotent():
    from tlo_rename_safety import commit_resolved_show_name
    record = SimpleNamespace(show_name='AC/DC 1980-01-01 Venue', artist='AC/DC', date='1980-01-01', parentheticals='')
    target, reason = resolved_show_target(record)
    assert not reason and target == 'AC DC 1980-01-01 Venue'
    commit_resolved_show_name(record, target)
    assert resolved_show_target(record, target) == (target, '')
