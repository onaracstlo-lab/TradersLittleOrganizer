"""Manual folder-name corrections with coordinated bootlist/setlist updates."""

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
from tlo_event_detector import event_component
__version__ = _TLO_CANONICAL_VERSION

import copy
import ntpath
import os
import posixpath
import tempfile
import re
import stat
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

from tlo_folder_rename import rename_folder_exact_case, same_existing_entry
from tlo_diagnostics import debug_suppressed_exception
from tlo_inventory_update import (
    _build_single_folder_group,
    _record_namespace_from_dict,
    create_or_replace_generated_setlist,
    identify_folder_dict,
    infer_setlist_paths_for_show,
    parse_volume_path_value,
    read_bootlist,
    write_bootlist,
)
from tlo_postprocess import _normalized_setlist_base
from tlo_path_inputs import normalize_platform_input_path, strip_optional_quotes
from tlo_bootlist_volume_policy import (
    format_volume_path,
    normalize_path_for_compare,
    os_volume_label_for_path,
    volume_key,
)
from tlo_phase23_v2 import _find_date_matches, _parse_compliant_name
from tlo_manual_undo import (
    begin_manual_undo, finish_manual_undo, rollback_manual_tags, rollback_manual_catalog,
)


class ManualUpdateError(RuntimeError):
    pass


class ManualUpdateRollbackError(ManualUpdateError):
    """A move could not be fully rolled back; stop the batch."""


@dataclass(frozen=True)
class ManualUpdateItem:
    original_path: str
    new_name: str
    line_number: int = 0
    destination_path: str = ""


def _is_comment_line(text: str) -> bool:
    cleaned = str(text or "").lstrip("\ufeff").strip()
    lowered = cleaned.lower()
    return (not cleaned) or cleaned.startswith("#") or lowered == "rem" or lowered.startswith("rem ")


def _validate_new_leaf(value: str) -> str:
    raw_leaf = str(value or "")
    if raw_leaf.rstrip(" ") != raw_leaf:
        raise ManualUpdateError("New Name cannot end in spaces on Windows")
    leaf = strip_optional_quotes(raw_leaf.strip())
    if not leaf:
        raise ManualUpdateError("New Name is required.")
    if leaf in {".", ".."} or "/" in leaf or "\\" in leaf:
        raise ManualUpdateError(f"New Name must contain only a folder name, not a path: {value}")
    # Collections routinely move between Windows, Linux and NAS shares. Reject
    # cross-platform unsafe names on every host, not only native Windows.
    if (any(ch in leaf for ch in '<>:"|?*') or
            any(ord(ch) < 32 for ch in leaf) or leaf.endswith((".", " ")) or
            leaf.split(".", 1)[0].casefold() in
            {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
             *(f"lpt{i}" for i in range(1, 10))}):
        raise ManualUpdateError(f"New Name is not portable to Windows: {leaf}")
    return leaf


def _absolute_folder_path(value: str, label: str) -> str:
    raw = strip_optional_quotes(value)
    if not raw or "\x00" in raw or raw != raw.strip() or ".." in re.split(r"[\\/]+", raw):
        raise ManualUpdateError(f"{label} must be a fully qualified folder path without parent traversal: {value}")
    path = normalize_platform_input_path(raw)
    if not os.path.isabs(path) or (os.name == "nt" and not ntpath.splitdrive(path)[0]):
        raise ManualUpdateError(f"{label} must be a fully qualified folder path: {value}")
    if not os.path.basename(path):
        raise ManualUpdateError(f"{label} must name a folder, not a drive or share root: {value}")
    return path


def _explicit_destination_leaf(path: str) -> str:
    leaf = os.path.basename(path)
    checked = _validate_new_leaf(leaf)
    if leaf != checked:
        raise ManualUpdateError("New Path leaf must not require trimming or quote removal.")
    return checked


def _path_key(path: str) -> str:
    # Match portable case-insensitive collections conservatively, even on POSIX.
    return os.path.realpath(path).replace("\\", "/").rstrip("/").casefold()


def _validate_path_plan(items: Sequence[ManualUpdateItem]) -> None:
    """Reject dependent, overlapping or duplicate moves before the first rename."""
    explicit = [item for item in items if item.destination_path]
    if not explicit:
        return
    if len(explicit) != len(items):
        raise ManualUpdateError("Use either full-path ::: rows or legacy ----> rows in a control file, not both.")
    endpoints = []
    for item in explicit:
        if item.original_path == item.destination_path:
            raise ManualUpdateError(f"Line {item.line_number}: Original and destination are identical.")
        left, right = _path_key(item.original_path), _path_key(item.destination_path)
        if left == right:
            if (os.path.dirname(item.original_path) != os.path.dirname(item.destination_path)
                    or os.path.basename(item.original_path).casefold() != item.new_name.casefold()):
                raise ManualUpdateError(f"Line {item.line_number}: Original and destination are aliases.")
            endpoints.append((left, item.line_number))
        else:
            endpoints.extend(((left, item.line_number), (right, item.line_number)))
    endpoints.sort()
    # Check every ancestor to catch overlaps even when lexically interleaved.
    keys = {}
    for key, line in endpoints:
        if key in keys:
            raise ManualUpdateError(f"Lines {keys[key]} and {line}: duplicate or dependent folder paths.")
        keys[key] = line
    for key, line in endpoints:
        parent = key.rsplit("/", 1)[0]
        while parent:
            if parent in keys:
                raise ManualUpdateError(f"Lines {keys[parent]} and {line}: nested/overlapping folder paths.")
            parent = parent.rsplit("/", 1)[0] if "/" in parent else ""


