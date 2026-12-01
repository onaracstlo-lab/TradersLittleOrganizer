"""Regressions for the independently reproduced Build 746 review findings."""
import json
import os
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace
from contextlib import closing

import pytest

import logging_lib
import tlo_storage_identities as storage
import tlo_reverse_folders as reverse
import tlo_inventory_update as update
import tlo_inventory_guard as guard

pytestmark = pytest.mark.behavior


def _copy_logs(tmp_path):
    home = tmp_path / "home"
    orig, dest = tmp_path / "original", tmp_path / "copy"
    for folder in (orig, dest):
        folder.mkdir()
        (folder / "audio.flac").write_bytes(b"music")
    manager = logging_lib.LogManager(str(home))
    manager.start_search_path(str(orig), 1, log_token="T")
    manager.tag_success("TAG_COPY: %s -> %s", orig, dest)
    manager.tag_success("TAG_COPY_COMPLETE: %s -> %s", orig, dest)
    manager._close_scope_handlers()
    return home, orig, dest


def test_copy_replacement_conflict_survives_archive_rewrite(tmp_path):
    home, orig, dest = _copy_logs(tmp_path)
    logging_lib.archive_folder_operations(str(home), ["T"])
    journal = home / "logs" / "folderOperations.log"
    plan = reverse.prepare_reverse_plan(str(dest), tlo_home=str(home), log_path=str(journal))
    stamp = plan.operations[0].completed_ns
    assert stamp
    assert reverse.reverse_folder_operations(plan, dry_run=True).reversed == 1
    (dest / "audio.flac").write_bytes(b"replacement")
    now = time.time_ns() + 2_000_000_000
    os.utime(dest / "audio.flac", ns=(now, now))
    journal.write_text(journal.read_text(encoding="utf-8") + "# refreshed\n", encoding="utf-8")
    os.utime(journal, ns=(now + 10**9, now + 10**9))
    plan = reverse.prepare_reverse_plan(str(dest), tlo_home=str(home), log_path=str(journal))
    assert plan.operations[0].completed_ns == stamp
    assert reverse.reverse_folder_operations(plan).conflicts == 1
    assert (dest / "audio.flac").read_bytes() == b"replacement"
    assert orig.is_dir()


def test_legacy_or_incomplete_copy_is_not_deleted(tmp_path):
    home, orig, dest = _copy_logs(tmp_path)
    log = home / "logs" / "tagsT.txt"
    log.write_text(f"TAG_COPY: {orig} -> {dest}\n", encoding="utf-8")
    result = reverse.reverse_folder_operations(reverse.prepare_reverse_plan(str(dest), tlo_home=str(home), log_path=str(log)))
    assert result.conflicts == 1 and dest.exists()


@pytest.mark.parametrize("placeholder", ["unknown", " NONE ", "n/a", "0", "00000000", "not specified", "{00000000-0000-0000-0000-000000000000}"])
@pytest.mark.parametrize("field", ["disk_serial","disk_unique_id","partition_guid","partition_offset","partition_start_sector","partition_size","filesystem_uuid","filesystem_serial"])
def test_placeholder_is_absent_not_conflicting(field, placeholder):
    hw = {field: placeholder}
    assert not storage._conflict(hw, hw)
    assert not storage._conflict(hw, {field: "real"})
    assert field not in storage._minimal_hardware(hw)


def _hardware(tmp_path, monkeypatch):
    home, disk = tmp_path / "home", tmp_path / "disk"
    root = disk / "Music"
    home.mkdir()
    root.mkdir(parents=True)
    data = {"mount": str(disk), "label": "OS Label", "disk_serial": "serial", "partition_guid": "guid", "filesystem_serial": "00000000"}
    monkeypatch.setattr(storage, "capture_storage", lambda _path: dict(data))
    return home, root, data


def test_markerless_ancestor_gets_marker_after_writable_refresh(tmp_path, monkeypatch):
    home, root, _ = _hardware(tmp_path, monkeypatch)
    sub = root / "Show"
    sub.mkdir()
    create = storage._create_marker
    monkeypatch.setattr(storage, "_create_marker", lambda *_a, **_k: False)
    ident, entry = storage.register_inventory_root(str(home), str(root), suggested_name="My Archive")
    assert entry["name"] == "My Archive"
    assert storage.resolve_root(str(home), str(sub))[1]["path"] == str(root)
    assert storage.register_inventory_root(str(home), str(sub))[0] == ident
    assert len(storage.load_registry(str(home))) == 1
    with pytest.raises(storage.StorageIdentityError, match="already registered"):
        storage.resolve_root(str(home), str(sub), register=True, separate=True)
    monkeypatch.setattr(storage, "_create_marker", create)
    assert storage.register_inventory_root(str(home), str(sub))[0] == ident
    assert storage.read_marker(str(root)) == ident
    assert not (sub / storage.MARKER).exists()


