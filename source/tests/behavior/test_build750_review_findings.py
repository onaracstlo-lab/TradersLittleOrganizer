"""Regression tests for the Build 749 review; no physical master mutations."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

import logging_lib as logs
import tlo_storage_identities as storage
import tlo_reverse_folders as reverse
from tlo_artist_db import ArtistMatcher, lookup_artist_master_with_status, match_line_to_artists
from tlo_venue_sqlite import safe_venue_display, malformed_venue_display

pytestmark = pytest.mark.behavior


def _scope(tmp_path, monkeypatch):
    home = tmp_path / "home"
    root = tmp_path / "disk"
    home.mkdir()
    root.mkdir()
    hw = {"disk_serial": "real-serial", "partition_guid": "real-guid", "mount": str(root), "label": "Archive"}
    monkeypatch.setattr(storage, "capture_storage", lambda _p: dict(hw))
    return home, root, hw


def _copy(tmp_path, monkeypatch, registered=False):
    home, root, hw = _scope(tmp_path, monkeypatch)
    a, b = root / "Original", root / "Failed Takes"
    for folder in (a, b):
        folder.mkdir()
        (folder / "t01.flac").write_bytes(b"test music")
    if registered:
        storage.register_inventory_root(str(home), str(root))
    logger = logs.LogManager(str(home))
    logger.start_search_path(str(root), 1, log_token="T")
    logger.tag(f"TAG_COPY: {a} -> {b}")
    logger.tag(f"TAG_COPY_COMPLETE: {a} -> {b}")
    logger._close_scope_handlers()
    return home, root, a, b, hw


def test_pre_registration_copy_and_archived_observation(tmp_path, monkeypatch):
    home, root, a, b, _ = _copy(tmp_path, monkeypatch)
    logs.archive_folder_operations(str(home), ["T"])
    storage.register_inventory_root(str(home), str(root))
    p = reverse.prepare_reverse_plan(str(b), tlo_home=str(home), log_path=str(home / "logs" / storage.JOURNAL))
    assert p.operations[0].copy_manifest["t01.flac"][0] == "file"
    assert reverse.reverse_folder_operations(p).reversed == 1
    assert a.is_dir() and not b.exists()


def test_pre_registration_rename_legacy_header(tmp_path, monkeypatch):
    home, root, _ = _scope(tmp_path, monkeypatch)
    original, dest = root / "old", root / "new"
    dest.mkdir()
    folder = home / "logs"
    folder.mkdir()
    log = folder / "tagsT.txt"
    log.write_text(storage.storage_log_header(str(home), str(root)) + f"RENAME_COMPLIANTLY: {original} -> {dest}\n", encoding="utf-8")
    storage.register_inventory_root(str(home), str(root))
    p = reverse.prepare_reverse_plan(str(dest), tlo_home=str(home))
    assert reverse.reverse_folder_operations(p).reversed == 1
    assert original.is_dir()


def test_pre_registration_contradiction_never_overridden(tmp_path, monkeypatch):
    home, root, a, b, hw = _copy(tmp_path, monkeypatch)
    hw["disk_serial"] = "different-serial"
    storage.register_inventory_root(str(home), str(root))
    p = reverse.prepare_reverse_plan(str(b), tlo_home=str(home))
    result = reverse.reverse_folder_operations(p, confirm_unrecorded=lambda _m: pytest.fail("contradiction cannot be overridden"))
    assert result.conflicts == 1 and b.is_dir() and a.is_dir()
    assert any("contradicts" in m for m in result.messages)


def test_missing_historical_evidence_requires_explicit_confirmation(tmp_path, monkeypatch):
    home, root, _ = _scope(tmp_path, monkeypatch)
    original, dest = root / "old", root / "new"
    dest.mkdir()
    (home / "logs").mkdir()
    log = home / "logs" / "tagsT.txt"
    log.write_text(f"RENAME_COMPLIANTLY: {original} -> {dest}\n", encoding="utf-8")
    storage.register_inventory_root(str(home), str(root))
    p = reverse.prepare_reverse_plan(str(dest), tlo_home=str(home))
    r = reverse.reverse_folder_operations(p, confirm_unrecorded=lambda _m: False)
    assert r.conflicts == 1 and dest.is_dir()
    assert any("No historical storage identity" in m for m in r.messages)
    assert reverse.reverse_folder_operations(p, confirm_unrecorded=lambda _m: True).reversed == 1
    assert original.is_dir()


@pytest.mark.parametrize("sidecar", [".DS_Store", "._t01.flac", "Thumbs.db", "desktop.ini", "AlbumArtSmall.jpg"])
def test_copy_sidecars_and_permission_metadata_do_not_block(tmp_path, monkeypatch, sidecar):
    home, _root, a, b, _ = _copy(tmp_path, monkeypatch, registered=True)
    (b / sidecar).write_text("OS metadata", encoding="utf-8")
    os.chmod(b / "t01.flac", 0o600)
    p = reverse.prepare_reverse_plan(str(b), tlo_home=str(home))
    assert reverse.reverse_folder_operations(p, dry_run=True).reversed == 1
    (b / sidecar).unlink()
    assert reverse.reverse_folder_operations(p).reversed == 1 and a.is_dir()


def test_copy_changed_bytes_backdated_and_new_empty_folder_refused(tmp_path, monkeypatch):
    home, _, _, b, _ = _copy(tmp_path, monkeypatch)
    p = reverse.prepare_reverse_plan(str(b), tlo_home=str(home))
    media = b / "t01.flac"
    st = media.stat()
    media.write_bytes(b"new! music")
    os.utime(media, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert reverse.reverse_folder_operations(p).conflicts == 1
    media.write_bytes(b"test music")
    (b / "new folder").mkdir()
    r = reverse.reverse_folder_operations(p)
    assert r.conflicts == 1 and any("new folder" in m for m in r.messages)


def test_missing_completion_reason_not_replacement(tmp_path, monkeypatch):
    home, _, a, b, _ = _copy(tmp_path, monkeypatch)
    log = home / "logs" / "tagsT.txt"
    log.write_text(f"TAG_COPY: {a} -> {b}\n", encoding="utf-8")
    r = reverse.reverse_folder_operations(reverse.prepare_reverse_plan(str(b), tlo_home=str(home), log_path=str(log)))
    assert r.conflicts == 1 and b.is_dir()
    assert any("no reliable copy-completion evidence" in m for m in r.messages)


def test_log_routing_leading_code_not_path(tmp_path, monkeypatch):
    home, *_ = _copy(tmp_path, monkeypatch)
    assert "TAG_COPY_COMPLETE:" in (home / "logs" / "tagsT.txt").read_text(encoding="utf-8")
    assert "TAG_COPY_COMPLETE:" not in (home / "logs" / "tageT.txt").read_text(encoding="utf-8")
    assert logs._tag_line_is_error("TAG_COPY_FAILED: any path")
    assert not logs._tag_line_is_error("TAG_COPY: x -> Failed Takes/file_errors=9")
    assert logs._tag_line_is_error("Complete: folders=1 tagged_files=0 skipped_folders=0 file_errors=1")


def test_legacy_ids_generated_and_bad_entry_skipped_only_on_confirmation(tmp_path, monkeypatch):
    home, root, _ = _scope(tmp_path, monkeypatch)
    ident, bad = str(uuid.uuid4()), str(uuid.uuid4())
    legacy = home / storage.REGISTRY
    raw = {"schema": 1, "roots": {ident: {"name": "Archive", "path": str(root), "prefix": "/disk"}, bad: {"name": "Bad"}}}
    legacy.write_text(json.dumps(raw), encoding="utf-8")
    original = legacy.read_bytes()
    with pytest.raises(storage.StorageIdentityError, match="missing or invalid path"):
        storage.load_registry(str(home))
    assert set(storage.legacy_migration_issues(str(home))) == {bad}
    with pytest.raises(storage.StorageIdentityError):
        storage.skip_legacy_entry(str(home), ident)
    storage.skip_legacy_entry(str(home), bad)
    first = storage.load_registry(str(home))[ident]
    assert uuid.UUID(first["volume_id"]) and uuid.UUID(first["collection_id"])
    assert storage.load_registry(str(home))[ident] == first
    storage.save_registry(str(home), storage.load_registry(str(home)))
    assert legacy.read_bytes() == original and not storage.legacy_migration_issues(str(home))


def test_storage_error_skips_one_path_and_reports_issue(tmp_path, monkeypatch):
    import inventory_list_lib as inv
    from tlo_ux import classify_issue_line
    home, root, _ = _scope(tmp_path, monkeypatch)
    bad = root / "bad"
    good = root / "good"
    bad.mkdir()
    good.mkdir()
    reg = storage.register_inventory_root
    def register(home, path, *args, **kwargs):
        if path == str(bad):
            raise storage.StorageIdentityError("This identification file belongs to another inventory.")
        return reg(home, path, *args, **kwargs)
    monkeypatch.setattr(storage,"register_inventory_root",register)
    messages = []
    monkeypatch.setattr(inv,"console_print",lambda _c,m,**_kw: messages.append(m))
    cfg = SimpleNamespace(TLOHome=str(home),storage_identity_enabled=True)
    items = [(str(bad),"","Bad","disk"),(str(good),"","Good","disk")]
    filtered = inv.apply_existing_volume_actions(cfg, items)
    assert [i[0] for i in filtered] == [str(good)]
    issue = next(classify_issue_line(m) for m in messages if m.startswith("STORAGE_IDENTITY_ERROR"))
    assert issue.path == str(bad) and "Bad" in issue.message


@pytest.mark.parametrize(("user","db"), [
    ("Hart Theater, The Egg","Hart Theater The Egg"),("Pauley Pavilion, UCLA","Pauley Pavilion UCLA"),
    ("Arena, Mohegan Sun Casino","Arena,Mohegan Sun Casino"),("Clifton Park, NY","Clifton Park,NY"),
    ("Men's Gym, SUNY","Men's Gym,SUNY"),("B B King's Blues Club","BB King'S Blues Club")])
def test_venue_punctuation_preserved(user, db):
    assert safe_venue_display(user,SimpleNamespace(venue=db,reason="exact")) == user


@pytest.mark.parametrize("bad", ["King'S Blues Club", "Arena,Mohegan", "1) first venue 2) other venue", "venue, /"])
def test_general_venue_display_validation(bad):
    assert malformed_venue_display(bad)


def _matcher():
    terms = {"bluebirds":{"Bluebirds","Blue Birds"}, "animal":{"Animal","A.N.I.M.A.L."},
             "as":{"A's"}, "be":{"Bockman's Euphio"}, "jam":{"Jam"}, "session":{"Session"},
             "cc":{"Counting Crows"}, "wu":{"Big Wu"}, "grateful dead":{"Grateful Dead"}}
    return ArtistMatcher("fixture",exact_map=terms,master_aliases={m:[m] for values in terms.values() for m in values})


@pytest.mark.parametrize("name", ["Bluebirds","Animal"])
def test_exact_master_beats_colliding_alias(name):
    matcher = _matcher()
    assert lookup_artist_master_with_status(name,matcher) == ("matched",[name])


@pytest.mark.parametrize("line", ["Live As It Happened 1977-05-08", "To be continued", "Jam Session 1985-02-02",
                                  "CC Sabathia tribute", "Wu 2001-01-01"])
def test_opaque_short_common_aliases_not_artist_evidence(line):
    assert match_line_to_artists(line,_matcher()) == []


def test_verified_whole_short_alias_and_embedded_long_artist_preserved():
    assert match_line_to_artists("CC",_matcher()) == [("Counting Crows","CC")]
    assert ("Grateful Dead","Grateful Dead") in match_line_to_artists("Live Grateful Dead 1977-05-08",_matcher())


@pytest.mark.parametrize("placeholder", ["00000", "000000000000000", "FFFFFFFF", "To Be Filled By O.E.M.", "Default String"])
def test_extended_hardware_placeholders(placeholder):
    assert storage._hardware_value(placeholder) == ""
    assert storage._hardware_value("111111") == "111111"  # valid geometry is not discarded


def test_selected_log_skip_count(tmp_path, monkeypatch):
    home, _, a, b, _ = _copy(tmp_path, monkeypatch)
    badlog = home / "logs" / "tagsX.txt"
    badlog.write_text("TAG_COPY: nowhere -> nowhere\n# STORAGE_OPERATION: invalid\n", encoding="utf-8")
    p = reverse.prepare_reverse_plan(str(b), tlo_home=str(home))
    assert p.skipped_log_lines == 0
    assert p.operations[0].source == str(a)


def test_msi_progress_window_is_best_effort():
    script = (Path(__file__).resolve().parents[2] / "msi" / "TLO-MSI-Update-Worker.ps1").read_text(encoding="utf-8")
    progress = script.split("function Start-TloUpdateProgress {",1)[1].split("function Stop-TloUpdateProgress",1)[0]
    assert "throw " not in progress
    assert "Write-TloProgressWarning" in progress
    assert '$runningNames' in script and 'Close these TLO programs to continue' in script