def parse_manual_updates_file(path_name: str) -> List[ManualUpdateItem]:
    path = normalize_platform_input_path(strip_optional_quotes(path_name))
    if not os.path.isfile(path):
        raise ManualUpdateError(f"Manual Updates control file not found: {path}")
    items: List[ManualUpdateItem] = []
    with open(path, "r", encoding="utf-8-sig", errors="strict") as infile:
        for line_number, raw in enumerate(infile, start=1):
            line = raw.rstrip("\r\n")
            if _is_comment_line(line):
                continue
            if ":::" in line:
                if line.count(":::") != 1 or "---->" in line:
                    raise ManualUpdateError(f"Line {line_number} must be exactly: Original Path ::: New Path")
                left, right = line.split(":::", 1)
                try:
                    original = _absolute_folder_path(left.strip(), "Original")
                    destination = _absolute_folder_path(right.strip(), "New Path")
                    new_leaf = _explicit_destination_leaf(destination)
                except (ValueError, ManualUpdateError) as exc:
                    raise ManualUpdateError(f"Line {line_number}: {exc}") from exc
                items.append(ManualUpdateItem(original, new_leaf, line_number, destination))
                continue
            if line.count("---->") != 1:
                raise ManualUpdateError(
                    f"Line {line_number} must be exactly: Original Path ::: New Path (or legacy Path ----> Folder Name)"
                )
            left, right = line.split("---->", 1)
            original = normalize_platform_input_path(strip_optional_quotes(left.strip()))
            new_leaf = _validate_new_leaf(right.strip())
            if not original:
                raise ManualUpdateError(f"Line {line_number} is missing the Original path.")
            if not os.path.isabs(original):
                raise ManualUpdateError(f"Line {line_number} Original path must be fully qualified: {left.strip()}")
            items.append(ManualUpdateItem(os.path.normpath(original), new_leaf, line_number))
    if not items:
        raise ManualUpdateError(f"Manual Updates control file contains no usable updates: {path}")
    _validate_path_plan(items)
    return items


def _portable_path(path_text: str) -> str:
    return str(path_text or "").strip().replace("\\", "/").rstrip("/").casefold()


def _portable_leaf(path_text: str) -> str:
    value = str(path_text or "").strip().rstrip("\\/")
    if not value:
        return ""
    if "\\" in value or (len(value) >= 2 and value[1] == ":"):
        return ntpath.basename(value).casefold()
    return os.path.basename(value).casefold()


def unidentified_shows_path(tlo_home: str) -> str:
    return os.path.join(tlo_home, "unidentifiedShows.txt")


def _read_unidentified_show_paths(tlo_home: str) -> List[str]:
    path_name = unidentified_shows_path(tlo_home)
    if not os.path.isfile(path_name):
        return []
    out: List[str] = []
    with open(path_name, "r", encoding="utf-8", errors="ignore") as infile:
        for raw in infile:
            clean = raw.strip()
            if clean:
                out.append(clean)
    return out


def find_unidentified_show_path(tlo_home: str, original_path: str) -> str:
    """Return the matching persistent unidentified-show path, if any.

    Prefer an exact portable-path match.  Otherwise match the Original leaf
    folder name only when it identifies exactly one persistent unresolved path.
    """
    original = os.path.normpath(normalize_platform_input_path(strip_optional_quotes(original_path)))
    target = _portable_path(original)
    target_leaf = _portable_leaf(original)
    entries = _read_unidentified_show_paths(tlo_home)
    exact = [item for item in entries if _portable_path(item) == target]
    if exact:
        return exact[0]
    leaf_matches = [item for item in entries if target_leaf and _portable_leaf(item) == target_leaf]
    if len(leaf_matches) == 1:
        return leaf_matches[0]
    if len(leaf_matches) > 1:
        raise ManualUpdateError(
            f"More than one unidentified show has the folder name {os.path.basename(original)}; "
            "the Original could not be matched uniquely."
        )
    return ""


def manual_update_source_kind(tlo_home: str, original_path: str) -> str:
    """Return inventory, unidentified, or missing for one Manual Updates Original."""
    try:
        _matching_bootlist_rows(tlo_home, original_path)
        return "inventory"
    except ManualUpdateError as exc:
        if not str(exc).startswith("Original folder is not present in bootlist.csv:"):
            raise
    return "unidentified" if find_unidentified_show_path(tlo_home, original_path) else "missing"


def resolve_unidentified_destination(path_text: str, new_name: str) -> Tuple[str, str]:
    """Return (destination parent, final folder) without moving anything.

    The prompt accepts either the destination parent or the already-renamed
    destination folder itself.  When the supplied path already ends in New
    Name, strip that leaf to obtain the parent; otherwise use the supplied path
    as the parent.
    """
    new_leaf = _validate_new_leaf(new_name)
    supplied = os.path.normpath(normalize_platform_input_path(strip_optional_quotes(path_text)))
    if not supplied or not os.path.isabs(supplied):
        raise ManualUpdateError(f"Path must be a fully qualified folder path: {path_text}")
    supplied_leaf = os.path.basename(supplied.rstrip("\\/"))
    if supplied_leaf.casefold() == new_leaf.casefold():
        parent = os.path.dirname(supplied)
    else:
        parent = supplied
    final_path = os.path.normpath(os.path.join(parent, new_leaf))
    if not os.path.isdir(final_path):
        raise ManualUpdateError(
            f"The manually moved/renamed folder was not found at the expected destination: {final_path}"
        )
    return parent, final_path