def test_identity_repeat_same_day_no_journal_rewrite(tmp_path, monkeypatch):
    home, root, _ = _hardware(tmp_path, monkeypatch)
    ident, _ = storage.register_inventory_root(str(home), str(root))
    journal = home / "logs" / storage.JOURNAL
    before = journal.read_bytes()
    for _ in range(3):
        assert storage.register_inventory_root(str(home), str(root))[0] == ident
    assert journal.read_bytes() == before


def test_invalid_legacy_registry_and_sqlite_leave_originals(tmp_path, monkeypatch):
    home, root, _ = _hardware(tmp_path, monkeypatch)
    legacy = home / storage.REGISTRY
    legacy.write_text(json.dumps({"schema": 1, "roots": {"bad-id":{"name":"Incomplete"}}}), encoding="utf-8")
    original = legacy.read_bytes()
    with pytest.raises(storage.StorageIdentityError, match="Cannot migrate legacy"):
        storage.register_inventory_root(str(home), str(root))
    assert legacy.read_bytes() == original and not (root / storage.MARKER).exists()
    legacy.unlink()
    (home / "logs").mkdir()
    bad_db = home / "logs" / storage.LEGACY_OPERATIONS
    bad_db.write_bytes(b"corrupt")
    with pytest.raises(storage.StorageIdentityError, match="Cannot migrate legacy"):
        storage.register_inventory_root(str(home), str(root))
    assert bad_db.read_bytes() == b"corrupt"
    assert not (home / "logs" / storage.JOURNAL).exists() and not (root / storage.MARKER).exists()


def test_windows_compare_preserves_original_case(tmp_path, monkeypatch):
    root = tmp_path / "Archive"
    root.mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "nt")
        actual = storage.physical_path({"prefix":"/Shows"}, str(root), "/shows/Grateful Dead/Barton Hall")
    assert actual == str(root / "Grateful Dead" / "Barton Hall")


@pytest.mark.skipif(os.name == "nt", reason="foreign UNC syntax is unsupported on POSIX")
def test_reverse_skips_unrelated_unc_and_reports_count(tmp_path):
    home, orig, dest = _copy_logs(tmp_path)
    log = home / "logs" / "tagsT.txt"
    with log.open("a", encoding="utf-8") as out:
        out.write(r"RENAME_COMPLIANTLY: \\server\share\before -> \\server\share\after" + "\n")
    plan = reverse.prepare_reverse_plan(str(dest), tlo_home=str(home))
    assert plan.skipped_log_lines == 1
    result = reverse.reverse_folder_operations(plan, dry_run=True)
    assert result.reversed == 1 and any("Skipped 1" in m for m in result.messages)
    # Check already reversed before performing identity verification.
    (dest / "audio.flac").unlink()
    dest.rmdir()
    assert reverse.reverse_folder_operations(plan).already_reversed == 1


def test_invalid_archive_token_has_no_side_effect(tmp_path):
    with pytest.raises(ValueError):
        guard._archive_tokens(str(tmp_path), ["1","../other"], "archive")
    assert list(tmp_path.iterdir()) == []


def test_add_shows_multi_folder_discovery_keeps_active_and_tag_logs(tmp_path, monkeypatch):
    import tlo_tag_lib as tag
    home = tmp_path / "home"
    root = tmp_path / "incoming"
    root.mkdir()
    audio = [str(root/"CD1"/"1.flac"), str(root/"CD2"/"2.flac")]
    for path in audio:
        Path(path).parent.mkdir()
        Path(path).write_bytes(b"audio")
    logger = logging_lib.LogManager(str(home))
    logger.start_search_path(str(root), 1, log_token="T")
    logger.tag_success("Prior standalone tag")
    logger.start_search_path(str(root), 2, log_token="4")
    logger.show_metadata("Add Shows metadata")
    paths = logger.paths
    saved = {p.name:p.read_bytes() for p in (home/"logs").glob("*T.*")}
    config = SimpleNamespace(TLOHome=str(home),logs=logger)
    monkeypatch.setattr(update, "_build_single_folder_group",lambda *_a: {"music_dirs": [str(root/"CD1"), str(root/"CD2")], "music_files":audio})
    def discover(cfg, path):
        assert cfg.logs is not logger
        cfg.logs.start_search_path(path,1,log_token="T")
        cfg.logs.tag_success("discovery-only")
        return [{"music_files":audio}]
    monkeypatch.setattr(tag,"_groups_from_inventory_discovery",discover)
    try:
        assert update._add_shows_discovered_group(config,str(root))["music_files"] == audio
        assert logger.current_log_token == "4" and logger.paths == paths
        assert saved == {p.name:p.read_bytes() for p in (home/"logs").glob("*T.*")}
        assert "Add Shows metadata" in Path(paths.show_metadata).read_text(encoding="utf-8")
    finally:
        logger._close_scope_handlers()


