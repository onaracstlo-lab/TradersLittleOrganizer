"""External master regression coverage; no production data bundled in source."""
import pickle
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.event_fixture import FIXTURE, write_event_fixture
from tests.behavior.test_build757_event_integration import record, header
from tlo_event_detector import ResolvedShow, detect_event, tribute_context
from tlo_event_vocabulary import event_vocabulary_for_config, refresh_event_vocabulary, parse_event_vocabulary
from tlo_phase23_v2 import _apply_resolved_event
from tools.stage_event_vocabulary import stage
from msi.generate_wix import MANAGED_DATABASES

pytestmark = pytest.mark.behavior


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"], ids=["LF", "CRLF"])
def test_managed_file_reload_and_no_fallback(tmp_path, caplog, newline):
    config = SimpleNamespace(TLOHome=str(tmp_path), add_identified_events=True)
    rec = record(tmp_path)
    header(tmp_path, rec, "Event: River Festival\n01. Song\n")
    missing = refresh_event_vocabulary(config)
    assert not (tmp_path / "TLO_DBs").exists()
    _apply_resolved_event(rec, config)
    assert not rec.event
    assert "new event recognition disabled" in caplog.text
    path = write_event_fixture(tmp_path)
    # Explicitly construct both formats rather than depending on the checkout's
    # autocrlf setting or the OS running pytest.
    data = newline.join(path.read_bytes().splitlines()) + newline
    path.write_bytes(data)
    old = refresh_event_vocabulary(config)
    _apply_resolved_event(rec, config)
    assert rec.event == "River Festival" and path.read_bytes() == data
    # Replace a whole entry, preserving the exact on-disk line endings.
    lines = data.splitlines()
    assert b"festival" in lines
    changed = newline.join(b"gathering" if line == b"festival" else line for line in lines) + newline
    assert changed != data and b"gathering" in changed.splitlines()
    path.write_bytes(changed)
    assert event_vocabulary_for_config(config) is old
    assert pickle.loads(pickle.dumps(old)) == old
    rec = record(tmp_path)
    header(tmp_path, rec, "Event: River Gathering\n01. Song\n")
    fresh = refresh_event_vocabulary(config)
    assert fresh != old and not fresh.triggers.search("River Festival")
    _apply_resolved_event(rec, config)
    assert rec.event == "River Gathering"
    assert path.read_bytes() == changed
    path.write_bytes(b"\xffinvalid")
    refresh_event_vocabulary(config)
    rec = record(tmp_path)
    header(tmp_path, rec, "Event: River Festival\n01. Song\n")
    _apply_resolved_event(rec, config)
    assert not rec.event and path.read_bytes() == b"\xffinvalid"
    assert config.event_vocabulary == missing


@pytest.mark.parametrize("title,wanted", [
    ("River Gathering", True), ("River Gatherings", False),
    ("A+B Showcase", True), ("AAAB Showcase", False), ("Tour Gathering", False),
])
def test_literal_custom_terms_and_exclusions(tmp_path, title, wanted):
    path = write_event_fixture(tmp_path)
    data = path.read_text(encoding="utf-8").replace("[Triggers]", "[Triggers]\ngathering").replace("[Named Events]", "[Named Events]\nA+B Showcase")
    path.write_text(data, encoding="utf-8")
    config = SimpleNamespace(TLOHome=str(tmp_path))
    vocabulary = refresh_event_vocabulary(config)
    show = ResolvedShow("Artist", "2000-01-01", "Venue", "City, TX")
    setlist = tmp_path / "info.txt"
    setlist.write_text(f"Event: {title}\n01. Song\n", encoding="utf-8")
    assert bool(detect_event(show, setlist_files=(str(setlist),), vocabulary=vocabulary).candidate) == wanted


def test_invalid_section_rejected_and_tribute_identity_independent(tmp_path):
    with pytest.raises(ValueError, match="missing section"):
        parse_event_vocabulary("[Triggers]\nfestival")
    with pytest.raises(ValueError, match="repeated section"):
        parse_event_vocabulary(FIXTURE.read_text(encoding="utf-8") + "\n[Triggers]\n")
    path = tmp_path / "tribute.txt"
    path.write_text("Tapestry: Tribute to Carole King\nMystic Lake Casino\nPrior Lake, MN\n2023-01-20\n01. Song\n", encoding="utf-8")
    assert tribute_context(str(path)).performer == "Tapestry"


def test_stage_preserves_exact_bytes_and_rejects_invalid(tmp_path):
    source = tmp_path / "source"
    dist = tmp_path / "dist"
    dist.mkdir()
    origin = write_event_fixture(source)
    out = dist / "TLO_DBs" / "events.txt"
    out.parent.mkdir()
    out.write_bytes(b"old edited user master")
    assert stage(source, dist) == [origin, out]
    assert out.read_bytes() == origin.read_bytes()
    origin.write_bytes(b"invalid")
    with pytest.raises(ValueError):
        stage(source, dist)
    assert out.read_bytes() == FIXTURE.read_bytes()
    assert "events.txt" in MANAGED_DATABASES
    assert not (Path(__file__).resolve().parents[2] / "events.txt").exists()


def test_prior_exact_identity_retained_when_master_changes(tmp_path):
    from tlo_inventory_update import write_bootlist
    from tlo_storage_identities import stored_path
    rec = record(tmp_path)
    rec.volume_label = "TEST"
    old = rec.show_name.replace(rec.date + " ", rec.date + " River Festival ")
    write_bootlist(str(tmp_path), [{"Show": old, "VolumePath": "[TEST] " + stored_path(str(tmp_path), "TEST", rec.main_dir_path)}])
    config = SimpleNamespace(TLOHome=str(tmp_path), add_identified_events=True)
    _apply_resolved_event(rec, config)
    assert rec.show_name == old
    assert not rec.event and any("prior exact catalog identity retained" in x for x in rec.observations)
