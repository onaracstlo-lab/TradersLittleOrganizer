"""Focused tests for flat mixed collections and shared relationship plans."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import pytest

from tests.behavior.test_build763_relationships import BASE, TRACKS, SECOND, record, titles_from_fixture
from tlo_relationships import (classify_recordings, build_relationship_plan, apply_relationship_plan,
                              strip_classification_markers)
from tlo_relationship_aggregation import plan_relationship_aggregations
from tlo_sibling_collections import _execute_plan
from tlo_relationship_reverse import load_master_history, master_history_paths
from tlo_reverse_folders import prepare_reverse_plan, reverse_folder_operations


pytestmark = pytest.mark.behavior

class CompleteRelationships(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.music = self.root / "music"
        self.music.mkdir()

    def mixed(self, explicit=True):
        a = record(self.music, BASE + (" (Set 1)" if explicit else ""), TRACKS)
        b = record(self.music, BASE + (" (Set 1) (AUD)" if explicit else " (AUD)"),
                   [(n, c+b"x") for n,c in TRACKS], notes="(AUD)")
        c = record(self.music, BASE + (" (Set 2)" if explicit else " (copy7)"), SECOND)
        d = record(self.music, BASE + (" (Set 2) (copy8)" if explicit else " (dup8)"), SECOND)
        return [a,b,c,d]

    def test_flat_explicit_parts_within_part_alternates_and_copies(self):
        rs = self.mixed()
        classify_recordings(rs, title_reader=titles_from_fixture)
        self.assertEqual([r.relationship_suffix for r in rs],
                         ["(p01)", "(p01) (alt1)", "(p02)", "(p02) (copy1)"])
        self.assertEqual(len({r.relationship_base for r in rs}),1)
        self.assertEqual(rs[2].recording_id,rs[3].recording_id)
        self.assertNotEqual(rs[0].recording_id,rs[1].recording_id)
        plans = plan_relationship_aggregations(rs,[{}]*4,search_root=str(self.music))
        self.assertEqual(len(plans),1)
        self.assertEqual(len(plans[0][0].members),4)

    def test_mixed_inferred_track_ranges_without_explicit_labels(self):
        rs = self.mixed(False)
        classify_recordings(rs, title_reader=titles_from_fixture)
        self.assertEqual([r.relationship_suffix for r in rs],
                         ["(p01)", "(p01) (alt1)", "(p02)", "(p02) (copy1)"])

    def test_mixed_conflicting_slot_not_inferred(self):
        rs = self.mixed()
        bad = record(self.music, BASE+" (Set 1) (alt4)", SECOND)
        # Different manifests and overlapping different slot title evidence.
        (Path(bad.main_dir_path)/SECOND[0][0]).write_bytes(b"different")
        classify_recordings(rs+[bad], title_reader=titles_from_fixture)
        self.assertFalse(all(r.relationship_part for r in rs+[bad]))

    def test_attached_marker_keeps_artist_date_separator(self):
        self.assertEqual(strip_classification_markers("Artist(copy5)2002-05-06 (AUD)"),"Artist 2002-05-06 (AUD)")

    def test_global_plan_applies_even_if_first_root_no_longer_exists(self):
        other = self.root/"other"
        other.mkdir()
        a = record(self.music,BASE,TRACKS)
        b = record(other,BASE,[(n,c+b"q") for n,c in TRACKS])
        from copy import deepcopy
        original = deepcopy(b)
        inputs = [(str(self.music),[(a,[],[])],[{}]),(str(other),[(b,[],[])],[{}])]
        plan = build_relationship_plan(inputs,title_reader=titles_from_fixture)
        self.assertEqual(b.relationship_suffix,"(alt1)")
        Path(a.main_dir_path).rename(self.music/"moved")
        apply_relationship_plan(plan,str(other),[(original,[],[])],[{}],title_reader=titles_from_fixture)
        self.assertEqual(original.relationship_suffix,"(alt1)")

    def test_global_plan_fails_closed_on_changed_manifest_or_group_set(self):
        from copy import deepcopy
        a = record(self.music,BASE,TRACKS)
        original = deepcopy(a)
        plan = build_relationship_plan([(str(self.music),[(a,[],[])],[{}])],title_reader=titles_from_fixture)
        (Path(a.main_dir_path)/TRACKS[0][0]).write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError,"evidence changed"):
            apply_relationship_plan(plan,str(self.music),[(original,[],[])],[{}],title_reader=titles_from_fixture)
        with self.assertRaisesRegex(RuntimeError,"recording set changed"):
            apply_relationship_plan(plan,str(self.music),[],[],title_reader=titles_from_fixture)

    def test_global_plan_overlapping_roots_refused(self):
        a = record(self.music,BASE,TRACKS)
        with self.assertRaisesRegex(RuntimeError,"non-overlapping"):
            build_relationship_plan([(str(self.music),[(a,[],[])],[{}]),(a.main_dir_path,[],[])])

    def execute_mixed(self):
        rs = self.mixed()
        classify_recordings(rs, title_reader=titles_from_fixture)
        plan, _ = plan_relationship_aggregations(rs,[{}]*4,search_root=str(self.music))[0]
        log = self.home/"comp.log"
        log.write_text("",encoding="utf-8")
        _execute_plan(plan,str(log),tlo_home=str(self.home))
        return rs, Path(plan.final_path)

    def test_reverse_master_restores_all_children_and_original_spelling(self):
        rs, master = self.execute_mixed()
        self.assertEqual(len(master_history_paths(str(self.home))),1)
        plan = prepare_reverse_plan(str(master),tlo_home=str(self.home))
        self.assertEqual(len(plan.operations),1)
        self.assertEqual(plan.operations[0].operation,"relationship-master")
        self.assertEqual(reverse_folder_operations(plan,dry_run=True).reversed,1)
        self.assertTrue(master.is_dir())
        self.assertEqual(reverse_folder_operations(plan).reversed,1)
        self.assertTrue(all(Path(r.main_dir_path).is_dir() for r in rs))
        self.assertEqual(reverse_folder_operations(plan).already_reversed,1)
        self.assertFalse(master.exists())
        for r in rs:
            self.assertEqual((Path(r.main_dir_path)/"info.txt").read_text(encoding="utf-8"),r.main_dir_name)

    def test_reverse_restores_unsuffixed_original_occupying_master_name(self):
        a = record(self.music,BASE,TRACKS)
        b = record(self.music,BASE+" (copy7)",SECOND)
        classify_recordings([a,b],title_reader=titles_from_fixture)
        plan,_ = plan_relationship_aggregations([a,b],[{},{}],search_root=str(self.music))[0]
        log=self.home/"complete.log";log.touch()
        _execute_plan(plan,str(log),tlo_home=str(self.home))
        reverse = prepare_reverse_plan(plan.final_path,tlo_home=str(self.home))
        self.assertEqual(reverse_folder_operations(reverse).reversed,1)
        self.assertEqual((Path(a.main_dir_path)/TRACKS[0][0]).read_bytes(),TRACKS[0][1])
        self.assertEqual((Path(b.main_dir_path)/SECOND[0][0]).read_bytes(),SECOND[0][1])

    def test_reverse_conflict_unexpected_entry_or_occupied_original(self):
        rs, master = self.execute_mixed()
        extra = master/"new.txt"
        extra.write_text("keep me",encoding="utf-8")
        plan = prepare_reverse_plan(str(master),tlo_home=str(self.home))
        self.assertEqual(reverse_folder_operations(plan).conflicts,1)
        self.assertEqual(extra.read_text(encoding="utf-8"),"keep me")
        extra.unlink()
        Path(rs[0].main_dir_path).mkdir()
        self.assertEqual(reverse_folder_operations(plan).conflicts,1)
        self.assertTrue(Path(rs[0].main_dir_path).exists())
        self.assertEqual(len(list(master.iterdir())),4)

    def test_reverse_conflict_replaced_master_child(self):
        _, master = self.execute_mixed()
        history = load_master_history(str(self.home),master_history_paths(str(self.home))[0])
        child = master/history["members"][0]["staged_name"]
        child.rename(self.root/"held")
        child.mkdir()
        plan = prepare_reverse_plan(str(master),tlo_home=str(self.home))
        self.assertEqual(reverse_folder_operations(plan).conflicts,1)
        self.assertTrue((self.root/"held"/"info.txt").is_file())

    def test_actual_preview_two_roots_classifies_before_rename(self):
        from inventory_parser_lib import Config
        from tlo_ux import preview_operation
        from tlo_main_lib import _preflight_cross_root_show_identities
        a = record(self.music,"Artist 2002-05-06 Great Hall Boston, MA",TRACKS)
        other = self.root/"other";other.mkdir()
        b = record(other,a.main_dir_name,[(n,c+b"q") for n,c in TRACKS])
        cfg=Config(False,True,str(self.home),compliant=True,rename_compliantly=True,
                   search_path_override=f"{self.music};{other}")
        with patch("tlo_artist_db.load_artist_matcher",return_value=None):
            result=preview_operation(cfg,operation="Full Inventory")
            self.assertFalse([issue for issue in result.issues if issue.severity=="error"])
            self.assertEqual(len(result.samples),2)
            self.assertEqual(sum(x.show_name.endswith("(alt1)") for x in result.samples),1)
            _preflight_cross_root_show_identities(cfg)
            self.assertEqual(len(cfg.relationship_preflight_plan),2)
        self.assertTrue(Path(a.main_dir_path).is_dir())
        self.assertTrue(Path(b.main_dir_path).is_dir())

    def test_add_shows_accepts_both_parts_and_exact_setlist_sidecars(self):
        import tlo_inventory_update as update
        a = record(self.music,BASE,TRACKS)
        b = record(self.music,BASE+" (copy7)",SECOND)
        records = {r.main_dir_path:r for r in (a,b)}
        # Use actual Add Shows staging/catalog code, isolated metadata fixture.
        cfg=SimpleNamespace(TLOHome=str(self.home),compliant=False,rename_compliantly=False,
                            tag_during_inventory=False,convert_shn=False,deep_audio_check=False)
        with patch.object(update,"prepare_updater_config",side_effect=lambda c:c), \
             patch.object(update,"load_artist_matcher",return_value=None), \
             patch.object(update,"identify_folder",side_effect=lambda c,f,**kw:records[f]), \
             patch.object(update,"_log_add_shows_metadata"):
            result=update.process_new_shows(cfg,"[TEST]",search_path=str(self.music))
        self.assertEqual(result["staged"],2,result)
        self.assertEqual(result["duplicates"],0)
        entries=json.loads((self.home/"recording-relationships.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(e["relationship_part"] for e in entries),[1,2])
        indexes=json.loads((self.home/"setlist-index.json").read_text(encoding="utf-8"))
        self.assertEqual(len(indexes),2)
        self.assertEqual({(self.home/"setlists"/e["setlist"]).read_text(encoding="utf-8").strip()
                          for e in indexes},{a.main_dir_name,b.main_dir_name})

    def test_standalone_preflight_caches_classified_record_and_blocks_conflict(self):
        import tlo_tag_lib as tag
        a=record(self.music,BASE,TRACKS)
        b=record(self.music,BASE+" (copy7)",SECOND)
        cfg=SimpleNamespace(rename_compliantly=False)
        groups=[{"main_dir_path":r.main_dir_path} for r in (a,b)]
        with patch.object(tag,"_extract_metadata_for_group",side_effect=[(a,[],[]),(b,[],[])]):
            tag._standalone_relationship_preflight(cfg,groups,None)
        self.assertEqual([g["_relationship_prepared"][0].relationship_part for g in groups],[1,2])
        self.assertFalse(any(g["_relationship_blocked"] for g in groups))


if __name__ == "__main__":
    unittest.main(verbosity=2)
