"""Postprocess metadata logs into setlist files, bootlist.csv, duplicate/group outputs, and summary/unidentified-show files."""

from tlo_event_detector import event_component
from tlo_version import VERSION as _TLO_CANONICAL_VERSION
from tlo_relationships import strip_classification_markers, RELATIONSHIP_FIELDS
__version__ = _TLO_CANONICAL_VERSION
import hashlib
import json
import os
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, is_dataclass
from datetime import datetime
from typing import Dict, List, Sequence

from console_output_lib import console_print
from logging_lib import logs_dir_for_home
from tlo_file_listing import is_setlist_family_name, scandir_matching_files
from tlo_text_utils import compact_ws, read_text_file_full, setlist_text_requests_generated_from_music_files, standard_ascii_text
from tlo_security import (
    is_safe_local_regular_file, is_network_or_device_path,
    authorized_unc_directory, is_safe_authorized_unc_file,
)
from tlo_runtime_control import throttle_point, is_cancel_requested, normalize_performance_mode
from tlo_bootlist_volume_policy import (
    format_volume_path,
    parse_volume_path_value,
    read_bootlist_rows,
    path_is_same_or_under,
    normalize_path_for_compare,
    volume_key,
    write_bootlist_rows,
)

PLACEHOLDER_SETLIST_TEXT = "*** No setlist found ***"
MAX_FILENAME_CHARS = 255
FILENAME_RESERVE_CHARS = 10
SETLIST_EXTENSION = ".txt"
GENERATED_INFO_FILENAME = "info-gen.txt"

from tlo_media_rules import DISCOVERY as MEDIA_EXTENSIONS_FOR_PLACEHOLDER_SETLIST, has_media_extension

POSTPROCESS_DIR_NAMES_TO_PRUNE = {
    "$recycle.bin",
    "system volume information",
}


def _postprocess_should_prune_dir(dirname: str) -> bool:
    """Return True when postprocess placeholder-setlist scanning should skip dirname."""
    name = str(dirname or "").strip().lower()
    return name.endswith("-ignoredir") or name in POSTPROCESS_DIR_NAMES_TO_PRUNE






def _format_elapsed_seconds(seconds: float) -> str:
    """Return a compact, human-readable elapsed-time string."""
    try:
        value = float(seconds)
    except Exception:
        value = 0.0
    if value >= 60.0:
        return f"{value / 60.0:.2f} min"
    return f"{value:.2f} sec"


def _postprocess_status(config, message: str) -> None:
    console_print(config, f"POSTPROCESS: {message}")


def _record_postprocess_timing(timing_entries: List[tuple[str, float]], label: str, started_at: float) -> float:
    elapsed = time.monotonic() - started_at
    timing_entries.append((label, elapsed))
    return elapsed


def _append_postprocess_timing_summary(summary_log_path: str, timing_entries: List[tuple[str, float]]) -> None:
    """Append postprocess stage timings to summary.log after it has been written."""
    if not summary_log_path:
        return
    total = sum(max(float(seconds), 0.0) for _label, seconds in timing_entries)
    with open(summary_log_path, "a", encoding="utf-8", newline="\n") as outfile:
        outfile.write("\nPostprocess timing:\n")
        for label, seconds in timing_entries:
            outfile.write(f"  {label}: {_format_elapsed_seconds(seconds)}\n")
        outfile.write(f"  total postprocess: {_format_elapsed_seconds(total)}\n")


def _show_metadata_log_paths(tlo_home: str, tokens: Sequence[str] | None = None) -> List[str]:
    logs_dir = logs_dir_for_home(tlo_home)
    clean_tokens = [str(token or "").strip() for token in (tokens or []) if str(token or "").strip()]
    if clean_tokens:
        paths = [os.path.join(logs_dir, f"meta{token}.log") for token in clean_tokens]
        return [path for path in paths if os.path.isfile(path)]
    return scandir_matching_files(logs_dir, "meta*.log")


def _metadata_record_to_postprocess_dict(record) -> Dict[str, str]:
    """Return the postprocess dictionary shape for either log-parsed records or ShowMetadata objects.

    v208 switched postprocess to use current-run records directly, but the
    inventory engine returns ShowMetadata dataclass instances.  The log parser
    returns dictionaries.  Normalize both forms here so postprocess does not
    try to call dict() on a dataclass.
    """
    if isinstance(record, dict):
        data = dict(record)
    elif is_dataclass(record):
        data = asdict(record)
    else:
        fields = (
            "show_name", "setlist_file", "volume_label", "artist", "artist_not_in_database", "date",
            "venue", "location", "parentheticals", "album_name", "descriptor", "descriptor_source", "event",
            "show_in_conflict", "main_dir_path", "original_main_dir_path", "setlist_files", "music_dirs",
        )
        data = {field: getattr(record, field, "") for field in fields}

    show_in_conflict = data.get("show_in_conflict", "no")
    if isinstance(show_in_conflict, bool):
        show_in_conflict = "yes" if show_in_conflict else "no"

    def _json_list(value) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, (list, tuple)):
            return json.dumps([str(item) for item in value if str(item).strip()], ensure_ascii=False)
        return ""

    out = {
        "show_name": str(data.get("show_name") or ""),
        "setlist_file": str(data.get("setlist_file") or ""),
        "volume_label": str(data.get("volume_label") or ""),
        "artist": str(data.get("artist") or ""),
        "artist_not_in_database": str(data.get("artist_not_in_database") or ""),
        "date": str(data.get("date") or ""),
        "venue": str(data.get("venue") or ""),
        "location": str(data.get("location") or ""),
        "parentheticals": str(data.get("parentheticals") or ""),
        "album_name": str(data.get("album_name") or ""),
        "descriptor": str(data.get("descriptor") or ""),
        "descriptor_source": str(data.get("descriptor_source") or ""),
        "event": str(data.get("event") or ""),
        "show_in_conflict": str(show_in_conflict or "no"),
        "main_dir_path": str(data.get("main_dir_path") or ""),
        "original_main_dir_path": str(data.get("original_main_dir_path") or ""),
        "setlist_files_json": str(data.get("setlist_files_json") or _json_list(data.get("setlist_files")) or ""),
        "music_dirs_json": str(data.get("music_dirs_json") or _json_list(data.get("music_dirs")) or ""),
    }
    out.update({key: str(data.get(key) or "") for key in RELATIONSHIP_FIELDS})
    _adjust_show_name_for_output(out)
    return out


def _normalize_metadata_records_for_postprocess(records) -> List[Dict[str, str]]:
    """Normalize in-memory current-run records into log-parser-style dictionaries."""
    normalized: List[Dict[str, str]] = []
    for record in records or []:
        try:
            normalized.append(_metadata_record_to_postprocess_dict(record))
        except Exception:
            # Do not let one malformed in-memory record crash the whole run.
            # The fallback keeps at least the string representation discoverable
            # in debugging while preserving the postprocess shape.
            normalized.append({
                "show_name": "",
                "setlist_file": "",
                "volume_label": "",
                "artist": "",
                "artist_not_in_database": "",
                "date": "",
                "venue": "",
                "location": "",
                "parentheticals": "",
                "album_name": "",
                "descriptor": "",
                "descriptor_source": "",
                "event": "",
                "show_in_conflict": "yes",
                "main_dir_path": str(record),
                "original_main_dir_path": "",
                "setlist_files_json": "",
                "music_dirs_json": "",
            })
    return normalized


def _parse_show_metadata_logs(tlo_home: str, tokens: Sequence[str] | None = None) -> List[Dict[str, str]]:
    records: List[Dict[str, str]] = []
    single_value_keys = {
        "SHOW_NAME", "SETLIST_FILE", "SETLIST_FILES_JSON", "MUSIC_DIRS_JSON",
        "VOLUME_LABEL", "ARTIST", "ARTIST_NOT_IN_DATABASE", "DATE", "VENUE",
        "LOCATION", "PARENTHETICALS", "ALBUM_NAME", "DESCRIPTOR",
        "DESCRIPTOR_SOURCE", "EVENT", "SHOW_IN_CONFLICT", "MAIN_DIR_PATH",
        "ORIGINAL_MAIN_DIR_PATH",
    } | {key.upper() for key in RELATIONSHIP_FIELDS}

    def empty_record():
        return {
            "show_name": "", "setlist_file": "", "volume_label": "", "artist": "",
            "artist_not_in_database": "", "date": "", "venue": "", "location": "",
            "parentheticals": "", "album_name": "", "descriptor": "",
            "descriptor_source": "", "event": "", "show_in_conflict": "no", "main_dir_path": "",
            "original_main_dir_path": "", "setlist_files_json": "", "music_dirs_json": "",
        }

    for log_path in _show_metadata_log_paths(tlo_home, tokens=tokens):
        current = empty_record()
        seen_single = set()
        malformed = False
        malformed_key = ""
        with open(log_path, "r", encoding="utf-8", errors="ignore") as infile:
            for raw_line in infile:
                line = raw_line.rstrip("\r\n")
                if not line:
                    continue
                if line == "END_SHOW_METADATA":
                    if not malformed and (current["show_name"] or current["main_dir_path"]):
                        records.append(dict(current))
                    elif malformed:
                        print(f"POSTPROCESS: skipped malformed metadata log record in {os.path.basename(log_path)}: duplicate {malformed_key}")
                    current = empty_record()
                    seen_single = set()
                    malformed = False
                    malformed_key = ""
                    continue
                if ": " not in line:
                    continue
                key, value = line.split(": ", 1)
                if key in single_value_keys:
                    if key in seen_single:
                        malformed = True
                        malformed_key = key
                        continue
                    seen_single.add(key)
                if key == "SHOW_NAME": current["show_name"] = value.strip()
                elif key == "SETLIST_FILE": current["setlist_file"] = value.strip()
                elif key == "SETLIST_FILES_JSON": current["setlist_files_json"] = value.strip()
                elif key == "MUSIC_DIRS_JSON": current["music_dirs_json"] = value.strip()
                elif key == "VOLUME_LABEL": current["volume_label"] = value.strip()
                elif key == "ARTIST": current["artist"] = value.strip()
                elif key == "ARTIST_NOT_IN_DATABASE": current["artist_not_in_database"] = value.strip()
                elif key == "DATE": current["date"] = value.strip()
                elif key == "VENUE": current["venue"] = value.strip()
                elif key == "LOCATION": current["location"] = value.strip()
                elif key == "PARENTHETICALS": current["parentheticals"] = value.strip()
                elif key == "ALBUM_NAME": current["album_name"] = value.strip()
                elif key == "DESCRIPTOR": current["descriptor"] = value.strip()
                elif key == "DESCRIPTOR_SOURCE": current["descriptor_source"] = value.strip()
                elif key == "EVENT": current["event"] = value.strip()
                elif key == "SHOW_IN_CONFLICT": current["show_in_conflict"] = value.strip().lower()
                elif key == "CONFLICT": current["show_in_conflict"] = "yes"
                elif key == "MAIN_DIR_PATH": current["main_dir_path"] = value.strip()
                elif key == "ORIGINAL_MAIN_DIR_PATH": current["original_main_dir_path"] = value.strip()
                elif key.lower() in RELATIONSHIP_FIELDS: current[key.lower()] = value.strip()
    return records



def _json_list_from_record(record: Dict[str, str], key: str) -> List[str]:
    raw = (record.get(key) or "").strip()
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except Exception:
        return []
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _setlist_source_paths_from_record(record: Dict[str, str]) -> List[str]:
    paths = _json_list_from_record(record, "setlist_files_json")
    single = (record.get("setlist_file") or "").strip()
    if single:
        paths.insert(0, single)
    seen = set()
    ordered: List[str] = []
    for path_name in paths:
        normalized = os.path.normpath(path_name)
        key = normalized.casefold()
        if key not in seen:
            seen.add(key)
            ordered.append(normalized)
    return ordered

