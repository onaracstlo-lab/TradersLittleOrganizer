"""Missing-tag collision preservation and complete copy/delete outcomes."""
import json
from pathlib import Path

import pytest
from mutagen.flac import FLAC

from inventory_parser_lib import Config
from logging_lib import setup_logging
import tlo_phase23_v2 as phase
from tlo_models import ShowMetadata
from tlo_relationships import _venue_key
from tlo_tag_lib import CopyDeleteCleanupError
from tests.behavior.test_build771_copy_delete_identity import (
    _fake_metadata, _matcher, _media, _post, _run,
)

pytestmark = pytest.mark.behavior


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    config = Config(False, True, str(home), rename_compliantly=True)
    setup_logging(config)
    yield config, target
    config.logs._close_scope_handlers()


def _rows(path):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if not line.startswith("#")]


@pytest.mark.parametrize("artist_tag,expected", [(None, True), ("Other Artist", False)])
def test_lone_legacy_copy_with_independent_header(tmp_path, env, artist_tag, expected):
    config, target = env
    root = tmp_path / "source"
    show = root / "Artist 2000-01-01 Venue Boston, MA (copy1)"
    audio = _media(show, "Artist", "Old album")
    tags = FLAC(audio)
    tags.pop("album")
    if artist_tag is None:
        tags.pop("artist")
    else:
        tags["artist"] = artist_tag
    tags.save()
    original = audio.read_bytes()
    (show / "info.txt").write_text("Artist\n2000-01-01\nVenue\nBoston, MA\n\n01 Song\n", encoding="utf-8")
    result = _run(config, root, target, _matcher("Artist", "Other Artist"))
    if expected:
        assert not show.exists()
        assert (target / show.name / audio.name).read_bytes() == original
        record = result["metadata_records"][0]
        assert record.relationship_kind == "uncertain"
        assert "(collision1)" in record.show_name
        assert result["copy_delete_outcomes"][0]["status"] == "moved_untagged"
    else:
        assert audio.read_bytes() == original
        assert not list(target.iterdir())
        assert result["copy_delete_outcomes"][0]["status"] == "skipped"


@pytest.mark.parametrize("header", [
    "Artist\nOther Artist\n2000-01-01",
    "Artist\n2000-01-01\n2000-01-02",
    "Artist\nSource: acquired 2000-01-01",
])
def test_independent_header_must_be_unambiguous(tmp_path, header):
    path = tmp_path / "info.txt"
    path.write_text(header, encoding="utf-8")
    record = ShowMetadata(1, "Artist", str(tmp_path), str(path), 1,
                          artist="Artist", date="2000-01-01")
    assert not phase._copy_delete_setlist_identity(record, _matcher("Artist", "Other Artist"))


def test_transfer_and_retention_accounted_separately(tmp_path, env, monkeypatch):
    config, target = env
    root = tmp_path / "source"
    good = root / "Main Artist 2000-01-01 Venue"
    bad = root / "Opening Artist mystery"
    _media(good, "Main Artist", good.name)
    before = _media(bad, "Opening Artist", bad.name).read_bytes()
    monkeypatch.setattr(phase, "_extract_metadata_for_group",
                        lambda c, g, m: _fake_metadata(g, unresolved=g["main_dir_name"].startswith("Opening")))
    result = _run(config, root, target, _matcher("Main Artist", "Opening Artist"))
    paths = _post(config, target)
    rows = _rows(paths["copy_delete_reconciliation"])
    assert len(rows) == len(result["copy_delete_outcomes"]) == 2
    statuses = {r["source"]: r for r in rows}
    assert statuses[str(good)]["status"] == "transferred"
    assert Path(statuses[str(good)]["destination"]).is_dir()
    assert statuses[str(bad)]["status"] == "skipped"
    assert (bad / "01.flac").read_bytes() == before
    assert _rows(paths["copy_delete_issues"]) == [statuses[str(bad)]]
    assert not good.exists()


def test_cleanup_review_records_actual_destination(tmp_path, env, monkeypatch):
    config, target = env
    root = tmp_path / "source"
    show = root / "Main Artist 2000-01-01 Venue"
    _media(show, "Main Artist", show.name)
    monkeypatch.setattr(phase, "_extract_metadata_for_group", lambda c, g, m: _fake_metadata(g))
    import tlo_tag_lib
    destination = target / show.name
    def fail(*args, **kwargs):
        raise CopyDeleteCleanupError("verified destination; cleanup failed", str(destination))
    monkeypatch.setattr(tlo_tag_lib, "prepare_inventory_copy_delete_target", fail)
    result = _run(config, root, target, _matcher("Main Artist"))
    assert not result["metadata_records"]
    row = result["copy_delete_outcomes"][0]
    assert row["status"] == "cleanup_review" and row["destination"] == str(destination)


def test_venue_spelling_equivalence():
    assert _venue_key("The Historic Rialto Theatre") == _venue_key("Historic Rialto Theater")
    assert _venue_key("Arts Centre") == _venue_key("Arts Center")
    assert _venue_key("Central Theater") != _venue_key("Arts Center")
