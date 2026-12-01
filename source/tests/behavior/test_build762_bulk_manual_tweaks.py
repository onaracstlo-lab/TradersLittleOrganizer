"""Full-path Manual Tweaks batches: physical moves, catalog, undo and safety."""
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

import tlo_manual_updates as MU
from tlo_bootlist_volume_policy import format_volume_path
from tlo_manual_undo import reverse_manual_update, reverse_manual_updates_batch
from tlo_postprocess import _normalized_setlist_base

pytestmark = pytest.mark.behavior


def show(path):
    path.mkdir(parents=True)
    (path / "01.flac").write_bytes(b"unchanged media")
    (path / "info.txt").write_text("Original source setlist\n", encoding="utf-8")
    return path


def control(tmp_path, *pairs):
    path = tmp_path / "manual.txt"
    path.write_text("# Bulk corrections\n\n" + "".join(f'"{old}" ::: "{new}"\n' for old, new in pairs),
                    encoding="utf-8-sig")
    return path


def row(path, name=None, volume="Archive"):
    return {"Show": name or path.name, "VolumePath": format_volume_path(volume, str(path))}


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "setlists").mkdir(parents=True)
    monkeypatch.setattr(MU, "os_volume_label_for_path", lambda _p: "Archive")
    calls = []
    def identify(_cfg, folder):
        calls.append(folder)
        assert Path(folder).is_dir()
        return {"show_name": "Parser Guess", "main_dir_path": folder,
                "event": "Unrequested Festival"}
    monkeypatch.setattr(MU, "identify_folder_dict", identify)
    return home, SimpleNamespace(TLOHome=str(home)), calls


def test_same_parent_and_cross_parent_batch_replaces_exact_rows_and_undo_chain(tmp_path, fixture):
    home, config, calls = fixture
    old1 = show(tmp_path / "a" / "Old One")
    old2 = show(tmp_path / "a" / "Old Two")
    new1 = old1.parent / "New One"
    parent = tmp_path / "b"
    parent.mkdir()
    new2 = parent / "New Two"
    unrelated = show(tmp_path / "other" / "Old One")
    # There is another identical show; its shared old export must survive.
    rows = [row(old1), row(old2), row(unrelated), row(old2, volume="Different volume")]
    MU.write_bootlist(str(home), rows)
    before = (home / "bootlist.csv").read_bytes()
    for title in ("Old One", "Old Two"):
        (home / "setlists" / (_normalized_setlist_base(title) + ".txt")).write_text(title, encoding="utf-8")
    unidentified = home / "unidentifiedShows.txt"
    unidentified.write_text(f"{old1}\n{unrelated}\n", encoding="utf-8")
    unresolved_before = unidentified.read_bytes()
    result = MU.apply_manual_updates_file(config, str(control(tmp_path, (old1, new1), (old2, new2))))
    assert result["updated"] == 2 and not result["errors"]
    assert calls == [str(new1), str(new2)]
    assert not old1.exists() and not old2.exists()
    assert (new1 / "01.flac").read_bytes() == (new2 / "01.flac").read_bytes() == b"unchanged media"
    assert row(new1) in MU.read_bootlist(str(home))
    assert row(new2) in MU.read_bootlist(str(home))
    assert row(old1) not in MU.read_bootlist(str(home))
    assert row(old2) not in MU.read_bootlist(str(home))
    assert row(unrelated) in MU.read_bootlist(str(home))
    assert row(old2, volume="Different volume") in MU.read_bootlist(str(home))
    assert str(unrelated) in unidentified.read_text(encoding="utf-8")
    assert str(old1) not in unidentified.read_text(encoding="utf-8")
    assert (home / "setlists" / "OldOne.txt").is_file()
    assert (home / "setlists" / "OldTwo.txt").is_file()
    assert list((home / "setlists").glob("New*.txt"))
    assert reverse_manual_updates_batch(str(home), 2, dry_run=True)["planned"] == 2
    assert reverse_manual_updates_batch(str(home), 2)["reversed"] == 2
    assert old1.is_dir() and old2.is_dir() and not new1.exists() and not new2.exists()
    assert (home / "bootlist.csv").read_bytes() == before
    assert unidentified.read_bytes() == unresolved_before