DATE_OR_RANGE_TOKEN_RE = re.compile(
    r"(?<![0-9xX])(?:"
    r"(?P<ymd>(?:19|20)\d{2}(?:\s*[-_.]\s*|\s+)\d{1,2}(?:\s*[-_.]\s*|\s+)\d{1,2})"
    # Canonical partial dates written into SHOW_NAME by inventory.  Preserve
    # their separators exactly like the structured DATE field does.  The forms
    # below mirror TLO's accepted right-suffix placeholder dates, including
    # 1973-12-xx, 2001-04-1x, 2004-0x-xx, 202x-xx-xx, and xxxx-xx-xx.
    r"|(?P<partial>(?:(?:19|20)\d{2}-(?:(?:0[1-9]|1[0-2])-(?:[0-3][xX]|[xX]{2})|(?:0[xX]|1[xX]|[xX]{2})-[xX]{2})|(?:(?:19|20)(?:\d[xX]|[xX]{2})|[xX]{4})-[xX]{2}-[xX]{2}))"
    r"|(?P<yrange>(?:19|20)\d{2}[-_](?:19|20)\d{2})"
    r"|(?P<fourplus>(?:19|20)\d{2}[ -]\d{4})"
    r"|(?P<compact>(?:19|20)\d{6})"
    r")(?![0-9xX])"
)


def _first_named_match_group(match: re.Match, *names: str) -> str:
    """Return the first populated named group without assuming every name exists.

    Date-token regexes have changed repeatedly as date handling has been tightened.
    Postprocess should not fail with IndexError("no such group") when a removed
    helper group name is still present in the fallback list.
    """
    groups = match.groupdict()
    for name in names:
        value = groups.get(name)
        if value:
            return value
    return match.group(0) or ""


