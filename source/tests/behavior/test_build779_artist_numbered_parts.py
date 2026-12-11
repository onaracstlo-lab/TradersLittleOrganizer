"""Dated artist-labelled parts must share one authoritative parent show."""
from pathlib import Path
import shutil

import pytest

from inventory_parser_lib import Config
from logging_lib import setup_logging
from tlo_artist_db import load_artist_matcher
from tlo_bootlist_volume_policy import format_volume_path
from tlo_inventory_update import read_bootlist, write_bootlist
from tlo_phase23_v2 import _dated_artist_numbered_part_info
from tlo_postprocess import postprocess_metadata_outputs
from tlo_search_path_runner import run_search_path

pytestmark = pytest.mark.behavior
ARTIST = 'John Lee Hooker'
LEAF = ARTIST + ' 1985-03-30 The Stone.SF,CA.sbd.gen2.davmar77.flac1648'
EXPECTED = ARTIST + ' 1985-03-30 The Stone San Francisco, CA'
MEDIA = Path(__file__).resolve().parents[1] / 'fixtures' / 'build543_silence.flac'
DB = Path(__file__).resolve().parents[2] / 'TLO_DBs'


@pytest.mark.parametrize('names,accepted', [
    (['HOOKER1', 'HOOKER2'], True),
    (['hooker01', 'Hooker02', 'HOOKER03'], True),
    (['JohnLeeHooker1', 'JohnLeeHooker2'], True),
    (['HOOKER1'], False),
    (['HOOKER1', 'HOOKER3'], False),
    (['HOOKER1', 'hooker01'], False),
    (['HOOKER1', 'LEE2'], False),
    (['OTHER1', 'OTHER2'], False),
    (['HOOKER1', 'HOOKER2', 'Opening Act'], False),
    (['HOOKER1', 'HOOKER2', 'Opening Act/CD1'], False),
    (['HOOKER1', 'HOOKER2', '.'], False),
])
def test_structure(tmp_path, names, accepted):
    parent = tmp_path / LEAF
    paths = [str(parent / n) for n in names]
    groups = _dated_artist_numbered_part_info([{'music_dir': p} for p in paths])
    assert bool(groups) == accepted
    if accepted:
        assert {g['main_dir_path'] for g in groups.values()} == {str(parent)}
        assert len(groups) == len(paths)


@pytest.mark.requires_reference_db('artists.sqlite', 'cities.sqlite', 'venues.sqlite')
@pytest.mark.parametrize('suffix', ['', ' (SBD) [16-48]'])
@pytest.mark.parametrize('transfer', [False, True])
def test_actual_parent_rename_and_catalog(tmp_path, suffix, transfer):
    cfg = Config(False, True, str(tmp_path / 'home'), rename_compliantly=True)
    setup_logging(cfg)
    cfg.tlo_dbs_dir = str(DB)
    cfg.artist_sqlite_db_file = str(DB / 'artists.sqlite')
    matcher = load_artist_matcher(cfg)
    incoming = tmp_path / 'incoming'
    parent = incoming / (LEAF + suffix)
    for i in (1, 2):
        child = parent / f'HOOKER{i}'
        child.mkdir(parents=True)
        shutil.copyfile(MEDIA, child / f'0{i}.flac')
    (parent / 'info.txt').write_text(ARTIST + '\n1985-03-30\nThe Stone\nSan Francisco, CA\n\n01 Song\n02 Song Two\n', encoding='utf-8')
    target = tmp_path / 'target' if transfer else incoming
    if transfer:
        target.mkdir()
        cfg.tag_copy_and_delete_path = str(target)
    try:
        # Existing wrong leaf rows must be replaced by the parent when this
        # source subtree is re-inventoried.
        if not transfer:
            write_bootlist(cfg.TLOHome, [dict(Show=EXPECTED, VolumePath=format_volume_path('TEST', str(parent / f'HOOKER{i}'))) for i in (1, 2)])
        result = run_search_path(cfg, str(incoming), '', 1, volume_label='TEST', log_token='1', artist_matcher=matcher)
        actual = target / (EXPECTED + suffix)
        assert not parent.exists()
        assert actual.is_dir()
        assert len(result['metadata_records']) == 1
        record = result['metadata_records'][0]
        assert record.show_name == actual.name
        assert record.main_dir_path == str(actual)
        assert record.music_file_count == 2
        assert (actual / 'HOOKER1' / '01.flac').is_file()
        assert (actual / 'HOOKER2' / '02.flac').is_file()
        assert (actual / 'info.txt').is_file()
        cfg.current_metadata_records = result['metadata_records']
        cfg.current_metadata_records_ready = True
        cfg.current_run_log_tokens = ['1']
        cfg.inventory_path_actions = [{'volume': 'TEST', 'action': 'new' if transfer else 'reinventory', 'path': str(target), 'copy_mode': 'copy-delete' if transfer else '', 'copy_destination': str(target) if transfer else ''}]
        postprocess_metadata_outputs(cfg)
        assert read_bootlist(cfg.TLOHome) == [dict(Show=actual.name, VolumePath=format_volume_path('TEST', str(actual)))]
        if not transfer:
            log = (Path(cfg.TLOHome) / 'logs' / 'reinventoryDelta.log').read_text(encoding='utf-8')
            assert log.count('STATUS: MERGED') == 2
            assert 'STATUS: MISSING' not in log
            # The same directory tree must remain one show on a repeat scan.
            second = run_search_path(cfg, str(incoming), '', 2, volume_label='TEST', log_token='2', artist_matcher=matcher)
            assert len(second['metadata_records']) == 1
            assert second['metadata_records'][0].main_dir_path == str(actual)
            assert second['metadata_records'][0].show_name == actual.name
    finally:
        cfg.logs._close_scope_handlers()


def test_inventory_loss_guard_recognizes_renamed_members(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    import tlo_inventory_guard as guard
    from tlo_bootlist_volume_policy import normalize_path_for_compare
    old = str(tmp_path / LEAF)
    new = str(tmp_path / EXPECTED)
    record = dict(show_name=EXPECTED, artist=ARTIST, volume_label='TEST',
                  main_dir_path=new, original_main_dir_path=old,
                  music_dirs_json=json.dumps([str(Path(new) / f'HOOKER{i}') for i in (1, 2)]))
    prior = [dict(Show=EXPECTED, Volume='TEST', Path=str(Path(old) / f'HOOKER{i}')) for i in (1, 2)]
    decision = dict(action='reinventory', volume='TEST', volume_key='test', path=normalize_path_for_compare(str(tmp_path)))
    cfg = SimpleNamespace(TLOHome=str(tmp_path), inventory_path_actions=[decision])
    monkeypatch.setattr(guard, 'stored_path', lambda home, name, path: path)
    def unexpected_confirmation(*args):
        assert args[3] == 0
    monkeypatch.setattr(guard, '_confirm', unexpected_confirmation)
    guard.check_final_inventory_loss(cfg, prior, [record])
