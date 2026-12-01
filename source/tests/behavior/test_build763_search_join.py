"""Exact Search relationship join, isolated from Tk-free classifier tests."""
import importlib.util
import json
from pathlib import Path
import sys

import pytest

from tests.behavior.test_build763_relationships import BASE, TRACKS, SECOND, record, titles_from_fixture
from tlo_postprocess import _write_bootlist_csv
from tlo_relationships import classify_recordings

pytestmark = pytest.mark.behavior

def test_catalog_and_search_share_master_and_exact_setlists(tmp_path):
    a = record(tmp_path, BASE, TRACKS)
    b = record(tmp_path, BASE+" (copy7)", SECOND)
    classify_recordings([a,b], title_reader=titles_from_fixture)
    home = tmp_path/"home"
    home.mkdir()
    setlists = home/"setlists"
    setlists.mkdir()
    rows = []
    for i,r in enumerate((a,b),1):
        filename = f"child-{i}.txt"
        (setlists/filename).write_text(f"setlist {i}",encoding="utf-8")
        rows.append({"Show":r.show_name,"VolumePath":f"[Disk] {r.main_dir_path}","Setlist":filename,
                     "relationship_family":r.relationship_family,"relationship_base":r.relationship_base,
                     "relationship_kind":r.relationship_kind,"relationship_part":r.relationship_part})
    _write_bootlist_csv(str(home),rows)
    spec = importlib.util.spec_from_file_location("tlo_search_763",Path(__file__).resolve().parents[2]/"tlo-search.py")
    search = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = search
    spec.loader.exec_module(search)
    found = search.load_bootlist_rows(home/"bootlist.csv")
    assert search.group_search_rows(found)==[(BASE,[0,1])]
    paths = search.AppPaths(home,home/"bootlist.csv",setlists)
    assert [search.resolve_setlist_path_for_row(paths,r).name for r in found]==["child-1.txt","child-2.txt"]
    assert len(json.loads((home/"recording-relationships.json").read_text(encoding="utf-8")))==2
    assert len(search.search_rows(found,BASE))==2
