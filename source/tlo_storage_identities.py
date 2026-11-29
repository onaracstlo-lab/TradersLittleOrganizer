"""Persistent inventory-root identity, independent of labels and mount paths.

Existing text logs hold authoritative registration and operation evidence.
Numbered log headers carry self-contained snapshots; the durable folderOperations.log
keeps registrations after numbered logs are retired. The small root marker is
a fallback when hardware information is incomplete.
"""
from __future__ import annotations

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

import ctypes
import copy
import json
import hashlib
import os
import platform
import plistlib
import posixpath
import re
import shutil
import subprocess
import tempfile
import time
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from functools import lru_cache

from tlo_unc import unc_root
from tlo_volume_label import (
    resolve_volume_label, _running_on_wsl, _wsl_drive_letter_for_path,
    _trusted_native_powershell_executable, _hidden_windows_subprocess_kwargs,
)
from tlo_bootlist_volume_policy import (
    storage_path_without_drive, read_bootlist_rows, read_group_log_volume_rows,
    normalize_volume_label, normalize_path_for_compare, path_is_same_or_under,
)

MARKER = ".tlo-root-id.json"
REGISTRY = "storage-identities.json"  # read-only legacy migration input
JOURNAL = "folderOperations.log"
LEGACY_OPERATIONS = "folderOperationIdentities.sqlite"
IDENTITY_PREFIX = "# STORAGE_IDENTITY: "
OBSERVATION_PREFIX = "# STORAGE_OBSERVATION: "
ARCHIVED_PREFIX = "# STORAGE_ARCHIVED_IDENTITY: "
OPERATION_PREFIX = "# STORAGE_OPERATION: "
MIGRATED = "# STORAGE_LEGACY_MIGRATED: 1"
LEGACY_SKIPPED_PREFIX = "# STORAGE_LEGACY_SKIPPED: "
SCHEMA = 1


class StorageIdentityError(RuntimeError):
    pass


def _now():
    return datetime.now().isoformat(timespec="microseconds")