def _atomic_write_bytes(path_name: str, payload: bytes) -> None:
    os.makedirs(os.path.dirname(path_name) or ".", exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{os.path.basename(path_name)}-", suffix=".tmp", dir=os.path.dirname(path_name) or ".")
    try:
        with os.fdopen(fd, "wb") as outfile:
            outfile.write(payload)
            outfile.flush()
            os.fsync(outfile.fileno())
        os.replace(temp_name, path_name)
    except Exception:
        try:
            os.remove(temp_name)
        except OSError:
            pass
        raise


def _remove_unidentified_show_path(tlo_home: str, matched_path: str) -> None:
    path_name = unidentified_shows_path(tlo_home)
    if not os.path.isfile(path_name):
        return
    target = _portable_path(matched_path)
    kept: List[str] = []
    with open(path_name, "r", encoding="utf-8", errors="ignore") as infile:
        for raw in infile:
            clean = raw.strip()
            if clean and _portable_path(clean) != target:
                kept.append(clean)
    payload = "".join(item + "\n" for item in kept).encode("utf-8")
    _atomic_write_bytes(path_name, payload)


def _matching_bootlist_rows(tlo_home: str, original_path: str) -> List[Dict[str, str]]:
    """Match a physical Original to canonical bootlist rows without crossing volumes."""
    rows = read_bootlist(tlo_home)
    from tlo_storage_identities import storage_name_and_path, registered_entry, has_storage_identities
    if has_storage_identities(tlo_home):
        name, canonical = storage_name_and_path(tlo_home, original_path)
    else:
        name, canonical = os_volume_label_for_path(original_path), original_path
    target_path = normalize_path_for_compare(canonical)
    target_leaf = _portable_leaf(original_path)
    target_volume = volume_key(name)
    registered = registered_entry(tlo_home, name)
    if not registered:
        # Never allow a legacy blank or label-only lookup to select a managed
        # inventory row belonging to a different registered root.
        rows = [row for row in rows if not registered_entry(
            tlo_home, parse_volume_path_value(row.get("VolumePath", ""))[0])]

    path_matches: List[Tuple[Dict[str, str], str]] = []
    for row in rows:
        row_volume, physical = parse_volume_path_value(row.get("VolumePath", ""))
        if normalize_path_for_compare(physical) == target_path:
            path_matches.append((row, volume_key(row_volume)))

    if path_matches:
        if target_volume:
            same_volume = [row for row, row_volume in path_matches if row_volume == target_volume]
            if same_volume:
                return same_volume
            raise ManualUpdateError(
                f"Original path exists in bootlist.csv only on a different volume: {original_path}"
            )
        if len(path_matches) == 1:
            return [path_matches[0][0]]
        raise ManualUpdateError(
            f"More than one inventory row has the path {original_path}; the volume could not be resolved uniquely."
        )

    # Leaf-only matching is a legacy fallback and is safe only when both sides
    # have a known, matching visible volume label.  Never use it to jump from a
    # supplied physical path to a same-named folder on another volume.
    leaf_matches: List[Dict[str, str]] = []
    if target_volume and target_leaf and not registered:
        for row in rows:
            row_volume, physical = parse_volume_path_value(row.get("VolumePath", ""))
            if volume_key(row_volume) == target_volume and _portable_leaf(physical) == target_leaf:
                leaf_matches.append(row)
    if len(leaf_matches) == 1:
        return leaf_matches
    if len(leaf_matches) > 1:
        raise ManualUpdateError(
            f"More than one inventory row on the same volume has the folder name {os.path.basename(original_path)}; "
            "the Original path could not be matched uniquely."
        )
    raise ManualUpdateError(f"Original folder is not present in bootlist.csv: {original_path}")


def _replace_volume_path_leaf(volume_path: str, old_leaf: str, new_leaf: str) -> str:
    volume, physical = parse_volume_path_value(volume_path)
    physical = str(physical or "").strip()
    # VolumePath is a catalog namespace, not a native filesystem path.
    # Use POSIX separators for rootless stored paths on every OS (including
    # already-mixed rows). Preserve explicitly rooted legacy backup paths:
    # their drive/share identifies the actual cleanup target.
    if ntpath.splitdrive(physical)[0]:
        parent = ntpath.dirname(physical)
        new_physical = ntpath.join(parent, new_leaf) if parent else new_leaf
        new_physical = (new_physical.replace("/", "\\") if "\\" in physical
                        else new_physical.replace("\\", "/"))
    else:
        stored = physical.replace("\\", "/")
        parent = posixpath.dirname(stored.rstrip("/") or stored)
        new_physical = posixpath.join(parent, new_leaf) if parent else new_leaf
    had_volume_prefix = str(volume_path or "").lstrip().startswith("[")
    return f"[{volume}] {new_physical}" if (volume or had_volume_prefix) else new_physical


def _snapshot_setlists(paths: Sequence[str]) -> List[Tuple[str, bytes]]:
    snapshots: List[Tuple[str, bytes]] = []
    seen = set()
    for path in paths:
        norm = os.path.normpath(path)
        key = os.path.normcase(norm)
        if key in seen or not os.path.isfile(norm):
            continue
        seen.add(key)
        with open(norm, "rb") as infile:
            snapshots.append((norm, infile.read()))
    return snapshots


def _restore_setlists(snapshots: Sequence[Tuple[str, bytes]]) -> None:
    for path, payload in snapshots:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as outfile:
            outfile.write(payload)


def _delete_paths(paths: Sequence[str]) -> None:
    for path in paths:
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass


def _manual_update_tag_warnings(stats: Dict[str, object], messages: Sequence[str]) -> List[str]:
    skipped = int(stats.get("skipped", 0) or 0)
    errors = int(stats.get("errors", 0) or 0)
    if not skipped and not errors:
        return []
    warnings = [f"tag update: skipped_folders={skipped}, file_errors={errors}"]
    for raw in messages:
        line = str(raw or "").strip()
        if not line:
            continue
        upper = line.upper()
        if "ERROR" in upper or "SKIP" in upper or "CANCEL" in upper:
            warnings.append(line)
        if len(warnings) >= 6:
            break
    return warnings


def _apply_manual_name_tag_identity(record_dict: Dict[str, str], new_name: str, *, compliant=False) -> Dict[str, str]:
    """Make a parseable user-entered New Name authoritative for Artist/Album tags."""
    record = dict(record_dict or {})
    text = str(new_name or "").strip()
    if compliant:
        parsed = _parse_compliant_name(text)
        if not parsed:
            raise ManualUpdateError("Expected Artist YYYY-MM-DD Venue Location or Artist - Album for Compliant tagging.")
        record.update(artist=parsed["artist"], date=parsed["date_norm"], album_name=parsed["album_name"])
        return record
    date_matches = [
        item for item in _find_date_matches(text)
        if item.get("normalized") and len(item.get("normalized", "")) == 10
    ]
    if date_matches:
        chosen = sorted(date_matches, key=lambda item: (int(item.get("start", 0)), -len(item.get("raw", ""))))[0]
        start = int(chosen.get("start", 0))
        artist = text[:start].strip(" -_,")
        album_piece = text[start:].strip()
        if artist:
            record["artist"] = artist
        if album_piece:
            record["album_name"] = album_piece
        record["date"] = chosen.get("normalized", record.get("date", ""))
        return record
    if " - " in text:
        artist, album_piece = text.split(" - ", 1)
        artist = artist.strip()
        album_piece = album_piece.strip()
        if artist and album_piece:
            record["artist"] = artist
            record["album_name"] = album_piece
            for field in ("date", "venue", "location", "city", "region", "country"):
                record[field] = ""
    return record


def _update_manual_folder_tags(config, folder_path: str, record_dict: Dict[str, str]) -> Tuple[Dict[str, object], List[str]]:
    """Update one manually corrected folder's audio tags before inventory commit.

    This intentionally uses the inventory-time tagging behavior without invoking
    the standalone tagger corruption pass.  Manual Updates is a metadata/path
    correction workflow; checking Update Tags must not unexpectedly delete or
    move corrupt files or folders.
    """
    from tlo_tag_lib import tag_group_with_record

    tag_config = copy.copy(config)
    # Manual Updates' Update Tags option must never perform SHN conversion or
    # delete SHN/SHNF originals.  Conversion remains an explicit Tag/Inventory
    # workflow.
    setattr(tag_config, "convert_shn", False)
    setattr(tag_config, "manual_tweaks_tagging", True)
    setattr(tag_config, "deep_audio_check", False)
    setattr(tag_config, "standalone_tagger_corruption_enabled", False)
    group = _build_single_folder_group(tag_config, folder_path)
    record = _record_namespace_from_dict(record_dict)
    record.main_dir_path = os.path.normpath(folder_path)
    record.main_dir_name = os.path.basename(record.main_dir_path)
    messages: List[str] = []
    stats = tag_group_with_record(
        tag_config,
        group,
        record,
        emit=messages.append,
        allow_unknown_metadata=True,
        fallback_to_filenames_on_track_problem=True,
        fallback_to_title_tags_on_track_problem=True,
    )
    return stats, _manual_update_tag_warnings(stats, messages)


def _check_compliant_destination(config, name):
    if getattr(config, "compliant", False) and not _parse_compliant_name(name):
        raise ManualUpdateError("Expected Artist YYYY-MM-DD Venue Location or Artist - Album in Compliant mode.")


def apply_folder_manual_update(
    config, original_path: str, new_name: str, *, update_tags: bool = False
) -> Dict[str, object]:
    """Rename one folder in place and replace its bootlist/setlist inventory identity."""
    original = os.path.normpath(normalize_platform_input_path(strip_optional_quotes(original_path)))
    if not os.path.isabs(original):
        raise ManualUpdateError(f"Original must be a fully qualified folder path: {original_path}")
    new_leaf = _validate_new_leaf(new_name)
    _check_compliant_destination(config, new_leaf)
    parent = os.path.dirname(original)
    target = os.path.normpath(os.path.join(parent, new_leaf))
    old_leaf = os.path.basename(original)
    _validate_manual_home_paths(config.TLOHome, original, target)

    rows_to_replace = _matching_bootlist_rows(config.TLOHome, original)
    old_rows_all = read_bootlist(config.TLOHome)
    replace_keys = {(row.get("Show", ""), row.get("VolumePath", "")) for row in rows_to_replace}
    old_shows = {str(row.get("Show", "") or "").strip() for row in rows_to_replace}
    surviving_old_shows = {
        str(row.get("Show", "") or "").strip()
        for row in old_rows_all
        if (row.get("Show", ""), row.get("VolumePath", "")) not in replace_keys
    }
    old_setlists: List[str] = []
    setlists_safe_to_delete: List[str] = []
    for show in old_shows:
        family = infer_setlist_paths_for_show(config.TLOHome, show)
        old_setlists.extend(family)
        if show not in surviving_old_shows:
            setlists_safe_to_delete.extend(family)
    snapshots = _snapshot_setlists(old_setlists)
    # Log the original metadata before any folder/tag mutation. No audio copy.
    undo_journal = begin_manual_undo(
        config.TLOHome, original, target, mode='inventory', update_tags=update_tags,
        setlist_paths=list(old_setlists) + infer_setlist_paths_for_show(config.TLOHome, new_leaf),
    )

    renamed_by_tlo = False
    if os.path.isdir(original):
        if target != original:
            if os.path.lexists(target) and not same_existing_entry(original, target):
                raise ManualUpdateError(f"New Name already exists beside Original: {target}")
            try:
                from tlo_relationship_reverse import guard_master_directory_move
                guard_master_directory_move(config.TLOHome, original, target)
                rename_folder_exact_case(original, target)
            except Exception as exc:
                raise ManualUpdateError(f"Unable to rename Original folder: {exc}") from exc
            renamed_by_tlo = True
    elif not os.path.isdir(target):
        raise ManualUpdateError(
            f"Original folder does not exist and the expected already-renamed folder was not found: {target}"
        )

    active_path = target
    generated = ""
    tag_stats: Dict[str, object] = {}
    tag_warnings: List[str] = []
    tags_attempted = False
    try:
        record = identify_folder_dict(config, active_path)
        # Manual Updates is explicitly user-directed.  The requested leaf is
        # authoritative for the inventory Show identity; the normal metadata
        # engine still supplies the exported setlist body and supporting fields.
        record["show_name"] = new_leaf
        # An explicit manual name is authoritative. Never export an inferred
        # event which the user did not retain in that name.
        if event_component(record.get("event", ""), new_leaf):
            record["event"] = ""
        record["main_dir_path"] = active_path
        if update_tags:
            record = _apply_manual_name_tag_identity(record, new_leaf, compliant=getattr(config, "compliant", False))
            tags_attempted = True
            tag_stats, tag_warnings = _update_manual_folder_tags(config, active_path, record)

        # Finalize the inventory identity only after the optional tag update has
        # completed.  Remove old exported setlists immediately before creating
        # the replacement so a same-base manual correction does not spuriously
        # become (alt1). Tag write warnings do not discard the user's manual
        # path correction; they are returned to the GUI for explicit reporting.
        _delete_paths(setlists_safe_to_delete)
        generated = create_or_replace_generated_setlist(config.TLOHome, record)

        kept = [
            row for row in old_rows_all
            if (row.get("Show", ""), row.get("VolumePath", "")) not in replace_keys
        ]
        for old_row in rows_to_replace:
            kept.append({
                "Show": new_leaf,
                "VolumePath": _replace_volume_path_leaf(old_row.get("VolumePath", ""), old_leaf, new_leaf),
            })
        write_bootlist(config.TLOHome, kept)
        finish_manual_undo(config.TLOHome, undo_journal, generated=generated)
    except Exception as exc:
        rollback_failures: List[str] = []
        if generated and os.path.isfile(generated):
            try:
                os.remove(generated)
            except OSError as cleanup_exc:
                debug_suppressed_exception("Manual Updates generated-setlist rollback", cleanup_exc)
                rollback_failures.append(
                    f"generated setlist could not be removed: {generated} ({cleanup_exc})"
                )
        try:
            _restore_setlists(snapshots)
        except OSError as restore_exc:
            debug_suppressed_exception("Manual Updates setlist rollback", restore_exc)
            rollback_failures.append(f"prior setlist files could not be fully restored ({restore_exc})")
        try:
            write_bootlist(config.TLOHome, old_rows_all)
        except Exception as bootlist_exc:
            debug_suppressed_exception("Manual Updates bootlist rollback", bootlist_exc)
            rollback_failures.append(
                f"bootlist.csv could not be restored: {os.path.join(config.TLOHome, 'bootlist.csv')} ({bootlist_exc})"
            )
        if renamed_by_tlo and os.path.isdir(target) and not os.path.exists(original):
            try:
                rename_folder_exact_case(target, original)
            except OSError as rename_exc:
                debug_suppressed_exception("Manual Updates folder rollback", rename_exc)
                if os.path.isdir(target):
                    current_location = target
                elif os.path.isdir(original):
                    current_location = original
                else:
                    current_location = "<folder location could not be determined>"
                rollback_failures.append(
                    f"folder rename could not be undone; current folder location: {current_location} ({rename_exc})"
                )
        detail = str(exc).strip() or exc.__class__.__name__
        if rollback_failures:
            detail += " Automatic rollback was incomplete: " + "; ".join(rollback_failures) + "."
        if tags_attempted:
            try:
                rollback_manual_tags(config.TLOHome, undo_journal, original if os.path.isdir(original) else target)
            except Exception as tag_exc:
                rollback_failures.append(f"original audio tags could not be fully restored from journal: {tag_exc}")
            if rollback_failures:
                detail += " Metadata rollback requires attention: " + "; ".join(rollback_failures) + "."
        if isinstance(exc, ManualUpdateError):
            raise ManualUpdateError(detail) from exc
        raise ManualUpdateError(detail) from exc

    return {
        "original": original,
        "new_path": active_path,
        "new_name": new_leaf,
        "setlist": generated,
        "rows_replaced": str(len(rows_to_replace)),
        "update_tags": "yes" if update_tags else "no",
        "tag_stats": tag_stats,
        "tag_warnings": tag_warnings,
        "undo_journal": undo_journal,
    }


def apply_unidentified_manual_update(
    config,
    original_path: str,
    new_name: str,
    destination_path: str,
    *,
    update_tags: bool = False,
) -> Dict[str, object]:
    """Inventory an already manually moved/renamed unidentified show.

    This branch never renames or moves a folder.  Original is used only to
    locate the persistent unidentifiedShows.txt entry.
    """
    original = os.path.normpath(normalize_platform_input_path(strip_optional_quotes(original_path)))
    if not os.path.isabs(original):
        raise ManualUpdateError(f"Original must be a fully qualified folder path: {original_path}")
    new_leaf = _validate_new_leaf(new_name)
    _check_compliant_destination(config, new_leaf)
    matched_unidentified = find_unidentified_show_path(config.TLOHome, original)
    if not matched_unidentified:
        raise ManualUpdateError(
            f"Original folder is not present in bootlist.csv or unidentifiedShows.txt: {original}"
        )
    destination_parent, final_path = resolve_unidentified_destination(destination_path, new_leaf)

    old_rows = read_bootlist(config.TLOHome)
    from tlo_storage_identities import storage_name_and_path, has_storage_identities
    if has_storage_identities(config.TLOHome):
        final_name, canonical_final = storage_name_and_path(config.TLOHome, final_path)
    else:
        final_name, canonical_final = os_volume_label_for_path(final_path), final_path
    final_key = normalize_path_for_compare(canonical_final)
    final_volume = volume_key(final_name)
    for row in old_rows:
        row_volume, physical = parse_volume_path_value(row.get("VolumePath", ""))
        same_path = normalize_path_for_compare(physical) == final_key
        same_volume = not final_volume or not volume_key(row_volume) or volume_key(row_volume) == final_volume
        if same_path and same_volume:
            raise ManualUpdateError(f"Destination folder is already present in bootlist.csv: {final_path}")

    unidentified_file = unidentified_shows_path(config.TLOHome)
    unidentified_snapshot = b""
    unidentified_existed = os.path.isfile(unidentified_file)
    if unidentified_existed:
        with open(unidentified_file, "rb") as infile:
            unidentified_snapshot = infile.read()

    undo_journal = begin_manual_undo(
        config.TLOHome, original, final_path, mode='unidentified', update_tags=update_tags,
        setlist_paths=infer_setlist_paths_for_show(config.TLOHome, new_leaf),
    )
    generated = ""
    tag_stats: Dict[str, object] = {}
    tag_warnings: List[str] = []
    tags_attempted = False
    try:
        record = identify_folder_dict(config, final_path)
        record["show_name"] = new_leaf
        # An explicit manual name is authoritative. Never export an inferred
        # event which the user did not retain in that name.
        if event_component(record.get("event", ""), new_leaf):
            record["event"] = ""
        record["main_dir_path"] = final_path
        if update_tags:
            record = _apply_manual_name_tag_identity(record, new_leaf, compliant=getattr(config, "compliant", False))
            tags_attempted = True
            tag_stats, tag_warnings = _update_manual_folder_tags(config, final_path, record)
        # No move/rename occurs in this branch.  The tag update, when selected,
        # runs against the manually changed folder before bootlist/setlist state
        # is finalized.
        generated = create_or_replace_generated_setlist(config.TLOHome, record)
        rows = list(old_rows)
        rows.append({
            "Show": new_leaf,
            "VolumePath": format_volume_path(final_name, canonical_final),
        })
        write_bootlist(config.TLOHome, rows)
        _remove_unidentified_show_path(config.TLOHome, matched_unidentified)
        finish_manual_undo(config.TLOHome, undo_journal, generated=generated)
    except Exception as exc:
        rollback_failures: List[str] = []
        if generated and os.path.isfile(generated):
            try:
                os.remove(generated)
            except OSError as cleanup_exc:
                debug_suppressed_exception("Manual Updates unidentified generated-setlist rollback", cleanup_exc)
                rollback_failures.append(
                    f"generated setlist could not be removed: {generated} ({cleanup_exc})"
                )
        try:
            write_bootlist(config.TLOHome, old_rows)
        except Exception as bootlist_exc:
            debug_suppressed_exception("Manual Updates unidentified bootlist rollback", bootlist_exc)
            rollback_failures.append(
                f"bootlist.csv could not be restored: {os.path.join(config.TLOHome, 'bootlist.csv')} ({bootlist_exc})"
            )
        try:
            if unidentified_existed:
                _atomic_write_bytes(unidentified_file, unidentified_snapshot)
            elif os.path.isfile(unidentified_file):
                os.remove(unidentified_file)
        except Exception as unidentified_exc:
            debug_suppressed_exception("Manual Updates unidentifiedShows rollback", unidentified_exc)
            state = "present" if os.path.isfile(unidentified_file) else "missing"
            rollback_failures.append(
                f"unidentifiedShows.txt could not be restored: {unidentified_file} "
                f"(current state: {state}; {unidentified_exc})"
            )
        detail = str(exc).strip() or exc.__class__.__name__
        if rollback_failures:
            detail += " Automatic rollback was incomplete: " + "; ".join(rollback_failures) + "."
        if tags_attempted:
            try:
                rollback_manual_tags(config.TLOHome, undo_journal, final_path)
            except Exception as tag_exc:
                rollback_failures.append(f"original audio tags could not be fully restored from journal: {tag_exc}")
            if rollback_failures:
                detail += " Metadata rollback requires attention: " + "; ".join(rollback_failures) + "."
        if isinstance(exc, ManualUpdateError):
            raise ManualUpdateError(detail) from exc
        raise ManualUpdateError(detail) from exc

    return {
        "original": original,
        "unidentified_path": matched_unidentified,
        "destination_parent": destination_parent,
        "new_path": final_path,
        "new_name": new_leaf,
        "setlist": generated,
        "rows_replaced": "0",
        "update_tags": "yes" if update_tags else "no",
        "tag_stats": tag_stats,
        "tag_warnings": tag_warnings,
        "undo_journal": undo_journal,
    }


def _is_redirected(path: str) -> bool:
    info = os.lstat(path)
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)))


