"""Committed dated master history and conservative same-filesystem reversal."""
from __future__ import annotations

import json
import os
import re
import uuid

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION


def _directory_identity(path):
    if os.path.islink(path) or not os.path.isdir(path):
        raise OSError("not an ordinary directory: " + path)
    value = os.stat(path, follow_symlinks=False)
    if not value.st_ino:
        raise OSError("filesystem supplies no stable directory ID: " + path)
    return [value.st_dev, value.st_ino]


def _history_path(home, nonce):
    if not re.fullmatch(r"[a-f0-9]{32}", nonce):
        raise ValueError("invalid relationship transaction nonce")
    return os.path.join(home, "logs", "relationship-moves", nonce + ".json")


def record_committed_master(home, payload):
    """Called before removing the forward recovery journal; failure rolls back."""
    from tlo_sibling_collections import _validate_journal, _write_json
    final = payload["final_path"]
    if not home or not _validate_journal(final, payload):
        raise ValueError("cannot register committed relationship master")
    members = []
    from tlo_storage_identities import folder_operation_roots
    for row in payload["members"]:
        child = os.path.join(final, row["staged_name"])
        members.append({**row, "directory_id": _directory_identity(child),
                        "storage": folder_operation_roots(home, row["original"], child)})
    from tlo_relationships import physical_key
    parent_real = physical_key(os.path.dirname(final))
    record = {**payload, "members": members, "master_id": _directory_identity(final),
              "parent_real": parent_real, "parent_id": _directory_identity(parent_real),
              "generated_info": "", "history_schema": 2}
    destination = _history_path(home, payload["recovery_nonce"])
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    temp = destination + ".tmp-" + uuid.uuid4().hex
    try:
        _write_json(temp, record)
        os.replace(temp, destination)
    finally:
        if os.path.isfile(temp):
            os.unlink(temp)
    return destination


def load_master_history(home, path):
    from tlo_sibling_collections import _validate_journal, MAX_RECOVERY_JOURNAL_BYTES
    if os.path.islink(path) or os.path.getsize(path) > MAX_RECOVERY_JOURNAL_BYTES:
        raise ValueError("invalid master history file")
    with open(path, encoding="utf-8") as stream:
        record = json.load(stream)
    final = record["final_path"]
    if (path != _history_path(home, record["recovery_nonce"]) or
            record.get("history_schema") not in (1, 2) or record.get("kind") != "relationship_parts" or
            not os.path.isabs(final) or not _validate_journal(final, record) or
            not final == os.path.normpath(final) or record.get("generated_info")):
        raise ValueError("invalid relationship master history")
    return record


def master_history_paths(home):
    folder = os.path.join(home, "logs", "relationship-moves")
    if not os.path.isdir(folder):
        return []
    return sorted(os.path.join(folder, name) for name in os.listdir(folder)
                  if re.fullmatch(r"[a-f0-9]{32}\.json", name))


def master_state(home, record):
    """No overwrite, no crossing partitions, no consuming an unrelated folder."""
    from tlo_sibling_collections import JOURNAL_NAME
    from tlo_storage_identities import folder_operation_roots, load_registry, resolve_root, read_marker
    from tlo_relationships import physical_key
    if record.get("restored") is True:
        return "restored", ""
    final = record["final_path"]
    parent = os.path.dirname(final)
    if record.get("history_schema") == 2:
        try:
            if (physical_key(parent) != record.get("parent_real") or
                    _directory_identity(physical_key(parent)) != record.get("parent_id")):
                return "conflict", "Master parent identity has changed"
        except OSError as exc:
            return "conflict", str(exc)
    elif physical_key(parent) != os.path.normcase(os.path.abspath(parent)):
        return "conflict", "Legacy master parent is linked or has changed"
    rows = record["members"]
    if any(not isinstance(row.get("directory_id"), list) or len(row["directory_id"]) != 2
           or not isinstance(row.get("storage"), list) or len(row["storage"]) != 2 for row in rows):
        return "conflict", "Invalid relationship member identity evidence"
    if len({os.path.normcase(row["original"]) for row in rows}) != len(rows):
        return "conflict", "Multiple members claim the same original path"
    # An already restored unsuffixed original can occupy the master pathname.
    try:
        if all(_directory_identity(row["original"]) == row["directory_id"] for row in rows):
            return "restored", ""
    except (OSError, KeyError):
        pass
    try:
        if _directory_identity(final) != record["master_id"]:
            return "conflict", "Master directory does not match recorded identity"
        if os.path.lexists(os.path.join(final, JOURNAL_NAME)):
            return "conflict", "Master has an interrupted operation; recover it first"
        expected = {row["staged_name"] for row in rows}
        if set(os.listdir(final)) != expected:
            return "conflict", "Master contains missing or additional entries"
        for row in rows:
            original = row["original"]
            child = os.path.join(final, row["staged_name"])
            if _directory_identity(child) != row["directory_id"]:
                return "conflict", "Member directory has been replaced: " + child
            if os.path.normcase(original) != os.path.normcase(final) and os.path.lexists(original):
                return "conflict", "Original path is occupied: " + original
            if os.stat(parent).st_dev != os.stat(child).st_dev:
                return "conflict", "Master member is on a different partition"
            roots = folder_operation_roots(home, original, child)
            if roots != row["storage"]:
                return "conflict", "Recorded storage identity differs"
            for root in roots:
                if root:
                    entry = load_registry(home).get(root[0])
                    probe = resolve_root(home, entry["path"]) if entry else None
                    if not probe or probe[0] != root[0]:
                        return "conflict", "Registered storage cannot be verified"
                    marker = read_marker(entry["path"])
                    if (marker or entry.get("marker_required")) and marker != root[0]:
                        return "conflict", "Registered storage marker does not match"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return "conflict", str(exc)
    return "current", ""