def _compact_date_or_range_for_filename(token: str) -> str:
    text = str(token or "").strip()
    if re.fullmatch(r"(?:19|20)\d{6}", text):
        try:
            datetime(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            # Compact eight-digit values are normally YYYYMMDD dates. If that
            # interpretation is not a valid calendar date, allow the filename-
            # only compact year-range form YYYYyyyy when it increases. This keeps
            # path/date extraction from treating 19961998 as a date candidate,
            # while allowing documented setlist filenames to normalize it.
            start_year = text[:4]
            end_year = text[4:8]
            if re.fullmatch(r"(?:19|20)\d{2}", end_year) and int(end_year) > int(start_year):
                return f"{start_year}-{end_year}"
            return text
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    normalized = re.sub(r"[-_. ]+", "-", text)
    if re.fullmatch(r"(?:19|20)\d{2}-(?:19|20)\d{2}", normalized):
        return normalized
    if re.fullmatch(r"(?:19|20)\d{2}[ -]\d{4}", text):
        year = text[:4]
        tail = text[-4:]
        # Prefer US MMDD, then accept European DDMM when MMDD is invalid.
        for month, day in ((tail[:2], tail[2:]), (tail[2:], tail[:2])):
            try:
                datetime(int(year), int(month), int(day))
            except ValueError:
                continue
            return f"{year}-{int(month):02d}-{int(day):02d}"
        return text
    if re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", normalized):
        try:
            datetime(int(normalized[:4]), int(normalized[5:7]), int(normalized[8:10]))
        except ValueError:
            return text
        return normalized
    return text


def _normalize_compact_date_tokens_for_filename(value: str) -> str:
    text = str(value or "")
    pieces: List[str] = []
    pos = 0
    for match in DATE_OR_RANGE_TOKEN_RE.finditer(text):
        pieces.append(text[pos:match.start()])
        token = _compact_date_or_range_for_filename(_first_named_match_group(match, "ymd", "ymd_exc", "yrange", "fourplus", "compact"))
        pieces.append(token)
        pos = match.end()
    pieces.append(text[pos:])
    return "".join(pieces)


def _first_filename_date_token(*values: str) -> str:
    for value in values:
        text = str(value or "")
        for match in DATE_OR_RANGE_TOKEN_RE.finditer(text):
            token = _compact_date_or_range_for_filename(_first_named_match_group(match, "ymd", "ymd_exc", "yrange", "fourplus", "compact"))
            if token and token != (match.group(0) or "") or re.search(r"-", token):
                return token
    return ""


def _sanitize_setlist_text_preserving_date_dashes(value: str, fallback: str = "Show") -> str:
    text = standard_ascii_text(value)
    pieces: List[str] = []
    pos = 0
    for match in DATE_OR_RANGE_TOKEN_RE.finditer(text):
        prefix = text[pos:match.start()]
        pieces.append("".join(ch for ch in prefix if ch.isalnum() or ch in "()&"))
        token = _compact_date_or_range_for_filename(_first_named_match_group(match, "ymd", "ymd_exc", "yrange", "fourplus", "compact"))
        pieces.append(token)
        pos = match.end()
    pieces.append("".join(ch for ch in text[pos:] if ch.isalnum() or ch in "()&"))
    base = "".join(pieces)
    return base or fallback


def _normalized_setlist_base(show_name: str, fallback: str = "Show") -> str:
    return _sanitize_setlist_text_preserving_date_dashes(show_name, fallback=fallback)


def _truncate_setlist_base(base: str) -> str:
    """Reserve filename space before appending collision suffixes and .txt.

    This helper is intentionally kept separate from filename-base construction:
    postprocess must write one exported setlist text file for each generated
    bootlist row.  v137 accidentally removed the helper while retaining the
    call site, causing row generation to fail before files could be collected
    into TLOHome/setlists.
    """
    max_base_len = max(1, MAX_FILENAME_CHARS - FILENAME_RESERVE_CHARS - len(SETLIST_EXTENSION))
    return (base or "Show")[:max_base_len] or "Show"


def _sanitize_setlist_component(value: str, keep_dash: bool = False) -> str:
    allowed = {"(", ")", "&"}
    text = standard_ascii_text(value)
    if keep_dash:
        allowed.add("-")
        text = _normalize_compact_date_tokens_for_filename(text)
    return "".join(ch for ch in text if ch.isalnum() or ch in allowed)


def _sanitize_dash_album_component(value: str) -> str:
    """Sanitize a String1 - String2 component without destroying embedded date dashes."""
    return _sanitize_setlist_text_preserving_date_dashes(value, fallback="")


def _date_like_component_matches_date(component: str, date: str) -> bool:
    if not component or not date:
        return False
    normalized = _first_filename_date_token(component) or _sanitize_dash_album_component(component)
    return bool(normalized and normalized == date)


def _split_trailing_parenthetical_suffixes(value: str) -> tuple[str, str]:
    """Return (base, trailing_parentheticals) without losing the suffix text.

    This is intentionally local to setlist filename generation. Metadata parsing
    may strip trailing parentheticals so it can identify Artist/Date/Venue, but
    exported setlist filenames should preserve user-visible parenthetical release
    qualifiers such as (SBD), (Vol 1), and (Volume 2).
    """
    from tlo_text_utils import split_trailing_parenthetical_groups
    text = compact_ws(standard_ascii_text(value or ""))
    core, suffixes = split_trailing_parenthetical_groups(text)
    return core, " ".join(suffixes)


def _append_main_dir_parenthetical_suffix(base: str, record: Dict[str, str]) -> str:
    """Append parenthetical suffixes from the source folder when metadata stripped them.

    Same-base multi-volume folders are deliberately separate inventory rows in
    v278+. Their metadata base is the stripped show identity, but their setlist
    filenames must remain distinct and faithful to the source folder, e.g.
    Show(Volume1).txt and Show(Volume2).txt rather than Show.txt/Show(alt1).txt.
    The comparison is normalized through the regular setlist-base sanitizer so
    spaces and punctuation differences do not prevent a match.
    """
    current = base or ""
    main_dir_path = str(record.get("main_dir_path") or "")
    leaf = os.path.basename(os.path.normpath(main_dir_path)) if main_dir_path else ""
    leaf = strip_classification_markers(leaf)
    stripped_leaf, suffix = _split_trailing_parenthetical_suffixes(leaf)
    if not suffix:
        return current
    suffix_component = _sanitize_setlist_component(suffix)
    if not suffix_component or current.casefold().endswith(suffix_component.casefold()):
        return current

    leaf_base = _normalized_setlist_base(stripped_leaf, fallback="")
    show_base = _normalized_setlist_base(record.get("show_name", ""), fallback="")
    show_base_without_suffix, _show_suffix = _split_trailing_parenthetical_suffixes(record.get("show_name", ""))
    show_base_without_suffix = _normalized_setlist_base(show_base_without_suffix, fallback="")

    comparable = {value.casefold() for value in (leaf_base, show_base, show_base_without_suffix) if value}
    if current and current.casefold() in comparable:
        return f"{current}{suffix_component}"
    return current


def _prefer_show_name_when_it_preserves_parentheticals(base: str, record: Dict[str, str], fallback: str = "Show") -> str:
    """Use SHOW_NAME for the filename base when it retains trailing parentheses.

    Structured metadata fields are usually best for stable filename generation,
    but they can drop a parenthetical that is still present in SHOW_NAME. When
    the structured base equals SHOW_NAME with the parenthetical removed, the
    SHOW_NAME-derived base is the more faithful filename base.
    """
    show_name = record.get("show_name", "")
    show_without_suffix, show_suffix = _split_trailing_parenthetical_suffixes(show_name)
    if not show_suffix:
        return base
    show_base = _normalized_setlist_base(show_name, fallback=fallback)
    show_base_without_suffix = _normalized_setlist_base(show_without_suffix, fallback="")
    if base and show_base_without_suffix and base.casefold() == show_base_without_suffix.casefold():
        return show_base
    return base


def _setlist_base_from_record(record: Dict[str, str], fallback: str = "Show") -> str:
    show_name = record.get("show_name", "")
    artist = _sanitize_setlist_component(record.get("artist", ""))
    date_raw = record.get("date", "")
    date = _sanitize_setlist_component(date_raw, keep_dash=True)
    venue = _sanitize_setlist_component(record.get("venue", ""))
    album_name = _sanitize_setlist_component(record.get("album_name", ""))
    descriptor = _sanitize_setlist_component(record.get("descriptor", ""))
    venue_dash_safe = _sanitize_dash_album_component(record.get("venue", ""))
    album_name_dash_safe = _sanitize_dash_album_component(record.get("album_name", ""))
    location = _sanitize_setlist_component(record.get("location", ""))
    parentheticals = _sanitize_setlist_component(record.get("parentheticals", ""))

    # If a compliant fallback/special-case show name is already the complete
    # show identity and no structured artist/date/venue/location components
    # were parsed, use that show name directly for the setlist filename.
    # This prevents a broad parent path date/range such as 1960-2004 from
    # replacing a Billboard MP3 year-folder show name such as 1961.
    if show_name and not any([artist, date_raw.strip(), venue, album_name, location, parentheticals]):
        direct = _normalized_setlist_base(show_name, fallback=fallback)
        return _append_main_dir_parenthetical_suffix(direct, record)

    # String1 - String2 shows have no parsed date and the show name includes
    # the literal separator. Preserve that separator and preserve date dashes
    # inside String2 when String2 itself is date-like. Do this before searching
    # for fallback date tokens in the show/path so the date-like album value is
    # not appended twice as both DATE and ALBUM/VENUE.
    if artist and not date and " - " in show_name:
        dash_component = album_name_dash_safe or venue_dash_safe or album_name or venue
        if dash_component:
            base = f"{artist}-{dash_component}{parentheticals}"
            base = _prefer_show_name_when_it_preserves_parentheticals(base, record, fallback=fallback)
            return _append_main_dir_parenthetical_suffix(base, record)

    if not re.search(r"(?:19|20)\d{2}-", date):
        date = _sanitize_setlist_component(
            _first_filename_date_token(date_raw, show_name, record.get("main_dir_path", ""), record.get("setlist_file", "")),
            keep_dash=True,
        ) or date

    if _date_like_component_matches_date(record.get("venue", ""), date):
        venue = ""

    event = _sanitize_setlist_component(event_component(record.get("event", ""),
        *(record.get(key, "") for key in ("artist", "venue", "location", "parentheticals", "descriptor"))))
    base = "".join([artist, date, event, venue, location, descriptor, parentheticals])
    if base:
        base = _prefer_show_name_when_it_preserves_parentheticals(base, record, fallback=fallback)
        return _append_main_dir_parenthetical_suffix(base, record)
    direct = _normalized_setlist_base(show_name, fallback=fallback)
    return _append_main_dir_parenthetical_suffix(direct, record)


def _candidate_setlist_name(base: str, suffix: str = "") -> str:
    allowed_base_len = max(1, MAX_FILENAME_CHARS - len(SETLIST_EXTENSION) - len(suffix))
    candidate_base = (base or "Show")[:allowed_base_len] or "Show"
    return f"{candidate_base}{suffix}{SETLIST_EXTENSION}"


def setlist_filename_from_show_name(show_name: str, fallback: str = "Show") -> str:
    """Return the direct setlist filename for a bootlist Show value.

    Search must not maintain a second filename-normalization algorithm.  Route
    through the same record/base/truncation/candidate helpers used when
    postprocess originally creates exported setlist filenames.  A Show-only
    synthetic record deliberately selects _setlist_base_from_record's direct
    SHOW_NAME path.
    """
    record = {"show_name": str(show_name or "")}
    base = _truncate_setlist_base(_setlist_base_from_record(record, fallback=fallback))
    return _candidate_setlist_name(base)


def _known_setlist_names(setlists_dir: str, used: set) -> set:
    names = {str(name or "") for name in used or [] if str(name or "").strip()}
    try:
        for name in os.listdir(setlists_dir):
            if name.lower().endswith(SETLIST_EXTENSION) and os.path.isfile(os.path.join(setlists_dir, name)):
                names.add(name)
    except OSError:
        pass
    return names


def _setlist_text_output_size(text: str) -> int:
    """Return the byte size that _write_text_file will write for setlist text."""
    output = text or ""
    if not output.endswith("\n"):
        output += "\n"
    return len(output.encode("utf-8"))


def _setlist_output_bytes(text: str) -> bytes:
    output = text or ""
    if not output.endswith("\n"):
        output += "\n"
    return output.encode("utf-8")


def _setlist_file_matches_text(path_name: str, new_text: str) -> bool:
    expected = _setlist_output_bytes(new_text)
    try:
        if os.path.getsize(path_name) != len(expected):
            return False
        expected_digest = hashlib.sha256(expected).digest()
        hasher = hashlib.sha256()
        with open(path_name, "rb") as infile:
            while True:
                chunk = infile.read(65536)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.digest() == expected_digest
    except OSError:
        return False


def _existing_alt_numbers_for_base(base: str, setlists_dir: str, used: set) -> List[int]:
    numbers: List[int] = []
    # used is initialized once with existing setlist names and then updated as new
    # names are reserved.  Do not rescan TLOHome/setlists for every record.
    pattern = re.compile(rf"^{re.escape(base)}\(alt(?P<num>\d+)\){re.escape(SETLIST_EXTENSION)}$", re.IGNORECASE)
    for name in {str(name or "") for name in (used or set()) if str(name or "").strip()}:
        match = pattern.match(name)
        if match:
            try:
                numbers.append(int(match.group("num")))
            except ValueError:
                pass
    return numbers


def _resolve_setlist_filename_for_text(base: str, setlists_dir: str, new_text: str, used: set) -> tuple[str, bool]:
    """Return (filename, should_write) using content-aware alternate handling.

    The first requested filename remains <base>.txt. If that name already exists
    and its UTF-8 content has the same SHA-256 digest as the new setlist text, the
    new setlist is treated as a duplicate and the row resolves to the existing
    file. If the size differs, the new file becomes <base>(altN).txt, where N is
    one greater than the highest existing alternate number for that base. Existing
    alternate files are also verified by SHA-256 before a new alternate is created.
    """
    os.makedirs(setlists_dir, exist_ok=True)
    base = _truncate_setlist_base(base)
    exact_name = _candidate_setlist_name(base)
    exact_path = os.path.join(setlists_dir, exact_name)
    # used contains the preloaded setlist directory names plus names reserved in
    # this postprocess run.  Avoid a full directory scan for every metadata record.
    folded_known = {str(name or "").casefold() for name in (used or set())}

    if exact_name.casefold() not in folded_known:
        used.add(exact_name)
        return exact_name, True
    if os.path.isfile(exact_path) and _setlist_file_matches_text(exact_path, new_text):
        used.add(exact_name)
        return exact_name, False

    alt_numbers = _existing_alt_numbers_for_base(base, setlists_dir, used)
    for number in sorted(alt_numbers):
        alt_name = _candidate_setlist_name(base, f"(alt{number})")
        alt_path = os.path.join(setlists_dir, alt_name)
        if os.path.isfile(alt_path) and _setlist_file_matches_text(alt_path, new_text):
            used.add(alt_name)
            return alt_name, False

    next_number = (max(alt_numbers) + 1) if alt_numbers else 1
    while True:
        alt_name = _candidate_setlist_name(base, f"(alt{next_number})")
        alt_path = os.path.join(setlists_dir, alt_name)
        if alt_name.casefold() not in folded_known and not os.path.exists(alt_path):
            used.add(alt_name)
            return alt_name, True
        if os.path.isfile(alt_path) and _setlist_file_matches_text(alt_path, new_text):
            used.add(alt_name)
            return alt_name, False
        next_number += 1


def _unique_setlist_filename(base: str, used: set) -> str:
    # Compatibility helper for older callers/tests. New postprocess row building
    # uses _resolve_setlist_filename_for_text so collisions can be content-aware.
    base = _truncate_setlist_base(base)
    folded_used = {name.casefold() for name in used}
    candidate = _candidate_setlist_name(base)
    if candidate.casefold() not in folded_used:
        used.add(candidate)
        return candidate
    suffix_num = 1
    while True:
        candidate = _candidate_setlist_name(base, f"(alt{suffix_num})")
        if candidate.casefold() not in folded_used:
            used.add(candidate)
            return candidate
        suffix_num += 1


def _prepare_setlists_dir(tlo_home: str, clear_existing: bool = True) -> str:
    setlists_dir = os.path.join(tlo_home, "setlists")
    os.makedirs(setlists_dir, exist_ok=True)
    if clear_existing:
        for old_txt in scandir_matching_files(setlists_dir, "*.txt"):
            try:
                os.remove(old_txt)
            except OSError:
                pass
    return setlists_dir


def _placeholder_music_filename_sort_key(filename: str) -> tuple[int, int, str]:
    stem = os.path.splitext(os.path.basename(str(filename or "")))[0]
    patterns = [
        (0, re.compile(r"(?i)(?:^|[^A-Za-z0-9])(?:d|cd|disc|disk)\s*(?P<disc>\d{1,2})\s*(?:t|track)\s*(?P<track>\d{1,3})(?:[^0-9]|$)")),
        (0, re.compile(r"(?i)(?:^|[^A-Za-z0-9])(?:s|set)\s*(?P<disc>\d{1,2})\s*(?:t|track)\s*(?P<track>\d{1,3})(?:[^0-9]|$)")),
        (0, re.compile(r"(?i)t\s*(?P<track>\d{1,3})(?:[^0-9]|$)")),
    ]
    for priority, pattern in patterns:
        matches = list(pattern.finditer(stem))
        if not matches:
            continue
        match = matches[-1]
        disc = int(match.groupdict().get("disc") or 1)
        track = int(match.group("track"))
        return (priority + max(0, disc - 1), track, os.path.basename(filename).casefold())
    leading = re.match(r"^\s*(?P<track>\d{1,3})(?:[.)_ -]+|$)", stem)
    if leading:
        return (0, int(leading.group("track")), os.path.basename(filename).casefold())
    return (9999, 9999, os.path.basename(filename).casefold())


def _iter_music_file_names_for_placeholder(main_dir_path: str, config=None, music_dirs: List[str] | None = None) -> List[str]:
    """Return recognized music filenames under the logical record directories."""
    roots = [os.path.normpath(p) for p in (music_dirs or []) if (p or "").strip()]
    if not roots and (main_dir_path or "").strip():
        roots = [os.path.normpath(main_dir_path)]

    matches: List[tuple[str, str]] = []
    seen_roots = set()
    for root_dir in roots:
        if not root_dir or root_dir.casefold() in seen_roots or not os.path.isdir(root_dir):
            continue
        seen_roots.add(root_dir.casefold())
        throttle_point(config)
        # The inventory phase already identified the music directories for this
        # show.  During postprocess, do not recursively walk an entire large root
        # just to build a missing-setlist placeholder; list files directly in the
        # recorded music directories.  This avoids a small re-inventory appearing
        # to hang while scanning a broad tree again.
        try:
            filenames = os.listdir(root_dir)
        except OSError:
            continue
        for filename in filenames:
            full_path = os.path.join(root_dir, filename)
            if os.path.isfile(full_path) and has_media_extension(filename, MEDIA_EXTENSIONS_FOR_PLACEHOLDER_SETLIST):
                matches.append((_placeholder_music_filename_sort_key(filename), filename))
    return [filename for _sort_key, filename in sorted(matches, key=lambda item: (item[0], item[1]))]


def _title_from_music_filename_for_generated_setlist(filename: str) -> str:
    stem = os.path.splitext(os.path.basename(str(filename or "")))[0]
    stem = re.sub(r"[_]+", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip()
    patterns = [
        r"(?i)^\s*(?:cd|disc|disk|d)\s*\d{1,2}\s*(?:t|track)\s*\d{1,3}\s*[.)_ -]+(?P<title>\S.*)$",
        r"(?i)^\s*(?:s|set)\s*\d{1,2}\s*(?:t|track)\s*\d{1,3}\s*[.)_ -]+(?P<title>\S.*)$",
        r"(?i)^.*?(?:^|[^A-Za-z0-9])(?:s|set)\s*\d{1,2}\s*(?:t|track)\s*\d{1,3}\s*[.)_ -]+(?P<title>\S.*)$",
        r"(?i)^.*?(?:^|[^A-Za-z0-9])(?:d|cd|disc|disk)\s*\d{1,2}\s*(?:t|track)\s*\d{1,3}\s*[.)_ -]+(?P<title>\S.*)$",
        r"^\s*\d{3}\s*[.)_ -]+(?P<title>\S.*)$",
        r"^\s*\d{1,3}\s*[.)_ -]+(?P<title>\S.*)$",
        r"(?i)^.*?t\s*\d{1,3}\s*[.)_ -]+(?P<title>\S.*)$",
    ]
    for pattern in patterns:
        match = re.match(pattern, stem)
        if match:
            title = compact_ws(match.group("title"))
            title = re.sub(r"(?<!\d)(?:19|20)\d{2}[-._ ]\d{1,2}[-._ ]\d{1,2}(?!\d)", "", title).strip(" -_.")
            return title or stem
    return stem or os.path.basename(str(filename or ""))


def _generated_marker_info_text(record: Dict[str, str], config=None) -> str:
    """Create the source-folder info-gen.txt text for a marker-only placeholder.

    Keep metadata explicit and list the exact media filenames. Unknown metadata
    fields are omitted rather than filled with placeholders. ``File:`` prefixes
    prevent numbered audio filenames from being mistaken for authored track
    titles if this generated file is selected on a later inventory.
    """
    lines: List[str] = []
    for label, key in (("Artist", "artist"), ("Date", "date"), ("Venue", "venue"), ("Location", "location")):
        value = compact_ws(record.get(key, ""))
        if value:
            lines.append(f"{label}: {value}")

    filenames = _iter_music_file_names_for_placeholder(
        record.get("main_dir_path", ""),
        config=config,
        music_dirs=_json_list_from_record(record, "music_dirs_json"),
    )
    if filenames and lines:
        lines.append("")
    lines.extend(f"File: {filename}" for filename in filenames)
    return "\n".join(lines).strip()


def _write_marker_info_gen(record: Dict[str, str], text: str, config=None) -> str:
    """Write info-gen only to a local folder or an explicitly selected UNC root."""
    main_dir = os.path.normpath(str(record.get("main_dir_path") or "").strip())
    allowed_roots = getattr(config, "allowed_unc_roots", ()) if config is not None else ()
    if not main_dir or (is_network_or_device_path(main_dir) and not authorized_unc_directory(main_dir, allowed_roots)) or not os.path.isdir(main_dir) or os.path.islink(main_dir):
        return ""
    target = os.path.join(main_dir, GENERATED_INFO_FILENAME)
    if os.path.lexists(target) and os.path.islink(target):
        return ""
    try:
        _write_text_file(target, text)
    except OSError:
        return ""
    return target


def _generated_missing_setlist_text(record: Dict[str, str], config=None) -> str:
    """Create a synthetic setlist when no usable setlist file exists."""
    lines: List[str] = []

    artist = (record.get("artist") or "").strip()
    date = (record.get("date") or "").strip()
    venue = (record.get("venue") or "").strip()
    location = (record.get("location") or "").strip()

    if artist:
        lines.append(artist)
    if date:
        lines.append(date)
    if venue:
        lines.append(venue)
    if location:
        lines.append(location)
    if record.get("event"):
        lines.append("Event: " + record["event"])
    if not lines:
        lines.append(PLACEHOLDER_SETLIST_TEXT)

    music_file_names = _iter_music_file_names_for_placeholder(
        record.get("main_dir_path", ""),
        config=config,
        music_dirs=_json_list_from_record(record, "music_dirs_json"),
    )
    if music_file_names:
        if lines:
            lines.append("")
        lines.append("TRACKS:")
        for idx, filename in enumerate(music_file_names, start=1):
            title = _title_from_music_filename_for_generated_setlist(filename)
            lines.append(f"{idx:02d}. {title}")

    return "\n".join(lines).strip()


def _safe_setlist_source_for_record(source_path: str, record: Dict[str, str] | None, config=None) -> bool:
    record = record or {}
    roots = []
    for key in ("main_dir_path", "original_main_dir_path"):
        base = str(record.get(key) or "").strip()
        if base:
            roots.append(os.path.dirname(os.path.normpath(base)))
    if is_network_or_device_path(source_path):
        selected = getattr(config, "allowed_unc_roots", ()) if config is not None else ()
        return is_safe_authorized_unc_file(source_path, selected)
    return is_safe_local_regular_file(source_path, roots)


def _export_setlist_text(source_path: str, record: Dict[str, str] | None = None, config=None) -> str:
    normalized = os.path.normpath(source_path or "")
    if not normalized or not _safe_setlist_source_for_record(normalized, record, config=config):
        return _generated_missing_setlist_text(record or {}, config=config)

    text = read_text_file_full(normalized)
    if setlist_text_requests_generated_from_music_files(text):
        generated = _generated_marker_info_text(record or {}, config=config)
        _write_marker_info_gen(record or {}, generated, config=config)
        return generated
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines).strip()
    return text or _generated_missing_setlist_text(record or {}, config=config)




def _normalize_setlist_text_for_dedupe(text: str) -> str:
    lines = [line.strip() for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(line for line in lines if line).casefold()


def _export_combined_setlist_text(record: Dict[str, str], config=None) -> str:
    sources = _setlist_source_paths_from_record(record)
    if not sources:
        return _generated_missing_setlist_text(record or {}, config=config)
    parts: List[str] = []
    seen_text = set()
    for source in sources:
        text = _export_setlist_text(source, record, config=config)
        key = _normalize_setlist_text_for_dedupe(text)
        if not key or key in seen_text:
            continue
        seen_text.add(key)
        parts.append(text.strip())
    if parts:
        return "\n\n".join(part for part in parts if part).strip()
    return _generated_missing_setlist_text(record or {}, config=config)

def _write_text_file(path_name: str, text: str) -> None:
    with open(path_name, "w", encoding="utf-8", newline="\n") as outfile:
        outfile.write(text)
        if not text.endswith("\n"):
            outfile.write("\n")




def _adjust_show_name_for_output(record: Dict[str, str]) -> str:
    original_artist = (record.get("artist") or "").strip()
    if original_artist and not standard_ascii_text(original_artist).strip():
        record["show_name"] = ""
        return ""
    for key in ("artist", "date", "venue", "location", "parentheticals", "album_name", "descriptor", "descriptor_source", "event", "show_name"):
        if record.get(key):
            record[key] = standard_ascii_text(record.get(key, ""))
    artist = (record.get("artist") or "").strip()
    date = (record.get("date") or "").strip()
    venue = (record.get("venue") or "").strip()
    location = (record.get("location") or "").strip()
    descriptor = (record.get("descriptor") or "").strip()
    parentheticals = (record.get("parentheticals") or "").strip()
    show_name = (record.get("show_name") or "").strip()
    conflicted = (record.get("show_in_conflict") or "").strip().casefold() == "yes"
    # Never invent a final identity for a conflicted record whose extractor did
    # not commit SHOW_NAME. Such a synthetic name can point at a real source
    # path while describing a show that never existed, corrupting bootlist.csv.
    if conflicted and not show_name:
        record["show_name"] = ""
        return ""
    if artist and not date and not show_name:
        date = "xxxx-xx-xx"
        record["date"] = date
    if not show_name and artist and date:
        event = event_component(record.get("event", ""), artist, venue, location, descriptor, parentheticals)
        show_name = " ".join(part for part in [artist, date, event, venue, location, descriptor] if part).strip()
    if show_name and parentheticals and not show_name.endswith(parentheticals):
        from tlo_text_utils import split_trailing_parenthetical_groups
        existing = split_trailing_parenthetical_groups(show_name)[1]
        suffix = split_trailing_parenthetical_groups(parentheticals)[1]
        missing = [item for item in suffix if item not in existing]
        show_name = " ".join([show_name, *(missing if suffix else [parentheticals])])
    record["show_name"] = show_name
    return show_name



def _record_has_blank_show(record: Dict[str, str]) -> bool:
    """Return True when a metadata record has no established SHOW_NAME."""
    artist = (record.get("artist") or "").strip()
    return not (record.get("show_name") or "").strip() or bool(artist and not standard_ascii_text(artist).strip())


def _blank_show_reason(record: Dict[str, str]) -> str:
    """Build a concise reason string for blank/unresolved metadata records."""
    reasons: List[str] = []
    if not (record.get("show_name") or "").strip():
        reasons.append("blank SHOW_NAME")
    if not (record.get("artist") or "").strip():
        reasons.append("blank ARTIST")
    if (record.get("show_in_conflict") or "").strip().casefold() == "yes":
        reasons.append("SHOW_IN_CONFLICT=yes")
    return "; ".join(reasons) or "unresolved metadata record"


def _collect_unidentified_paths_from_metadata(records: List[Dict[str, str]]) -> List[str]:
    """Collect paths that must appear in unidentifiedShows.txt from meta*.log records.

    This pass is independent of bootlist row generation. It prevents blank-show
    metadata records from being missed when row-building reconstructs, skips, or
    otherwise changes a record later in postprocess.
    """
    paths: List[str] = []
    for record in records:
        if _record_has_blank_show(record):
            main_dir_path = (record.get("main_dir_path") or "").strip()
            if main_dir_path:
                paths.append(main_dir_path)
    return paths


def _dedupe_paths(paths: List[str]) -> List[str]:
    seen = set()
    ordered: List[str] = []
    for path_name in paths:
        clean = (path_name or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            ordered.append(clean)
    return ordered


def _collect_addressed_paths_from_metadata(records: List[Dict[str, str]]) -> List[str]:
    """Return current-run source paths whose metadata now has a resolved show.

    ``unidentifiedShows.txt`` is persistent across runs.  When a path that was
    previously unresolved is processed again and now has a committed show
    identity, both its current and pre-rename/original path forms are considered
    addressed so the stale unresolved entry can be removed.
    """
    paths: List[str] = []
    for record in records:
        if _record_has_blank_show(record):
            continue
        for key in ("main_dir_path", "original_main_dir_path"):
            path_name = (record.get(key) or "").strip()
            if path_name:
                paths.append(path_name)
    return _dedupe_paths(paths)


POSTPROCESS_EXTREME_THREAD_CAP = 64


def _configured_max_workers(config) -> int:
    """Return the user-supplied Max Workers value, accepting legacy attr names.

    Current Config objects use max_workers.  The legacy maxWorkers fallback is kept as a
    defensive compatibility guard for older GUI/test harness objects so
    postprocess never ignores an explicit cap and attempts one thread per
    filename group.
    """
    for attr_name in ("max_workers", "maxWorkers"):
        try:
            value = int(getattr(config, attr_name, 0) or 0)
        except Exception:
            value = 0
        if value > 0:
            return value
    return 0


def _extreme_postprocess_default_workers(cpu_count: int, group_count: int) -> int:
    """Return the uncapped-by-mode but thread-safe extreme postprocess default.

    Extreme still queues every filename group as work, but it must not create
    one OS thread per group.  Use more workers than CPU-bound modes because this
    stage is mostly filesystem I/O, while keeping a hard safety ceiling.
    """
    io_workers = max(1, int(cpu_count or 1) * 4)
    return min(group_count, io_workers, POSTPROCESS_EXTREME_THREAD_CAP)


def _postprocess_worker_count(config, group_count: int) -> int:
    """Return postprocess worker count independent of search-path count.

    The inventory path-worker count is capped by queued search paths. A single
    search path can still produce many setlist/bootlist filename groups, so
    postprocess sizes its own pool. Filename groups remain the unit of work, but
    the ThreadPoolExecutor worker count must stay bounded.
    """
    try:
        group_count = int(group_count or 0)
    except Exception:
        group_count = 0
    if group_count < 2:
        return 1

    cpu_count = os.cpu_count() or 1
    mode = normalize_performance_mode(getattr(config, "performance_mode", "balanced"))
    if mode == "gentle":
        default_workers = 1
    elif mode == "balanced":
        default_workers = min(2, cpu_count, group_count)
    elif mode == "fast":
        default_workers = min(cpu_count, group_count)
    else:
        default_workers = _extreme_postprocess_default_workers(cpu_count, group_count)

    requested_max = _configured_max_workers(config)
    if requested_max > 0:
        if mode == "extreme":
            # In extreme mode, an explicit Max Workers value is the requested
            # postprocess pool size, still bounded by the number of filename
            # groups.  This keeps behavior deterministic on low-core hosts and
            # matches the user-facing meaning of "I asked for N workers."
            return max(1, min(requested_max, group_count))
        default_workers = min(default_workers, requested_max, group_count)
    return max(1, default_workers)


def _base_key_from_setlist_name(name: str) -> str:
    stem = os.path.splitext(str(name or ""))[0]
    stem = re.sub(r"\(alt\d+\)$", "", stem, flags=re.IGNORECASE)
    return stem.casefold()


def _existing_setlist_names_by_base(existing_setlist_names: Sequence[str] | None) -> Dict[str, List[str]]:
    by_base: Dict[str, List[str]] = defaultdict(list)
    for name in existing_setlist_names or []:
        clean = str(name or "").strip()
        if not clean:
            continue
        by_base[_base_key_from_setlist_name(clean)].append(clean)
    return dict(by_base)


def _prepare_record_for_bootlist_export(record: Dict[str, str]) -> Dict[str, str]:
    prepared = dict(record or {})
    show_name = _adjust_show_name_for_output(prepared)
    main_dir_path = (prepared.get("main_dir_path") or "").strip()
    artist = (prepared.get("artist") or "").strip()

    # Do not create setlist files for unresolved records. Previously this could
    # create bad placeholder setlists named only from Date + Venue/Location when
    # Artist was blank.
    if not artist and not show_name:
        prepared["_postprocess_skip_row"] = "yes"
        prepared["_postprocess_unidentified_path"] = main_dir_path
        prepared["_postprocess_base_key"] = f"__unresolved__:{main_dir_path.casefold()}:{id(prepared)}"
        return prepared
    if not show_name:
        prepared["_postprocess_skip_row"] = "yes"
        prepared["_postprocess_unidentified_path"] = main_dir_path
        prepared["_postprocess_base_key"] = f"__unresolved__:{main_dir_path.casefold()}:{id(prepared)}"
        return prepared

    base = _truncate_setlist_base(_setlist_base_from_record(prepared, fallback="Show"))
    prepared["_postprocess_setlist_base"] = base
    prepared["_postprocess_base_key"] = base.casefold()
    return prepared


def _build_bootlist_row_piece_for_base(
    prepared_records: List[Dict[str, str]],
    setlists_dir: str,
    existing_names_for_base: Sequence[str] | None = None,
    config=None,
) -> tuple[List[Dict[str, str]], List[str]]:
    """Build one conflict-free bootlist/setlist piece for a single filename base.

    All records in prepared_records share the same normalized/truncated setlist
    base.  Processing that group serially inside one worker prevents duplicate
    shows from spanning worker boundaries and avoids filename races.
    """
    used_names = set(existing_names_for_base or [])
    rows: List[Dict[str, str]] = []
    unidentified_paths: List[str] = []

    for record in prepared_records:
        throttle_point(config)
        if (record.get("_postprocess_skip_row") or "").strip().lower() == "yes":
            unidentified = (record.get("_postprocess_unidentified_path") or "").strip()
            if unidentified:
                unidentified_paths.append(unidentified)
            continue

        show_name = (record.get("show_name") or "").strip()
        main_dir_path = (record.get("main_dir_path") or "").strip()
        volume_label = (record.get("volume_label") or "").strip()
        base = (record.get("_postprocess_setlist_base") or "").strip() or _setlist_base_from_record(record, fallback="Show")
        setlist_text = _export_combined_setlist_text(record, config=config)
        setlist_name, should_write_setlist = _resolve_setlist_filename_for_text(base, setlists_dir, setlist_text, used_names)
        setlist_target = os.path.join(setlists_dir, setlist_name)
        if should_write_setlist:
            _write_text_file(setlist_target, setlist_text)
        canonical_path = main_dir_path
        if config is not None and getattr(config, "storage_identity_enabled", False):
            from tlo_storage_identities import stored_path
            canonical_path = stored_path(config.TLOHome, volume_label, main_dir_path)
        rows.append({
            "Show": show_name,
            "Setlist": setlist_name,
            "Volume": volume_label,
            "Path": canonical_path,
            "VolumePath": _format_bootlist_volume_path(volume_label, canonical_path),
            **{key: record.get(key, "") for key in RELATIONSHIP_FIELDS},
        })

    return rows, unidentified_paths


def _build_bootlist_rows_serial_groups(
    grouped_records: Dict[str, List[Dict[str, str]]],
    setlists_dir: str,
    config=None,
    existing_names_by_base: Dict[str, List[str]] | None = None,
) -> tuple[List[Dict[str, str]], List[str]]:
    rows: List[Dict[str, str]] = []
    unidentified_paths: List[str] = []
    total_records = sum(len(group) for group in grouped_records.values())
    progress_interval = max(1000, total_records // 10) if total_records else 0
    next_progress = progress_interval
    processed = 0

    for base_key in sorted(grouped_records):
        if is_cancel_requested() or bool(getattr(config, "cancel_requested", False)):
            raise KeyboardInterrupt
        group = grouped_records[base_key]
        piece_rows, piece_unidentified = _build_bootlist_row_piece_for_base(
            group,
            setlists_dir,
            existing_names_for_base=(existing_names_by_base or {}).get(base_key, []),
            config=config,
        )
        rows.extend(piece_rows)
        unidentified_paths.extend(piece_unidentified)
        processed += len(group)
        if total_records and (processed == total_records or (progress_interval and processed >= next_progress)):
            _postprocess_status(config, f"exporting setlists {processed}/{total_records}...")
            while progress_interval and next_progress <= processed:
                next_progress += progress_interval

    return rows, unidentified_paths


def _build_bootlist_rows_parallel_groups(
    grouped_records: Dict[str, List[Dict[str, str]]],
    setlists_dir: str,
    worker_count: int,
    config=None,
    existing_names_by_base: Dict[str, List[str]] | None = None,
) -> tuple[List[Dict[str, str]], List[str]]:
    rows: List[Dict[str, str]] = []
    unidentified_paths: List[str] = []
    total_records = sum(len(group) for group in grouped_records.values())
    progress_interval = max(1000, total_records // 10) if total_records else 0
    next_progress = progress_interval
    processed = 0

    _postprocess_status(
        config,
        f"parallel setlist/bootlist piece generation enabled: {worker_count} worker(s), {len(grouped_records)} filename group(s)",
    )

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        future_map = {
            executor.submit(
                _build_bootlist_row_piece_for_base,
                group,
                setlists_dir,
                (existing_names_by_base or {}).get(base_key, []),
                config,
            ): (base_key, len(group))
            for base_key, group in grouped_records.items()
        }
        for future in as_completed(future_map):
            if is_cancel_requested() or bool(getattr(config, "cancel_requested", False)):
                raise KeyboardInterrupt
            _base_key, group_size = future_map[future]
            piece_rows, piece_unidentified = future.result()
            rows.extend(piece_rows)
            unidentified_paths.extend(piece_unidentified)
            processed += group_size
            if total_records and (processed == total_records or (progress_interval and processed >= next_progress)):
                _postprocess_status(config, f"exporting setlists {processed}/{total_records}...")
                while progress_interval and next_progress <= processed:
                    next_progress += progress_interval

    return rows, unidentified_paths


def _build_bootlist_rows(records: List[Dict[str, str]], setlists_dir: str, config=None, existing_setlist_names: Sequence[str] | None = None) -> tuple[List[Dict[str, str]], List[str]]:
    prepared_records = [_prepare_record_for_bootlist_export(record) for record in records]
    grouped_records: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    for record in prepared_records:
        grouped_records[(record.get("_postprocess_base_key") or "").strip() or f"__record__:{id(record)}"].append(record)

    existing_names_by_base = _existing_setlist_names_by_base(existing_setlist_names)
    worker_count = _postprocess_worker_count(config, len(grouped_records))

    if worker_count > 1:
        rows, unidentified_paths = _build_bootlist_rows_parallel_groups(
            dict(grouped_records),
            setlists_dir,
            worker_count,
            config=config,
            existing_names_by_base=existing_names_by_base,
        )
    else:
        rows, unidentified_paths = _build_bootlist_rows_serial_groups(
            dict(grouped_records),
            setlists_dir,
            config=config,
            existing_names_by_base=existing_names_by_base,
        )

    _postprocess_status(config, f"stitching bootlist row pieces: {len(rows)} row(s) from {len(grouped_records)} piece(s)")
    rows.sort(key=lambda row: ((row["Show"] or "").casefold(), (row["Path"] or "").casefold(), (row["Setlist"] or "").casefold()))
    return rows, unidentified_paths

def _format_bootlist_volume_path(volume_label: str, path_name: str) -> str:
    return format_volume_path(volume_label, path_name)


def _write_setlist_identity_index(tlo_home: str, rows: List[Dict[str, str]]) -> str:
    """Preserve exact row-to-setlist associations across inventory/Add Shows writes."""
    index_path = os.path.join(tlo_home, "setlist-index.json")
    previous = {}
    try:
        with open(index_path, "r", encoding="utf-8") as infile:
            data = json.load(infile)
        if isinstance(data, list):
            previous = {
                (entry["show"], entry["volume_path"]): entry["setlist"]
                for entry in data if isinstance(entry, dict)
                and all(isinstance(entry.get(key), str) for key in ("show", "volume_path", "setlist"))
            }
    except (FileNotFoundError, ValueError, OSError, TypeError, KeyError):
        pass
    identities = []
    for row in rows:
        show = row["Show"]
        volume_path = row.get("VolumePath") or _format_bootlist_volume_path(row.get("Volume", ""), row.get("Path", ""))
        filename = row.get("Setlist") or previous.get((show, volume_path), "")
        if filename and os.path.basename(filename) == filename and filename.lower().endswith(".txt"):
            identities.append({"show": show, "volume_path": volume_path, "setlist": filename})
    import tempfile
    fd, temp = tempfile.mkstemp(prefix=".setlist-index-", suffix=".tmp", dir=tlo_home)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as outfile:
            json.dump(identities, outfile, ensure_ascii=False, indent=2)
            outfile.write("\n")
            outfile.flush()
            os.fsync(outfile.fileno())
        os.replace(temp, index_path)
    finally:
        if os.path.isfile(temp):
            os.remove(temp)
    return index_path


def _write_relationship_index(tlo_home, rows):
    path = os.path.join(tlo_home, "recording-relationships.json")
    prior = {}
    try:
        with open(path, encoding="utf-8") as infile:
            prior = {(entry["show"], entry["volume_path"]): entry for entry in json.load(infile)}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    entries = []
    for row in rows:
        volume_path = row.get("VolumePath") or _format_bootlist_volume_path(row.get("Volume", ""), row.get("Path", ""))
        if row.get("relationship_family"):
            entries.append({"volume_path": volume_path, "show": row["Show"],
                            **{key: row.get(key, "") for key in RELATIONSHIP_FIELDS}})
        elif "relationship_family" not in row and (row["Show"], volume_path) in prior:
            # Only historical rows without a new classification can inherit
            # old evidence. A newly unresolved record must clear stale labels.
            entries.append(prior[row["Show"], volume_path])
    import tempfile
    fd, temporary = tempfile.mkstemp(prefix=".recording-relationships-", suffix=".tmp", dir=tlo_home)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as outfile:
            json.dump(entries, outfile, ensure_ascii=False, indent=2)
            outfile.write("\n")
            outfile.flush()
            os.fsync(outfile.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def _write_bootlist_csv(tlo_home: str, rows: List[Dict[str, str]]) -> str:
    """Keep the two-column format, plus a stable setlist identity sidecar."""
    # One shared, formula-safe, fsync + atomic-replace implementation across
    # inventory, Add Shows and volume-reconciliation paths.
    _write_setlist_identity_index(tlo_home, rows)
    _write_relationship_index(tlo_home, rows)
    return write_bootlist_rows(tlo_home, rows)



def _unidentified_path_key(path_name: str) -> str:
    """Return a stable key for reconciling persistent unidentified-show paths."""
    clean = (path_name or "").strip()
    return normalize_path_for_compare(clean) if clean else ""


def _write_unidentified_shows(
    tlo_home: str,
    paths: List[str],
    *,
    addressed_paths: Sequence[str] | None = None,
) -> str:
    """Reconcile the persistent unresolved-show list without sorting it.

    Existing entries keep their original encounter order.  A prior entry is
    removed only when the same path (or its original pre-rename path) was
    processed in the current run and now has a resolved show identity.  Current
    unresolved paths always win over an addressed-path alias and are appended in
    current encounter order.
    """
    target = os.path.join(tlo_home, "unidentifiedShows.txt")
    current_paths = [(path or "").strip() for path in paths if (path or "").strip()]
    current_keys = {_unidentified_path_key(path) for path in current_paths}
    current_keys.discard("")
    addressed_keys = {_unidentified_path_key(path) for path in (addressed_paths or [])}
    addressed_keys.discard("")
    removable_keys = addressed_keys - current_keys

    seen_keys = set()
    ordered: List[str] = []

    if os.path.isfile(target):
        with open(target, "r", encoding="utf-8", errors="ignore") as infile:
            for raw_line in infile:
                clean = raw_line.strip()
                key = _unidentified_path_key(clean)
                if not clean or not key or key in removable_keys or key in seen_keys:
                    continue
                seen_keys.add(key)
                ordered.append(clean)

    for clean in current_paths:
        key = _unidentified_path_key(clean)
        if key and key not in seen_keys:
            seen_keys.add(key)
            ordered.append(clean)

    with open(target, "w", encoding="utf-8", newline="\n") as outfile:
        for path in ordered:
            outfile.write(path + "\n")
    return target


def _write_artists_not_in_database(tlo_home: str, artists: List[str]) -> str:
    """Merge missing artists into a persistent, encounter-ordered review list."""
    target = os.path.join(tlo_home, "artistsNotInDatabase.txt")
    seen = set()
    ordered: List[str] = []

    if os.path.isfile(target):
        with open(target, "r", encoding="utf-8", errors="ignore") as infile:
            for raw_line in infile:
                clean = compact_ws(raw_line)
                key = clean.casefold()
                if clean and key not in seen:
                    seen.add(key)
                    ordered.append(clean)

    for artist in artists:
        clean = compact_ws(artist)
        key = clean.casefold()
        if clean and key not in seen:
            seen.add(key)
            ordered.append(clean)

    with open(target, "w", encoding="utf-8", newline="\n") as outfile:
        for artist in ordered:
            outfile.write(artist + "\n")
    return target


def _write_copy_delete_issues(tlo_home: str, outcomes: list) -> str:
    """Run-scoped, independently published report; failed groups have no meta row."""
    import tempfile
    target = os.path.join(tlo_home, "copyDeleteSkipped.txt")
    fd, temporary = tempfile.mkstemp(prefix=".copy-delete-issues-", suffix=".tmp", dir=tlo_home)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as outfile:
            outfile.write("# Copy/Delete Original exceptions from the most recent completed inventory run.\n")
            outfile.write("# skipped = source retained or transfer failed; moved_untagged / moved_tag_review = destination requires tagging review.\n")
            for row in outcomes:
                if row.get("status") != "transferred":
                    outfile.write(json.dumps(row, ensure_ascii=False) + "\n")
            outfile.flush()
            os.fsync(outfile.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return target


def _write_copy_delete_reconciliation(tlo_home: str, outcomes: list) -> str:
    """One final outcome per source, with earlier issues retained as history."""
    import tempfile
    by_source = {}
    for row in outcomes:
        key = os.path.normcase(os.path.normpath(row["source"]))
        previous = by_source.get(key)
        result = dict(row)
        if previous:
            result["history"] = [*previous.get("history", []),
                                 {k: v for k, v in previous.items() if k != "history"}]
        by_source[key] = result
    counts = {}
    for row in by_source.values():
        status = row["status"]
        counts[status] = counts.get(status, 0) + 1
    target = os.path.join(tlo_home, "copyDeleteReconciliation.txt")
    fd, temporary = tempfile.mkstemp(prefix=".copy-delete-reconciliation-", suffix=".tmp", dir=tlo_home)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as outfile:
            outfile.write("# Copy/Delete Original: final outcome per source in the completed inventory run.\n")
            outfile.write("# " + json.dumps({"total_sources": len(by_source), "status_counts": counts}) + "\n")
            for row in by_source.values():
                outfile.write(json.dumps(row, ensure_ascii=False) + "\n")
            outfile.flush()
            os.fsync(outfile.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return target


def _collect_artists_not_in_database(records: List[Dict[str, str]]) -> List[str]:
    return [
        compact_ws(record.get("artist_not_in_database", ""))
        for record in records
        if compact_ws(record.get("artist_not_in_database", ""))
    ]


def _conflict_log_paths(tlo_home: str) -> List[str]:
    logs_dir = logs_dir_for_home(tlo_home)
    return scandir_matching_files(logs_dir, "conf*.log")


def _write_conflict_summary_log(tlo_home: str, records: List[Dict[str, str]] | None = None, *, current_tokens: Sequence[str] | None = None) -> str:
    """Write summary.log with conflicts plus blank/unresolved metadata records."""
    logs_dir = logs_dir_for_home(tlo_home)
    os.makedirs(logs_dir, exist_ok=True)
    target = os.path.join(logs_dir, "summary.log")
    entries: List[str] = []

    for log_path in _conflict_log_paths(tlo_home):
        source_name = os.path.basename(log_path)
        current_search_path = ""
        with open(log_path, "r", encoding="utf-8", errors="ignore") as infile:
            for raw_line in infile:
                line = raw_line.rstrip("\r\n")
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.startswith("#"):
                    if "for search path:" in stripped:
                        current_search_path = stripped.split("for search path:", 1)[1].strip()
                    continue
                if stripped.startswith("SEARCH_PATH:"):
                    current_search_path = stripped.split(":", 1)[1].strip()
                    continue
                entries.append(f"{source_name} | {current_search_path} | {stripped}")

    for record in records or []:
        if _record_has_blank_show(record):
            main_dir_path = (record.get("main_dir_path") or "").strip()
            if main_dir_path:
                entries.append(f"meta*.log | {main_dir_path} | BLANK_SHOW_RECORD: {_blank_show_reason(record)}")

    # A summary of this run must not borrow counts from other volumes.  None
    # retains the historical aggregation for legacy direct callers; an explicit
    # empty sequence deliberately means no known current-run token.
    renamed = skipped = 0
    current_tag_names = None if current_tokens is None else {
        f"tags{token}.txt" for token in current_tokens
    }
    for tag_log in scandir_matching_files(logs_dir, "tags*.txt"):
        if current_tag_names is not None and os.path.basename(tag_log) not in current_tag_names:
            continue
        with open(tag_log, "r", encoding="utf-8", errors="backslashreplace") as infile:
            for line in infile:
                match = re.search(r"RENAME_COMPLIANTLY_SUMMARY:\s*renamed=(\d+)\s+skipped=(\d+)", line)
                if match:
                    renamed += int(match.group(1))
                    skipped += int(match.group(2))
    if renamed or skipped:
        entries.append(f"Rename Compliantly: {renamed} renamed, {skipped} skipped "
                       "(see tag error logs for skip reasons)")

    # Keep the summary log stable and readable if the same blank show is also
    # present in a conflict log.
    entries = list(dict.fromkeys(entries))

    with open(target, "w", encoding="utf-8", newline="\n") as outfile:
        outfile.write("# summaryLog: consolidated conflict and unresolved blank-show entries from TLOHome/logs\n")
        if entries:
            for entry in entries:
                outfile.write(entry + "\n")
        else:
            outfile.write("No conflicts or unresolved blank shows found.\n")
    return target



def _existing_setlist_names(setlists_dir: str) -> List[str]:
    if not os.path.isdir(setlists_dir):
        return []
    try:
        return [
            name for name in os.listdir(setlists_dir)
            if name.lower().endswith(SETLIST_EXTENSION)
            and os.path.isfile(os.path.join(setlists_dir, name))
        ]
    except OSError:
        return []


def _remove_replaced_setlists(tlo_home: str, replaced_rows: Sequence[Dict[str, str]], kept_rows: Sequence[Dict[str, str]]) -> None:
    """Remove setlist files that only belonged to rows being replaced.

    This is indexed once by filename rather than globbing the entire setlists
    directory once per replaced show.  It keeps postprocess fast for a small
    re-inventory against a large existing TLOHome/setlists folder.
    """
    setlists_dir = os.path.join(tlo_home, "setlists")
    if not os.path.isdir(setlists_dir) or not replaced_rows:
        return
    kept_shows = {(row.get("Show") or "").strip().casefold() for row in kept_rows}
    kept_bases = [
        _normalized_setlist_base((row.get("Show") or "").strip(), fallback="Show")
        for row in kept_rows
        if (row.get("Show") or "").strip()
    ]
    names = _existing_setlist_names(setlists_dir)
    to_remove = set()
    for row in replaced_rows:
        show = (row.get("Show") or "").strip()
        if not show or show.casefold() in kept_shows:
            continue
        base = _normalized_setlist_base(show, fallback="Show")
        for name in names:
            if not is_setlist_family_name(name, base, SETLIST_EXTENSION):
                continue
            # A filename belonging to any retained show always wins over a
            # removal candidate.  This is mostly redundant once prefix matching
            # is gone, but protects unusual sanitized-name collisions.
            if any(is_setlist_family_name(name, kept_base, SETLIST_EXTENSION) for kept_base in kept_bases):
                continue
            to_remove.add(name)
    for name in sorted(to_remove, key=str.casefold):
        path = os.path.join(setlists_dir, name)
        try:
            os.remove(path)
        except OSError as exc:
            # Setlist cleanup failure is observable instead of silently ignored.
            print(f"WARNING: Could not remove replaced setlist {path}: {exc}")


def _is_reinventory_action(action) -> bool:
    """Return True only for re-inventory/replace decisions.

    Path-policy decisions include non-overlapping new search paths.  Those are
    not user actions and must not be normalized with normalize_volume_action(),
    because normalize_volume_action intentionally accepts only prompt choices
    such as skip or re-inventory.
    """
    text = str(action or "").strip().lower()
    return text in {
        "reinventory",
        "re-inventory",
        "re_inventory",
        "re inventory",
        "r",
        "overwrite",
        "over",
        "replace",
        "o",
        "append",
        "add",
        "a",
    }


def _overwrite_path_scopes(config) -> List[Dict[str, str]]:
    scopes: List[Dict[str, str]] = []
    for item in list(getattr(config, "inventory_path_actions", []) or []):
        if not _is_reinventory_action(item.get("action") or ""):
            continue
        scopes.append({
            "volume_key": volume_key(item.get("volume", "")),
            "path": item.get("path", ""),
            "path_key": normalize_path_for_compare(item.get("path", "")),
        })
    if scopes:
        return scopes

    # Compatibility fallback for older callers/tests that only provide the old
    # volume action map. This path keeps the pre-v207 volume-wide behavior.
    actions = dict(getattr(config, "inventory_volume_actions", {}) or {})
    for key, action in actions.items():
        raw_action = str(action or "").strip().lower()
        if raw_action in {"reinventory", "re-inventory", "re_inventory", "re inventory", "r", "overwrite", "over", "replace", "o"}:
            scopes.append({"volume_key": str(key or "").casefold(), "path": "", "path_key": ""})
    return scopes


def _row_matches_reinventory_scope(row: Dict[str, str], scope: Dict[str, str]) -> bool:
    volume = (row.get("Volume") or "").strip()
    path = (row.get("Path") or "").strip()
    if row.get("VolumePath") and (not volume or not path):
        parsed_volume, parsed_path = parse_volume_path_value(row.get("VolumePath") or "")
        volume = volume or parsed_volume
        path = path or parsed_path
    if volume_key(volume) != (scope.get("volume_key") or ""):
        return False
    scope_path = scope.get("path") or ""
    if not scope_path:
        return True
    if scope.get("exact_only"):
        return normalize_path_for_compare(path) == normalize_path_for_compare(scope_path)
    return path_is_same_or_under(path, scope_path)


def _copy_delete_exact_replacement_scopes(config, records) -> List[Dict[str, str]]:
    """Return exact destination rows attributable to this Copy/Delete run.

    A Copy/Delete destination parent is a container, never a subtree replacement
    scope.  Exact paths produced by the current run are safe to replace if a
    stale bootlist row already names that same destination path.
    """
    decisions = [
        item for item in list(getattr(config, "inventory_path_actions", []) or [])
        if str(item.get("copy_mode") or "").strip().lower() == "copy-delete"
    ]
    if not decisions or not records:
        return []

    scopes: List[Dict[str, str]] = []
    seen = set()
    for item in decisions:
        destination = str(item.get("copy_destination") or item.get("path") or "").strip()
        destination_key = normalize_path_for_compare(destination) if destination else ""
        vkey = volume_key(item.get("volume", ""))
        for record in records:
            record_path = str((record.get("main_dir_path", "") if isinstance(record, dict)
                               else getattr(record, "main_dir_path", "")) or "").strip()
            if not record_path:
                continue
            if destination_key and not path_is_same_or_under(record_path, destination):
                continue
            if getattr(config, "storage_identity_enabled", False):
                from tlo_storage_identities import stored_path
                record_path = stored_path(config.TLOHome, item.get("volume", ""), record_path)
            key = (vkey, normalize_path_for_compare(record_path))
            if key in seen:
                continue
            seen.add(key)
            scopes.append({
                "volume_key": vkey,
                "path": record_path,
                "path_key": key[1],
                "exact_only": True,
            })
    return scopes


def _existing_rows_for_postprocess(config, records=None) -> tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    existing_rows = read_bootlist_rows(config.TLOHome)
    if not existing_rows:
        return [], []
    scopes = _overwrite_path_scopes(config)
    scopes.extend(_copy_delete_exact_replacement_scopes(config, records))
    if not scopes and not (getattr(config, "inventory_volume_actions", {}) or getattr(config, "inventory_path_actions", None)):
        # Legacy/full-refresh behavior: if no policy was established, do not keep
        # previous bootlist rows.
        return [], existing_rows
    kept_rows: List[Dict[str, str]] = []
    replaced_rows: List[Dict[str, str]] = []
    for row in existing_rows:
        if any(_row_matches_reinventory_scope(row, scope) for scope in scopes):
            replaced_rows.append(row)
        else:
            kept_rows.append(dict(row))
    return kept_rows, replaced_rows




def _reinventory_scope_descriptions(config) -> List[str]:
    descriptions: List[str] = []
    for scope in _overwrite_path_scopes(config):
        volume = str(scope.get("volume_key") or "").strip()
        path = str(scope.get("path") or "").strip()
        descriptions.append(f"[{volume}] {path}".strip())
    return descriptions


def _bootlist_row_parts(row: Dict[str, str]) -> Dict[str, str]:
    volume = str(row.get("Volume") or "").strip()
    path = str(row.get("Path") or "").strip()
    if row.get("VolumePath") and (not volume or not path):
        parsed_volume, parsed_path = parse_volume_path_value(str(row.get("VolumePath") or ""))
        volume = volume or parsed_volume
        path = path or parsed_path
    return {
        "show": str(row.get("Show") or "").strip(),
        "volume": volume,
        "volume_key": volume_key(volume),
        "path": path,
        "path_key": normalize_path_for_compare(path),
        "volume_path": format_volume_path(volume, path),
    }


def _record_aggregated_member_paths(record: Dict[str, str]) -> List[str]:
    """Exact discovered media directories owned by one logical show root.

    Include their pre-rename paths, reconstructed from the recorded root move
    and preserved relative paths. Never claim arbitrary descendants of a root.
    """
    current = str(record.get("main_dir_path") or "").strip()
    original = str(record.get("original_main_dir_path") or "").strip()
    if not current:
        return []
    members = []
    for path in _json_list_from_record(record, "music_dirs_json"):
        if (normalize_path_for_compare(path) == normalize_path_for_compare(current)
                or not path_is_same_or_under(path, current)):
            continue
        try:
            relative = os.path.relpath(path, current)
        except ValueError:
            continue
        if relative == os.pardir or relative.startswith(os.pardir + os.sep):
            continue
        members.append(path)
        if original:
            members.append(os.path.normpath(os.path.join(original, relative)))
    return list(dict.fromkeys(members))


def _record_reconciliation_paths(records: Sequence[Dict[str, str]]) -> Dict[tuple[str, str], List[tuple[str, str]]]:
    """Map original row identity to current paths/shows after this run's mutations."""
    result: Dict[tuple[str, str], List[tuple[str, str]]] = defaultdict(list)
    for record in records or []:
        volume = str(record.get("volume_label") or "").strip()
        current_path = str(record.get("main_dir_path") or "").strip()
        original_path = str(record.get("original_main_dir_path") or "").strip()
        if not original_path or not current_path:
            continue
        original_key = normalize_path_for_compare(original_path)
        current_key = normalize_path_for_compare(current_path)
        if not original_key or original_key == current_key:
            continue
        key = (volume_key(volume), original_key)
        value = (current_key, str(record.get("show_name") or "").strip())
        if value not in result[key]:
            result[key].append(value)
    return result


def _path_matches_any(path_name: str, candidates: Sequence[str]) -> bool:
    key = normalize_path_for_compare(path_name)
    if not key:
        return False
    for candidate in candidates or []:
        candidate_key = normalize_path_for_compare(candidate)
        if candidate_key and candidate_key == key:
            return True
    return False


def _build_reinventory_entry_dispositions(
    replaced_rows: Sequence[Dict[str, str]],
    records: Sequence[Dict[str, str]],
    new_rows: Sequence[Dict[str, str]],
    unidentified_paths: Sequence[str],
    corruption_removed_paths: Sequence[str],
) -> tuple[List[Dict[str, object]], List[Dict[str, object]], Dict[str, int]]:
    """Account for previous rows individually and identify unexplained new rows.

    This is deliberately evidence-based.  A row is called renamed only when a
    current metadata record preserved its original path.  Split/merge/regrouped
    labels use same-volume path ancestry.  Anything without one of those
    explanations is explicitly MISSING rather than being silently inferred.
    """
    old_parts = [_bootlist_row_parts(row) for row in replaced_rows]
    new_parts = [_bootlist_row_parts(row) for row in new_rows]
    old_counts: Dict[tuple[str, str], int] = defaultdict(int)
    new_counts: Dict[tuple[str, str], int] = defaultdict(int)
    for item in old_parts:
        old_counts[(item["volume_key"], item["path_key"])] += 1
    for item in new_parts:
        new_counts[(item["volume_key"], item["path_key"])] += 1

    rename_map = _record_reconciliation_paths(records)
    member_map: Dict[tuple[str, str], set[str]] = defaultdict(set)
    for record in records:
        current_key = normalize_path_for_compare(record.get("main_dir_path", ""))
        for path in _record_aggregated_member_paths(record):
            member_map[(volume_key(record.get("volume_label", "")), normalize_path_for_compare(path))].add(current_key)
    referenced_current: set[int] = set()
    details: List[Dict[str, object]] = []
    counts: Dict[str, int] = defaultdict(int)

    for old in old_parts:
        old_key = (old["volume_key"], old["path_key"])
        status = "MISSING"
        reason = "no current bootlist row or recorded terminal disposition matched this previous row"
        current_indexes: List[int] = []

        exact = [
            index for index, current in enumerate(new_parts)
            if current["volume_key"] == old["volume_key"] and current["path_key"] == old["path_key"]
        ]
        if exact:
            current_indexes = exact
            if old_counts[old_key] > new_counts[old_key]:
                status = "MERGED"
                reason = "multiple previous rows now resolve to fewer current rows at the same path"
            elif new_counts[old_key] > old_counts[old_key]:
                status = "SPLIT"
                reason = "the same physical path now produces more current rows than the previous inventory"
            else:
                same_show = next(
                    (index for index in exact if new_parts[index]["show"].casefold() == old["show"].casefold()),
                    None,
                )
                if same_show is not None:
                    current_indexes = [same_show]
                    status = "UNCHANGED"
                    reason = "same volume/path and same Show value"
                else:
                    current_indexes = [exact[0]]
                    status = "METADATA_CHANGED"
                    reason = "same volume/path but the Show value changed"
        else:
            renamed_targets = rename_map.get(old_key, [])
            if renamed_targets:
                target_keys = {target_key for target_key, _show in renamed_targets}
                mapped = [
                    index for index, current in enumerate(new_parts)
                    if current["volume_key"] == old["volume_key"] and current["path_key"] in target_keys
                ]
                if mapped:
                    current_indexes = mapped
                    same_show = any(new_parts[index]["show"].casefold() == old["show"].casefold() for index in mapped)
                    status = "RENAMED" if same_show else "RENAMED_METADATA_CHANGED"
                    reason = "current metadata preserved this previous path as ORIGINAL_MAIN_DIR_PATH"

            if not current_indexes and old_key in member_map:
                mapped = [index for index, current in enumerate(new_parts)
                          if current["volume_key"] == old["volume_key"]
                          and current["path_key"] in member_map[old_key]]
                if len(mapped) == 1:
                    current_indexes = mapped
                    status = "MERGED"
                    reason = "discovered media part belongs to the current logical show root (including recorded root rename)"

            if not current_indexes:
                descendants = [
                    index for index, current in enumerate(new_parts)
                    if current["volume_key"] == old["volume_key"]
                    and current["path_key"] != old["path_key"]
                    and path_is_same_or_under(current["path"], old["path"])
                ]
                ancestors = [
                    index for index, current in enumerate(new_parts)
                    if current["volume_key"] == old["volume_key"]
                    and current["path_key"] != old["path_key"]
                    and path_is_same_or_under(old["path"], current["path"])
                ]
                if len(descendants) >= 2:
                    current_indexes = descendants
                    status = "SPLIT"
                    reason = "one previous path now contains multiple current inventory rows"
                elif len(descendants) == 1:
                    current_indexes = descendants
                    status = "REGROUPED"
                    reason = "the previous show root is now represented by a descendant current row"
                elif ancestors:
                    # Prefer the nearest containing current root for display.
                    ancestors.sort(key=lambda index: len(new_parts[index]["path_key"]), reverse=True)
                    current_indexes = [ancestors[0]]
                    status = "MERGED"
                    reason = "the previous path is now contained by a broader current inventory row"

            if not current_indexes and _path_matches_any(old["path"], corruption_removed_paths):
                status = "CORRUPTION_REMOVED"
                reason = "this run recorded the show root as removed for corruption before metadata output"
            elif not current_indexes and _path_matches_any(old["path"], unidentified_paths):
                status = "UNRESOLVED"
                reason = "this run recorded the path as unresolved and omitted it from bootlist.csv"

        referenced_current.update(current_indexes)
        current_rows = [new_parts[index] for index in current_indexes]
        counts[status] += 1
        details.append({
            "status": status,
            "old_show": old["show"],
            "old_volume_path": old["volume_path"],
            "current": current_rows,
            "reason": reason,
        })

    new_only: List[Dict[str, object]] = []
    for index, current in enumerate(new_parts):
        if index in referenced_current:
            continue
        new_only.append({
            "status": "NEW",
            "show": current["show"],
            "volume_path": current["volume_path"],
            "reason": "current bootlist row has no previous-row disposition in this re-inventory scope",
        })
    counts["NEW"] = len(new_only)
    return details, new_only, dict(counts)


def _build_reinventory_reconciliation(
    config,
    replaced_rows: Sequence[Dict[str, str]],
    records: Sequence[Dict[str, str]],
    new_rows: Sequence[Dict[str, str]],
    unidentified_paths: Sequence[str],
) -> Dict[str, object]:
    scopes = _reinventory_scope_descriptions(config)
    if not scopes:
        return {}
    previous = len(replaced_rows)
    prepared = int(getattr(config, "current_show_groups_prepared", len(records)) or 0)
    processed = len(records)
    corruption_removed = int(getattr(config, "current_corruption_groups_removed", 0) or 0)
    corruption_removed_paths = list(_dedupe_paths(list(getattr(config, "current_corruption_removed_paths", []) or [])))
    stage3_omitted = max(0, prepared - processed)
    current_rows = len(new_rows)
    unresolved_omitted = max(0, processed - current_rows)
    details, new_only, disposition_counts = _build_reinventory_entry_dispositions(
        replaced_rows,
        records,
        new_rows,
        unidentified_paths,
        corruption_removed_paths,
    )
    return {
        "scopes": scopes,
        "previous_rows_replaced": previous,
        "groups_prepared": prepared,
        "prepared_vs_previous_delta": prepared - previous,
        "stage3_records": processed,
        "stage3_groups_omitted": stage3_omitted,
        "corruption_groups_removed": corruption_removed,
        "corruption_removed_paths": corruption_removed_paths,
        "final_new_rows": current_rows,
        "unresolved_rows_omitted": unresolved_omitted,
        "unidentified_paths": list(_dedupe_paths(list(unidentified_paths or []))),
        "net_replacement_row_change": current_rows - previous,
        "entry_dispositions": details,
        "new_only_rows": new_only,
        "disposition_counts": disposition_counts,
    }


def _format_reinventory_reconciliation_lines(data: Dict[str, object], *, include_details: bool = False) -> List[str]:
    if not data:
        return []
    lines = [
        "Re-inventory reconciliation",
        "---------------------------",
    ]
    for scope in data.get("scopes", []) or []:
        lines.append(f"Scope: {scope}")
    lines.extend([
        f"Previous bootlist rows replaced: {data.get('previous_rows_replaced', 0)}",
        f"Stage 2 groups prepared: {data.get('groups_prepared', 0)}",
        f"Prepared-vs-previous delta: {int(data.get('prepared_vs_previous_delta', 0)):+d}",
        f"Stage 3 metadata records: {data.get('stage3_records', 0)}",
        f"Stage 3 groups omitted before metadata output: {data.get('stage3_groups_omitted', 0)}",
        f"Groups removed for corruption: {data.get('corruption_groups_removed', 0)}",
        f"Final new bootlist rows: {data.get('final_new_rows', 0)}",
        f"Unresolved records omitted from bootlist: {data.get('unresolved_rows_omitted', 0)}",
        f"Net replacement-row change: {int(data.get('net_replacement_row_change', 0)):+d}",
    ])
    disposition_counts = dict(data.get("disposition_counts", {}) or {})
    if disposition_counts:
        lines.append("Previous-row disposition counts:")
        for status in (
            "UNCHANGED", "METADATA_CHANGED", "RENAMED", "RENAMED_METADATA_CHANGED",
            "SPLIT", "MERGED", "REGROUPED", "CORRUPTION_REMOVED", "UNRESOLVED", "MISSING", "NEW",
        ):
            if disposition_counts.get(status, 0):
                label = "Current rows with no previous-row match" if status == "NEW" else status
                lines.append(f"  {label}: {disposition_counts[status]}")
    unidentified = list(data.get("unidentified_paths", []) or [])
    if unidentified:
        lines.append("Current unresolved paths:")
        lines.extend(f"  {path}" for path in unidentified)
    corrupt_paths = list(data.get("corruption_removed_paths", []) or [])
    if corrupt_paths:
        lines.append("Current corruption-removed paths:")
        lines.extend(f"  {path}" for path in corrupt_paths)

    if not include_details:
        return lines

    details = list(data.get("entry_dispositions", []) or [])
    if details:
        lines.extend(["", "Previous-row dispositions", "-------------------------"])
        for index, item in enumerate(details, start=1):
            lines.append(f"[{index}] STATUS: {item.get('status', 'MISSING')}")
            lines.append(f"  OLD SHOW: {item.get('old_show', '')}")
            lines.append(f"  OLD PATH: {item.get('old_volume_path', '')}")
            for current in item.get("current", []) or []:
                lines.append(f"  CURRENT SHOW: {current.get('show', '')}")
                lines.append(f"  CURRENT PATH: {current.get('volume_path', '')}")
            lines.append(f"  REASON: {item.get('reason', '')}")

    new_only = list(data.get("new_only_rows", []) or [])
    if new_only:
        lines.extend(["", "Current rows with no previous-row disposition", "-----------------------------------------"])
        for index, item in enumerate(new_only, start=1):
            lines.append(f"[{index}] STATUS: NEW")
            lines.append(f"  CURRENT SHOW: {item.get('show', '')}")
            lines.append(f"  CURRENT PATH: {item.get('volume_path', '')}")
            lines.append(f"  REASON: {item.get('reason', '')}")
    return lines


def _write_reinventory_delta_log(tlo_home: str, data: Dict[str, object]) -> str:
    if not data:
        return ""
    logs_dir = os.path.join(tlo_home, "logs")
    os.makedirs(logs_dir, exist_ok=True)
    target = os.path.join(logs_dir, "reinventoryDelta.log")
    with open(target, "a", encoding="utf-8", newline="\n") as outfile:
        outfile.write(f"=== {datetime.now().isoformat(timespec='seconds')} ===\n")
        for line in _format_reinventory_reconciliation_lines(data, include_details=True):
            outfile.write(line + "\n")
        outfile.write("\n")
    return target


def _append_reinventory_reconciliation_to_summary(summary_path: str, data: Dict[str, object]) -> None:
    if not summary_path or not data:
        return
    with open(summary_path, "a", encoding="utf-8", newline="\n") as outfile:
        outfile.write("\n")
        for line in _format_reinventory_reconciliation_lines(data):
            outfile.write(line + "\n")

def postprocess_metadata_outputs(config) -> Dict[str, int | str]:
    timing_entries: List[tuple[str, float]] = []
    overall_started = time.monotonic()

    _postprocess_status(config, "reading metadata logs...")
    stage_started = time.monotonic()
    current_tokens = list(getattr(config, "current_run_log_tokens", []) or [])
    runtime_records = getattr(config, "current_metadata_records", None)
    runtime_records_ready = bool(getattr(config, "current_metadata_records_ready", False))
    if isinstance(runtime_records, list) and (runtime_records or runtime_records_ready):
        records = _normalize_metadata_records_for_postprocess(runtime_records)
        elapsed = _record_postprocess_timing(timing_entries, "use in-memory metadata records", stage_started)
        _postprocess_status(config, f"using in-memory metadata records complete: {len(records)} record(s) ({_format_elapsed_seconds(elapsed)})")
    else:
        records = _parse_show_metadata_logs(config.TLOHome, tokens=current_tokens or None)
        elapsed = _record_postprocess_timing(timing_entries, "read metadata logs", stage_started)
        token_note = f" from {len(current_tokens)} current log token(s)" if current_tokens else ""
        _postprocess_status(config, f"reading metadata logs complete: {len(records)} record(s){token_note} ({_format_elapsed_seconds(elapsed)})")

    _postprocess_status(config, "collecting unresolved paths...")
    stage_started = time.monotonic()
    metadata_unidentified_paths = _collect_unidentified_paths_from_metadata(records)
    # Full walk_trees merges all per-root worker outcomes. A direct
    # run_search_path caller has just the single scope list.
    copy_delete_outcomes = list(getattr(config, "current_copy_delete_outcomes", []) or
                                getattr(config, "current_search_copy_delete_outcomes", []) or [])
    metadata_unidentified_paths.extend(
        row["source"] for row in copy_delete_outcomes
        if row.get("status") == "skipped" and row.get("unidentified") and row.get("source")
    )
    elapsed = _record_postprocess_timing(timing_entries, "collect unresolved paths", stage_started)
    _postprocess_status(config, f"collecting unresolved paths complete: {len(metadata_unidentified_paths)} path(s) ({_format_elapsed_seconds(elapsed)})")

    _postprocess_status(config, "resolving existing bootlist and volume policy...")
    stage_started = time.monotonic()
    existing_rows_to_keep, existing_rows_to_replace = _existing_rows_for_postprocess(config, records=records)
    elapsed = _record_postprocess_timing(timing_entries, "resolve existing bootlist and volume policy", stage_started)
    _postprocess_status(config, f"existing bootlist/volume policy complete: keep {len(existing_rows_to_keep)}, replace {len(existing_rows_to_replace)} ({_format_elapsed_seconds(elapsed)})")

    if getattr(config, "storage_identity_enabled", False):
        from tlo_inventory_guard import check_final_inventory_loss, archive_inventory_metadata
        check_final_inventory_loss(config, existing_rows_to_replace, records)
        if existing_rows_to_replace:
            archive_inventory_metadata(config)
    _postprocess_status(config, "preparing setlists directory...")
    stage_started = time.monotonic()
    preserve_existing_setlists = bool(existing_rows_to_keep)
    setlists_dir = _prepare_setlists_dir(config.TLOHome, clear_existing=not preserve_existing_setlists)
    if existing_rows_to_replace:
        _remove_replaced_setlists(config.TLOHome, existing_rows_to_replace, existing_rows_to_keep)
    existing_setlist_names = _existing_setlist_names(setlists_dir) if preserve_existing_setlists else []
    elapsed = _record_postprocess_timing(timing_entries, "prepare setlists directory", stage_started)
    _postprocess_status(config, f"preparing setlists directory complete: {len(existing_setlist_names)} existing setlist name(s) tracked ({_format_elapsed_seconds(elapsed)})")

    _postprocess_status(config, "exporting setlists and building bootlist rows...")
    stage_started = time.monotonic()
    rows, row_unidentified_paths = _build_bootlist_rows(records, setlists_dir, config=config, existing_setlist_names=existing_setlist_names)
    elapsed = _record_postprocess_timing(timing_entries, "export setlists and build bootlist rows", stage_started)
    _postprocess_status(config, f"exporting setlists and building bootlist rows complete: wrote/reused {len(rows)} row(s) ({_format_elapsed_seconds(elapsed)})")

    current_unidentified_paths = _dedupe_paths(metadata_unidentified_paths + row_unidentified_paths)
    reconciliation_records = records
    if getattr(config, "storage_identity_enabled", False):
        from tlo_storage_identities import stored_path
        reconciliation_records = [
            dict(record, music_dirs_json=json.dumps([
                stored_path(config.TLOHome, record.get("volume_label", ""), path)
                for path in _json_list_from_record(record, "music_dirs_json")], ensure_ascii=False),
                 **{field: stored_path(config.TLOHome, record.get("volume_label", ""), record[field])
                    for field in ("main_dir_path", "original_main_dir_path") if record.get(field)})
            for record in records
        ]
    reinventory_reconciliation = _build_reinventory_reconciliation(
        config, existing_rows_to_replace, reconciliation_records, rows, current_unidentified_paths
    )
    reinventory_delta_log = _write_reinventory_delta_log(config.TLOHome, reinventory_reconciliation)
    if reinventory_reconciliation:
        _postprocess_status(
            config,
            "re-inventory reconciliation: "
            f"previous {reinventory_reconciliation['previous_rows_replaced']} | "
            f"prepared {reinventory_reconciliation['groups_prepared']} | "
            f"stage3 {reinventory_reconciliation['stage3_records']} | "
            f"corruption removed {reinventory_reconciliation['corruption_groups_removed']} | "
            f"unresolved omitted {reinventory_reconciliation['unresolved_rows_omitted']} | "
            f"new rows {reinventory_reconciliation['final_new_rows']} | "
            f"net {int(reinventory_reconciliation['net_replacement_row_change']):+d}",
        )

    _postprocess_status(config, "writing bootlist.csv...")
    stage_started = time.monotonic()
    final_rows = list(existing_rows_to_keep) + rows
    csv_path = _write_bootlist_csv(config.TLOHome, final_rows)
    elapsed = _record_postprocess_timing(timing_entries, "write bootlist.csv", stage_started)
    _postprocess_status(config, f"writing bootlist.csv complete: {len(final_rows)} total row(s) ({_format_elapsed_seconds(elapsed)})")

    _postprocess_status(config, "writing unidentifiedShows.txt...")
    stage_started = time.monotonic()
    unidentified_paths = current_unidentified_paths
    addressed_paths = _collect_addressed_paths_from_metadata(records)
    unidentified_path = _write_unidentified_shows(
        config.TLOHome, unidentified_paths, addressed_paths=addressed_paths
    )
    copy_delete_path = _write_copy_delete_issues(config.TLOHome, copy_delete_outcomes)
    reconciliation_path = _write_copy_delete_reconciliation(config.TLOHome, copy_delete_outcomes)
    exceptions = sum(row.get("status") != "transferred" for row in copy_delete_outcomes)
    _postprocess_status(config, f"Copy/Delete exceptions: {exceptions} (see copyDeleteSkipped.txt; all outcomes in copyDeleteReconciliation.txt)")
    elapsed = _record_postprocess_timing(timing_entries, "write unidentifiedShows.txt", stage_started)
    _postprocess_status(config, f"writing unidentifiedShows.txt complete: {len(unidentified_paths)} unresolved path(s) ({_format_elapsed_seconds(elapsed)})")

    _postprocess_status(config, "writing artistsNotInDatabase.txt...")
    stage_started = time.monotonic()
    artists_not_in_database = _collect_artists_not_in_database(records)
    artists_not_in_database_path = _write_artists_not_in_database(config.TLOHome, artists_not_in_database)
    elapsed = _record_postprocess_timing(timing_entries, "write artistsNotInDatabase.txt", stage_started)
    _postprocess_status(
        config,
        f"writing artistsNotInDatabase.txt complete: {len(set(a.casefold() for a in artists_not_in_database))} current-run artist(s) ({_format_elapsed_seconds(elapsed)})",
    )

    _postprocess_status(config, "writing summary.log...")
    stage_started = time.monotonic()
    summary_log_path = _write_conflict_summary_log(config.TLOHome, records=records, current_tokens=current_tokens)
    _append_reinventory_reconciliation_to_summary(summary_log_path, reinventory_reconciliation)
    elapsed = _record_postprocess_timing(timing_entries, "write summary.log", stage_started)
    # Overall time includes the instrumentation overhead as well as all measured stages.
    timing_entries.append(("postprocess overhead", max(0.0, time.monotonic() - overall_started - sum(seconds for _label, seconds in timing_entries))))
    _append_postprocess_timing_summary(summary_log_path, timing_entries)
    _postprocess_status(config, f"writing summary.log complete ({_format_elapsed_seconds(elapsed)})")

    total_elapsed = time.monotonic() - overall_started
    _postprocess_status(config, f"total complete ({_format_elapsed_seconds(total_elapsed)})")

    console_print(
        config,
        f"Postprocess complete: aggregated {len(records)} show metadata record(s), wrote {len(rows)} new setlist text file(s), kept {len(existing_rows_to_keep)} existing bootlist row(s), built {os.path.basename(csv_path)}, and wrote {os.path.basename(summary_log_path)}",
    )
    return {
        "record_count": len(records),
        "setlists_dir": setlists_dir,
        "bootlist_csv": csv_path,
        "unidentified_shows": unidentified_path,
        "copy_delete_issues": copy_delete_path,
        "copy_delete_reconciliation": reconciliation_path,
        "artists_not_in_database": artists_not_in_database_path,
        "summary_log": summary_log_path,
        "reinventory_delta_log": reinventory_delta_log,
    }