def _uuid(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise StorageIdentityError("Invalid TLO storage identity. Use Manage Storage Identities.") from exc


def _atomic_json(path, data):
    fd, temp = tempfile.mkstemp(prefix=".tlo-id-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _journal_path(home):
    return os.path.join(home, "logs", JOURNAL)


def _signature(path):
    try:
        stat = os.stat(path)
        return stat.st_mtime_ns, stat.st_size, stat.st_ino
    except FileNotFoundError:
        return None


_PLACEHOLDERS = {"unknown", "none", "n/a", "0", "00000000", "not specified",
                 "00000000-0000-0000-0000-000000000000", "00000000000000000000000000000000",
                 "to be filled by o.e.m.", "to be filled by oem", "default string", "system serial number",
                 "not available", "not applicable", "no serial number", "123456789", "0123456789"}


def _hardware_value(value):
    text = str(value if value is not None else "").strip().strip("{}").strip()
    normalized = text.casefold().replace("-", "")
    if text.casefold() in _PLACEHOLDERS or re.fullmatch(r"0+", normalized) or (len(normalized) >= 4 and normalized.isalpha() and len(set(normalized)) == 1):
        return ""
    return text


def _minimal_hardware(data):
    """Keep only useful identification evidence and the present label/mount."""
    keys = ("disk_serial", "disk_unique_id", "partition_guid", "partition_offset",
            "partition_start_sector", "partition_size", "filesystem_uuid",
            "filesystem_serial", "label", "mount", "kind")
    result = {k: v for k, v in data.items() if k in keys and v not in (None, "")}
    for key in tuple(result):
        if key not in ("label", "mount", "kind"):
            value = _hardware_value(result[key])
            if value:
                result[key] = value
            else:
                result.pop(key)
    # A GUID is the preferred partition ID. Offset/start and size are the
    # fallback only when the operating system cannot provide a GUID.
    if result.get("partition_guid"):
        for key in ("partition_offset", "partition_start_sector", "partition_size"):
            result.pop(key, None)
    return result


def _minimal_entry(item):
    entry = copy.deepcopy(item)
    entry["hardware"] = _minimal_hardware(entry.get("hardware", {}))
    unique = {}
    for location in entry.get("previous_locations", []):
        location["hardware"] = _minimal_hardware(location.get("hardware", {}))
        unique.setdefault((_path_key(location["path"]), json.dumps({k:v for k,v in location["hardware"].items() if k not in ("label", "mount")}, sort_keys=True)), location)
    entry["previous_locations"] = list(unique.values())
    return entry


def _encode(prefix, value):
    # JSON is single-line ASCII: metadata cannot forge a subsequent log record.
    return prefix + json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"


def _decode(line, prefix):
    try:
        value = json.loads(line[len(prefix):])
    except (ValueError, TypeError) as exc:
        raise StorageIdentityError("Invalid storage identity evidence in a TLO log. Restore the log from backup.") from exc
    if not isinstance(value, dict):
        raise StorageIdentityError("Invalid storage identity evidence in a TLO log.")
    return value


def _validated_entry(ident, item):
    if not isinstance(item, dict) or _uuid(ident) != ident:
        raise StorageIdentityError("Invalid inventory identity in TLO log.")
    if not all(isinstance(item.get(k), str) and item[k] for k in ("name", "path", "prefix", "volume_id", "collection_id")):
        raise StorageIdentityError("Incomplete inventory identity in TLO log.")
    if any(k in item and not isinstance(item[k], str) for k in ("generation", "last_seen", "created")):
        raise StorageIdentityError("Invalid inventory metadata.")
    if not isinstance(item.get("hardware", {}), dict) or not isinstance(item.get("previous_locations", []), list):
        raise StorageIdentityError("Invalid inventory hardware or location history.")
    for location in item.get("previous_locations", []):
        if not isinstance(location, dict) or not isinstance(location.get("path"), str) or not isinstance(location.get("hardware", {}), dict):
            raise StorageIdentityError("Invalid previous inventory location.")
    relative = item.get("partition_relative")
    if relative is not None and (not isinstance(relative, str) or posixpath.isabs(relative) or ".." in relative.split("/")):
        raise StorageIdentityError("Invalid partition-relative inventory path.")
    return _minimal_entry(item)


def _identity_record(line, prefix):
    value = _decode(line, prefix)
    ident, item = value.get("root_id"), value.get("entry")
    return ident, _validated_entry(ident, item)


@lru_cache(maxsize=16)
def _journal_state(path, signature):
    roots, archived, migrated = {}, {}, False
    if signature is None:
        return roots, archived, migrated
    with open(path, encoding="utf-8", errors="surrogateescape") as src:
        for line in src:
            if line.startswith(IDENTITY_PREFIX):
                ident, item = _identity_record(line, IDENTITY_PREFIX)
                roots[ident] = item
            elif line.startswith(ARCHIVED_PREFIX):
                ident, item = _identity_record(line, ARCHIVED_PREFIX)
                # Archive copies must never override an explicit registration.
                if ident not in archived or item.get("last_seen", "") > archived[ident].get("last_seen", ""):
                    archived[ident] = item
            elif line.rstrip("\r\n") == MIGRATED:
                migrated = True
    return roots, archived, migrated


def _token_logs(home):
    from logging_lib import LOG_TOKEN_PATTERN
    folder = os.path.join(home, "logs")
    if not os.path.isdir(folder):
        return []
    return sorted(os.path.join(folder, name) for name in os.listdir(folder)
                  if LOG_TOKEN_PATTERN.fullmatch(name) and os.path.isfile(os.path.join(folder, name)))


def _header_identities(path):
    with open(path, encoding="utf-8", errors="surrogateescape") as src:
        for line in src:
            if line.startswith(IDENTITY_PREFIX):
                yield _identity_record(line, IDENTITY_PREFIX)
            elif not (line.startswith(("#", "SEARCH_PATH:")) or not line.strip()):
                break


@lru_cache(maxsize=64)
def _cached_headers(path, _signature_value):
    return tuple(_header_identities(path))


def _legacy_raw(home):
    path = os.path.join(home, REGISTRY)
    try:
        with open(path, encoding="utf-8") as src:
            data = json.load(src)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise StorageIdentityError(f"Cannot read old storage identification file {path}. Restore it from backup; no entries were changed.") from exc
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("roots"), dict):
        raise StorageIdentityError(f"Unrecognized old storage identification file {path}. Restore it from backup.")
    return data["roots"]


def _legacy_fingerprint(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


def _legacy_skipped(home):
    path = _journal_path(home)
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as src:
            return {(v["id"], v["sha256"]) for line in src if line.startswith(LEGACY_SKIPPED_PREFIX)
                    for v in [_decode(line, LEGACY_SKIPPED_PREFIX)]}
    except FileNotFoundError:
        return set()


def _migrate_legacy_entry(ident, item):
    """TLO owns its generated IDs; recover absent IDs deterministically."""
    label = f"{item.get('name', '(unnamed)')} ({item.get('path', 'folder unknown')})" if isinstance(item, dict) else "(invalid entry)"
    try:
        root_uuid = uuid.UUID(ident)
        if str(root_uuid) != ident or not isinstance(item, dict):
            raise ValueError()
    except (ValueError, TypeError, AttributeError) as exc:
        raise StorageIdentityError(f"Entry {ident} {label}: invalid entry identifier.") from exc
    for field in ("name", "path", "prefix"):
        if not isinstance(item.get(field), str) or not item[field].strip():
            raise StorageIdentityError(f"Entry {ident} {label}: missing or invalid {field}.")
    new = copy.deepcopy(item)
    for field in ("volume_id", "collection_id"):
        if not new.get(field):
            new[field] = str(uuid.uuid5(root_uuid, field))
    try:
        return _validated_entry(ident, new)
    except (StorageIdentityError, ValueError, TypeError, KeyError) as exc:
        raise StorageIdentityError(f"Entry {ident} {label}: invalid storage metadata or location history.") from exc


def legacy_migration_issues(home):
    if _journal_state(_journal_path(home), _signature(_journal_path(home)))[2]:
        return {}
    skipped = _legacy_skipped(home)
    issues = {}
    for ident, item in _legacy_raw(home).items():
        if (ident, _legacy_fingerprint(item)) in skipped:
            continue
        try:
            _migrate_legacy_entry(ident, item)
        except StorageIdentityError as exc:
            issues[ident] = str(exc)
    return issues


def skip_legacy_entry(home, ident):
    """Explicitly quarantine exactly one rejected old entry; original stays untouched."""
    issues = legacy_migration_issues(home)
    if ident not in issues:
        raise StorageIdentityError("Select a rejected old entry; no valid entry can be skipped.")
    item = _legacy_raw(home)[ident]
    _append_journal(home, [_encode(LEGACY_SKIPPED_PREFIX, {"id": ident, "sha256": _legacy_fingerprint(item)})])


def _legacy_registry(home):
    skipped = _legacy_skipped(home)
    validated = {}
    for ident, item in _legacy_raw(home).items():
        if (ident, _legacy_fingerprint(item)) in skipped:
            continue
        try:
            validated[ident] = _migrate_legacy_entry(ident, item)
        except StorageIdentityError as exc:
            raise StorageIdentityError(f"Cannot migrate legacy {REGISTRY}: {exc} Open Manage Storage Identities → Skip Old Entry, or restore the file from backup. No entries were migrated.") from exc
    return validated


def load_registry(home):
    """Read log-based identities; old files are migration inputs, never updated."""
    path = _journal_path(home)
    current, archived, migrated = _journal_state(path, _signature(path))
    roots = {} if migrated else _legacy_registry(home)
    legacy_ids = set(roots)
    # Copies of standalone numbered logs can restore registrations in a new
    # home. Once durable registrations exist, they are authoritative over old
    # copies of numbered logs.
    if not current:
        for token_path in _token_logs(home):
            for ident, item in _cached_headers(token_path, _signature(token_path)):
                if ident in legacy_ids:
                    continue  # verified legacy state takes precedence until migrated
                old = roots.get(ident)
                if old is not None and (old.get("generation", ident) != item.get("generation", ident)
                                        or _conflict(old.get("hardware", {}), item.get("hardware", {}))):
                    raise StorageIdentityError("Copied logs contain conflicting storage generations. Restore folderOperations.log before using them.")
                if old is None or item.get("last_seen", "") > old.get("last_seen", ""):
                    roots[ident] = item
    for ident, item in archived.items():
        roots.setdefault(ident, item)
    roots.update(current)
    aliases = set()
    for key, item in roots.items():
        if _uuid(key) != key or not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
            raise StorageIdentityError("Invalid inventory identity in TLO logs.")
        if item["name"].casefold() in aliases:
            raise StorageIdentityError("Duplicate inventory identity in TLO logs.")
        aliases.add(item["name"].casefold())
    return {key: _minimal_entry(item) for key, item in roots.items()}


def _legacy_operation_records(home):
    """Read legacy SQLite without creating or modifying it."""
    path = os.path.join(home, "logs", LEGACY_OPERATIONS)
    if not os.path.isfile(path):
        return []
    from tlo_catalog_io import open_catalog_readonly
    # sqlite3.Connection.__exit__ completes a transaction but does not close
    # the handle. Explicit close is required on success and failure (Windows).
    try:
        with closing(open_catalog_readonly(path)) as connection:
            return [_validated_operation({"code": code, "source": source, "destination": destination,
                        "identities": json.loads(ids)})
                    for code, source, destination, ids in connection.execute(
                        "SELECT code, source, destination, identities FROM operations")]
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, StorageIdentityError) as exc:
        raise StorageIdentityError(f"Cannot migrate legacy {path}: {exc}. Restore or repair it; nothing was migrated.") from exc


def _validated_operation(value):
    if not isinstance(value, dict) or value.get("code") not in {"TAG_COPY", "TAG_COPY_DELETE_MOVE", "TAG_COPY_DELETE_COPY", "RENAME_COMPLIANTLY"}:
        raise StorageIdentityError("Invalid storage operation code.")
    if not all(isinstance(value.get(k), str) and value[k] for k in ("source", "destination")):
        raise StorageIdentityError("Invalid storage operation path.")
    ids = value.get("identities")
    if not isinstance(ids, list) or len(ids) != 2 or any(
        entry is not None and (not isinstance(entry, list) or len(entry) != 3 or not all(isinstance(x, str) and x for x in entry))
        for entry in ids):
        raise StorageIdentityError("Invalid storage operation evidence.")
    for name in ("recorded_ns", "completed_ns"):
        if name in value and (type(value[name]) is not int or value[name] <= 0):
            raise StorageIdentityError("Invalid storage operation timestamp.")
    manifest = value.get("copy_manifest")
    if manifest is not None:
        if value.get("code") != "TAG_COPY" or "completed_ns" not in value or not isinstance(manifest, dict):
            raise StorageIdentityError("Invalid copy completion manifest.")
        for path, item in manifest.items():
            if not isinstance(path, str) or not path or path.startswith(("/", "\\")) or ".." in path.replace("\\", "/").split("/") or not isinstance(item, list):
                raise StorageIdentityError("Invalid path in copy completion manifest.")
            if item != ["directory"] and not (len(item) == 3 and item[0] == "file" and type(item[1]) is int and item[1] >= 0 and isinstance(item[2], str) and re.fullmatch(r"[a-f0-9]{64}", item[2])):
                raise StorageIdentityError("Invalid file evidence in copy completion manifest.")
    return value


def compact_identity_lines(lines):
    """Keep latest identity snapshot per generation; leave operations untouched."""
    latest = {}
    for index, line in enumerate(lines):
        if line.startswith((IDENTITY_PREFIX, ARCHIVED_PREFIX)):
            prefix = IDENTITY_PREFIX if line.startswith(IDENTITY_PREFIX) else ARCHIVED_PREFIX
            ident, item = _identity_record(line, prefix)
            key = (prefix, ident, item.get("generation", ident))
            seen = item.get("last_seen", "")
            if key not in latest or seen >= latest[key][0]:
                latest[key] = (seen,index)
    keep = {pair[1] for pair in latest.values()}
    return [line for index, line in enumerate(lines)
            if not line.startswith((IDENTITY_PREFIX, ARCHIVED_PREFIX)) or index in keep]


def _append_journal(home, records):
    """One atomic durable update; used only by the locked controlling process."""
    if not records:
        return
    from logging_lib import ensure_logs_dir, _atomic_rewrite_log, _suspend_file_log_handlers
    ensure_logs_dir(home)
    path = _journal_path(home)
    with _suspend_file_log_handlers(path):
        try:
            with open(path, encoding="utf-8", errors="surrogateescape", newline="") as src:
                lines = src.readlines()
        except FileNotFoundError:
            lines = []
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        combined = lines + records
        _atomic_rewrite_log(path, compact_identity_lines(combined))
    _journal_state.cache_clear()
    _cached_headers.cache_clear()
    _current_roots.cache_clear()


def save_registry(home, roots):
    """Write registrations to the existing durable log and migrate legacy evidence once."""
    path = _journal_path(home)
    current, _archived, migrated = _journal_state(path, _signature(path))
    lines = []
    for ident, item in roots.items():
        entry = _validated_entry(ident, item)
        prior = current.get(ident)
        if prior and {k: v for k, v in prior.items() if k != "last_seen"} == {k: v for k, v in entry.items() if k != "last_seen"} and prior.get("last_seen", "")[:10] == entry.get("last_seen", "")[:10]:
            continue
        if prior != entry:
            lines.append(_encode(IDENTITY_PREFIX, {"root_id": ident, "entry": entry}))
    if not migrated:
        _legacy_registry(home)  # validate the original even when called directly
        lines.extend(_encode(OPERATION_PREFIX, record) for record in _legacy_operation_records(home))
        # The legacy originals remain untouched as recovery evidence, never as
        # active stores after this atomic commit.
        lines.append(MIGRATED + "\n")
    _append_journal(home, lines)


def has_storage_identities(home):
    return bool(load_registry(home))


def storage_log_header(home, path, volume_label="", *, refresh=True):
    """Observe once when a real writable log scope opens, never during log reads.

    Inventory workers use the already registered scope and write only their
    numbered logs. Standalone controlling operations may refresh the durable
    registration under the existing operation lock.
    """
    if not os.path.isdir(path):
        return ""
    info = _minimal_hardware(capture_storage(path))
    roots = load_registry(home)
    result = resolve_root(home, path, _info=info) if roots else None
    if result:
        ident, item = result
        if refresh:
            ident, item = resolve_root(home, path, register=True, _info=info)
        else:
            item = _minimal_entry(item)
            item["hardware"] = {**item.get("hardware", {}), **info}
            item["last_seen"] = _now()
        return _encode(IDENTITY_PREFIX, {"root_id": ident, "entry": _minimal_entry(item)})
    # Merely opening a tag or update scope never silently adopts an old
    # collection. A same-path conflict is not a verified registration.
    if any(_relative(path, item["path"]) is not None or
           (volume_label and item["name"].casefold() == volume_label.casefold())
           for item in roots.values()):
        raise StorageIdentityError(f'Folder {path} does not match its registered inventory [{volume_label or "unknown"}]. Open Manage Storage Identities → Connect / Replace or Register Backup Copy.')
    return _encode(OBSERVATION_PREFIX, {"scope": os.path.abspath(path), "hardware": info, "last_seen": _now()})


def merge_storage_headers(lines, new_line):
    """Refresh a verified generation in place; retain conflicting/other scopes."""
    if not new_line:
        return list(lines)
    def key(line):
        if line.startswith(IDENTITY_PREFIX):
            ident, item = _identity_record(line, IDENTITY_PREFIX)
            return ("root", ident, item.get("generation", ident))
        value = _decode(line, OBSERVATION_PREFIX)
        hardware = value.get("hardware", {})
        return ("observation", value.get("scope"), tuple(sorted((k, v) for k, v in hardware.items()
                if k not in ("label", "mount"))))
    fingerprint = key(new_line)
    return [line for line in lines if key(line) != fingerprint] + [new_line]


def _run(args, *, binary=False):
    try:
        result = subprocess.run(
            args, capture_output=True, timeout=8, check=True,
            **_hidden_windows_subprocess_kwargs(),
        )
        return result.stdout if binary else result.stdout.decode("utf-8-sig", errors="replace").strip()
    except (OSError, subprocess.SubprocessError):
        return b"" if binary else ""


def _clean_fields(data):
    return {k: cleaned for k, v in data.items() if (cleaned := _hardware_value(v))}


def _windows_info(path, wsl=False):
    # Native executable path is trusted; WSL interop failure is a normal fallback.
    letter = _wsl_drive_letter_for_path(path) if wsl else os.path.splitdrive(os.path.abspath(path))[0][:1].upper()
    if not re.fullmatch("[A-Z]", letter):
        return {}
    ps = shutil.which("powershell.exe") if wsl else _trusted_native_powershell_executable()
    data = {}
    if not wsl:
        try:
            root = letter + ":\\"
            serial, flags, max_len = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_ulong()
            if ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0,
                    ctypes.byref(serial), ctypes.byref(max_len), ctypes.byref(flags), None, 0):
                data["filesystem_serial"] = f"{serial.value:08x}"
        except (AttributeError, OSError):
            pass
    if not ps:
        return _clean_fields(data)
    script = (
        "$ErrorActionPreference='Stop'; "
        f"$p=Get-Partition -DriveLetter '{letter}'; $d=Get-Disk -Number $p.DiskNumber; "
        f"$fs=$null; try {{ $fs=(Get-CimInstance Win32_LogicalDisk -Filter \"DeviceID='{letter}:'\").VolumeSerialNumber }} catch {{}}; "
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "[pscustomobject]@{filesystem_serial=$fs; disk_serial=$d.SerialNumber; disk_unique_id=$d.UniqueId; "
        "partition_guid=$p.Guid; partition_offset=$p.Offset; partition_size=$p.Size} | ConvertTo-Json -Compress"
    )
    try:
        result = json.loads(_run([ps, "-NoProfile", "-NonInteractive", "-Command", script]))
        if isinstance(result, dict):
            fields = _clean_fields(result)
            if fields.get("filesystem_serial"):
                fields["filesystem_serial"] = fields["filesystem_serial"].replace("-", "").lower()
            data.update(fields)
    except (ValueError, TypeError):
        pass
    return _clean_fields(data)