def test_unidentified_and_unlisted_physical_folders_can_be_moved(tmp_path, fixture):
    home, config, _ = fixture
    old = show(tmp_path / "library" / "Mystery")
    other = show(tmp_path / "other" / "Mystery")
    new = old.parent / "Identified"
    unlisted = show(tmp_path / "library" / "Unlisted")
    new_unlisted = unlisted.parent / "New Show"
    (home / "unidentifiedShows.txt").write_text(f"{old}\n{other}\n", encoding="utf-8")
    result = MU.apply_manual_updates_file(config, str(control(tmp_path, (old, new), (unlisted, new_unlisted))))
    assert result["updated"] == 2 and not result["errors"]
    assert not old.exists() and not unlisted.exists()
    assert MU.read_bootlist(str(home)) == [row(new), row(new_unlisted)]
    assert (home / "unidentifiedShows.txt").read_text(encoding="utf-8").splitlines() == [str(other)]
    assert reverse_manual_updates_batch(str(home), 2)["reversed"] == 2
    assert not (home / "bootlist.csv").exists()
    assert old.is_dir() and unlisted.is_dir()


def test_obsolete_export_removed_and_exact_bytes_restored(tmp_path, fixture):
    home, config, _ = fixture
    old = show(tmp_path / "music" / "Old Show")
    new = old.parent / "New Show"
    MU.write_bootlist(str(home), [row(old)])
    old_export = home / "setlists" / "OldShow.txt"
    old_export.write_bytes(b"old export\r\n")
    result = MU.apply_path_manual_update(config, str(old), str(new))
    assert not old_export.exists()
    assert Path(result["setlist"]).is_file()
    reverse_manual_update(str(new), tlo_home=str(home), log_path=result["undo_journal"])
    assert old_export.read_bytes() == b"old export\r\n"
    assert not Path(result["setlist"]).exists()


@pytest.mark.parametrize("problem", ["duplicate_source", "duplicate_target", "chain", "swap", "nested", "identical"])
def test_plan_conflicts_rejected_before_any_rename(tmp_path, fixture, problem):
    home, config, _ = fixture
    a = show(tmp_path / "a")
    b = show(tmp_path / "b")
    x, y = tmp_path / "x", tmp_path / "y"
    pairs = {"duplicate_source": [(a, x), (a, y)],
             "duplicate_target": [(a, x), (b, x)],
             "chain": [(a, x), (x, y)],
             "swap": [(a, b), (b, a)],
             "nested": [(a, x), (a / "Disc1", y)],
             "identical": [(a, a)]}[problem]
    with pytest.raises(MU.ManualUpdateError):
        MU.apply_manual_updates_file(config, str(control(tmp_path, *pairs)))
    assert a.is_dir() and b.is_dir() and not x.exists() and not y.exists()
    assert not (home / "bootlist.csv").exists()


@pytest.mark.parametrize("suffix", ["relative", "a/../b", "bad?name", "CON", "trail.", ""])
def test_invalid_new_paths_rejected(tmp_path, fixture, suffix):
    _home, config, _ = fixture
    a = show(tmp_path / "a")
    # Relative and empty fields (others absolute).
    new = suffix if suffix in ("relative", "") else str(tmp_path / suffix)
    path = tmp_path / "list.txt"
    path.write_text(f'{a} ::: {new}\n', encoding="utf-8")
    with pytest.raises(MU.ManualUpdateError, match="Line 1"):
        MU.apply_manual_updates_file(config, str(path))
    assert a.is_dir()


def test_mixed_legacy_and_full_paths_refused_before_mutation(tmp_path, fixture):
    _home, config, _ = fixture
    a = show(tmp_path / "a")
    b = show(tmp_path / "b")
    path = tmp_path / "list.txt"
    path.write_text(f"{a} ::: {tmp_path / 'x'}\n{b} ----> New B\n", encoding="utf-8")
    with pytest.raises(MU.ManualUpdateError, match="not both"):
        MU.apply_manual_updates_file(config, str(path))
    assert a.is_dir() and b.is_dir()


def test_existing_target_missing_source_stale_destination_isolated(tmp_path, fixture):
    home, config, _ = fixture
    a = show(tmp_path / "a")
    b = show(tmp_path / "b")
    c = show(tmp_path / "c")
    d = show(tmp_path / "d")
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    stale = tmp_path / "stale"
    missing = tmp_path / "missing"
    new = tmp_path / "new"
    MU.write_bootlist(str(home), [row(a), row(b), row(c), row(d), row(stale)])
    result = MU.apply_manual_updates_file(config, str(control(tmp_path, (a, occupied),
                                                            (missing, tmp_path / "x"), (b, stale),
                                                            (c, tmp_path / "absent-parent" / "new"),
                                                            (d, new))))
    assert result["updated"] == 1 and len(result["errors"]) == 4
    assert occupied.is_dir() and not list(occupied.iterdir())
    assert a.is_dir() and b.is_dir() and c.is_dir() and new.is_dir() and not d.exists()
    assert row(stale) in MU.read_bootlist(str(home))


