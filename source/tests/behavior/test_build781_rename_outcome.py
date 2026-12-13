"""A committed compliant rename is not a failed rename."""
import errno
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import tlo_folder_rename as rename
import tlo_storage_identities as storage
from logging_lib import LogManager
from tlo_inventory_update import _rename_add_shows_folder_compliantly
from tlo_tag_lib import TaggerError, _tag_output_line_is_error, prepare_inventory_tagging_target
from tlo_ux import classify_issue_line

pytestmark = pytest.mark.behavior
NAME = "John Lee Hooker 1985-03-30 The Stone San Francisco, CA (SBD) [16-48]"
OLD = "jlh1985-03-30.SF,CA.sbd"


def fixture(tmp_path):
    source = tmp_path / OLD
    child = source / 'HOOKER1'
    child.mkdir(parents=True)
    audio = child / '01.flac'
    audio.write_bytes(b'original recording')
    info = source / 'info.txt'
    info.write_text('John Lee Hooker', encoding='utf-8')
    group = dict(main_dir_path=str(source), main_dir_name=source.name,
                 music_dirs=[str(child)], music_files=[str(audio)],
                 music_sample_files=[str(audio)], txt_files=[str(info)],
                 setlist_file=str(info), setlist_files=[str(info)], flac_tag_samples=[{'file': str(audio)}])
    record = SimpleNamespace(show_name=NAME, artist='John Lee Hooker', date='1985-03-30',
                             parentheticals='(SBD) [16-48]', main_dir_path=str(source),
                             main_dir_name=source.name, music_dirs=[str(child)],
                             setlist_file=str(info), setlist_files=[str(info)], original_main_dir_path='',
                             flac_tag_samples=[{'file': str(audio)}])
    cfg = SimpleNamespace(rename_compliantly=True, tag_copy_during_inventory=False,
                          TLOHome=str(tmp_path / 'home'))
    return source, tmp_path / NAME, group, record, cfg


@pytest.mark.parametrize('mode', ['inventory', 'add'])
def test_committed_rename_with_permission_error_reply(tmp_path, monkeypatch, mode):
    source, dest, group, record, cfg = fixture(tmp_path)
    native = rename._rename_noreplace
    def committed_then_denied(left, right):
        native(left, right)
        raise PermissionError(errno.EACCES, 'simulated error after commit')
    monkeypatch.setattr(rename, '_rename_noreplace', committed_then_denied)
    messages = []
    if mode == 'inventory':
        prepare_inventory_tagging_target(cfg, group, record, emit=messages.append)
        assert record.main_dir_path == group['main_dir_path'] == str(dest)
        assert record.original_main_dir_path == str(source)
        assert group['music_files'] == [str(dest / 'HOOKER1' / '01.flac')]
        assert record.setlist_files == [str(dest / 'info.txt')]
        assert record.flac_tag_samples == group['flac_tag_samples'] == [{'file': str(dest / 'HOOKER1' / '01.flac')}]
        assert any(m.startswith('RENAME_COMPLIANTLY:') for m in messages)
        assert not any('SKIP:' in m for m in messages)
    else:
        fields = vars(record).copy()
        assert _rename_add_shows_folder_compliantly(cfg, str(source), fields) == str(dest)
        assert fields['main_dir_path'] == str(dest)
    assert not source.exists()
    assert (dest / 'HOOKER1' / '01.flac').read_bytes() == b'original recording'


def test_real_denial_is_not_success(tmp_path, monkeypatch):
    source, dest, group, record, cfg = fixture(tmp_path)
    def deny(*args):
        raise PermissionError(errno.EACCES, 'real access denial')
    monkeypatch.setattr(rename, '_rename_noreplace', deny)
    messages = []
    with pytest.raises(TaggerError, match='Rename Compliantly failed'):
        prepare_inventory_tagging_target(cfg, group, record, emit=messages.append)
    assert source.is_dir() and not dest.exists()
    assert record.main_dir_path == group['main_dir_path'] == str(source)
    assert any(m.startswith('RENAME_COMPLIANTLY_SKIP:') for m in messages)
    issue = classify_issue_line(next(m for m in messages if m.startswith('RENAME_COMPLIANTLY_SKIP:')))
    assert issue.severity == 'error' and issue.category == 'Folder rename failed'


