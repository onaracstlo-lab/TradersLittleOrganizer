from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION
from tlo_diagnostics import debug_suppressed_exception
import os
import re
import shutil

from console_output_lib import console_print
from logging_lib import truncate_logs_for_tokens, prune_logs_for_tokens_and_paths
from tlo_volume_label import resolve_volume_label
from tlo_unc import is_unc_path, unc_label
from tlo_path_inputs import _file_uri_to_path
from tlo_bootlist_volume_policy import (
    read_group_log_volume_rows,
    paths_related,
    path_is_same_or_under,
    read_bootlist_rows,
    normalize_path_for_compare,
    normalize_volume_action,
    normalize_volume_label,
    parse_volume_path_value,
    volume_display_name,
    volume_key,
)


def _running_on_windows():
    return os.name == "nt"


def _running_on_wsl():
    if _running_on_windows():
        return False

    try:
        with open("/proc/version", "r", encoding="utf-8") as infile:
            version_text = infile.read().lower()
        return "microsoft" in version_text or "wsl" in version_text
    except OSError:
        return False


def _is_windows_drive_path(path_text):
    return bool(re.match(r"^[A-Za-z]:([\\/].*)?$", path_text))


def _is_linux_path(path_text):
    return path_text.startswith("/")


def _is_wsl_mount_path(path_text):
    return bool(re.match(r"^/mnt/[A-Za-z]($|/)", path_text.replace("\\", "/")))


def _windows_to_wsl_path(path_text):
    drive_letter = path_text[0].lower()
    remainder = path_text[2:]
    remainder = remainder.replace("\\", "/").lstrip("/")

    if remainder:
        return f"/mnt/{drive_letter}/{remainder}"
    return f"/mnt/{drive_letter}"


def _wsl_to_windows_path(path_text):
    normalized = path_text.replace("\\", "/")
    match = re.match(r"^/mnt/([A-Za-z])(?:/(.*))?$", normalized)
    if not match:
        return path_text
    drive = match.group(1).upper()
    remainder = (match.group(2) or "").replace("/", "\\")
    if remainder:
        return f"{drive}:\\{remainder}"
    return f"{drive}:\\"


def _windows_drive_path_has_nonroot_remainder(path_text):
    match = re.match(r"^[A-Za-z]:([\\/].*)?$", path_text or "")
    if not match:
        return False
    remainder = (match.group(1) or "").replace("\\", "/").strip("/")
    return bool(remainder)


def _is_wsl_drive_root(path_text):
    return bool(re.fullmatch(r"/mnt/[A-Za-z]/?", str(path_text or "").replace("\\", "/")))


def _normalize_input_path(path_text):
    original_path_text = path_text
    path_text = _file_uri_to_path(path_text).strip()

    if not path_text:
        return path_text

    if _running_on_windows():
        if _is_wsl_mount_path(path_text):
            return _wsl_to_windows_path(path_text)
        if path_text.replace("/", "\\").startswith("\\\\"):
            if not is_unc_path(path_text):
                raise ValueError(f"Invalid UNC share path for Windows: {path_text}")
            return os.path.normpath(path_text.replace("/", "\\"))
        if not _is_windows_drive_path(path_text):
            raise ValueError(f"Invalid path format for Windows: {path_text}")

        if len(path_text) == 2 and path_text[1] == ":" and path_text[0].isalpha():
            return path_text + "\\"

        return path_text

    if path_text.replace("/", "\\").startswith("\\\\"):
        raise ValueError("UNC shares must be accessed on Windows; mount the share and supply its local mount path on Linux/WSL.")
    if _is_windows_drive_path(path_text):
        normalized = _windows_to_wsl_path(path_text)
        if _windows_drive_path_has_nonroot_remainder(original_path_text) and _is_wsl_drive_root(normalized):
            raise ValueError(
                f"Windows search path was reduced to the drive root while normalizing: {original_path_text}. "
                "Quote the path or use forward slashes so the full directory is preserved."
            )
        return normalized

    if _is_linux_path(path_text):
        return path_text

    return path_text


def _strip_optional_quotes(text):
    text = text.strip()

    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return text[1:-1]

    return text


_PATH_DIRECTIVE_RE = re.compile(r"(?<!\S)(--/slam|--/copy-delete|--/copy)(?=\s|$)", re.IGNORECASE)


def _split_path_and_directives(line_text):
    """Parse one inventory-control entry.

    The physical path must come first.  Optional directives may follow in any
    order: --/slam, --/copy, and --/copy-delete.  Directive values run
    until the next directive marker or the end of the line, so paths and artist
    names may contain spaces without additional quoting.
    """
    text = str(line_text or "").strip()
    matches = list(_PATH_DIRECTIVE_RE.finditer(text))
    if not matches:
        return _strip_optional_quotes(text), "", "", ""

    path_part = text[:matches[0].start()].strip()
    values = {"slam": "", "copy": "", "copy_delete": ""}
    seen = {}

    for index, match in enumerate(matches):
        marker = match.group(1).lower()
        value_start = match.end()
        value_end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        value = _strip_optional_quotes(text[value_start:value_end].strip())
        if not value:
            raise ValueError(f"Missing value for {match.group(1)} directive in inventory line: {line_text}")
        if marker.endswith("/slam"):
            key = "slam"
        elif marker == "--/copy":
            key = "copy"
        elif marker == "--/copy-delete":
            key = "copy_delete"
        else:
            raise ValueError(f"Unrecognized inventory directive {match.group(1)} in line: {line_text}")
        if key in seen:
            raise ValueError(f"Duplicate {match.group(1)} directive in inventory line: {line_text}")
        seen[key] = match.group(1)
        values[key] = value

    if values["copy"] and values["copy_delete"]:
        raise ValueError("--/copy and --/copy-delete are mutually exclusive on one inventory-control entry")

    return _strip_optional_quotes(path_part), values["slam"], values["copy"], values["copy_delete"]