def test_atomic_rename_rejects_target_created_after_preflight(tmp_path, fixture, monkeypatch):
    home, config, _ = fixture
    old = show(tmp_path / "old")
    dest = tmp_path / "new"
    MU.write_bootlist(str(home), [row(old)])
    before = (home / "bootlist.csv").read_bytes()
    original_rename = MU.rename_folder_exact_case
    def race(source, target, **kwargs):
        Path(target).mkdir()
        return original_rename(source, target, **kwargs)
    monkeypatch.setattr(MU, "rename_folder_exact_case", race)
    with pytest.raises(MU.ManualUpdateError, match="Unable to move"):
        MU.apply_path_manual_update(config, str(old), str(dest))
    assert old.is_dir() and dest.is_dir() and not list(dest.iterdir())
    assert (home / "bootlist.csv").read_bytes() == before


def test_failed_inventory_commit_restores_folder_catalog_unidentified_and_exports(tmp_path, fixture, monkeypatch):
    home, config, _ = fixture
    old = show(tmp_path / "old")
    parent = tmp_path / "parent"
    parent.mkdir()
    dest = parent / "new"
    MU.write_bootlist(str(home), [row(old)])
    before = (home / "bootlist.csv").read_bytes()
    (home / "unidentifiedShows.txt").write_text(str(old) + "\n", encoding="utf-8")
    old_export = home / "setlists" / "old.txt"
    old_export.write_bytes(b"legacy\r\n")
    monkeypatch.setattr(MU, "write_bootlist", lambda *_a: (_ for _ in ()).throw(OSError("commit blocked")))
    with pytest.raises(MU.ManualUpdateError, match="commit blocked"):
        MU.apply_path_manual_update(config, str(old), str(dest))
    assert old.is_dir() and not dest.exists()
    assert (home / "bootlist.csv").read_bytes() == before
    assert (home / "unidentifiedShows.txt").read_text(encoding="utf-8").splitlines() == [str(old)]
    assert old_export.read_bytes() == b"legacy\r\n"
    assert list((home / "setlists").iterdir()) == [old_export]


def test_incomplete_rollback_stops_remaining_moves(tmp_path, fixture, monkeypatch):
    home, config, _ = fixture
    old = show(tmp_path / "old")
    other = show(tmp_path / "other")
    dest = tmp_path / "new"
    next_dest = tmp_path / "next"
    MU.write_bootlist(str(home), [row(old), row(other)])
    monkeypatch.setattr(MU, "identify_folder_dict", lambda *_a: (_ for _ in ()).throw(OSError("identify blocked")))
    original_rename = MU.rename_folder_exact_case
    def fail_rollback(source, target, **kwargs):
        if source == str(dest):
            raise OSError("rollback blocked")
        return original_rename(source, target, **kwargs)
    monkeypatch.setattr(MU, "rename_folder_exact_case", fail_rollback)
    result = MU.apply_manual_updates_file(config, str(control(tmp_path, (old, dest), (other, next_dest))))
    assert result["updated"] == 0
    assert "Automatic rollback was incomplete" in result["errors"][0]["error"]
    assert "Not attempted" in result["errors"][1]["error"]
    assert dest.is_dir() and other.is_dir() and not next_dest.exists()


def test_destination_case_only_and_reverse(tmp_path, fixture):
    home, config, _ = fixture
    old = show(tmp_path / "lowercase")
    dest = tmp_path / "Lowercase"
    MU.write_bootlist(str(home), [row(old)])
    result = MU.apply_manual_updates_file(config, str(control(tmp_path, (old, dest))))
    assert result["updated"] == 1
    assert dest.name in os.listdir(tmp_path)
    assert old.name not in os.listdir(tmp_path)
    assert reverse_manual_updates_batch(str(home), 1)["reversed"] == 1
    assert old.name in os.listdir(tmp_path)
    assert dest.name not in os.listdir(tmp_path)


def test_registered_destination_recalculates_canonical_storage(tmp_path, fixture, monkeypatch):
    home, config, _ = fixture
    import tlo_storage_identities as storage
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    old = show(a / "Old")
    dest = b / "New"
    monkeypatch.setattr(storage, "has_storage_identities", lambda _home: True)
    def canonical(_home, path):
        p = Path(path)
        return ("RootA", "/registered-a/" + p.name) if p.parent == a else ("RootB", "/registered-b/" + p.name)
    monkeypatch.setattr(storage, "storage_name_and_path", canonical)
    source_row = {"Show": "Old", "VolumePath": "[RootA] /registered-a/Old"}
    MU.write_bootlist(str(home), [source_row])
    MU.apply_path_manual_update(config, str(old), str(dest))
    assert MU.read_bootlist(str(home)) == [{"Show": "New", "VolumePath": "[RootB] /registered-b/New"}]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture; Windows reparse checks in code")