def _linux_info(path):
    source = _run(["findmnt", "-n", "-o", "SOURCE", "-T", path])
    if not source.startswith("/dev/"):
        return {}
    source = source.split("[", 1)[0]
    try:
        rows = json.loads(_run(["lsblk", "-J", "-b", "-o",
            "NAME,TYPE,PKNAME,SERIAL,WWN,SIZE,PARTUUID,UUID,START", source]))["blockdevices"]
        part = rows[0]
        parent = part.get("pkname")
        disk = part
        if parent:
            disk = json.loads(_run(["lsblk", "-J", "-b", "-d", "-o",
                "NAME,SERIAL,WWN", "/dev/" + parent]))["blockdevices"][0]
        return _clean_fields({
            "disk_serial": disk.get("serial"), "disk_unique_id": disk.get("wwn"),
            "partition_guid": part.get("partuuid"), "filesystem_uuid": part.get("uuid"),
            "partition_start_sector": part.get("start"), "partition_size": part.get("size"),
        })
    except (KeyError, IndexError, ValueError, TypeError):
        return {}


def _mac_info(path):
    try:
        info = plistlib.loads(_run(["/usr/sbin/diskutil", "info", "-plist", path], binary=True))
        whole = info.get("ParentWholeDisk") or info.get("DeviceIdentifier")
        disk = plistlib.loads(_run(["/usr/sbin/diskutil", "info", "-plist", whole], binary=True)) if whole else {}
        return _clean_fields({
            "disk_serial": disk.get("SerialNumber"), "disk_unique_id": disk.get("DiskUUID"),
            "partition_guid": info.get("DiskUUID"), "filesystem_uuid": info.get("VolumeUUID"),
            "partition_offset": info.get("PartitionMapPartitionOffset"),
            "partition_size": info.get("TotalSize"),
        })
    except (ValueError, TypeError, OSError, plistlib.InvalidFileException):
        return {}


