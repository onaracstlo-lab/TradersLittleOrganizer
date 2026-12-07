"""Synthetic event reference shared by resolver and CLI regression tests."""
from pathlib import Path
from tlo_event_vocabulary import load_event_vocabulary

FIXTURE = Path(__file__).parent / "fixtures" / "event_test_vocabulary.txt"


def fixture_vocabulary():
    return load_event_vocabulary(FIXTURE)


def write_event_fixture(home):
    target = Path(home) / "TLO_DBs" / "events.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(FIXTURE.read_bytes())
    return target
