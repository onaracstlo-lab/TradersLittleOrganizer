"""Tiny SQLite fixtures; no text venue master is required by tests."""
import sqlite3
from contextlib import closing
from tlo_venue_matcher import key

def write_venue_catalog(directory, venues):
    from pathlib import Path
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "venues.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            PRAGMA user_version=1;
            CREATE TABLE IF NOT EXISTS names(spelling TEXT, normalized_key TEXT, display_name TEXT, anchor TEXT, strength TEXT, kind TEXT, institution TEXT);
            CREATE TABLE IF NOT EXISTS locations(normalized_key TEXT, city_key TEXT, state_key TEXT, display_name TEXT);
        """)
        conn.execute("DELETE FROM names")
        conn.executemany("INSERT INTO names VALUES(?,?,?,?,?,?,?)",
            [(v.strip(),key(v),v.strip(),v.strip(),"strong","master","") for v in venues.splitlines() if v.strip()])
        conn.commit()
    return path