def capture_storage(path):
    """Best-effort stable hardware data; never report a drive number as a serial."""
    info = resolve_volume_label(path)
    base = info.volume_key or path
    data = {"label": normalize_volume_label(info.label), "mount": str(base)}
    if unc_root(path):
        return {**data, "kind": "network"}
    if os.name == "nt":
        details = _windows_info(path)
    elif _running_on_wsl() and _wsl_drive_letter_for_path(path):
        details = _windows_info(path, wsl=True)
    elif platform.system() == "Darwin":
        details = _mac_info(base)
    else:
        details = _linux_info(path)
    return _minimal_hardware({**data, **details, "kind": "local"})


def _path_key(path):
    return os.path.normcase(os.path.abspath(os.path.normpath(path)))


def _relative(path, root):
    try:
        if os.path.commonpath((_path_key(path), _path_key(root))) != _path_key(root):
            return None
        return os.path.relpath(path, root).replace(os.sep, "/")
    except (OSError, ValueError):
        return None


def _partition_relative(path, info):
    return _relative(path, info.get("mount") or path)


def _same_value(a, b, key):
    left, right = _hardware_value(a.get(key)).casefold(), _hardware_value(b.get(key)).casefold()
    return bool(left and left == right)


def _conflict(a, b):
    # Missing hardware data isn't a contradiction. Never accept a known changed
    # partition/filesystem (e.g. a clone, reformat, or different partition).
    a, b = _minimal_hardware(a), _minimal_hardware(b)
    if any(a.get(k) and b.get(k) and not _same_value(a, b, k) for k in (
        "disk_serial", "partition_guid", "filesystem_uuid", "filesystem_serial",
    )):
        return True
    if not _same_value(a, b, "disk_serial") and a.get("disk_unique_id") and b.get("disk_unique_id"):
        if not _same_value(a, b, "disk_unique_id"):
            return True
    if not _same_value(a, b, "partition_guid"):
        return any(a.get(k) and b.get(k) and not _same_value(a, b, k)
                   for k in ("partition_offset", "partition_start_sector", "partition_size"))
    return False