def test_unrelated_destination_cannot_prove_rename(tmp_path, monkeypatch):
    source, dest, *_ = fixture(tmp_path)
    dest.mkdir()
    (dest / 'unrelated.txt').write_text('different', encoding='utf-8')
    def deny(*args):
        raise PermissionError(errno.EACCES, 'real access denial')
    monkeypatch.setattr(rename, '_rename_noreplace', deny)
    with pytest.raises(PermissionError):
        rename.rename_folder_exact_case(str(source), str(dest), no_replace=True)
    assert source.is_dir() and (dest / 'unrelated.txt').is_file()


@pytest.mark.parametrize('failed_hop', [1, 2])
def test_case_only_rename_error_after_either_hop(tmp_path, monkeypatch, failed_hop):
    source = tmp_path / 'artist'; source.mkdir()
    dest = tmp_path / 'Artist'
    native = rename._rename_noreplace
    monkeypatch.setattr(rename, 'same_existing_entry', lambda *args: True)
    calls = []
    def after_hop(left, right):
        calls.append((left, right))
        native(left, right)
        if len(calls) == failed_hop:
            raise PermissionError(errno.EACCES, 'simulated error after commit')
    monkeypatch.setattr(rename, '_rename_noreplace', after_hop)
    assert rename.rename_folder_exact_case(str(source), str(dest), no_replace=True) == str(dest)
    assert os.listdir(tmp_path) == ['Artist']
    assert len(calls) == 2


def test_notification_failure_keeps_committed_record(tmp_path):
    source, dest, group, record, cfg = fixture(tmp_path)
    messages = []
    def emit(message):
        if message.startswith('RENAME_COMPLIANTLY:'):
            assert record.main_dir_path == str(dest)
            raise PermissionError(errno.EACCES, 'cannot write success log')
        messages.append(message)
    prepare_inventory_tagging_target(cfg, group, record, emit=emit)
    assert dest.is_dir() and not source.exists()
    assert record.main_dir_path == group['main_dir_path'] == str(dest)
    assert record.original_main_dir_path == str(source)
    assert len(messages) == 1 and messages[0].startswith('WARN_RENAME_HISTORY:')
    assert classify_issue_line(messages[0]).severity == 'warning'


def test_storage_history_access_error_not_failed_rename(tmp_path, monkeypatch):
    source, dest, group, record, cfg = fixture(tmp_path)
    logger = LogManager(cfg.TLOHome)
    logger.start_search_path(str(tmp_path), 1, log_token='1', volume_label='TEST', refresh_storage=False)
    real = storage.folder_operation_identity_line
    def inaccessible(home, line):
        if line.startswith('RENAME_COMPLIANTLY:'):
            raise PermissionError(errno.EACCES, 'storage journal access denied')
        return real(home, line)
    monkeypatch.setattr(storage, 'folder_operation_identity_line', inaccessible)
    try:
        prepare_inventory_tagging_target(cfg, group, record, emit=logger.tag)
        assert dest.is_dir() and not source.exists()
        assert record.main_dir_path == str(dest)
        success = Path(logger.paths.tag_success).read_text(encoding='utf-8')
        errors = Path(logger.paths.tag_error).read_text(encoding='utf-8')
        assert 'RENAME_COMPLIANTLY_COMPLETED_WITHOUT_HISTORY:' in success
        assert 'RENAME_COMPLIANTLY: ' not in success
        assert 'WARN_RENAME_HISTORY:' in errors
        assert 'RENAME_COMPLIANTLY_SKIP:' not in errors
    finally:
        logger._close_scope_handlers()


@pytest.mark.parametrize('path', ['Failed Takes', 'UNREADABLE', 'COPY_FAILED', 'UNIDENTIFIED', 'file_errors=3'])
def test_success_paths_are_not_errors(path):
    line = f'RENAME_COMPLIANTLY: /old/{path} -> /new/{path}'
    assert classify_issue_line(line) is None
    assert not _tag_output_line_is_error(line)
    assert _tag_output_line_is_error('RENAME_COMPLIANTLY_SKIP: /old | filesystem rename failed')