def _related_path_keys(left: str, right: str) -> bool:
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def _lexical_path_key(path: str) -> str:
    return os.path.abspath(path).replace("\\", "/").rstrip("/").casefold()


def _strict_descendant(path: str, root: str) -> bool:
    path = os.path.normcase(os.path.abspath(path))
    root = os.path.normcase(os.path.abspath(root))
    try:
        return path != root and os.path.commonpath((path, root)) == root
    except ValueError:
        return False


def _inside_real_work_area(path: str, root: str) -> bool:
    """Require both the written and resolved paths to stay inside a real work area."""
    if not _strict_descendant(path, root) or not _strict_descendant(
            os.path.realpath(path), os.path.realpath(root)):
        return False
    # Reject links, junctions and mount roots in the work area, including
    # indirect ancestors and the endpoint itself if it already exists.
    current = os.path.abspath(path)
    while True:
        if os.path.lexists(current) and (_is_redirected(current) or os.path.ismount(current)):
            return False
        if os.path.normcase(current) == os.path.normcase(os.path.abspath(root)):
            return os.path.isdir(current)
        current = os.path.dirname(current)


def _validate_manual_home_paths(home: str, original: str, target: str) -> None:
    """Protect application data; permit corrections within one managed show area."""
    if not any(_related_path_keys(key(path), key(home))
               for key in (_path_key, _lexical_path_key) for path in (original, target)):
        return
    for directory in ("dups", "staged", "readyForXfer"):
        root = os.path.join(home, directory)
        if (_inside_real_work_area(original, root) and
                _inside_real_work_area(target, root)):
            return
    raise ManualUpdateError(
        "Cannot move TLOHome, its protected contents, or an ancestor of TLOHome. "
        "Show folder renames must stay within the same real dups, staged, or readyForXfer folder.")


