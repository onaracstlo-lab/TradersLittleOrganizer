from tlo_version import VERSION as _TLO_CANONICAL_VERSION
from tlo_event_vocabulary import event_vocabulary_for_config, refresh_event_vocabulary
__version__ = _TLO_CANONICAL_VERSION

import base64
import csv
import errno
import json
import ntpath
import os
import platform
import posixpath
import re
import shlex
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from tlo_security import csv_formula_escape, csv_formula_unescape

from tlo_artist_db import load_artist_matcher, lookup_artist_master_with_status, match_line_to_artists
from tlo_file_listing import is_setlist_family_name, scandir_matching_files
from tlo_corruption import move_to_trash
from logging_lib import allocate_log_tokens, setup_logging
from tlo_db_validation import validate_required_databases
from tlo_audio_tags import collect_group_flac_tag_info
from tlo_media_rules import has_media_extension
from tlo_path_policy import is_phase1_pruned_directory
from tlo_phase23_v2 import (
    _extract_metadata_for_group,
    _find_date_matches,
    _format_show_metadata_log_lines,
    _format_switches_log_line,
    _match_string_dash_string,
    _match_compliant_string_dash_string_date,
    _compliant_string_date_matches,
)
from tlo_relationships import RELATIONSHIP_FIELDS, classify_recordings, read_record_titles, relationship_conflicts
from tlo_postprocess import (
    _adjust_show_name_for_output,
    _export_combined_setlist_text,
    _format_bootlist_volume_path,
    _normalized_setlist_base,
    _setlist_base_from_record,
    _unique_setlist_filename,
    _write_text_file,
    _write_setlist_identity_index,
    _write_relationship_index,
)
from tlo_setlist_file_selection import find_setlist_files_for_music_dir
from tlo_text_utils import normalized_compare_value
from tlo_version import versioned_title
from tlo_folder_rename import folder_name_write_needed, rename_folder_exact_case, same_existing_entry
from tlo_rename_safety import resolved_show_target, commit_resolved_show_name
from tlo_unc import unc_root, unc_label


BOOTLIST_HEADER = ["Show", "VolumePath"]
UPDATER_TITLE = "Traders Little Helper™ Inventory Update App"
UPDATER_DISPLAY_VERSION = versioned_title("TLO Inventory Updater")
PDUP_SUFFIX_RE = re.compile(r"\s+\(pdup(?P<number>\d+)\)$", re.IGNORECASE)


class InventoryUpdateError(RuntimeError):
    pass


def prepare_updater_config(config):
    """Populate and validate TLOHome-derived paths needed by the updater workflow.

    The full inventory path calls setup_logging() before loading artist/venue
    databases.  The Add to Inventory GUI path builds the same Config object,
    but does not run the full inventory bootstrap.  This helper keeps the
    updater from reaching load_artist_matcher() with blank database paths.
    """
    if config is None:
        raise InventoryUpdateError("Updater configuration is missing.")
    if not getattr(config, "logs", None) or not getattr(config, "artist_sqlite_db_file", "") or not getattr(config, "venue_sqlite_db_file", ""):
        setup_logging(config)
    validate_required_databases(config)
    return config


def updater_delete_script_path(tlo_home: str) -> str:
    suffix = ".bat" if os.name == "nt" or platform.system().casefold().startswith("win") else ".sh"
    return os.path.join(tlo_home, "deleteReplacedFolders.bat" if suffix == ".bat" else "deleteBackupFolders.sh")


def archive_updater_delete_script_for_new_session(tlo_home: str) -> str:
    """Archive an existing delete script and return the fresh session path."""
    script_path = updater_delete_script_path(tlo_home)
    if not os.path.exists(script_path):
        return script_path
    logs_dir = os.path.join(tlo_home, "logs")
    os.makedirs(logs_dir, exist_ok=True)
    stamp = __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S")
    base, ext = os.path.splitext(os.path.basename(script_path))
    archived = os.path.join(logs_dir, f"{base}-{stamp}{ext}")
    counter = 2
    while os.path.exists(archived):
        archived = os.path.join(logs_dir, f"{base}-{stamp}-{counter}{ext}")
        counter += 1
    os.replace(script_path, archived)
    return script_path


def updater_directories(tlo_home: str) -> Dict[str, str]:
    return {
        "ready": os.path.join(tlo_home, "readyForXfer"),
        "dups": os.path.join(tlo_home, "dups"),
        "staged": os.path.join(tlo_home, "staged"),
        "setlists": os.path.join(tlo_home, "setlists"),
    }


def ensure_updater_directories(tlo_home: str) -> Dict[str, str]:
    dirs = updater_directories(tlo_home)
    for path_name in dirs.values():
        os.makedirs(path_name, exist_ok=True)
    return dirs


def _iter_top_level_dirs(path_name: str) -> List[str]:
    if not os.path.isdir(path_name):
        return []
    out: List[str] = []
    with os.scandir(path_name) as entries:
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    out.append(entry.path)
            except OSError:
                continue
    return sorted(out, key=lambda value: os.path.basename(value).casefold())


def _should_prune_dir(dirname: str) -> bool:
    name = str(dirname or "").strip().lower()
    return name.endswith("-ignoredir") or is_phase1_pruned_directory(name)


def _collect_folder_paths(folder_path: str) -> Tuple[List[str], List[str], List[str]]:
    """Return all file paths, music files, and music directories for one candidate folder."""
    all_paths: List[str] = []
    music_files: List[str] = []
    music_dirs_seen = set()
    music_dirs: List[str] = []
    for root, dirs, files in os.walk(folder_path):
        dirs[:] = [dirname for dirname in dirs if not _should_prune_dir(dirname)]
        for filename in sorted(files, key=lambda value: value.casefold()):
            path_name = os.path.join(root, filename)
            all_paths.append(path_name)
            if has_media_extension(filename):
                music_files.append(path_name)
                key = os.path.normcase(os.path.normpath(root))
                if key not in music_dirs_seen:
                    music_dirs_seen.add(key)
                    music_dirs.append(os.path.normpath(root))
    return sorted(all_paths, key=lambda value: value.casefold()), sorted(music_files, key=lambda value: value.casefold()), sorted(music_dirs, key=lambda value: value.casefold())


def _safe_first_txt(all_paths: Sequence[str]) -> str:
    txts = [p for p in all_paths if os.path.splitext(p)[1].lower() in {".txt", ".nfo"}]
    if not txts:
        return ""
    def sort_key(path_name: str) -> Tuple[int, str]:
        base = os.path.basename(path_name).casefold()
        priority = 0 if base == "info.txt" else 1
        return priority, path_name.casefold()
    return sorted(txts, key=sort_key)[0]


def _build_single_folder_group(config, folder_path: str) -> dict:
    folder_path = os.path.normpath(folder_path)
    all_paths, music_files, music_dirs = _collect_folder_paths(folder_path)
    if not music_dirs:
        music_dirs = [folder_path]

    setlist_files: List[str] = []
    for music_dir in music_dirs:
        setlist_files.extend(find_setlist_files_for_music_dir(all_paths, music_dir, folder_path))
    seen = set()
    unique_setlists: List[str] = []
    for item in setlist_files:
        key = os.path.normcase(os.path.normpath(item))
        if key not in seen:
            seen.add(key)
            unique_setlists.append(os.path.normpath(item))
    if not unique_setlists:
        fallback = _safe_first_txt(all_paths)
        if fallback:
            unique_setlists.append(os.path.normpath(fallback))

    group = {
        "group_number": 1,
        "main_dir_path": folder_path,
        "main_dir_name": os.path.basename(folder_path),
        "music_dirs": music_dirs,
        "music_files": music_files,
        "txt_files": unique_setlists,
        "setlist_files": unique_setlists,
        "setlist_file": unique_setlists[0] if unique_setlists else "",
        "music_file_count": len(music_files),
        "aggregate_album_name": "",
        "aggregate_release_base": "",
        "aggregation_reason": "add_to_inventory_folder",
    }
    if not getattr(config, "compliant", False) and music_files:
        group.update(collect_group_flac_tag_info(music_files))
    else:
        group.update({
            "flac_tag_samples": [],
            "flac_tag_artist_values": [],
            "flac_tag_album_values": [],
            "flac_tag_albumartist_values": [],
            "flac_tag_date_values": [],
        })
    return group


def _metadata_to_record_dict(record) -> Dict[str, str]:
    data = asdict(record)
    out = {
        "show_name": data.get("show_name", "") or "",
        "setlist_file": data.get("setlist_file", "") or "",
        "volume_label": data.get("volume_label", "") or "",
        "artist": data.get("artist", "") or "",
        "verified_rename_prefix": data.get("verified_rename_prefix", "") or "",
        "date": data.get("date", "") or "",
        "venue": data.get("venue", "") or "",
        "location": data.get("location", "") or "",
        "parentheticals": data.get("parentheticals", "") or "",
        "album_name": data.get("album_name", "") or "",
        "event": data.get("event", "") or "",
        "descriptor": data.get("descriptor", "") or "",
        "descriptor_source": data.get("descriptor_source", "") or "",
        "event_evidence_json": json.dumps(data.get("evidence", {}).get("event", []), ensure_ascii=False),
        "observations_json": json.dumps(data.get("observations", []), ensure_ascii=False),
        "main_dir_path": data.get("main_dir_path", "") or "",
        "show_in_conflict": "yes" if data.get("show_in_conflict") else "no",
        "setlist_files_json": json.dumps(data.get("setlist_files", []) or [], ensure_ascii=False),
        "music_dirs_json": json.dumps(data.get("music_dirs", []) or [], ensure_ascii=False),
    }
    out.update({key: data.get(key, "") for key in RELATIONSHIP_FIELDS})
    _adjust_show_name_for_output(out)
    return out


def identify_folder(config, folder_path: str, artist_matcher=None):
    prepare_updater_config(config)
    matcher = artist_matcher or load_artist_matcher(config)
    old_current = getattr(config, "current_search_path", "")
    old_volume = getattr(config, "current_volume_label", "")
    try:
        config.current_search_path = os.path.normpath(folder_path)
        group = _build_single_folder_group(config, folder_path)
        group["volume_label"] = old_volume or ""
        record, _date_matches, _unresolved = _extract_metadata_for_group(config, group, matcher)
        return record
    finally:
        config.current_search_path = old_current


def identify_folder_dict(config, folder_path: str, artist_matcher=None) -> Dict[str, str]:
    return _metadata_to_record_dict(identify_folder(config, folder_path, artist_matcher=artist_matcher))


def bootlist_path(tlo_home: str) -> str:
    return os.path.join(tlo_home, "bootlist.csv")