def test_link_and_tlohome_protection(tmp_path, fixture):
    home, config, _ = fixture
    original = show(tmp_path / "old")
    link = tmp_path / "link"
    link.symlink_to(original, target_is_directory=True)
    with pytest.raises(MU.ManualUpdateError, match="existing real show"):
        MU.apply_path_manual_update(config, str(link), str(tmp_path / "new"))
    with pytest.raises(MU.ManualUpdateError, match="TLOHome"):
        MU.apply_path_manual_update(config, str(home), str(tmp_path / "new"))
    assert original.is_dir() and home.is_dir()


@pytest.mark.parametrize("area", [None, "dups", "staged", "readyForXfer"])
@pytest.mark.parametrize("update_tags", [False, True])
def test_real_normal_inventory_on_new_leaf(tmp_path, monkeypatch, update_tags, area):
    from inventory_parser_lib import Config
    from tests.venue_fixture import write_venue_catalog
    home = tmp_path / "home"
    db = home / "TLO_DBs"
    db.mkdir(parents=True)
    with closing(sqlite3.connect(db / "artists.sqlite")) as conn, conn:
        conn.executescript("""
          CREATE TABLE artists (artist_id INTEGER PRIMARY KEY, source_row_number INTEGER NOT NULL UNIQUE, master_name TEXT NOT NULL);
          CREATE TABLE aliases (alias_id INTEGER PRIMARY KEY, artist_id INTEGER NOT NULL, alias_text TEXT NOT NULL, alias_order INTEGER NOT NULL);
          CREATE TABLE terms (term_id INTEGER PRIMARY KEY, artist_id INTEGER NOT NULL, term_text TEXT NOT NULL, term_type TEXT NOT NULL, term_order INTEGER NOT NULL);
          INSERT INTO artists VALUES (1,1,'Grateful Dead');
          INSERT INTO aliases VALUES (1,1,'Grateful Dead',1);
          INSERT INTO terms VALUES (1,1,'Grateful Dead','master',0);
        """)
    write_venue_catalog(db, "Barton Hall\n")
    old = (home / area if area else tmp_path / "collection") / "Old"
    old.mkdir(parents=True)
    dest = old.parent / "Grateful Dead 1977-05-08 Barton Hall Ithaca, NY"
    fixture_file = Path(__file__).resolve().parents[1] / "fixtures" / "build543_silence.flac"
    shutil.copy2(fixture_file, old / "01.flac")
    from mutagen.flac import FLAC
    if update_tags:
        original_tags = FLAC(old / "01.flac")
        original_tags["artist"] = ["Old artist"]
        original_tags["album"] = ["Old album"]
        original_tags.save()
    (old / "info.txt").write_text("Grateful Dead\n1977-05-08\nBarton Hall\nIthaca, NY\n01. Scarlet Begonias\n", encoding="utf-8")
    monkeypatch.setattr(MU, "os_volume_label_for_path", lambda _p: "Archive")
    MU.write_bootlist(str(home), [row(old)])
    config = Config(debug=False, silent=True, TLOHome=str(home), compliant=True)
    result = MU.apply_path_manual_update(config, str(old), str(dest), update_tags=update_tags)
    assert MU.read_bootlist(str(home)) == [row(dest)]
    assert Path(result["setlist"]).is_file()
    assert "Grateful Dead" in Path(result["setlist"]).read_text(encoding="utf-8")
    if update_tags:
        tags = FLAC(dest / "01.flac")
        assert tags["artist"] == ["Grateful Dead"]
        assert "1977-05-08" in tags["album"][0] and "Barton Hall" in tags["album"][0]
        expected_tags = dict(tags.tags.as_dict())
    else:
        assert (dest / "01.flac").read_bytes() == fixture_file.read_bytes()
    assert not old.exists()
    reverse_manual_update(str(dest), tlo_home=str(home), log_path=result["undo_journal"])
    if update_tags:
        tags = FLAC(old / "01.flac")
        assert tags["artist"] == ["Old artist"]
        assert tags["album"] == ["Old album"]
        # The new path-pair branch must use the same optional tag identity as
        # the established single-folder workflow.
        legacy = MU.apply_folder_manual_update(config, str(old), dest.name, update_tags=True)
        assert FLAC(dest / "01.flac").tags.as_dict() == expected_tags
        reverse_manual_update(str(dest), tlo_home=str(home), log_path=legacy["undo_journal"])
        # A late failure after real tagging must restore the original values.
        with monkeypatch.context() as patch:
            def blocked(*_args):
                raise OSError("forced tag rollback test")
            patch.setattr(MU, "write_bootlist", blocked)
            with pytest.raises(MU.ManualUpdateError, match="forced tag rollback test") as error:
                MU.apply_path_manual_update(config, str(old), str(dest), update_tags=True)
            assert not isinstance(error.value, MU.ManualUpdateRollbackError)
        assert old.is_dir() and not dest.exists()
        assert FLAC(old / "01.flac")["artist"] == ["Old artist"]
        assert FLAC(old / "01.flac")["album"] == ["Old album"]