def _strong_partition_match(a, b):
    if _conflict(a, b):
        return False
    hardware = _same_value(a, b, "disk_serial") or _same_value(a, b, "disk_unique_id")
    partition = _same_value(a, b, "partition_guid") or (
        (_same_value(a, b, "partition_offset") or _same_value(a, b, "partition_start_sector"))
        and _same_value(a, b, "partition_size"))
    return hardware and partition


def read_marker(root):
    file = os.path.join(root, MARKER)
    try:
        if os.path.islink(file):
            raise StorageIdentityError("Storage identification file is a link; refusing to use it.")
        with open(file, encoding="utf-8") as src:
            data = json.load(src)
    except FileNotFoundError:
        return ""
    except PermissionError:
        return ""
    except (OSError, ValueError) as exc:
        raise StorageIdentityError(f"Cannot read storage identification file in {root}.") from exc
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise StorageIdentityError(f"Invalid storage identification file in {root}.")
    return _uuid(data.get("root_id"))


def _create_marker(root, root_id, *, replace=False):
    path = os.path.join(root, MARKER)
    try:
        if replace:
            if os.path.islink(path):
                raise StorageIdentityError("Cannot replace a linked identification file.")
            _atomic_json(path, {"schema": SCHEMA, "root_id": root_id})
        else:
            with open(path, "x", encoding="utf-8") as out:
                json.dump({"schema": SCHEMA, "root_id": root_id}, out)
                out.flush()
                os.fsync(out.fileno())
        return True
    except FileExistsError:
        if read_marker(root) == root_id:
            return True
        raise StorageIdentityError("Another storage identification file appeared; please retry.")
    except OSError:
        return False


def _find_marker(path, mount):
    root = os.path.abspath(path)
    if not os.path.isdir(root):
        root = os.path.dirname(root)
    while True:
        ident = read_marker(root)
        if ident:
            return root, ident
        if _path_key(root) == _path_key(mount):
            return "", ""
        parent = os.path.dirname(root)
        if parent == root or _relative(parent, mount) is None:
            return "", ""
        root = parent


def _root_record(roots, name):
    return next(((key, item) for key, item in roots.items()
                 if item["name"].casefold() == str(name).casefold()), ("", None))


def _verified(item, root, info, marker_id, root_id):
    if _conflict(item.get("hardware", {}), info):
        return False
    if marker_id:
        return marker_id == root_id
    return (not item.get("marker_required", False)
            and _strong_partition_match(item.get("hardware", {}), info)
            and _path_key(os.path.join(info.get("mount") or root, item.get("partition_relative") or ".")) == _path_key(root))


