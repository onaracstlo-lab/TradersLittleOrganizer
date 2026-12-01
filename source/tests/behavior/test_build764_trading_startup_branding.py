"""Regression for reported trading folders, startup checks, and MSI trademark."""
import ast
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import tlo_preferences as pref
import tlo_github_updates as updates
import pytest

from tlo_recording_position import is_recording_position
from tlo_rename_safety import safe_rename_target
from tlo_setlist_metadata_lookup import extract_setlist_venue_location

ROOT = Path(__file__).resolve().parents[2]
BONNIE = "Bonnie Raitt 1985-06-05 aau-3. Houston, TX (24-48)"
BONNIE_TEXT = """Bonnie Raitt & Padlock
Rockefellers
Houston, TX
1985-06-05

source: analog audience recording
gen: 3dr of master
transfer: cassette -> Onkyo TA 2051 -> Adobe Audition -> CDWave -> TLH (flac)
digital transfer/edit by mossa 2023-06 (24-48)

01  Talk To Me
02  Can't Get Enough
03  Ain't That Peculiar
"""
ROBINSON = "boaf060813_SBD_MG.flac16"
ROBINSON_TEXT = """Chris Robinson and Rich Robinson
13 August 2006
Fox Theatre
Boulder, CO [USA]

- --- ----- --- 16 BIT ------ --- -- ---- --------- ----- --- -
Source: SBD & Microtech Gefell mv200/m21 > Edirol R4 (16/44.1)
Location: center @ soundboard, 8ft high
Mastering: wav > Audio Music Lab (mix, tracks, fades) > TLH (.flac)
01. She
02. My Heart's Killing Me
03. Wyoming And Me
06. Cold Boy Smile
"""


def method_from_file(filename, cls_name, method_name, namespace):
    """Run the actual GUI method without needing a live display."""
    tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name == cls_name)
    method = next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name == method_name)
    exec(compile(ast.Module(body=[method],type_ignores=[]),filename,"exec"),namespace)
    return namespace[method_name]


pytestmark = pytest.mark.behavior

