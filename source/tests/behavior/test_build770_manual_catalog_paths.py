"""The stored bootlist namespace must not inherit the host OS path separators."""
import ntpath
import posixpath
from types import SimpleNamespace

import pytest

import tlo_manual_updates as MU
from tests.behavior.test_build762_bulk_manual_tweaks import row, show
from tlo_manual_undo import reverse_manual_updates_batch

pytestmark = pytest.mark.behavior


@pytest.mark.parametrize("host_path", [ntpath, posixpath], ids=["windows", "posix"])
@pytest.mark.parametrize("old,expected", [
    ("[Archive] /Users/runneradmin/home/dups/Old", "[Archive] /Users/runneradmin/home/dups/New"),
    (r"[Archive] /Users/runneradmin/home/staged\Old", "[Archive] /Users/runneradmin/home/staged/New"),
    (r"[Archive] \Users\runneradmin\home\readyForXfer\Old", "[Archive] /Users/runneradmin/home/readyForXfer/New"),
    ("[Registered Library] /mnt/e/Music/Old", "[Registered Library] /mnt/e/Music/New"),
    ("[UNC:server/share] /Music/Old", "[UNC:server/share] /Music/New"),
    ("[] /Old", "[] /New"),
    ("[Archive] Old", "[Archive] New"),
    ("/Music/Old", "/Music/New"),
    (r"[Archive] D:\Backup\Old", r"[Archive] D:\Backup\New"),
    ("[Archive] D:/Backup/Old", "[Archive] D:/Backup/New"),
    (r"[UNC:server/share] \\server\share\Old", r"[UNC:server/share] \\server\share\New"),
    ("[Archive] /mnt/d/Backup/Old", "[Archive] /mnt/d/Backup/New"),
    ("[Archive] /Music/Old/", "[Archive] /Music/New"),
    ("[Archive] /", "[Archive] /New"),
    ("[Archive] D:/", "[Archive] D:/New"),
    ("[UNC:server/share] //server/share/Old", "[UNC:server/share] //server/share/New"),
])
def test_manual_catalog_leaf_uses_storage_paths_not_native_join(monkeypatch, host_path, old, expected):
    # Patch only this module's view of os; other modules and pytest remain
    # native. This catches Windows's ntpath.join behavior on Linux or macOS.
    monkeypatch.setattr(MU, "os", SimpleNamespace(path=host_path))
    assert MU._replace_volume_path_leaf(old, "Old", "New") == expected


@pytest.mark.parametrize("area", ["dups", "staged", "readyForXfer"])
def test_legacy_mixed_separator_row_repaired_and_undo_is_exact(tmp_path, monkeypatch, area):
    home = tmp_path / "home"
    (home / "setlists").mkdir(parents=True)
    old = show(home / area / "Old")
    new = old.with_name("New")
    original_row = row(old)
    # Reproduce the old Windows bug without requiring a Windows filesystem.
    parent, leaf = original_row["VolumePath"].rsplit("/", 1)
    malformed = {"Show": "Old", "VolumePath": parent + "\\" + leaf}
    MU.write_bootlist(str(home), [malformed])
    before = (home / "bootlist.csv").read_bytes()
    monkeypatch.setattr(MU, "os_volume_label_for_path", lambda _p: "Archive")
    monkeypatch.setattr(MU, "identify_folder_dict",
                        lambda _cfg, path: {"show_name": "Parser Guess", "main_dir_path": path})
    MU.apply_folder_manual_update(SimpleNamespace(TLOHome=str(home)), str(old), new.name)
    assert not old.exists() and (new / "01.flac").read_bytes() == b"unchanged media"
    assert MU.read_bootlist(str(home)) == [row(new)]
    assert row(new)["VolumePath"].encode("utf-8") in (home / "bootlist.csv").read_bytes()
    assert reverse_manual_updates_batch(str(home), 1)["reversed"] == 1
    assert old.is_dir() and not new.exists()
    assert (home / "bootlist.csv").read_bytes() == before