def _split_path_and_string(line_text):
    path_part, slam_value, _copy_value, _copy_delete_value = _split_path_and_directives(line_text)
    return path_part, slam_value


def _has_bracketed_volume_prefix(path_text):
    raw = _strip_optional_quotes(str(path_text or "")).lstrip()
    return bool(re.match(r"^\[[^\]]*\]", raw))


def _split_optional_volume_prefix(path_text):
    """Return (volume_label, physical_path_text) from an optional [volume]path.

    The [volume] prefix is user supplied and is not part of the physical path.
    Missing prefixes are resolved later to the operating-system volume label.
    An explicit [] prefix remains an explicit blank visible volume.
    """
    raw = _strip_optional_quotes(path_text)
    volume_label, physical_path = parse_volume_path_value(raw)
    physical_path = _strip_optional_quotes(physical_path)
    return normalize_volume_label(volume_label), physical_path


def _is_comment_line(line_text):
    """Return True for supported whole-line comments in an inventory-control text file."""
    cleaned = str(line_text or "").lstrip("\ufeff").strip()
    lowered = cleaned.lower()
    return cleaned.startswith("#") or lowered == "rem" or lowered.startswith("rem ")


def _check_access(normalized_path):
    try:
        entries = os.listdir(normalized_path)
    except FileNotFoundError:
        return False, f"path does not exist: {normalized_path}"
    except NotADirectoryError:
        return False, f"path is not a directory: {normalized_path}"
    except (OSError, PermissionError) as exc:
        return False, f"directory access check failed for {normalized_path}: {exc}"

    if not entries:
        return False, f"path is empty: {normalized_path}"

    return True, ""


def _normalize_copy_destination(raw_destination, directive_name):
    destination = _strip_optional_quotes(str(raw_destination or "").strip())
    if not destination:
        return ""
    normalized = _normalize_input_path(destination)
    if not os.path.isabs(normalized) or not os.path.isdir(normalized):
        raise ValueError(f"{directive_name} destination must be an existing fully qualified directory path: {raw_destination}")
    return os.path.normpath(normalized)


def _path_is_same_or_under(child_path, parent_path):
    child = _canonical_search_path(child_path)
    parent = _canonical_search_path(parent_path)
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:
        return False


def _paths_on_same_filesystem(path_a, path_b):
    try:
        return os.stat(path_a).st_dev == os.stat(path_b).st_dev
    except OSError:
        return False