def read_bootlist(tlo_home: str) -> List[Dict[str, str]]:
    path_name = bootlist_path(tlo_home)
    if not os.path.isfile(path_name):
        return []
    rows: List[Dict[str, str]] = []
    with open(path_name, "r", encoding="utf-8-sig", newline="") as infile:
        first = infile.readline()
        if not first:
            return []
        if first.strip().lower() != "sep=^":
            infile.seek(0)
        reader = csv.reader(infile, delimiter="^")
        first_data = True
        for row in reader:
            if not row:
                continue
            if first_data and row[0].strip().casefold() in {"show", "show name"}:
                first_data = False
                continue
            first_data = False
            show = csv_formula_unescape((row[0] if len(row) >= 1 else "").strip())
            if not show:
                continue
            if len(row) >= 4:
                volume = (row[2] or "").strip()
                path = (row[3] or "").strip()
                volume_path = _format_bootlist_volume_path(volume, path)
            else:
                volume_path = csv_formula_unescape((row[1] if len(row) >= 2 else "").strip())
            rows.append({"Show": show, "VolumePath": volume_path})
    return rows


def write_bootlist(tlo_home: str, rows: List[Dict[str, str]]) -> str:
    path_name = bootlist_path(tlo_home)
    rows_out = sorted(rows, key=lambda row: ((row.get("Show") or "").casefold(), (row.get("VolumePath") or "").casefold()))
    os.makedirs(os.path.dirname(path_name) or ".", exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".bootlist-", suffix=".tmp", dir=os.path.dirname(path_name) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as outfile:
            outfile.write("sep=^\n")
            outfile.write("Show^VolumePath\n")
            writer = csv.writer(outfile, delimiter="^", lineterminator="\n")
            for row in rows_out:
                writer.writerow([csv_formula_escape((row.get("Show") or "").strip()), csv_formula_escape((row.get("VolumePath") or "").strip())])
            outfile.flush()
            os.fsync(outfile.fileno())
        os.replace(temp_name, path_name)
        _write_setlist_identity_index(tlo_home, rows_out)
        _write_relationship_index(tlo_home, rows_out)
    except (OSError, UnicodeError, csv.Error):
        try:
            os.remove(temp_name)
        except OSError:
            pass
        raise
    return path_name


def _normalized_dates_in_show(show_name: str) -> set:
    values = set()
    text = show_name or ""
    for match in _find_date_matches(text):
        normalized = match.get("normalized", "") or ""
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", normalized):
            values.add(normalized)
    return values


def _show_has_date(show_name: str, date: str) -> bool:
    show = show_name or ""
    date_value = date or ""
    if not date_value:
        return False
    if date_value in show:
        return True
    return date_value in _normalized_dates_in_show(show)


def _artist_values_for_duplicate_check(artist: str, artist_matcher=None, extra_values: Optional[Sequence[str]] = None) -> List[str]:
    """Return only independently validated artist values for duplicate checks.

    ``artist`` is metadata explicitly identified as the artist, so its raw value
    is valid evidence even when it is not present in the artist database.
    ``extra_values`` are only search probes (for example, a resolved show name
    or folder leaf).  They must never be admitted verbatim as artist evidence:
    doing so can let a date or other non-artist text satisfy the artist half of
    an Artist+Date duplicate predicate.
    """
    values: List[str] = []
    seen = set()

    def add(value: str) -> None:
        cleaned = str(value or "").strip()
        key = normalized_compare_value(cleaned)
        if cleaned and key and key not in seen:
            seen.add(key)
            values.append(cleaned)

    # The resolved metadata artist is independently identified artist evidence.
    add(artist)

    if artist_matcher is not None:
        for probe in [artist] + list(extra_values or []):
            cleaned_probe = str(probe or "").strip()
            if not cleaned_probe:
                continue
            status, masters = lookup_artist_master_with_status(cleaned_probe, artist_matcher)
            if status in {"matched", "collision"}:
                for master in masters:
                    add(master)
                    for alias in getattr(artist_matcher, "master_aliases", {}).get(master, []):
                        add(alias)
            # For broader show/folder probes, keep only artist text that the
            # matcher actually extracts.  Never add the entire probe itself.
            for master, phrase in match_line_to_artists(cleaned_probe, artist_matcher):
                add(master)
                add(phrase)
                for alias in getattr(artist_matcher, "master_aliases", {}).get(master, []):
                    add(alias)
    return values


def _show_has_artist_and_date(show_name: str, artist: str, date: str, artist_matcher=None, extra_artist_values: Optional[Sequence[str]] = None) -> bool:
    show = show_name or ""
    if not _show_has_date(show, date):
        return False
    artist_values = _artist_values_for_duplicate_check(artist, artist_matcher, extra_artist_values)
    return _show_matches_any_artist_value(show, artist_values)


def find_potential_duplicate_rows(tlo_home: str, artist: str, date: str, artist_matcher=None, extra_artist_values: Optional[Sequence[str]] = None) -> List[Dict[str, str]]:
    return [
        row for row in read_bootlist(tlo_home)
        if _show_has_artist_and_date(row.get("Show", ""), artist, date, artist_matcher, extra_artist_values)
    ]


def _norm_contains_either(left: str, right: str) -> bool:
    left_norm = normalized_compare_value(left)
    right_norm = normalized_compare_value(right)
    if not left_norm or not right_norm:
        return False
    if left_norm == right_norm:
        return True
    return left_norm in right_norm or right_norm in left_norm


def _compliant_string_date_string2(folder_path: str) -> Optional[Dict[str, str]]:
    """Return the best compliant String1 Date String2 row for one folder leaf."""
    leaf = os.path.basename(os.path.normpath(folder_path))
    matches = _compliant_string_date_matches(leaf, allow_string2=False)
    if not matches:
        return None
    row = dict(matches[0])
    row["folder_leaf"] = leaf
    return row


def _compliant_string_dash_string2_date(folder_path: str) -> Optional[Dict[str, str]]:
    """Return narrow compliant String1 - String2 Date information for one leaf."""
    leaf = os.path.basename(os.path.normpath(folder_path))
    row = _match_compliant_string_dash_string_date(leaf)
    if not row:
        return None
    out = dict(row)
    out["folder_leaf"] = leaf
    out["pattern"] = "string_dash_string_date"
    out["artist"] = row.get("string1", "").strip()
    out["show_name"] = " ".join(
        part for part in [out["artist"], row.get("date_norm", ""), row.get("string2", "")] if str(part or "").strip()
    ).strip()
    parentheticals = str(row.get("parentheticals", "") or "").strip()
    if parentheticals and out["show_name"] and not out["show_name"].endswith(parentheticals):
        out["show_name"] = f"{out['show_name']} {parentheticals}".strip()
    return out


def _compliant_string_dash_string2(folder_path: str) -> Optional[Dict[str, str]]:
    """Return compliant String1 - String2 information for one folder leaf.

    This is intentionally checked only after String1 Date String2 fails.  In
    compliant Add to Inventory mode, String1 is the artist and the show name is
    the literal ``String1 - String2`` value.  Duplicate detection for this
    branch is by show-name match only, not by artist/date.
    """
    leaf = os.path.basename(os.path.normpath(folder_path))
    row = _match_string_dash_string(leaf)
    if not row:
        return None
    show_name = f"{row.get('string1', '').strip()} - {row.get('string2', '').strip()}".strip()
    if not show_name or show_name == "-":
        return None
    out = dict(row)
    out["folder_leaf"] = leaf
    out["show_name"] = show_name
    out["artist"] = row.get("string1", "").strip()
    return out


def _bootlist_show_name_matches(tlo_home: str, show_name: str) -> List[Dict[str, str]]:
    """Return bootlist rows whose first column matches a show name."""
    target = normalized_compare_value(show_name)
    if not target:
        return []
    return [
        row for row in read_bootlist(tlo_home)
        if normalized_compare_value(_strip_pdup_suffix(row.get("Show", ""))) == target
    ]


def _artist_values_for_compliant_string1(string1: str, artist_matcher) -> List[str]:
    values: List[str] = []
    seen = set()

    def add(value: str) -> None:
        cleaned = str(value or "").strip()
        key = normalized_compare_value(cleaned)
        if cleaned and key and key not in seen:
            seen.add(key)
            values.append(cleaned)

    status, masters = lookup_artist_master_with_status(string1, artist_matcher)
    if status in {"matched", "collision"}:
        for master in masters:
            add(master)
            add(string1)
            for alias in getattr(artist_matcher, "master_aliases", {}).get(master, []):
                add(alias)

    # The Add to Inventory compliant path is often fed real-world folder names
    # where String1 is not an exact DB term but contains one, such as extra
    # site/source text plus an artist.  Use the same artist-line scanning helper
    # that the full metadata engine uses before declaring the folder new.
    for master, phrase in match_line_to_artists(string1, artist_matcher):
        add(master)
        add(phrase)
        add(string1)
        for alias in getattr(artist_matcher, "master_aliases", {}).get(master, []):
            add(alias)

    return values


def _show_matches_any_artist_value(show_name: str, values: Sequence[str]) -> bool:
    """Return True when a validated artist phrase occurs on token boundaries.

    Arbitrary substring matching is unsafe for artist identity (for example,
    ``Yes`` must not match ``Hayes``).  ``normalized_compare_value`` converts
    punctuation to spaces, so padding both sides gives a simple whole-token /
    whole-phrase containment test that still supports multi-word aliases.
    """
    show_norm = normalized_compare_value(show_name)
    if not show_norm:
        return False
    padded_show = f" {show_norm} "
    for value in values:
        value_norm = normalized_compare_value(value)
        if not value_norm:
            continue
        if value_norm == show_norm or f" {value_norm} " in padded_show:
            return True
    return False


def find_compliant_potential_duplicate_rows(tlo_home: str, folder_path: str, artist_matcher, artist_mode: str = "master") -> Tuple[List[Dict[str, str]], Optional[Dict[str, str]], List[str]]:
    """Duplicate check for compliant Add to Inventory folders.

    Compliant mode first checks the folder leaf for String1 Date String2.  If
    the date appears in bootlist column 1, String1 must resolve through the
    artist DB and the resolved master/alias/String1 value must match the same
    show-name cell before the folder is treated as a potential duplicate.
    """
    match = _compliant_string_date_string2(folder_path)
    if not match:
        match = _compliant_string_dash_string2_date(folder_path)
    if not match:
        return [], None, []
    date_value = match.get("date_norm", "") or ""
    string1 = (match.get("string1", "") or "").strip()
    if not date_value or not string1:
        return [], match, []
    if str(artist_mode or "master").strip().lower().replace("_", "-") in {"as-is", "asis", "as is", "raw"}:
        artist_values = [string1]
    else:
        artist_values = _artist_values_for_compliant_string1(string1, artist_matcher)
    if not artist_values:
        return [], match, []
    date_rows = [row for row in read_bootlist(tlo_home) if date_value in (row.get("Show", "") or "")]
    if not date_rows:
        return [], match, artist_values
    matches = [row for row in date_rows if _show_matches_any_artist_value(row.get("Show", ""), artist_values)]
    return matches, match, artist_values


def find_potential_duplicate_rows_for_folder(config, folder_path: str, record, artist_matcher) -> List[Dict[str, str]]:
    if getattr(config, "compliant", False):
        matches, match, artist_values = find_compliant_potential_duplicate_rows(config.TLOHome, folder_path, artist_matcher, getattr(config, "compliant_artist_mode", "master"))
        if matches:
            return matches
        # If String1 Date String2 did not match, try the compliant
        # String1 - String2 branch.  This branch has no reliable date, so the
        # duplicate check is deliberately limited to an exact normalized show
        # name comparison against bootlist column 1.
        if match is None:
            dash_match = _compliant_string_dash_string2(folder_path)
            if dash_match is not None:
                return _bootlist_show_name_matches(config.TLOHome, dash_match.get("show_name", ""))
        # If the compliant String1 Date String2 pattern matched but its exact
        # String1 artist lookup did not find a row, still let the resolved
        # metadata check run.  That keeps the updater aligned with the full
        # inventory engine and prevents known shows from being staged merely
        # because String1 contained extra source text or an alias variant.
        if match is not None:
            date_value = match.get("date_norm", "") or getattr(record, "date", "")
            fallback_matches = find_potential_duplicate_rows(
                config.TLOHome,
                getattr(record, "artist", ""),
                date_value,
                artist_matcher=artist_matcher,
                extra_artist_values=[match.get("string1", "") or ""] + list(artist_values or []),
            )
            if fallback_matches:
                return fallback_matches
            return []
    return find_potential_duplicate_rows(
        config.TLOHome,
        getattr(record, "artist", ""),
        getattr(record, "date", ""),
        artist_matcher=artist_matcher,
        extra_artist_values=[getattr(record, "show_name", "") or "", os.path.basename(os.path.normpath(folder_path))],
    )


def _record_dict_for_new_folder(config, folder_path: str, record, artist_matcher) -> Dict[str, str]:
    record_dict = _metadata_to_record_dict(record)
    if getattr(config, "compliant", False):
        matches, match, artist_values = find_compliant_potential_duplicate_rows(config.TLOHome, folder_path, artist_matcher, getattr(config, "compliant_artist_mode", "master"))
        if match is not None and not artist_values and match.get("pattern") != "string_dash_string_date":
            # Compliant String1 Date String2 with no artist DB match: keep the
            # folder leaf as the show name, per Add to Inventory rules.  The
            # newer String1 - String2 Date branch already has a safe raw-artist
            # fallback from the full compliant metadata parser, so preserve it.
            record_dict["show_name"] = os.path.basename(os.path.normpath(folder_path))
        elif match is None:
            # Compliant fallback: if the folder leaf is String1 - String2,
            # String1 is the artist and the show name remains exactly
            # String1 - String2.
            dash_match = _compliant_string_dash_string2(folder_path)
            if dash_match is not None:
                record_dict["artist"] = dash_match.get("artist", "")
                record_dict["show_name"] = dash_match.get("show_name", "")
                record_dict["date"] = ""
                record_dict["venue"] = dash_match.get("string2", "")
                record_dict["location"] = ""
                record_dict["album_name"] = dash_match.get("string2", "")
    return record_dict


def _unique_destination_path(dest_dir: str, leaf_name: str) -> str:
    os.makedirs(dest_dir, exist_ok=True)
    base = leaf_name or "folder"
    candidate = os.path.join(dest_dir, base)
    if not os.path.exists(candidate):
        return candidate
    index = 2
    while True:
        candidate = os.path.join(dest_dir, f"{base}_{index}")
        if not os.path.exists(candidate):
            return candidate
        index += 1


def _move_source_and_target_share_device(source: str, destination_dir: str) -> bool:
    """Best-effort topology check; EXDEV from rename is authoritative."""
    try:
        return os.stat(source).st_dev == os.stat(destination_dir).st_dev
    except OSError as exc:
        raise InventoryUpdateError(f"Cannot verify Add Shows transfer filesystem: {exc}") from exc


def _verified_cross_device_folder_move(source: str, destination_dir: str, leaf: str) -> str:
    """Copy every entry to hidden staging, verify full SHA-256 tree, then publish.

    Unlike shutil.move's cross-device fallback, the source cannot be deleted
    until the entire source tree has been compared against the published copy.
    A failed copy/verification leaves the source untouched and no visible show.
    """
    from tlo_tag_lib import (  # Existing copy/delete verification and no-replace publish primitives.
        _cleanup_owned_partial,
        _create_owned_partial_copy,
        _publish_verified_transfer,
        _tree_contains_symlink,
        _verify_copy_by_file_size,
        _verify_copy_exact,
    )

    if _tree_contains_symlink(source):
        raise InventoryUpdateError(f"Add Shows cross-device move refuses symbolic links: {source}")
    stage = _create_owned_partial_copy(destination_dir)
    try:
        # Include all files, including recovery material, when moving ownership.
        try:
            shutil.copytree(source, stage, dirs_exist_ok=True, symlinks=True)
        except shutil.Error as exc:
            # shutil.Error carries raw tuple lists, often with absolute source
            # paths. Surface a useful failure and retain the original tree.
            failures = exc.args[0] if exc.args else []
            count = len(failures) if isinstance(failures, list) else 1
            raise InventoryUpdateError(
                f"Add Shows could not copy {count} file(s) to the verified staging area. "
                "The original folder was not deleted; inspect file permissions, "
                "open handles and available space before retrying."
            ) from exc
        if _tree_contains_symlink(stage):
            raise InventoryUpdateError(f"Add Shows staged copy contains symbolic links: {stage}")
        _verify_copy_by_file_size(source, stage)
        _verify_copy_exact(source, stage)
        published = _publish_verified_transfer(stage, destination_dir, leaf, source)
    finally:
        _cleanup_owned_partial(stage)
    try:
        shutil.rmtree(source)
    except OSError as exc:
        raise InventoryUpdateError(
            "Add Shows destination was fully verified and published, but cleanup of "
            f"the source failed: {source}; destination={published}. "
            "Both locations may contain files; reconcile manually before retrying. "
            f"Details: {exc}"
        ) from exc
    return published


def move_folder_to(folder_path: str, dest_dir: str, *, compliant_name: bool = False) -> str:
    """Move an Add Shows folder without unverified cross-device source deletion."""
    from tlo_tag_lib import _publish_staged_directory_noreplace, _unique_destination_path as allocate_show_path

    source = os.path.normpath(folder_path)
    target_dir = os.path.normpath(dest_dir)
    if not os.path.isdir(source) or os.path.islink(source):
        raise InventoryUpdateError(f"Add Shows source must be a real directory: {source}")
    os.makedirs(target_dir, exist_ok=True)
    try:
        nested_destination = os.path.commonpath((os.path.realpath(source), os.path.realpath(target_dir))) == os.path.realpath(source)
    except ValueError:  # Different Windows drive letters are not comparable.
        nested_destination = False
    if nested_destination:
        raise InventoryUpdateError("Add Shows destination cannot be the source or inside its tree")
    leaf = os.path.basename(source)
    if _move_source_and_target_share_device(source, target_dir):
        for _ in range(100):
            destination = (allocate_show_path(target_dir, leaf, source) if compliant_name else
                           _unique_destination_path(target_dir, leaf))
            try:
                _publish_staged_directory_noreplace(source, destination)
                return destination
            except OSError as exc:
                if exc.errno == errno.EXDEV:
                    break
                if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                    continue
                raise
        else:
            raise InventoryUpdateError(f"No free destination for Add Shows move: {target_dir}")
    return _verified_cross_device_folder_move(source, target_dir, leaf)


def _rewrite_path_under_root(path_name: str, old_root: str, new_root: str) -> str:
    if not path_name:
        return path_name
    try:
        normalized_path = os.path.normpath(path_name)
        normalized_old = os.path.normpath(old_root)
        if os.path.commonpath([normalized_path, normalized_old]) != normalized_old:
            return normalized_path
        rel = os.path.relpath(normalized_path, normalized_old)
        return os.path.normpath(os.path.join(new_root, rel))
    except (OSError, ValueError):
        return path_name


def _rewrite_record_dict_paths(record_dict: Dict[str, str], old_root: str, new_root: str) -> Dict[str, str]:
    for key in ("main_dir_path", "setlist_file"):
        if record_dict.get(key):
            record_dict[key] = _rewrite_path_under_root(record_dict[key], old_root, new_root)
    for key in ("setlist_files_json", "music_dirs_json"):
        raw_value = record_dict.get(key, "")
        if not raw_value:
            continue
        try:
            values = json.loads(raw_value)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if isinstance(values, list):
            record_dict[key] = json.dumps([_rewrite_path_under_root(value, old_root, new_root) for value in values], ensure_ascii=False)
    return record_dict




def _folder_name_write_needed(source_root: str, target_leaf: str) -> bool:
    return folder_name_write_needed(source_root, target_leaf)

def _rename_add_shows_folder_compliantly(config, folder_path: str, record_dict: Dict[str, str]) -> str:
    """Rename an Add Shows source folder in place when Rename Compliantly is enabled."""
    if not bool(getattr(config, "rename_compliantly", False)):
        return folder_path
    source_root = os.path.normpath(folder_path)
    if not os.path.isdir(source_root):
        raise InventoryUpdateError(f"Rename Compliantly source missing: {source_root}")
    original_leaf = os.path.basename(source_root)
    target_leaf, reason = resolved_show_target(record_dict, original_leaf)
    if not target_leaf:
        raise InventoryUpdateError(f"Rename Compliantly refused: {reason}")
    commit_resolved_show_name(record_dict, target_leaf)
    parent_dir = os.path.dirname(source_root)
    direct_target = os.path.normpath(os.path.join(parent_dir, target_leaf))
    if not _folder_name_write_needed(source_root, target_leaf):
        return source_root
    if os.path.lexists(direct_target) and not same_existing_entry(source_root, direct_target):
        from tlo_tag_lib import _unique_destination_path as allocate_show_path
        destination = allocate_show_path(parent_dir, target_leaf, source_root)
    else:
        destination = direct_target
    try:
        rename_folder_exact_case(source_root, destination, no_replace=True)
    except (OSError, ValueError) as exc:
        raise InventoryUpdateError(f"Rename Compliantly failed for {source_root}: {exc}") from exc
    _rewrite_record_dict_paths(record_dict, source_root, destination)
    commit_resolved_show_name(record_dict, os.path.basename(destination))
    return os.path.normpath(destination)


def _used_setlist_names(tlo_home: str) -> set:
    setlists_dir = os.path.join(tlo_home, "setlists")
    os.makedirs(setlists_dir, exist_ok=True)
    return {os.path.basename(path_name) for path_name in scandir_matching_files(setlists_dir, "*.txt")}


def create_or_replace_generated_setlist(tlo_home: str, record_dict: Dict[str, str], *, exclusive: bool = False) -> str:
    setlists_dir = os.path.join(tlo_home, "setlists")
    os.makedirs(setlists_dir, exist_ok=True)
    used = _used_setlist_names(tlo_home)
    base = _setlist_base_from_record(record_dict, fallback="Show")
    filename = _unique_setlist_filename(base, used)
    target = os.path.join(setlists_dir, filename)
    text = _export_combined_setlist_text(record_dict)
    if not exclusive:
        _write_text_file(target, text)
    else:
        # Full-path Manual Tweaks owns only a newly created export. Do not
        # overwrite a concurrent file or leave a partial export on write error.
        owned = None
        try:
            with open(target, "x", encoding="utf-8", newline="\n") as stream:
                owned = os.fstat(stream.fileno())
                stream.write(text)
                if not text.endswith("\n"):
                    stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            if owned is not None and os.path.isfile(target) and os.path.samestat(owned, os.stat(target)):
                os.unlink(target)
            raise
    return target



_WINDOWS_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:(?:[\\/].*)?$")
_WSL_MOUNT_PATH_RE = re.compile(r"^/mnt/[A-Za-z](?:/.*)?$", re.IGNORECASE)


def _is_rooted_storage_path(path_text: str) -> bool:
    text = str(path_text or "").strip()
    return bool(unc_root(text) or _WINDOWS_DRIVE_PATH_RE.match(text) or _WSL_MOUNT_PATH_RE.match(text) or os.path.isabs(text))


def _path_contains_parent_segment(path_text: str) -> bool:
    return any(part == ".." for part in re.split(r"[\\/]+", str(path_text or "").strip()))


def _canonical_safe_delete_path(path_text: str, *, tlo_home: str = "") -> str:
    """Return a canonical destructive target only when it is below a volume root.

    Validation is intentionally syntax-aware so Windows/WSL/macOS paths remain
    safe even when the source bundle is tested on a different operating system.
    Literal parent traversal is rejected before normalization.
    """
    text = str(path_text or "").strip()
    if not text or _path_contains_parent_segment(text):
        return ""

    target = ""
    win = re.match(r"^(?P<drive>[A-Za-z]):(?P<sep>[\\/])(?P<rest>.+)$", text)
    if win:
        rest = [part for part in re.split(r"[\\/]+", win.group("rest")) if part not in {"", "."}]
        if not rest:
            return ""
        target = ntpath.normpath(f"{win.group('drive').upper()}:\\" + "\\".join(rest))
    elif re.match(r"^[A-Za-z]:$", text):
        return ""  # drive-relative path, never safe for destructive output
    else:
        slash = text.replace("\\", "/")
        if not slash.startswith("/"):
            return ""
        parts = [part for part in slash.split("/") if part not in {"", "."}]
        minimum_components = 0
        if len(parts) >= 2 and parts[0].casefold() == "mnt" and len(parts[1]) == 1 and parts[1].isalpha():
            minimum_components = 3                         # /mnt/e/<folder>
        elif len(parts) >= 2 and parts[0].casefold() == "volumes":
            minimum_components = 3                         # /Volumes/<volume>/<folder>
        elif len(parts) >= 3 and parts[0].casefold() == "media":
            minimum_components = 4                         # /media/<user>/<volume>/<folder>
        elif len(parts) >= 4 and parts[0].casefold() == "run" and parts[1].casefold() == "media":
            minimum_components = 5                         # /run/media/<user>/<volume>/<folder>
        else:
            # Destructive scripts accept only explicitly recognized storage-root
            # syntaxes. An arbitrary absolute path such as /Artist is not enough
            # evidence of a volume identity.
            return ""
        if not target:
            if len(parts) < minimum_components:
                return ""
            target = "/" + "/".join(parts)
            target = posixpath.normpath(target)

    if tlo_home:
        # Compare paths using the syntax of the *recorded path*, not the OS
        # running this code.  In particular, ntpath must also be used when
        # verifying a Windows drive path from WSL or a Linux test fixture.
        # A destructive target cannot be TLOHome, above it, or inside it.
        def comparable(value: str) -> str:
            """Use one syntax for X:\\dir and /mnt/x/dir, on every host OS."""
            raw = str(value or "").strip()
            drive = re.match(r"^([A-Za-z]):[\\/](.*)$", raw)
            if drive:
                # Windows drive labels are case-insensitive, as are their paths.
                return posixpath.normpath("/mnt/" + drive.group(1).lower() + "/" + drive.group(2).replace("\\", "/")).casefold()
            normalized = posixpath.normpath(raw.replace("\\", "/"))
            if re.match(r"^/mnt/[A-Za-z](?:/|$)", normalized, re.I):
                return normalized.casefold()
            return normalized

        home = comparable(tlo_home)
        candidate = comparable(target)
        if home.startswith("/") and candidate.startswith("/"):
            common = posixpath.commonpath((home, candidate))
            if common in {home, candidate}:
                return ""
        elif home == candidate:
            return ""
    return target


def _join_storage_root(root_path: str, folder_leaf: str) -> str:
    root = str(root_path or "").strip()
    leaf = str(folder_leaf or "").strip().strip("\\/")
    if not root:
        return leaf
    if unc_root(root):
        return ntpath.normpath(ntpath.join(root.replace("/", "\\"), leaf))
    if _WINDOWS_DRIVE_PATH_RE.match(root):
        root = root.replace("/", "\\")
        if len(root) == 2 and root[1] == ":":
            root += "\\"
        return ntpath.normpath(ntpath.join(root, leaf))
    return os.path.normpath(os.path.join(root, leaf))


def _resolve_storage_label_for_root(root_path: str) -> str:
    if not root_path:
        return ""
    try:
        from tlo_bootlist_volume_policy import os_volume_label_for_path
        return os_volume_label_for_path(root_path)
    except Exception:
        return ""


def _split_storage_designation(value: str) -> Tuple[str, str]:
    """Return (visible volume label, physical drive/root) from Add Shows input.

    Supported examples:
      Backup-1                    -> label only, no root
      [Backup-1]E:                -> label plus Windows drive
      [Backup-1]E:\\Music          -> label plus Windows path
      [Backup-1]/mnt/e            -> label plus WSL/Linux root
      E: or /mnt/e                -> OS label if resolvable, plus root
    """
    text = str(value or "").strip()
    if not text:
        return "", ""
    if text.startswith("["):
        label, path_part = parse_volume_path_value(text)
        return label.strip(), path_part.strip()
    if _is_rooted_storage_path(text):
        return _resolve_storage_label_for_root(text), text
    return text, ""


def _normalized_volume_label(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _syntactic_partition_key(path_text: str) -> str:
    """Return a stable partition key for common Windows/WSL/macOS/Linux roots."""
    text = str(path_text or "").strip()
    if not text:
        return ""
    windows = re.match(r"^(?P<drive>[A-Za-z]):(?:[\\/].*)?$", text)
    if windows:
        return f"drive:{windows.group('drive').casefold()}"
    if unc_root(text):
        return unc_label(text)
    slash = text.replace("\\", "/")
    wsl = re.match(r"^/mnt/(?P<drive>[A-Za-z])(?:/.*)?$", slash, re.IGNORECASE)
    if wsl:
        return f"drive:{wsl.group('drive').casefold()}"
    parts = [part for part in slash.split("/") if part]
    if len(parts) >= 2 and parts[0].casefold() == "volumes":
        return f"mount:/volumes/{parts[1].casefold()}"
    if len(parts) >= 3 and parts[0].casefold() == "media":
        return f"mount:/media/{parts[1].casefold()}/{parts[2].casefold()}"
    if len(parts) >= 4 and parts[0].casefold() == "run" and parts[1].casefold() == "media":
        return f"mount:/run/media/{parts[2].casefold()}/{parts[3].casefold()}"
    return ""


def _storage_designation_parts(value: str, *, bootlist_row: bool = False) -> Tuple[str, str]:
    if bootlist_row:
        label, path_text = parse_volume_path_value(value)
    else:
        label, path_text = _split_storage_designation(value)
    return _normalized_volume_label(label), str(path_text or "").strip()


def _same_partition_relation(current_storage: str, bootlist_volume_path: str) -> Optional[bool]:
    """Return True/False for same/different partition, or None if unknowable.

    Rooted drive/mount identity takes precedence over a volume-label mismatch.
    Label comparison is the fallback for legacy rows that do not retain a
    physical root.  When neither side provides enough information, callers keep
    the pre-Build-399 duplicate workflow rather than guessing that a comparison
    is unavailable.
    """
    current_label, current_path = _storage_designation_parts(current_storage, bootlist_row=False)
    row_label, row_path = _storage_designation_parts(bootlist_volume_path, bootlist_row=True)

    current_key = _syntactic_partition_key(current_path)
    row_key = _syntactic_partition_key(row_path)
    if current_key and row_key:
        return current_key == row_key

    if current_path and row_path and os.path.exists(current_path) and os.path.exists(row_path):
        try:
            return os.stat(current_path).st_dev == os.stat(row_path).st_dev
        except OSError:
            pass

    if current_label and row_label:
        return current_label == row_label
    return None


def potential_duplicate_matches_are_remote_only(matches: Sequence[Dict[str, str]], current_storage: str) -> bool:
    """Return True only when every potential match is definitely on another partition."""
    relations = [
        _same_partition_relation(current_storage, row.get("VolumePath", ""))
        for row in (matches or [])
    ]
    return bool(relations) and all(relation is False for relation in relations)


def _strip_pdup_suffix(show_name: str) -> str:
    return PDUP_SUFFIX_RE.sub("", str(show_name or "").strip()).strip()


def _format_add_shows_volume_path(current_storage: str, folder_leaf: str) -> str:
    label, root_path = _split_storage_designation(current_storage)
    if root_path:
        # Add Shows backup rows must retain the drive/mount root so later
        # deleteBackupFolders commands can target the actual old backup folder.
        return f"[{str(label or '').strip()}] {_join_storage_root(root_path, folder_leaf)}"
    return _format_bootlist_volume_path(label, folder_leaf)


def _delete_target_from_bootlist_volume_path(volume_path: str, *, tlo_home: str = "") -> Tuple[str, str]:
    volume_label, path_to_delete = parse_volume_path_value(volume_path)
    if tlo_home:
        from tlo_storage_identities import registered_entry, verified_roots, physical_path
        item = registered_entry(tlo_home, volume_label)
        if item:
            from tlo_copy_requests import _candidate_mount_roots
            _item, current = verified_roots(tlo_home, _candidate_mount_roots()).get(volume_label.casefold(), (item, ""))
            path_to_delete = physical_path(item, current, path_to_delete)
            # Cleanup templates still check the actual OS volume label at
            # execution time, never the internal registered inventory name.
            volume_label = _resolve_storage_label_for_root(current) if current else ""
    safe_path = _canonical_safe_delete_path(path_to_delete, tlo_home=tlo_home)
    return str(volume_label or "").strip(), safe_path


def _delete_path_from_bootlist_volume_path(volume_path: str, *, tlo_home: str = "") -> str:
    _volume_label, safe_path = _delete_target_from_bootlist_volume_path(volume_path, tlo_home=tlo_home)
    return safe_path

def _add_bootlist_row_for_record(tlo_home: str, record_dict: Dict[str, str], current_volume: str, folder_leaf: str, setlist_path: str = "") -> None:
    show = _adjust_show_name_for_output(dict(record_dict))
    if not show:
        raise InventoryUpdateError(f"Unable to create show name for {record_dict.get('main_dir_path') or folder_leaf}")
    rows = read_bootlist(tlo_home)
    from tlo_storage_identities import storage_name_and_path, registered_entry, has_storage_identities
    label, root = _split_storage_designation(current_volume)
    volume_path = _format_add_shows_volume_path(current_volume, folder_leaf)
    if root and os.path.isdir(root) and has_storage_identities(tlo_home):
        label, canonical = storage_name_and_path(tlo_home, _join_storage_root(root, folder_leaf))
        if registered_entry(tlo_home, label):
            volume_path = _format_bootlist_volume_path(label, canonical)
    rows.append({
        "Show": show,
        "VolumePath": volume_path,
        "Setlist": os.path.basename(setlist_path) if setlist_path else "",
        **{key: record_dict.get(key, "") for key in RELATIONSHIP_FIELDS},
    })
    write_bootlist(tlo_home, rows)


def _remove_bootlist_rows(tlo_home: str, remove_rows: Sequence[Dict[str, str]]) -> None:
    keys = {(row.get("Show", ""), row.get("VolumePath", "")) for row in remove_rows}
    rows = [row for row in read_bootlist(tlo_home) if (row.get("Show", ""), row.get("VolumePath", "")) not in keys]
    write_bootlist(tlo_home, rows)


def parse_volume_path_value(volume_path: str) -> Tuple[str, str]:
    value = (volume_path or "").strip()
    match = re.match(r"^\[(?P<volume>[^\]]*)\]\s*(?P<path>.*)$", value)
    if match:
        return match.group("volume").strip(), match.group("path").strip()
    return "", value


def infer_setlist_paths_for_show(tlo_home: str, show_name: str) -> List[str]:
    setlists_dir = os.path.join(tlo_home, "setlists")
    if not os.path.isdir(setlists_dir):
        return []
    base = _normalized_setlist_base(show_name, fallback="Show")
    candidates: List[str] = []
    exact = os.path.join(setlists_dir, f"{base}.txt")
    if os.path.isfile(exact):
        candidates.append(exact)
    for path_name in scandir_matching_files(setlists_dir, "*.txt"):
        name = os.path.basename(path_name)
        if path_name in candidates:
            continue
        if is_setlist_family_name(name, base, ".txt"):
            candidates.append(path_name)
    return candidates


def _running_under_wsl() -> bool:
    if os.name == "nt":
        return False
    try:
        with open("/proc/version", "r", encoding="utf-8") as infile:
            value = infile.read().casefold()
        return "microsoft" in value or "wsl" in value
    except OSError:
        return False


def _delete_command_path_for_script(script_path: str, path_to_delete: str) -> str:
    """Translate a rooted bootlist path into the syntax of the generated script."""
    raw = str(path_to_delete or "").strip()
    if not raw:
        return ""
    is_bat = str(script_path or "").casefold().endswith(".bat")
    win = re.match(r"^(?P<drive>[A-Za-z]):(?:[\\/](?P<rest>.*))?$", raw)
    wsl = re.match(r"^/mnt/(?P<drive>[A-Za-z])(?:/(?P<rest>.*))?$", raw.replace("\\", "/"), re.IGNORECASE)
    if is_bat:
        if win:
            drive = win.group("drive").upper()
            rest = (win.group("rest") or "").replace("/", "\\")
            return f"{drive}:\\{rest}" if rest else f"{drive}:\\"
        if wsl:
            drive = wsl.group("drive").upper()
            rest = (wsl.group("rest") or "").replace("/", "\\")
            return f"{drive}:\\{rest}" if rest else f"{drive}:\\"
        return ""
    if win:
        if not _running_under_wsl():
            return ""
        drive = win.group("drive").casefold()
        rest = (win.group("rest") or "").replace("\\", "/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"
    if raw.startswith("/"):
        return os.path.normpath(raw)
    return ""


def _batch_escape_literal(value: str) -> str:
    """Escape a literal that is written inside a double-quoted batch argument.

    In cmd.exe metacharacters such as &, ^, |, < and > are literal inside
    double quotes. Percent signs still expand environment variables, so only
    percent signs are doubled. Windows path components cannot contain a quote.
    """
    return str(value or "").replace("%", "%%").replace('"', '""')


def _delete_guard_root(path_to_delete: str) -> str:
    win = re.match(r"^(?P<drive>[A-Za-z]):[\\/]", path_to_delete)
    if win:
        return f"{win.group('drive').upper()}:\\"
    slash = path_to_delete.replace("\\", "/")
    parts = [part for part in slash.split("/") if part]
    if len(parts) >= 2 and parts[0].casefold() == "mnt" and len(parts[1]) == 1:
        return f"/mnt/{parts[1].casefold()}"
    if len(parts) >= 2 and parts[0].casefold() == "volumes":
        return f"/Volumes/{parts[1]}"
    if len(parts) >= 3 and parts[0].casefold() == "media":
        return "/" + "/".join(parts[:3])
    if len(parts) >= 4 and parts[0].casefold() == "run" and parts[1].casefold() == "media":
        return "/" + "/".join(parts[:4])
    return os.path.dirname(path_to_delete)


def _windows_delete_guard_command() -> str:
    """Check exact volume identity and folder safety before deferred rmdir.

    This is a guard, NOT a deletion or a reversal mechanism. A batch template
    can be copied to a different inventory host; the drive letter must point
    to a volume whose actual label still equals the recorded label. Untrusted
    strings are passed through environment variables, not PowerShell source.
    """
    payload = r"""try {
$p=$env:TLO_DELETE_TARGET
if ($p -notmatch '^[A-Za-z]:\\' -or $p.Length -le 3) { throw 'unsafe path' }
$expected=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($env:TLO_DELETE_LABEL_B64))
$drive=[IO.DriveInfo]::new($p.Substring(0,3))
if (-not $drive.IsReady -or [string]::IsNullOrEmpty($drive.VolumeLabel) -or -not [string]::Equals($drive.VolumeLabel,$expected,[StringComparison]::Ordinal)) { throw 'wrong or unverifiable volume label' }
$item=Get-Item -LiteralPath $p -ErrorAction Stop
if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'unsafe folder or reparse point' }
exit 0
} catch { Write-Error ('SKIPPED: '+$_.Exception.Message); exit 1 }"""
    command = base64.b64encode(payload.encode("utf-16le")).decode("ascii")
    return f'"%__APPDIR__%WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -NonInteractive -EncodedCommand {command}'


def _append_delete_command(script_path: str, path_to_delete: str, volume_label: str = "") -> bool:
    translated = _delete_command_path_for_script(script_path, path_to_delete)
    if not translated:
        return False
    if script_path.lower().endswith(".bat") and any(ord(ch) < 32 or ch == '"' for ch in translated):
        # Never allow a malformed bootlist path to introduce batch commands.
        return False
    os.makedirs(os.path.dirname(script_path), exist_ok=True)
    is_bat = script_path.lower().endswith(".bat")
    existed = os.path.exists(script_path)
    newline = "\r\n" if is_bat else "\n"
    label = str(volume_label or "").strip()
    root = _delete_guard_root(translated)
    with open(script_path, "a", encoding="utf-8", newline="") as outfile:
        if not existed and not is_bat:
            outfile.write("#!/bin/sh" + newline)
            outfile.write("set -eu" + newline)
            outfile.write("TLO_DELETED_COUNT=0; TLO_SKIPPED_COUNT=0" + newline)
            outfile.write("trap 'printf \"TLO cleanup: deleted=%s skipped=%s\\n\" \"$TLO_DELETED_COUNT\" \"$TLO_SKIPPED_COUNT\"' EXIT" + newline)
        if is_bat:
            if not existed:
                outfile.write("setlocal DisableDelayedExpansion" + newline)
                outfile.write("chcp 65001 >nul" + newline)
                outfile.write("REM To adjust drive letters, edit each TLO_DELETE_TARGET value; do not edit just the comments." + newline)
                outfile.write("REM The runtime volume check and rmdir use one target variable." + newline)
                outfile.write("REM [] identifies an unlabeled volume; its deletion is always disabled." + newline + newline)
            safe_path = _batch_escape_literal(translated)
            # Volume labels containing controls must remain inert in REM lines.
            visible_label = "".join(ch if ord(ch) >= 32 and ord(ch) != 127 else "?" for ch in label)
            safe_label = _batch_escape_literal(visible_label)
            outfile.write(f'REM "[{safe_label}]" "{safe_path}"' + newline)
            if not label:
                outfile.write(f'echo SKIPPED: unlabeled volume cannot be verified for "{safe_path}"' + newline)
                outfile.write('REM SAFETY: rmdir disabled for an unlabeled or unverifiable volume.' + newline + newline)
            else:
                expected_base64 = base64.b64encode(label.encode("utf-16le")).decode("ascii")
                token = uuid.uuid4().hex
                skip = f':TLO_SKIP_{token}'
                done = f':TLO_DONE_{token}'
                outfile.write('REM PERMANENT removal by rmdir; this script has no undo. Verify paths before running.' + newline)
                outfile.write(f'set "TLO_DELETE_TARGET={safe_path}"' + newline)
                outfile.write('set "TLO_DELETE_DRIVE=%TLO_DELETE_TARGET:~0,1%"' + newline)
                outfile.write(f'set "TLO_DELETE_LABEL_B64={expected_base64}"' + newline)
                outfile.write('if not exist "%__APPDIR__%WindowsPowerShell\\v1.0\\powershell.exe" goto ' + skip + newline)
                outfile.write('if exist "%TLO_DELETE_TARGET%\\" (' + newline)
                outfile.write('  ' + _windows_delete_guard_command() + newline)
                outfile.write('  if errorlevel 1 goto ' + skip + newline)
                outfile.write('  echo Removing \"%TLO_DELETE_TARGET%\" after volume-label verification' + newline)
                outfile.write('  rmdir /s /q \"%TLO_DELETE_TARGET%\"' + newline)
                outfile.write('  if errorlevel 1 goto ' + skip + newline)
                outfile.write('  if exist "%TLO_DELETE_TARGET%\\NUL" goto ' + skip + newline)
                outfile.write(') else (' + newline)
                outfile.write('  echo Not found "%TLO_DELETE_TARGET%"' + newline)
                outfile.write(')' + newline)
                outfile.write(f'goto {done}' + newline)
                outfile.write(skip + newline)
                outfile.write('echo SKIPPED: rmdir failed or wrong/unverifiable volume for "%TLO_DELETE_TARGET%"' + newline)
                outfile.write(done + newline + newline)
        else:
            if label:
                qroot = shlex.quote(root)
                qlabel = shlex.quote(label)
                outfile.write(f"TLO_EXPECTED_LABEL={qlabel}; TLO_ROOT={qroot}" + newline)
                outfile.write("TLO_ACTUAL_LABEL=''" + newline)
                outfile.write("if command -v powershell.exe >/dev/null 2>&1 && printf '%s' \"$TLO_ROOT\" | grep -Eq '^/mnt/[A-Za-z]$'; then TLO_DRIVE=$(printf '%s' \"$TLO_ROOT\" | cut -c6 | tr '[:lower:]' '[:upper:]'); TLO_ACTUAL_LABEL=$(powershell.exe -NoProfile -Command \"(Get-Volume -DriveLetter '$TLO_DRIVE').FileSystemLabel\" 2>/dev/null | tr -d '\\r' || true); " +
                              "elif command -v diskutil >/dev/null 2>&1; then TLO_ACTUAL_LABEL=$(diskutil info \"$TLO_ROOT\" 2>/dev/null | awk -F: '/Volume Name/{sub(/^[ \\t]+/,\"\",$2); print $2; exit}'); " +
                              "elif command -v findmnt >/dev/null 2>&1; then TLO_ACTUAL_LABEL=$(findmnt -n -o LABEL --target \"$TLO_ROOT\" 2>/dev/null || true); fi" + newline)
                outfile.write('if [ -n "$TLO_ACTUAL_LABEL" ] && [ "$TLO_ACTUAL_LABEL" = "$TLO_EXPECTED_LABEL" ]; then' + newline)
                outfile.write(f"  printf '%s\\n' {shlex.quote('Deleting ' + translated)}" + newline)
                outfile.write(f"  rm -rf -- {shlex.quote(translated)}" + newline)
                outfile.write('  TLO_DELETED_COUNT=$((TLO_DELETED_COUNT + 1))' + newline)
                outfile.write('else' + newline)
                outfile.write('  printf \"SKIPPED: wrong or unverifiable volume for %s; expected %s\\n\" \"' + '$TLO_ROOT' + '\" \"' + '$TLO_EXPECTED_LABEL' + '\" >&2' + newline)
                outfile.write('  TLO_SKIPPED_COUNT=$((TLO_SKIPPED_COUNT + 1))' + newline)
                outfile.write('fi' + newline)
            else:
                outfile.write(
                    f"printf '%s\\n' {shlex.quote('SKIPPED: unlabeled volume cannot be verified automatically; manually verify before deleting ' + translated)}"
                    + newline
                )
                outfile.write("TLO_SKIPPED_COUNT=$((TLO_SKIPPED_COUNT + 1))" + newline)
                outfile.write("# SAFETY: destructive command disabled because this volume had no label to verify." + newline)
                outfile.write(f"# rm -rf -- {shlex.quote(translated)}" + newline)
    if not is_bat:
        try:
            os.chmod(script_path, 0o755)
        except OSError:
            pass
    return True



def _json_list_value(value) -> List[str]:
    if not value:
        return []
    if isinstance(value, list):
        return [os.path.normpath(str(item)) for item in value if str(item or "").strip()]
    try:
        parsed = json.loads(str(value))
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [os.path.normpath(str(item)) for item in parsed if str(item or "").strip()]


def _json_metadata_list(value):
    try:
        parsed = json.loads(value or "[]")
    except (ValueError, TypeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _record_namespace_from_dict(record_dict: Dict[str, str]):
    """Return an attribute-style metadata object for Add Shows tag-in-place/logging."""
    main_dir_path = os.path.normpath(str(record_dict.get("main_dir_path", "") or ""))
    setlist_file = os.path.normpath(str(record_dict.get("setlist_file", "") or "")) if record_dict.get("setlist_file") else ""
    setlist_files = _json_list_value(record_dict.get("setlist_files_json", ""))
    if setlist_file and setlist_file not in setlist_files:
        setlist_files.insert(0, setlist_file)
    music_dirs = _json_list_value(record_dict.get("music_dirs_json", ""))
    if main_dir_path and not music_dirs:
        music_dirs = [main_dir_path]
    return SimpleNamespace(
        group_number=int(record_dict.get("group_number") or 1),
        main_dir_name=os.path.basename(main_dir_path) if main_dir_path else "",
        main_dir_path=main_dir_path,
        setlist_file=setlist_file,
        setlist_files=setlist_files,
        music_dirs=music_dirs,
        music_file_count=int(record_dict.get("music_file_count") or 0),
        volume_label=str(record_dict.get("volume_label", "") or ""),
        artist=str(record_dict.get("artist", "") or ""),
        date=str(record_dict.get("date", "") or ""),
        venue=str(record_dict.get("venue", "") or ""),
        location=str(record_dict.get("location", "") or ""),
        city=str(record_dict.get("city", "") or ""),
        region=str(record_dict.get("region", "") or ""),
        country=str(record_dict.get("country", "") or ""),
        qualifier=str(record_dict.get("qualifier", "") or ""),
        parentheticals=str(record_dict.get("parentheticals", "") or ""),
        album_name=str(record_dict.get("album_name", "") or ""),
        event=str(record_dict.get("event", "") or ""),
        descriptor=str(record_dict.get("descriptor", "") or ""),
        descriptor_source=str(record_dict.get("descriptor_source", "") or ""),
        is_24_bit=str(record_dict.get("is_24_bit", "") or "").casefold() == "yes",
        show_name=str(record_dict.get("show_name", "") or ""),
        show_in_conflict=str(record_dict.get("show_in_conflict", "") or "").casefold() == "yes",
        setlistfm_setlist_candidates=[],
        flac_tag_samples=[],
        evidence={"event": [SimpleNamespace(**item) for item in _json_metadata_list(record_dict.get("event_evidence_json", "")) if isinstance(item, dict)]},
        conflicts=[],
        **{key: record_dict.get(key, "") for key in RELATIONSHIP_FIELDS},
        observations=[str(item) for item in _json_metadata_list(record_dict.get("observations_json", ""))]
            + ([str(record_dict["add_shows_observation"]).strip()] if record_dict.get("add_shows_observation") else []),
    )


def _ensure_add_shows_tag_log_scope(config, scope_path: str) -> None:
    if not getattr(config, "logs", None):
        setup_logging(config)
    logs = getattr(config, "logs", None)
    if not logs:
        return
    if getattr(logs, "current_log_token", ""):
        return
    try:
        token = allocate_log_tokens(config.TLOHome, 1)[0]
    except (OSError, ValueError, IndexError):
        token = "U"
    config.current_log_token = token
    logs.start_search_path(os.path.normpath(scope_path or config.TLOHome), 1, log_token=token)




def _log_add_shows_metadata(config, record_dict: Dict[str, str], folder_path: str, current_volume: str, action_detail: str) -> None:
    """Write a meta*.log entry for an Add Shows candidate or staged item."""
    _ensure_add_shows_tag_log_scope(config, folder_path or config.TLOHome)
    logs = getattr(config, "logs", None)
    if not logs:
        return
    record_for_log = dict(record_dict)
    record_for_log.setdefault("main_dir_path", folder_path)
    record_for_log.setdefault("volume_label", _split_storage_designation(current_volume)[0])
    record_for_log["add_shows_observation"] = action_detail
    switches_line = _format_switches_log_line(config, action="Add Shows")
    for line in _format_show_metadata_log_lines(_record_namespace_from_dict(record_for_log), [], switches_line=switches_line):
        logs.show_metadata("%s", line)
    logs.show_metadata("")

def _add_shows_tag_emit(config, text: str) -> None:
    line = str(text or "").rstrip("\r\n")
    if not line:
        return
    logs = getattr(config, "logs", None)
    if logs:
        logs.tag("%s", line)


def _add_shows_tag_mode(config) -> bool:
    """Reject unsupported copy selections, rather than silently accepting untagged shows."""
    selected_copy = bool(getattr(config, "main_window_tag_copy_selected", False))
    selected_delete = bool(getattr(config, "main_window_tag_copy_delete_selected", False))
    if selected_copy or selected_delete or bool(getattr(config, "tag_copy_during_inventory", False)) or bool(getattr(config, "tag_copy_and_delete_path", "")):
        raise InventoryUpdateError(
            "Add New Shows stages original folders and supports Tag in Place, not Tag Copy or "
            "Tag Copy/Delete Original. Select Tag in Place, or run the standalone Tag operation."
        )
    return bool(getattr(config, "tag_during_inventory", False))


def _add_shows_discovered_group(config, folder_path: str) -> dict:
    """Use Tag's inventory discovery for multiple music directories; fail closed on ambiguity.

    A single show folder can contain disc subfolders. A wrapper must not be
    treated as one recording if Tag discovers two or more distinct shows.
    """
    group = _build_single_folder_group(config, folder_path)
    if len(group.get("music_dirs", [])) <= 1:
        return group
    from tlo_tag_lib import _groups_from_inventory_discovery
    # Stage 1 writes and rereads complete-path logs. Isolate those scratch
    # streams from both Add Shows and the previous standalone Tag session.
    import copy
    import tempfile
    from logging_lib import LogManager
    discovery_config = copy.copy(config)
    with tempfile.TemporaryDirectory(prefix="tlo-add-shows-discovery-") as scratch:
        discovery_config.logs = LogManager(scratch)
        try:
            discovered = _groups_from_inventory_discovery(discovery_config, folder_path)
        finally:
            discovery_config.logs._close_scope_handlers()
    actual = {os.path.normcase(os.path.abspath(p)) for p in group.get("music_files", [])}
    grouped = [os.path.normcase(os.path.abspath(p)) for g in discovered for p in g.get("music_files", [])]
    if len(discovered) != 1 or len(grouped) != len(set(grouped)) or set(grouped) != actual:
        raise InventoryUpdateError(
            "Multiple or ambiguous performance groups beneath this incoming folder; "
            "separate the performances and rerun Add New Shows. No tags or inventory entry were accepted."
        )
    discovered[0]["main_dir_path"] = os.path.normpath(folder_path)
    discovered[0]["main_dir_name"] = os.path.basename(os.path.normpath(folder_path))
    return discovered[0]


def _add_shows_audio_phase(config, folder_path: str, record_dict: Dict[str, str], generated_setlist: str = "") -> dict:
    """Run the inventory corruption gate and verify tagging before acceptance.

    Returns a status with explicit counts; never exports setlists or inventory.
    """
    from tlo_corruption import handle_group_corruption
    from tlo_options import defensive_corruption_policy_values
    from tlo_tag_lib import TAGGABLE_AUDIO_EXTENSIONS, empty_tag_stats

    tag_enabled = _add_shows_tag_mode(config)
    deep_check = bool(getattr(config, "deep_audio_check", False))
    stats = dict(empty_tag_stats())
    status = {"accepted": True, "removed": False, "reason": "", "stats": stats, "excluded": 0}
    if not (tag_enabled or deep_check or bool(getattr(config, "convert_shn", False))):
        return status
    _ensure_add_shows_tag_log_scope(config, folder_path)
    group = _add_shows_discovered_group(config, folder_path)
    record = _record_namespace_from_dict(record_dict)
    record.main_dir_path = os.path.normpath(folder_path)
    if deep_check:
        _add_shows_tag_emit(config, "DEEP_AUDIO_CHECK: Full-stream processing of every audio file may be very slow.")
    if tag_enabled or deep_check:
        files_policy, folders_policy, threshold = defensive_corruption_policy_values(config)
        outcome = handle_group_corruption(
            config, group, record, corrupt_files=files_policy, corrupt_folders=folders_policy,
            folder_threshold=threshold, check_tag_write=tag_enabled, deep_audio_check=deep_check,
        )
        if outcome.show_removed:
            status.update(accepted=False, removed=True, reason="Corruption deletion policy removed the performance")
            return status
        if outcome.unverifiable or outcome.unexpected_error or outcome.whole_folder_trash_failed:
            status.update(accepted=False, reason="Corruption validation was inconclusive; kept for review")
            return status
    if not tag_enabled and not bool(getattr(config, "convert_shn", False)):
        return status
    # Re-enumerate after corruption deletion; no removed track may be tagged.
    group = _add_shows_discovered_group(config, folder_path) if os.path.isdir(folder_path) else group
    convert_shn = bool(getattr(config, "convert_shn", False))
    candidates = [p for p in group.get("music_files", []) if os.path.splitext(p)[1].lower() in TAGGABLE_AUDIO_EXTENSIONS
                  or (convert_shn and os.path.splitext(p)[1].lower() in {".shn", ".shnf"})]
    ignored = [p for p in group.get("music_files", []) if p not in candidates]
    status["excluded"] = len(ignored)
    for path in ignored:
        _add_shows_tag_emit(config, f"ADD_SHOWS_TAG_EXCLUDED: {path} | unsupported for direct tagging; Convert shn if applicable")
    # Preserve the established Add Shows tagging helper and logs.
    tagged_stats = _tag_add_shows_folder_in_place(config, folder_path, record_dict, generated_setlist,
                                                  discovered_group=group)
    status["stats"] = tagged_stats
    if bool(tagged_stats.get("show_removed", False)) or not os.path.isdir(folder_path):
        status.update(accepted=False, removed=True, reason="Confirmed tag-write corruption removed the show")
    elif tag_enabled and (not candidates or int(tagged_stats.get("tagged", 0)) != len(candidates)
                          or int(tagged_stats.get("errors", 0)) or int(tagged_stats.get("skipped", 0))):
        status.update(accepted=False, reason=(
            f"Tagging incomplete: eligible={len(candidates)} tagged_or_unchanged={tagged_stats.get('tagged', 0)} "
            f"skipped_groups={tagged_stats.get('skipped', 0)} file_errors={tagged_stats.get('errors', 0)}"
        ))
    elif not tag_enabled and int(tagged_stats.get("errors", 0)):
        status.update(accepted=False, reason="Convert shn failed; source retained for review")
    return status


def _tag_add_shows_folder_in_place(config, folder_path: str, record_dict: Dict[str, str], generated_setlist_path: str = "", *, discovered_group=None) -> Dict[str, int]:
    """Tag or SHN-convert an Add Shows source folder before staging.

    Add Shows still never performs Tag Copy.  When Tag In Place is checked, the
    folder is tagged in place.  When Tag In Place is not checked but Convert shn
    is checked, SHN/SHNF files are converted to FLAC without writing tags.  Both
    the regular Add Shows path and the duplicate-resolution path call this after
    compliant rename and generated setlist preparation, but before staging.
    """
    from tlo_tag_lib import convert_group_shn_files_only, empty_tag_stats, emit_tag_fallback_summary, emit_tag_problem_summary, tag_group_with_record

    tag_enabled = bool(getattr(config, "tag_during_inventory", False))
    convert_only = bool(getattr(config, "convert_shn", False)) and not tag_enabled
    if not tag_enabled and not convert_only:
        return empty_tag_stats()
    if not folder_path or not os.path.isdir(folder_path):
        stats = empty_tag_stats()
        stats["errors"] += 1
        _ensure_add_shows_tag_log_scope(config, folder_path or config.TLOHome)
        _add_shows_tag_emit(config, f"ERROR_ADD_SHOWS_TAG: {folder_path} | folder does not exist")
        return stats

    _ensure_add_shows_tag_log_scope(config, folder_path)
    if bool(getattr(config, "tag_copy_during_inventory", False)):
        _add_shows_tag_emit(config, "ADD_SHOWS_TAG_COPY_IGNORED: Add Shows supports Tag In Place only; Tag Copy was ignored")

    group = discovered_group if discovered_group is not None else _build_single_folder_group(config, folder_path)
    if generated_setlist_path and os.path.isfile(generated_setlist_path) and not group.get("setlist_file"):
        group["setlist_file"] = os.path.normpath(generated_setlist_path)
        group["setlist_files"] = [os.path.normpath(generated_setlist_path)]
        group["txt_files"] = [os.path.normpath(generated_setlist_path)]
    record = _record_namespace_from_dict(record_dict)
    record.main_dir_path = os.path.normpath(folder_path)
    record.main_dir_name = os.path.basename(os.path.normpath(folder_path))
    if convert_only:
        _add_shows_tag_emit(config, f"ADD_SHOWS_CONVERT_SHN_ONLY: {folder_path}")
        conversion_stats = convert_group_shn_files_only(
            config,
            group,
            emit=lambda text: _add_shows_tag_emit(config, text),
            context="Add Shows",
        )
        _add_shows_tag_emit(
            config,
            f"ADD_SHOWS_CONVERT_SHN_SUMMARY: folders={conversion_stats['groups']} converted_files={conversion_stats['converted']} file_errors={conversion_stats['errors']}",
        )
        return empty_tag_stats() | {"groups": conversion_stats["groups"], "errors": conversion_stats["errors"]}

    if not record.show_name:
        stats = empty_tag_stats()
        stats["groups"] = 1
        stats["skipped"] = 1
        _add_shows_tag_emit(config, f"TAG_SKIP: {folder_path} | show unidentified; leaving folder untagged")
        return stats

    _add_shows_tag_emit(config, f"ADD_SHOWS_TAG_IN_PLACE: {folder_path}")
    subtotal = tag_group_with_record(
        config,
        group,
        record,
        emit=lambda text: _add_shows_tag_emit(config, text),
        allow_unknown_metadata=True,
        fallback_to_filenames_on_track_problem=True,
        fallback_to_title_tags_on_track_problem=True,
        exclude_untaggable_audio=True,
    )
    emit_tag_fallback_summary(subtotal, lambda text: _add_shows_tag_emit(config, text))
    emit_tag_problem_summary(config, lambda text: _add_shows_tag_emit(config, text))
    _add_shows_tag_emit(
        config,
        f"ADD_SHOWS_TAG_SUMMARY: folders={subtotal['groups']} tagged_files={subtotal['tagged']} skipped_folders={subtotal['skipped']} file_errors={subtotal['errors']}",
    )
    return subtotal


def prepare_add_shows_relationships(config, folders, artist_matcher, *, check_duplicates=True):
    """Resolve one incoming batch before staging can alter files or its catalog.

    A pre-existing inventory match still enters the user's explicit upgrade
    review. Inaccessible old recordings cannot prove a duplicate. Within the
    incoming batch, verified distinct parts/alternates are accepted without
    routing the second part to dups merely because the first was staged.
    """
    from tlo_models import ShowMetadata
    event_vocabulary_for_config(config)
    results, records, prepared, paths = {}, [], [], []
    for folder in folders:
        try:
            # A dated master from Full Inventory is already a collection of
            # independent children. Never silently treat the whole master as
            # one recording in the Add Shows single-folder workflow.
            from tlo_relationships import split_classification_markers
            with os.scandir(folder) as children:
                independent = [child.name for child in children
                               if child.is_dir(follow_symlinks=False) and
                               split_classification_markers(child.name, include_parts=True)[1] and
                               re.search(r"(?<!\d)(?:19|20)\d{2}-\d{2}-\d{2}(?!\d)", child.name)]
            if len(independent) > 1:
                results[folder] = ({}, [], True, "")
                continue
            if getattr(config, "dry_run", False):
                # Dry Run must not call prepare_updater_config or create
                # operational logs. Use the same extractor with a local scope.
                import copy
                local = copy.copy(config)
                local.current_search_path = folder
                group = _build_single_folder_group(local, folder)
                record, _dates, _issues = _extract_metadata_for_group(local, group, artist_matcher)
            else:
                record = identify_folder(config, folder, artist_matcher=artist_matcher)
            record_dict = _record_dict_for_new_folder(config, folder, record, artist_matcher)
            candidates = find_potential_duplicate_rows_for_folder(config, folder, record, artist_matcher) if check_duplicates else []
            # Use the exact projected Add Shows metadata (including compliant
            # fallback), not an alternative identity from another code path.
            projected = ShowMetadata(1, os.path.basename(folder), folder,
                         str(record_dict.get("setlist_file") or ""), 0,
                         artist=str(record_dict.get("artist") or ""),
                         date=str(record_dict.get("date") or ""),
                         venue=str(record_dict.get("venue") or ""),
                         location=str(record_dict.get("location") or ""),
                         parentheticals=str(record_dict.get("parentheticals") or ""),
                         show_name=str(record_dict.get("show_name") or ""),
                         show_in_conflict=str(record_dict.get("show_in_conflict") or "").lower() == "yes")
            results[folder] = (record_dict, candidates, False, "")
            records.append(projected)
            prepared.append((projected, [], []))
            paths.append(folder)
        except Exception as exc:
            results[folder] = ({}, [], False, str(exc) or exc.__class__.__name__)
    classify_recordings(records, title_reader=read_record_titles)
    blocked = relationship_conflicts(prepared)
    for index, (folder, projected) in enumerate(zip(paths, records)):
        record_dict, candidates, _blocked, error = results[folder]
        if projected.relationship_family:
            for key in ("show_name", "parentheticals", *RELATIONSHIP_FIELDS):
                record_dict[key] = getattr(projected, key)
        # A proven copy goes through the existing explicit review route, even
        # when only the other incoming recording is present.
        # An uncertain same-name batch is held rather than guessed.
        results[folder] = (record_dict, candidates, index in blocked and not candidates, error)
    return results


def process_new_shows(config, current_volume: str, check_duplicates: bool = True, search_path: str = "", *, progress_callback: Optional[Callable[[dict], None]] = None) -> Dict[str, object]:
    prepare_updater_config(config)
    refresh_event_vocabulary(config)
    dirs = ensure_updater_directories(config.TLOHome)
    source_root = os.path.normpath(str(search_path or dirs["ready"]).strip())
    if not os.path.isdir(source_root):
        raise InventoryUpdateError(f"Add Shows Search Path does not exist or is not a directory: {source_root}")
    artist_matcher = load_artist_matcher(config)
    duplicate_count = 0
    staged_count = 0
    processed_count = 0
    error_count = 0
    held_count = 0
    removed_count = 0
    excluded_count = 0
    tag_totals = {"tagged": 0, "unchanged": 0, "skipped": 0, "errors": 0}
    issue_records: List[Dict[str, str]] = []
    # Fail before processing any candidates if a selected copy mode cannot run.
    _add_shows_tag_mode(config)
    folders = _iter_top_level_dirs(source_root)
    def report_progress(stage: str, folder_name: str = "") -> None:
        if progress_callback is not None:
            progress_callback({
                "stage": stage,
                "folder": folder_name,
                "total": len(folders),
                "processed": processed_count,
                "finished": processed_count - int(stage == "processing"),
                "staged": staged_count,
                "duplicates": duplicate_count,
                "held": held_count,
                "removed_corrupt": removed_count,
                "errors": error_count,
            })

    report_progress("start")
    relationship_batch = prepare_add_shows_relationships(config, folders, artist_matcher, check_duplicates=check_duplicates)
    for folder in folders:
        source_leaf = os.path.basename(folder)
        processed_count += 1
        report_progress("processing", source_leaf)
        outcome = "error"
        try:
            record_dict, matches, blocked, error = relationship_batch[folder]
            if error:
                raise InventoryUpdateError(error)
            if blocked:
                held_count += 1
                outcome = "held"
                issue_records.append({"path": folder, "message": "Relationship unresolved or Show collision; folder retained", "level": "warning"})
                continue
            if matches or (check_duplicates and record_dict.get("relationship_kind") == "copy"):
                # A potential duplicate is never a newly accepted performance,
                # even if its existing match is on a disconnected partition.
                # Move before renaming, tagging, setlist creation or bootlist writes.
                # Leave both identity and contents intact for later review.
                move_folder_to(folder, dirs["dups"])
                duplicate_count += 1
                outcome = "duplicate"
                _log_add_shows_metadata(
                    config, record_dict, folder, current_volume,
                    "Add Shows potential duplicate moved to dups for review; not inventoried or tagged",
                )
                continue
            # Validate first, before any compliant rename, inventory write or
            # exported setlist. Keep incomplete shows in the input for review.
            if getattr(config, "rename_compliantly", False):
                target, reason = resolved_show_target(record_dict, source_leaf)
                if not target:
                    raise InventoryUpdateError(f"Rename Compliantly refused: {reason}")
                commit_resolved_show_name(record_dict, target)
            generated_setlist = ""
            status = _add_shows_audio_phase(config, folder, record_dict, generated_setlist)
            for key in tag_totals:
                tag_totals[key] += int(status["stats"].get(key, 0) or 0)
            excluded_count += int(status["excluded"])
            if status["removed"]:
                removed_count += 1
                outcome = "removed_corrupt"
                _add_shows_tag_emit(config, f"ADD_SHOWS_REMOVED: {folder} | {status['reason']}")
                continue
            if not status["accepted"]:
                held_count += 1
                outcome = "held"
                _add_shows_tag_emit(config, f"ADD_SHOWS_HELD: {folder} | {status['reason']}")
                issue_records.append({"path": folder, "message": status["reason"], "level": "warning"})
                continue
            folder = _rename_add_shows_folder_compliantly(config, folder, record_dict)
            incoming_parent = os.path.dirname(folder)
            catalog_paths = [bootlist_path(config.TLOHome),
                             os.path.join(config.TLOHome, "setlist-index.json"),
                             os.path.join(config.TLOHome, "recording-relationships.json")]
            original_catalog = {path: Path(path).read_bytes() if os.path.isfile(path) else None
                                for path in catalog_paths}
            staged_folder = (move_folder_to(folder, dirs["staged"], compliant_name=True)
                     if getattr(config, "rename_compliantly", False) else move_folder_to(folder, dirs["staged"]))
            _rewrite_record_dict_paths(record_dict, folder, staged_folder)
            if getattr(config, "rename_compliantly", False):
                commit_resolved_show_name(record_dict, os.path.basename(staged_folder))
            generated_setlist = ""
            try:
                # Use the ACTUAL destination name if staged already contained
                # a same-named show. Never publish an entry for the source leaf.
                folder_leaf = os.path.basename(os.path.normpath(staged_folder))
                generated_setlist = create_or_replace_generated_setlist(config.TLOHome, record_dict)
                _add_bootlist_row_for_record(config.TLOHome, record_dict, current_volume, folder_leaf, generated_setlist)
            except Exception:
                # Undo newly-created output and return the accepted audio to its
                # source, keeping the previous inventory bytes untouched.
                if generated_setlist and os.path.isfile(generated_setlist):
                    os.remove(generated_setlist)
                for catalog_path, original_bytes in original_catalog.items():
                    if original_bytes is None:
                        if os.path.isfile(catalog_path):
                            os.remove(catalog_path)
                    else:
                        fd, temp_bootlist = tempfile.mkstemp(prefix=".addshows-restore-", dir=config.TLOHome)
                        try:
                            with os.fdopen(fd, "wb") as outfile:
                                outfile.write(original_bytes)
                            os.replace(temp_bootlist, catalog_path)
                        finally:
                            if os.path.exists(temp_bootlist):
                                os.remove(temp_bootlist)
                move_folder_to(staged_folder, incoming_parent)
                raise
            staged_count += 1
            outcome = "staged"
            _log_add_shows_metadata(config, record_dict, staged_folder, current_volume,
                                    "Add Shows staged new show; audio phase verified")
        except Exception as exc:
            error_count += 1
            issue_records.append({
                "path": os.path.normpath(folder),
                "message": str(exc).strip() or exc.__class__.__name__,
            })
        finally:
            report_progress(outcome, source_leaf)
    report_progress("complete")
    return {
        "processed": processed_count,
        "staged": staged_count,
        "held": held_count,
        "removed_corrupt": removed_count,
        "tagged": tag_totals["tagged"],
        "unchanged": tag_totals["unchanged"],
        "tag_skipped": tag_totals["skipped"],
        "tag_errors": tag_totals["errors"],
        "tag_excluded": excluded_count,
        "duplicates": duplicate_count,
        "potential_duplicates_unavailable": 0,  # Legacy result field; no pdup markers are generated.
        "errors": error_count,
        "issues": issue_records,
    }


def duplicate_work_items(config) -> List[Dict[str, object]]:
    prepare_updater_config(config)
    refresh_event_vocabulary(config)
    dirs = ensure_updater_directories(config.TLOHome)
    artist_matcher = load_artist_matcher(config)
    items: List[Dict[str, object]] = []
    for folder in _iter_top_level_dirs(dirs["dups"]):
        record = identify_folder(config, folder, artist_matcher=artist_matcher)
        record_dict = _record_dict_for_new_folder(config, folder, record, artist_matcher)
        matches = find_potential_duplicate_rows_for_folder(config, folder, record, artist_matcher)
        if matches:
            items.append({
                "folder": folder,
                "record": record_dict,
                "show_name": record_dict.get("show_name", "") or os.path.basename(folder),
                "matches": matches,
            })
    return items


def review_paths_for_duplicate(config, item: Dict[str, object], selected_rows: Sequence[Dict[str, str]]) -> List[str]:
    record = dict(item.get("record") or {})
    paths: List[str] = []
    source = record.get("setlist_file", "")
    if source and os.path.isfile(source):
        paths.append(source)
    else:
        try:
            paths.append(create_or_replace_generated_setlist(config.TLOHome, record))
        except (OSError, InventoryUpdateError, ValueError):
            if source:
                paths.append(source)
    for row in selected_rows:
        paths.extend(infer_setlist_paths_for_show(config.TLOHome, row.get("Show", "")))
    return paths


def process_duplicate_folder(config, item: Dict[str, object], selected_rows: Sequence[Dict[str, str]], current_volume: str) -> Dict[str, int]:
    """Accept a reviewed replacement only after its audio phase is verified.

    An untagged candidate must never schedule deletion of an existing show.
    The script, bootlist, setlist and staged move are committed together after
    the shared Add Shows tag/deep-audio gate has accepted the replacement.
    """
    dirs = ensure_updater_directories(config.TLOHome)
    script_path = updater_delete_script_path(config.TLOHome)
    folder = str(item.get("folder") or "")
    record = dict(item.get("record") or {})
    _add_shows_tag_mode(config)
    if getattr(config, "rename_compliantly", False):
        target, reason = resolved_show_target(record, os.path.basename(folder))
        if not target:
            raise InventoryUpdateError(f"Rename Compliantly refused: {reason}")
        commit_resolved_show_name(record, target)
    status = _add_shows_audio_phase(config, folder, record, "")
    if not status["accepted"]:
        _add_shows_tag_emit(config, f"ADD_SHOWS_DUPLICATE_HELD: {folder} | {status['reason']}")
        raise InventoryUpdateError(
            f"Duplicate replacement was not accepted: {status['reason']}. "
            "No inventory, setlist or old-show deletion changes were committed."
        )

    folder = _rename_add_shows_folder_compliantly(config, folder, record)
    original_parent = os.path.dirname(os.path.normpath(folder))
    bootlist_file = bootlist_path(config.TLOHome)
    prior_bootlist = Path(bootlist_file).read_bytes() if os.path.isfile(bootlist_file) else None
    prior_script = Path(script_path).read_bytes() if os.path.isfile(script_path) else None
    sidecar_paths = [os.path.join(config.TLOHome, name) for name in
                     ("setlist-index.json", "recording-relationships.json")]
    prior_sidecars = [(path, Path(path).read_bytes() if os.path.isfile(path) else None) for path in sidecar_paths]
    staged_folder = (move_folder_to(folder, dirs["staged"], compliant_name=True)
                     if getattr(config, "rename_compliantly", False) else move_folder_to(folder, dirs["staged"]))
    _rewrite_record_dict_paths(record, folder, staged_folder)
    if getattr(config, "rename_compliantly", False):
        commit_resolved_show_name(record, os.path.basename(staged_folder))
    generated_setlist = ""
    deleted_old = 0
    scripted_rows: List[Dict[str, str]] = []
    skipped_delete_commands = 0
    try:
        generated_setlist = create_or_replace_generated_setlist(config.TLOHome, record)
        for row in selected_rows:
            volume_label, path_to_delete = _delete_target_from_bootlist_volume_path(
                row.get("VolumePath", ""), tlo_home=config.TLOHome
            )
            if path_to_delete and _append_delete_command(script_path, path_to_delete, volume_label):
                deleted_old += 1
                scripted_rows.append(row)
            else:
                skipped_delete_commands += 1
        if scripted_rows:
            _remove_bootlist_rows(config.TLOHome, scripted_rows)
        # Derive the name from the actual staged location, including collisions.
        _add_bootlist_row_for_record(
            config.TLOHome, record, current_volume, os.path.basename(os.path.normpath(staged_folder)), generated_setlist
        )
    except Exception:
        if generated_setlist and os.path.isfile(generated_setlist):
            os.remove(generated_setlist)
        for path_name, original in [(bootlist_file, prior_bootlist), (script_path, prior_script), *prior_sidecars]:
            if original is None:
                if os.path.isfile(path_name):
                    os.remove(path_name)
            else:
                fd, recovery_file = tempfile.mkstemp(prefix=".addshows-restore-", dir=os.path.dirname(path_name))
                try:
                    with os.fdopen(fd, "wb") as outfile:
                        outfile.write(original)
                    os.replace(recovery_file, path_name)
                finally:
                    if os.path.exists(recovery_file):
                        os.remove(recovery_file)
        move_folder_to(staged_folder, original_parent)
        raise
    _log_add_shows_metadata(config, record, staged_folder, current_volume,
                            "Add Shows duplicate resolved and staged after tag/deep verification")
    return {"delete_commands": deleted_old, "delete_commands_skipped": skipped_delete_commands, "staged": 1}


def delete_new_keep_old(item: Dict[str, object]) -> None:
    folder = str(item.get("folder") or "")
    if folder and os.path.isdir(folder):
        try:
            move_to_trash(folder)
        except (OSError, subprocess.SubprocessError) as exc:
            raise InventoryUpdateError(
                f"Unable to move the new duplicate folder to Trash/Recycle Bin; it remains in place: {folder} ({exc})"
            ) from exc
