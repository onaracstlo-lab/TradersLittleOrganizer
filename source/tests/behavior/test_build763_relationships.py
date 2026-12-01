"""Build 763 relationship semantics, filesystem transaction and exact search joins.

The cases use synthetic files: no claim is made about FLAC decoding.
Run with pytest or directly with PYTHONPATH=. python this_file.py.
"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest

from tlo_models import ShowMetadata
from tlo_relationships import classify_recordings, flac_recordings_match, strip_classification_markers
from tlo_relationship_aggregation import plan_relationship_aggregations
from tlo_sibling_collections import _execute_plan
from tlo_tree_compare import directory_trees_exactly_match, has_exact_tree_match_in_family
from tlo_rename_safety import safe_rename_target


BASE = "Artist 2002-05-06 Great Hall City ST"


def record(root, leaf, tracks, *, venue="Great Hall", location="City ST", notes="", date="2002-05-06"):
    folder = root / leaf
    folder.mkdir(parents=True)
    for name, content in tracks:
        (folder / name).write_bytes(content)
    setlist = folder / "info.txt"
    setlist.write_text(leaf, encoding="utf-8")
    return ShowMetadata(0, leaf, str(folder), str(setlist), len(tracks), artist="Artist",
                        date=date, venue=venue, location=location, show_name=leaf,
                        parentheticals=notes, music_dirs=[str(folder)])


TRACKS = [("01 Alpha.flac", b"abc"), ("02 Beta.flac", b"def"), ("03 Gamma.flac", b"ghi")]
SECOND = [("04 Delta.flac", b"abcde"), ("05 Epsilon.flac", b"defgh"), ("06 Zeta.flac", b"ghijk")]


def titles_from_fixture(r, _group):
    return [p.stem.split(" ", 1)[1] for p in sorted(Path(r.main_dir_path).glob("*.flac"))]


pytestmark = pytest.mark.behavior

class RelationshipTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def classify(self, *records):
        classify_recordings(records, title_reader=titles_from_fixture)

    def test_strip_only_complete_top_level_old_classification(self):
        self.assertEqual(strip_classification_markers("Artist (dup2) 2002-05-06 Hall (AUD (alt4)) (24-bit) (copy) (alt03) (p01)"),
                         "Artist 2002-05-06 Hall (AUD (alt4)) (24-bit) (p01)")

    def test_duplicate_manifest_ignores_ancillary_but_not_transfer_integrity(self):
        a = record(self.root, BASE, TRACKS)
        b = record(self.root, BASE+" (dup9)", [(name,b"xxx") for name,_ in TRACKS])
        (Path(b.main_dir_path)/"cover.jpg").write_bytes(b"cover")
        self.classify(a,b)
        self.assertEqual(b.relationship_kind,"copy")
        self.assertEqual(b.relationship_suffix,"(copy1)")
        self.assertFalse(directory_trees_exactly_match(a.main_dir_path,b.main_dir_path))
        self.assertEqual(a.recording_id,b.recording_id)

    def test_no_self_copy(self):
        a = record(self.root, BASE, TRACKS)
        self.assertFalse(flac_recordings_match(a.main_dir_path,a.main_dir_path))
        self.assertFalse(has_exact_tree_match_in_family(a.main_dir_path,str(self.root),BASE))

    def test_different_names_and_sizes_are_parts_not_copies(self):
        a = record(self.root, BASE, TRACKS)
        b = record(self.root, BASE+" (copy7)", SECOND)
        self.classify(a,b)
        self.assertEqual([x.relationship_kind for x in (a,b)],["part","part"])
        self.assertEqual([x.relationship_suffix for x in (a,b)],["(p01)","(p02)"])
        self.assertEqual(a.relationship_base,b.relationship_base)
        self.assertTrue(Path(b.main_dir_path).name.endswith("(copy7)"))
        self.classify(b,a)
        self.assertEqual([x.relationship_suffix for x in (a,b)],["(p01)","(p02)"])

    def test_same_artist_date_similar_venue_alternate(self):
        a = record(self.root, BASE, TRACKS)
        b = record(self.root,"Artist 2002-05-06 The Great Hall City ST (AUD)",
                   [(n,c+b"x") for n,c in TRACKS],venue="The Great Hall",notes="(AUD)")
        self.classify(a,b)
        self.assertEqual(b.relationship_kind,"alternate")
        self.assertEqual(b.relationship_suffix,"(alt1)")
        self.assertIn("(AUD)",b.show_name)

    def test_early_late_and_explicit_set_parts(self):
        a = record(self.root,BASE+" (early)",TRACKS,notes="(early)")
        b = record(self.root,BASE+" (late)",TRACKS[:2],notes="(late)")
        self.classify(a,b)
        self.assertEqual((a.relationship_part,b.relationship_part),(1,2))
        self.assertIn("(early)",a.show_name)
        self.assertIn("(late)",b.show_name)

    def test_unrelated_venue_not_alt(self):
        a = record(self.root,BASE,TRACKS)
        b = record(self.root,"Artist 2002-05-06 Faraway Arena Other State (alt7)",SECOND,venue="Faraway Arena",location="Other State")
        self.classify(a,b)
        self.assertNotEqual(b.relationship_kind,"alternate")
        self.assertEqual(a.relationship_family,b.relationship_family)
        self.assertNotEqual(a.relationship_base,b.relationship_base)

    def test_ambiguous_historical_suffix_not_promoted(self):
        a = record(self.root,BASE+" (copy7)",TRACKS)
        self.classify(a)
        self.assertEqual(a.relationship_kind,"uncertain")
        self.assertEqual(a.show_name,BASE)
        self.assertTrue(Path(a.main_dir_path).exists())

    def test_rename_guard_only_reclassifies_authorized_markers(self):
        source = BASE+" (AUD) (dup3)"
        target = BASE+" (AUD) (p02)"
        self.assertEqual(safe_rename_target(source,target,artist="Artist",date="2002-05-06",relationship_reclassification=True)[0],target)
        self.assertFalse(safe_rename_target(source,BASE+" (p02)",artist="Artist",date="2002-05-06",relationship_reclassification=True)[0])

    def test_physical_aggregation_retains_each_recording(self):
        a = record(self.root,BASE,TRACKS)
        b = record(self.root,BASE+" (copy7)",SECOND)
        self.classify(a,b)
        log = self.root/"complete.log"
        log.write_text("\n".join(str(Path(r.main_dir_path)/files[0][0]) for r,files in [(a,TRACKS),(b,SECOND)]),encoding="utf-8")
        plans = plan_relationship_aggregations([a,b],[{},{}],search_root=str(self.root))
        self.assertEqual(len(plans),1)
        plan,_members = plans[0]
        self.assertEqual(plan.final_path,str(self.root/BASE))
        _execute_plan(plan,str(log),tlo_home=str(self.root/"TLOHome"))
        for number,tracks in [(1,TRACKS),(2,SECOND)]:
            child = self.root/BASE/f"{BASE} (p{number:02d})"
            self.assertTrue((child/"info.txt").is_file())
            self.assertEqual({p.name:p.read_bytes() for p in child.glob("*.flac")},dict(tracks))
            self.assertIn(str(child),log.read_text(encoding="utf-8"))
        self.assertFalse((self.root/(BASE+" (copy7)")).exists())
        self.assertEqual(len(list((self.root/BASE).iterdir())),2)

    def test_transaction_rolls_back_if_master_publication_fails(self):
        import tlo_sibling_collections as collections
        a = record(self.root, BASE, TRACKS)
        b = record(self.root, BASE+" (copy7)", SECOND)
        self.classify(a,b)
        log = self.root/"complete.log"
        log.write_text("original log",encoding="utf-8")
        plan, _ = plan_relationship_aggregations([a,b],[{},{}],search_root=str(self.root))[0]
        original_rename = collections._rename_noreplace
        def fail_publish(source,destination):
            if Path(source).name.startswith(".tlo-collection-") and destination == plan.final_path:
                raise OSError("injected publication failure")
            original_rename(source,destination)
        with patch.object(collections,"_rename_noreplace",side_effect=fail_publish):
            with self.assertRaisesRegex(OSError,"injected"):
                _execute_plan(plan,str(log),tlo_home=str(self.root/"home"))
        for r, tracks in ((a,TRACKS),(b,SECOND)):
            self.assertEqual({p.name:p.read_bytes() for p in Path(r.main_dir_path).glob("*.flac")},dict(tracks))
        self.assertEqual(log.read_text(encoding="utf-8"),"original log")
        self.assertFalse(any(p.name.startswith(".tlo-collection-") for p in self.root.iterdir()))

    def test_existing_unrelated_master_refuses_aggregation(self):
        a = record(self.root,BASE+" (copy1)",TRACKS)
        b = record(self.root,BASE+" (copy2)",SECOND)
        self.classify(a,b)
        (self.root/BASE).mkdir()
        self.assertEqual(plan_relationship_aggregations([a,b],[{},{}],search_root=str(self.root)),[])



if __name__ == "__main__":
    unittest.main(verbosity=2)