@pytest.mark.requires_reference_db('artists.sqlite', 'cities.sqlite', 'venues.sqlite')
@pytest.mark.parametrize('failure', ['filesystem_reply', 'history'])
def test_full_inventory_publishes_committed_destination(tmp_path, monkeypatch, failure):
    import shutil
    from inventory_parser_lib import Config
    from logging_lib import setup_logging
    from tlo_artist_db import load_artist_matcher
    from tlo_bootlist_volume_policy import format_volume_path
    from tlo_inventory_update import read_bootlist
    from tlo_postprocess import postprocess_metadata_outputs
    from tlo_search_path_runner import run_search_path

    db = Path(__file__).resolve().parents[2] / 'TLO_DBs'
    media = Path(__file__).resolve().parents[1] / 'fixtures' / 'build543_silence.flac'
    cfg = Config(False, True, str(tmp_path / 'home'), rename_compliantly=True)
    setup_logging(cfg)
    cfg.tlo_dbs_dir = str(db)
    cfg.artist_sqlite_db_file = str(db / 'artists.sqlite')
    matcher = load_artist_matcher(cfg)
    incoming = tmp_path / 'incoming'
    old = incoming / 'John Lee Hooker 1985-03-30 The Stone.SF,CA.sbd.gen2.davmar77.flac1648 (SBD) [16-48]'
    dest = incoming / NAME
    for idx in (1, 2):
        child = old / f'HOOKER{idx}'
        child.mkdir(parents=True)
        shutil.copyfile(media, child / f'0{idx}.flac')
    (old / 'info.txt').write_text('John Lee Hooker\n1985-03-30\nThe Stone\nSan Francisco, CA\n\n01 Song\n02 Song Two\n', encoding='utf-8')
    if failure == 'filesystem_reply':
        native = rename._rename_noreplace
        def committed_then_denied(left, right):
            native(left, right)
            raise PermissionError(errno.EACCES, 'simulated late access denial')
        monkeypatch.setattr(rename, '_rename_noreplace', committed_then_denied)
    else:
        real = storage.folder_operation_identity_line
        def inaccessible(home, line):
            if storage.folder_operation_key(line):
                raise PermissionError(errno.EACCES, 'simulated journal denial')
            return real(home, line)
        monkeypatch.setattr(storage, 'folder_operation_identity_line', inaccessible)
    try:
        result = run_search_path(cfg, str(incoming), '', 1, volume_label='TEST', log_token='1', artist_matcher=matcher)
        records = result['metadata_records']
        assert len(records) == 1
        assert records[0].main_dir_path == str(dest)
        assert records[0].show_name == NAME
        assert records[0].original_main_dir_path == str(old)
        assert not old.exists() and (dest / 'HOOKER2' / '02.flac').is_file()
        errors = Path(cfg.logs.paths.tag_error).read_text(encoding='utf-8')
        assert 'RENAME_COMPLIANTLY_SKIP:' not in errors
        assert 'ERROR_TAG_TARGET_PREP:' not in errors
        if failure == 'history':
            assert 'WARN_RENAME_HISTORY:' in errors
        else:
            assert 'WARN_RENAME_HISTORY:' not in errors
        success = Path(cfg.logs.paths.tag_success).read_text(encoding='utf-8')
        assert 'RENAME_COMPLIANTLY_SUMMARY: renamed=1 skipped=0' in success
        cfg.current_metadata_records = records
        cfg.current_metadata_records_ready = True
        cfg.current_run_log_tokens = ['1']
        cfg.inventory_path_actions = [{'volume': 'TEST', 'action': 'new', 'path': str(incoming), 'copy_mode': '', 'copy_destination': ''}]
        postprocess_metadata_outputs(cfg)
        assert read_bootlist(cfg.TLOHome) == [dict(Show=NAME, VolumePath=format_volume_path('TEST', str(dest)))]
    finally:
        cfg.logs._close_scope_handlers()