def _validate_bulk_move(home: str, original: str, target: str) -> None:
    """Validate actual endpoints, including same-device and catalog isolation."""
    from tlo_relationship_reverse import guard_master_directory_move
    try:
        guard_master_directory_move(home, original, target)
    except OSError as exc:
        raise ManualUpdateError(str(exc)) from exc
    parent = os.path.dirname(target)
    if not os.path.isdir(original) or _is_redirected(original) or os.path.ismount(original):
        raise ManualUpdateError(f"Original must be an existing real show folder, not a link or mount root: {original}")
    if not os.path.isdir(parent) or _is_redirected(parent):
        raise ManualUpdateError(f"Destination parent must already exist as a real directory: {parent}")
    if original == target:
        raise ManualUpdateError("Original and destination are identical.")
    _validate_manual_home_paths(home, original, target)
    source_key, target_key = map(_path_key, (original, target))
    if source_key != target_key and _related_path_keys(source_key, target_key):
        raise ManualUpdateError("Original and destination must not contain one another.")
    if os.stat(original).st_dev != os.stat(parent).st_dev:
        raise ManualUpdateError("Cross-filesystem moves are not supported by Manual Tweaks; no copy/delete attempted.")
    if os.path.lexists(target):
        case_only = (not _is_redirected(target) and same_existing_entry(original, target)
                     and os.path.dirname(original) == parent
                     and os.path.basename(original).casefold() == os.path.basename(target).casefold())
        if not case_only:
            raise ManualUpdateError(f"Destination already exists; no folder will be overwritten: {target}")


