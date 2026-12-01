"""Manual Tweaks show corrections inside protected TLOHome working areas."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.behavior.test_build762_bulk_manual_tweaks import control, row, show
import tlo_manual_updates as MU
from tlo_bootlist_volume_policy import format_volume_path
from tlo_manual_undo import reverse_manual_updates_batch

pytestmark = pytest.mark.behavior
AREAS = ("dups", "staged", "readyForXfer")


@pytest.fixture
def workareas(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for name in (*AREAS, "setlists", "TLO_DBs", "logs", "dups-old"):
        (home / name).mkdir(parents=True)
    monkeypatch.setattr(MU, "os_volume_label_for_path", lambda _p: "Archive")

    def identify(_config, folder):
        assert Path(folder).is_dir()
        return {"show_name": "Parser Guess", "main_dir_path": folder}

    monkeypatch.setattr(MU, "identify_folder_dict", identify)
    return home, SimpleNamespace(TLOHome=str(home))


def test_full_path_batch_work_area_rename_and_undo(tmp_path, workareas):
    home, config = workareas
    old = [show(home / area / f"Old {i}") for i, area in enumerate(AREAS)]
    new = [path.with_name(f"New {i}") for i, path in enumerate(old)]
    MU.write_bootlist(str(home), [row(path) for path in old])
    before = (home / "bootlist.csv").read_bytes()
    for i in range(len(old)):
        (home / "setlists" / f"Old{i}.txt").write_bytes(b"old export\r\n")
    result = MU.apply_manual_updates_file(config, str(control(tmp_path, *zip(old, new))))
    assert result["updated"] == len(AREAS) and not result["errors"], result
    assert MU.read_bootlist(str(home)) == [row(path) for path in new]
    for a, b, item in zip(old, new, result["results"]):
        assert not a.exists()
        assert (b / "01.flac").read_bytes() == b"unchanged media"
        assert Path(item["setlist"]).is_file()
        assert not (home / "setlists" / (a.name.replace(" ", "") + ".txt")).exists()
    assert reverse_manual_updates_batch(str(home), len(AREAS))["reversed"] == len(AREAS)
    assert (home / "bootlist.csv").read_bytes() == before
    for a, b in zip(old, new):
        assert (a / "01.flac").read_bytes() == b"unchanged media"
        assert not b.exists()
        assert (home / "setlists" / (a.name.replace(" ", "") + ".txt")).read_bytes() == b"old export\r\n"


@pytest.mark.parametrize("area", AREAS)
def test_legacy_in_place_correction_in_work_area(workareas, area):
    home, config = workareas
    old = show(home / area / "Old")
    new = old.with_name("New")
    MU.write_bootlist(str(home), [row(old)])
    MU.apply_folder_manual_update(config, str(old), new.name)
    assert not old.exists()
    assert (new / "01.flac").read_bytes() == b"unchanged media"
    assert MU.read_bootlist(str(home)) == [row(new)]
    assert reverse_manual_updates_batch(str(home), 1)["reversed"] == 1
    assert old.is_dir() and not new.exists()


def test_unlisted_nested_work_area_correction(workareas):
    home, config = workareas
    old = show(home / "dups" / "group1" / "Old")
    parent = home / "dups" / "group2"
    parent.mkdir()
    new = parent / "New"
    MU.apply_path_manual_update(config, str(old), str(new))
    assert not old.exists() and (new / "01.flac").is_file()
    assert MU.read_bootlist(str(home)) == [row(new)]


@pytest.mark.parametrize("area", AREAS)
def test_case_only_rename_in_work_area(workareas, area):
    home, config = workareas
    old = show(home / area / "old")
    new = old.with_name("Old")
    MU.write_bootlist(str(home), [row(old)])
    MU.apply_path_manual_update(config, str(old), str(new))
    assert sorted(p.name for p in old.parent.iterdir()) == ["Old"]
    assert MU.read_bootlist(str(home)) == [row(new)]
    assert reverse_manual_updates_batch(str(home), 1)["reversed"] == 1
    assert sorted(p.name for p in old.parent.iterdir()) == ["old"]


@pytest.mark.parametrize("kind", [
    "home", "ancestor", "area-root", "other-root", "database", "logs", "setlists",
    "lookalike", "cross-area", "enter", "leave", "outside-to-protected",
])
def test_protected_home_paths_still_refused(tmp_path, workareas, kind):
    home, config = workareas
    in_area = show(home / "dups" / "Old")
    outside = show(tmp_path / "outside")
    paths = {
        "home": (home, tmp_path / "New"),
        "ancestor": (tmp_path, tmp_path.parent / (tmp_path.name + "-new")),
        "area-root": (home / "dups", home / "dups-new"),
        "other-root": (home / "staged", home / "dups" / "New"),
        "database": (home / "TLO_DBs", home / "New"),
        "logs": (home / "logs", home / "New"),
        "setlists": (home / "setlists", home / "New"),
        "lookalike": (home / "dups-old", home / "dups-old-new"),
        "cross-area": (in_area, home / "staged" / "New"),
        "enter": (outside, home / "dups" / "New"),
        "leave": (in_area, tmp_path / "New"),
        "outside-to-protected": (outside, home / "TLO_DBs" / "New"),
    }
    original, target = paths[kind]
    with pytest.raises(MU.ManualUpdateError, match="TLOHome"):
        MU.apply_path_manual_update(config, str(original), str(target))
    assert original.is_dir() and not target.exists()
    assert not (home / "bootlist.csv").exists()


def test_legacy_protected_home_paths_still_refused(workareas):
    home, config = workareas
    for path in (home, home / "TLO_DBs", *(home / x for x in AREAS)):
        with pytest.raises(MU.ManualUpdateError, match="TLOHome"):
            MU.apply_folder_manual_update(config, str(path), "New")
        assert path.is_dir()


def test_occupied_work_area_destination_refused(workareas):
    home, config = workareas
    old = show(home / "dups" / "Old")
    new = show(old.with_name("New"))
    with pytest.raises(MU.ManualUpdateError, match="Destination already exists"):
        MU.apply_path_manual_update(config, str(old), str(new))
    assert old.is_dir() and new.is_dir()


@pytest.mark.parametrize("redirect", ["root", "nested", "external-alias", "internal-alias"])
def test_work_area_redirections_do_not_bypass_protection(tmp_path, workareas, redirect):
    home, config = workareas
    external = tmp_path / "external"
    external.mkdir()
    if redirect == "root":
        link, destination = home / "dups", external
        link.rmdir()
    elif redirect == "nested":
        link, destination = home / "dups" / "alias", external
    elif redirect == "external-alias":
        link, destination = tmp_path / "alias", home / "dups"
    else:
        link, destination = home / "dups" / "alias", home / "dups" / "real"
        destination.mkdir()
    old_real = show(destination / "parent" / "Old")
    try:
        link.symlink_to(destination, target_is_directory=True)
    except OSError:
        pytest.skip("directory links unavailable")
    old = link / "parent" / "Old"
    new = old.with_name("New")
    with pytest.raises(MU.ManualUpdateError, match="TLOHome"):
        MU.apply_path_manual_update(config, str(old), str(new))
    assert old_real.is_dir() and not new.exists()
    assert not (home / "bootlist.csv").exists()


def test_windows_bootlist_path_exact_canonical_format():
    assert format_volume_path("TEST", r"C:\Users\runneradmin\incoming\Show") == "[TEST] /Users/runneradmin/incoming/Show"