def restore_master(home, record, *, dry_run=False):
    """Restore all original sibling paths as one recovery-registered operation."""
    from tlo_sibling_collections import (_write_recovery_registry, _remove_recovery_registry,
                                         _write_json, _rollback_container, JOURNAL_NAME, TEMP_PREFIX)
    from tlo_folder_rename import _rename_noreplace
    state, reason = master_state(home, record)
    if state != "current" or dry_run:
        return state, reason
    final = record["final_path"]
    temp = os.path.join(os.path.dirname(final), TEMP_PREFIX + "reverse-" + uuid.uuid4().hex)
    payload = {**record, "temporary_path": temp, "recovery_nonce": uuid.uuid4().hex}
    # Before any move, write a registered recovery plan; recovery always moves
    # remaining children to their original sibling names, never removes media.
    _write_recovery_registry(home, payload)
    journal = os.path.join(final, JOURNAL_NAME)
    try:
        _write_json(journal, payload)
        _rename_noreplace(final, temp)
    except Exception:
        if os.path.isfile(journal):
            os.unlink(journal)
        _remove_recovery_registry(home, payload)
        raise
    # If a move fails, leave the registered journal and partial container in
    # place for existing recovery rather than attempting an unsafe overwrite.
    if not _rollback_container(temp, payload):
        raise RuntimeError("Relationship reversal interrupted. Recover registered container: " + temp)
    # Retire the history durably before returning. Otherwise a later ordinary
    # rename of a restored child would turn a spent history into a conflict.
    _retire_history(home, record)
    _remove_recovery_registry(home, payload)
    return "reversed", ""



def _retire_history(home, record):
    """Record confirmed restoration so later ordinary operations cannot revive it."""
    from tlo_sibling_collections import _write_json
    if record.get("restored") is True:
        return
    history = _history_path(home, record["recovery_nonce"])
    temp_history = history + ".tmp-" + uuid.uuid4().hex
    try:
        _write_json(temp_history, {**record, "restored": True})
        os.replace(temp_history, history)
    finally:
        if os.path.isfile(temp_history):
            os.unlink(temp_history)

def guard_master_directory_move(home, source, destination="", *, retire_restored=True):
    """Preserve the committed master layout until its unit reversal completes."""
    if not home:
        return
    from tlo_relationships import physical_key, _within
    for history in master_history_paths(home):
        try:
            record = load_master_history(home, history)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if master_state(home, record)[0] == "restored":
            # Histories created before retirement support can be proved
            # restored by directory IDs. Mark them before a follow-on move.
            if retire_restored:
                _retire_history(home, record)
            continue
        master = record["final_path"]
        member_paths = [os.path.join(master, row["staged_name"]) for row in record["members"]]
        # A subdirectory inside a member may be cleaned without changing the
        # master's required directory entries; moving a member/master cannot.
        protects_source = bool(source and (_within(master, source) or any(_within(child, source) for child in member_paths)))
        changes_destination = bool(destination and (
            physical_key(os.path.dirname(destination)) == physical_key(master) or
            any(physical_key(destination) == physical_key(child) for child in member_paths)))
        if protects_source or changes_destination:
            raise OSError("Journaled relationship master layout is protected. Reverse the master as a unit first: " + master)