def _bulk_storage_path(home: str, path: str) -> Tuple[str, str]:
    from tlo_storage_identities import storage_name_and_path, has_storage_identities
    if has_storage_identities(home):
        return storage_name_and_path(home, path)
    return os_volume_label_for_path(path if os.path.isdir(path) else os.path.dirname(path)), path


def _bulk_inventory_rows(rows: Sequence[Dict[str, str]], path: str,
                         storage: Tuple[str, str]) -> List[Dict[str, str]]:
    """Exact canonical path and volume only; never use a leaf-name fallback."""
    name, canonical = storage
    matches = []
    other = False
    for row in rows:
        volume, physical = parse_volume_path_value(row.get("VolumePath", ""))
        if normalize_path_for_compare(physical) == normalize_path_for_compare(canonical):
            if volume_key(volume) == volume_key(name):
                matches.append(row)
            else:
                other = True
    if not matches and other:
        raise ManualUpdateError(f"Catalog path is registered on a different volume: {path}")
    return matches


def _bulk_unidentified_payload(home: str, original: str) -> bytes | None:
    """Remove only an exact physical Original, preserving unrelated lines/bytes."""
    path = unidentified_shows_path(home)
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as stream:
        lines = stream.read().splitlines(keepends=True)
    kept = []
    original_key = os.path.normcase(original)
    for line in lines:
        value = line.decode("utf-8-sig").strip()
        try:
            key = os.path.normcase(normalize_platform_input_path(value))
        except ValueError:
            key = ""
        if key != original_key:
            kept.append(line)
    return b"".join(kept) if len(kept) != len(lines) else None