@pytest.mark.requires_reference_db('artists.sqlite', 'cities.sqlite', 'venues.sqlite')
@pytest.mark.parametrize('register_show', [False, True])
def test_direct_selected_rename_keeps_registered_storage_identity(tmp_path, monkeypatch, register_show):
    """Reproduce the actual old-path 'Storage folder is not accessible' failure."""
    import shutil
    from inventory_parser_lib import Config
    from logging_lib import setup_logging
    from tlo_artist_db import load_artist_matcher
    from tlo_bootlist_volume_policy import format_volume_path, volume_key
    from tlo_inventory_update import read_bootlist, write_bootlist
    from tlo_postprocess import postprocess_metadata_outputs
    from tlo_search_path_runner import run_search_path

    db = Path(__file__).resolve().parents[2] / 'TLO_DBs'
    media = Path(__file__).resolve().parents[1] / 'fixtures' / 'build543_silence.flac'
    cfg = Config(False, True, str(tmp_path / 'home'), rename_compliantly=True)
    cfg.storage_identity_enabled = True
    setup_logging(cfg)
    cfg.tlo_dbs_dir = str(db)
    cfg.artist_sqlite_db_file = str(db / 'artists.sqlite')
    matcher = load_artist_matcher(cfg)
    incoming = tmp_path / 'incoming'
    source = incoming / 'John Lee Hooker 1985-03-30 The Stone.SF,CA.sbd.gen2.davmar77.flac1648 (SBD) [16-48]'
    source.mkdir(parents=True)
    dest = incoming / NAME
    shutil.copyfile(media, source / '01.flac')
    (source / 'info.txt').write_text('John Lee Hooker\n1985-03-30\nThe Stone\nSan Francisco, CA\n\n01 Song\n', encoding='utf-8')
    hardware = dict(label='TEST', mount=str(tmp_path), disk_serial='SERIAL-TEST', partition_guid='TEST-GUID', filesystem_uuid='TEST-UUID', kind='local')
    monkeypatch.setattr(storage, 'capture_storage', lambda _path: hardware.copy())
    root = source if register_show else incoming
    ident, entry = storage.resolve_root(cfg.TLOHome, str(root), register=True)
    scope = storage.stored_path(cfg.TLOHome, entry['name'], str(source))
    write_bootlist(cfg.TLOHome, [dict(Show=NAME, VolumePath=format_volume_path(entry['name'], scope))])
    cfg.inventory_path_actions = [dict(volume=entry['name'], volume_key=volume_key(entry['name']), action='reinventory', path=scope, physical_path=str(source), root_id=ident, copy_mode='', copy_destination='')]
    cfg.inventory_loss_callback = lambda message: pytest.fail(message)
    try:
        result = run_search_path(cfg, str(source), '', 1, volume_label=entry['name'], log_token='1', artist_matcher=matcher)
        assert not source.exists() and dest.is_dir()
        assert result['metadata_records'][0].main_dir_path == str(dest)
        cfg.current_metadata_records = result['metadata_records']
        cfg.current_metadata_records_ready = True
        cfg.current_run_log_tokens = ['1']
        postprocess_metadata_outputs(cfg)
        assert cfg.inventory_path_actions[0]['physical_path'] == str(dest)
        assert cfg.inventory_path_actions[0]['path'] == scope  # old scope still reconciles prior rows
        updated = storage.registered_entry(cfg.TLOHome, entry['name'])
        assert updated['generation'] == entry['generation']
        assert updated['prefix'] == entry['prefix']
        assert updated['path'] == str(dest if register_show else incoming)
        expected_path = storage.stored_path(cfg.TLOHome, entry['name'], str(dest))
        rows = read_bootlist(cfg.TLOHome)
        assert rows == [dict(Show=NAME, VolumePath=format_volume_path(entry['name'], expected_path))]
        assert storage.physical_path(updated, updated['path'], expected_path) == str(dest)
    finally:
        cfg.logs._close_scope_handlers()


def test_missing_scope_without_confirmed_rename_still_rejected(tmp_path, monkeypatch):
    import tlo_inventory_guard as guard
    original = str(tmp_path / 'missing')
    different = tmp_path / 'different'; different.mkdir()
    config = SimpleNamespace(TLOHome=str(tmp_path / 'home'), rename_compliantly=True,
                             inventory_path_actions=[dict(physical_path=original, path=original,
                                 volume='TEST', volume_key='test', root_id='registered', action='new')])
    records = [dict(main_dir_path=str(different), original_main_dir_path=str(tmp_path / 'other'), volume_label='TEST')]
    with pytest.raises(storage.StorageIdentityError, match='not accessible'):
        guard.check_final_inventory_loss(config, [], records)
    # A matching move record alone is not sufficient if storage identity differs.
    records[0]['original_main_dir_path'] = original
    monkeypatch.setattr(guard, 'resolve_root', lambda *args: ('different-id', {}))
    with pytest.raises(storage.StorageIdentityError, match='identity changed'):
        guard.check_final_inventory_loss(config, [], records)