def resolve_root(home, path, *, register=False, legacy_name=None, replacement_id="", separate=False, collection_id="", _info=None, suggested_name=""):
    """Locate or register a managed root. Explicit replacement never merges rows."""
    path = os.path.abspath(os.path.normpath(path))
    if not os.path.isdir(path):
        raise StorageIdentityError(f"Storage folder is not accessible: {path}")
    roots = load_registry(home)
    if (register or replacement_id) and not _journal_state(_journal_path(home), _signature(_journal_path(home)))[2]:
        _legacy_operation_records(home)  # validate both legacy inputs before touching markers
    info = _minimal_hardware(capture_storage(path) if _info is None else _info)
    mount = info.get("mount") or path
    marked_root, marker = _find_marker(path, mount)
    marker_written = bool(marker)
    if not marker and not replacement_id:
        for key, item in roots.items():
            prior = item.get("path", "")
            if prior and _path_key(prior) != _path_key(path) and _relative(prior, path) is not None and os.path.isdir(prior):
                if read_marker(prior) == key:
                    raise StorageIdentityError(f'Folder {path} contains registered inventory [{item["name"]}] at {prior}. Select that inventory folder or a subfolder instead.')
    if replacement_id:
        if replacement_id not in roots:
            raise StorageIdentityError("Select an existing inventory in Manage Storage Identities.")
        if marker and marked_root != path:
            raise StorageIdentityError("Choose the registered root itself, not a folder inside another inventory.")
        if marker and marker != replacement_id and marker in roots:
            raise StorageIdentityError(f'Folder {path} belongs to [{roots[marker]["name"]}], not the selected inventory. Choose the correct folder or Register Backup Copy.')
        root, ident = path, replacement_id
        old = roots[ident]
        previous = old.get("path", "")
        if previous and _path_key(previous) != _path_key(root) and os.path.isdir(previous) and read_marker(previous) == ident:
            try:
                same = os.path.samefile(previous, root)
            except OSError:
                same = False
            if not same:
                raise StorageIdentityError(f'Inventory [{old["name"]}] is still connected at {previous}. Register {root} using Register Backup Copy instead.')
        marker_written = marker == ident or _create_marker(root, ident, replace=bool(marker))
        if not marker_written and not (not old.get("marker_required", False)
                                       and _strong_partition_match(old.get("hardware", {}), info)):
            raise StorageIdentityError(f'Replacing [{old["name"]}] at {root} requires a writable identification file.')
        old.setdefault("previous_locations", []).append({"path": old["path"], "hardware": old.get("hardware", {})})
    elif marker and not separate:
        root, ident = marked_root, marker
        old = roots.get(ident)
        if old:
            if not _verified(old, root, info, marker, ident):
                raise StorageIdentityError(f'Folder {root} may be a clone or replacement of [{old["name"]}]. Open Manage Storage Identities and choose Register Backup Copy, Register New, or Connect / Replace for the same collection.')
            # If both locations remain connected, the same UUID must not identify
            # two distinct directories (including clones on one disk).
            previous = old.get("path", "")
            if previous and _path_key(previous) != _path_key(root) and os.path.isdir(previous):
                try:
                    same = os.path.samefile(previous, root)
                except OSError:
                    same = False
                if not same and read_marker(previous) == ident:
                    raise StorageIdentityError(f'The same identification file for [{old["name"]}] exists on two connected folders: {previous} and {root}. Open Manage Storage Identities → Register Backup Copy or Register New.')
        elif not register:
            return None
    else:
        root = path
        ident = ""
        old = None
        if marker and separate and marker in roots and _path_key(roots[marker]["path"]) == _path_key(path) and not _conflict(roots[marker].get("hardware", {}), info):
            raise StorageIdentityError("This is already the registered inventory root." if not collection_id else "This is already the registered original folder. Choose the separate copy instead.")
        if marker and separate and marked_root != path:
            raise StorageIdentityError("Choose an unregistered inventory root, not a subfolder." if not collection_id else "Choose the copied inventory root itself.")
        if not marker:
            candidates = []
            for key, item in roots.items():
                rel = item.get("partition_relative")
                if item.get("marker_required", False) or rel is None or not _strong_partition_match(item.get("hardware", {}), info):
                    continue
                registered_root = os.path.normpath(os.path.join(mount, *rel.split("/")))
                if _relative(registered_root, mount) is None:
                    continue
                if _relative(root, registered_root) is not None:
                    candidates.append((key, item, registered_root))
                elif _relative(registered_root, root) is not None:
                    raise StorageIdentityError(f'Folder {root} contains registered inventory [{item["name"]}] at {registered_root}. Select that inventory folder instead.')
            if candidates:
                if separate:
                    raise StorageIdentityError("This folder is already registered or lies inside a registered inventory. Select an unregistered root.")
                candidates.sort(key=lambda x: len(_path_key(x[2])), reverse=True)
                if len(candidates) > 1 and _path_key(candidates[0][2]) == _path_key(candidates[1][2]):
                    raise StorageIdentityError("More than one inventory matches this storage. Use Manage Storage Identities.")
                ident, old, root = candidates[0]
                prior = old["path"]
                if _path_key(prior) != _path_key(root) and os.path.isdir(prior):
                    prior_info = _minimal_hardware(capture_storage(prior))
                    if _strong_partition_match(old.get("hardware", {}), prior_info) and _verified(old, prior, prior_info, "", ident) and not os.path.samefile(prior, root):
                        raise StorageIdentityError(f'Both {prior} and {root} match [{old["name"]}] without an identification file. Select the original inventory folder, or use Manage Storage Identities → Register Backup Copy.')
                if register:
                    marker_written = _create_marker(root, ident)
        if not ident:
            if not register:
                return None
            ident = str(uuid.uuid4())
            marker_written = _create_marker(root, ident, replace=bool(marker and separate))
            if not marker_written:
                if marker or not _strong_partition_match(info, info):
                    raise StorageIdentityError(f'Cannot identify read-only inventory folder {root} reliably. Choose a writable inventory folder or connect the drive locally.')
    if legacy_name is not None and old is not None and old["name"].casefold() != str(legacy_name).casefold():
        raise StorageIdentityError("This folder already has a different inventory name. Its existing inventory is preserved; select the original unregistered folder instead.")
    if not register and not replacement_id:
        return (ident, {**old, "path": root}) if old else None
    if old is None:
        # Register a new root without silently taking over any legacy label.
        all_names = {item["name"].casefold() for item in roots.values()}
        legacy_rows = read_bootlist_rows(home) + read_group_log_volume_rows(home)
        legacy_names = {str(row.get("Volume", "")).casefold() for row in legacy_rows}
        suggested = str(suggested_name or info.get("label") or os.path.basename(root.rstrip(os.sep)) or "Storage").replace("[", "(").replace("]", ")")
        prefix = storage_path_without_drive(root) or "/"
        if legacy_name is not None:
            name = str(legacy_name).strip()
            if not name or name.casefold() in all_names or name.casefold() not in legacy_names:
                raise StorageIdentityError("Select an unused historical inventory name.")
            if any(str(row.get("Volume", "")).casefold() == name.casefold()
                   and not path_is_same_or_under(row.get("Path", ""), prefix)
                   for row in legacy_rows):
                raise StorageIdentityError("Select a containing folder that covers all paths in the historical inventory.")
        else:
            name = suggested
            if name.casefold() in all_names | legacy_names:
                name += " ~" + ident[:8]
        old = {"name": name, "prefix": prefix, "collection_id": collection_id or ident,
               "created": _now(), "previous_locations": []}
    if old.get("path") and _path_key(old["path"]) != _path_key(root) and not replacement_id:
        old.setdefault("previous_locations", []).append({"path": old["path"], "hardware": old.get("hardware", {})})
    old["marker_required"] = marker_written
    if replacement_id or not old.get("generation"):
        old["generation"] = str(uuid.uuid4())
    same_partition = _strong_partition_match(old.get("hardware", {}), info)
    # Keep previously known hardware details when an enclosure or WSL hides them.
    old["hardware"] = _minimal_hardware(dict(info) if replacement_id else {**old.get("hardware", {}), **info})
    # Capture the physical partition separately; multiple registered roots on
    # the same partition share a volume ID when the OS provides enough evidence.
    if (replacement_id and not same_partition) or not old.get("volume_id"):
        old["volume_id"] = next((item.get("volume_id") for key, item in roots.items()
                                if key != ident and item.get("volume_id")
                                and _strong_partition_match(item.get("hardware", {}), info)), None) or str(uuid.uuid4())
    old["path"] = root
    old["partition_relative"] = _partition_relative(root, info)
    old["last_seen"] = _now()
    if collection_id:
        old["collection_id"] = collection_id
    roots[ident] = old
    save_registry(home, roots)
    return ident, old


def register_inventory_root(home, path, confirm_legacy=None, suggested_name=""):
    info = capture_storage(path)
    result = resolve_root(home, path, _info=info)
    if result:
        return resolve_root(home, path, register=True, _info=info, suggested_name=suggested_name)
    label = info.get("label", "")
    rows = read_bootlist_rows(home) + read_group_log_volume_rows(home)
    old = [row for row in rows if label and str(row.get("Volume", "")).casefold() == label.casefold()]
    prefix = storage_path_without_drive(path)
    roots = load_registry(home)
    if (old and not _root_record(roots, label)[1]
            and all(path_is_same_or_under(row.get("Path", ""), prefix) for row in old)
            and callable(confirm_legacy)
            and confirm_legacy(f"Connect {path} to the existing inventory [{label}]? "
                               "Choose Yes only if this is the same collection. No creates a separate inventory and preserves the old one.") is True):
        return resolve_root(home, path, register=True, legacy_name=label, _info=info)
    return resolve_root(home, path, register=True, _info=info, suggested_name=suggested_name)