def test_bad_venue_display_rejected_and_staging_validation(tmp_path):
    from tlo_venue_sqlite import safe_venue_display
    from tools.stage_venue_database import validate
    from tests.venue_fixture import write_venue_catalog
    bad = "Macadam Building,   Student Union"
    assert safe_venue_display("Macadam Building, Student Union", SimpleNamespace(venue=bad,reason="room")) == "Macadam Building, Student Union"
    master = write_venue_catalog(tmp_path,bad)
    with pytest.raises(ValueError,match="malformed display"):
        validate(master)
    from tools.remediate_reference_masters import venue_fix
    with closing(sqlite3.connect(master)) as db:
        db.execute("CREATE TABLE metadata(key,value)")
        assert venue_fix(db)
        db.commit()
    validate(master)


@pytest.mark.requires_reference_db('cities.sqlite')
def test_external_city_master_quality_and_aliases():
    from match_city import CityMatcher
    db = Path(__file__).resolve().parents[2]/"TLO_DBs"/"cities.sqlite"
    from tools.stage_city_database import validate
    validate(db)
    with CityMatcher(db) as matcher:
        for city,region in (("Seoul","Korea"),("Seol","South Korea"),("Belfast","N. Ireland"),("Tyagarah","NSW"),("Atlanta","Georgia")):
            assert matcher.resolve(city,region)["status"] in ("EXACT","ALIAS")
        for city,region in (("Geißen","Germany"),("Groeningen","Netherlands"),("Manheim","Germany")):
            assert matcher.resolve(city,region)["status"] == "EXACT"


def test_already_reversed_skips_identity_verification(tmp_path, monkeypatch):
    home, orig, dest = _copy_logs(tmp_path)
    plan = reverse.prepare_reverse_plan(str(dest), tlo_home=str(home))
    (dest / "audio.flac").unlink()
    dest.rmdir()
    monkeypatch.setattr(storage, "check_folder_operation", lambda *_a, **_k: pytest.fail("already reversed should not probe storage"))
    assert reverse.reverse_folder_operations(plan).already_reversed == 1
    assert orig.exists()


def test_archive_identity_compaction_preserves_operation_and_generations(tmp_path, monkeypatch):
    home, root, _ = _hardware(tmp_path, monkeypatch)
    ident, entry = storage.register_inventory_root(str(home), str(root))
    journal = home / "logs" / storage.JOURNAL
    old = {**entry, "last_seen": "2026-01-01"}
    newer = {**entry, "last_seen": "2026-01-02"}
    other = {**entry, "last_seen": "2026-01-03", "generation": "other-generation"}
    def line(item):
        return storage._encode(storage.IDENTITY_PREFIX, {"root_id":ident,"entry":item})
    operation = f"RENAME_COMPLIANTLY: {root}/before -> {root}/after\n"
    logging_lib.archive_folder_operations(str(home), (), operation_lines=[line(newer), operation, line(other), line(old)])
    data = journal.read_text(encoding="utf-8")
    assert operation in data
    archived = [storage._identity_record(raw, storage.ARCHIVED_PREFIX)[1] for raw in data.splitlines() if raw.startswith(storage.ARCHIVED_PREFIX)]
    assert len(archived) == 2
    assert {row["last_seen"] for row in archived} == {"2026-01-02","2026-01-03"}


def test_city_quality_gate_refuses_equivalent_duplicates_and_dead_guard(tmp_path):
    from tests._city_fixture import city_db
    from tools.stage_city_database import validate
    p = city_db(tmp_path / "cities.sqlite",[("Seoul","Korea",()),("Seoul","South Korea",())])
    with pytest.raises(ValueError, match="equivalent-region"):
        validate(p)
    p = city_db(p,[("Seoul","South Korea",())])
    with closing(sqlite3.connect(p)) as db:
        db.execute("INSERT INTO fuzzy_review_guards VALUES ('katanga','congo','dead')")
        db.commit()
    with pytest.raises(ValueError, match="dead fuzzy"):
        validate(p)


def test_register_new_and_backup_errors_are_action_specific(tmp_path, monkeypatch):
    home, root, _ = _hardware(tmp_path, monkeypatch)
    _, entry = storage.register_inventory_root(str(home), str(root))
    sub = root / "Show"
    sub.mkdir()
    with pytest.raises(storage.StorageIdentityError, match="unregistered inventory root"):
        storage.resolve_root(str(home),str(sub),register=True,separate=True)
    with pytest.raises(storage.StorageIdentityError, match="copied inventory root"):
        storage.resolve_root(str(home),str(sub),register=True,separate=True,collection_id=entry["collection_id"])


def test_msi_rejects_retired_text_master_in_payload(tmp_path):
    from msi.generate_wix import generate, MANAGED_DATABASES
    stage = tmp_path/"stage"
    db = stage/"TLO_DBs"
    db.mkdir(parents=True)
    (stage/"tlo-main.exe").write_bytes(b"exe")
    for name in MANAGED_DATABASES:
        (db/name).write_bytes(b"db")
    (db/"venues.txt").write_text("retired data", encoding="utf-8")
    with pytest.raises(ValueError,match="Unexpected MSI data payload"):
        generate(stage,tmp_path/"test.wxs","2.0.749")