def _folder_size_bytes(root_path):
    total = 0
    stack = [root_path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _format_bytes(num_bytes):
    value = float(max(0, int(num_bytes or 0)))
    units = ["bytes", "KB", "MB", "GB", "TB", "PB"]
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            if unit == "bytes":
                return f"{int(value)} {unit}"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{int(value)} bytes"


def _effective_copy_directive_for_item(config, path_name, copy_mode, copy_destination):
    global_copy_delete = str(getattr(config, "tag_copy_and_delete_path", "") or "").strip()
    if global_copy_delete:
        return "copy-delete", os.path.normpath(global_copy_delete), "Tag Copy and Delete Path override"

    mode = str(copy_mode or "").strip().lower()
    destination = str(copy_destination or "").strip()
    if mode and destination:
        return mode, os.path.normpath(destination), f"per-path --${mode}"

    if bool(getattr(config, "tag_copy_during_inventory", False)) and str(getattr(config, "tag_copy_destination", "") or "").strip():
        return "copy", os.path.normpath(str(getattr(config, "tag_copy_destination", "") or "").strip()), "Tag Copy destination"

    return "", "", ""


def _collect_copy_capacity_requirements(config, accessible_items):
    requirements = {}
    size_cache = {}
    for item in accessible_items:
        path_name, _slam_value, _volume_label, _physical_key = item[:4]
        copy_mode = item[4] if len(item) > 4 else ""
        copy_destination = item[5] if len(item) > 5 else ""
        effective_mode, destination, source_label = _effective_copy_directive_for_item(config, path_name, copy_mode, copy_destination)
        if not effective_mode or not destination:
            continue
        if os.path.normcase(os.path.normpath(path_name)) == os.path.normcase(os.path.normpath(destination)) or _path_is_same_or_under(destination, path_name):
            raise ValueError(f"Copy destination must not be the source folder or a child of it: source={path_name} destination={destination}")
        # Copy/Delete on the same filesystem is a directory rename/move. It does
        # not create a second tree, so do not walk the source to total file sizes
        # and do not include it in destination-capacity requirements. Ordinary
        # Tag Copy always creates a second tree, and cross-filesystem Copy/Delete
        # copies before deleting, so both still require a full source-size check.
        if effective_mode == "copy-delete" and _paths_on_same_filesystem(path_name, destination):
            continue
        if path_name not in size_cache:
            size_cache[path_name] = _folder_size_bytes(path_name)
        source_size = size_cache[path_name]
        entry = requirements.setdefault(os.path.normpath(destination), {"required": 0, "sources": [], "modes": set()})
        entry["required"] += source_size
        entry["sources"].append({
            "path": path_name,
            "size": source_size,
            "required": source_size,
            "mode": effective_mode,
            "source_label": source_label,
        })
        entry["modes"].add(effective_mode)
    return requirements


def _copy_capacity_check_requested(config, accessible_items):
    if str(getattr(config, "tag_copy_and_delete_path", "") or "").strip():
        return bool(accessible_items)
    if bool(getattr(config, "tag_copy_during_inventory", False)) and str(getattr(config, "tag_copy_destination", "") or "").strip():
        return bool(accessible_items)
    for item in accessible_items:
        copy_mode = item[4] if len(item) > 4 else ""
        copy_destination = item[5] if len(item) > 5 else ""
        if str(copy_mode or "").strip() and str(copy_destination or "").strip():
            return True
    return False


def _validate_copy_destination_capacity(config, accessible_items):
    if not _copy_capacity_check_requested(config, accessible_items):
        return
    requirements = _collect_copy_capacity_requirements(config, accessible_items)
    if not requirements:
        # Every requested transfer is a same-filesystem Copy/Delete move. No
        # source-size walk or destination-capacity comparison is necessary.
        return
    console_print(
        config,
        "Note: checking source folder sizes before checking whether copy destinations and cross-filesystem copy/delete destinations have enough capacity. Large source trees may take a while to total.",
    )
    problems = []
    for destination, detail in requirements.items():
        try:
            free_bytes = shutil.disk_usage(destination).free
        except OSError as exc:
            raise ValueError(f"Unable to check free space for copy destination {destination}: {exc}") from exc
        required = int(detail.get("required", 0) or 0)
        if required > free_bytes:
            problems.append((destination, required, free_bytes, detail.get("sources", [])))

    if not problems:
        if requirements:
            for destination, detail in requirements.items():
                console_print(
                    config,
                    f"Copy destination capacity check passed: {destination} | required {_format_bytes(detail.get('required', 0))}",
                )
        return

    lines = ["Copy destination capacity check failed."]
    for destination, required, free_bytes, sources in problems:
        lines.append("")
        lines.append(f"Destination: {destination}")
        lines.append(f"Required additional space: {_format_bytes(required)}")
        lines.append(f"Available space: {_format_bytes(free_bytes)}")
        lines.append(f"Additional space needed: {_format_bytes(required - free_bytes)}")
        lines.append("Source(s):")
        for source in sources:
            lines.append(
                f"  {source['path']} | source size {_format_bytes(source['size'])} | "
                f"space needed {_format_bytes(source['required'])} | {source['mode']}"
            )
    message = "\n".join(lines)
    callback = getattr(config, "capacity_alert_callback", None)
    if callable(callback):
        try:
            callback(message)
        except Exception as exc:  # noqa: BLE001 - best-effort boundary
            debug_suppressed_exception(__name__, exc)
    raise ValueError(message)


def _parse_inventory_file(file_path):
    parsed_items = []

    with open(file_path, "r", encoding="utf-8-sig") as infile:
        for line_number, raw_line in enumerate(infile, start=1):
            line = raw_line.rstrip("\r\n")
            stripped = line.strip()

            if not stripped or _is_comment_line(line):
                continue

            raw_path_entry, assoc_value, copy_value, copy_delete_value = _split_path_and_directives(stripped)
            volume_label, raw_path = _split_optional_volume_prefix(raw_path_entry)

            if not raw_path:
                raise ValueError(
                    f"Missing path in inventory file at line {line_number}: {file_path}"
                )

            normalized_path = _normalize_input_path(raw_path)
            copy_mode = ""
            copy_destination = ""
            if copy_value:
                copy_mode = "copy"
                copy_destination = _normalize_copy_destination(copy_value, "--/copy")
            elif copy_delete_value:
                copy_mode = "copy-delete"
                copy_destination = _normalize_copy_destination(copy_delete_value, "--/copy-delete")
            if copy_mode and copy_destination:
                parsed_items.append((raw_path_entry, normalized_path, assoc_value, volume_label, copy_mode, copy_destination))
            else:
                parsed_items.append((raw_path_entry, normalized_path, assoc_value, volume_label))

    return parsed_items


def split_search_path_entries(value):
    """Split Path(s) entries on semicolons outside quoted strings.

    This is the shared parser for every GUI field that promises the main
    Path(s) semicolon/quoting rules. Build 476 restored semicolon-separated
    entries in the single-line GUI field. Build 478 treats commas and
    apostrophes as ordinary path/directive characters. Matching double quotes
    remain accepted around entries or values, but are optional. Single quotes
    are always ordinary input text, so names such as ``Tito Puente's`` cannot
    create an unmatched-quote error.
    """
    text = str(value or "").strip()
    if not text:
        return []

    entries = []
    current = []
    quote = ""
    for char in text:
        if char == '"':
            if not quote:
                quote = char
            elif quote == char:
                quote = ""
            current.append(char)
            continue

        if char == ";" and not quote:
            entry = "".join(current).strip()
            if entry:
                entries.append(entry)
            current = []
            continue

        current.append(char)

    if quote:
        raise ValueError("Search Path contains an unmatched quote.")

    entry = "".join(current).strip()
    if entry:
        entries.append(entry)
    return entries


# Backward-compatible private name used by older callers/tests.
def _split_search_path_entries(value):
    return split_search_path_entries(value)


def _looks_like_text_control_path(path_text):
    return str(path_text or "").strip().lower().endswith(".txt")


def parse_search_path_input(
    search_path_text,
    *,
    slam_override="",
    copy_override="",
    copy_delete_override="",
):
    """Parse the required Search Path input into inventory candidate tuples.

    The Path(s) value may contain multiple semicolon-separated direct entries.
    Each direct entry uses the same grammar as one line of the former
    TLOHome/toBeInventoried.txt input: optional [Volume] prefix followed by a
    path and optional --/slam / --/copy / --/copy-delete directives.

    A Search Path entry whose physical path ends in .txt is instead treated as
    an inventory-control text file. That file may have any name and is parsed
    exactly like the former toBeInventoried.txt input file. Global CLI/GUI
    per-path directive fields are intentionally rejected when a .txt control
    file is present because the file itself can contain multiple independent
    directives.
    """
    entries = _split_search_path_entries(search_path_text)
    if not entries:
        raise ValueError("Search Path is required.")

    global_slam = _strip_optional_quotes(str(slam_override or "").strip())
    global_copy = _strip_optional_quotes(str(copy_override or "").strip())
    global_copy_delete = _strip_optional_quotes(str(copy_delete_override or "").strip())
    if global_copy and global_copy_delete:
        raise ValueError("--/copy and --/copy-delete are mutually exclusive for Search Path.")

    parsed_items = []
    text_control_files = []

    for entry_number, raw_entry in enumerate(entries, start=1):
        raw_path_entry, inline_slam, inline_copy, inline_copy_delete = _split_path_and_directives(raw_entry)
        volume_label, raw_path = _split_optional_volume_prefix(raw_path_entry)
        if not raw_path:
            raise ValueError(f"Missing path in Search Path entry {entry_number}: {raw_entry}")

        normalized_path = _normalize_input_path(raw_path)
        is_text_control = _looks_like_text_control_path(raw_path)
        if is_text_control:
            if volume_label:
                raise ValueError(
                    f"A .txt Search Path entry is a control file and cannot have a [Volume] prefix: {raw_entry}"
                )
            if inline_slam or inline_copy or inline_copy_delete:
                raise ValueError(
                    f"Directives cannot be attached to a .txt Search Path control file; put them inside the file: {raw_entry}"
                )
            if not os.path.isfile(normalized_path):
                raise FileNotFoundError(f"Search Path control file not found: {normalized_path}")
            text_control_files.append(normalized_path)
            file_items = _parse_inventory_file(normalized_path)
            if not file_items:
                raise ValueError(f"Search Path control file contains no usable paths: {normalized_path}")
            parsed_items.extend(file_items)
            continue

        if inline_slam and global_slam:
            raise ValueError(
                f"Search Path entry {entry_number} contains --/slam while the separate Slam field/--/slam is also set."
            )
        if (inline_copy or inline_copy_delete) and (global_copy or global_copy_delete):
            raise ValueError(
                f"Search Path entry {entry_number} contains a copy directive while a separate --/copy/--/copy-delete option is also set."
            )

        slam_value = inline_slam or global_slam
        copy_value = inline_copy or global_copy
        copy_delete_value = inline_copy_delete or global_copy_delete
        if copy_value and copy_delete_value:
            raise ValueError(f"--/copy and --/copy-delete are mutually exclusive in Search Path entry {entry_number}.")

        copy_mode = ""
        copy_destination = ""
        if copy_value:
            copy_mode = "copy"
            copy_destination = _normalize_copy_destination(copy_value, "--/copy")
        elif copy_delete_value:
            copy_mode = "copy-delete"
            copy_destination = _normalize_copy_destination(copy_delete_value, "--/copy-delete")

        if copy_mode and copy_destination:
            parsed_items.append(
                (raw_path_entry, normalized_path, slam_value, volume_label, copy_mode, copy_destination)
            )
        else:
            parsed_items.append((raw_path_entry, normalized_path, slam_value, volume_label))

    if text_control_files and (global_slam or global_copy or global_copy_delete):
        raise ValueError(
            "The separate Slam/--/slam and --/copy/--/copy-delete options cannot be combined with a .txt Search Path control file; put per-path directives inside the file."
        )

    return parsed_items


def _canonical_search_path(path_text):
    return os.path.normcase(os.path.normpath(path_text))


def _drive_sort_key(path_text):
    text = str(path_text or "").replace("\\", "/")
    match = re.match(r"^([A-Za-z]):", text)
    if match:
        return (0, match.group(1).upper(), text.casefold())
    match = re.match(r"^/mnt/([A-Za-z])(?:/|$)", text, flags=re.IGNORECASE)
    if match:
        return (0, match.group(1).upper(), text.casefold())
    return (1, "", text.casefold())


def _paths_overlap(path_a, path_b):
    canonical_a = _canonical_search_path(path_a)
    canonical_b = _canonical_search_path(path_b)

    try:
        shared = os.path.commonpath([canonical_a, canonical_b])
    except ValueError:
        return False

    return shared == canonical_a or shared == canonical_b


def _collect_search_path_issues(candidate_items, inventory_file):
    issues = []
    seen = {}

    for line_number, item in enumerate(candidate_items, start=1):
        raw_path, normalized_path = item[:2]
        key = _canonical_search_path(normalized_path)
        if key in seen:
            first_line, first_raw_path, _first_normalized = seen[key]
            issues.append({
                "raw_path": raw_path,
                "normalized_path": normalized_path,
                "reason": (
                    "duplicate search path: "
                    f"{raw_path} (line {line_number}) duplicates {first_raw_path} (line {first_line}) in {inventory_file}"
                ),
            })
            continue
        seen[key] = (line_number, raw_path, normalized_path)

    seen_items = list(seen.values())
    for index, (line_a, raw_a, normalized_a) in enumerate(seen_items):
        for line_b, raw_b, normalized_b in seen_items[index + 1:]:
            if _paths_overlap(normalized_a, normalized_b):
                issues.append({
                    "raw_path": raw_a,
                    "normalized_path": normalized_a,
                    "reason": (
                        "overlapping search paths: "
                        f"{raw_a} (line {line_a}) overlaps {raw_b} (line {line_b}) in {inventory_file}"
                    ),
                })
                issues.append({
                    "raw_path": raw_b,
                    "normalized_path": normalized_b,
                    "reason": (
                        "overlapping search paths: "
                        f"{raw_b} (line {line_b}) overlaps {raw_a} (line {line_a}) in {inventory_file}"
                    ),
                })
    return issues



def _volume_labels_match(label_a, label_b):
    return normalize_volume_label(label_a).casefold() == normalize_volume_label(label_b).casefold()


def _raise_volume_label_mismatch(raw_path, normalized_path, supplied_label, os_label):
    supplied_display = normalize_volume_label(supplied_label)
    os_display = normalize_volume_label(os_label)
    raise ValueError(
        "Search path volume mismatch: "
        f"the search path supplies [{supplied_display}] for {raw_path}, "
        f"but the operating system reports [{os_display}] for {normalized_path}. "
        "The path will not be processed. Correct the bracketed volume label or mount the expected drive."
    )


def _assign_volume_labels(candidate_items):
    assigned = []

    for item in candidate_items:
        raw_path, normalized_path, assoc_value, explicit_volume_label = item[:4]
        copy_mode = item[4] if len(item) > 4 else ""
        copy_destination = item[5] if len(item) > 5 else ""
        info = resolve_volume_label(normalized_path)
        physical_volume_key = info.volume_key or _canonical_search_path(normalized_path)
        os_volume_label = normalize_volume_label(getattr(info, "label", ""))
        os_label_known = bool(os_volume_label or getattr(info, "label_source", ""))
        if is_unc_path(normalized_path):
            # Remote volume labels are not reliably available or unique. The
            # server/share pair is the durable, collision-free inventory identity.
            volume_label = unc_label(normalized_path)
            if _has_bracketed_volume_prefix(raw_path) and normalize_volume_label(explicit_volume_label).casefold() != volume_label.casefold():
                _raise_volume_label_mismatch(raw_path, normalized_path, explicit_volume_label, volume_label)
        elif _has_bracketed_volume_prefix(raw_path):
            # Explicit bracketed labels, including [], are user-visible labels and
            # must be preserved exactly after normal label cleanup.  When the OS
            # can report a label for the mounted drive, the supplied label must
            # match it so an incorrect/mis-mounted drive is not inventoried.
            volume_label = normalize_volume_label(explicit_volume_label)
            if os_label_known and not _volume_labels_match(volume_label, os_volume_label):
                _raise_volume_label_mismatch(raw_path, normalized_path, volume_label, os_volume_label)
        else:
            # Missing bracketed labels are filled from the operating-system volume
            # label so logging and existing-volume comparison use the same visible
            # name the OS reports for that root.  If the OS reports no label, the
            # empty label remains valid.
            volume_label = os_volume_label
        if copy_mode and copy_destination:
            assigned.append((raw_path, normalized_path, assoc_value, volume_label, physical_volume_key, copy_mode, copy_destination))
        else:
            assigned.append((raw_path, normalized_path, assoc_value, volume_label, physical_volume_key))

    return assigned



def _default_existing_path_action_prompt(config, volume_label: str, path_name: str, row_count: int, path_count: int) -> str:
    label_display = volume_display_name(volume_label)
    if getattr(config, "silent", False):
        console_print(
            config,
            f"Path [{volume_label}] {path_name} overlaps {row_count} existing group log entry/entries; silent mode defaults to re-inventory.",
        )
        return "reinventory"
    while True:
        try:
            response = input(
                f"Path [{volume_label}] {path_name} ({label_display}) overlaps {row_count} existing group log entry/entries "
                f"and {path_count} queued search path(s). Choose skip or re-inventory [s/r]: "
            )
        except EOFError:
            console_print(
                config,
                f"Path [{volume_label}] {path_name} overlaps existing group logs; no input available, defaulting to re-inventory.",
            )
            return "reinventory"
        try:
            return normalize_volume_action(response)
        except ValueError:
            console_print(config, "Please enter skip or re-inventory (s/r).")


def _related_group_rows_for_item(path_name: str, volume_label: str, group_rows):
    key = volume_key(volume_label)
    return [
        row for row in group_rows
        if volume_key(row.get("Volume", "")) == key
        and paths_related(path_name, row.get("Path", ""))
    ]


def _token_rows_by_relationship(related_rows, requested_path: str):
    exact = []
    children = []
    parents = []
    requested_key = normalize_path_for_compare(requested_path)
    for row in related_rows:
        token = (row.get("Token") or "").strip()
        row_path = row.get("Path", "")
        if not token:
            continue
        row_key = normalize_path_for_compare(row_path)
        if row_key == requested_key:
            exact.append(row)
        elif path_is_same_or_under(row_path, requested_path):
            children.append(row)
        elif path_is_same_or_under(requested_path, row_path):
            parents.append(row)
    return exact, children, parents


def _tokens_from_rows(rows) -> list[str]:
    return sorted({(row.get("Token") or "").strip() for row in rows if (row.get("Token") or "").strip()}, key=lambda value: (len(value), value))


def _call_batch_prompt(prompt_callback, collisions):
    if not callable(prompt_callback):
        return None
    try:
        result = prompt_callback(collisions)
    except TypeError:
        return None
    if result is None:
        return None
    if isinstance(result, dict):
        return {int(k): normalize_volume_action(v) for k, v in result.items()}
    return None


def _call_legacy_prompt(prompt_callback, volume_label, path_name, row_count, path_count):
    if not callable(prompt_callback):
        return None
    for args in ((volume_label, path_name, row_count, path_count), (volume_label, row_count, path_count)):
        try:
            return normalize_volume_action(prompt_callback(*args))
        except TypeError:
            continue
    return None


def _volume_identity_for_physical_path(path_name):
    info = resolve_volume_label(path_name)
    return (
        normalize_volume_label(getattr(info, "label", "")),
        getattr(info, "volume_key", "") or _canonical_search_path(path_name),
    )


def _inventory_scope_for_item(config, item):
    """Return the volume/path identity that this item should write to logs.

    Normal inventory and Tag Copy inventory are owned by the original source
    tree.  Tag Copy/Delete Original is different: metadata is read from the
    original, but the resulting inventory belongs to the destination parent
    directory because the original is removed after transfer.
    """
    source_path, _slam_value, source_volume_label, source_physical_key = item[:4]
    copy_mode = item[4] if len(item) > 4 else ""
    copy_destination = item[5] if len(item) > 5 else ""
    effective_mode, destination, _source_label = _effective_copy_directive_for_item(config, source_path, copy_mode, copy_destination)
    if effective_mode == "copy-delete" and destination:
        destination_label, destination_key = _volume_identity_for_physical_path(destination)
        return {
            "source_path": source_path,
            "inventory_path": os.path.normpath(destination),
            "volume_label": destination_label,
            "physical_volume_key": destination_key,
            "copy_mode": effective_mode,
            "copy_destination": destination,
            "source_volume_label": source_volume_label,
            "source_physical_volume_key": source_physical_key,
        }
    if effective_mode == "copy" and destination:
        return {
            "source_path": source_path,
            "inventory_path": source_path,
            "volume_label": source_volume_label,
            "physical_volume_key": source_physical_key,
            "copy_mode": effective_mode,
            "copy_destination": destination,
            "source_volume_label": source_volume_label,
            "source_physical_volume_key": source_physical_key,
        }
    return {
        "source_path": source_path,
        "inventory_path": source_path,
        "volume_label": source_volume_label,
        "physical_volume_key": source_physical_key,
        "copy_mode": copy_mode,
        "copy_destination": copy_destination,
        "source_volume_label": source_volume_label,
        "source_physical_volume_key": source_physical_key,
    }


def _resolve_existing_volume_actions(config, accessible_items):
    group_rows = read_group_log_volume_rows(config.TLOHome)

    decisions = []
    for item_index, item in enumerate(accessible_items):
        source_path, _slam_value, _source_volume_label, _source_physical_key = item[:4]
        scope = _inventory_scope_for_item(config, item)
        path_name = scope["inventory_path"]
        volume_label = scope["volume_label"]
        registered = bool(getattr(config, "storage_identity_enabled", False))
        if registered:
            from tlo_storage_identities import register_inventory_root, stored_path, StorageIdentityError
            callback = getattr(config, "storage_legacy_callback", None)
            try:
                root_id, identity = register_inventory_root(config.TLOHome, path_name, callback, suggested_name=volume_label)
                if volume_label and volume_label.casefold() != identity["name"].casefold():
                    console_print(config, f"Requested label [{volume_label}] differs from registered inventory [{identity['name']}]; using registered inventory name.")
                volume_label = identity["name"]
                scope_path = stored_path(config.TLOHome, volume_label, path_name)
            except StorageIdentityError as exc:
                message = f"Inventory [{volume_label or 'unnamed'}] skipped: {exc}"
                console_print(config, f"STORAGE_IDENTITY_ERROR: {path_name} | {message}", error=True)
                decisions.append({"item_index": item_index, "source_path": source_path, "physical_path": path_name,
                                  "path": path_name, "volume": volume_label, "volume_key": volume_key(volume_label),
                                  "action": "skip", "root_id": "", "reason": message})
                continue
            # Stable inventory name and canonical root path are separate from
            # the physical mount and user-visible filesystem label.
            scope["volume_label"] = volume_label
        else:
            root_id = ""
            scope_path = path_name
        same_volume_rows = [
            row for row in group_rows
            if volume_key(row.get("Volume", "")) == volume_key(volume_label)
        ]
        related_rows = [] if not volume_label else _related_group_rows_for_item(scope_path, volume_label, group_rows)
        previous_rows = [row for row in read_bootlist_rows(config.TLOHome)
                         if volume_key(row.get("Volume", "")) == volume_key(volume_label)
                         and path_is_same_or_under(row.get("Path", ""), scope_path)] if registered else []

        if not volume_label and not registered:
            # Compatibility path for callers that explicitly disable identities.
            action = "append_blank"
            console_print(config, f"Unregistered blank-label folder {path_name}: appending to its legacy log set.")
        elif not same_volume_rows and not previous_rows:
            action = "new"
        elif (related_rows or previous_rows) and scope.get("copy_mode") == "copy-delete":
            # Copy/Delete Original inventories the transferred shows under the
            # destination parent, but that parent is only a container.  Treating
            # the whole destination (for example /mnt/d/boots) as the
            # re-inventory scope would delete every prior bootlist/setlist entry
            # beneath it when only a small source tree is being transferred.
            # Append here; postprocess may replace only exact destination rows
            # attributable to records produced by this copy/delete run.
            action = "new"
            console_print(
                config,
                f"Existing inventory decision: [{volume_label}] {path_name} is a Copy/Delete destination container; "
                f"preserving existing destination inventory and appending transferred shows.",
            )
        elif related_rows or previous_rows:
            # Deterministic volume/path policy: same labeled volume + overlapping
            # path always re-inventories the affected subtree.  No prompt is shown.
            action = "reinventory"
            console_print(
                config,
                f"Existing inventory decision: [{volume_label}] {path_name} -> re-inventory "
                f"({len(related_rows)} related stored path/header entry/entries)",
            )
        else:
            # Same labeled volume, no path overlap: append the new path to the
            # existing volume log header and append this inventory's log entries.
            action = "new"
            console_print(
                config,
                f"Existing inventory decision: [{volume_label}] {path_name} -> append non-overlapping path to existing volume log.",
            )

        exact_rows, child_rows, parent_rows = _token_rows_by_relationship(related_rows, scope_path)
        decisions.append({
            "item_index": item_index,
            "source_path": source_path,
            "volume": volume_label or "",
            "volume_key": volume_key(volume_label),
            "path": scope_path,
            "physical_path": path_name,
            "root_id": root_id,
            "path_key": normalize_path_for_compare(scope_path),
            "action": action,
            "exact_tokens": _tokens_from_rows(exact_rows),
            "child_tokens": _tokens_from_rows(child_rows),
            "parent_tokens": _tokens_from_rows(parent_rows),
            "related_tokens": _tokens_from_rows(related_rows),
            "same_volume_tokens": _tokens_from_rows(same_volume_rows),
            "related_group_paths": [row.get("Path", "") for row in related_rows],
            "same_volume_group_paths": [row.get("Path", "") for row in same_volume_rows],
            "copy_mode": scope.get("copy_mode", ""),
            "copy_destination": scope.get("copy_destination", ""),
        })
    config.inventory_path_actions = list(decisions)
    config.inventory_volume_actions = {d["volume_key"]: d["action"] for d in decisions}
    return decisions

def _prepare_log_reuse_for_decision(config, decision, path_name, volume_label):
    action = (decision or {}).get("action", "new")
    same_volume_tokens = list((decision or {}).get("same_volume_tokens") or [])

    if not volume_label:
        if same_volume_tokens:
            return same_volume_tokens[0], "a"
        return "", "w"

    if action != "reinventory":
        if same_volume_tokens:
            token = same_volume_tokens[0]
            console_print(config, f"Inventory will append [{volume_label}] {path_name} to existing volume log token {token}.")
            return token, "a"
        return "", "w"

    exact_tokens = list((decision or {}).get("exact_tokens") or [])
    child_tokens = list((decision or {}).get("child_tokens") or [])
    parent_tokens = list((decision or {}).get("parent_tokens") or [])

    if exact_tokens:
        token = exact_tokens[0]
        truncated = truncate_logs_for_tokens(config.TLOHome, exact_tokens)
        if truncated:
            console_print(config, f"Re-inventory will replace {len(truncated)} exact related log file(s) for [{volume_label}] {path_name}.")
        return token, "w"

    if child_tokens and not parent_tokens:
        token = child_tokens[0]
        truncated = truncate_logs_for_tokens(config.TLOHome, child_tokens)
        if truncated:
            console_print(config, f"Re-inventory will replace {len(truncated)} child/subtree related log file(s) for [{volume_label}] {path_name}.")
        return token, "w"

    if parent_tokens:
        token = parent_tokens[0]
        pruned = prune_logs_for_tokens_and_paths(config.TLOHome, parent_tokens, [path_name])
        if pruned:
            console_print(config, f"Re-inventory pruned {len(pruned)} prior child-path log file(s) before appending [{volume_label}] {path_name}.")
        else:
            console_print(config, f"Re-inventory will append child-path results to existing log token {token} for [{volume_label}] {path_name}.")
        return token, "a"

    if same_volume_tokens:
        return same_volume_tokens[0], "a"
    return "", "w"

def apply_existing_volume_actions(config, accessible_items):
    decisions = _resolve_existing_volume_actions(config, accessible_items)
    if getattr(config, "storage_identity_enabled", False):
        from tlo_inventory_guard import preflight_inventory_loss
        preflight_inventory_loss(config, decisions)
    filtered = []
    skipped = []
    for item_index, item in enumerate(accessible_items):
        source_path, slam_value, _source_volume_label, _source_physical_volume_key = item[:4]
        scope = _inventory_scope_for_item(config, item)
        inventory_path = scope["inventory_path"]
        volume_label = scope["volume_label"]
        physical_volume_key = scope["physical_volume_key"]
        copy_mode = scope.get("copy_mode", "") or ""
        copy_destination = scope.get("copy_destination", "") or ""
        decision = next((d for d in decisions if d.get("item_index") == item_index), None)
        action = (decision or {}).get("action", "new")
        if (decision or {}).get("root_id"):
            volume_label = decision["volume"]
        if action == "skip":
            skipped.append((source_path, inventory_path, volume_label, (decision or {}).get("reason", "")))
            continue

        # Registered runs use new tokens. Old metadata is not pruned until the
        # completed scan and loss confirmation have succeeded.
        if (decision or {}).get("root_id"):
            token, log_mode = "", "w"
        else:
            token, log_mode = _prepare_log_reuse_for_decision(config, decision, inventory_path, volume_label)
        if copy_mode or copy_destination or os.path.normpath(str(inventory_path or "")) != os.path.normpath(str(source_path or "")):
            filtered.append((
                source_path,
                slam_value,
                volume_label,
                physical_volume_key,
                token,
                log_mode,
                copy_mode,
                copy_destination,
                inventory_path,
            ))
        else:
            filtered.append((source_path, slam_value, volume_label, physical_volume_key, token, log_mode))
    if skipped:
        console_print(config, f"Skipped {len(skipped)} search path(s) based on existing inventory decision(s).")
        for source_path, inventory_path, volume_label, reason in skipped:
            console_print(config, f"  skipped: [{volume_label}] {inventory_path} (source: {source_path})" + (f" | {reason}" if reason else ""))
    if not filtered:
        raise ValueError("No inventory roots remain after existing-inventory decisions.")
    return filtered


def prepare_inventory_items(config):
    prepared = getattr(config, "prepared_inventory_items", None)
    if prepared:
        return prepared
    accessible_items = load_accessible_inventory_paths(config)
    prepared = apply_existing_volume_actions(config, accessible_items)
    config.prepared_inventory_items = prepared
    return prepared

def load_accessible_inventory_paths(config):
    search_path_value = str(getattr(config, "search_path_override", "") or "").strip()
    candidate_items = parse_search_path_input(
        search_path_value,
        slam_override=getattr(config, "search_path_slam_override", ""),
        copy_override=getattr(config, "search_path_copy_override", ""),
        copy_delete_override=getattr(config, "search_path_copy_delete_override", ""),
    )
    inventory_source = "Search Path"

    validation_issues = _collect_search_path_issues(candidate_items, inventory_source)
    candidate_items = _assign_volume_labels(candidate_items)

    accessible_items = []
    inaccessible_items = []

    for item in candidate_items:
        raw_path, normalized_path, assoc_value, volume_label, volume_key = item[:5]
        copy_mode = item[5] if len(item) > 5 else ""
        copy_destination = item[6] if len(item) > 6 else ""
        is_accessible, reason = _check_access(normalized_path)
        if is_accessible:
            if copy_mode and copy_destination:
                accessible_items.append((normalized_path, assoc_value, volume_label, volume_key, copy_mode, copy_destination))
            else:
                accessible_items.append((normalized_path, assoc_value, volume_label, volume_key))
        else:
            if copy_mode and copy_destination:
                inaccessible_items.append((raw_path, normalized_path, assoc_value, volume_label, volume_key, copy_mode, copy_destination, reason))
            else:
                inaccessible_items.append((raw_path, normalized_path, assoc_value, volume_label, volume_key, reason))

    console_print(
        config,
        f"Inventory roots loaded: {len(accessible_items)} accessible, {len(inaccessible_items)} inaccessible",
            )

    if validation_issues:
        console_print(config, f"Invalid inventory roots: {len(validation_issues)}")
        for item in validation_issues:
            console_print(config, f"  {item['raw_path']}")
            if item.get("normalized_path"):
                console_print(config, f"    normalized: {item['normalized_path']}")
            if item.get("reason"):
                console_print(config, f"    reason: {item['reason']}")
        raise ValueError("One or more inventory roots failed validation.")

    if inaccessible_items:
        console_print(config, f"Inaccessible inventory roots: {len(inaccessible_items)}")
        for item in inaccessible_items:
            bad_path, normalized_path, bad_value, bad_volume_label, _bad_volume_key = item[:5]
            reason = item[-1]
            display_path = f"{bad_path} --/slam {bad_value}" if bad_value else bad_path
            console_print(config, f"  {display_path}")
            console_print(config, f"    normalized: {normalized_path}")
            if bad_volume_label:
                console_print(config, f"    volume_label: {bad_volume_label}")
            console_print(config, f"    reason: {reason}")

    if not accessible_items:
        raise ValueError("No accessible inventory roots were found.")

    _validate_copy_destination_capacity(config, accessible_items)

    # This allowlist comes from user-supplied, successfully enumerated roots,
    # never from persisted group logs. It is used for network setlist reading.
    config.allowed_unc_roots = tuple(
        item[0] for item in accessible_items if is_unc_path(item[0])
    ) + tuple(
        item[5] for item in accessible_items
        if len(item) > 5 and is_unc_path(item[5]) and os.path.isdir(item[5])
    )
    return accessible_items