@lru_cache(maxsize=16)
def _current_roots(home, _journal_signature):
    return load_registry(home)


def _read_roots(home):
    path = _journal_path(home)
    signature = _signature(path)
    current, _archived, migrated = _journal_state(path, signature)
    if current and migrated:
        return _current_roots(home, signature)
    return load_registry(home)


def registered_entry(home, name):
    item = _root_record(_read_roots(home), name)[1]
    return copy.deepcopy(item) if item is not None else None


def stored_path(home, name, path, *, entry=None):
    item = entry if entry is not None else registered_entry(home, name)
    if item is None:
        return storage_path_without_drive(path)
    relative = _relative(path, item["path"])
    if relative is None:
        return storage_path_without_drive(path)
    return posixpath.normpath(posixpath.join(item["prefix"], relative))


def registered_name_for_path(home, path):
    probe = path if os.path.isdir(path) else os.path.dirname(path)
    result = resolve_root(home, probe)
    return result[1]["name"] if result else ""


def verified_roots(home, mounted=()):
    """Resolve registry entries at their current or relocated mounts, read-only."""
    roots = load_registry(home)
    found = {}
    for ident, item in roots.items():
        candidates = [item["path"]]
        rel = item.get("partition_relative")
        if rel is not None:
            candidates += [os.path.join(base, *rel.split("/")) for base in mounted]
        matches = []
        for candidate in dict.fromkeys(candidates):
            try:
                if not os.path.isdir(candidate):
                    continue
                marker = read_marker(candidate)
                if marker and marker != ident:
                    continue
                if not marker and not _strong_partition_match(item.get("hardware", {}), item.get("hardware", {})):
                    continue
                info = capture_storage(candidate)
                if _verified(item, candidate, info, marker, ident):
                    if not any(os.path.samefile(candidate, match) for match in matches):
                        matches.append(candidate)
            except (StorageIdentityError, OSError):
                continue
        found[item["name"].casefold()] = (item, matches[0] if len(matches) == 1 else "")
    return found


def physical_path(item, actual_root, stored):
    # Canonical stored paths are based on the initial root, not current mount.
    prefix = normalize_path_for_compare(item["prefix"])
    value = normalize_path_for_compare(stored)
    if not actual_root or not prefix or not value or not path_is_same_or_under(value, prefix):
        return ""
    if ".." in str(stored).replace("\\", "/").split("/") or "\x00" in str(stored):
        return ""
    from tlo_bootlist_volume_policy import _strip_storage_root_for_compare
    original = posixpath.normpath(_strip_storage_root_for_compare(stored))
    relative = "/".join(original.strip("/").split("/")[len(prefix.strip("/").split("/")) if prefix.strip("/") else 0:]) or "."
    candidate = os.path.normpath(os.path.join(actual_root, *relative.split("/")))
    if _relative(os.path.realpath(candidate), os.path.realpath(actual_root)) is None:
        return ""
    return candidate


def storage_name_and_path(home, path):
    """Use a registered root when available; retain legacy path format otherwise."""
    from tlo_bootlist_volume_policy import os_volume_label_for_path
    roots = load_registry(home)
    if not roots:
        return os_volume_label_for_path(path), path
    result = resolve_root(home, path if os.path.isdir(path) else os.path.dirname(path))
    if result:
        _ident, item = result
        relative = _relative(path, item["path"])
        if relative is not None:
            return item["name"], posixpath.normpath(posixpath.join(item["prefix"], relative))
    label = os_volume_label_for_path(path)
    if registered_entry(home, label) or (label and any(
            str(item.get("hardware", {}).get("label", "")).casefold() == label.casefold()
            for item in roots.values())):
        raise StorageIdentityError(f'Folder {path} is not the registered inventory [{label}]. Open Manage Storage Identities → Connect / Replace or Register Backup Copy.')
    return label, path


def folder_operation_roots(home, source, destination):
    """Identify registered endpoints of a logged folder operation, without probing disks per show."""
    roots = _read_roots(home)
    result = []
    for path in (source, destination):
        matches = [(ident, item) for ident, item in roots.items()
                   if _relative(path, item["path"]) is not None]
        if matches:
            ident, item = max(matches, key=lambda pair: len(pair[1]["path"]))
            result.append([ident, item["volume_id"], item.get("generation", ident)])
        else:
            result.append(None)
    return result


def folder_operation_key(line):
    match = re.fullmatch(r"(RENAME_COMPLIANTLY|TAG_COPY(?:_DELETE_(?:MOVE|COPY))?):\s+(.+?)\s+->\s+(.+)", line.strip(), re.I)
    if not match:
        return None
    code, source, destination = match.groups()
    return code.upper(), _path_key(source), _path_key(destination)


def operation_evidence_key(line):
    record = _decode(line, OPERATION_PREFIX)
    return record["code"], record["source"], record["destination"]


def folder_operation_identity_line(home, line):
    """Encode per-operation evidence adjacent to the operation in its tag log."""
    completed = line.startswith("TAG_COPY_COMPLETE: ")
    key = folder_operation_key(line.replace("TAG_COPY_COMPLETE: ", "TAG_COPY: ", 1) if completed else line)
    if not key:
        return ""
    code, source, destination = key
    ids = folder_operation_roots(home, source, destination)
    evidence = {"code": code, "source": source, "destination": destination, "identities": ids}
    evidence["completed_ns" if completed else "recorded_ns"] = time.time_ns()
    if completed:
        from tlo_reverse_folders import copy_completion_manifest
        try:
            # Preserve exact music/setlist bytes; do not rely on mutable timestamps.
            evidence["copy_manifest"] = copy_completion_manifest(destination)
        except OSError:
            # The copy itself succeeded. Without a manifest it is not eligible
            # for automatic removal. No completion evidence is fabricated.
            return ""
    return _encode(OPERATION_PREFIX, evidence)