def apply_path_manual_update(config, original_path: str, destination_path: str,
                             *, update_tags: bool = False) -> Dict[str, object]:
    """Move one explicit full-path pair and inventory its new identity.

    This uses an atomic, non-overwriting rename, not a copy/delete. The original
    must still exist. Each committed move is reversible using the ordinary
    metadata-only Manual Tweaks journal.
    """
    if getattr(config, "dry_run", False):
        raise ManualUpdateError("Dry Run is selected; no folder changes made.")
    home = config.TLOHome
    original = _absolute_folder_path(original_path, "Original")
    target = _absolute_folder_path(destination_path, "New Path")
    new_leaf = _explicit_destination_leaf(target)
    _check_compliant_destination(config, new_leaf)
    _validate_bulk_move(home, original, target)
    source_storage = _bulk_storage_path(home, original)
    target_storage = _bulk_storage_path(home, target)
    old_rows = read_bootlist(home)
    old_rows_to_replace = _bulk_inventory_rows(old_rows, original, source_storage)
    old_keys = {(row.get("Show", ""), row.get("VolumePath", "")) for row in old_rows_to_replace}
    kept = [row for row in old_rows if (row.get("Show", ""), row.get("VolumePath", "")) not in old_keys]
    if _bulk_inventory_rows(kept, target, target_storage):
        raise ManualUpdateError(f"Destination is already present in bootlist.csv: {target}")
    unidentified_payload = _bulk_unidentified_payload(home, original)
    # Preserve exported setlists when another inventory row still refers to
    # the same normalized family, even if its current folder is elsewhere.
    surviving_bases = {_normalized_setlist_base(row.get("Show", "")).casefold() for row in kept}
    old_shows = {row.get("Show", "") for row in old_rows_to_replace}
    obsolete_setlists = set()
    for show in old_shows:
        if _normalized_setlist_base(show).casefold() not in surviving_bases:
            obsolete_setlists.update(infer_setlist_paths_for_show(home, show))
    setlist_paths = obsolete_setlists | set(infer_setlist_paths_for_show(home, new_leaf))
    source_stat = os.stat(original)
    parent_real = os.path.realpath(os.path.dirname(target))
    source_parent_real = os.path.realpath(os.path.dirname(original))
    journal = begin_manual_undo(home, original, target, mode="inventory", update_tags=update_tags,
                                setlist_paths=list(setlist_paths), strict_move=True)
    # Revalidate endpoints after reading the undo snapshot; no worker can
    # silently overwrite a destination that appears during this interval.
    _validate_bulk_move(home, original, target)
    if (os.path.realpath(os.path.dirname(target)) != parent_real or
            os.path.realpath(os.path.dirname(original)) != source_parent_real or
            not os.path.samestat(source_stat, os.stat(original))):
        raise ManualUpdateError("Folder identity changed while preparing the move; no changes made.")
    try:
        rename_folder_exact_case(original, target, no_replace=True)
    except OSError as exc:
        error_type = ManualUpdateError if os.path.isdir(original) else ManualUpdateRollbackError
        raise error_type(f"Unable to move Original folder: {exc}") from exc

    generated = ""
    tag_stats: Dict[str, object] = {}
    tag_warnings: List[str] = []
    tags_attempted = False
    catalog_attempted = False
    try:
        if _bulk_storage_path(home, target) != target_storage:
            raise ManualUpdateError("Destination storage identity changed during the move.")
        record = identify_folder_dict(config, target)
        record["show_name"] = new_leaf
        if event_component(record.get("event", ""), new_leaf):
            record["event"] = ""
        record["main_dir_path"] = target
        if update_tags:
            record = _apply_manual_name_tag_identity(record, new_leaf, compliant=getattr(config, "compliant", False))
            tags_attempted = True
            tag_stats, tag_warnings = _update_manual_folder_tags(config, target, record)
        catalog_attempted = True
        for path in sorted(obsolete_setlists):
            if os.path.isfile(path):
                os.unlink(path)
        generated = create_or_replace_generated_setlist(home, record, exclusive=True)
        kept.append({"Show": new_leaf, "VolumePath": format_volume_path(*target_storage)})
        write_bootlist(home, kept)
        if unidentified_payload is not None:
            _atomic_write_bytes(unidentified_shows_path(home), unidentified_payload)
        finish_manual_undo(home, journal, generated=generated)
    except Exception as exc:
        failures = []
        active = target
        try:
            # Refuse to rename a foreign replacement even during rollback.
            if not os.path.samestat(source_stat, os.stat(target)):
                raise ManualUpdateError("Destination folder identity changed after move.")
            rename_folder_exact_case(target, original, no_replace=True)
            active = original
        except Exception as rollback_exc:
            failures.append(f"folder rollback failed; check {original} and {target}: {rollback_exc}")
        if tags_attempted:
            try:
                if not os.path.samestat(source_stat, os.stat(active)):
                    raise ManualUpdateError("Folder identity changed; refusing tag replay.")
                rollback_manual_tags(home, journal, active)
            except Exception as rollback_exc:
                failures.append(f"tag rollback failed: {rollback_exc}")
        if catalog_attempted:
            try:
                rollback_manual_catalog(home, journal, generated=generated)
            except Exception as rollback_exc:
                failures.append(f"catalog rollback failed: {rollback_exc}")
        detail = str(exc) or type(exc).__name__
        if failures:
            detail += f" Automatic rollback was incomplete: {'; '.join(failures)}. Journal: {journal}"
        raise (ManualUpdateRollbackError if failures else ManualUpdateError)(detail) from exc
    return {"original": original, "new_path": target, "new_name": new_leaf,
            "setlist": generated, "rows_replaced": str(len(old_rows_to_replace)),
            "update_tags": "yes" if update_tags else "no", "tag_stats": tag_stats,
            "tag_warnings": tag_warnings, "undo_journal": journal}


