"""Build 375 documentation and release contracts."""
from tests import _release_artifacts as RA


from pathlib import Path

import pytest
from docx import Document

pytestmark = pytest.mark.contract
ROOT = Path(__file__).resolve().parents[2]


def _docx_text(name):
    doc = Document(ROOT / name)
    return "\n".join(p.text for p in doc.paragraphs)


def test_build364_requirements_define_commercial_release_year_and_no_duplicate_artist():
    text = _docx_text(RA.REQUIREMENTS_FILENAME)
    assert "(1991) - Rod Stewart - Vagabond Heart" in text
    assert "The release year is classification evidence only" in text
    assert "do not assign it to DATE and do not include it in SHOW_NAME" in text
    assert "remove that one redundant Artist component" in text
    assert "String2 Rod Stewart - Camouflage produces ALBUM_NAME Camouflage" in text
    assert "SHOW_NAME Rod Stewart - Camouflage" in text


def test_build364_requirements_define_complete_recursive_transfer_tree():
    text = _docx_text(RA.REQUIREMENTS_FILENAME)
    assert "complete identified source folder tree rooted at MAIN_DIR_PATH" in text
    assert "including non-music files and empty directories" in text
    assert "descendant directory structure" in text


def test_build364_manual_documents_commercial_release_and_complete_tree_copy():
    text = (ROOT / RA.MANUAL_FILENAME).read_text(encoding="utf-8", errors="ignore")
    assert "Commercial releases may use (YYYY) - Artist - Album or YYYY - Artist - Album" in text
    assert "does not write the year to DATE or include it in the Show Name" in text
    assert "Rod Stewart - Rod Stewart - Camouflage becomes Rod Stewart - Camouflage" in text
    assert "complete identified folder tree" in text
    assert "non-music files and empty subfolders" in text


def test_build364_archives_prior_change_log():
    assert "CHANGES_v363.txt" in (ROOT / RA.CHANGES_FILENAME).read_text(encoding="utf-8")


def test_build364_requirements_define_exact_copy_vs_alt_classification():
    text = _docx_text(RA.REQUIREMENTS_FILENAME)
    # Updated recording-family classification is distinct from physical duplicate deletion.
    assert "complete multiset of exact FLAC basenames and byte sizes" in text
    assert "Ancillary files and empty directories do not affect this classification." in text
    assert "historical suffix alone never establishes" in text
    assert "alternate or exact copy of that part adds (altN) or (copyN)" in text


def test_build364_manual_documents_copy_vs_alt_classification():
    text = (ROOT / RA.MANUAL_FILENAME).read_text(encoding="utf-8", errors="ignore")
    assert "does not call the new folder a copy merely because the name is already present" in text
    assert "It compares complete FLAC filenames and exact sizes" in text
    assert "Different FLAC manifests do not establish an alternate by themselves." in text
    assert "Unresolved destination collisions use (collisionN)." in text
    assert "Historical copy, alt and dup markers are removed before parsing" in text


def test_build364_delete_dupes_contracts_and_packaging():
    source = (ROOT / "tlo-deleteDupes.py").read_text(encoding="utf-8")
    assert "_move_duplicate_folder_to_duplicates" in source
    assert "deletedDirs.txt" in source
    assert "_COPY_SUFFIX_RE" in source
    assert "directory_trees_match_for_duplicate_deletion" in source
    assert "KeyboardInterrupt" in source
    assert "return 130" in source
    windows = (ROOT / "createWindowsDist.ps1").read_text(encoding="utf-8")
    linux = (ROOT / "createLinuxDist.sh").read_text(encoding="utf-8")
    mac = (ROOT / "createMacOSDist.sh").read_text(encoding="utf-8")
    for text in (windows, linux, mac):
        assert "tlo-deleteDupes.py" in text
        assert "tlo_ffmpeg_bin" in text
        assert "--add-binary" in text
        assert "tlo_ffmpeg_bin" in text
        assert "--add-binary" in text
    assert "flac_file_is_healthy" in source
    assert "repair_corrupt_flacs_from_copies" in source
    assert '"-xerror"' in source


def test_build364_requirements_document_delete_dupes_behavior():
    text = _docx_text(RA.REQUIREMENTS_FILENAME)
    assert "tlo-deleteDupes.py" in text
    assert "deletedDirs.txt" in text
    assert "same relative directory structure" in text
    assert "same relative file names and file sizes" in text
    assert "partition root" in text.lower()
    assert "duplicates" in text
    assert "selected keeper directory" in text
    assert "decode the complete FLAC audio stream" in text
    assert "ascending numeric copy order" in text
    assert "leave that entire content-equivalence cluster in place" in text


def test_build364_manual_documents_delete_dupes_behavior():
    text = (ROOT / RA.MANUAL_FILENAME).read_text(encoding="utf-8", errors="ignore")
    assert "tlo-deleteDupes" in text
    assert "deletedDirs.txt" in text
    assert "duplicates" in text
    assert "fully decoding its audio stream" in text
    assert "copy1, copy2, copy3" in text
    assert "leaves that duplicate cluster in place for later review" in text