def record_folder_operation(home, line):
    """Compatibility entry point for operation records outside a token logger."""
    evidence = folder_operation_identity_line(home, line)
    if evidence:
        _append_journal(home, [evidence])


def _operation_evidence(home, extra_path=""):
    records = {}
    path = _journal_path(home)
    _roots, _archived, migrated = _journal_state(path, _signature(path))
    candidates = [_journal_path(home)] + [p for p in _token_logs(home)
        if os.path.basename(p).startswith(("tag", "tags"))]
    if extra_path:
        candidates.append(extra_path)
    def add(value):
        value = _validated_operation(value)
        key = (value["code"], value["source"], value["destination"])
        ids = value["identities"]
        bucket = records.setdefault(key, [])
        if ids not in bucket:
            bucket.append(ids)
    for candidate in dict.fromkeys(candidates):
        if os.path.isfile(candidate):
            with open(candidate, encoding="utf-8", errors="surrogateescape") as src:
                for line in src:
                    if line.startswith(OPERATION_PREFIX):
                        try:
                            add(_decode(line, OPERATION_PREFIX))
                        except StorageIdentityError:
                            # Malformed evidence must not authorize an operation.
                            # Preserve a fail-closed marker for an identifiable key.
                            try:
                                value = json.loads(line[len(OPERATION_PREFIX):])
                                if isinstance(value, dict):
                                    key = (value.get("code"), value.get("source"), value.get("destination"))
                                    if all(isinstance(v, str) for v in key):
                                        records.setdefault(key, []).append("invalid")
                            except (ValueError, TypeError):
                                pass
    if not migrated:
        for record in _legacy_operation_records(home):
            add(record)
    return records


def _historical_observation(evidence_path, endpoint, entry, operation_key, verified):
    """Use only historical observations associated with the selected log."""
    if not evidence_path or not os.path.isfile(evidence_path):
        return "missing"
    try:
        created = datetime.fromisoformat(entry["created"])
    except (KeyError, ValueError, TypeError):
        return "missing"
    cache_key = ("pre-registration-observations", evidence_path)
    if cache_key not in verified:
        observations, recorded = [], {}
        with open(evidence_path, encoding="utf-8", errors="surrogateescape") as src:
            for line in src:
                try:
                    if line.startswith(OBSERVATION_PREFIX):
                        value = _decode(line, OBSERVATION_PREFIX)
                        observations.append((value["scope"], value["hardware"], datetime.fromisoformat(value["last_seen"])))
                    elif line.startswith(OPERATION_PREFIX):
                        value = _validated_operation(_decode(line, OPERATION_PREFIX))
                        if "recorded_ns" in value:
                            k = (value["code"], value["source"], value["destination"])
                            recorded.setdefault(k, set()).add(value["recorded_ns"])
                except (StorageIdentityError, KeyError, ValueError, TypeError, AttributeError):
                    continue
        verified[cache_key] = observations, recorded
    observations, recorded = verified[cache_key]
    timestamps = recorded.get(operation_key, set())
    if any(stamp >= int(created.timestamp() * 1_000_000_000) for stamp in timestamps):
        # A timestamped operation after registration cannot be pre-registration
        # evidence. Do not allow confirmation to override this contradiction.
        return "contradiction"
    found = False
    for scope, hardware, observed in observations:
        try:
            mount = hardware.get("mount") or scope
            if (_relative(endpoint, mount) is None or _relative(scope, mount) is None
                    or observed >= created):
                continue
            if timestamps and any(int(observed.timestamp() * 1_000_000_000) > stamp for stamp in timestamps):
                continue
            if _conflict(hardware, entry.get("hardware", {})):
                return "contradiction"
            # A matching disk observed in an unrelated branch cannot authenticate
            # the affected folder. Such cases need separate confirmation.
            if _relative(endpoint, scope) is not None and _strong_partition_match(hardware, entry.get("hardware", {})):
                found = True
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    return "match" if found else "missing"


def check_folder_operation(home, code, source, destination, verified, evidence_path="", confirm_unrecorded=None):
    """Verify recorded identities and allow proven pre-registration history."""
    roots = folder_operation_roots(home, source, destination)
    key = ("storage-operation-evidence", os.path.abspath(home), evidence_path)
    if key not in verified:
        verified[key] = _operation_evidence(home, evidence_path)
    operation_key = (code.upper(), _path_key(source), _path_key(destination))
    evidence = verified[key].get(operation_key, [])
    def reject(reason):
        verified["operation-conflict-reason"] = reason
        return False
    verified.pop("operation-conflict-reason", None)
    if not evidence and not any(roots):
        return True
    if len(evidence) > 1 or (evidence and evidence[0] == "invalid"):
        return reject("Storage history is ambiguous or malformed")
    previous = evidence[0] if evidence else [None, None]
    unverified = []
    for endpoint, old, root in zip((source, destination), previous, roots):
        if old is not None and old != root:
            return reject("Recorded inventory identity differs from the connected inventory")
        if not root:
            continue
        ident, _volume_id, _generation = root
        entry = load_registry(home).get(ident)
        if not entry:
            return reject(f"Inventory registration missing for {endpoint}")
        if ident not in verified:
            probe = resolve_root(home, entry["path"])
            verified[ident] = bool(probe and probe[0] == ident)
        if not verified[ident]:
            return reject(f"Cannot verify connected inventory [{entry['name']}] at {entry['path']}")
        marker = read_marker(entry["path"])
        if (marker or entry.get("marker_required")) and marker != ident:
            return reject(f"Identification file for [{entry['name']}] does not match at {entry['path']}")
        if _relative(os.path.realpath(endpoint), os.path.realpath(entry["path"])) is None:
            return reject(f"Folder escapes inventory [{entry['name']}]: {endpoint}")
        if old is None:
            observation = _historical_observation(evidence_path, endpoint, entry, operation_key, verified)
            if observation == "contradiction":
                return reject(f"Historical drive/partition evidence contradicts [{entry['name']}] at {endpoint}")
            if observation != "match":
                unverified.append(f"[{entry['name']}] {endpoint}")
    if unverified:
        reason = ("No historical storage identity was recorded (possibly before registration); drive/partition evidence is missing for "
                  + "; ".join(unverified))
        if not callable(confirm_unrecorded) or confirm_unrecorded(reason + f"\n\nOriginal: {source}\nDestination: {destination}\nConfirm only if these are the original folders on the same collection.") is not True:
            return reject(reason + ". Verify the folders and explicitly confirm unrecorded storage before retrying")
    return True