def test_gui_uses_explicit_paths_without_unidentified_prompts():
    source = (Path(__file__).resolve().parents[2] / "tlo-main.py").read_text(encoding="utf-8")
    section = source[source.index("class ManualUpdatesWindow:"):source.index("class AddToInventoryWindow:")]
    assert "Original full folder path ::: New full folder path" in section
    assert section.index("if item.destination_path:") < section.index("kind = manual_update_source_kind")
    assert "with inventory_operation_lock(self.config.TLOHome):" in section
    assert "Dry Run is selected" in section


def test_same_leaf_can_move_to_another_parent(tmp_path, fixture):
    home, config, calls = fixture
    old = show(tmp_path / "a" / "Same")
    parent = tmp_path / "b"
    parent.mkdir()
    dest = parent / old.name
    MU.write_bootlist(str(home), [row(old)])
    result = MU.apply_path_manual_update(config, str(old), str(dest))
    assert MU.read_bootlist(str(home)) == [row(dest)]
    assert calls == [str(dest)]
    reverse_manual_update(str(dest), tlo_home=str(home), log_path=result["undo_journal"])
    assert old.is_dir() and not dest.exists()


def test_cross_device_and_dry_run_reject_without_mutation(tmp_path, fixture, monkeypatch):
    _, config, calls = fixture
    old = show(tmp_path / "a" / "Old")
    parent = tmp_path / "b"
    parent.mkdir()
    dest = parent / "New"
    config.dry_run = True
    with pytest.raises(MU.ManualUpdateError, match="Dry Run"):
        MU.apply_path_manual_update(config, str(old), str(dest))
    config.dry_run = False
    real_stat = os.stat
    def different_device(path, *args, **kwargs):
        original = real_stat(path, *args, **kwargs)
        if os.fspath(path) == str(parent):
            fields = list(original)
            fields[2] += 1
            return os.stat_result(fields)
        return original
    monkeypatch.setattr(MU.os, "stat", different_device)
    with pytest.raises(MU.ManualUpdateError, match="Cross-filesystem"):
        MU.apply_path_manual_update(config, str(old), str(dest))
    assert old.is_dir() and not dest.exists() and not calls


def test_failure_after_catalog_write_restores_exact_prior_state(tmp_path, fixture, monkeypatch):
    home, config, _ = fixture
    old = show(tmp_path / "Old")
    dest = tmp_path / "New"
    unidentified = home / "unidentifiedShows.txt"
    unidentified.write_bytes((str(old) + "\r\n").encode("utf-8"))
    unresolved_before = unidentified.read_bytes()
    MU.write_bootlist(str(home), [row(old)])
    bootlist_before = (home / "bootlist.csv").read_bytes()
    old_export = home / "setlists" / "Old.txt"
    old_export.write_bytes(b"original\r\n")
    def blocked(*_args):
        raise OSError("unidentified commit blocked")
    monkeypatch.setattr(MU, "_atomic_write_bytes", blocked)
    with pytest.raises(MU.ManualUpdateError, match="unidentified commit blocked") as error:
        MU.apply_path_manual_update(config, str(old), str(dest))
    assert not isinstance(error.value, MU.ManualUpdateRollbackError)
    assert old.is_dir() and not dest.exists()
    assert unidentified.read_bytes() == unresolved_before
    assert (home / "bootlist.csv").read_bytes() == bootlist_before
    assert old_export.read_bytes() == b"original\r\n"
    assert list((home / "setlists").iterdir()) == [old_export]


def test_explicit_destination_leaf_must_not_change_during_validation(tmp_path, fixture):
    _, config, _ = fixture
    old = show(tmp_path / "Old")
    dest = tmp_path / " New"
    with pytest.raises(MU.ManualUpdateError, match="must not require trimming"):
        MU.apply_path_manual_update(config, str(old), str(dest))
    assert old.is_dir() and not dest.exists()