class ReportedProblems(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def fixture_record(self, leaf, text, *, alias=False):
        from tlo_artist_db import ArtistMatcher
        from tlo_phase23_v2 import _extract_metadata_for_group
        folder = self.root / leaf
        folder.mkdir()
        setlist = folder / "info.txt"
        setlist.write_text(text, encoding="utf-8")
        audio = folder / "01.flac"
        audio.write_bytes(b"synthetic path fixture")
        matcher = ArtistMatcher(db_path="")
        masters = ["Bonnie Raitt","Chris Robinson","Rich Robinson"]
        if alias:
            masters.append("Chris Robinson and Rich Robinson")
        for name in masters:
            matcher.exact_map[name.casefold()] = {name}
            matcher.master_aliases[name] = [name]
            matcher.master_norms[name] = {name.casefold().replace(" ","")}
        if alias:
            matcher.exact_map["boaf"] = {"Chris Robinson and Rich Robinson"}
        cfg = SimpleNamespace(compliant=False,current_slam="",current_volume_label="",
            as_is_artist_name=False,etree_lookup=False,setlistfm_lookup=False,
            tlo_dbs_dir=str(self.root),venue_sqlite_db_file=str(self.root/"venues.sqlite"),
            debug=False,add_identified_events=False)
        group = dict(group_number=1,main_dir_name=leaf,main_dir_path=str(folder),
            search_root=str(self.root),setlist_file=str(setlist),setlist_files=[str(setlist)],
            music_dirs=[str(folder)],music_files=[str(audio)],music_file_count=1)
        return _extract_metadata_for_group(cfg,group,matcher)

    def test_bonnie_venue_and_source_qualifier_rename(self):
        record,_,issues = self.fixture_record(BONNIE,BONNIE_TEXT)
        self.assertEqual(issues,[])
        self.assertEqual(record.venue,"Rockefellers")
        self.assertEqual(record.show_name,"Bonnie Raitt 1985-06-05 Rockefellers Houston, TX (24-48) (aau-3)")
        self.assertEqual(safe_rename_target(BONNIE,record.show_name,artist=record.artist,date=record.date)[0],record.show_name)

    def test_robinson_header_and_unknown_alias_preserved(self):
        record,_,issues = self.fixture_record(ROBINSON,ROBINSON_TEXT)
        self.assertEqual(issues,[])
        self.assertEqual(record.show_name,"Chris Robinson and Rich Robinson 2006-08-13 Fox Theatre Boulder, CO (boaf060813_SBD_MG.flac16)")
        self.assertEqual(safe_rename_target(ROBINSON,record.show_name,artist=record.artist,date=record.date)[0],record.show_name)

    def test_robinson_verified_alias_can_expand_without_losing_source(self):
        record,_,issues = self.fixture_record(ROBINSON,ROBINSON_TEXT,alias=True)
        self.assertEqual(issues,[])
        self.assertEqual(record.show_name,"Chris Robinson and Rich Robinson 2006-08-13 Fox Theatre Boulder, CO (SBD MG)")
        self.assertEqual(safe_rename_target(ROBINSON,record.show_name,artist=record.artist,date=record.date,verified_prefix=record.verified_rename_prefix)[0],record.show_name)
        self.assertFalse(safe_rename_target(ROBINSON,record.show_name.replace(" (SBD MG)",""),artist=record.artist,date=record.date,verified_prefix=record.verified_rename_prefix)[0])

    def test_compact_alias_date_disagreement_not_authorized(self):
        bad = "Chris Robinson and Rich Robinson 2006-08-14 Fox Theatre Boulder, CO (SBD MG)"
        self.assertFalse(safe_rename_target(ROBINSON,bad,artist="Chris Robinson and Rich Robinson",date="2006-08-14",verified_prefix="boaf")[0])

    def test_bracket_country_and_recording_position(self):
        p = self.root/"info.txt"
        p.write_text(ROBINSON_TEXT,encoding="utf-8")
        result = extract_setlist_venue_location(str(p),str(self.root))
        self.assertEqual((result.artist,result.venue,result.city,result.region),("Chris Robinson and Rich Robinson","Fox Theatre","Boulder","CO"))
        self.assertTrue(is_recording_position("center @ soundboard, 8ft high"))

    def test_old_preferences_show_event_setting_without_rewriting(self):
        original = "# preserve\n[main]\nrename_compliantly = true\n[general]\nauto_update = true\n"
        path = self.root/pref.FILENAME
        path.write_text(original,encoding="utf-8")
        self.assertFalse(pref.load(self.root)["main"]["add_identified_events"])
        self.assertEqual(path.read_text(encoding="utf-8"),original)
        displayed = pref.expose_missing_main_preferences(original)
        self.assertIn("rename_compliantly = true\nadd_identified_events = false\n",displayed)
        self.assertEqual(pref.expose_missing_main_preferences(displayed),displayed)
        pref.save_text(self.root,displayed.replace("add_identified_events = false","add_identified_events = true"))
        self.assertTrue(pref.load(self.root)["main"]["add_identified_events"])

    def test_startup_checks_opt_in_even_after_recent_check(self):
        now = datetime.now(timezone.utc).isoformat()
        updates.save_update_settings(self.root,{"auto_update":True,"last_check_utc":now})
        self.assertFalse(updates.should_auto_check(self.root))
        self.assertTrue(updates.should_auto_check(self.root,minimum_hours=0))
        updates.set_auto_update_enabled(self.root,False)
        self.assertFalse(updates.should_auto_check(self.root,minimum_hours=0))

    def test_both_gui_startup_callbacks_request_fresh_check_once(self):
        enabled = Mock(return_value=True)
        should = Mock(return_value=True)
        for filename,cls in (("tlo-main.py","App"),("tlo-search.py","BootlistSearchApp")):
            started = Mock()
            mock_app = SimpleNamespace(paths=SimpleNamespace(tlohome=self.root),
                _resolve_update_tlo_home=Mock(return_value=self.root),_start_update_check=started,
                auto_update_var=Mock())
            startup = method_from_file(filename,cls,"_startup_auto_update_check",{
                "is_auto_update_enabled":enabled,"should_auto_check":should})
            startup(mock_app)
            startup(mock_app)
            started.assert_called_once_with(manual=False)
            should.assert_called_with(self.root,minimum_hours=0)

    def test_search_toggle_persists_shared_ini(self):
        pref.load(self.root)
        app = SimpleNamespace(paths=SimpleNamespace(tlohome=self.root),
            _preferences_loaded=True,preferences=pref.load(self.root),
            auto_update_var=Mock(),_start_update_check=Mock())
        app.auto_update_var.get.return_value=True
        toggle = method_from_file("tlo-search.py","BootlistSearchApp","_toggle_auto_update",{
            "set_auto_update_enabled":updates.set_auto_update_enabled,
            "tlo_preferences":pref,"messagebox":Mock()})
        toggle(app)
        self.assertTrue(pref.load(self.root)["general"]["auto_update"])
        self.assertTrue(updates.is_auto_update_enabled(self.root))

    def test_msi_branding_does_not_change_stable_install_identity(self):
        spec=importlib.util.spec_from_file_location("wix764",ROOT/"msi"/"generate_wix.py")
        mod=importlib.util.module_from_spec(spec)
        sys.modules[spec.name]=mod
        spec.loader.exec_module(mod)
        stage=self.root/"stage"
        stage.mkdir()
        (stage/"tlo-main.exe").write_bytes(b"fixture")
        wxs=self.root/"TLO.wxs"
        info=mod.generate(stage,wxs,"2.0.764")
        xml=ET.parse(wxs)
        pkg=xml.find(f".//{{{mod.NS}}}Package")
        self.assertEqual(pkg.get("Name"),"Traders Little Organizer™")
        self.assertEqual(pkg.get("Manufacturer"),"Traders Little Organizer")
        self.assertEqual(pkg.get("UpgradeCode"),"{B5B5E48C-0AC6-44F5-8E80-8EB1AE8BA2B2}")
        self.assertTrue(info["install_root"].endswith("Traders Little Organizer"))
        self.assertIn("[char]0x2122",(ROOT/"msi"/"TLO-MSI-Update-Worker.ps1").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