def apply_manual_updates_file(
    config,
    path_name: str,
    *,
    unidentified_destinations: Dict[int, str] | None = None,
    update_tags: bool = False,
) -> Dict[str, object]:
    results = []
    errors = []
    tag_warnings: List[str] = []
    destinations = dict(unidentified_destinations or {})
    items = parse_manual_updates_file(path_name)
    for index, item in enumerate(items):
        try:
            if item.destination_path:
                item_result = apply_path_manual_update(
                    config, item.original_path, item.destination_path, update_tags=update_tags)
            elif manual_update_source_kind(config.TLOHome, item.original_path) == "unidentified":
                destination = destinations.get(item.line_number, "")
                if not destination:
                    raise ManualUpdateError(
                        "This unidentified show requires a destination Path from the Manual Updates window."
                    )
                item_result = apply_unidentified_manual_update(
                    config, item.original_path, item.new_name, destination,
                    update_tags=update_tags,
                )
            else:
                item_result = apply_folder_manual_update(
                    config, item.original_path, item.new_name, update_tags=update_tags
                )
            results.append(item_result)
            for warning in item_result.get("tag_warnings", []) or []:
                tag_warnings.append(f"Line {item.line_number}: {warning}")
        except Exception as exc:
            errors.append({"line": item.line_number, "path": item.original_path, "error": str(exc)})
            if isinstance(exc, ManualUpdateRollbackError):
                errors.extend({"line": pending.line_number, "path": pending.original_path,
                               "error": "Not attempted: an earlier move requires manual recovery."}
                              for pending in items[index + 1:])
                break
    return {
        "updated": len(results),
        "errors": errors,
        "results": results,
        "update_tags": "yes" if update_tags else "no",
        "tag_warnings": tag_warnings,
    }
