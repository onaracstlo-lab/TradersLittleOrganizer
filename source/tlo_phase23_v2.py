"""Phase 2/3 metadata extraction, compliant/non-compliant path parsing, online lookup merging, grouping, and inventory-time tagging orchestration."""

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
from tlo_relationships import classify_recordings, strip_classification_markers, read_record_titles, RELATIONSHIP_FIELDS, split_classification_markers
__version__ = _TLO_CANONICAL_VERSION

from tlo_diagnostics import debug_suppressed_exception
from tlo_bootlist_volume_policy import bootlist_path, read_bootlist_rows, normalize_path_for_compare, volume_key
from tlo_storage_identities import stored_path
from tlo_event_detector import ResolvedShow, detect_event, event_component, tribute_context
from tlo_event_vocabulary import event_vocabulary_for_config
from tlo_recording_position import is_recording_position
from tlo_text_utils import read_text_file_full
import json
import os
import re
import unicodedata
from dataclasses import replace
from datetime import date, datetime
from functools import lru_cache
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from console_output_lib import console_print
from tlo_media_rules import has_media_extension, MEDIA_EXTENSIONS, VIDEO_EXTENSIONS, parse_music_dir_marker
from tlo_wrapper_rules import (
    is_exact_wrapper_name,
    is_standard_video_folder_name,
    looks_like_non_main_dir,
    is_supplemental_show_child_name,
    split_volume_part_suffix,
    split_wrapper_part_suffix,
    split_parenthesized_numeric_part_suffix,
)
from tlo_complete_path_log import load_complete_path_lines
from tlo_setlist_file_selection import find_setlist_files_for_music_dir
from tlo_artist_db import (
    ArtistMatcher,
    artist_search_variants,
    lookup_artist_master_with_status,
    match_line_to_artists,
    proper_grammar_artist_name,
    terminal_suffix_fallback_info_for_artist,
)
from tlo_audio_tags import collect_group_flac_tag_info
from tlo_cities import catalog_for_tlo, normalized as normalized_city_key, refine_parsed_fields
from tlo_city_sqlite import corrected_city, split_city_suffix, isolated_city_suffix, resolve_city
from tlo_venue_sqlite import get_matcher, match_full_venue, safe_venue_display
from tlo_constants import (
    BIT24_PATTERNS,
    COUNTRY_ALIASES,
    COUNTRY_SEARCH_TERMS,
    MONTH_NAME_CASED_PATTERN,
    MONTHS,
    AMBIGUOUS_SHORT_FOREIGN_MONTHS,
    QUALIFIER_PATTERNS,
    AMBIGUOUS_CANADIAN_REGION_CODES,
    CANADIAN_REGION_ALIASES,
    CANADIAN_REGION_CODES,
    REGION_CODES,
    US_STATE_ALIASES,
    LOCATION_CONNECTIVE_WORDS,
    LOWERCASE_COMMON_STATE_CODES,
    LOWERCASE_STATE_NOISE_WORDS,
)
from tlo_models import Candidate, ShowMetadata
from tlo_show_descriptor import extract_fallback_descriptor
from tlo_text_utils import (balanced_parenthetical_groups, compact_ws, normalized_compare_value,
                            split_trailing_parenthetical_groups, standard_ascii_text)
from tlo_place_display import display_place_case, replace_place_in_show_tail
from tlo_rename_safety import spaced_artist_prefix, shorthand_artist_prefix, compact_source_leaf, dotted_source_place_leaf, dotted_place_city
from tlo_security import escape_structured_log_text
from tlo_etree_lookup import lookup_venue_and_location, lookup_artists_by_date_venue as lookup_etree_artists_by_date_venue
from tlo_setlistfm_lookup import collect_setlists_by_performance as collect_setlistfm_setlists_by_performance, is_us_country, lookup_venue_and_location as lookup_setlistfm_venue_and_location
from tlo_setlistfm_lookup import lookup_artists_by_date_venue as lookup_setlistfm_artists_by_date_venue
from tlo_setlist_metadata_lookup import selected_artist_header_lines, extract_setlist_venue_location, is_setlist_metadata_scan_boundary, explicit_metadata_match, looks_like_sentence_prose_line
from tlo_runtime_control import throttle_point
from tlo_options import defensive_corruption_policy_values

FOUR_DIGIT_WRAPPER_RE = re.compile(r"^\d{4}$")
INTEGER_RE = re.compile(r"^\d+$")
COLLABORATIVE_ARTIST_CONNECTOR_RE = re.compile(r"(\s+(?:and|with|&|\+)\s+)", re.IGNORECASE)
TERMINAL_PERFORMANCE_QUALIFIER_TEXT = (
    r"(?:early|late|afternoon|evening)(?:\s+show)?"
    r"|matinee|soundcheck|rehearsal"
    r"|(?:acoustic|electric)(?:\s+set)?"
    r"|set\s*(?:1|2|3|one|two|three)"
    r"|(?:1st|2nd|3rd)\s+set"
)
TERMINAL_DASH_PERFORMANCE_QUALIFIER_RE = re.compile(
    rf"^(?P<artist>.+?)\s+[\-\u2013\u2014]\s+(?P<qualifier>{TERMINAL_PERFORMANCE_QUALIFIER_TEXT})\s*$",
    re.IGNORECASE,
)
TERMINAL_PAREN_PERFORMANCE_QUALIFIER_RE = re.compile(
    rf"^(?P<artist>.+?)\s*\(\s*(?P<qualifier>{TERMINAL_PERFORMANCE_QUALIFIER_TEXT})\s*\)\s*$",
    re.IGNORECASE,
)
# Build 460: a narrowly gated technical tail may follow a date in a
# non-compliant folder whose order is Artist + place + Date + technical tail.
# This is intentionally limited to familiar media/source tokens so ordinary
# album/title text after a date does not activate the fallback.
TRAILING_MEDIA_TECHNICAL_SUFFIX_RE = re.compile(
    r"(?ix)^(?:"
    r"flacs?|flac(?:16|24)|shns?|shnf|wav|wave|aiff?|ape|alac|mp3|m4a|aac|ogg|opus|wv|"
    r"16\s*[-_ ]?\s*bit|24\s*[-_ ]?\s*bit|"
    r"sbd|sdb|aud|fm|matrix|soundboard|audience"
    r")(?:\s+(?:"
    r"flacs?|flac(?:16|24)|shns?|shnf|wav|wave|aiff?|ape|alac|mp3|m4a|aac|ogg|opus|wv|"
    r"16\s*[-_ ]?\s*bit|24\s*[-_ ]?\s*bit|"
    r"sbd|sdb|aud|fm|matrix|soundboard|audience"
    r"))*$"
)
TRAILING_PERFORMANCE_QUALIFIER_SUFFIX_RE = re.compile(
    rf"^(?:{TERMINAL_PERFORMANCE_QUALIFIER_TEXT})$", re.IGNORECASE
)
MULTI_EXT_RE = re.compile(
    r"(?i)(?:\.(?:txt|docx?|rtf|nfo|md5|ffp|fpt|sfv|log|cue|m3u8?|pls|shn|shnf|flac|flac16|flac24|wav|mp3|m4a|aac|ogg|oga|opus|aiff?|ape|wv|alac|aucdtect))+$"
)
SEP_REQ = r"[\s._-]+"
TEXT_DATE_SEP_OPT = r"[\s._,\-]*"
YEAR4_FULL_RE_TEXT = r"(?:19|20)\d{2}"
YEAR4_PARTIAL_RE_TEXT = r"(?:(?:19|20)(?:\d[xX]|[xX]{2})|[xX]{4})"
YEAR4_TOKEN_RE_TEXT = rf"(?:{YEAR4_FULL_RE_TEXT}|{YEAR4_PARTIAL_RE_TEXT})"
YEAR_TOKEN_RE_TEXT = rf"(?:\d{{2}}|{YEAR4_TOKEN_RE_TEXT})"
NUMERIC_COMPONENT_SEP_RE_TEXT = r"(?:\s*[._-]\s*|\s+)"
YEAR_FIRST_RE = re.compile(
    rf"(?<![0-9xX])(?P<year>{YEAR_TOKEN_RE_TEXT})(?P<sep1>{NUMERIC_COMPONENT_SEP_RE_TEXT})(?P<month>[0-9xX]{{1,2}})(?P<sep2>{NUMERIC_COMPONENT_SEP_RE_TEXT})(?P<day>[0-9xX]{{1,2}})(?![0-9xX])",
    re.IGNORECASE,
)
COMPLIANT_PRIMARY_YMD_RE = re.compile(
    rf"(?<![0-9xX])(?P<year>{YEAR4_TOKEN_RE_TEXT})-(?P<month>[0-9xX]{{1,2}})-(?P<day>[0-9xX]{{1,2}})(?![0-9xX])",
    re.IGNORECASE,
)
YEAR_SPACE_MONTH_PUNCT_DAY_RE = re.compile(r"a^")  # Disabled: all-numeric mixed separators are no longer allowed.
END_FIRST_RE = re.compile(
    rf"(?<![0-9xX])(?P<a>[0-9xX]{{1,2}})(?P<sep1>{NUMERIC_COMPONENT_SEP_RE_TEXT})(?P<b>[0-9xX]{{1,2}})(?P<sep2>{NUMERIC_COMPONENT_SEP_RE_TEXT})(?P<year>{YEAR_TOKEN_RE_TEXT})(?![0-9xX])",
    re.IGNORECASE,
)
SLASH_END_FIRST_RE = re.compile(
    rf"(?<![0-9xX])(?P<a>[0-9xX]{{1,2}})\s*/\s*(?P<b>[0-9xX]{{1,2}})\s*/\s*(?P<year>\d{{2}}|{YEAR4_FULL_RE_TEXT})(?![0-9xX])",
    re.IGNORECASE,
)
MONTH_DAY_YEAR_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<month_name>{MONTH_NAME_CASED_PATTERN})\.?{TEXT_DATE_SEP_OPT}(?P<day>\d{{1,2}}(?:st|nd|rd|th|ST|ND|RD|TH|er|ER|ère|ÈRE|º|°)?){TEXT_DATE_SEP_OPT}(?P<year>{YEAR_TOKEN_RE_TEXT})(?![A-Za-z0-9])"
)
DAY_MONTH_YEAR_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<day>\d{{1,2}}(?:st|nd|rd|th|ST|ND|RD|TH|er|ER|ère|ÈRE|º|°)?){TEXT_DATE_SEP_OPT}(?P<month_name>{MONTH_NAME_CASED_PATTERN})\.?{TEXT_DATE_SEP_OPT}(?P<year>{YEAR_TOKEN_RE_TEXT})(?![A-Za-z0-9])"
)
YEAR_MONTHNAME_DAY_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<year>{YEAR4_TOKEN_RE_TEXT}){TEXT_DATE_SEP_OPT}(?P<month_name>{MONTH_NAME_CASED_PATTERN})\.?{TEXT_DATE_SEP_OPT}(?P<day>\d{{1,2}}(?:st|nd|rd|th|ST|ND|RD|TH|er|ER|ère|ÈRE|º|°)?)(?![A-Za-z0-9])"
)
MONTH_YEAR_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<month_name>{MONTH_NAME_CASED_PATTERN})\.?{TEXT_DATE_SEP_OPT}(?P<year>{YEAR4_TOKEN_RE_TEXT})(?![A-Za-z0-9])"
)
FOUR_PLUS_FOUR_RE = re.compile(rf"(?<![0-9xX])(?P<year>{YEAR4_TOKEN_RE_TEXT})(?P<four_sep>[ -])(?P<monthday>\d{{4}})(?![0-9xX])", re.IGNORECASE)
DASHED_YEAR_RANGE_RE = re.compile(rf"(?<![\d._/-])(?P<range>(?:{YEAR4_FULL_RE_TEXT}|\d{{2}})(?:[-_](?:{YEAR4_FULL_RE_TEXT}|\d{{2}})){{1,3}})(?![\d._/-])")
COMPACT_YMD_RE = re.compile(rf"(?<![0-9xX])(?P<year>{YEAR4_TOKEN_RE_TEXT})(?P<month>[0-9xX]{{2}})(?P<day>[0-9xX]{{2}})(?![0-9xX])", re.IGNORECASE)
COMPACT_YEAR_MONTH_OR_RANGE_RE = re.compile(rf"(?<![0-9xX])(?P<year>{YEAR4_FULL_RE_TEXT})(?P<tail>\d{{2}})(?![0-9xX])")
COMPACT_YEAR_RANGE_RE = re.compile(r"a^")  # Disabled: ranges must be dash/underscore-delimited, except yyyyYY ambiguity handled above.
MAX_YEAR_RANGE_SPAN = 5
# Build 552: bound date analysis to the trailing portion of arbitrarily long
# complete paths/pasted text. A normal filesystem component is much shorter,
# while the show date is expected near the leaf. This prevents adversarial
# repeated separators from driving range regex backtracking quadratically.
DATE_ANALYSIS_MAX_CHARS = 1024
THE_PREFIX_RE = re.compile(r"^(?:the|a)\s+", re.IGNORECASE)
THE_SUFFIX_RE = re.compile(r",\s*(?:the|a)$", re.IGNORECASE)
ORDINAL_RE = re.compile(r"(?i)(\d{1,2})(?:st|nd|rd|th|er|ère|º|°)$")
DAY_TOKEN_RE_TEXT = r"\d{1,2}(?:st|nd|rd|th|ST|ND|RD|TH|er|ER|ère|ÈRE|º|°)?"
DAY_RANGE_SEP_RE_TEXT = r"(?:\s*[-,\u2013\u2014]\s*)"
YEAR_FIRST_SAME_MONTH_DAY_RANGE_RE = re.compile(
    rf"(?<![0-9xX])(?P<year>{YEAR4_FULL_RE_TEXT})-(?P<month>\d{{1,2}})-"
    rf"(?P<days>{DAY_TOKEN_RE_TEXT}(?:{DAY_RANGE_SEP_RE_TEXT}{DAY_TOKEN_RE_TEXT})+)"
    rf"(?!(?:\s*[-,\u2013\u2014]\s*)\d{{1,2}})(?![A-Za-z0-9])"
)
MONTH_DAY_RANGE_YEAR_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<month_name>{MONTH_NAME_CASED_PATTERN})\.?{TEXT_DATE_SEP_OPT}"
    rf"(?P<days>{DAY_TOKEN_RE_TEXT}(?:{DAY_RANGE_SEP_RE_TEXT}{DAY_TOKEN_RE_TEXT})+)"
    rf"{TEXT_DATE_SEP_OPT}(?P<year>{YEAR4_TOKEN_RE_TEXT})(?![A-Za-z0-9])"
)
DAY_RANGE_MONTH_YEAR_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<days>{DAY_TOKEN_RE_TEXT}(?:{DAY_RANGE_SEP_RE_TEXT}{DAY_TOKEN_RE_TEXT})+)"
    rf"{TEXT_DATE_SEP_OPT}(?P<month_name>{MONTH_NAME_CASED_PATTERN})\.?{TEXT_DATE_SEP_OPT}"
    rf"(?P<year>{YEAR_TOKEN_RE_TEXT})(?![A-Za-z0-9])"
)
YEAR_MONTHNAME_DAY_RANGE_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<year>{YEAR4_TOKEN_RE_TEXT}){TEXT_DATE_SEP_OPT}"
    rf"(?P<month_name>{MONTH_NAME_CASED_PATTERN})\.?{TEXT_DATE_SEP_OPT}"
    rf"(?P<days>{DAY_TOKEN_RE_TEXT}(?:{DAY_RANGE_SEP_RE_TEXT}{DAY_TOKEN_RE_TEXT})+)"
    rf"(?!(?:\s*[-,\u2013\u2014]\s*)\d{{1,2}})(?![A-Za-z0-9])"
)
MULTIPART_CITY_PREFIXES = [
    "Marina Del", "de la", "La", "El", "San", "Santa", "Le", "Los", "Las", "New", "West", "North", "Al",
    "East", "Villa", "South", "Saint", "Lake", "Bad", "Les", "Mount", "Santiago", "Nova",
    "Port", "Valea", "Puerto", "Nuevo", "Fort", "Sao", "Colonia", "Santo", "Monte", "Guadalupe",
    "Río", "Sankt", "Great", "Nueva", "Nea", "Cerro", "Rancho", "Pueblo", "Rio", "Agua",
    "Emiliano", "Campo", "Palo", "Upper", "Lower", "College", "Old", "Grand",
]
MULTIPART_CITY_PREFIXES.sort(key=lambda value: (-len(value.split()), -len(value), value.casefold()))

COMMON_NON_US_REGION_TERMS = {
    "new south wales", "nsw", "victoria", "vic", "queensland", "qld",
    "south australia", "western australia", "tasmania", "tas",
    "australian capital territory", "act", "northern territory", "nt",
    "ontario", "on", "quebec", "québec", "qc", "british columbia", "bc",
    "alberta", "ab", "manitoba", "mb", "saskatchewan", "sk",
    "nova scotia", "ns", "new brunswick", "nb", "newfoundland",
    "newfoundland and labrador", "labrador", "nl", "prince edward island", "pe",
    "yukon", "yt", "northwest territories", "nu", "nunavut",
}


def _clean_piece(text: str) -> str:
    value = compact_ws((text or "").replace("_", " "))
    value = _strip_multi_extension(value)
    value = value.strip(" ,;:_-./\\")
    return compact_ws(value)



def _strip_multi_extension(name: str) -> str:
    return MULTI_EXT_RE.sub("", name or "")



def _strip_trailing_parenthetical_items(text: str) -> str:
    return split_trailing_parenthetical_groups(compact_ws(text))[0]


def _strip_trailing_parenthetical_items_with_cache(text: str) -> Tuple[str, str]:
    base, groups = split_trailing_parenthetical_groups(compact_ws(text))
    return base, " ".join(groups)


def _merge_parenthetical_items(*values: str) -> str:
    """Merge parenthetical groups in source order without duplicates.

    Folder parsing intentionally removes trailing parentheticals before artist,
    date, venue, and location analysis. Keep those source qualifiers separately
    so final show-name creation restores them after normalization.
    """
    items: List[str] = []
    seen = set()
    for value in values:
        cleaned = compact_ws(value)
        if not cleaned:
            continue
        matches = [compact_ws(item) for item in split_trailing_parenthetical_groups(cleaned)[1]]
        if not matches:
            matches = [cleaned]
        for item in matches:
            key = item.casefold()
            if item and key not in seen:
                seen.add(key)
                items.append(item)
    return " ".join(items)


def _validated_copy_parenthetical_for_group(group: dict, parentheticals: str) -> str:
    """Legacy classification is discarded; cross-record preflight establishes new labels."""
    return strip_classification_markers(parentheticals)


def _group_trailing_parentheticals(group: dict) -> str:
    """Return validated trailing parenthetical items from the logical show folder name."""
    candidates = [
        str(group.get("main_dir_name") or ""),
        os.path.basename(os.path.normpath(str(group.get("main_dir_path") or ""))),
        str(group.get("aggregate_release_base") or ""),
    ]
    merged = ""
    for candidate in candidates:
        _base, parentheticals = _strip_trailing_parenthetical_items_with_cache(strip_classification_markers(candidate))
        merged = _merge_parenthetical_items(merged, parentheticals)
    return _validated_copy_parenthetical_for_group(group, merged)



def _is_music_file(path_name: str) -> bool:
    return bool(path_name and os.path.isfile(path_name) and has_media_extension(path_name))


def _is_video_media_file_name(path_name: str) -> bool:
    return os.path.splitext(path_name or "")[1].lower() in VIDEO_EXTENSIONS


def _all_media_files_have_extension(paths: Sequence[str], extension: str) -> bool:
    files = [path_name for path_name in (paths or []) if path_name]
    return bool(files) and all(os.path.splitext(path_name)[1].lower() == extension for path_name in files)


def _group_media_extensions(group: dict) -> List[str]:
    extensions: List[str] = []
    for value in group.get("music_media_extensions", []) or []:
        ext = str(value or "").lower()
        if ext and ext not in extensions:
            extensions.append(ext)
    for path_name in group.get("music_files", []) or []:
        ext = os.path.splitext(path_name or "")[1].lower()
        if ext and ext in MEDIA_EXTENSIONS and ext not in extensions:
            extensions.append(ext)
    return extensions


def _group_media_is_all_extension(group: dict, extension: str) -> bool:
    extensions = _group_media_extensions(group)
    return bool(extensions) and all(ext == extension for ext in extensions)


def _group_has_video_media(group: dict) -> bool:
    return any(ext in VIDEO_EXTENSIONS for ext in _group_media_extensions(group))


def _iter_group_media_files(group: dict, limit: Optional[int] = None):
    """Yield media files from known group directories only when later logic needs them."""
    seen = set()
    yielded = 0
    for path_name in group.get("music_files", []) or []:
        normalized = os.path.normpath(path_name or "")
        if normalized and normalized.casefold() not in seen and _is_music_file(normalized):
            seen.add(normalized.casefold())
            yield normalized
            yielded += 1
            if limit is not None and yielded >= limit:
                return
    for music_dir in group.get("music_dirs", []) or []:
        try:
            with os.scandir(music_dir) as entries:
                children = sorted(list(entries), key=lambda entry: entry.name.lower())
        except (OSError, PermissionError):
            continue
        for entry in children:
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                normalized = os.path.normpath(entry.path)
                if normalized.casefold() in seen or not _is_music_file(normalized):
                    continue
                seen.add(normalized.casefold())
                yield normalized
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            except (OSError, PermissionError):
                continue


def _flac_tag_sample_files_for_group(group: dict, max_files: int = 2) -> List[str]:
    samples: List[str] = []
    for path_name in _iter_group_media_files(group):
        if os.path.splitext(path_name)[1].lower() in {".flac", ".mp3", ".shn", ".shnf"}:
            samples.append(path_name)
            if len(samples) >= max_files:
                break
    return samples


def _compliant_mp3_year_show_name(group: dict, folder_name: str) -> str:
    cleaned = _clean_piece(folder_name)
    if not re.fullmatch(r"\d{4}", cleaned or ""):
        return ""
    year = int(cleaned)
    if not (1959 <= year <= 2005):
        return ""
    if "billboard" not in os.path.normpath(group.get("main_dir_path", "")).lower():
        return ""
    if not _group_media_is_all_extension(group, ".mp3"):
        return ""
    return cleaned


def _compliant_text_has_folder_pattern(text: str) -> bool:
    cleaned = _clean_piece(text)
    if not cleaned:
        return False
    if _compliant_string_date_matches(cleaned, allow_string2=False):
        return True
    if _compliant_string_date_matches(cleaned, allow_string2=True):
        return True
    return bool(_match_string_dash_string(cleaned))


def _video_path_pattern_candidates(group: dict) -> List[Tuple[str, str]]:
    if not _group_has_video_media(group):
        return []
    roots = list(group.get("music_dirs", []) or [])
    if group.get("main_dir_path"):
        roots.insert(0, group.get("main_dir_path"))
    candidates: List[Tuple[str, str]] = []
    seen = set()
    for root in roots:
        for cleaned, part_path in _all_clean_path_parts(root):
            if not cleaned or _phase23_should_prune_dir(cleaned):
                continue
            key = (cleaned.casefold(), os.path.normcase(os.path.normpath(part_path)))
            if key in seen:
                continue
            seen.add(key)
            candidates.append((cleaned, part_path))
    return candidates


def _compliant_pattern_text_for_group(record: ShowMetadata, group: dict, observations: List[str]) -> Tuple[str, str]:
    """Return (text, source_path) used by compliant folder-name pattern matching."""
    video_candidates = _video_path_pattern_candidates(group)
    if video_candidates:
        for candidate_text, candidate_path in video_candidates:
            if _compliant_text_has_folder_pattern(strip_classification_markers(candidate_text)):
                observations.append("compliant video folder matched: path subdirectory checked for compliant folder pattern")
                return strip_classification_markers(candidate_text), candidate_path
        # Backward-compatible fallback for VIDEO_TS/BDMV-style wrappers: even if
        # no pattern is found, use the immediate parent rather than the wrapper
        # folder as the final compliant fallback text.
        main_dir_path = os.path.normpath(record.main_dir_path or "")
        folder_name = os.path.basename(main_dir_path) or record.main_dir_name
        if is_standard_video_folder_name(folder_name):
            parent_dir = os.path.dirname(main_dir_path)
            parent_text = _clean_piece(os.path.basename(parent_dir))
            if parent_text:
                observations.append("compliant video wrapper folder matched; parent directory checked for compliant folder pattern")
                return parent_text, parent_dir
    return _clean_piece(strip_classification_markers(record.main_dir_name)), record.main_dir_path


def _phase23_should_prune_dir(dirname: str) -> bool:
    """Return True when phase 2/3 discovery must not scan or descend into dirname."""
    name = str(dirname or "").strip().lower()
    return name.endswith("-ignoredir") or name in {"$recycle.bin", "system volume information"}




def _new_music_entry(music_dir: str) -> dict:
    return {
        "music_dir": os.path.normpath(music_dir or ""),
        "music_files": [],
        "music_sample_files": [],
        "music_file_count": 0,
        "music_media_extensions": [],
        "has_marker_count": False,
    }


def _add_music_sample(entry: dict, sample_path: str) -> None:
    normalized = os.path.normpath(sample_path or "")
    if not normalized:
        return
    if normalized not in entry["music_files"]:
        entry["music_files"].append(normalized)
    if normalized not in entry["music_sample_files"]:
        entry["music_sample_files"].append(normalized)


def _add_music_extension(entry: dict, extension: str) -> None:
    ext = str(extension or "").lower()
    if ext and ext in MEDIA_EXTENSIONS and ext not in entry["music_media_extensions"]:
        entry["music_media_extensions"].append(ext)


def _count_media_files_in_dir(music_dir: str) -> int:
    """Count media files in a known music directory without carrying their names forward."""
    count = 0
    try:
        with os.scandir(music_dir) as entries:
            children = list(entries)
    except (OSError, PermissionError, FileNotFoundError):
        return 0
    for entry in children:
        try:
            if entry.is_file(follow_symlinks=False) and _is_music_file(entry.path):
                count += 1
        except (OSError, PermissionError):
            continue
    return count


def _entry_from_media_files(music_dir: str, media_files: Sequence[str]) -> dict:
    entry = _new_music_entry(music_dir)
    for path_name in sorted(media_files or [], key=lambda value: value.lower()):
        _add_music_sample(entry, path_name)
        _add_music_extension(entry, os.path.splitext(path_name)[1])
    entry["music_file_count"] = len(entry["music_files"])
    return entry


def _discover_music_dirs(config, start_path: str) -> List[dict]:
    """Discover music directories with iterative depth-first traversal."""
    discovered: List[dict] = []
    stack = [start_path]

    while stack:
        current_path = stack.pop()
        if _phase23_should_prune_dir(os.path.basename(os.path.normpath(current_path))):
            continue

        try:
            with os.scandir(current_path) as entries:
                children = sorted(list(entries), key=lambda entry: entry.name.lower())
        except (OSError, PermissionError) as exc:
            config.logs.dead_end("INACCESSIBLE %s | %s", current_path, exc)
            continue

        media_files: List[str] = []
        child_dirs: List[str] = []
        for entry in children:
            try:
                if _phase23_should_prune_dir(entry.name):
                    continue
                if entry.is_file(follow_symlinks=False) and _is_music_file(entry.path):
                    media_files.append(entry.path)
                elif entry.is_dir(follow_symlinks=False):
                    child_dirs.append(entry.path)
            except (OSError, PermissionError) as exc:
                config.logs.dead_end("INACCESSIBLE %s | %s", entry.path, exc)

        if media_files:
            discovered.append(_entry_from_media_files(current_path, media_files))

        stack.extend(reversed(child_dirs))

    return discovered

def _discover_music_dirs_from_logged_paths(config, logged_paths: List[str], start_path: str) -> List[dict]:
    """Build music directory entries from the Phase 1 complete-path log.

    New Phase 1 logs one compact marker per music directory instead of every
    media file.  Legacy logs that contain individual media filenames are still
    understood for compatibility.
    """
    normalized_start = os.path.normpath(os.path.abspath(start_path))
    media_by_dir: Dict[str, dict] = {}

    def under_start(path_name: str) -> bool:
        try:
            normalized_path = os.path.normpath(path_name)
            return os.path.commonpath([normalized_start, normalized_path]) == normalized_start
        except ValueError:
            return False

    for path_name in logged_paths:
        throttle_point(config)
        marker = parse_music_dir_marker(path_name)
        if marker:
            music_dir = os.path.normpath(marker.get("dir", ""))
            if not music_dir or not under_start(music_dir):
                continue
            entry = media_by_dir.setdefault(music_dir, _new_music_entry(music_dir))
            entry["music_file_count"] = max(entry.get("music_file_count", 0), int(marker.get("count") or 0))
            entry["has_marker_count"] = True
            _add_music_extension(entry, marker.get("ext", ""))
            _add_music_sample(entry, marker.get("sample", ""))
            continue

        try:
            normalized_path = os.path.normpath(path_name)
        except (TypeError, ValueError):
            continue
        if not under_start(normalized_path):
            continue
        if _is_music_file(normalized_path):
            music_dir = os.path.dirname(normalized_path)
            entry = media_by_dir.setdefault(music_dir, _new_music_entry(music_dir))
            _add_music_extension(entry, os.path.splitext(normalized_path)[1])
            # v215+ Phase 1 logs only one representative media file path.  Count
            # direct media files later from the known directory, but keep only
            # representative sample paths in memory/logs. Legacy logs with many
            # media paths are also compacted to representative samples here.
            if not entry.get("has_marker_count"):
                entry["music_file_count"] = max(entry.get("music_file_count", 0), _count_media_files_in_dir(music_dir) or 1)
            _add_music_sample(entry, normalized_path)

    return [
        dict(entry, music_files=sorted(entry.get("music_files", []), key=lambda value: value.lower()), music_sample_files=sorted(entry.get("music_sample_files", []), key=lambda value: value.lower()))
        for _music_dir, entry in sorted(media_by_dir.items(), key=lambda item: item[0].lower())
    ]



def _volume_part_parent_info(music_dir_entries: Sequence[dict]) -> Dict[str, dict]:
    """Return parent-level aggregation info for collection-style volume folders.

    Volume suffixes such as ``(Vol 1)`` and ``(Volume 2)`` are only aggregated
    when every direct music-bearing child under the parent is a volume part and
    the stripped base names differ. This prevents a broad collection/search
    root from being promoted into one logical show merely because two unrelated
    descendants happen to end in volume-like text.
    """
    all_rows_by_parent: Dict[str, List[Tuple[str, str]]] = {}
    volume_rows_by_parent: Dict[str, List[Tuple[str, str, str]]] = {}
    for entry in music_dir_entries or []:
        music_dir = _entry_music_dir(entry) if isinstance(entry, dict) else os.path.normpath(str(entry or ""))
        if not music_dir:
            continue
        normalized = os.path.normpath(music_dir)
        folder_name = os.path.basename(normalized)
        parent_dir = os.path.dirname(normalized)
        if not parent_dir:
            continue
        parent_key = os.path.normcase(parent_dir)
        all_rows_by_parent.setdefault(parent_key, []).append((parent_dir, folder_name))
        base_name, suffix = split_volume_part_suffix(folder_name)
        if suffix:
            volume_rows_by_parent.setdefault(parent_key, []).append((parent_dir, base_name, suffix))

    info: Dict[str, dict] = {}
    for parent_key, rows in volume_rows_by_parent.items():
        all_rows = all_rows_by_parent.get(parent_key, [])
        if len(rows) < 2 or len(rows) != len(all_rows):
            continue
        parent_dir = rows[0][0]
        bases = [compact_ws(base) for _parent, base, _suffix in rows if compact_ws(base)]
        distinct_bases = {base.casefold(): base for base in bases}
        # Same-base siblings are separate shows/releases: for example
        #   Bill Dickens 1987-03-14 Great Venue NY NY (Volume 1)
        #   Bill Dickens 1987-03-14 Great Venue NY NY (Volume 2)
        if len(distinct_bases) <= 1:
            continue
        aggregate_name = os.path.basename(parent_dir)
        info[parent_key] = {
            "parent_dir": parent_dir,
            "aggregate_album_name": aggregate_name,
            "aggregate_release_base": "",
            "common_volume_base": False,
        }
    return info


def _wrapper_part_parent_info(music_dir_entries: Sequence[dict]) -> Dict[Tuple[str, str], dict]:
    """Return safe parent aggregation info for CD/disc/part sibling folders.

    A parent may be used as a logical show root only when all of its direct
    music-bearing children belong to one wrapper relationship. Named suffix
    releases (``Release CD1``/``Release CD2``) require at least two parts.
    Exact wrapper folders (``CD1`` or ``Disc 1``) may be the only music-bearing
    child. This prevents overlapping groups and protects broad collection roots.
    """
    all_rows_by_parent: Dict[str, List[Tuple[str, str]]] = {}
    wrapper_rows: Dict[str, Dict[str, List[Tuple[str, str, str]]]] = {}
    music_dir_keys = set()
    for entry in music_dir_entries or []:
        music_dir = _entry_music_dir(entry) if isinstance(entry, dict) else os.path.normpath(str(entry or ""))
        if music_dir:
            music_dir_keys.add(os.path.normcase(os.path.normpath(music_dir)))

    for entry in music_dir_entries or []:
        music_dir = _entry_music_dir(entry) if isinstance(entry, dict) else os.path.normpath(str(entry or ""))
        if not music_dir:
            continue
        normalized = os.path.normpath(music_dir)
        folder_name = os.path.basename(normalized)
        parent_dir = os.path.dirname(normalized)
        if not parent_dir:
            continue
        parent_key = os.path.normcase(parent_dir)
        all_rows_by_parent.setdefault(parent_key, []).append((parent_dir, folder_name))
        base_name, suffix = split_wrapper_part_suffix(folder_name)
        if suffix:
            relation_key = compact_ws(base_name).casefold() if compact_ws(base_name) else "__exact_wrapper_part__"
            wrapper_rows.setdefault(parent_key, {}).setdefault(relation_key, []).append((parent_dir, base_name, suffix))
            continue

        numeric_base, numeric_suffix, numeric_part = split_parenthesized_numeric_part_suffix(folder_name)
        if not numeric_suffix:
            continue
        # Build 419: bare (N) folders are multipart only for the strong
        # Parent/Parent (1)..Parent (N) shape. The parent itself must not be
        # music-bearing or grouping would overlap the parent's own show.
        if normalized_compare_value(numeric_base) != normalized_compare_value(os.path.basename(parent_dir)):
            continue
        if os.path.normcase(os.path.normpath(parent_dir)) in music_dir_keys:
            continue
        relation_key = f"__parenthesized_numeric__::{compact_ws(numeric_base).casefold()}"
        wrapper_rows.setdefault(parent_key, {}).setdefault(relation_key, []).append((parent_dir, numeric_base, numeric_suffix))

    info: Dict[Tuple[str, str], dict] = {}
    for parent_key, relations in wrapper_rows.items():
        all_rows = all_rows_by_parent.get(parent_key, [])
        if len(relations) != 1:
            continue
        relation_key, rows = next(iter(relations.items()))
        if len(rows) != len(all_rows):
            continue
        if relation_key != "__exact_wrapper_part__" and len(rows) < 2:
            continue
        if relation_key.startswith("__parenthesized_numeric__::"):
            part_numbers = []
            valid = True
            for _parent, _base, suffix in rows:
                try:
                    part_numbers.append(int(suffix.strip()[1:-1]))
                except (TypeError, ValueError):
                    valid = False
                    break
            if not valid or sorted(part_numbers) != list(range(1, len(rows) + 1)):
                continue
        parent_dir = rows[0][0]
        base_name = compact_ws(rows[0][1])
        info[(parent_key, relation_key)] = {
            "parent_dir": parent_dir,
            "aggregate_album_name": base_name,
            "aggregate_release_base": base_name,
        }
    return info


def _wrapper_release_aggregation_info(
    music_dir: str,
    volume_parent_info: Optional[Dict[str, dict]] = None,
    wrapper_parent_info: Optional[Dict[Tuple[str, str], dict]] = None,
) -> Optional[Dict[str, str]]:
    """Return aggregation metadata for non-compliant wrapper/part folders.

    Exact wrapper names such as CD1, Disc 1, or flac aggregate to their parent
    folder. Suffix forms such as Big Release CD 1 aggregate with sibling folders
    that share the same parent and the same stripped release base. Volume-style
    suffixes such as (Volume 1), (Vol. 2), and (v.3) aggregate under their
    parent only when at least two sibling music directories use volume suffixes
    with different stripped base names. Same-base volume siblings remain
    separate inventory entries. Build 419 also aggregates the narrow
    ``Parent/Parent (1)`` through ``Parent (N)`` shape when the parts are
    consecutive and every direct music-bearing child belongs to that set.
    """
    normalized = os.path.normpath(music_dir)
    folder_name = os.path.basename(normalized)
    parent_dir = os.path.dirname(normalized)
    if not parent_dir:
        return None

    volume_base, volume_suffix = split_volume_part_suffix(folder_name)
    parent_key = os.path.normcase(parent_dir)
    if volume_suffix and volume_parent_info and parent_key in volume_parent_info:
        info = volume_parent_info[parent_key]
        aggregate_name = info.get("aggregate_album_name", "")
        return {
            "aggregation_key": f"volume::{parent_key}",
            "main_dir_path": parent_dir,
            "main_dir_name": os.path.basename(parent_dir),
            "aggregate_album_name": aggregate_name,
            "aggregate_release_base": info.get("aggregate_release_base", ""),
            "aggregation_reason": f"volume_suffix:{volume_suffix}",
        }

    base_name, suffix = split_wrapper_part_suffix(folder_name)
    numeric_part = 0
    if not suffix:
        numeric_base, numeric_suffix, numeric_part = split_parenthesized_numeric_part_suffix(folder_name)
        if numeric_suffix and normalized_compare_value(numeric_base) == normalized_compare_value(os.path.basename(parent_dir)):
            base_name, suffix = numeric_base, numeric_suffix
            relation_key = f"__parenthesized_numeric__::{compact_ws(base_name).casefold()}"
        else:
            relation_key = ""
    else:
        relation_key = compact_ws(base_name).casefold() if compact_ws(base_name) else "__exact_wrapper_part__"

    if suffix:
        parent_info = (wrapper_parent_info or {}).get((parent_key, relation_key))
        if not parent_info:
            return None
        if base_name:
            key_prefix = "parenthesized_numeric" if numeric_part else "suffix"
            reason_prefix = "parenthesized_numeric_part" if numeric_part else "wrapper_suffix"
            key = f"{key_prefix}::{parent_key}::{relation_key}"
            return {
                "aggregation_key": key,
                "main_dir_path": parent_dir,
                "main_dir_name": os.path.basename(parent_dir),
                "aggregate_album_name": base_name,
                "aggregate_release_base": base_name,
                "aggregation_reason": f"{reason_prefix}:{suffix}",
            }
        key = f"exact::{parent_key}"
        return {
            "aggregation_key": key,
            "main_dir_path": parent_dir,
            "main_dir_name": os.path.basename(parent_dir),
            "aggregate_album_name": "",
            "aggregate_release_base": "",
            "aggregation_reason": f"wrapper_folder:{folder_name}",
        }

    return None


def _is_path_below(parent_path: str, child_path: str) -> bool:
    """Return True when child_path is a proper descendant of parent_path."""
    parent = os.path.normpath(parent_path or "")
    child = os.path.normpath(child_path or "")
    if not parent or not child or os.path.normcase(parent) == os.path.normcase(child):
        return False
    try:
        return os.path.normcase(os.path.commonpath([parent, child])) == os.path.normcase(parent)
    except ValueError:
        return False


def _nested_wrapper_container_aggregation_info(
    music_dir_entries: Sequence[dict],
    volume_parent_info: Optional[Dict[str, dict]] = None,
    wrapper_parent_info: Optional[Dict[Tuple[str, str], dict]] = None,
) -> Dict[str, Dict[str, str]]:
    """Return guarded show-root promotions for ``Show/FLAC/Set 1`` layouts.

    The ordinary wrapper rule first proves that the immediate children are one
    related multipart release.  This second rule may then cross exactly one
    non-numbered media-container directory, such as ``FLAC`` or ``Audio``.
    Promotion is deliberately narrow:

    * the proposed show folder must contain a recognizable date;
    * every music-bearing descendant of that show folder must be a direct child
      of the same media container; and
    * the intermediate container cannot itself be a numbered disc/set part.

    These constraints prevent a collection root or an opening-act sibling from
    being absorbed into the multipart show.
    """
    music_dirs = [
        _entry_music_dir(entry) if isinstance(entry, dict) else os.path.normpath(str(entry or ""))
        for entry in music_dir_entries or []
    ]
    music_dirs = [path_name for path_name in music_dirs if path_name]
    promoted: Dict[str, Dict[str, str]] = {}

    for music_dir in music_dirs:
        immediate = _wrapper_release_aggregation_info(
            music_dir,
            volume_parent_info=volume_parent_info,
            wrapper_parent_info=wrapper_parent_info,
        )
        if not immediate:
            continue
        container_dir = os.path.normpath(immediate.get("main_dir_path", ""))
        if not container_dir or os.path.dirname(os.path.normpath(music_dir)) != container_dir:
            continue

        container_name = os.path.basename(container_dir)
        _container_base, container_part_suffix = split_wrapper_part_suffix(container_name)
        _volume_base, container_volume_suffix = split_volume_part_suffix(container_name)
        if (
            not is_exact_wrapper_name(container_name)
            or is_standard_video_folder_name(container_name)
            or container_part_suffix
            or container_volume_suffix
        ):
            continue

        show_root = os.path.dirname(container_dir)
        if not show_root or not _find_date_matches(os.path.basename(show_root)):
            continue

        show_music_dirs = [candidate for candidate in music_dirs if _is_path_below(show_root, candidate)]
        if not show_music_dirs or any(os.path.dirname(candidate) != container_dir for candidate in show_music_dirs):
            continue

        normalized_show = os.path.normcase(os.path.normpath(show_root))
        normalized_container = os.path.normcase(container_dir)
        promoted[os.path.normcase(os.path.normpath(music_dir))] = {
            "aggregation_key": f"nested_wrapper::{normalized_show}::{normalized_container}",
            "main_dir_path": show_root,
            "main_dir_name": os.path.basename(show_root),
            "aggregate_album_name": "",
            "aggregate_release_base": "",
            "aggregation_reason": f"nested_wrapper_container:{container_name}/{os.path.basename(music_dir)}",
        }

    return promoted


_CONSOLIDATED_ALT_CHILD_RE = re.compile(
    r"(?i)^(?P<base>.+?)\s*\(\s*alt[\s._-]*(?P<number>\d{1,3})\s*\)\s*$"
)


def _consolidated_part_number(suffix: str) -> int:
    token = re.sub(
        r"(?i)^(?:cd|disc|disk|pt\.?|part|set|side|tape|d)[\s._-]*", "", str(suffix or "")
    ).strip().casefold()
    if token.isdigit():
        return int(token)
    words = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        "a": 1, "b": 2,
    }
    if token in words:
        return words[token]
    if token and re.fullmatch(r"[ivx]{1,6}", token):
        values = {"i": 1, "v": 5, "x": 10}
        total = previous = 0
        for character in reversed(token):
            value = values[character]
            total += -value if value < previous else value
            previous = max(previous, value)
        return total
    return 0


def _consolidated_sibling_collection_info(music_dir_entries: Sequence[dict]) -> Dict[str, Dict[str, str]]:
    """Recognize only a journal-produced common parent and its related children."""
    music_dirs = [
        _entry_music_dir(entry) if isinstance(entry, dict) else os.path.normpath(str(entry or ""))
        for entry in music_dir_entries or []
    ]
    music_dirs = [path_name for path_name in music_dirs if path_name]
    candidates: Dict[str, List[Tuple[str, str, int]]] = {}
    for music_dir in music_dirs:
        current = os.path.normpath(music_dir)
        while True:
            parent = os.path.dirname(current)
            if not parent or parent == current:
                break
            parent_name = os.path.basename(parent)
            child_name = os.path.basename(current)
            index = -1
            if normalized_compare_value(child_name) == normalized_compare_value(parent_name):
                index = 0
            else:
                match = _CONSOLIDATED_ALT_CHILD_RE.fullmatch(child_name)
                if match and normalized_compare_value(match.group("base")) == normalized_compare_value(parent_name):
                    index = int(match.group("number"))
                else:
                    part_base, part_suffix = split_wrapper_part_suffix(child_name)
                    if part_suffix and normalized_compare_value(part_base) == normalized_compare_value(parent_name):
                        index = _consolidated_part_number(part_suffix)
            if index >= 0 and os.path.isfile(os.path.join(parent, "info.txt")):
                candidates.setdefault(os.path.normcase(parent), []).append((music_dir, current, index))
                break
            current = parent

    promoted: Dict[str, Dict[str, str]] = {}
    for parent_key, rows in candidates.items():
        parent_dir = os.path.dirname(rows[0][1])
        child_roots = {os.path.normcase(child): (child, index) for _music, child, index in rows}
        if len(child_roots) < 2:
            continue
        indices = [row[1] for row in child_roots.values()]
        if len(set(indices)) != len(indices):
            continue
        below_parent = [path for path in music_dirs if _is_path_below(parent_dir, path)]
        row_music = {os.path.normcase(row[0]) for row in rows}
        if any(os.path.normcase(path) not in row_music for path in below_parent):
            continue
        base_name = os.path.basename(parent_dir)
        for music_dir, _child, _index in rows:
            promoted[os.path.normcase(os.path.normpath(music_dir))] = {
                "aggregation_key": f"consolidated_sibling::{parent_key}",
                "main_dir_path": parent_dir,
                "main_dir_name": base_name,
                "aggregate_album_name": base_name,
                "aggregate_release_base": base_name,
                "aggregation_reason": "consolidated_sibling_collection",
            }
    return promoted


def _unique_paths_preserve_order(paths: Sequence[str]) -> List[str]:
    seen = set()
    ordered: List[str] = []
    for path_name in paths:
        normalized = os.path.normpath(path_name or "")
        if not normalized:
            continue
        key = normalized.casefold()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(normalized)
    return ordered

def _entry_music_dir(entry: dict) -> str:
    return os.path.normpath(entry.get("music_dir", ""))


def _extend_unique(target: List[str], values: Sequence[str]) -> None:
    seen = {os.path.normcase(os.path.normpath(value)) for value in target if value}
    for value in values or []:
        normalized = os.path.normpath(value or "")
        if not normalized:
            continue
        key = os.path.normcase(normalized)
        if key in seen:
            continue
        seen.add(key)
        target.append(normalized)


def _new_group_bucket(main_dir_path: str, main_dir_name: str, aggregate_album_name: str = "", aggregate_release_base: str = "", aggregation_reason: str = "") -> dict:
    return {
        "main_dir_path": os.path.normpath(main_dir_path),
        "main_dir_name": main_dir_name,
        "music_dirs": [],
        "music_files": [],
        "music_sample_files": [],
        "music_file_count": 0,
        "music_media_extensions": [],
        "aggregate_album_name": aggregate_album_name,
        "aggregate_release_base": aggregate_release_base,
        "aggregation_reason": aggregation_reason,
    }


def _add_entry_to_bucket(bucket: dict, entry: dict) -> None:
    music_dir = _entry_music_dir(entry)
    if music_dir:
        bucket["music_dirs"].append(music_dir)
    _extend_unique(bucket["music_files"], entry.get("music_files", []))
    _extend_unique(bucket["music_sample_files"], entry.get("music_sample_files", []))
    _extend_unique(bucket["music_media_extensions"], entry.get("music_media_extensions", []))
    bucket["music_file_count"] += int(entry.get("music_file_count") or len(entry.get("music_files", [])) or 0)




def _complete_date_match(text: str) -> Optional[Dict[str, str]]:
    """Return the first fully specified performance-date match in text."""
    for match in _find_date_matches(str(text or "")):
        normalized = str(match.get("normalized") or "")
        if re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", normalized):
            return match
    return None


def _dated_supplemental_descendant_info(music_dir_entries: Sequence[dict], start_path: str) -> Dict[str, Dict[str, str]]:
    """Promote only clearly supplemental descendants into their dated show root.

    Phase 1 intentionally continues below a show so opening acts can remain
    independent.  Build 429 adds the complementary guard: a descendant path
    made entirely of recognized media/source/supplement components does not
    become another show merely because it contains audio.  A nested component
    with its own full date or conflicting FLAC artist evidence remains separate.
    """
    start_abs = os.path.normpath(os.path.abspath(start_path))
    promoted: Dict[str, Dict[str, str]] = {}
    all_music_dirs = [_entry_music_dir(item) for item in (music_dir_entries or []) if _entry_music_dir(item)]
    for entry in music_dir_entries or []:
        music_dir = _entry_music_dir(entry)
        if not music_dir:
            continue
        current = os.path.dirname(os.path.normpath(music_dir))
        while current and current != os.path.dirname(current):
            try:
                if os.path.commonpath([start_abs, os.path.abspath(current)]) != start_abs:
                    break
            except ValueError:
                break
            root_name = os.path.basename(current)
            date_match = _complete_date_match(root_name)
            if date_match:
                relative = os.path.relpath(music_dir, current)
                parts = [part for part in relative.split(os.sep) if part not in {"", "."}]
                if not parts:
                    break
                # A fully dated descendant is a strong independent-show signal.
                if any(_complete_date_match(part) for part in parts):
                    break
                if not all(is_supplemental_show_child_name(part) for part in parts):
                    break
                # Do not promote one supplemental branch when the same dated
                # root also contains a non-supplemental music-bearing branch
                # (for example an opening act). Root-level audio itself is safe.
                unrelated_branch = False
                for other_dir in all_music_dirs:
                    if not _is_path_below(current, other_dir):
                        continue
                    other_rel = os.path.relpath(other_dir, current)
                    other_parts = [part for part in other_rel.split(os.sep) if part not in {"", "."}]
                    if any(_complete_date_match(part) for part in other_parts):
                        unrelated_branch = True
                        break
                    if other_parts and not all(is_supplemental_show_child_name(part) for part in other_parts):
                        unrelated_branch = True
                        break
                if unrelated_branch:
                    break
                root_key = os.path.normcase(os.path.normpath(current))
                promoted[os.path.normcase(os.path.normpath(music_dir))] = {
                    "aggregation_key": f"dated_supplemental::{root_key}",
                    "main_dir_path": current,
                    "main_dir_name": root_name,
                    "aggregate_album_name": "",
                    "aggregate_release_base": "",
                    "aggregation_reason": "dated_show_supplemental_descendant",
                }
                break
            if os.path.normcase(os.path.normpath(current)) == os.path.normcase(start_abs):
                break
            current = os.path.dirname(current)
    return promoted


# A manually or automatically assembled show can contain source editions or
# named parts under a directory bearing the *full, dated* show name. Those
# nested labels describe the material, not additional performances. Unlike the
# narrower one/two sequential fallback, this requires no setlist or matching
# audio-track numbers: alternatives often restart at track 01. Audio tags are
# intentionally excluded from all grouping decisions.
_DATED_NAMED_CHILD_SUFFIX_RE = re.compile(
    r"(?i)^(?P<base>.+?)\s*\(\s*(?:"
    r"one|two|three|four|five|six|seven|eight|nine|ten"
    r"|(?:cd|disc|disk|set|part|pt\.?|side|tape)\s*(?:[0-9]{1,3}|one|two|three|four|a|b|i|ii|iii|iv)"
    r")\s*\)\s*$"
)


def _dated_named_child_aggregation_info(
    music_dir_entries: Sequence[dict], start_path: str
) -> Dict[str, Dict[str, str]]:
    """Keep related named parts below an explicit dated show parent together.

    The parent name, child names, and intervening *wrapper directory names*
    establish the grouping. Tags and inferred metadata are not involved.
    Accept either direct audio (``Show/Show (copy1)``) or audio under the
    child's existing disc/media wrappers (``Show/Show (copy1)/CD1``). A lone
    named part, an opening act, or a separately dated nested show must not
    cause unrelated trees to be merged. Never flatten child directories.
    """
    start = os.path.normpath(os.path.abspath(start_path))
    music_dirs = [os.path.normpath(_entry_music_dir(item)) for item in music_dir_entries or []]
    music_dirs = [path for path in music_dirs if path]
    promoted: Dict[str, Dict[str, str]] = {}

    # Walk ancestors so music living beneath CD1 / FLAC is attributed to its
    # *first* named-part child, rather than misidentified as a new show.
    possible_parents: Dict[str, Tuple[str, List[str]]] = {}
    for music_dir in music_dirs:
        current = os.path.dirname(music_dir)
        while current and current != os.path.dirname(current):
            try:
                if os.path.commonpath([start, os.path.abspath(current)]) != start:
                    break
            except ValueError:
                break
            if _complete_date_match(os.path.basename(current)):
                key = os.path.normcase(current)
                if key not in possible_parents:
                    possible_parents[key] = (current, [])
                possible_parents[key][1].append(music_dir)
            if os.path.normcase(current) == os.path.normcase(start):
                break
            current = os.path.dirname(current)

    for parent, descendants in sorted(possible_parents.values(), key=lambda value: (-len(value[0]), value[0])):
        parent_name = os.path.basename(parent)
        # A dated root with its own direct audio is not a pure named-part
        # container; preserve the existing root-audio and wrapper rules.
        if any(os.path.normcase(path) == os.path.normcase(parent) for path in descendants):
            continue
        if os.path.islink(parent):
            continue

        related: Dict[str, List[str]] = {}
        has_named_suffix = False
        invalid = False
        for music_dir in descendants:
            rel_parts = [piece for piece in os.path.relpath(music_dir, parent).split(os.sep) if piece]
            if not rel_parts:
                invalid = True
                break
            first = rel_parts[0]
            part_match = _DATED_NAMED_CHILD_SUFFIX_RE.fullmatch(first)
            if part_match and normalized_compare_value(part_match.group("base")) == normalized_compare_value(parent_name):
                has_named_suffix = True
            elif normalized_compare_value(first) != normalized_compare_value(parent_name):
                invalid = True
                break
            # A named part can contain a normal CD, Disc, Set, FLAC or other
            # recognized wrapper. Anything else may be a separate performance
            # and is never absorbed just because its outer folder matches.
            if any(
                _complete_date_match(piece) or not (
                    is_supplemental_show_child_name(piece)
                    or is_exact_wrapper_name(piece)
                    or looks_like_non_main_dir(piece)
                )
                for piece in rel_parts[1:]
            ):
                invalid = True
                break
            # Avoid following any symlink (including nested wrapper segments).
            current = parent
            for piece in rel_parts:
                current = os.path.join(current, piece)
                if os.path.islink(current):
                    invalid = True
                    break
            if invalid:
                break
            related.setdefault(os.path.normcase(first), []).append(music_dir)

        if invalid or len(related) < 2 or not has_named_suffix:
            continue
        parent_key = os.path.normcase(os.path.normpath(parent))
        for paths in related.values():
            for music_dir in paths:
                music_key = os.path.normcase(os.path.normpath(music_dir))
                if music_key in promoted:
                    # The deepest eligible dated show parent owns its parts.
                    continue
                promoted[music_key] = {
                    "aggregation_key": f"dated_named_parts::{parent_key}",
                    "main_dir_path": parent,
                    "main_dir_name": parent_name,
                    "aggregate_album_name": "",
                    "aggregate_release_base": "",
                    "aggregation_reason": "dated_named_show_parts",
                }
    return promoted


# Bare word-number parts are not generic wrappers: a directory called "one" can
# be a legitimate separate release. Admit them only with independent evidence
# that the siblings contain consecutive tracks from ONE dated performance.
_SEQUENTIAL_WORD_PART_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_SEQUENTIAL_WORD_TRACK_RE = re.compile(r"^\s*(\d{1,3})(?=[\s._-])")


def _sequential_word_part_track_numbers(music_dir: str) -> List[int]:
    """Read only direct, regular audio filenames; never infer from samples."""
    try:
        with os.scandir(music_dir) as iterator:
            entries = list(iterator)
    except OSError:
        return []
    tracks = []
    for entry in entries:
        try:
            if not entry.is_file(follow_symlinks=False) or not _is_music_file(entry.path):
                continue
        except OSError:
            return []
        stem = os.path.splitext(entry.name)[0]
        match = _SEQUENTIAL_WORD_TRACK_RE.match(stem)
        if match is None:
            return []
        tracks.append(int(match.group(1)))
    # At least two tracks per part, with a contiguous local sequence.
    tracks.sort()
    if len(tracks) < 2 or len(set(tracks)) != len(tracks):
        return []
    return tracks if tracks == list(range(tracks[0], tracks[-1] + 1)) else []


def _sequential_word_part_aggregation_info(
    music_dir_entries: Sequence[dict], start_path: str
) -> Dict[str, Dict[str, str]]:
    """Guarded ``Dated Show/one`` + ``Dated Show/two`` grouping.

    In addition to a dated common parent and a shared parent setlist, all
    direct music-bearing children must be uniquely numbered words and their
    real audio filenames must form a single continuous 01..N sequence. This
    excludes alternate takes (each starting with 01), artist subshows, mixed
    children, and broad collections. It does not move or rewrite source files.
    """
    start = os.path.abspath(os.path.normpath(start_path))
    by_parent: Dict[str, List[Tuple[int, str, dict]]] = {}
    all_by_parent: Dict[str, List[str]] = {}
    for entry in music_dir_entries or []:
        music_dir = _entry_music_dir(entry)
        if not music_dir:
            continue
        parent_dir = os.path.dirname(music_dir)
        parent_key = os.path.normcase(os.path.normpath(parent_dir))
        all_by_parent.setdefault(parent_key, []).append(music_dir)
        part = _SEQUENTIAL_WORD_PART_NUMBERS.get(os.path.basename(music_dir).casefold())
        if part is not None:
            by_parent.setdefault(parent_key, []).append((part, music_dir, entry))

    promoted: Dict[str, Dict[str, str]] = {}
    for parent_key, parts in by_parent.items():
        if len(parts) < 2 or len(parts) != len(all_by_parent.get(parent_key, [])):
            continue
        parts.sort(key=lambda item: item[0])
        if [index for index, _path, _entry in parts] != list(range(1, len(parts) + 1)):
            continue
        parent_dir = os.path.dirname(parts[0][1])
        # A show root cannot be a broad search/collection root, and its dated
        # name must yield one complete (not partial or unknown) show date.
        if not _complete_date_match(os.path.basename(parent_dir)):
            continue
        try:
            if os.path.commonpath([start, os.path.abspath(parent_dir)]) != start:
                continue
        except ValueError:
            continue
        if os.path.islink(parent_dir) or any(os.path.islink(path) for _, path, _ in parts):
            continue
        # Use an existing shared, readable-looking setlist at the parent.
        # Ignore housekeeping files; a child-only setlist is insufficient.
        try:
            shared = [
                item.name for item in os.scandir(parent_dir)
                if item.is_file(follow_symlinks=False)
                and os.path.splitext(item.name)[1].casefold() in {".txt", ".nfo"}
                and not re.search(r"(?i)md5|ffp|fpt|sfv|checksum|fingerprint|torrent|\blog\b", item.name)
            ]
        except OSError:
            continue
        if not shared:
            continue
        # An actual date must be attached to the same physical parent, not a
        # coincidental string in an unrelated ancestor.
        if not os.path.isdir(parent_dir):
            continue

        # A child setlist describing a different show invalidates the shared
        # parent evidence. For this narrow case, require the shared file only.
        try:
            child_sets = [
                name for _index, music_dir, _entry in parts
                for name in os.listdir(music_dir)
                if name.casefold().endswith((".txt", ".nfo"))
                and not re.search(r"(?i)md5|ffp|fpt|sfv|checksum|fingerprint|torrent|\blog\b", name)
            ]
        except OSError:
            continue
        if child_sets:
            continue

        all_tracks: List[int] = []
        valid = True
        for _index, music_dir, _entry in parts:
            tracks = _sequential_word_part_track_numbers(music_dir)
            if not tracks or tracks[0] != len(all_tracks) + 1:
                valid = False
                break
            all_tracks.extend(tracks)
        if not valid:
            continue
        for _index, music_dir, _entry in parts:
            promoted[os.path.normcase(os.path.normpath(music_dir))] = {
                "aggregation_key": f"sequential_word_parts::{parent_key}",
                "main_dir_path": parent_dir,
                "main_dir_name": os.path.basename(parent_dir),
                "aggregate_album_name": "",
                "aggregate_release_base": "",
                "aggregation_reason": "sequential_word_numbered_parts",
            }
    return promoted


def _collapse_buckets_by_show_root(buckets: Dict[str, dict]) -> Dict[str, dict]:
    """Merge overlapping buckets that resolve to one physical logical-show root.

    This prevents root audio and wrapper children from becoming independent
    Stage-3 jobs that can both rename/tag the same show directory.
    """
    collapsed: Dict[str, dict] = {}
    for bucket in buckets.values():
        root = os.path.normpath(bucket.get("main_dir_path", ""))
        root_key = os.path.normcase(root)
        if root_key not in collapsed:
            collapsed[root_key] = bucket
            continue
        target = collapsed[root_key]
        for key in ("music_dirs", "music_files", "music_sample_files", "music_media_extensions"):
            _extend_unique(target.setdefault(key, []), bucket.get(key, []) or [])
        target["music_file_count"] = int(target.get("music_file_count") or 0) + int(bucket.get("music_file_count") or 0)
        for key in ("aggregate_album_name", "aggregate_release_base"):
            if not target.get(key) and bucket.get(key):
                target[key] = bucket.get(key)
        reasons = [value for value in (target.get("aggregation_reason"), bucket.get("aggregation_reason")) if value]
        if len(set(reasons)) > 1:
            target["aggregation_reason"] = "shared_show_root:" + "+".join(dict.fromkeys(reasons))
        elif reasons:
            target["aggregation_reason"] = reasons[0]
        else:
            target["aggregation_reason"] = "shared_show_root"
    return {f"root::{key}": value for key, value in collapsed.items()}


# A numbered sibling may carry an arbitrary processing/source description, for
# example CD1 final, Disc two remastered, or Set first flac16. Parse the part
# identifier only at the beginning of a DIRECT child of a fully dated show;
# never change global folder/artist parsing or consult audio tags. Descriptors
# are not required to match because each disc may have been processed separately.
_DATED_DESCRIBED_PART_RE = re.compile(
    r"(?i)^(?:cd|disc|disk|set|part|tape)[\s._-]*"
    r"(?P<number>[1-9][0-9]?|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)"
    r"(?P<descriptor>(?:[\s._-]+[^\\/]+)?)$"
)
_PART_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
}


def _dated_described_part_sibling_info(music_dir_entries: Sequence[dict]) -> Dict[str, Dict[str, str]]:
    """Aggregate a complete series of direct numbered siblings of a dated show.

    Accept numeric/cardinal/ordinal labels, with any harmless trailing
    descriptor; require 1..N without duplicates and reject any other audio
    branch beneath that dated parent. This prevents mixing alternate editions
    or unrelated performances even when their individual tags agree. A lone
    part and Compliant mode keep their established independent behavior.
    """
    music_dirs = [_entry_music_dir(entry) for entry in music_dir_entries or []]
    music_dirs = [path for path in music_dirs if path]
    candidates: Dict[str, List[Tuple[str, int, str]]] = {}
    for music_dir in music_dirs:
        parent = os.path.dirname(music_dir)
        if not parent or not _complete_date_match(os.path.basename(parent)):
            continue
        matched = _DATED_DESCRIBED_PART_RE.fullmatch(os.path.basename(music_dir))
        if not matched or os.path.islink(parent) or os.path.islink(music_dir):
            continue
        number = matched.group("number").casefold()
        index = int(number) if number.isdigit() else (
            _PART_ORDINALS.get(number) or _consolidated_part_number(number)
        )
        descriptor = matched.group("descriptor").strip(" ._-")
        # A second show date is not a processing descriptor: fail closed.
        if _complete_date_match(descriptor):
            continue
        if index:
            parent_key = os.path.normcase(os.path.normpath(parent))
            candidates.setdefault(parent_key, []).append((music_dir, index, descriptor))

    promoted: Dict[str, Dict[str, str]] = {}
    for parent_key, members in candidates.items():
        if len(members) < 2:
            continue
        numbers = sorted(index for _path, index, _desc in members)
        if numbers != list(range(1, len(members) + 1)):
            continue
        parent = os.path.dirname(members[0][0])
        below = [path for path in music_dirs if os.path.normcase(os.path.normpath(path)) == parent_key or _is_path_below(parent, path)]
        member_keys = {os.path.normcase(os.path.normpath(path)) for path, _index, _desc in members}
        if len(below) != len(members) or {os.path.normcase(os.path.normpath(path)) for path in below} != member_keys:
            continue
        legacy_final_pair = all(desc.casefold() == "final" for _path, _index, desc in members)
        for path, _index, _desc in members:
            promoted[os.path.normcase(os.path.normpath(path))] = {
                "aggregation_key": f"dated_described_part::{parent_key}",
                "main_dir_path": parent,
                "main_dir_name": os.path.basename(parent),
                "aggregate_album_name": "",
                "aggregate_release_base": "",
                "aggregation_reason": (
                    "dated_final_disc_siblings" if legacy_final_pair
                    else "dated_described_part_siblings"
                ),
            }
    return promoted



def _dated_artist_numbered_part_info(music_dir_entries: Sequence[dict]) -> Dict[str, Dict[str, str]]:
    """Recognize artist-labelled disc folders (e.g. HOOKER1, HOOKER2).

    Only a complete, consecutive series of direct children of a dated show
    qualifies. The common label must match a whole artist-name token or the
    compact full artist prefix before the date. Do not use tags or resolved
    metadata to guess ownership; unrelated branches remain independent.
    """
    music_dirs = [os.path.normpath(_entry_music_dir(entry))
                  for entry in music_dir_entries or [] if _entry_music_dir(entry)]
    by_parent: Dict[str, List[str]] = {}
    for path in music_dirs:
        by_parent.setdefault(os.path.normcase(os.path.dirname(path)), []).append(path)
    promoted: Dict[str, Dict[str, str]] = {}
    for parent_key, paths in by_parent.items():
        if len(paths) < 2:
            continue
        parent = os.path.dirname(paths[0])
        parent_name = os.path.basename(parent)
        date_match = _complete_date_match(parent_name)
        if not date_match or os.path.islink(parent):
            continue
        artist_prefix = parent_name[:int(date_match["start"])]
        tokens = re.findall(r"[^\W\d_]+", artist_prefix.casefold())
        valid_labels = {token for token in tokens if len(token) >= 3}
        compact_artist = "".join(tokens)
        if len(compact_artist) >= 3:
            valid_labels.add(compact_artist)
        # A separately classified recording owns its own descendants.
        if split_classification_markers(parent_name, include_parts=True)[1]:
            continue
        labels, numbers = set(), []
        for path in paths:
            match = re.fullmatch(r"([^\W\d_]+)[ ._-]*(\d{1,3})", os.path.basename(path), re.I)
            if not match or os.path.islink(path):
                break
            label = match[1].casefold()
            if label not in valid_labels:
                break
            labels.add(label)
            numbers.append(int(match[2]))
        if (len(numbers) != len(paths) or len(labels) != 1
                or sorted(numbers) != list(range(1, len(paths) + 1))):
            continue
        # All discovered music beneath this root must belong to these direct
        # parts. Never promote a root containing direct audio or another show.
        below = {os.path.normcase(path) for path in music_dirs
                 if os.path.normcase(path) == parent_key or _is_path_below(parent, path)}
        if below != {os.path.normcase(path) for path in paths}:
            continue
        for path in paths:
            promoted[os.path.normcase(path)] = {
                "aggregation_key": f"dated_artist_numbered_parts::{parent_key}",
                "main_dir_path": parent,
                "main_dir_name": parent_name,
                "aggregate_album_name": "",
                "aggregate_release_base": "",
                "aggregation_reason": "dated_artist_numbered_parts",
            }
    return promoted


def _compliant_wrapper_sibling_info(music_dir_entries: Sequence[dict], start_path: str) -> Dict[str, Dict[str, str]]:
    """Group a *complete* dated show's plain Disc/CD/Set siblings in Compliant mode.

    Unlike broad non-compliant release aggregation, only immediate, media-bearing,
    homogeneous, consecutive numbered wrappers (01..N) qualify, and the parent
    must itself identify a performance. This avoids merging collection folders,
    unrelated named parts, lone discs, and direct parent audio.
    """
    rows_by_parent: Dict[str, List[Tuple[str, str, str, int]]] = {}
    all_music = {os.path.normcase(os.path.normpath(_entry_music_dir(item)))
                 for item in music_dir_entries or [] if _entry_music_dir(item)}
    exact_part = re.compile(
        r"(?i)^(?P<kind>disc|disk|cd|set|part|tape|side)[\s._-]*"
        r"(?P<number>\d{1,2}|i{1,3}|iv|one|two|three|four)$"
    )
    word_numbers = {"one": 1, "two": 2, "three": 3, "four": 4,
                    "i": 1, "ii": 2, "iii": 3, "iv": 4}
    for item in music_dir_entries or []:
        path = os.path.normpath(_entry_music_dir(item))
        if not path:
            continue
        parent = os.path.dirname(path)
        match = exact_part.fullmatch(os.path.basename(path))
        kind = (match.group("kind").lower() if match else "")
        if kind in {"disc", "disk"}:
            kind = "disc"
        part = (match.group("number").lower() if match else "")
        number = word_numbers.get(part, int(part) if part.isdecimal() else 0)
        rows_by_parent.setdefault(os.path.normcase(parent), []).append((path, parent, kind, number))

    promoted: Dict[str, Dict[str, str]] = {}
    for parent_key, rows in rows_by_parent.items():
        if len(rows) < 2 or parent_key in all_music:
            continue
        parent = rows[0][1]
        if os.path.normcase(parent) == os.path.normcase(os.path.normpath(start_path)):
            continue
        kinds = {kind for _path, _parent, kind, _number in rows}
        numbers = sorted(number for _path, _parent, _kind, number in rows)
        if len(kinds) != 1 or not next(iter(kinds)) or numbers != list(range(1, len(rows) + 1)):
            continue
        parent_name = os.path.basename(parent)
        if not (_complete_date_match(parent_name) or _compliant_text_has_folder_pattern(parent_name)):
            continue
        for path, _parent, _kind, _number in rows:
            promoted[os.path.normcase(path)] = {
                "aggregation_key": f"compliant_wrappers::{parent_key}",
                "main_dir_path": parent,
                "main_dir_name": parent_name,
                "aggregation_reason": "compliant_disc_set_siblings",
            }
    return promoted


def _independent_relationship_root(music_dir: str, start_path: str) -> str:
    current = os.path.abspath(music_dir)
    root = os.path.abspath(start_path)
    while current and _physical_path_is_same_or_under(current, root):
        leaf = os.path.basename(current)
        base, markers = split_classification_markers(leaf, include_parts=True)
        if markers and _complete_date_match(base):
            return current
        if current == root:
            break
        current = os.path.dirname(current)
    return ""


def _explicit_supplement_component(name: str, parent_name: str) -> bool:
    """Narrow, named recording supplements, never a separately dated show."""
    if is_supplemental_show_child_name(name) or re.fullmatch(
            r"(?i)(?:work[ _.-]+samples|more[ _.-]+(?:mono|stereo)[ _.-]+version|"
            r"\d+[ _.-]+songs?[ _.-]+bonus|bonus[ _.-]+(?:tracks?|recording|audience[ _.-]+recording))", name):
        return not _complete_date_match(name)
    if (re.match(r"(?i)^bonus\s*[-:]", name) and not _complete_date_match(name)
            and re.search(r"(?i)\b(?:transfer|remaster(?:ed)?|recording|tape|source|audience|soundboard|matrix)\b", name)):
        return True
    end = re.fullmatch(r"(?i)[a-z0-9]+[_. -]+(\d{4}-\d{2}-\d{2})[_. -]+end[_. -]*of[_. -]*set", name)
    return bool(end and end[1] in parent_name)


def _absorb_explicit_supplemental_buckets(buckets: Dict[str, dict]) -> Dict[str, dict]:
    """Attach expressly supplemental child audio to an existing audio root.

    The owner must already be a logical music-bearing group. Do not infer an
    owner merely from a convenient ancestor name. Unrelated opening acts and
    separately dated performances remain independent.
    """
    roots = {os.path.normcase(os.path.normpath(b["main_dir_path"])): b for b in buckets.values()}
    for key in sorted(roots, key=lambda v: len(v.split(os.sep)), reverse=True):
        child = roots.get(key)
        if child is None:
            continue
        current = os.path.dirname(key)
        while current and current != os.path.dirname(current):
            owner = roots.get(current)
            if owner is not None:
                parts = os.path.relpath(child["main_dir_path"], owner["main_dir_path"]).split(os.sep)
                if all(_explicit_supplement_component(part, owner["main_dir_name"]) for part in parts):
                    for field in ("music_dirs", "music_files", "music_sample_files", "music_media_extensions"):
                        _extend_unique(owner.setdefault(field, []), child.get(field, []) or [])
                    owner["music_file_count"] = int(owner.get("music_file_count") or 0) + int(child.get("music_file_count") or 0)
                    owner["aggregation_reason"] = "explicit_recording_supplements"
                    del roots[key]
                break
            current = os.path.dirname(current)
    return {f"root::{key}": value for key, value in roots.items()}


def _build_groups_from_search_path(config, start_path: str) -> List[dict]:
    logged_paths = load_complete_path_lines(config)
    music_dir_entries = _discover_music_dirs_from_logged_paths(config, logged_paths, start_path)

    # Non-compliant mode treats sibling release parts as one logical show when
    # the music directory is, or ends in, a wrapper-like disc/part suffix.
    # Compliant mode aggregates only verified, consecutive, homogeneous
    # plain Disc/CD/Set siblings beneath a recognizable show parent.
    buckets: Dict[str, dict] = {}
    volume_parent_info = _volume_part_parent_info(music_dir_entries)
    wrapper_parent_info = _wrapper_part_parent_info(music_dir_entries)
    nested_wrapper_info = _nested_wrapper_container_aggregation_info(
        music_dir_entries,
        volume_parent_info=volume_parent_info,
        wrapper_parent_info=wrapper_parent_info,
    )
    consolidated_sibling_info = _consolidated_sibling_collection_info(music_dir_entries)
    dated_named_info = _dated_named_child_aggregation_info(music_dir_entries, start_path)
    dated_described_part_info = _dated_described_part_sibling_info(music_dir_entries)
    artist_numbered_info = _dated_artist_numbered_part_info(music_dir_entries)
    dated_supplemental_info = _dated_supplemental_descendant_info(music_dir_entries, start_path)
    sequential_word_info = _sequential_word_part_aggregation_info(music_dir_entries, start_path)
    if getattr(config, "compliant", False):
        sibling_info = _compliant_wrapper_sibling_info(music_dir_entries, start_path)
        for entry in music_dir_entries:
            music_dir = _entry_music_dir(entry)
            relationship_root = _independent_relationship_root(music_dir, start_path)
            info = ({"aggregation_key": f"recording::{os.path.normcase(relationship_root)}",
                     "main_dir_path": relationship_root, "main_dir_name": os.path.basename(relationship_root),
                     "aggregation_reason": "independent_recording"} if relationship_root else
                    sibling_info.get(os.path.normcase(os.path.normpath(music_dir)))
                    or artist_numbered_info.get(os.path.normcase(os.path.normpath(music_dir))))
            if info:
                key = info["aggregation_key"]
                bucket = buckets.setdefault(key, _new_group_bucket(
                    info["main_dir_path"], info["main_dir_name"],
                    aggregation_reason=info["aggregation_reason"],
                ))
            else:
                key = f"single::{os.path.normcase(os.path.normpath(music_dir))}"
                bucket = buckets.setdefault(
                    key, _new_group_bucket(music_dir, os.path.basename(os.path.normpath(music_dir)))
                )
            _add_entry_to_bucket(bucket, entry)
    else:
        for entry in sorted(music_dir_entries, key=lambda item: _entry_music_dir(item).lower()):
            throttle_point(config)
            music_dir = _entry_music_dir(entry)
            music_key = os.path.normcase(os.path.normpath(music_dir))
            relationship_root = _independent_relationship_root(music_dir, start_path)
            info = ({"aggregation_key": f"recording::{os.path.normcase(relationship_root)}",
                     "main_dir_path": relationship_root, "main_dir_name": os.path.basename(relationship_root),
                     "aggregation_reason": "independent_recording"} if relationship_root else
                    dated_named_info.get(music_key))
            if info is None:
                info = dated_described_part_info.get(music_key)
            if info is None:
                info = artist_numbered_info.get(music_key)
            if info is None:
                info = consolidated_sibling_info.get(music_key)
            if info is None:
                info = nested_wrapper_info.get(music_key)
            if info is None:
                info = sequential_word_info.get(music_key)
            if info is None:
                info = dated_supplemental_info.get(music_key)
            if info is None:
                info = _wrapper_release_aggregation_info(music_dir, volume_parent_info, wrapper_parent_info)
            if info:
                key = info["aggregation_key"]
                bucket = buckets.setdefault(key, _new_group_bucket(
                    info["main_dir_path"],
                    info["main_dir_name"],
                    aggregate_album_name=info.get("aggregate_album_name", ""),
                    aggregate_release_base=info.get("aggregate_release_base", ""),
                    aggregation_reason=info.get("aggregation_reason", ""),
                ))
            else:
                key = f"single::{os.path.normcase(music_dir)}"
                bucket = buckets.setdefault(key, _new_group_bucket(music_dir, os.path.basename(music_dir)))
            _add_entry_to_bucket(bucket, entry)

    if not getattr(config, "compliant", False):
        buckets = _absorb_explicit_supplemental_buckets(_collapse_buckets_by_show_root(buckets))

    groups: List[dict] = []
    for _key, bucket in sorted(buckets.items(), key=lambda item: (item[1]["main_dir_path"].lower(), item[0].lower())):
        throttle_point(config)
        music_dirs = _unique_paths_preserve_order(bucket.get("music_dirs", []))
        music_files = _unique_paths_preserve_order(sorted(bucket.get("music_files", []), key=lambda value: value.lower()))
        music_sample_files = _unique_paths_preserve_order(sorted(bucket.get("music_sample_files", []), key=lambda value: value.lower()))
        music_media_extensions = sorted({str(ext or "").lower() for ext in bucket.get("music_media_extensions", []) if str(ext or "").strip()})
        main_dir_path = os.path.normpath(bucket["main_dir_path"])
        setlist_files: List[str] = []
        generated_info = os.path.join(main_dir_path, "info.txt")
        if bucket.get("aggregation_reason") == "consolidated_sibling_collection" and os.path.isfile(generated_info):
            setlist_files.append(generated_info)
        for music_dir in music_dirs:
            setlist_files.extend(find_setlist_files_for_music_dir(logged_paths, music_dir, main_dir_path))
        setlist_files = _unique_paths_preserve_order(setlist_files)
        chosen = setlist_files[0] if setlist_files else ""
        item = {
            "main_dir_path": main_dir_path,
            "search_root": os.path.abspath(start_path),
            "main_dir_name": bucket["main_dir_name"],
            "music_dirs": music_dirs,
            "music_files": music_files,
            "music_sample_files": music_sample_files,
            "music_media_extensions": music_media_extensions,
            "txt_files": setlist_files,
            "setlist_files": setlist_files,
            "setlist_file": chosen,
            "aggregate_album_name": bucket.get("aggregate_album_name", ""),
            "aggregate_release_base": bucket.get("aggregate_release_base", ""),
            "aggregation_reason": bucket.get("aggregation_reason", ""),
        }
        item["music_file_count"] = int(bucket.get("music_file_count") or len(item["music_files"]))
        if getattr(config, "compliant", False):
            item.update({
                "flac_tag_samples": [],
                "flac_tag_artist_values": [],
                "flac_tag_album_values": [],
                "flac_tag_albumartist_values": [],
                "flac_tag_date_values": [],
            })
        else:
            item.update(collect_group_flac_tag_info(_flac_tag_sample_files_for_group(item)))
        groups.append(item)

    return groups

def _path_parts(path_name: str) -> List[str]:
    parts: List[str] = []
    current = os.path.normpath(path_name)
    while True:
        head, tail = os.path.split(current)
        if tail:
            parts.append(tail)
        if not head or head == current:
            break
        current = head
    parts = list(reversed(parts))
    # On WSL/Linux, Windows drive-rooted inputs such as D:\Music are
    # normalized to /mnt/d/Music.  The /mnt/<drive> mount prefix is storage
    # plumbing, not music metadata.  Do not let /mnt or the drive letter become
    # candidate artist/date/location path parts, and do not let a comma-bearing
    # artist folder such as "Dudek, Les" be effectively displaced by /mnt/d.
    if len(parts) >= 2 and parts[0].casefold() == "mnt" and re.fullmatch(r"[A-Za-z]", parts[1] or ""):
        return parts[2:]
    return parts



def _is_wrapper(name: str) -> bool:
    stripped = compact_ws(name)
    if not stripped:
        return True
    if FOUR_DIGIT_WRAPPER_RE.fullmatch(stripped):
        return True
    # Metadata parsing must discard only folders that are themselves wrappers.
    # A meaningful show/release component may legitimately contain words such
    # as "FM Broadcast", "Soundboard", "FLAC", or "Audio".  The broader
    # contains-wrapper test is still used by setlist/wrapper relationship code,
    # but using it here can hide the strongest Artist/Date path evidence.
    return looks_like_non_main_dir(stripped) or is_exact_wrapper_name(stripped)



def _physical_metadata_path_parts(music_dir: str) -> Iterable[Tuple[str, str]]:
    # Metadata names omit the drive/UNC root and WSL mount infrastructure,
    # but evidence must retain the real path for same-folder identity checks.
    current = os.path.normpath(music_dir)
    for raw in reversed(_path_parts(music_dir)):
        yield raw, current
        current = os.path.dirname(current)


def _candidate_path_parts(music_dir: str) -> List[Tuple[str, str]]:
    candidates: List[Tuple[str, str]] = []
    for raw, part_path in _physical_metadata_path_parts(music_dir):
        cleaned = _clean_piece(_strip_trailing_parenthetical_items(strip_classification_markers(raw)))
        if not cleaned or _is_wrapper(cleaned):
            continue
        candidates.append((cleaned, part_path))
    return candidates



def _dash_album_candidate_parts(group: dict) -> List[Tuple[str, str]]:
    """Artist–Album syntax describes the logical SHOW folder, never storage.

    A collection ancestor can accidentally start with an exact Artist DB key
    (e.g. abc-x-y-z), so even DB-gated unspaced dash parsing must not scan
    ancestors. Genuine disc/part aggregation supplies its logical show root;
    the separately verified video-wrapper path remains handled by the
    compliant path selector. Date-only descendants continue to get artists
    from the guarded artist-directory fallback, not ancestor album parsing.
    """
    path = group.get("main_dir_path", "")
    if not path:
        return []
    key = os.path.normcase(os.path.normpath(path))
    return [(text, source) for text, source in _candidate_path_parts(path)
            if os.path.normcase(os.path.normpath(source)) == key]


def _all_clean_path_parts(music_dir: str) -> List[Tuple[str, str]]:
    results: List[Tuple[str, str]] = []
    for raw, part_path in _physical_metadata_path_parts(music_dir):
        cleaned = _clean_piece(_strip_trailing_parenthetical_items(strip_classification_markers(raw)))
        if not cleaned:
            continue
        results.append((cleaned, part_path))
    return results



def _eligible_artist_path_parts(group: dict) -> List[Tuple[str, str]]:
    parts: List[Tuple[str, str]] = []
    seen = set()
    music_dirs = list(group.get("music_dirs", []) or [])
    if not music_dirs and group.get("main_dir_path"):
        music_dirs = [group.get("main_dir_path")]
    root = group.get("search_root")
    main_path = group.get("main_dir_path", "")
    for music_dir in music_dirs:
        for cleaned, part_path in _all_clean_path_parts(music_dir):
            if root and not _physical_path_is_same_or_under(part_path, root):
                continue
            # POSIX mount plumbing is not artist metadata, even if explicitly
            # selected as the collection root.
            physical = os.path.abspath(part_path).replace("\\", "/")
            if re.fullmatch(r"/(?:Volumes/[^/]+|mnt/[^/]+|media/[^/]+(?:/[^/]+)?|run/media/[^/]+(?:/[^/]+)?)", physical, re.I):
                continue
            if root and main_path and not _physical_path_is_same_or_under(part_path, main_path):
                # Dated show with an explicit artist prefix: do not replace it
                # with the name of a container. Compact trading abbreviations
                # remain eligible when the ancestor independently matches them.
                leaf = os.path.basename(os.path.normpath(main_path))
                match = re.search(r"(?<![0-9])(?:18|19|20)[0-9]{2}[-_.][0-9xX]{2}[-_.][0-9xX]{2}", leaf)
                if match:
                    prefix = leaf[:match.start()].strip(" -_.")
                    if prefix and not (len(prefix) <= 4 and not leaf[match.start()-1].isspace()):
                        continue
                if group.get("flac_tag_artist_values") or group.get("flac_tag_albumartist_values"):
                    continue
            if (
                INTEGER_RE.fullmatch(cleaned)
                or len(cleaned) == 1
                or _is_wrapper(cleaned)
                # Build 620: a descriptive Disc/CD/Set child names a recording
                # part, NOT its performer.  A real artist embedded in a track
                # title ("Disc2 - Love Rain O'er Me") must not conflict with
                # the exact artist directory above the dated show.  Only
                # skip it for generic artist scans; the original folder name
                # remains intact for grouping, transfer, and setlist handling.
                or _DATED_DESCRIBED_PART_RE.fullmatch(cleaned)
            ):
                continue
            key = cleaned.casefold()
            if key in seen:
                continue
            seen.add(key)
            parts.append((cleaned, part_path))
    return parts



def _letters_only_compare(text: str) -> str:
    return re.sub(r"[^a-z]+", "", (text or "").lower())



def _has_subset_relationship(left: str, right: str) -> bool:
    left_norm = _letters_only_compare(left)
    right_norm = _letters_only_compare(right)
    if not left_norm or not right_norm:
        return False
    return left_norm == right_norm or left_norm in right_norm or right_norm in left_norm



def _normalized_length(text: str) -> int:
    return len(_letters_only_compare(text))



def _strip_string1_articles(text: str) -> str:
    value = compact_ws(text)
    value = THE_PREFIX_RE.sub("", value)
    value = THE_SUFFIX_RE.sub("", value)
    return compact_ws(value)



def _normalize_year_token(token: str) -> str:
    value = (token or "").strip().lower()
    if not value:
        return ""
    if re.fullmatch(r"\d{2}", value):
        short = int(value)
        current_year = date.today().year
        century = (current_year // 100) * 100
        candidate = century + short
        if candidate > current_year:
            candidate -= 100
        return f"{candidate:04d}"
    if re.fullmatch(YEAR4_FULL_RE_TEXT, value):
        return value if int(value) <= date.today().year else ""
    if re.fullmatch(YEAR4_PARTIAL_RE_TEXT, value):
        return value
    return ""


def _unknown_placeholders_are_right_suffix(year_norm: str, month_norm: str, day_norm: str) -> bool:
    """Allow x placeholders only as a contiguous right-side suffix.

    Valid examples include 2001-04-1x, 2001-04-xx, 2004-0x-xx,
    200x-xx-xx, 202x-xx-xx, 19xx-xx-xx, 20xx-xx-xx, and xxxx-xx-xx.
    The century-known forms 19xx and 20xx are legitimate partial years;
    broader one-digit-known forms such as 1xxx and 2xxx remain rejected.
    Invalid examples also include xxxx-04-14, 2001-x4-14,
    2001-xx-14, and 2001-04-x4.
    """
    compact = f"{year_norm}{month_norm}{day_norm}".lower()
    return bool(re.fullmatch(r"[0-9]*x*", compact))


def _normalize_partial_component(token: str, component: str) -> str:
    value = (token or "").strip().lower()
    if not value:
        return ""
    if value in {"0", "00", "x", "xx"}:
        return "xx"
    if not re.fullmatch(r"[0-9x]{1,2}", value):
        return ""
    if value.isdigit():
        number = int(value)
        if component == "month":
            if not 1 <= number <= 12:
                return ""
        else:
            if not 1 <= number <= 31:
                return ""
        return f"{number:02d}"
    if len(value) == 1:
        return "xx" if value == "x" else ""
    if value == "xx":
        return value
    first, second = value[0], value[1]
    if component == "month":
        if second == "x":
            if first not in {"0", "1"}:
                return ""
            return value
        if first == "x":
            if second not in "0123456789":
                return ""
            return value
        return ""
    if second == "x":
        if first not in {"0", "1", "2", "3"}:
            return ""
        return value
    if first == "x":
        return value
    return ""



def _normalize_date(year: str, month: str, day: str) -> str:
    year_norm = _normalize_year_token(year)
    month_norm = _normalize_partial_component(month, "month")
    day_norm = _normalize_partial_component(day, "day")
    if not year_norm or not month_norm or not day_norm:
        return ""
    if not _unknown_placeholders_are_right_suffix(year_norm, month_norm, day_norm):
        return ""
    if year_norm.isdigit() and month_norm.isdigit() and day_norm.isdigit():
        try:
            candidate_date = date(int(year_norm), int(month_norm), int(day_norm))
        except ValueError:
            return ""
        if candidate_date > date.today():
            return ""
    return f"{year_norm}-{month_norm}-{day_norm}"


def _normalize_filename_date(date_value: str) -> str:
    """Return a filename-derived date in normalized form without stripping day precision."""
    return date_value or ""




def _normalize_year_range(left: str, right: str, *, enforce_max_span: bool = True) -> str:
    """Normalize a 4-digit year range as yyyy-yyyy.

    Explicit four-digit ranges such as 1917-1939 are valid as long as the
    years increase left-to-right.  The five-year span cap is retained only for
    shorthand-derived ranges where a two-digit component had to be expanded.
    """
    left_text = str(left or "").strip()
    right_text = str(right or "").strip()
    if not (re.fullmatch(YEAR4_FULL_RE_TEXT, left_text) and re.fullmatch(YEAR4_FULL_RE_TEXT, right_text)):
        return ""
    if int(right_text) <= int(left_text):
        return ""
    if enforce_max_span and int(right_text) - int(left_text) > MAX_YEAR_RANGE_SPAN:
        return ""
    return f"{left_text}-{right_text}"


def _expand_two_digit_year_near_base(value: str, base_year: int) -> str:
    """Expand a two-digit range component near the preceding year.

    The normal case keeps the component in the same century (1996-97 ->
    1997). A century rollover is allowed only for values such as 1999-00,
    where the base year is near the end of the century and the short year is
    near the beginning of the next one. This rejects decreasing ranges such as
    1998-97 instead of treating them as 1998-2097.
    """
    text = str(value or "").strip()
    if re.fullmatch(YEAR4_FULL_RE_TEXT, text):
        return text
    if not re.fullmatch(r"\d{2}", text):
        return ""
    short = int(text)
    century = (base_year // 100) * 100
    same_century = century + short
    if same_century > base_year and 1900 <= same_century <= 2099:
        return f"{same_century:04d}"
    base_short = base_year % 100
    if base_short >= 90 and short <= 35:
        rolled = century + 100 + short
        if 1900 <= rolled <= 2099:
            return f"{rolled:04d}"
    return ""


def _normalize_dashed_year_range(range_text: str) -> str:
    """Normalize dash/underscore year ranges like 1996-97, 96_98, and 1996-1998.

    Ranges may use only dashes or underscores, not dots, spaces, slashes, or
    compact 8-digit forms. Each successive component must increase.  Fully
    explicit four-digit ranges are not span-capped; shorthand/mixed ranges keep
    the five-year cap to avoid false positives.
    """
    raw = str(range_text or "").strip()
    if not raw or _is_audio_rate_depth_reference(raw):
        return ""
    if "-" in raw and "_" in raw:
        return ""
    separator = "_" if "_" in raw else "-"
    parts = raw.split(separator)
    if len(parts) < 2 or len(parts) > 4:
        return ""
    if any(not re.fullmatch(r"\d{2}|(?:19|20)\d{2}", part) for part in parts):
        return ""
    all_parts_are_four_digit_years = all(re.fullmatch(YEAR4_FULL_RE_TEXT, part) for part in parts)

    first = parts[0]
    if len(first) == 4:
        years = [int(first)]
    else:
        first_year = _normalize_year_token(first)
        if not first_year or not first_year.isdigit():
            return ""
        years = [int(first_year)]

    for part in parts[1:]:
        expanded = _expand_two_digit_year_near_base(part, years[-1])
        if not expanded or not expanded.isdigit():
            return ""
        year = int(expanded)
        if year <= years[-1]:
            return ""
        years.append(year)

    if not all_parts_are_four_digit_years and years[-1] - years[0] > MAX_YEAR_RANGE_SPAN:
        return ""

    return f"{years[0]:04d}-{years[-1]:04d}"


def _normalize_compact_year_plus_two_range(year_text: str, tail_text: str) -> str:
    """Return yyyy-yyyy for compact yyyyYY only when YY plausibly advances the year."""
    year_norm = _normalize_year_token(year_text)
    tail = str(tail_text or "").strip()
    if not (year_norm and year_norm.isdigit() and re.fullmatch(r"\d{2}", tail)):
        return ""
    expanded = _expand_two_digit_year_near_base(tail, int(year_norm))
    if not expanded:
        return ""
    return _normalize_year_range(year_norm, expanded)


def _normalize_four_plus_four_range_candidate(year_text: str, tail_text: str, separator: str) -> str:
    """Return a range for the dash form yyyy-yyyy, never for the space form."""
    if separator != "-":
        return ""
    if not re.fullmatch(YEAR4_FULL_RE_TEXT, str(tail_text or "")):
        return ""
    return _normalize_year_range(_normalize_year_token(year_text), str(tail_text or ""), enforce_max_span=False)


def _normalize_four_plus_four_date_candidate(year_text: str, tail_text: str, separator: str) -> str:
    """Normalize yyyy MMDD / yyyy DDMM and non-range yyyy-MMDD / yyyy-DDMM.

    The dash form is first checked as a possible yyyy-yyyy range by
    _normalize_four_plus_four_range_candidate.  Only non-range dash forms are
    allowed to become compact dates.  The space form must resolve to an actual
    valid date in either US MMDD or European DDMM order; ambiguous valid values
    continue to prefer the US MMDD interpretation to match the existing
    END_FIRST_RE behavior.
    """
    tail = str(tail_text or "").strip().lower()
    if not re.fullmatch(r"\d{4}", tail):
        return ""
    if separator == "-" and _normalize_four_plus_four_range_candidate(year_text, tail, separator):
        return ""

    # Prefer US-style MMDD, then accept European-style DDMM when MMDD is not
    # a valid date.  This makes 2001 0414 and 2001 1404 both resolve to
    # 2001-04-14 while still rejecting impossible values.
    mdy = _normalize_date(year_text, tail[:2], tail[2:])
    if mdy:
        return mdy
    dmy = _normalize_date(year_text, tail[2:], tail[:2])
    if dmy:
        return dmy
    return ""

def _month_name_to_number(name: str) -> str:
    month = MONTHS.get((name or "").strip().lower())
    return f"{month:02d}" if month else ""



def _strip_ordinal(day_value: str) -> str:
    text = (day_value or "").strip()
    match = ORDINAL_RE.fullmatch(text)
    return match.group(1) if match else text


def _day_range_values(day_sequence: str) -> List[str]:
    """Return 2-3 day values from one same-month range, or [] when malformed.

    A range may use either dashes (including typographic dashes) or commas
    between its day numbers.  When three dates are present, the same separator
    family must be used throughout so mixed punctuation does not broaden the
    existing numeric-date separator rules.
    """
    sequence = str(day_sequence or "").strip()
    if not sequence:
        return []
    days = re.findall(DAY_TOKEN_RE_TEXT, sequence)
    if len(days) not in {2, 3}:
        return []
    separators = re.findall(r"[-,\u2013\u2014]", sequence)
    if len(separators) != len(days) - 1:
        return []
    separator_families = {"," if item == "," else "-" for item in separators}
    if len(separator_families) != 1:
        return []
    return [_strip_ordinal(day) for day in days]


def _normalize_same_month_day_range(year: str, month: str, day_sequence: str) -> str:
    """Return the first yyyy-mm-dd for one validated same-month multi-day range.

    TLO uses the first date as the canonical show date.  A range contains the
    first day plus one or two trailing day values, and every day must be a real
    calendar date in the same month and strictly increase left-to-right.
    """
    year_norm = _normalize_year_token(year)
    month_norm = _normalize_partial_component(month, "month")
    days = _day_range_values(day_sequence)
    if not (year_norm and year_norm.isdigit() and month_norm and month_norm.isdigit() and days):
        return ""
    try:
        day_numbers = [int(value) for value in days]
    except ValueError:
        return ""
    if any(right <= left for left, right in zip(day_numbers, day_numbers[1:])):
        return ""
    for day in day_numbers:
        try:
            candidate_date = date(int(year_norm), int(month_norm), day)
        except ValueError:
            return ""
        # A range is one performance identity. No date in it may lie in the
        # future, even when its first (canonical) day is today or earlier.
        if candidate_date > date.today():
            return ""
    return f"{year_norm}-{month_norm}-{day_numbers[0]:02d}"


def _date_analysis_window(text: str) -> tuple[str, int]:
    """Return the bounded trailing date-analysis window and source offset."""
    value = str(text or "")
    if len(value) <= DATE_ANALYSIS_MAX_CHARS:
        return value, 0
    offset = len(value) - DATE_ANALYSIS_MAX_CHARS
    return value[offset:], offset


def _same_month_day_range_candidates(text: str) -> List[Dict[str, str]]:
    """Return range-shaped date candidates, including invalid ones for blocking.

    Invalid range-shaped values still occupy their full span so the ordinary
    date parser cannot silently accept only the first yyyy-mm-dd (or first
    textual date) from a descending or impossible range.
    """
    value, base_offset = _date_analysis_window(text)
    if not value:
        return []
    rows: List[Dict[str, str]] = []
    seen = set()

    def add(match, year: str, month: str, days: str) -> None:
        month_norm = _normalize_partial_component(month, "month")
        # Preserve existing year-range behavior such as 1996-97-98.  A numeric
        # candidate becomes a multi-day range only when its month is plausible.
        if not month_norm or not month_norm.isdigit():
            return
        start = match.start() + base_offset
        end = match.end() + base_offset
        key = (start, end)
        if key in seen:
            return
        seen.add(key)
        rows.append({
            "raw": match.group(0),
            "normalized": _normalize_same_month_day_range(year, month_norm, days),
            "start": start,
            "end": end,
            "date_range_kind": "same_month_day",
        })

    for match in YEAR_FIRST_SAME_MONTH_DAY_RANGE_RE.finditer(value):
        add(match, match.group("year"), match.group("month"), match.group("days"))
    for match in MONTH_DAY_RANGE_YEAR_RE.finditer(value):
        add(match, match.group("year"), _month_name_to_number(match.group("month_name")), match.group("days"))
    for match in DAY_RANGE_MONTH_YEAR_RE.finditer(value):
        add(match, match.group("year"), _month_name_to_number(match.group("month_name")), match.group("days"))
    for match in YEAR_MONTHNAME_DAY_RANGE_RE.finditer(value):
        add(match, match.group("year"), _month_name_to_number(match.group("month_name")), match.group("days"))

    rows.sort(key=lambda item: (int(item["start"]), int(item["end"])))
    return rows


def _span_overlaps(start: int, end: int, spans: Sequence[Tuple[int, int]]) -> bool:
    return any(not (end <= span_start or start >= span_end) for span_start, span_end in spans)



AUDIO_RATE_DEPTH_RE = re.compile(
    r"(?i)(?<!\d)(?:"
    r"(?:44(?:\.1)?|48|88(?:\.2)?|96|176(?:\.4)?|192)\s*[-/]\s*(?:16|24|32)"
    r"|(?:16|24|32)\s*[-/]\s*(?:44(?:\.1)?|48|88(?:\.2)?|96|176(?:\.4)?|192)"
    r")(?![0-9xX])"
)


def _is_audio_rate_depth_reference(raw: str) -> bool:
    return bool(AUDIO_RATE_DEPTH_RE.search(str(raw or "")))


def _separator_kind(separator: str) -> str:
    cleaned = re.sub(r",+", "", str(separator or "")).strip()
    if not cleaned:
        return "space"
    if "-" in cleaned:
        return "-"
    if "/" in cleaned:
        return "/"
    if "." in cleaned:
        return "."
    if "_" in cleaned:
        return "_"
    if cleaned.isspace() or re.fullmatch(r"\s+", cleaned):
        return "space"
    return cleaned


def _is_year_space_month_punct_day_exception(raw: str) -> bool:
    """Allow one narrow repair case for malformed year-first dates.

    Folder names occasionally contain a complete date with a dash between the
    year and month and a space before the day, e.g. ``2014-04 18``.  Treat that
    as a repairable yyyy-mm-dd typo while continuing to reject broad mixed
    separator triples such as 2010-08/01 or 10/08-83.
    """
    text = str(raw or "").strip()
    return bool(re.fullmatch(rf"{YEAR4_TOKEN_RE_TEXT}\s*-\s*[0-9xX]{{1,2}}\s+[0-9xX]{{1,2}}", text, re.IGNORECASE))


def _date_raw_has_mixed_component_separators(raw: str, allow_year_space_month_day_exception: bool = False) -> bool:
    """Reject date-like triples that mix component separators.

    Examples rejected: 2010-08/01, 2010.08/01, 10/08-83, 44.1/16.
    Numeric-only separated dates may use dash, dot, underscore, or space,
    with optional spaces around punctuation, but all component separators must
    have the same effective kind.  Slash dates are handled only for tags and
    selected setlist contents.
    """
    text = str(raw or "").strip()
    if allow_year_space_month_day_exception and _is_year_space_month_punct_day_exception(text):
        return False
    tokens = re.findall(r"[A-Za-z]+|[0-9xX]+(?:st|nd|rd|th|ST|ND|RD|TH|er|ER|ère|ÈRE|º|°)?|[^A-Za-z0-9xX]+", text)
    separators = []
    for index in range(1, len(tokens) - 1):
        prev_token = tokens[index - 1]
        token = tokens[index]
        next_token = tokens[index + 1]
        if re.search(r"[A-Za-z0-9xX]", prev_token) and re.search(r"[A-Za-z0-9xX]", next_token) and not re.search(r"[A-Za-z0-9xX]", token):
            # Ignore punctuation that only terminates a component, e.g. the comma in June 15, 2006.
            without_commas = re.sub(r",+", "", token)
            if without_commas.strip() or re.search(r"\s", without_commas):
                separators.append(_separator_kind(token))
    if len(separators) < 2:
        return False
    return len(set(separators)) > 1

def _append_date_result(results: List[Dict[str, str]], seen: set, raw: str, normalized: str, start: int, end: int, allow_year_space_month_day_exception: bool = False, **extra: str) -> None:
    if not normalized:
        return
    # Separator-consistency checks apply to all-numeric triples. Textual month
    # forms legitimately use punctuation such as ``Jan. 28, 1990`` and are
    # already constrained by the textual-date regexes themselves.
    textual_month_date = bool(re.search(r"[A-Za-z]", str(raw or "")))
    if _is_audio_rate_depth_reference(raw) or (
        extra.get("date_range_kind") != "same_month_day"
        and
        not textual_month_date
        and _date_raw_has_mixed_component_separators(
            raw, allow_year_space_month_day_exception=allow_year_space_month_day_exception
        )
    ):
        return
    key = (start, end, normalized, extra.get("date_order", ""), extra.get("date_source_kind", ""))
    if key in seen:
        return
    seen.add(key)
    item = {
        "raw": raw,
        "normalized": normalized,
        "start": start,
        "end": end,
    }
    item.update({key: value for key, value in extra.items() if value})
    results.append(item)



def _find_date_matches(text: str, allow_slash: bool = False, allow_year_space_month_day_exception: bool = False, *, artist_matcher: Optional[ArtistMatcher] = None) -> List[Dict[str, str]]:
    source_text = str(text or "")
    if not source_text:
        return []
    text, base_offset = _date_analysis_window(source_text)
    results: List[Dict[str, str]] = []
    seen = set()

    day_range_candidates = _same_month_day_range_candidates(text)
    day_range_spans = [(int(item["start"]), int(item["end"])) for item in day_range_candidates]
    for item in day_range_candidates:
        _append_date_result(
            results,
            seen,
            item["raw"],
            item["normalized"],
            int(item["start"]),
            int(item["end"]),
            date_order="ymd_range" if re.match(r"^(?:19|20)\d{2}-", item["raw"]) else "text_range",
            date_range_kind="same_month_day",
        )

    def overlaps_day_range(match) -> bool:
        return _span_overlaps(match.start(), match.end(), day_range_spans)

    for match in YEAR_FIRST_RE.finditer(text):
        if overlaps_day_range(match):
            continue
        normalized = _normalize_date(match.group("year"), match.group("month"), match.group("day"))
        extra = {"date_order": "ymd"}
        if normalized and _is_year_space_month_punct_day_exception(match.group(0)):
            extra["date_separator_repaired"] = "1"
        _append_date_result(results, seen, match.group(0), normalized, match.start(), match.end(), allow_year_space_month_day_exception=allow_year_space_month_day_exception, **extra)


    for match in DASHED_YEAR_RANGE_RE.finditer(text):
        if overlaps_day_range(match):
            continue
        normalized = _normalize_dashed_year_range(match.group("range"))
        _append_date_result(results, seen, match.group(0), normalized, match.start(), match.end())

    for match in COMPACT_YMD_RE.finditer(text):
        if overlaps_day_range(match):
            continue
        normalized = _normalize_date(match.group("year"), match.group("month"), match.group("day"))
        _append_date_result(results, seen, match.group(0), normalized, match.start(), match.end())

    for match in COMPACT_YEAR_MONTH_OR_RANGE_RE.finditer(text):
        if overlaps_day_range(match):
            continue
        raw = match.group(0)
        normalized_date = _normalize_date(match.group("year"), match.group("tail"), "xx")
        _append_date_result(results, seen, raw, normalized_date, match.start(), match.end())
        normalized_range = _normalize_compact_year_plus_two_range(match.group("year"), match.group("tail"))
        _append_date_result(results, seen, raw, normalized_range, match.start(), match.end())

    for match in END_FIRST_RE.finditer(text):
        if overlaps_day_range(match):
            continue
        year = match.group("year")
        first = match.group("a")
        second = match.group("b")
        mdy = _normalize_date(year, first, second)
        dmy = _normalize_date(year, second, first)
        if mdy:
            _append_date_result(results, seen, match.group(0), mdy, match.start(), match.end(), date_order="mdy")
        elif dmy:
            _append_date_result(
                results,
                seen,
                match.group(0),
                dmy,
                match.start(),
                match.end(),
                date_order="dmy",
                needs_setlist_confirmation="1",
            )

    if allow_slash:
        for match in SLASH_END_FIRST_RE.finditer(text):
            if overlaps_day_range(match):
                continue
            year = match.group("year")
            first = match.group("a")
            second = match.group("b")
            mdy = _normalize_date(year, first, second)
            dmy = _normalize_date(year, second, first)
            if mdy:
                _append_date_result(results, seen, match.group(0), mdy, match.start(), match.end(), date_order="slash_mdy")
            elif dmy:
                _append_date_result(results, seen, match.group(0), dmy, match.start(), match.end(), date_order="slash_dmy")

    def unsafe_short_foreign_month(match) -> bool:
        month = match.group("month_name").lower()
        if month not in AMBIGUOUS_SHORT_FOREIGN_MONTHS:
            return False
        year = match.group("year")
        day = match.group("day")
        return len(year) != 4 or not str(day).isdigit()

    for match in MONTH_DAY_YEAR_RE.finditer(text):
        if unsafe_short_foreign_month(match) or overlaps_day_range(match):
            continue
        # Mars (French) and Juli (German) are also ordinary artist names.
        # A leading artist token before either ambiguous month word prevents
        # a trustworthy month-day-year interpretation.  Day-first and
        # year-first forms remain available for genuine foreign dates.
        if match.group('month_name').casefold() in {'mars', 'juli'} and text[:match.start()].strip(' ,-/'):
            continue
        # A compact month-year value such as November2020 or November 2020 is
        # partial, not November 20, 2020. Let MONTH_YEAR_RE handle it later.
        if re.fullmatch(rf"(?:{MONTH_NAME_CASED_PATTERN})\.?(?:{TEXT_DATE_SEP_OPT})(?:{YEAR4_TOKEN_RE_TEXT})", match.group(0)):
            continue
        normalized = _normalize_date(match.group("year"), _month_name_to_number(match.group("month_name")), _strip_ordinal(match.group("day")))
        _append_date_result(results, seen, match.group(0), normalized, match.start(), match.end())

    for match in DAY_MONTH_YEAR_RE.finditer(text):
        if unsafe_short_foreign_month(match) or overlaps_day_range(match):
            continue
        normalized = _normalize_date(match.group("year"), _month_name_to_number(match.group("month_name")), _strip_ordinal(match.group("day")))
        _append_date_result(results, seen, match.group(0), normalized, match.start(), match.end())

    occupied_spans = [(item["start"], item["end"]) for item in results]

    for match in YEAR_MONTHNAME_DAY_RE.finditer(text):
        if overlaps_day_range(match):
            continue
        # Do not combine the first date's year with the next date's month/day
        # across a spaced dash range separator (Dec 31 1999 - Jan 1 2000).
        if re.match(r'^(?:19|20)\d{2}\s+[-–—]\s+', match.group(0)):
            continue
        normalized = _normalize_date(match.group("year"), _month_name_to_number(match.group("month_name")), _strip_ordinal(match.group("day")))
        _append_date_result(results, seen, match.group(0), normalized, match.start(), match.end())
        if normalized:
            occupied_spans.append((match.start(), match.end()))

    for match in MONTH_YEAR_RE.finditer(text):
        if overlaps_day_range(match):
            continue
        # Without a day, Mars/Juli can be artist-name fragments and are not
        # sufficient evidence of a performance month.
        if match.group('month_name').casefold() in {'mars', 'juli'}:
            continue
        # Month-year forms such as November2020 or November 2020 are less
        # specific than complete dates. Do not add a month-year match when its
        # span overlaps a fuller date already extracted from the same text.
        if any(not (match.end() <= start or match.start() >= end) for start, end in occupied_spans):
            continue
        normalized = _normalize_date(match.group("year"), _month_name_to_number(match.group("month_name")), "xx")
        _append_date_result(results, seen, match.group(0), normalized, match.start(), match.end())

    for match in FOUR_PLUS_FOUR_RE.finditer(text):
        if overlaps_day_range(match):
            continue
        separator = match.group("four_sep")
        monthday = match.group("monthday")
        normalized_range = _normalize_four_plus_four_range_candidate(match.group("year"), monthday, separator)
        _append_date_result(results, seen, match.group(0), normalized_range, match.start(), match.end())
        normalized_date = _normalize_four_plus_four_date_candidate(match.group("year"), monthday, separator)
        _append_date_result(results, seen, match.group(0), normalized_date, match.start(), match.end())

    if base_offset:
        for item in results:
            item["start"] = int(item["start"]) + base_offset
            item["end"] = int(item["end"]) + base_offset
    # Month/year dates are intrinsically ambiguous in band names. Protect the
    # COMPLETE DB-matched alias, not just a short list of words such as Mars.
    # Full numeric and named day/month/year dates are unaffected.
    if artist_matcher is not None:
        # A numeric-leading alias (e.g. 30 Seconds to Mars) is not always
        # found by the word-token matcher, which strips its leading number.
        # Check the exact alias prefix ending at the month word as well.
        filtered = []
        for item in results:
            raw = str(item.get("raw", ""))
            if (re.fullmatch(r"(?:19|20)\d{2}-\d{2}-xx", str(item.get("normalized", "")))
                    and any(char.isalpha() for char in raw)):
                partial = re.search(r"(?<!\d)(?:19|20)\d{2}$", raw.strip())
                if partial:
                    end_month = int(item["end"]) - len(raw) + partial.start()
                    prefix = compact_ws(source_text[:end_month].strip(" -_.,"))
                    if prefix:
                        status, masters = lookup_artist_master_with_status(prefix, artist_matcher)
                        if status in {"matched", "collision"} and masters:
                            continue
            filtered.append(item)
        results = filtered
    if artist_matcher is not None and any(
        re.fullmatch(r"(?:19|20)\d{2}-\d{2}-xx", str(item.get("normalized", "")))
        and any(ch.isalpha() for ch in str(item.get("raw", "")))
        for item in results
    ):
        protected = []
        for _master, phrase in match_line_to_artists(source_text, artist_matcher):
            if not phrase:
                continue
            for alias_match in re.finditer(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", source_text, re.IGNORECASE):
                protected.append(alias_match.span())
        if protected:
            results = [item for item in results if not (
                re.fullmatch(r"(?:19|20)\d{2}-\d{2}-xx", str(item.get("normalized", "")))
                and any(ch.isalpha() for ch in str(item.get("raw", "")))
                and any(int(item["start"]) < end and int(item["end"]) > start for start, end in protected)
            )]
    results.sort(key=lambda item: (item["start"], item["end"], item["normalized"]))
    return results



def _is_abbreviation_candidate(source_text: str, date_start: int, string1: str) -> bool:
    if date_start <= 0:
        return False
    cleaned = compact_ws(string1)
    if not cleaned or len(cleaned) > 4:
        return False
    if not re.fullmatch(r"[A-Za-z]{1,4}", cleaned):
        return False
    if not (cleaned.lower() == cleaned or cleaned.upper() == cleaned):
        return False
    prefix = source_text[:date_start]
    return bool(prefix and prefix[-1].isalpha())



def _string_date_matches(text: str, allow_string2: bool, allow_year_space_month_day_exception: bool = False, *, artist_matcher: Optional[ArtistMatcher] = None) -> List[Dict[str, str]]:
    matches: List[Dict[str, str]] = []
    for date_match in _find_date_matches(text, allow_year_space_month_day_exception=allow_year_space_month_day_exception, artist_matcher=artist_matcher):
        left_raw = text[: date_match["start"]]
        right_raw = text[date_match["end"] :]
        string1 = _clean_piece(left_raw)
        string2 = _clean_piece(right_raw)
        if not string1:
            continue
        if not allow_string2 and not string2:
            continue
        item = {
            "string1": string1,
            "string1_stripped": _strip_string1_articles(string1),
            "date_raw": date_match["raw"],
            "date_norm": date_match["normalized"],
            "string2": string2,
            "abbr_candidate": _is_abbreviation_candidate(text, date_match["start"], string1),
        }
        for key in ("date_order", "needs_setlist_confirmation", "date_separator_repaired"):
            if date_match.get(key):
                item[key] = date_match[key]
        matches.append(item)
    return matches


def _find_compliant_primary_date_matches(text: str) -> List[Dict[str, str]]:
    """Return compliant-first date hits: yyyy-mm-dd or a dash/underscore year range.

    Compliant folder names are expected to put the performance date between
    String1 and String2 (or after String1) as yyyy-mm-dd or as a range.  These
    matches are tried before the broader date parser so nearby collection
    ranges, compact dates, month-name dates, or end-first dates do not win when
    the compliant form is present.
    """
    source_text = str(text or "")
    if not source_text:
        return []
    text, base_offset = _date_analysis_window(source_text)
    results: List[Dict[str, str]] = []
    seen = set()
    day_range_candidates = _same_month_day_range_candidates(text)
    day_range_spans = [(int(item["start"]), int(item["end"])) for item in day_range_candidates]
    for item in day_range_candidates:
        _append_date_result(
            results,
            seen,
            item["raw"],
            item["normalized"],
            int(item["start"]),
            int(item["end"]),
            date_order="ymd_range" if re.match(r"^(?:19|20)\d{2}-", item["raw"]) else "text_range",
            date_source_kind="compliant_primary",
            date_range_kind="same_month_day",
        )
    for match in COMPLIANT_PRIMARY_YMD_RE.finditer(text):
        if _span_overlaps(match.start(), match.end(), day_range_spans):
            continue
        normalized = _normalize_date(match.group("year"), match.group("month"), match.group("day"))
        _append_date_result(results, seen, match.group(0), normalized, match.start(), match.end(), date_order="ymd", date_source_kind="compliant_primary")
    for match in DASHED_YEAR_RANGE_RE.finditer(text):
        if _span_overlaps(match.start(), match.end(), day_range_spans):
            continue
        normalized = _normalize_dashed_year_range(match.group("range"))
        _append_date_result(results, seen, match.group(0), normalized, match.start(), match.end(), date_source_kind="compliant_primary_range")
    if base_offset:
        for item in results:
            item["start"] = int(item["start"]) + base_offset
            item["end"] = int(item["end"]) + base_offset
    results.sort(key=lambda item: (item["start"], item["end"], item["normalized"]))
    return results


def _date_matches_to_string_date_matches(text: str, date_matches_in: Sequence[Dict[str, str]], allow_string2: bool) -> List[Dict[str, str]]:
    matches: List[Dict[str, str]] = []
    for date_match in date_matches_in:
        left_raw = text[: date_match["start"]]
        right_raw = text[date_match["end"] :]
        string1 = _clean_piece(left_raw)
        string2 = _clean_piece(right_raw)
        if not string1:
            continue
        if not allow_string2 and not string2:
            continue
        item = {
            "string1": string1,
            "string1_stripped": _strip_string1_articles(string1),
            "date_raw": date_match["raw"],
            "date_norm": date_match["normalized"],
            "string2": string2,
            "abbr_candidate": _is_abbreviation_candidate(text, int(date_match["start"]), string1),
        }
        for key in ("date_order", "needs_setlist_confirmation", "date_separator_repaired"):
            if date_match.get(key):
                item[key] = date_match[key]
        matches.append(item)
    return matches


def _compliant_string_date_matches(text: str, allow_string2: bool, *, artist_matcher: Optional[ArtistMatcher] = None) -> List[Dict[str, str]]:
    """Return compliant String1 Date [String2] matches, strict form first.

    The primary compliant date forms are yyyy-mm-dd and accepted year ranges.
    If none are present, retain the broader historical parser as a fallback for
    older inventories and malformed legacy folders.
    """
    primary_dates = _find_compliant_primary_date_matches(text)
    ymd_primary = [item for item in primary_dates if item.get("date_source_kind") == "compliant_primary"]
    ymd_matches = _date_matches_to_string_date_matches(text, ymd_primary, allow_string2)
    if ymd_matches:
        return ymd_matches
    range_primary = [item for item in primary_dates if item.get("date_source_kind") == "compliant_primary_range"]
    range_matches = _date_matches_to_string_date_matches(text, range_primary, allow_string2)
    if range_matches:
        return range_matches
    return _string_date_matches(text, allow_string2=allow_string2, allow_year_space_month_day_exception=True, artist_matcher=artist_matcher)



def _choose_lookup_text(match: Dict[str, str]) -> str:
    stripped = compact_ws(match.get("string1_stripped", ""))
    original = compact_ws(match.get("string1", ""))
    if match.get("abbr_candidate"):
        return original or stripped
    return stripped or original


def _match_date_string3(text: str) -> Optional[Dict[str, str]]:
    cleaned = _clean_piece(text)
    if not cleaned:
        return None
    for date_match in _find_date_matches(cleaned):
        if _clean_piece(cleaned[: date_match["start"]]):
            continue
        string3 = _clean_piece(cleaned[date_match["end"] :])
        if not string3:
            continue
        item = {
            "date_raw": date_match["raw"],
            "date_norm": date_match["normalized"],
            "string3": string3,
        }
        for key in ("date_order", "needs_setlist_confirmation", "date_separator_repaired"):
            if date_match.get(key):
                item[key] = date_match[key]
        return item
    return None


def _match_artist_place_date_technical_suffix(
    text: str, matcher: Optional[ArtistMatcher]
) -> Tuple[Optional[Dict[str, object]], List[str]]:
    """Match guarded ``Artist Place Date TechnicalSuffix`` folder text.

    This is a narrow non-compliant fallback for traded-show names such as
    ``RTF Paris 7 March 76 flac16`` and ``Artist Venue Location Date Set 1``.
    The artist prefix must resolve directly and uniquely through the Artist DB;
    TLO does not construct or guess an initialism. Text between the artist and
    date is retained only as a venue/location hint. Text after the date must be
    either entirely recognized media/source technical tokens or one existing
    terminal performance qualifier. The common literal ``sdb`` spelling is
    accepted only as a technical/source tail compatibility token; it does not
    create or alter qualifier metadata.
    """
    if matcher is None:
        return None, []
    cleaned = _clean_piece(text)
    if not cleaned:
        return None, []

    for date_match in _find_date_matches(cleaned):
        start = int(date_match.get("start", 0) or 0)
        end = int(date_match.get("end", 0) or 0)
        left = _clean_piece(cleaned[:start])
        technical_suffix = _clean_piece(cleaned[end:])
        recognized_tail = bool(
            technical_suffix
            and (
                TRAILING_MEDIA_TECHNICAL_SUFFIX_RE.fullmatch(technical_suffix)
                or TRAILING_PERFORMANCE_QUALIFIER_SUFFIX_RE.fullmatch(technical_suffix)
            )
        )
        if not left or not recognized_tail:
            continue

        token_matches = list(re.finditer(r"[A-Za-z][A-Za-z'&.+-]*", left))
        if len(token_matches) < 2:
            continue

        # Longest artist prefix first, but always leave at least one token as
        # the place/venue hint.  Each prefix is an ordinary exact/alias Artist
        # DB lookup; no initialism is synthesized here.
        for token in reversed(token_matches[:-1]):
            raw_artist = _clean_piece(left[: token.end()])
            place_hint = _clean_piece(left[token.end():])
            if not raw_artist or not place_hint:
                continue

            detail, apostrophe_fallback = _lookup_artist_detail_with_apostrophe_fallback(
                raw_artist, matcher
            )
            if detail["status"] == "collision":
                return None, list(detail["masters"])
            if detail["status"] != "matched" or len(detail["masters"]) != 1:
                continue

            item: Dict[str, object] = {
                "artist_raw": raw_artist,
                "artist_master": detail["masters"][0],
                "place_hint": place_hint,
                "technical_suffix": technical_suffix,
                "date_raw": date_match["raw"],
                "date_norm": date_match["normalized"],
                "apostrophe_fallback": apostrophe_fallback,
            }
            for key in ("date_order", "needs_setlist_confirmation", "date_separator_repaired"):
                if date_match.get(key):
                    item[key] = date_match[key]
            return item, []
    return None, []


def _known_venue_exact(config, value: str) -> str:
    """Recognize an exact venue in the SQLite catalog."""
    hint = compact_ws(value)
    if not hint:
        return ""
    candidate = match_full_venue(hint, getattr(config, "tlo_dbs_dir", "") or os.path.dirname(getattr(config, "venue_sqlite_db_file", "")))
    if candidate is not None:
        return safe_venue_display(hint, candidate)
    return ""


def _pre_date_place_hint_kind(config, place_hint: str) -> Tuple[str, Dict[str, str]]:
    """Classify a guarded pre-date place hint without broad place guessing.

    Strong state/country anchored text uses the existing String2 parser.  An
    exact venues.sqlite entry is a venue.  Otherwise only a single plain word may
    survive as a low-confidence display hint; multi-word unknown text is left
    unused so album/title phrases are not turned into locations.
    """
    hint = _clean_piece(place_hint)
    if not hint:
        return "", {}
    venue, city, region, country, extra = _parse_string2(
        hint,
        allow_lowercase_region_codes=_is_consistently_lowercase_path_fragment(hint),
        tlo_dbs_dir=str(getattr(config, 'tlo_dbs_dir', '') or ''),
    )
    if venue or city or region or country:
        return "structured", {
            "venue": venue, "city": city, "region": region, "country": country,
            "extra_parenthetical": extra,
        }
    known_venue = _known_venue_exact(config, hint)
    if known_venue:
        return "venue", {"venue": known_venue}
    if (
        re.fullmatch(r"[A-Za-z][A-Za-z'.-]{1,44}", hint)
        and not _detect_qualifier([hint])
        and not TRAILING_MEDIA_TECHNICAL_SUFFIX_RE.fullmatch(hint)
    ):
        return "raw_single_word", {"location": hint}
    return "", {}




# A modest, deliberately conservative city vocabulary for city-only venue
# suffixes.  The optional TLOHome/TLO_DBs/cities.sqlite can extend this list.
# No state/country is inferred from a city name: Boston alone means Boston.
# "New York" is intentionally omitted because its city/state boundary is
# ambiguous without stronger independent evidence.
_ANCHORED_CITY_SUFFIXES = frozenset({
    "Atlanta", "Austin", "Baltimore", "Berkeley", "Boston", "Boulder",
    "Derby",
    "Brooklyn", "Buffalo", "Cambridge", "Chicago", "Cincinnati",
    "Cleveland", "Dallas", "Denver", "Detroit", "Houston", "Las Vegas",
    "Los Angeles", "Madison", "Miami", "Minneapolis", "Nashville",
    "New Orleans", "New York City", "Oakland", "Philadelphia",
    "Pittsburgh", "Portland", "Sacramento", "San Diego",
    "San Francisco", "Santa Cruz", "Seattle", "St. Louis", "Tampa",
    "Toronto", "Vancouver", "Washington, DC",
})
_ANCHORED_CITY_KEYS = frozenset(normalized_city_key(c) for c in _ANCHORED_CITY_SUFFIXES)


def _city_catalog(config):
    """Shared indexed city/alias catalog, using only the active TLOHome SQLite master."""
    return catalog_for_tlo(
        str(getattr(config, 'tlo_dbs_dir', '') or ''),
        str(getattr(config, 'TLOHome', '') or ''),
    )


def _known_city_name(config, text: str) -> bool:
    """Require one complete, unambiguous name or alias; no substring matches."""
    if normalized_city_key(text) in _ANCHORED_CITY_KEYS:
        return True
    catalog = _city_catalog(config)
    return catalog is not None and catalog.lookup_exact(text) is not None


def _infer_anchored_city_suffix(config, place: str, preposition: str, matcher=None) -> Tuple[str, str, str]:
    """Last-resort right-anchored city detection after authoritative lookups.

    City and aliases share one normalized index.  Keep *the exact source
    spelling* in the final City field.  Require whole words, with additional
    evidence for newly introduced, potentially music-related city names.
    In particular, never infer region/country merely from a catalog row.
    """
    raw = compact_ws(place or '').strip(' ,.;:-')
    prep = str(preposition or '').casefold()
    if not raw or prep not in {'at', 'in'}:
        return '', '', ''

    catalog = _city_catalog(config)
    catalog_hit = catalog.suffix_match(raw) if catalog else None
    builtin_keys = _ANCHORED_CITY_KEYS
    candidates = []
    if catalog_hit:
        suffix, city_row = catalog_hit
        candidates.append((suffix, bool(city_row.country), 'cities.sqlite'))
    for builtin in _ANCHORED_CITY_SUFFIXES:
        match = re.search(r'(?i)(?:^|[\s,])(?P<city>' + re.escape(builtin) + r')$', raw)
        if match:
            candidates.append((match.group('city'), True, 'built-in city reference'))
    # Longest matching city wins, except aliases representing ambiguous names
    # (removed when building the catalog) cannot produce a candidate at all.
    candidates.sort(key=lambda v: (-len(v[0].split()), -len(v[0]), v[2]))
    for recognized, has_country, source in candidates:
        match = re.search(r'(?i)(?:^|[\s,])(?P<city>' + re.escape(recognized) + r')$', raw)
        if not match:
            continue
        venue = compact_ws(raw[:match.start('city')]).strip(' ,.;:-')
        if prep == 'at' and not venue:
            continue
        if venue and not re.search(r'[A-Za-z0-9]', venue):
            continue
        text_city = compact_ws(match.group('city')).strip(' ,.;:-')
        is_builtin = normalized_city_key(text_city) in builtin_keys
        explicitly_separated = raw[:match.start('city')].rstrip().endswith(',')
        # Delimited exact cities are acceptable; a venue + unmatched one-word
        # suffix is not. Keep format-independent rules for the SQLite reference.
        if venue and not explicitly_separated and normalized_city_key(text_city) == 'new york':
            continue
        if venue and not is_builtin and not explicitly_separated:
            if len(normalized_city_key(text_city).split()) < 2 or not has_country:
                continue
        if matcher is not None and not explicitly_separated:
            if lookup_artist_master_with_status(text_city, matcher)[0] != 'no_match':
                continue
        return venue, text_city, source
    return '', '', ''


def _known_venue_with_trailing_city(config, place: str) -> Tuple[str, str]:
    """Split a regionless ``Venue City`` only with an exact known venue.

    A trailing capitalized city alone is not sufficient to guess where a
    multi-word venue ends.  The venues.sqlite match supplies the missing
    boundary; it does not supply an unmentioned state/country.
    """
    text = compact_ws(place).strip(" ,")
    tokens = list(re.finditer(r"[A-Za-z][A-Za-z'.-]*", text))
    if len(tokens) < 2:
        return "", ""
    for token in reversed(tokens[:-1]):
        venue_raw = compact_ws(text[:token.end()]).strip(" ,")
        city = compact_ws(text[token.end():]).strip(" ,")
        if not re.fullmatch(r"[A-Z][A-Za-z'.-]*(?:\s+[A-Z][A-Za-z'.-]*){0,2}", city):
            continue
        venue = _known_venue_exact(config, venue_raw)
        if venue:
            return venue, city
    return "", ""


def _match_anchored_artist_place_before_date(
    text: str, matcher: Optional[ArtistMatcher], config
) -> Optional[Dict[str, str]]:
    """Conservative ``Artist (at|in|Live at|Live in) Place Date`` fallback.

    This deliberately does not guess artists by taking the first one or two
    words.  Try every complete DB prefix, longest first, and require a real
    delimiter followed by independently parseable place evidence.  A unique
    complete date must be *last*, so embedded album dates do not activate it.
    A known venue is required to split a regionless ``Venue City`` tail.
    """
    if matcher is None:
        return None
    folder = compact_ws(text)
    dates = [item for item in _find_date_matches(folder)
             if _is_exact_yyyy_mm_dd_date(item.get("normalized", ""))]
    # Do not choose between conflicting or multiple dates in a free-text name.
    if len(dates) != 1 or _clean_piece(folder[int(dates[0]["end"]):]):
        return None
    before = _clean_piece(folder[:int(dates[0]["start"])])
    tokens = list(re.finditer(r"[A-Za-z][A-Za-z'&.+-]*", before))
    if len(tokens) < 2:
        return None
    for token in reversed(tokens[:-1]):
        raw_artist = _clean_piece(before[:token.end()])
        remainder = before[token.end():]
        boundary = re.match(r"^\s*(?:-\s+)?(?:(?P<live>live)\s+)?(?P<prep>at|in)\b\s+(?P<place>.+)$", remainder, re.I)
        if not boundary:
            continue
        detail, apostrophe_fallback = _lookup_artist_detail_with_apostrophe_fallback(raw_artist, matcher)
        if detail["status"] == "collision":
            # An ambiguous longer artist cannot be replaced by a shorter one.
            return None
        if detail["status"] != "matched" or len(detail["masters"]) != 1:
            continue
        place = _clean_piece(boundary.group("place"))
        # Without a comma, 'New York' may denote the state or be part
        # of the venue name.  Do not turn it into the state anchor NY.
        unqualified_new_york = bool(re.search(r"(?i)\bNew York$", place) and "," not in place)
        if unqualified_new_york:
            venue = city = region = country = extra = ""
        else:
            venue, city, region, country, extra = _parse_string2(
                place, allow_lowercase_region_codes=_is_consistently_lowercase_path_fragment(place),
                tlo_dbs_dir=str(getattr(config, 'tlo_dbs_dir', '') or ''),
            )
        # "in Santa Cruz, CA" names a city, not a venue called Santa.
        if boundary.group("prep").lower() == "in" and "," in place:
            city_raw, _, anchor_raw = place.rpartition(",")
            if city_raw and "," not in city_raw and re.fullmatch(r"[A-Za-z][A-Za-z'. -]{0,70}", city_raw.strip()):
                anchored_region = _state_term_to_code(anchor_raw.strip())
                if anchored_region:
                    venue, city, region, country, extra = (
                        "", compact_ws(city_raw).strip(), anchored_region,
                        _region_code_country(anchored_region), ""
                    )
        if not city or not (region or country) or extra:
            # Regionless city boundaries are deferred until all online and
            # selected-setlist sources have been tried. Exact venue DB matches
            # remain independently usable for the 'at' form.
            if boundary.group("prep").lower() == "at" and not unqualified_new_york:
                venue, city = _known_venue_with_trailing_city(config, place)
                region = country = extra = ""
            else:
                venue = city = region = country = extra = ""
        if not city or (boundary.group("prep").lower() == "at" and not venue):
            # A unique leading artist with an explicit performance preposition
            # is still stronger than a later venue word accidentally matching
            # the Artist DB. Preserve artist/date, leave ambiguous place blank.
            venue = city = region = country = ""
            place_unresolved = "1"
        else:
            place_unresolved = ""
        return {
            "artist_raw": raw_artist, "artist_master": detail["masters"][0],
            "date_raw": dates[0]["raw"], "date_norm": dates[0]["normalized"],
            "venue": venue, "city": city, "region": region, "country": country,
            "apostrophe_fallback": str(bool(apostrophe_fallback)),
            "place_raw": place, "place_unresolved": place_unresolved,
            "preposition": boundary.group("prep").lower(),
        }
    return None


def _apply_anchored_artist_place_before_date(
    config, group: dict, record: ShowMetadata,
    evidence: Dict[str, List[Candidate]], observations: List[str],
    matcher: Optional[ArtistMatcher],
) -> Optional[Dict[str, str]]:
    if getattr(config, "current_slam", ""):
        return None
    for part, part_path in _candidate_path_parts(group.get("main_dir_path", "")):
        match = _match_anchored_artist_place_before_date(part, matcher, config)
        if not match:
            continue
        artist = _artist_output_name(config, match["artist_raw"], match["artist_master"])
        # Respect previously established independent metadata rather than
        # silently replacing a strong setlist or tag value.
        if record.artist and not _metadata_values_equivalent(record.artist, artist):
            continue
        if record.date and not _dates_compatible(record.date, match["date_norm"]):
            continue
        record.artist = artist
        record.date = match["date_norm"]
        record.venue = match["venue"]
        record.city = match["city"]
        record.region = match["region"]
        record.country = match["country"]
        record.location = _join_location(record.city, record.region, record.country)
        evidence.setdefault("artist", []).append(Candidate(artist, f"anchored_artist_place_date:{part_path}", 74))
        evidence.setdefault("date", []).append(Candidate(record.date, f"anchored_artist_place_date:{part_path}", 72))
        if record.venue:
            evidence.setdefault("venue", []).append(Candidate(record.venue, f"anchored_artist_place_date:{part_path}", 64))
        if record.city:
            evidence.setdefault("city", []).append(Candidate(record.city, f"anchored_artist_place_date:{part_path}", 62))
        if record.region:
            evidence.setdefault("region", []).append(Candidate(record.region, f"anchored_artist_place_date:{part_path}", 62))
        if record.country:
            evidence.setdefault("country", []).append(Candidate(record.country, f"anchored_artist_place_date:{part_path}", 62))
        observations.append(
            "guarded Artist (Live) at/in Place Date fallback matched: "
            f"{artist} | {record.venue} | {record.location} | {record.date}"
        )
        if match.get("place_unresolved"):
            observations.append(
                "pre-date place not independently anchored; preserved DB-backed "
                "artist/date without guessing venue or city"
            )
        match["part"] = part
        match["part_path"] = part_path
        return match
    return None

def _match_comma_artist_city_date(
    group: dict, matcher: Optional[ArtistMatcher], config
) -> Optional[Dict[str, str]]:
    """Recognize a uniquely DB-backed ``Artist, City Date`` show folder.

    The comma supplies the artist/city boundary.  A single ordinary city word
    need not be present in venues.sqlite or cities.sqlite; multiword cities must be
    in the city reference.  The date token must be at the end of the folder,
    but its numeric *interpretation* is deferred to normal setlist and online
    corroboration.  No venue, state, or country is guessed.
    """
    if matcher is None:
        return None
    folder = compact_ws(group.get("main_dir_name", ""))
    if folder.count(",") != 1:
        return None
    raw_artist, tail = folder.split(",", 1)
    raw_artist = compact_ws(raw_artist).strip(" -.;")
    if not raw_artist or not tail:
        return None
    detail, _apostrophe_fallback = _lookup_artist_detail_with_apostrophe_fallback(raw_artist, matcher)
    if detail["status"] != "matched" or len(detail["masters"]) != 1:
        return None
    matches = _find_date_matches(tail)
    if not matches:
        return None
    positions = {(int(item["start"]), int(item["end"])) for item in matches}
    if len(positions) != 1:
        return None
    start, end = next(iter(positions))
    if _clean_piece(tail[end:]):
        return None
    raw_date = tail[start:end].strip()
    if not any(_is_complete_normalized_date(item.get("normalized", "")) for item in matches):
        return None
    city = compact_ws(tail[:start]).strip(" ,.;:-")
    if not city or len(city) > 70 or any(char.isdigit() for char in city):
        return None
    # A comma is not by itself positive city evidence.  Recording descriptors
    # ("Soundboard", "Matrix") are common single-word tails; additionally,
    # Proper Grammar may put an article after the comma ("Kinks, The").
    # Require the same reference-backed city evidence as the guarded
    # right-to-left venue/city parser; never infer a city from capitalization.
    if not _known_city_name(config, city):
        return None
    if city.casefold() in {"the", "a", "an", "los", "les", "die", "la", "le"}:
        return None
    # A partial ArtistDB alias (e.g. "Moore" -> "Gary Moore") must not
    # misclassify a matching first name as a city: "Moore, Gary 1990-05-05".
    artist_words = normalized_city_key(detail["masters"][0]).split()
    city_words = normalized_city_key(city).split()
    if any(artist_words[i:i+len(city_words)] == city_words
           for i in range(len(artist_words)-len(city_words)+1)):
        return None
    # A full "Surname, Given" or "Band, The" alias is an artist name,
    # not an Artist, City construction.  Check all aliases of the matched
    # artist rather than relying on fuzzy/short-prefix matching.
    full_prefix = compact_ws(raw_artist + ", " + city).casefold()
    for alias in matcher.master_aliases.get(detail["masters"][0], []):
        if compact_ws(alias).casefold() == full_prefix:
            return None
    return {"artist": _artist_output_name(config, raw_artist, detail["masters"][0]),
            "city": city, "raw_date": raw_date, "raw_artist": raw_artist}


def _add_optional_dmy_candidate(candidates: List[Dict[str, str]], raw_date: str) -> None:
    """Include DD-MM-YY only for a guarded ambiguous terminal numeric date.

    The legacy parser handles YY-MM-DD and MM-DD-YY and also identifies a
    possible year range.  We don't globally reinterpret old folder names;
    the explicit Artist, City boundary admits the extra DD-MM-YY possibility.
    """
    match = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2})", raw_date)
    if not match or not candidates:
        return
    day, month, year = match.groups()
    normalized = _normalize_date(_normalize_year_token(year), month, day)
    if not normalized or any(item.get("normalized") == normalized for item in candidates):
        return
    seed = candidates[0]
    candidates.append({"raw": raw_date, "normalized": normalized,
                       "part": seed.get("part", ""), "part_path": seed.get("part_path", ""),
                       "source": "comma_artist_city_date_dmy", "date_order": "dmy"})


def _resolve_ambiguous_dates_from_online(
    config, record: ShowMetadata, group: dict, matches: Sequence[Dict[str, str]],
    evidence: Dict[str, List[Candidate]], observations: List[str],
) -> str:
    """Resolve one ambiguous numeric token only with a unique corroboration.

    Selected setlist validation runs BEFORE this.  Compare ALL plausible full
    dates against each enabled source, never stopping at the first positive
    result.  Contradictory results and city mismatches fail closed.  Limit
    probes to at most three dates to respect online request budgets.
    """
    if not record.artist or record.date or not (getattr(config, "etree_lookup", False) or getattr(config, "setlistfm_lookup", False)):
        return ""
    path_matches = [item for item in matches if str(item.get("source", "")).startswith(("path", "comma_artist_city_date"))]
    if not path_matches:
        return ""
    raw_tokens = {str(item.get("raw", "")).strip() for item in path_matches}
    # This is not a general solver for contradictory independent path dates.
    # Every proposed date must arise from the SAME ambiguous date token.
    if len(raw_tokens) != 1:
        return ""
    # Identical spellings in separate path components are independent clues;
    # only one physical date token can be disambiguated by this fallback.
    if len({str(item.get("part_path", "")) for item in path_matches}) != 1:
        return ""
    token = next(iter(raw_tokens))
    if not re.fullmatch(r"\d{1,2}[-/.]\d{1,2}[-/.]\d{2}", token):
        return ""
    candidates = sorted({item.get("normalized", "") for item in path_matches
                         if _is_exact_yyyy_mm_dd_date(item.get("normalized", ""))})
    if not 2 <= len(candidates) <= 3:
        return ""
    # A selected setlist containing conflicting explicit complete dates is
    # not license to override local evidence with a remotely guessed date.
    setlist_values = {item.get("normalized", "") for item in _collect_setlist_date_matches(group)
                      if _is_exact_yyyy_mm_dd_date(item.get("normalized", ""))}
    if len(setlist_values) > 1:
        observations.append("ambiguous date online validation declined: selected setlist has conflicting complete dates")
        return ""
    supported = set()
    attempted = []
    for candidate_date in candidates:
        for source in ("etreedb", "setlist.fm"):
            if not getattr(config, "etree_lookup" if source == "etreedb" else "setlistfm_lookup", False):
                continue
            attempted.append((source, candidate_date))
            try:
                if source == "etreedb":
                    results = _relationship_online_lookup(config, "etree", lookup_venue_and_location, record.artist, candidate_date, debug=bool(getattr(config, "debug", False)))
                else:
                    kwargs = {
                        "debug": bool(getattr(config, "debug", False)),
                        "min_interval_seconds": float(getattr(config, "setlistfm_min_interval_seconds", 0.600) or 0.600),
                        "max_calls": int(getattr(config, "setlistfm_max_calls", 1400) or 0),
                        "max_calls_per_day": int(getattr(config, "setlistfm_max_calls_per_day", 0) or 0),
                        "run_id": str(getattr(config, "setlistfm_run_id", "") or ""),
                        "tlo_home": str(getattr(config, "TLOHome", "") or ""),
                        "lock_timeout_seconds": float(getattr(config, "setlistfm_lock_timeout_seconds", 20.0) or 20.0),
                    }
                    if getattr(config, "thorough_setlist_matching", False):
                        kwargs["thorough"] = True
                    results = _relationship_online_lookup(config, "setlistfm", lookup_setlistfm_venue_and_location, record.artist, candidate_date, **kwargs)
            except Exception as exc:
                # An unavailable source cannot establish that other candidate
                # dates are absent, so the decision must remain unresolved.
                observations.append(f"ambiguous date {source} validation failed for {candidate_date}: {exc}")
                return ""
            for result in (results or []):
                result_artist = compact_ws(getattr(result, "artist", "") or "")
                if normalized_compare_value(result_artist) != normalized_compare_value(record.artist):
                    continue
                result_date = str(getattr(result, "normalized_date", "") if source == "etreedb"
                                  else getattr(result, "event_date", "") or "").strip()
                expected = candidate_date if source == "etreedb" else datetime.strptime(candidate_date, "%Y-%m-%d").strftime("%d-%m-%Y")
                if result_date != expected:
                    continue
                result_city = compact_ws(getattr(result, "city", "") or "")
                result_venue = compact_ws(getattr(result, "venue", "") or "")
                if not result_city or not result_venue:
                    continue
                if record.city and normalized_compare_value(result_city) != normalized_compare_value(record.city):
                    continue
                supported.add(candidate_date)
    if not attempted:
        return ""
    if len(supported) != 1:
        observations.append(
            "ambiguous date online validation remained unresolved: "
            f"dates={','.join(candidates)} corroborated={','.join(sorted(supported)) or 'none'}"
        )
        return ""
    chosen = next(iter(supported))
    evidence.setdefault("date", []).append(Candidate(chosen, "ambiguous_date_online_corroboration", 83))
    observations.append(
        f"ambiguous date resolved by unique online artist/date/place corroboration: "
        f"{token} -> {chosen} after checking {len(attempted)} source/date combinations"
    )
    return chosen


def _match_date_artist_venue_location(
    text: str, matcher: Optional[ArtistMatcher], config=None
) -> Tuple[Optional[Dict[str, object]], List[str]]:
    """Match a conservative ``Date Artist Venue Location`` path component.

    The artist must be a unique Artist DB match anchored immediately after a
    leading date. Removing that artist must leave a String2 value that parses
    into Venue, City, and Region/Country. Requiring a remaining venue keeps a
    date-first location such as ``1990-07-10 Palace Melbourne Australia`` from
    turning venue ``Palace`` into the artist.
    """
    if matcher is None:
        return None, []
    cleaned = _clean_piece(text)
    if not cleaned:
        return None, []

    leading_date = next(
        (
            item
            for item in _find_date_matches(cleaned)
            if not _clean_piece(cleaned[: int(item.get("start", 0) or 0)])
        ),
        None,
    )
    if not leading_date:
        return None, []

    tail = _clean_piece(cleaned[int(leading_date.get("end", 0) or 0):])
    token_matches = list(re.finditer(r"[A-Za-z][A-Za-z'&.+-]*", tail))
    if len(token_matches) < 2:
        return None, []

    # Try the longest possible artist prefix first. A shorter prefix is
    # considered only when the longer text is not a DB artist or does not
    # leave a complete venue/location remainder.
    for token in reversed(token_matches[:-1]):
        raw_artist = _clean_piece(tail[: token.end()])
        string2 = _clean_piece(tail[token.end():])
        if not raw_artist or not string2:
            continue

        venue, city, region, country, extra_parenthetical = _parse_string2(
            string2,
            allow_lowercase_region_codes=_is_consistently_lowercase_path_fragment(string2),
            tlo_dbs_dir=str(getattr(config, 'tlo_dbs_dir', '') or ''),
        )
        if not (venue and city and (region or country)):
            continue

        detail, apostrophe_fallback = _lookup_artist_detail_with_apostrophe_fallback(
            raw_artist, matcher
        )
        if detail["status"] == "collision":
            return None, list(detail["masters"])
        if detail["status"] != "matched" or len(detail["masters"]) != 1:
            continue

        return {
            "artist_raw": raw_artist,
            "artist_master": detail["masters"][0],
            "date_raw": leading_date["raw"],
            "date_norm": leading_date["normalized"],
            "string2": string2,
            "venue": venue,
            "city": city,
            "region": region,
            "country": country,
            "extra_parenthetical": extra_parenthetical,
            "apostrophe_fallback": apostrophe_fallback,
        }, []
    return None, []


_STRING_DASH_STRING_RE = re.compile(r"^(?P<string1>.+?)\s+[-–—]\s+(?P<string2>.+)$")
_COMMERCIAL_RELEASE_YEAR_RE = re.compile(r"^(?:\((?P<paren_year>(?:19|20)\d{2})\)|(?P<bare_year>(?:19|20)\d{2}))$")


def _artist_aware_unspaced_dash_row(text: str, matcher: Optional[ArtistMatcher]) -> Optional[Dict[str, str]]:
    """Recognize an Artist/Album dash even when spaces around the first dash are missing.

    The relaxed form is deliberately DB-gated.  TLO does *not* treat every hyphen
    as an Artist/Album separator.  Instead, it scans dash boundaries from left to
    right and accepts the first boundary whose complete left side resolves
    uniquely in the Artist DB.  Everything after that one boundary is preserved
    as String2, including later dashes that belong to the album/collection title.

    Examples accepted when ``Van Morrison`` is a unique Artist DB match::

        Van Morrison - Album
        Van Morrison- Album
        Van Morrison -Album
        Van Morrison-Album

    A double dash is not considered by this fallback, and an unspaced boundary
    whose left side does not resolve uniquely remains ordinary folder text.
    """
    cleaned = _clean_piece(text)
    if not cleaned or matcher is None or not re.search(r"[-–—]", cleaned):
        return None

    for match in re.finditer(r"[-–—]", cleaned):
        index = match.start()
        if (index > 0 and cleaned[index - 1] == "-") or (index + 1 < len(cleaned) and cleaned[index + 1] == "-"):
            continue
        string1 = _clean_piece(cleaned[:index])
        string2 = _clean_piece(cleaned[index + 1 :])
        if not string1 or not string2:
            continue
        detail = _lookup_artist_detail(string1, matcher)
        if detail.get("status") != "matched" or len(detail.get("masters", [])) != 1:
            continue
        return {
            "string1": string1,
            "string1_stripped": _strip_string1_articles(string1),
            "string2": string2,
            "artist_aware_unspaced_dash": "yes",
            "artist_master": detail["masters"][0],
        }
    return None


def _match_string_dash_string(text: str) -> Optional[Dict[str, str]]:
    cleaned = _clean_piece(text)
    if not cleaned:
        return None
    match = _STRING_DASH_STRING_RE.match(cleaned)
    if not match:
        return None
    string1 = _clean_piece(match.group("string1"))
    string2 = _clean_piece(match.group("string2"))
    if not string1 or not string2:
        return None
    return {
        "string1": string1,
        "string1_stripped": _strip_string1_articles(string1),
        "string2": string2,
    }


def _match_compliant_string_dash_string_date(text: str, matcher: Optional[ArtistMatcher] = None) -> Optional[Dict[str, str]]:
    """Return a narrow compliant ``String1 - String2 Date`` boundary match.

    The generic compliant dash form intentionally treats all of String2 as raw
    text.  Before accepting that fallback, inspect String2 for one *complete*
    performance date at its beginning or end.  Bare years, year ranges, partial
    dates, and dates embedded in the middle of an album/title remain ordinary
    String2 text so existing ``Artist - Album`` behavior is preserved.
    """
    row = _match_string_dash_string(text)
    if not row:
        row = _artist_aware_unspaced_dash_row(text, matcher)
    if not row:
        return None

    raw_string2 = compact_ws(row.get("string2", ""))
    string2_core, parentheticals = _strip_trailing_parenthetical_items_with_cache(raw_string2)
    if not string2_core:
        return None

    for date_match in _find_date_matches(string2_core):
        normalized = compact_ws(date_match.get("normalized", ""))
        if not re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", normalized):
            continue

        before = _clean_piece(string2_core[: int(date_match["start"])])
        after = _clean_piece(string2_core[int(date_match["end"]) :])
        if bool(before) == bool(after):
            # Exactly one side must contain the remaining String2 text.  This
            # rejects date-only String2 values and dates embedded in the middle.
            continue

        out = dict(row)
        out["date_raw"] = date_match.get("raw", "")
        out["date_norm"] = normalized
        out["string2"] = before or after
        out["date_position"] = "trailing" if before else "leading"
        out["parentheticals"] = parentheticals
        for key in ("date_order", "needs_setlist_confirmation", "date_separator_repaired"):
            if date_match.get(key):
                out[key] = date_match[key]
        return out
    return None


def _commercial_release_from_dash_row(row: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """Recognize ``(YYYY) - Artist - Album`` and ``YYYY - Artist - Album``.

    This is intentionally narrower than normal date parsing.  A commercial
    release year is accepted only when the first String1 component is exactly a
    four-digit 19xx/20xx year, optionally enclosed in parentheses.  Complete or
    partial performance dates, ranges, and year-like text embedded in another
    component are never classified as commercial-release years.
    """
    if not row:
        return None
    year_text = compact_ws(row.get("string1", ""))
    year_match = _COMMERCIAL_RELEASE_YEAR_RE.fullmatch(year_text)
    if not year_match:
        return None
    tail = _match_string_dash_string(row.get("string2", ""))
    if not tail:
        return None
    return {
        "year": year_match.group("paren_year") or year_match.group("bare_year") or "",
        "artist": tail.get("string1", ""),
        "album": tail.get("string2", ""),
    }


def _same_artist_component(left: str, right: str) -> bool:
    return bool(left and right and normalized_compare_value(left) == normalized_compare_value(right))


def _strip_redundant_artist_prefix_from_album(album_name: str, artist: str) -> Tuple[str, bool]:
    """Remove only an exact leading ``Artist - `` component from an album tail."""
    row = _match_string_dash_string(album_name)
    if not row or not _same_artist_component(row.get("string1", ""), artist):
        return compact_ws(album_name), False
    return compact_ws(row.get("string2", "")), True


def _date_match_consumes_entire_text(text: str) -> Optional[Dict[str, str]]:
    """Return a normalized date match when the whole value is date-like.

    This is used to distinguish true album-style ``String1 - String2``
    folders from folders such as ``Artist - 2010-08-01``.  The date match
    must consume the complete cleaned String2 value apart from punctuation and
    whitespace so ordinary album titles that merely contain a date are not
    reclassified.
    """
    cleaned = _clean_piece(text)
    if not cleaned:
        return None
    for match in _find_date_matches(cleaned):
        before = _clean_piece(cleaned[: match["start"]])
        after = _clean_piece(cleaned[match["end"] :])
        if before or after:
            continue
        return match
    return None


def _string_dash_string_tail_date(row: Optional[Dict[str, str]]) -> str:
    if not row:
        return ""
    match = _date_match_consumes_entire_text(row.get("string2", ""))
    return match.get("normalized", "") if match else ""

def _resolve_artist_from_date_string3(group: dict, matcher: Optional[ArtistMatcher], evidence: Dict[str, List[Candidate]], conflicts: List[str], config=None) -> Tuple[str, str, str]:
    for part, part_path in _candidate_path_parts(group["main_dir_path"]):
        row = _match_date_string3(part)
        if not row:
            continue
        term = _strip_string1_articles(row["string3"]) or row["string3"]
        detail = _lookup_artist_detail(term, matcher)
        if detail["status"] == "collision":
            conflicts.append(_collision_note(f"artist query collision for Date String3: {term}", detail["masters"]))
            return "", "", ""
        if detail["status"] == "matched" and detail["masters"]:
            master = detail["masters"][0]
            artist_name = _artist_output_name(config, row["string3"], master)
            evidence.setdefault("artist", []).append(Candidate(artist_name, f"date_string3:{part_path}", 58))
            evidence.setdefault("date", []).append(Candidate(row["date_norm"], f"date_string3:{part_path}", 58))
            return artist_name, row["date_norm"], row["date_raw"]
    return "", "", ""


def _find_string_dash_string_match(
    group: dict, matcher: Optional[ArtistMatcher] = None
) -> Optional[Dict[str, str]]:
    for part, part_path in _dash_album_candidate_parts(group):
        row = _match_string_dash_string(part)
        if not row:
            row = _artist_aware_unspaced_dash_row(part, matcher)
        if not row:
            continue
        row["part"] = part
        row["part_path"] = part_path
        return row
    return None


def _resolve_from_string_dash_string(
    group: dict,
    matcher: Optional[ArtistMatcher],
    evidence: Dict[str, List[Candidate]],
    conflicts: List[str],
    compliant: bool = False,
    assume_unmatched_artist: bool = False,
    config=None,
) -> Tuple[str, Optional[Dict[str, str]]]:
    for part, part_path in _dash_album_candidate_parts(group):
        row = _match_string_dash_string(part)
        if not row:
            row = _artist_aware_unspaced_dash_row(part, matcher)
        if not row:
            continue
        term = row["string1"] if len(re.sub(r"[^A-Za-z]", "", row["string1"])) <= 4 and row["string1"].isupper() else (row["string1_stripped"] or row["string1"])
        detail = _lookup_artist_detail(term, matcher)
        if detail["status"] == "collision":
            conflicts.append(_collision_note(f"artist query collision for String1 - String2: {term}", detail["masters"]))
            return "", None
        if detail["status"] == "matched" and detail["masters"]:
            master = detail["masters"][0]
            artist_name = _artist_output_name(config, row["string1"], master)
            evidence.setdefault("artist", []).append(Candidate(artist_name, f"string_dash_string:{part_path}", 56 if not compliant else 66))
            row["part"] = part
            row["part_path"] = part_path
            return artist_name, row
        if compliant or assume_unmatched_artist:
            artist_name = row["string1_stripped"] or row["string1"]
            source_prefix = "compliant:string_dash_string" if compliant else "string_dash_string_unmatched"
            confidence = 64 if compliant else 55
            evidence.setdefault("artist", []).append(Candidate(artist_name, f"{source_prefix}:{part_path}", confidence))
            row["part"] = part
            row["part_path"] = part_path
            return artist_name, row
    return "", None





def _resolve_noncompliant_from_string_dash_string(
    group: dict,
    matcher: Optional[ArtistMatcher],
    evidence: Dict[str, List[Candidate]],
    conflicts: List[str],
    observations: List[str],
    config=None,
) -> Tuple[str, Optional[Dict[str, str]]]:
    """Resolve the non-compliant String1 - String2 fallback.

    String1 is checked against the Artist DB first. If String1 does not
    resolve, scan the remaining path subdirectories for a valid DB-backed
    artist before using raw String1 as the artist. String2 remains the album
    name either way.
    """
    for part, part_path in _dash_album_candidate_parts(group):
        row = _match_string_dash_string(part)
        if not row:
            row = _artist_aware_unspaced_dash_row(part, matcher)
        if not row:
            continue
        row["part"] = part
        row["part_path"] = part_path

        commercial_release = _commercial_release_from_dash_row(row)
        if commercial_release:
            commercial_artist = commercial_release["artist"]
            detail = _lookup_artist_detail(commercial_artist, matcher)
            if detail["status"] == "collision":
                conflicts.append(_collision_note(
                    f"artist query collision for commercial release: {commercial_artist}",
                    detail["masters"],
                ))
                return "", None
            if detail["status"] == "matched" and detail["masters"]:
                master = detail["masters"][0]
                artist_name = _artist_output_name(config, commercial_artist, master)
                evidence.setdefault("artist", []).append(Candidate(artist_name, f"commercial_release:{part_path}", 60))
                row["commercial_release_year"] = commercial_release["year"]
                row["commercial_release_artist"] = commercial_artist
                row["commercial_release_album"] = commercial_release["album"]
                return artist_name, row

            path_artist = _resolve_artist_from_subdirs(
                group,
                matcher,
                evidence,
                conflicts,
                pattern_artist="",
                exclude_part_paths={part_path},
                source_label="commercial_release_path_artist",
                config=config,
            )
            if path_artist:
                observations.append(
                    f"commercial-release year prefix found; using artist found elsewhere in path: {path_artist}"
                )
                row["commercial_release_year"] = commercial_release["year"]
                row["commercial_release_artist"] = commercial_artist
                row["commercial_release_album"] = commercial_release["album"]
                return path_artist, row

            artist_name = compact_ws(commercial_artist)
            if artist_name:
                evidence.setdefault("artist", []).append(Candidate(artist_name, f"commercial_release_unmatched:{part_path}", 55))
                observations.append(
                    f"commercial-release year prefix found; artist not found in DB or elsewhere in path; using release artist: {artist_name}"
                )
                row["commercial_release_year"] = commercial_release["year"]
                row["commercial_release_artist"] = commercial_artist
                row["commercial_release_album"] = commercial_release["album"]
                return artist_name, row

        term = row["string1"] if len(re.sub(r"[^A-Za-z]", "", row["string1"])) <= 4 and row["string1"].isupper() else (row["string1_stripped"] or row["string1"])
        detail = _lookup_artist_detail(term, matcher)
        if detail["status"] == "collision":
            conflicts.append(_collision_note(f"artist query collision for String1 - String2: {term}", detail["masters"]))
            return "", None
        if detail["status"] == "matched" and detail["masters"]:
            master = detail["masters"][0]
            artist_name = _artist_output_name(config, row["string1"], master)
            evidence.setdefault("artist", []).append(Candidate(artist_name, f"string_dash_string:{part_path}", 56))
            if row.get("artist_aware_unspaced_dash"):
                observations.append(
                    "artist-aware Artist/Album dash accepted without requiring spaces: "
                    f"{row['string1']}-{row['string2']}"
                )
            return artist_name, row

        path_artist = _resolve_artist_from_subdirs(
            group,
            matcher,
            evidence,
            conflicts,
            pattern_artist="",
            exclude_part_paths={part_path},
            source_label="string_dash_string_path_artist",
            config=config,
        )
        if path_artist:
            observations.append(f"String1 - String2 artist not found in DB; using artist found elsewhere in path: {path_artist}")
            return path_artist, row

        artist_name = row["string1_stripped"] or row["string1"]
        evidence.setdefault("artist", []).append(Candidate(artist_name, f"string_dash_string_unmatched:{part_path}", 55))
        observations.append(f"String1 - String2 artist not found in DB or elsewhere in path; using String1 as artist: {artist_name}")
        return artist_name, row
    return "", None


def _lookup_artist_detail(term: str, matcher: Optional[ArtistMatcher]) -> Dict[str, object]:
    status, masters = lookup_artist_master_with_status(term, matcher)
    aliases: Dict[str, List[str]] = {}
    if matcher is not None:
        for master in masters:
            aliases[master] = list(matcher.master_aliases.get(master, [master]))
    return {
        "term": term,
        "status": status,
        "masters": list(masters),
        "aliases": aliases,
    }


def _split_terminal_performance_qualifier_from_artist(text: str) -> Tuple[str, str]:
    """Return an artist candidate and a separately recognized show qualifier.

    Only an explicit terminal dash-delimited or parenthesized qualifier is
    removed.  A bare word such as ``Early`` remains part of an artist name.
    """
    raw = compact_ws(text)
    if not raw:
        return "", ""
    for pattern in (
        TERMINAL_DASH_PERFORMANCE_QUALIFIER_RE,
        TERMINAL_PAREN_PERFORMANCE_QUALIFIER_RE,
    ):
        match = pattern.fullmatch(raw)
        if not match:
            continue
        artist = compact_ws(match.group("artist")).strip(" -")
        qualifier = _detect_qualifier([match.group("qualifier")])
        if artist and qualifier:
            return artist, qualifier
    return raw, ""


def _apostrophe_fold_artist(text: str) -> str:
    """Normalize apostrophe glyphs away for one conservative artist retry."""
    return compact_ws(text).casefold().replace("'", "").replace("\u2018", "").replace("\u2019", "")


def _lookup_artist_detail_with_apostrophe_fallback(
    term: str, matcher: Optional[ArtistMatcher]
) -> Tuple[Dict[str, object], bool]:
    """Retry an exact artist lookup without apostrophes, accepting uniqueness only.

    This is deliberately narrower than fuzzy matching.  It handles spelling
    variants such as ``McCoury's`` versus ``McCourys`` while preserving an
    ambiguous result as a collision rather than guessing.
    """
    detail = _lookup_artist_detail(term, matcher)
    if matcher is None:
        return detail, False
    if detail["status"] != "no_match":
        # Preserve the historical apostrophe-fallback collision guard. A
        # compressed-key hit can precede the older apostrophe-only lookup;
        # the latter must still inspect *all* aliases, even of masters that
        # were only supplied to an in-memory matcher during a regression.
        query_variants = artist_search_variants(term)
        exact_names = {
            compact_ws(alias).casefold()
            for master in detail["masters"]
            for alias in matcher.master_aliases.get(master, [master])
        }
        if not ("'" in term and not any(v.casefold() in exact_names for v in query_variants)):
            return detail, False

    query_norms = {
        _apostrophe_fold_artist(variant)
        for variant in artist_search_variants(term)
        if _apostrophe_fold_artist(variant)
    }
    if not query_norms:
        return detail, False

    matched: Dict[str, List[str]] = {}
    for master, aliases in matcher.master_aliases.items():
        for alias in aliases or [master]:
            alias_norms = {
                _apostrophe_fold_artist(variant)
                for variant in artist_search_variants(alias)
                if _apostrophe_fold_artist(variant)
            }
            if query_norms & alias_norms:
                matched.setdefault(master, list(aliases or [master]))
                break

    masters = sorted(matched, key=lambda item: item.casefold())
    if not masters:
        return detail, False
    return {
        "term": term,
        "status": "matched" if len(masters) == 1 else "collision",
        "masters": masters,
        "aliases": matched,
    }, True


def _as_is_artist_name(config) -> bool:
    if bool(getattr(config, "as_is_artist_name", False)):
        return True
    value = str(getattr(config, "compliant_artist_mode", "master") or "master").strip().lower().replace("_", "-")
    return value in {"as-is", "asis", "as is", "raw"}


def _compliant_artist_mode(config) -> str:
    return "as-is" if _as_is_artist_name(config) else "master"


def _proper_grammar_artist_name_enabled(config) -> bool:
    return bool(getattr(config, "proper_grammar", False)) and not _as_is_artist_name(config)


def _apply_proper_grammar_artist_output(
    config, record: ShowMetadata, matcher: Optional[ArtistMatcher], observations: List[str]
) -> None:
    """Apply the output-only Artist DB naming preference before Show construction."""
    if not _proper_grammar_artist_name_enabled(config):
        return
    current = compact_ws(getattr(record, "artist", ""))
    if not current or matcher is None:
        return
    preferred = compact_ws(proper_grammar_artist_name(current, matcher))
    if not preferred or preferred == current:
        return
    record.artist = preferred
    observations.append(f"Proper Grammar artist output selected from Artist DB: {current} -> {preferred}")


def _artist_output_name(config, raw_name: str, master_name: str) -> str:
    raw = compact_ws(raw_name)
    master = compact_ws(master_name)
    return raw if _as_is_artist_name(config) and raw else (master or raw)


def _mark_terminal_suffix_fallback_artist_not_in_database(
    record: ShowMetadata, matcher: Optional[ArtistMatcher], observations: List[str]
) -> None:
    """Mark a restored Build 418 suffix-fallback performance artist for review.

    The base Artist DB record is used only as positive identification evidence.
    When the performance name is the DB master plus a restored Band/Group/All-Star
    suffix that is not itself the DB master, preserve that performance name and
    expose it to postprocess for ``artistsNotInDatabase.txt``.
    """
    artist = compact_ws(record.artist)
    if not artist or matcher is None:
        return
    info = terminal_suffix_fallback_info_for_artist(artist, matcher)
    if not info:
        return
    db_master = compact_ws(info.get("db_master", ""))
    performance_artist = compact_ws(info.get("performance_artist", ""))
    if not performance_artist or performance_artist.casefold() == db_master.casefold():
        return
    # Use the actual performance artist chosen for this record (important for
    # As-Is Artist Name mode), while still requiring the suffix fallback map.
    record.artist_not_in_database = artist
    observations.append(
        "terminal artist suffix fallback identified base Artist DB master "
        f"{db_master}; using restored performance artist not present as a full DB match: {artist}"
    )


def _set_compliant_artist_from_string1(
    config,
    candidate_artist: str,
    lookup_term: str,
    artist_matcher: Optional[ArtistMatcher],
    evidence: Dict[str, List[Candidate]],
    observations: List[str],
    source_label: str,
    confidence: int,
    context_label: str,
) -> str:
    candidate = compact_ws(candidate_artist)
    if not candidate:
        return ""
    if _compliant_artist_mode(config) == "as-is":
        observations.append(f"compliant artist mode As-Is: using String1 without artist DB lookup: {candidate}")
        evidence.setdefault("artist", []).append(Candidate(candidate, f"{source_label}_as_is:{candidate}", confidence))
        return candidate

    term = compact_ws(lookup_term) or _strip_string1_articles(candidate) or candidate
    detail = _lookup_artist_detail(term, artist_matcher)
    if detail["status"] == "matched" and detail["masters"]:
        master = detail["masters"][0]
        evidence.setdefault("artist", []).append(Candidate(master, f"{source_label}:{term}", confidence))
        return master
    if detail["status"] == "collision":
        observations.append(_collision_note(f"compliant artist query collision for {context_label}; using raw String1: {term}", detail["masters"]))
        evidence.setdefault("artist", []).append(Candidate(candidate, f"{source_label}_collision_raw:{candidate}", max(1, confidence - 5)))
        return candidate

    observations.append(f"compliant artist not found in DB; using candidate artist: {candidate}")
    evidence.setdefault("artist", []).append(Candidate(candidate, f"{source_label}_unmatched:{candidate}", max(1, confidence - 5)))
    return candidate


def _resolve_compliant_dash_from_group_as_is(
    group: dict,
    evidence: Dict[str, List[Candidate]],
    observations: List[str],
) -> Tuple[str, Optional[Dict[str, str]]]:
    for part, part_path in _dash_album_candidate_parts(group):
        row = _match_string_dash_string(part)
        if not row:
            continue
        row["part"] = part
        row["part_path"] = part_path
        artist_name = compact_ws(row.get("string1", ""))
        if artist_name:
            observations.append(f"compliant artist mode As-Is: using String1 without artist DB lookup: {artist_name}")
            evidence.setdefault("artist", []).append(Candidate(artist_name, f"compliant:string_dash_string_as_is:{part_path}", 64))
            return artist_name, row
    return "", None



def _unique_preserve(values: Sequence[str]) -> List[str]:
    seen = set()
    ordered: List[str] = []
    for value in values:
        cleaned = compact_ws(value)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return ordered



def _collision_note(prefix: str, masters: Sequence[str]) -> str:
    ordered = _unique_preserve(list(masters))
    if ordered:
        return f"{prefix}: {' | '.join(ordered)}"
    return prefix


def _state_term_to_code(term: str) -> str:
    value = compact_ws(term).strip(" .,")
    if not value:
        return ""
    upper = value.upper()
    if upper in REGION_CODES:
        return upper
    return (US_STATE_ALIASES.get(value.casefold()) or CANADIAN_REGION_ALIASES.get(value.casefold()) or "").upper()


def _region_code_country(code: str) -> str:
    normalized = compact_ws(code).upper()
    if normalized in CANADIAN_REGION_CODES and normalized not in AMBIGUOUS_CANADIAN_REGION_CODES:
        return "Canada"
    return ""


def _state_search_terms(include_codes: bool = True) -> List[str]:
    terms: List[str] = []
    if include_codes:
        terms.extend(REGION_CODES)
    for alias, code in {**US_STATE_ALIASES, **CANADIAN_REGION_ALIASES}.items():
        # For path String2 parsing, include full state names and legacy/long
        # abbreviations, but do not duplicate the two-letter codes here.  Codes
        # are handled explicitly so LA remains Louisiana and is not mixed with
        # any city shorthand logic.
        if len(alias) > 2 or " " in alias:
            terms.append(alias)
    return sorted(set(terms), key=lambda item: (-len(item), item.casefold()))


def _state_terms_regex(include_codes: bool = True) -> str:
    return "|".join(r"\s+".join(re.escape(part) for part in term.split()) for term in _state_search_terms(include_codes))


def _is_consistently_lowercase_path_fragment(value: str) -> bool:
    """Return True when every cased letter in a path fragment is lowercase."""
    letters = [char for char in str(value or "") if char.isalpha()]
    return bool(letters) and all(not char.isupper() for char in letters)


_LOWERCASE_AMBIGUOUS_REGION_CODES = frozenset(set(LOWERCASE_COMMON_STATE_CODES) | {"ON"})


def _lowercase_ambiguous_region_has_structure(value: str, raw_region: str, venue: str, city: str) -> bool:
    """Require extra location structure before relaxing a word-like region code.

    Lowercase ``in``/``on``/``or`` and similar tokens are accepted only in an
    otherwise-lowercase path fragment and only when either punctuation marks the
    region boundary (``toronto, on``) or the parse contains both venue and city.
    Noise-like one-word cities/venues are rejected so phrases such as ``live in``
    do not become Indiana.
    """
    if not city:
        return False
    city_key = compact_ws(city).casefold()
    if city_key in LOWERCASE_STATE_NOISE_WORDS:
        return False
    escaped = re.escape(raw_region)
    if re.search(rf",\s*{escaped}(?:\b|$)", value, re.IGNORECASE):
        return True
    if not venue:
        return False
    venue_tokens = [token.casefold() for token in re.findall(r"[A-Za-z]+", venue)]
    if venue_tokens and all(token in LOWERCASE_STATE_NOISE_WORDS for token in venue_tokens):
        return False
    return True


def _state_anchor_at_end(value: str, *, allow_lowercase_region_codes: bool = False) -> Tuple[str, str]:
    terms = _state_terms_regex(include_codes=True)
    if not terms:
        return "", ""
    pattern = re.compile(rf"(?:^|[\s,])({terms})$", re.IGNORECASE)
    match = pattern.search(value)
    if not match:
        return "", ""
    raw_region = compact_ws(match.group(1))
    code = _state_term_to_code(raw_region)
    if not code:
        return "", ""
    # Build 492 keeps ordinary-word/noisy U.S. codes and Canadian postal codes
    # uppercase-only by default. Build 493 adds a narrow path-only exception:
    # exact lowercase is permitted when the location fragment itself is
    # consistently lowercase. Mixed-case abbreviations remain rejected.
    if len(raw_region) == 2 and raw_region != code:
        protected = code in CANADIAN_REGION_CODES or code in LOWERCASE_COMMON_STATE_CODES
        if protected and not (
            allow_lowercase_region_codes
            and raw_region.islower()
            and _is_consistently_lowercase_path_fragment(value)
        ):
            return "", ""
    return code, value[: match.start(1)].rstrip(" ,")


def _ends_with_full_state_name(value: str) -> bool:
    terms = _state_terms_regex(include_codes=False)
    if not terms:
        return False
    return bool(re.search(rf"(?:^|[\s,])(?:{terms})$", compact_ws(value).strip(" ,"), re.IGNORECASE))


def _extract_anchor_at_end(text: str, *, allow_lowercase_region_codes: bool = False) -> Tuple[str, str]:
    value = compact_ws(text).rstrip(" ,")
    upper = value.upper()
    if upper.endswith(" NYC") or upper == "NYC":
        return "NYC", value[:-3].rstrip(" ,") if len(value) > 3 else ""
    if upper.endswith(" NOLA") or upper == "NOLA":
        return "NOLA", value[:-4].rstrip(" ,") if len(value) > 4 else ""

    for country in COUNTRY_SEARCH_TERMS:
        pattern = re.compile(rf"(?:^|[\s,])({re.escape(country)})$", re.IGNORECASE)
        match = pattern.search(value)
        if match:
            return COUNTRY_ALIASES.get(match.group(1).casefold(), country), value[: match.start(1)].rstrip(" ,")

    state_anchor, state_left = _state_anchor_at_end(value, allow_lowercase_region_codes=allow_lowercase_region_codes)
    if state_anchor:
        return state_anchor, state_left

    return "", ""



def _adjust_city_prefix(venue_tokens: List[str], city_tokens: List[str]) -> Tuple[List[str], List[str]]:
    changed = True
    while changed and venue_tokens:
        changed = False
        for prefix in MULTIPART_CITY_PREFIXES:
            prefix_tokens = prefix.split()
            if len(venue_tokens) >= len(prefix_tokens):
                suffix = venue_tokens[-len(prefix_tokens):]
                if [token.casefold() for token in suffix] == [token.casefold() for token in prefix_tokens]:
                    city_tokens = suffix + city_tokens
                    venue_tokens = venue_tokens[:-len(prefix_tokens)]
                    changed = True
                    break
    return venue_tokens, city_tokens




def _is_invalid_single_word_city(value: str) -> bool:
    city = compact_ws(value or "").strip(" ,")
    return bool(city and " " not in city and city.casefold() in LOCATION_CONNECTIVE_WORDS)


def _split_left_for_city_and_venue(left_text: str, *, allow_city_only: bool = False,
                                   geography: str = "", tlo_dbs_dir: str = "") -> Tuple[str, str]:
    left = compact_ws(left_text).strip(" ,")
    if not left:
        return "", ""
    tokens = [token.strip(",") for token in left.split() if token.strip(",")]
    if not tokens:
        return "", ""
    # SQLite may establish a *multiword* city boundary (including a reviewed
    # typo) that the historical last-word splitter cannot know.  No match is
    # not a failure: keep all historical positional and region fallbacks.
    proposed = split_city_suffix(left, geography, tlo_dbs_dir)
    if proposed is not None:
        return proposed

    if allow_city_only:
        # Full state-name path fragments frequently appear as city/state/source
        # with no venue, e.g. "Boca Raton Florida - Schoeps".  When the text to
        # the left of the state is short and not venue-marked, keep it as a
        # location-only city rather than splitting it into a fake venue and a
        # one-word city.  Longer fragments continue through the normal
        # venue-last-word-city heuristic below.
        lower_tokens = [token.casefold() for token in tokens]
        if len(tokens) <= 2 and lower_tokens[0] not in {"the"}:
            return "", compact_ws(" ".join(tokens)).strip(" ,")

    city_tokens = [tokens[-1]]
    venue_tokens = tokens[:-1]
    venue_tokens, city_tokens = _adjust_city_prefix(venue_tokens, city_tokens)
    # Use the original words for punctuation *inside* the venue. The parsed
    # metadata for a TLO-generated folder must not silently drop a comma on
    # a second inventory (e.g. "Barton Hall, Cornell University Ithaca").
    # Only punctuation at the venue/city boundary is stripped.
    # Align punctuation-only tokens with the parsed tokens so a spaced comma
    # cannot shift the boundary ("Hall , Cornell University Ithaca").
    raw_tokens = [word for word in left.split() if word.strip(",")]
    venue = compact_ws(" ".join(raw_tokens[:len(venue_tokens)])).strip(" ,")
    city = compact_ws(" ".join(raw_tokens[len(venue_tokens):])).strip(" ,")
    # Do not convert connective/preposition tails into a one-word city.  This
    # protects title-like text such as ``Two Gentlemen In, NY`` from becoming
    # venue=Two Gentlemen / city=In on a later re-inventory.
    if _is_invalid_single_word_city(city):
        return "", ""
    return venue, city



def _parse_country_qualified_region(value: str, anchor: str, left: str) -> Tuple[str, str, str, str, str]:
    """Parse String2 values with city + region/state + trailing country.

    Examples:
      - Marina Del Rey, California USA -> city=Marina Del Rey, region=CA
      - Austin Texas U.S.A. -> city=Austin, region=TX
      - Toronto, ON Canada -> city=Toronto, region=ON, country=Canada

    Known region names/codes come from the local state/region alias tables used
    by this parser.  Country-only values continue through the normal fallback.
    """
    if not anchor or not left:
        return "", "", "", "", ""
    state_anchor, state_left = _state_anchor_at_end(left)
    if state_anchor:
        state_text = left[len(state_left):].strip(" ,") if state_left else left
        is_full_state_name = len(compact_ws(state_text)) > 2
        if is_full_state_name and state_left:
            # A comma immediately before a full state name is strong evidence
            # that the entire left side is a city, not venue + one-word city.
            if re.search(rf"{re.escape(state_left)}\s*,\s*{re.escape(state_text)}$", left, re.I):
                venue, city = "", compact_ws(state_left).strip(" ,")
            else:
                venue, city = _split_left_for_city_and_venue(state_left, allow_city_only=True)
        else:
            venue, city = _split_left_for_city_and_venue(state_left, allow_city_only=False)
        if city:
            return venue, city, state_anchor, "" if anchor == "USA" else anchor, ""
    # Non-US country values with an explicitly comma-separated region/province
    # can be represented even when the region is not in the built-in US table.
    # Keep this conservative: require exactly a city and a short/few-word
    # region-like segment after a comma.
    if anchor != "USA" and "," in left:
        parts = [compact_ws(part) for part in left.split(",") if compact_ws(part)]
        if len(parts) == 2 and parts[1].casefold() in COMMON_NON_US_REGION_TERMS:
            return "", parts[0], parts[1], anchor, ""
    return "", "", "", "", ""


def _clean_numbered_path_location_noise(venue: str, city: str) -> Tuple[str, str]:
    """Remove day/track-style numeric debris before a real city token.

    Festival/archive folder names sometimes encode multiple day numbers as
    ``... DATE 04 05.Reidsville NC``.  The generic venue/city splitter would
    otherwise interpret ``04`` as a venue and ``05.Reidsville`` as a city.
    When that exact numeric-numbered pattern occurs, discard the numeric venue
    token and strip the numeric prefix from the city while retaining the real
    city name.
    """
    venue_clean = compact_ws(venue or "").strip(" ,")
    city_clean = compact_ws(city or "").strip(" ,")
    match = re.fullmatch(r"(?P<number>\d{1,3})[._-]+(?P<city>[A-Za-z].*)", city_clean)
    if match and re.fullmatch(r"\d{1,3}", venue_clean):
        return "", compact_ws(match.group("city")).strip(" ,")
    return venue_clean, city_clean


def _parse_string2(string2: str, *, allow_lowercase_region_codes: bool = False, tlo_dbs_dir: str = "") -> Tuple[str, str, str, str, str]:
    value = compact_ws(string2).strip(" ,")
    if not value:
        return "", "", "", "", ""
    anchor, left = _extract_anchor_at_end(
        value, allow_lowercase_region_codes=allow_lowercase_region_codes
    )
    if anchor:
        if is_recording_position(left):
            return "", "", "", "", ""
        if anchor == "NYC":
            return compact_ws(left), "New York", "NY", "", ""
        if anchor == "NOLA":
            return compact_ws(left), "New Orleans", "LA", "", ""
        if anchor in COUNTRY_ALIASES.values() and anchor not in REGION_CODES:
            venue, city, region, country, extra = _parse_country_qualified_region(value, anchor, left)
            if city and (region or country):
                return venue, city, region, country, extra
        allow_city_only = bool(anchor in REGION_CODES and _ends_with_full_state_name(value))
        venue, city = _split_left_for_city_and_venue(left, allow_city_only=allow_city_only,
                                                      geography=anchor, tlo_dbs_dir=tlo_dbs_dir)
        city = corrected_city(city, anchor, "", tlo_dbs_dir)
        venue, city = _clean_numbered_path_location_noise(venue, city)
        raw_region = compact_ws(value[len(left):]).strip(" ,") if left else compact_ws(value).strip(" ,")
        if (
            allow_lowercase_region_codes
            and len(raw_region) == 2
            and raw_region.islower()
            and anchor in _LOWERCASE_AMBIGUOUS_REGION_CODES
            and not _lowercase_ambiguous_region_has_structure(value, raw_region, venue, city)
        ):
            return "", "", "", "", ""
        if left and not venue and not city:
            # A non-empty left side that failed the city/venue split (for
            # example ``Two Gentlemen In, NY`` where ``In`` would be the city)
            # is not valid location evidence.
            return "", "", "", "", ""
        if anchor in COUNTRY_ALIASES.values() and anchor not in REGION_CODES:
            return venue, city, "", "" if anchor == "USA" else anchor, ""
        return venue, city, anchor, _region_code_country(anchor), ""

    state_terms = _state_terms_regex(include_codes=True)
    if state_terms:
        state_pattern = re.compile(rf"(?:^|[\s,])({state_terms})(?:[\s,-]+)(?P<tail>.+)$", re.IGNORECASE)
        match = state_pattern.search(value)
        if match:
            matched_state = compact_ws(match.group(1))
            # A two-letter state code followed by trailing source/descriptor
            # text is accepted only when the source text uses an uppercase
            # code.  This prevents ordinary words such as "In" from being
            # misread as Indiana merely because more text follows.  Full state
            # names remain case-insensitive.
            if len(matched_state) == 2 and matched_state != matched_state.upper():
                if not (
                    allow_lowercase_region_codes
                    and matched_state.islower()
                    and _is_consistently_lowercase_path_fragment(value)
                ):
                    return "", "", "", "", ""
            region = _state_term_to_code(matched_state)
            if region:
                left_text = value[: match.start(1)].rstrip(" ,-")
                if is_recording_position(left_text):
                    return "", "", "", "", ""
                tail = compact_ws(match.group('tail')).strip(" -,")
                is_full_state_name = len(matched_state) > 2
                venue, city = _split_left_for_city_and_venue(left_text, allow_city_only=is_full_state_name,
                                                              geography=region, tlo_dbs_dir=tlo_dbs_dir)
                city = corrected_city(city, region, "", tlo_dbs_dir)
                venue, city = _clean_numbered_path_location_noise(venue, city)
                if (
                    allow_lowercase_region_codes
                    and len(matched_state) == 2
                    and matched_state.islower()
                    and region in _LOWERCASE_AMBIGUOUS_REGION_CODES
                    and not _lowercase_ambiguous_region_has_structure(value, matched_state, venue, city)
                ):
                    return "", "", "", "", ""
                if left_text and not venue and not city:
                    return "", "", "", "", ""
                return venue, city, region, _region_code_country(region), tail

    return "", "", "", "", ""



def _join_location(city: str, region: str, country: str) -> str:
    pieces = []
    if city:
        pieces.append(city)
    if region:
        pieces.append(region)
    elif country:
        pieces.append(country)
    return ", ".join(pieces)



def _detect_qualifier(values: Sequence[str]) -> str:
    for value in values:
        for pattern, label in QUALIFIER_PATTERNS:
            if pattern.search(value or ""):
                return label
    return ""



def _detect_24_bit(values: Sequence[str]) -> bool:
    for value in values:
        for pattern in BIT24_PATTERNS:
            if pattern.search(value or ""):
                return True
    return False



def _is_exact_yyyy_mm_dd_date(value: str) -> bool:
    return bool(re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", value or ""))



def _set_compliant_string2_raw(record: ShowMetadata, string2: str, parentheticals: str, evidence: Dict[str, List[Candidate]], source: str) -> None:
    """Compliant mode: String2 is used as found; do not parse venue/location unless eTreeDB succeeds."""
    value = compact_ws(string2).strip()
    record.venue = value
    record.city = ""
    record.region = ""
    record.country = ""
    record.location = ""
    record.parentheticals = _merge_parenthetical_items(record.parentheticals, parentheticals)
    record.album_name = value
    if value:
        evidence.setdefault("venue", []).append(Candidate(value, source, 70))


def _build_compliant_string2_show_name(record: ShowMetadata) -> str:
    if not record.artist or not record.date:
        return ""
    return _append_parentheticals_to_show_name(
        compact_ws(" ".join(part for part in [record.artist, record.date, record.venue, record.descriptor] if part)),
        record.parentheticals,
    )


def _build_compliant_dash_show_name(record: ShowMetadata) -> str:
    if not record.artist or not record.venue:
        return ""
    return _append_parentheticals_to_show_name(compact_ws(f"{record.artist} - {record.venue}"), record.parentheticals)


def _build_dash_album_show_name(record: ShowMetadata) -> str:
    album_name = compact_ws(record.album_name or record.venue)
    if not record.artist or not album_name:
        return ""
    return _append_parentheticals_to_show_name(compact_ws(f"{record.artist} - {album_name}"), record.parentheticals)


def _analyze_dash_string2_before_album(string2: str) -> Dict[str, str]:
    """Return conservative performance metadata found inside dash String2.

    A complete date and/or a state/country-anchored venue/location is stronger
    evidence than the generic commercial-release fallback. A supported partial
    date is also performance evidence when it occurs at the beginning or end of
    String2; the edge requirement prevents a partial date embedded in an album
    title from reclassifying the release. Bare/ambiguous text still falls
    through unchanged to Artist - Album handling.
    """
    raw = compact_ws(string2 or "").strip(" ,")
    if not raw:
        return {}
    date_value = ""
    remainder = raw
    matches = _find_date_matches(raw, allow_slash=True)
    complete = [m for m in matches if _is_exact_yyyy_mm_dd_date(m.get("normalized", ""))]
    partial_at_edge = []
    for match in matches:
        normalized = match.get("normalized", "")
        parts = normalized.split("-")
        if len(parts) != 3 or "x" not in normalized.casefold():
            continue
        before = _clean_piece(raw[: match.get("start", 0)])
        after = _clean_piece(raw[match.get("end", 0) :])
        if not before or not after:
            partial_at_edge.append(match)
    chosen = complete[0] if complete else (partial_at_edge[0] if partial_at_edge else None)
    if chosen:
        date_value = chosen.get("normalized", "")
        remainder = compact_ws((raw[:chosen.get("start", 0)] + " " + raw[chosen.get("end", 0):]).strip(" ,-"))
    venue = city = region = country = extra = ""
    if remainder:
        venue, city, region, country, extra = _parse_string2(remainder)
    strong_location = bool(city and (region or country) and not extra)
    if not date_value and not strong_location:
        return {}
    if not strong_location:
        venue = city = region = country = extra = ""
    return {
        "date": date_value, "venue": _clean_piece(venue), "city": compact_ws(city),
        "region": compact_ws(region), "country": compact_ws(country),
        "extra": compact_ws(extra), "raw": raw, "remainder": remainder,
    }

def _apply_dash_string2_performance(record: ShowMetadata, parsed: Dict[str, str], evidence: Dict[str, List[Candidate]], source: str) -> None:
    if not parsed:
        return
    if parsed.get("date"):
        record.date = parsed["date"]
        evidence.setdefault("date", []).append(Candidate(record.date, source + ":date", 72))
    if parsed.get("venue"):
        record.venue = parsed["venue"]
        evidence.setdefault("venue", []).append(Candidate(record.venue, source + ":venue", 70))
    if parsed.get("city"):
        record.city = parsed["city"]
    if parsed.get("region"):
        record.region = parsed["region"]
    if parsed.get("country"):
        record.country = parsed["country"]
    record.location = _join_location(record.city, record.region, record.country)
    if record.location:
        evidence.setdefault("location", []).append(Candidate(record.location, source + ":location", 70))
    record.album_name = ""


def _apply_string_dash_album_to_record(record: ShowMetadata, dash_match: Optional[Dict[str, str]], evidence: Dict[str, List[Candidate]], source: str) -> None:
    if not dash_match:
        return

    raw_album_tail = dash_match.get("string2", "")
    commercial_release = _commercial_release_from_dash_row(dash_match)
    if commercial_release:
        # The leading year is release classification only. It must never become
        # a performance date or appear in an Artist - Album commercial-release
        # show name. The middle Artist component identifies the commercial form;
        # when tags already supplied the resolved artist, their normal precedence
        # is preserved while only the final Album component is used as ALBUM_NAME.
        raw_album_tail = commercial_release.get("album", "")
        dash_match["commercial_release_year"] = commercial_release.get("year", "")
        dash_match["commercial_release_artist"] = commercial_release.get("artist", "")
        dash_match["commercial_release_album"] = commercial_release.get("album", "")

    stripped_string2, parentheticals = _strip_trailing_parenthetical_items_with_cache(raw_album_tail)
    album_name = compact_ws(stripped_string2)
    if not album_name:
        return

    album_name, redundant_artist_removed = _strip_redundant_artist_prefix_from_album(album_name, record.artist)
    if redundant_artist_removed:
        dash_match["redundant_artist_prefix_removed"] = "1"
    if not album_name:
        return

    record.album_name = album_name
    # String1 - String2 in non-compliant mode treats String2 as an album name,
    # not parsed venue/location metadata. Keep venue/location blank so generated
    # placeholder setlists do not mislabel an album as a venue.
    record.venue = ""
    record.city = ""
    record.region = ""
    record.country = ""
    record.location = ""
    if parentheticals:
        record.parentheticals = _merge_parenthetical_items(record.parentheticals, parentheticals)
    evidence.setdefault("album", []).append(Candidate(album_name, source, 70))


def _build_compliant_string_date_show_name(record: ShowMetadata) -> str:
    if not record.artist or not record.date:
        return ""
    return _append_parentheticals_to_show_name(
        compact_ws(" ".join(part for part in [record.artist, record.date, record.descriptor] if part)),
        record.parentheticals,
    )


def _etree_lookup_is_usable(record: ShowMetadata) -> bool:
    return bool(record.venue and record.city and (record.region or record.country or record.location))


def _evidence_has_explicit_setlist_value(evidence: Dict[str, List[Candidate]], field: str) -> bool:
    """Return True when a field came from explicit labels inside the selected setlist.

    Explicit setlist labels such as Venue:, City:, Country:, and Location: are
    local source metadata and must not be silently overwritten by online lookup
    results. Online lookups may still fill missing fields and may be logged as
    a disagreement when they return different data.
    """
    for candidate in evidence.get(field, []):
        source = (candidate.source or "").upper()
        if source.startswith("SETLIST_METADATA:") and "EXPLICIT" in source:
            return True
    return False


def _normalize_etree_location_parts(result) -> Tuple[str, str, str, str]:
    """Normalize eTreeDB city/state into TLO city/region/country/location fields.

    eTreeDB exposes a generic state/location field. For non-US performances that
    field often contains a country name, so normalize known countries into
    record.country rather than record.region.
    """
    city = compact_ws(getattr(result, "city", "") or "")
    region = ""
    country = ""
    raw_state = compact_ws(getattr(result, "state", "") or "")
    if raw_state:
        state_code = ""
        if len(raw_state) == 2 and raw_state.upper() in REGION_CODES:
            state_code = raw_state.upper()
        else:
            state_code = (US_STATE_ALIASES.get(raw_state.casefold().strip()) or CANADIAN_REGION_ALIASES.get(raw_state.casefold().strip()) or "").upper()
        if state_code:
            region = state_code
            country = _region_code_country(state_code)
        else:
            country_value = COUNTRY_ALIASES.get(raw_state.casefold().strip())
            if country_value and country_value != "USA":
                country = country_value
            elif country_value == "USA":
                country = ""
            else:
                region = raw_state
    return city, region, country, _join_location(city, region, country)


def _normalized_contains(haystack_norm: str, needle: str) -> bool:
    needle_norm = normalized_compare_value(needle or "")
    if not haystack_norm or not needle_norm:
        return False
    return f" {needle_norm} " in f" {haystack_norm} "


def _record_setlist_text_for_etree_fit(record: ShowMetadata) -> str:
    paths = _unique_preserve([getattr(record, "setlist_file", "")] + list(getattr(record, "setlist_files", []) or []))
    parts: List[str] = []
    for path_name in paths:
        if not path_name or not os.path.isfile(path_name):
            continue
        text = _read_text_for_date_fallback(path_name)
        if text:
            parts.append(text)
    return "\n".join(parts)


def _etree_result_setlist_fit_score(result, setlist_text_norm: str) -> int:
    if not setlist_text_norm:
        return 0
    score = 0
    venue = compact_ws(getattr(result, "venue", "") or "")
    city, region, country, location = _normalize_etree_location_parts(result)
    title = compact_ws(getattr(result, "title", "") or "")

    if venue and _normalized_contains(setlist_text_norm, venue):
        score += 60
    if location and _normalized_contains(setlist_text_norm, location):
        score += 50
    if city and _normalized_contains(setlist_text_norm, city):
        score += 30
    if region and _normalized_contains(setlist_text_norm, region):
        score += 15
    if country and _normalized_contains(setlist_text_norm, country):
        score += 15
    if title and _normalized_contains(setlist_text_norm, title):
        score += 10
    return score


def _choose_etree_result_for_record(results: Sequence[object], record: ShowMetadata, observations: List[str]):
    if not results:
        return None
    if len(results) == 1:
        return results[0]
    setlist_text = _record_setlist_text_for_etree_fit(record)
    setlist_norm = normalized_compare_value(setlist_text)
    if not setlist_norm:
        observations.append(f"etree lookup returned {len(results)} same-date matches; no setlist text available for best-fit selection; using first result")
        return results[0]

    scored = [(_etree_result_setlist_fit_score(result, setlist_norm), index, result) for index, result in enumerate(results)]
    scored.sort(key=lambda item: (-item[0], item[1]))
    best_score, _best_index, best_result = scored[0]
    tied_best = [item for item in scored if item[0] == best_score]
    if best_score > 0 and len(tied_best) == 1:
        observations.append(
            f"etree lookup returned {len(results)} same-date matches; selected best setlist-text fit performance id {getattr(best_result, 'performance_id', '')}"
        )
        return best_result

    observations.append(f"etree lookup returned {len(results)} same-date matches; no unique setlist-text best fit; using first result")
    return results[0]


def _metadata_values_equivalent(left: str, right: str) -> bool:
    """Return True when two metadata values are equal or one is a token subset of the other.

    This deliberately treats values such as "Fillmore" and "Fillmore West" as
    equivalent for disagreement reporting.  The check is token-boundary aware so
    short values like "CA" do not match inside unrelated words such as
    "Canada".
    """
    left_norm = normalized_compare_value(left or "")
    right_norm = normalized_compare_value(right or "")
    if not left_norm or not right_norm:
        return False
    if left_norm == right_norm:
        return True
    padded_left = f" {left_norm} "
    padded_right = f" {right_norm} "
    return padded_left in padded_right or padded_right in padded_left


def _observe_metadata_disagreement(observations: List[str], source: str, field: str, existing_value: str, candidate_value: str) -> None:
    existing_value = compact_ws(existing_value or "")
    candidate_value = compact_ws(candidate_value or "")
    if existing_value and candidate_value and not _metadata_values_equivalent(existing_value, candidate_value):
        observations.append(f"{source} did not override existing {field}: {candidate_value}")


def _observe_online_disagreement(observations: List[str], source: str, field: str, local_value: str, online_value: str) -> None:
    _observe_metadata_disagreement(observations, f"{source} lookup", field, local_value, online_value)


def _matching_evidence_for_value(evidence: Dict[str, List[Candidate]], field: str, value: str) -> List[Candidate]:
    """Return evidence rows that support the currently selected field value.

    Venue/location precedence decisions must be based on the evidence that
    actually produced the current value, not merely on source order.
    """
    value = compact_ws(value or "")
    if not value:
        return []
    matches: List[Candidate] = []
    value_norm = normalized_compare_value(value)
    for candidate in evidence.get(field, []):
        if normalized_compare_value(candidate.value or "") == value_norm:
            matches.append(candidate)
    return matches


def _setlist_may_override_weak_path_value(
    evidence: Dict[str, List[Candidate]],
    field: str,
    current_value: str,
    setlist_confidence: int,
) -> bool:
    """Allow a selected setlist to correct only weaker path-part metadata.

    Build 375 keeps normal source precedence for strong metadata.  The narrow
    exception is when the existing value is supported only by ``path_part:``
    evidence and the selected setlist has strictly higher confidence.  This
    lets a 92-confidence setlist correction replace path fragments such as
    ``VENUE=04`` / ``CITY=05.Reidsville`` without allowing setlists to replace
    eTreeDB or other strong evidence.
    """
    supporters = _matching_evidence_for_value(evidence, field, current_value)
    if not supporters:
        return False
    if any(not (candidate.source or "").startswith("path_part:") for candidate in supporters):
        return False
    return max(int(candidate.confidence or 0) for candidate in supporters) < int(setlist_confidence or 0)


def _clear_resolved_weak_path_artist_conflicts(
    conflicts: Optional[List[str]],
    confirmed_artist: str,
    observations: Optional[List[str]] = None,
    confirmation_source: str = "DB",
) -> None:
    """Clear generic path-artist conflicts resolved by a corroborated setlist header.

    Only conflicts created by generic subdirectory/path scanning are eligible.
    Artist DB collisions and conflicts involving explicit/stronger sources are
    preserved.
    """
    if not conflicts or not confirmed_artist:
        return
    weak_prefixes = (
        "artist conflict across subdirectory matches:",
        "artist conflict across path_artist_before_abbreviation matches:",
        "artist conflict between pattern artist and subdirectory artist:",
        "artist conflict between pattern artist and path_artist_before_abbreviation artist:",
        "artist conflict across path pattern matches:",
    )
    kept: List[str] = []
    removed: List[str] = []
    for conflict in conflicts:
        text = str(conflict or "")
        if text.startswith(weak_prefixes):
            removed.append(text)
        else:
            kept.append(conflict)
    if removed:
        conflicts[:] = kept
        if observations is not None:
            observations.append(
                f"{confirmation_source}-confirmed structured setlist artist resolved weaker path artist conflict: {confirmed_artist}"
            )


def _raw_artist_fallback_only(record, evidence=None) -> bool:
    supporters = _matching_evidence_for_value(
        evidence if evidence is not None else getattr(record, "evidence", {}), "artist", record.artist)
    return bool(supporters) and all(
        "_unmatched:" in str(candidate.source) or
        str(candidate.source).startswith("path_pattern_abbreviation_last_resort")
        for candidate in supporters
    )


def _setlist_may_override_weak_path_artist(
    evidence: Dict[str, List[Candidate]],
    current_value: str,
    setlist_confidence: int,
) -> bool:
    """Allow a corroborated structured setlist artist to correct weak path scans.

    This is intentionally narrower than the venue/location path override.  Only
    artist values produced by generic path-pattern/subdirectory scanning are
    replaceable.  Explicit folder-pattern artist rules, audio tags, /slam,
    commercial-release rules, setlist filenames, and other non-path sources
    remain authoritative over an unlabeled setlist header.
    """
    supporters = _matching_evidence_for_value(evidence, "artist", current_value)
    if not supporters:
        return False

    def weak_path_source(source: str) -> bool:
        source = str(source or "")
        return (
            source.startswith("subdirectory:")
            or source.startswith("path_artist_before_abbreviation:")
            or source.startswith("path pattern:")
            or source.startswith("path_pattern_consensus")
            or source.startswith("path_pattern_abbreviation_last_resort:")
            or source.startswith("path_pattern_abbreviation_last_resort_consensus")
        )

    if any(not weak_path_source(candidate.source) for candidate in supporters):
        return False
    return max(int(candidate.confidence or 0) for candidate in supporters) < int(setlist_confidence or 0)


def _apply_setlist_scalar_field(
    record: ShowMetadata,
    evidence: Dict[str, List[Candidate]],
    observations: List[str],
    *,
    field: str,
    candidate_value: str,
    source: str,
    confidence: int,
) -> bool:
    """Fill a venue/location scalar or replace weak path-only evidence."""
    candidate_value = compact_ws(candidate_value or "")
    if not candidate_value:
        return False
    existing_value = compact_ws(getattr(record, field, "") or "")
    if not existing_value:
        setattr(record, field, candidate_value)
        evidence.setdefault(field, []).append(Candidate(candidate_value, source, confidence))
        return True
    if normalized_compare_value(existing_value) == normalized_compare_value(candidate_value):
        # Preserve the value but record the stronger corroborating source.
        current_best = max((c.confidence for c in _matching_evidence_for_value(evidence, field, existing_value)), default=0)
        if confidence > current_best:
            evidence.setdefault(field, []).append(Candidate(existing_value, source, confidence))
        return False
    if _setlist_may_override_weak_path_value(evidence, field, existing_value, confidence):
        setattr(record, field, candidate_value)
        evidence.setdefault(field, []).append(Candidate(candidate_value, source, confidence))
        observations.append(f"setlist metadata overrode weaker path {field}: {existing_value} -> {candidate_value}")
        return True
    _observe_metadata_disagreement(observations, "setlist metadata", field, existing_value, candidate_value)
    return False


def _has_complete_local_venue_location(record: ShowMetadata) -> bool:
    return bool(record.venue and record.city and (record.region or record.country or record.location))


def _case_style(text: str) -> str:
    letters = [ch for ch in compact_ws(text) if ch.isalpha()]
    if not letters:
        return "none"
    has_lower = any(ch.islower() for ch in letters)
    has_upper = any(ch.isupper() for ch in letters)
    if has_lower and has_upper:
        return "mixed"
    if has_lower:
        return "lower"
    if has_upper:
        return "upper"
    return "none"


def _apply_case_only_online_corroboration(
    record: ShowMetadata,
    evidence: Dict[str, List[Candidate]],
    observations: List[str],
    *,
    field: str,
    candidate_value: str,
    source_label: str,
    confidence: int,
) -> bool:
    """Adopt online case only when it clearly improves a case-poor value."""
    existing = compact_ws(getattr(record, field, "") or "")
    candidate = compact_ws(candidate_value or "")
    if not existing or not candidate or existing == candidate:
        return False
    if existing.casefold() != candidate.casefold():
        return False
    # Preserve already useful mixed capitalization.  This prevents an online
    # all-caps spelling from degrading values such as "Madison Square Garden".
    # Lower/all-upper path text may be improved when the corroborating spelling
    # supplies useful mixed case (for example pori -> Pori).
    if _case_style(existing) not in {"lower", "upper"} or _case_style(candidate) != "mixed":
        return False
    setattr(record, field, candidate)
    evidence.setdefault(field, []).append(
        Candidate(candidate, f"{source_label}_case_corroboration", confidence)
    )
    observations.append(
        f"{source_label} corrected capitalization for {field}: {existing} -> {candidate}"
    )
    return True


def _apply_online_fields_fill_blanks(
    record: ShowMetadata,
    evidence: Dict[str, List[Candidate]],
    observations: List[str],
    source_label: str,
    confidence: int,
    online_venue: str,
    online_city: str,
    online_region: str,
    online_country: str,
    online_location: str,
) -> bool:
    """Apply a lookup source to blanks plus case-only corroboration.

    Lookup sources may complete missing venue/location parts, but they must not
    substantively replace a nonblank field identified by an earlier source.
    When the text is identical except for capitalization, the online spelling
    may improve display case without changing metadata identity.  In
    non-compliant mode the order is path, eTreeDB, selected setlist metadata,
    then setlist.fm.  Differences are logged unless the values are equivalent
    or one is a token-boundary subset of the other.
    """
    applied = False
    location_before_components = _join_location(record.city, record.region, record.country)
    location_followed_components = bool(
        record.location
        and location_before_components
        and compact_ws(record.location).casefold() == compact_ws(location_before_components).casefold()
    )
    location_components_changed = False

    if not record.venue and online_venue:
        record.venue = online_venue
        evidence.setdefault("venue", []).append(Candidate(record.venue, source_label, confidence))
        applied = True
    elif record.venue and online_venue:
        if _apply_case_only_online_corroboration(
            record, evidence, observations, field="venue", candidate_value=online_venue,
            source_label=source_label, confidence=confidence,
        ):
            applied = True
        else:
            _observe_online_disagreement(observations, source_label, "venue", record.venue, online_venue)

    if not record.city and online_city:
        record.city = online_city
        evidence.setdefault("city", []).append(Candidate(record.city, source_label, confidence))
        applied = True
        location_components_changed = True
    elif record.city and online_city:
        if _apply_case_only_online_corroboration(
            record, evidence, observations, field="city", candidate_value=online_city,
            source_label=source_label, confidence=confidence,
        ):
            applied = True
            location_components_changed = True
        else:
            _observe_online_disagreement(observations, source_label, "city", record.city, online_city)

    # Region/country are mutually exclusive in normal TLO display: US locations
    # use region; non-US locations use country.  Fill whichever is blank only
    # when the other local field is also blank.
    if online_region:
        if not record.region and not record.country:
            record.region = online_region
            evidence.setdefault("region", []).append(Candidate(record.region, source_label, confidence))
            applied = True
            location_components_changed = True
        elif record.region:
            if _apply_case_only_online_corroboration(
                record, evidence, observations, field="region", candidate_value=online_region,
                source_label=source_label, confidence=confidence,
            ):
                applied = True
                location_components_changed = True
            else:
                _observe_online_disagreement(observations, source_label, "region", record.region, online_region)
    if online_country:
        if not record.country and not record.region:
            record.country = online_country
            evidence.setdefault("country", []).append(Candidate(record.country, source_label, confidence))
            applied = True
            location_components_changed = True
        elif record.country:
            if _apply_case_only_online_corroboration(
                record, evidence, observations, field="country", candidate_value=online_country,
                source_label=source_label, confidence=confidence,
            ):
                applied = True
                location_components_changed = True
            else:
                _observe_online_disagreement(observations, source_label, "country", record.country, online_country)

    if location_components_changed and location_followed_components:
        rebuilt_location = _join_location(record.city, record.region, record.country)
        if rebuilt_location and rebuilt_location != record.location:
            record.location = rebuilt_location
            evidence.setdefault("location", []).append(
                Candidate(record.location, f"{source_label}_case_corroboration", confidence)
            )
            observations.append(
                f"{source_label} rebuilt location after component capitalization correction: {record.location}"
            )
            applied = True

    if not record.location and (record.city or record.region or record.country):
        record.location = online_location or _join_location(record.city, record.region, record.country)
        applied = True
    elif record.location and online_location:
        if _apply_case_only_online_corroboration(
            record, evidence, observations, field="location", candidate_value=online_location,
            source_label=source_label, confidence=confidence,
        ):
            applied = True
        else:
            _observe_online_disagreement(observations, source_label, "location", record.location, online_location)

    return applied


def _apply_etree_lookup_to_record(config, record: ShowMetadata, evidence: Dict[str, List[Candidate]], observations: List[str], *, prefetched=None) -> bool:
    """Use eTreeDB as an online venue/location source when enabled.

    In non-compliant mode, eTreeDB runs after path parsing and before setlist
    metadata fallback. It may fill blank venue/location fields, but it must not
    replace any nonblank field.
    """
    if not getattr(config, "etree_lookup", False):
        return False
    if not record.artist or not record.date:
        return False
    if not _is_exact_yyyy_mm_dd_date(record.date):
        observations.append(f"etree lookup skipped: date is not yyyy-mm-dd: {record.date}")
        return False
    try:
        results = (prefetched if prefetched is not None else
                   _relationship_online_lookup(config, "etree", lookup_venue_and_location, record.artist, record.date, debug=bool(getattr(config, "debug", False))))
    except Exception as exc:
        observations.append(f"etree lookup failed: {exc}")
        return False
    if not results:
        observations.append(f"etree lookup found no match for {record.artist} on {record.date}")
        return False

    result = _choose_etree_result_for_record(results, record, observations)
    if result is None:
        observations.append(f"etree lookup found no usable match for {record.artist} on {record.date}")
        return False
    etree_venue = compact_ws(getattr(result, "venue", "") or "")
    etree_city, etree_region, etree_country, etree_location = _normalize_etree_location_parts(result)
    if not (etree_venue and etree_city and (etree_region or etree_country or etree_location)):
        observations.append(f"etree lookup returned incomplete venue/location for {record.artist} on {record.date}")
        return False

    applied = _apply_online_fields_fill_blanks(
        record, evidence, observations, "etreedb", 95, etree_venue, etree_city, etree_region, etree_country, etree_location
    )
    if not applied:
        observations.append("etree lookup returned usable data but existing metadata already populated the same fields")

    if not _etree_lookup_is_usable(record):
        observations.append(f"etree lookup returned incomplete venue/location for {record.artist} on {record.date}")
        return False
    observations.append(f"etree lookup matched performance id {getattr(result, 'performance_id', '')}")
    if record.parentheticals:
        observations.append("etree lookup retained trailing parentheticals for show name")
    return True


def _store_setlistfm_setlist_candidates(record: ShowMetadata, results: Sequence[object], observations: List[str]) -> None:
    """Attach setlist.fm track candidates returned by the existing lookup call.

    No setlist.fm API request is made here.  The results were already fetched for
    venue/location lookup, so cached setlist rows can be made available to the
    inventory-time tagger without changing lookup precedence or call volume.
    """
    candidates = []
    try:
        result_candidates = collect_setlistfm_setlists_by_performance(list(results or []))
    except Exception:
        result_candidates = []
    for result, setlists in result_candidates:
        clean_setlists = [str(text or "").strip() for text in (setlists or []) if str(text or "").strip()]
        if not clean_setlists:
            continue
        candidates.append({
            "url": compact_ws(getattr(result, "setlist_url", "") or ""),
            "venue": compact_ws(getattr(result, "venue", "") or ""),
            "city": compact_ws(getattr(result, "city", "") or ""),
            "state_code": compact_ws(getattr(result, "state_code", "") or ""),
            "country": compact_ws(getattr(result, "country", "") or ""),
            "setlists": clean_setlists,
        })
    if candidates:
        record.setlistfm_setlist_candidates = candidates
        observations.append(f"setlist.fm lookup returned cached setlist text in same API response for {len(candidates)} matching result(s)")


def _setlistfm_query_kwargs(config, *, conflict=False):
    lookup_kwargs = {
        "debug": bool(getattr(config, "debug", False)),
        "min_interval_seconds": float(getattr(config, "setlistfm_min_interval_seconds", 0.600) or 0.600),
        "max_calls": int(getattr(config, "setlistfm_max_calls", 1400) or 0),
        "max_calls_per_day": int(getattr(config, "setlistfm_max_calls_per_day", 0) or 0),
        "run_id": str(getattr(config, "setlistfm_run_id", "") or ""),
        "tlo_home": str(getattr(config, "TLOHome", "") or ""),
        "lock_timeout_seconds": float(getattr(config, "setlistfm_lock_timeout_seconds", 20.0) or 20.0),
    }
    if bool(getattr(config, "thorough_setlist_matching", False)):
        lookup_kwargs["thorough"] = True
    if conflict:
        lookup_kwargs["thorough"] = True
    return lookup_kwargs


def _apply_setlistfm_lookup_to_record(config, record: ShowMetadata, evidence: Dict[str, List[Candidate]], observations: List[str], *, prefetched=None) -> bool:
    """Use setlist.fm as the last venue/location lookup source when requested.

    In non-compliant mode this runs after path parsing, eTreeDB, and selected
    setlist metadata have all had a chance to fill fields.  It may fill blank
    fields only and logs non-equivalent differences without overwriting.
    """
    if not getattr(config, "setlistfm_lookup", False):
        return False
    if not record.artist or not record.date:
        return False
    if not _is_exact_yyyy_mm_dd_date(record.date):
        observations.append(f"setlist.fm lookup skipped: date is not yyyy-mm-dd: {record.date}")
        return False
    try:
        lookup_kwargs = _setlistfm_query_kwargs(config)
        results = (prefetched if prefetched is not None else
                   _relationship_online_lookup(config, "setlistfm", lookup_setlistfm_venue_and_location, record.artist, record.date, **lookup_kwargs))
    except Exception as exc:
        observations.append(f"setlist.fm lookup failed: {exc}")
        return False
    if not results:
        observations.append(f"setlist.fm lookup found no match for {record.artist} on {record.date}")
        return False
    _store_setlistfm_setlist_candidates(record, results, observations)
    result = results[0]
    lookup_venue = compact_ws(getattr(result, "venue", "") or "")
    lookup_city = compact_ws(getattr(result, "city", "") or "")
    lookup_region = ""
    lookup_country = ""
    if is_us_country(result.country, result.country_code):
        lookup_region = (result.state_code or US_STATE_ALIASES.get((result.state or "").casefold().strip(), "") or "").upper()
    else:
        possible_region = (result.state_code or CANADIAN_REGION_ALIASES.get((result.state or "").casefold().strip(), "") or "").upper()
        if possible_region in CANADIAN_REGION_CODES:
            lookup_region = possible_region
            lookup_country = result.country or result.country_code or _region_code_country(possible_region)
        else:
            lookup_country = result.country or result.country_code or ""
    lookup_location = _join_location(lookup_city, lookup_region, lookup_country)
    if not (lookup_venue and lookup_city and lookup_location):
        observations.append(f"setlist.fm lookup returned incomplete venue/location for {record.artist} on {record.date}")
        return False

    applied = _apply_online_fields_fill_blanks(
        record, evidence, observations, "setlist.fm", 90, lookup_venue, lookup_city, lookup_region, lookup_country, lookup_location
    )
    if not applied:
        observations.append("setlist.fm lookup returned usable data but existing metadata already populated the same fields")

    if not (record.venue and record.city and record.location):
        observations.append(f"setlist.fm lookup returned incomplete venue/location for {record.artist} on {record.date}")
        return False
    observations.append(f"setlist.fm lookup matched {result.setlist_url or 'setlist.fm result'}")
    if record.parentheticals:
        observations.append("setlist.fm lookup retained trailing parentheticals for show name")
    return True



def _reverse_artist_aliases(config, record, venue_match):
    """Original name first, then at most two same-display aliases, never historical anchors."""
    names = [record.venue]
    if venue_match is None:
        return names
    if venue_match.venue.casefold() != record.venue.casefold():
        names.append(venue_match.venue)
    catalog = get_matcher(getattr(config, "tlo_dbs_dir", ""))
    if catalog is not None:
        # Only called after the primary query misses. Match the complete
        # display name, not the family anchor (which can span historic names).
        for rows in catalog.index.values():
            for spelling, _, display, _, strength, kind, _ in rows:
                if (display == venue_match.venue and kind in {"master", "alias"}
                        and strength in {"strong", "supported"}
                        and spelling.casefold() not in {n.casefold() for n in names}):
                    names.append(spelling)
                    if len(names) >= 3:
                        break
            if len(names) >= 3:
                break
    return list(dict.fromkeys(name.strip() for name in names if name.strip()))[:3]


def _reverse_artist_location_matches(record, result, source):
    """Unknown remote geography cannot prove a locally known place."""
    if source == "etreeDB":
        city, region, country, _ = _normalize_etree_location_parts(result)
        if not country and (region in US_STATE_ALIASES.values() or is_us_country(result.state)):
            country = "USA"
    else:
        city = result.city
        if is_us_country(result.country, result.country_code):
            region = result.state_code or result.state
            country = "USA"
        else:
            region = result.state_code if result.state_code in CANADIAN_REGION_CODES and result.country_code == "CA" else ""
            country = result.country or result.country_code
    if record.city and _conflict_place_key(city) != _conflict_place_key(record.city):
        return False
    if record.region and _conflict_place_key(region, "region") != _conflict_place_key(record.region, "region"):
        return False
    if record.country and _conflict_place_key(country, "country") != _conflict_place_key(record.country, "country"):
        return False
    # The US uses an empty country field; reject a same-named foreign city.
    if record.region and not record.country:
        expected_country = _region_code_country(record.region) or (
            "USA" if record.region in US_STATE_ALIASES.values() else "")
        if expected_country and _conflict_place_key(country, "country") != _conflict_place_key(expected_country, "country"):
            return False
    return True


def _relationship_online_lookup(config, provider, function, *args, **kwargs):
    """Replay exact preflight results (including failures), scoped to this run."""
    from copy import deepcopy
    cache = getattr(config, "relationship_lookup_cache", None)
    if cache is None:
        return function(*args, **kwargs)
    key = (provider, args, tuple(sorted(kwargs.items())))
    if key not in cache:
        try:
            cache[key] = (True, deepcopy(function(*args, **kwargs)))
        except Exception as exc:  # provider boundary, replay failure instead of querying twice
            cache[key] = (False, str(exc))
    ok, result = cache[key]
    if not ok:
        raise RuntimeError(result)
    return deepcopy(result)


def _reverse_artist_query(config, source, day, venue, city):
    """Cache completed queries only, scoped to this inventory config/run."""
    cache = getattr(config, "_reverse_artist_query_cache", None)
    if cache is None:
        cache = {}
        config._reverse_artist_query_cache = cache
    key = (getattr(config, "setlistfm_run_id", ""), source, day, venue, city)
    if key not in cache:
        if source == "etreeDB":
            result = _relationship_online_lookup(config, "etree-reverse", lookup_etree_artists_by_date_venue, day, venue, city)
        else:
            kwargs = _setlistfm_query_kwargs(config)
            kwargs.pop("debug", None)
            kwargs.pop("thorough", None)
            result = _relationship_online_lookup(config, "setlistfm-reverse", lookup_setlistfm_artists_by_date_venue, day, venue, city, **kwargs)
        if len(cache) >= 128:
            cache.pop(next(iter(cache)))
        cache[key] = tuple(result)
    return cache[key]


def _apply_reverse_artist_lookup(config, record, artist_matcher, evidence, conflicts, observations):
    """Last resort: resolve missing artist or a local Artist DB alias collision.

    Do not touch a populated artist, non-artist conflicts, date/place fields,
    or collection metadata. A remote singleton is not proof of a recording.
    """
    if (getattr(config, "compliant", False) or not getattr(config, "thorough_setlist_matching", False)
            or record.artist or record.album_name or record.descriptor
            or not _is_exact_yyyy_mm_dd_date(record.date)):
        return False
    try:
        datetime.strptime(record.date, "%Y-%m-%d")
    except ValueError:
        return False
    sources = [source for source, option in (("etreeDB", "etree_lookup"), ("setlist.fm", "setlistfm_lookup"))
               if getattr(config, option, False)]
    if not sources:
        return False
    # Only a precise, unresolved alias collision is eligible. Never clear
    # disagreements between distinct local artist sources or date conflicts.
    local_candidates = None
    for conflict in conflicts:
        if not conflict.startswith("artist query collision") or ": " not in conflict:
            return False
        names = {name.strip() for name in conflict.rsplit(": ", 1)[1].split(" | ") if name.strip()}
        if len(names) < 2:
            return False
        local_candidates = names if local_candidates is None else local_candidates & names
    if local_candidates is not None and not local_candidates:
        return False
    db_dir = getattr(config, "tlo_dbs_dir", "")
    target_record = record
    if not record.venue and not any((record.city, record.region, record.country, record.location)):
        # Date-first folders and venue-only tails can lack a normal String2
        # match. Read the exact ISO date tail only; do not change metadata
        # unless the same full venue passes the catalog guard and is accepted.
        leaf = _strip_trailing_parenthetical_items(record.main_dir_name)
        if leaf.count(record.date) != 1:
            return False
        tail = leaf.split(record.date, 1)[1].strip(" ,.-")
        venue, city, region, country, extra = _parse_string2(tail, tlo_dbs_dir=db_dir)
        if extra:
            return False
        record = replace(record, venue=venue or tail, city=city, region=region,
                         country=country, location=_join_location(city, region, country))
    if not record.venue:
        return False
    venue_match = match_full_venue(record.venue, db_dir, city=record.city,
                                   state=record.region or record.country)
    if venue_match is None:
        # A strictly labelled local venue is usable even if not in the venue
        # DB. An opaque String2 or a guessed venue is not credible.
        if not record.setlist_file or not any(c.source.startswith("setlist_metadata") and c.value == record.venue
                                               for c in evidence.get("venue", [])):
            return False
        labels = set()
        for line in _setlist_content_lines_for_date(_read_text_for_date_fallback(record.setlist_file)):
            match = explicit_metadata_match(line)
            if match and match[0] == "venue":
                labels.add(_conflict_place_key(match[1]))
        if labels != {_conflict_place_key(record.venue)}:
            return False
    if (len(record.venue) > 240 or not any(ch.isalpha() for ch in record.venue)
            or re.search(r"[\r\n]", record.venue) or is_recording_position(record.venue)
            or record.venue.casefold() in {"unknown", "unidentified", "venue unknown", "unknown venue"}):
        return False
    venue_key = _conflict_place_key(venue_match.venue if venue_match else record.venue)
    by_source = {}
    raw_names = {}
    incomplete = False
    for source in sources:
        hits = set()
        aliases = [record.venue]
        try:
            for attempt in range(3):
                if attempt >= len(aliases):
                    break
                query_venue = aliases[attempt]
                results = _reverse_artist_query(config, source, record.date, query_venue, record.city)
                for result in results:
                    observed_date = (result.normalized_date if source == "etreeDB"
                                     else datetime.strptime(result.event_date, "%d-%m-%Y").strftime("%Y-%m-%d"))
                    if not result.venue or not result.artist or observed_date != record.date:
                        raise ValueError("missing artist/venue or wrong date")
                    remote = match_full_venue(result.venue, db_dir, city=record.city,
                                              state=record.region or record.country, explicit=True)
                    remote_key = _conflict_place_key(remote.venue if remote else result.venue)
                    if remote_key != venue_key or not _reverse_artist_location_matches(record, result, source):
                        continue
                    status, masters = lookup_artist_master_with_status(result.artist, artist_matcher)
                    if status == "collision":
                        raise ValueError("returned artist is ambiguous in Artist DB")
                    canonical = masters[0] if status == "matched" else compact_ws(result.artist)
                    if not canonical or canonical.casefold() in {"unknown", "various", "various artists", "unidentified"}:
                        raise ValueError("unidentifiable returned artist")
                    hits.add(canonical)
                    raw_names.setdefault(canonical, result.artist)
                if hits:
                    break
                if attempt == 0:
                    aliases = _reverse_artist_aliases(config, record, venue_match)
            by_source[source] = hits
            observations.append(f"reverse artist lookup {source}: {len(hits)} candidate(s): "
                                + " | ".join(sorted(hits)))
        except Exception as exc:  # noqa: BLE001 - online lookup failure is not negative evidence
            observations.append(f"reverse artist lookup {source} unavailable or incomplete: {type(exc).__name__}")
            incomplete = True
    if incomplete:
        observations.append("reverse artist lookup left artist unresolved: incomplete service evidence")
        return False
    union = set().union(*by_source.values())
    eligible = union if local_candidates is None else union & local_candidates
    if len(eligible) != 1:
        observations.append("reverse artist lookup left artist unresolved: no unique eligible candidate")
        return False
    artist = next(iter(eligible))
    complete_place = bool(record.city and (record.region or record.country))
    local_agreement = bool(local_candidates is not None or _artist_agrees_with_leading_show_folder(
        raw_names[artist], record.main_dir_name))
    both_agree = len(by_source) == 2 and all(hits == {artist} for hits in by_source.values())
    # For a collision, other performers at the same place are not eligible;
    # for an unknown artist, every competing returned artist prevents adoption.
    if not complete_place or not (local_agreement or both_agree):
        observations.append("reverse artist lookup left artist unresolved: insufficient independent corroboration")
        return False
    if record is not target_record:
        for field in ("venue", "city", "region", "country", "location"):
            value = getattr(record, field)
            setattr(target_record, field, value)
            if value:
                evidence.setdefault(field, []).append(Candidate(value, "reverse_lookup_catalog_date_tail", 70))
        record = target_record
    record.artist = _artist_output_name(config, raw_names[artist], artist)
    if artist_matcher is not None and lookup_artist_master_with_status(artist, artist_matcher)[0] == "no_match":
        record.artist_not_in_database = record.artist
    evidence.setdefault("artist", []).append(Candidate(record.artist, "reverse_date_venue_lookup", 80))
    if local_candidates is not None:
        conflicts.clear()  # All entries were validated as local alias collisions above.
    observations.append(f"reverse artist lookup accepted: {record.artist}; "
                        + ("local artist corroboration" if local_agreement else "both enabled sources agree"))
    return True


def _apply_online_lookup_to_record(config, record: ShowMetadata, evidence: Dict[str, List[Candidate]], observations: List[str]) -> bool:
    """Compliant-mode online lookup chain: eTreeDB first, setlist.fm fallback.

    Non-compliant mode uses the same fallback rule around the setlist metadata
    step: setlist.fm is only queried when eTreeDB did not return usable data
    for the current artist/date lookup key.
    """
    etree_success = _apply_etree_lookup_to_record(config, record, evidence, observations)
    if etree_success and not bool(getattr(config, "thorough_setlist_matching", False)):
        return True
    setlistfm_success = _apply_setlistfm_lookup_to_record(config, record, evidence, observations)
    return bool(etree_success or setlistfm_success)


def _online_lookup_key(record: ShowMetadata) -> Tuple[str, str]:
    """Return the artist/date key used to decide whether eTreeDB was tried.

    Setlist metadata can fill a missing artist/date after the first online lookup
    opportunity.  When that happens, non-compliant mode must give eTreeDB a
    chance with the new key before falling back to setlist.fm.
    """
    return (compact_ws(record.artist).casefold(), compact_ws(record.date))


def _apply_setlistfm_only_after_etree_fallback(
    config,
    record: ShowMetadata,
    evidence: Dict[str, List[Candidate]],
    observations: List[str],
    etree_success: bool,
    etree_lookup_key: Optional[Tuple[str, str]],
) -> Tuple[bool, Optional[Tuple[str, str]]]:
    """Apply setlist.fm only after eTreeDB has failed for the current key.

    The setlist.fm checkbox is a fallback to eTreeDB, not an additional online
    validator.  A successful eTreeDB venue/location answer must therefore stop
    the online chain.  If setlist metadata has supplied a new artist/date key
    since the earlier eTreeDB opportunity, retry eTreeDB first and call
    setlist.fm only if that retry still does not produce usable data.
    """
    thorough = bool(getattr(config, "thorough_setlist_matching", False))
    if etree_success and not thorough:
        return etree_success, etree_lookup_key
    if not getattr(config, "setlistfm_lookup", False):
        return etree_success, etree_lookup_key
    if not record.artist or not record.date:
        return etree_success, etree_lookup_key

    current_key = _online_lookup_key(record)
    if getattr(config, "etree_lookup", False) and current_key != etree_lookup_key:
        etree_lookup_key = current_key
        etree_success = _apply_etree_lookup_to_record(config, record, evidence, observations)
        if etree_success and not thorough:
            return etree_success, etree_lookup_key

    if thorough and etree_success:
        observations.append("Thorough Setlist Matching: querying setlist.fm for corroboration even though eTreeDB returned usable data")
    _apply_setlistfm_lookup_to_record(config, record, evidence, observations)
    return etree_success, etree_lookup_key



def _conflicting_tag_dates(record, date_matches, tag_matches):
    """Return actual complete date candidates, never infer a date from a tag count."""
    tags = {item["normalized"] for item in tag_matches
            if _is_exact_yyyy_mm_dd_date(item.get("normalized", ""))}
    dates = tags | {item["normalized"] for item in date_matches
                    if _is_exact_yyyy_mm_dd_date(item.get("normalized", ""))}
    if _is_exact_yyyy_mm_dd_date(record.date):
        dates.add(record.date)
    return sorted(dates) if tags and len(dates) > 1 else []


def _conflict_place_key(value, field=""):
    value = str(value or "")
    if field == "country":
        value = COUNTRY_ALIASES.get(value.casefold().strip(), value)
    elif field == "region":
        value = US_STATE_ALIASES.get(value.casefold().strip(), CANADIAN_REGION_ALIASES.get(value.casefold().strip(), value))
    # Accept exact punctuation/spacing equivalence (CrossroadsKC/Crossroads KC),
    # not arbitrary substring matches between different historic venue names.
    return normalized_compare_value(standard_ascii_text(value or "")).replace(" ", "")


def _conflict_artist_matches(left, right):
    a, b = _corroborated_artist_tokens(left), _corroborated_artist_tokens(right)
    return bool(a and b and a == b)


def _date_conflict_local_tracks(record, group):
    """Use genuine local song sequences, never padded Unknown rows or TITLE tags."""
    from tlo_tag_lib import (
        parse_setlist_tracks, _exact_count_unnumbered_candidates,
        _explicit_unnumbered_track_section_candidate, tracks_from_audio_filenames,
    )
    from tlo_date_conflict import title_sequence

    sequences = []
    for path in _unique_preserve([record.setlist_file] + list(record.setlist_files or [])):
        if not path or not os.path.isfile(path):
            continue
        numbered = parse_setlist_tracks(path)
        rows = [numbered] if numbered else [_explicit_unnumbered_track_section_candidate(path)]
        if not numbered and record.music_file_count:
            rows.extend(candidate for candidate, _source in
                        _exact_count_unnumbered_candidates(path, record.music_file_count))
        for candidate in rows:
            sequence = title_sequence(candidate)
            if len(sequence) >= 4 and sequence not in sequences:
                sequences.append(sequence)
    # Named track files are independent corroboration when a local setlist
    # contains no useful track titles. Do not consult unreliable audio tags.
    if not sequences:
        sequence = title_sequence(tracks_from_audio_filenames(list(_iter_group_media_files(group))))
        if len(sequence) >= 4:
            sequences.append(sequence)
    return sequences


def _resolve_tag_date_conflict(config, record, group, dates, date_matches, evidence, conflicts, observations):
    """Validate every conflicting complete performance-date candidate before merging online metadata.

    Local performance dates are stronger than tags.  Query each enabled source
    for each candidate, compare each individual performance to the local song
    order and geography, then use only a uniquely corroborated winner.  An
    outage is not a negative result.  Never populate place or tag-title caches
    from a losing date.
    """
    from tlo_date_conflict import sequence_fit, title_sequence
    from tlo_etree_lookup import collect_setlists_by_performance as etree_sets
    from tlo_tag_lib import parse_setlist_text_tracks

    if not dates:
        return
    original_date = record.date
    date_matches.extend(row for row in _collect_tag_date_candidates(record) if row not in date_matches)
    # The local setlist header is independent evidence; it is not an online
    # answer and must be read before querying either candidate.
    local_dates = [row for row in _collect_setlist_date_matches(group)
                   if _is_exact_yyyy_mm_dd_date(row.get("normalized", ""))
                   and int(row.get("setlist_date_score", "0") or "0") >= 70]
    local_values = {row["normalized"] for row in local_dates}
    date_matches.extend(row for row in local_dates if row not in date_matches)
    candidates = sorted(set(dates) | local_values)
    observations.append("date conflict validation: candidate dates " + ", ".join(candidates))
    observations[:] = [item for item in observations if not item.startswith("conflicting DATE tag ignored because structural/setlist date is established:")]
    # Local metadata may contain an unambiguous place even when the path did
    # not parse it. Keep separate fields rather than joining unrelated clues.
    header = extract_setlist_venue_location(record.setlist_file, getattr(config, "tlo_dbs_dir", ""))
    header_artist = compact_ws(getattr(header, "artist", ""))
    header_usable = not header_artist or _conflict_artist_matches(record.artist, header_artist)
    places = {}
    for name in ("venue", "city", "region", "country"):
        values = {str(value) for value in (getattr(record, name, ""), getattr(header, name, "") if header_usable else "") if value}
        places[name] = {_conflict_place_key(value, name) for value in values} - {""}
    # Compare whole raw post-date folder tail as a positive venue clue when
    # the positional parser could not parse a fused spelling like CrossroadsKC.
    folder_tails = set()
    for match in _find_date_matches(record.main_dir_name):
        if match.get("normalized") in candidates:
            tail, _ = split_trailing_parenthetical_groups(record.main_dir_name[int(match["end"]):])
            tail_key = _conflict_place_key(tail)
            if tail_key:
                folder_tails.add(tail_key)
    # The venue catalog may recognize only a fragment of an unlabeled
    # header (e.g. Crossroads in Black Keys Crossroads KC). It must not veto
    # the complete name independently present in both the folder and header.
    # Explicit/structured venue fields and other independent venue evidence
    # remain authoritative; never generalize this to a substring match.
    partial_venue = _conflict_place_key(getattr(header, "venue", ""))
    local_venue_evidence = _matching_evidence_for_value(evidence, "venue", record.venue)
    raw_header = _conflict_place_key(getattr(header, "raw", "").split(" | ", 1)[0])
    artist_key = _conflict_place_key(record.artist)
    may_expand_catalog_fragment = (
        header_usable and getattr(header, "venue_from_catalog", False)
        and bool(partial_venue and artist_key and not header.city and not header.region and not header.country)
        and places["venue"] == {partial_venue}
        and _conflict_place_key(record.venue) == partial_venue
        and bool(local_venue_evidence)
        and all(c.source.startswith("setlist_metadata") for c in local_venue_evidence)
    )
    local_sequences = _date_conflict_local_tracks(record, group) if header_usable else []
    sources = [source for source, option in (("etreedb", "etree_lookup"), ("setlist.fm", "setlistfm_lookup"))
               if getattr(config, option, False)]
    outcomes = {}
    rows = []
    # Bound extra requests in malformed or multi-date collections.
    if record.artist and len(candidates) <= 4:
        for candidate_date in candidates:
            for source in sources:
                throttle_point(config)
                try:
                    if source == "etreedb":
                        results = _relationship_online_lookup(config, "etree", lookup_venue_and_location, record.artist, candidate_date,
                                                           debug=bool(getattr(config, "debug", False)))
                    else:
                        results = _relationship_online_lookup(config, "setlistfm", lookup_setlistfm_venue_and_location, record.artist, candidate_date,
                                                                     **_setlistfm_query_kwargs(config, conflict=True))
                except Exception as exc:
                    outcomes[(source, candidate_date)] = False
                    observations.append(f"date conflict validation: {source} {candidate_date} lookup failed: {exc}")
                    continue
                outcomes[(source, candidate_date)] = True
                accepted = 0
                for result in results or []:
                    event_date = (getattr(result, "normalized_date", "") if source == "etreedb"
                                  else getattr(result, "event_date", ""))
                    expected_date = candidate_date if source == "etreedb" else datetime.strptime(candidate_date, "%Y-%m-%d").strftime("%d-%m-%Y")
                    if event_date != expected_date or not _conflict_artist_matches(record.artist, getattr(result, "artist", "")):
                        continue
                    accepted += 1
                    if source == "etreedb":
                        city, region, country, _location = _normalize_etree_location_parts(result)
                        sets = etree_sets([result]) if hasattr(result, "setlists_in_order") else []
                    else:
                        city = getattr(result, "city", "")
                        region = getattr(result, "state_code", "")
                        country = getattr(result, "country", "")
                        sets = [(result, list(getattr(result, "setlists", ()) or ()))]
                    venue = compact_ws(getattr(result, "venue", ""))
                    remote = {"venue": venue, "city": city, "region": region, "country": country}
                    hits = []
                    mismatches = []
                    for field, value in remote.items():
                        key = _conflict_place_key(value, field)
                        local_keys = places[field]
                        if not key or not local_keys:
                            continue
                        if local_keys == {key}:
                            hits.append(field)
                        elif field in {"city", "region", "country", "venue"}:
                            mismatches.append(field)
                    remote_venue_key = _conflict_place_key(venue)
                    venue_expansion = (
                        may_expand_catalog_fragment
                        and remote_venue_key in folder_tails
                        and remote_venue_key != partial_venue
                        and remote_venue_key.startswith(partial_venue)
                        and raw_header in {remote_venue_key, artist_key + remote_venue_key}
                    )
                    if venue_expansion and "venue" in mismatches:
                        mismatches.remove("venue")
                    if "venue" not in hits and remote_venue_key in folder_tails:
                        hits.append("venue")
                    title_rows = parse_setlist_text_tracks("\n".join(text for _result, setlists in sets for text in setlists))
                    remote_sequence = title_sequence(title_rows)
                    fits = [sequence_fit(local, remote_sequence) for local in local_sequences]
                    score, matched = max(fits, default=(0.0, 0))
                    # Missing online song data isn't a track mismatch. A weak
                    # song match cannot override actual local geography.
                    strong_titles = matched >= 4 and score >= .75
                    place_support = ("venue" in hits or "city" in hits) and bool(venue and city)
                    # A venue name alone can be reused in a different city;
                    # a known contradictory geography always rules that row out.
                    compatible = not mismatches
                    strong_place = place_support and compatible and (not remote_sequence or not local_sequences or strong_titles)
                    identifier = getattr(result, "performance_id", "") or getattr(result, "setlist_url", "")
                    observations.append(
                        f"date conflict candidate: {source} {candidate_date} {identifier} | {venue} | {city} {region or country} | "
                        f"ordered title match={matched} score={score:.2f} | place matches={','.join(hits) or 'none'} "
                        f"disagreements={','.join(mismatches) or 'none'}"
                    )
                    rows.append(dict(date=candidate_date, source=source, result=result,
                                     compatible=compatible, strong_titles=strong_titles,
                                     strong_place=strong_place, score=score, matched=matched,
                                     hits=len(hits), place=place_support, has_titles=bool(remote_sequence),
                                     venue_expansion=venue_expansion))
                if not accepted:
                    observations.append(f"date conflict validation: {source} {candidate_date} no exact artist/date performance")
    else:
        observations.append("date conflict validation: artist unavailable or more than four complete dates; online probes declined")

    chosen = ""
    reason = ""
    # One explicit/header-like local date settles the issue unless genuine
    # contradictory strong online song+place evidence indicates another date.
    local_date = next(iter(local_values)) if len(local_values) == 1 else ""
    strong = [row for row in rows if row["compatible"] and row["strong_titles"]]
    complete_sources = {source for source in sources if all(outcomes.get((source, d)) for d in candidates)}
    if local_date and header_usable:
        opposing = [row for row in strong if row["date"] != local_date and row["place"]]
        supporting = [row for row in strong if row["date"] == local_date]
        if not opposing or supporting:
            chosen, reason = local_date, "selected local setlist performance date"
    elif len(local_values) <= 1:
        # A high ordered-title fit is the first discriminator. When the
        # touring setlists are nearly identical, independent geography can
        # break the tie, but merely existing online cannot prove a date.
        if strong:
            best_score = max(row["score"] for row in strong)
            near = [row for row in strong if best_score - row["score"] < .15]
            best_hits = max(row["hits"] for row in near)
            best = {row["date"] for row in near if row["hits"] == best_hits}
            if len(best) == 1:
                winner = next(iter(best))
                winner_rows = [row for row in near if row["date"] == winner]
                winner_hits = max(row["hits"] for row in winner_rows)
                # A competing date at an equally supported place with no
                # published tracks is not disproved by song matching alone.
                plausible_without_titles = [
                    row for row in rows if row["date"] != winner and row["compatible"]
                    and row["place"] and row["hits"] >= winner_hits and not row["has_titles"]
                ]
                if not plausible_without_titles and any(row["source"] in complete_sources for row in winner_rows):
                    chosen, reason = winner, "ordered local/online song-title and place comparison"
        else:
            # Place-only confirmation requires comparable successful coverage
            # for every candidate from at least one enabled source. A failure
            # for another date cannot be treated as no matching performance.
            eligible = {row["date"] for row in rows if row["strong_place"] and row["source"] in complete_sources}
            competing = {row["date"] for row in rows if row["strong_place"]}
            if len(eligible) == 1 and eligible == competing:
                chosen, reason = next(iter(eligible)), "unique online venue/city corroboration across all dates"
    if not chosen:
        record.date = ""
        if not any("date conflict" in value.casefold() for value in conflicts):
            conflicts.append("date conflict across path/setlist and sampled DATE tags (online comparison inconclusive)")
        evidence.pop("date", None)
        observations.append("date conflict validation unresolved; no automatic show date or mutation")
        return

    record.date = chosen
    conflicts[:] = [value for value in conflicts if not value.casefold().startswith("date conflict across ")]
    evidence.setdefault("date", []).append(Candidate(chosen, "date_conflict_validation:" + reason, 90))
    observations.append(f"date conflict resolved: {original_date or 'undecided'} -> {chosen}; {reason}")
    # Merge only exact-date rows that agree with independently known places.
    # Rank same-date alternatives before calling the ordinary field merger,
    # and avoid choosing arbitrarily between equal-scoring distinct venues.
    chosen_rows = [row for row in rows if row["date"] == chosen and row["compatible"]]
    if any(row["strong_titles"] for row in chosen_rows):
        # A source lacking song data can corroborate only the venue/city of
        # a strongly matching row, not inject a separate performance.
        matching_places = {
            (_conflict_place_key(getattr(row["result"], "venue", "")),
             _conflict_place_key(getattr(row["result"], "city", "")))
            for row in chosen_rows if row["strong_titles"]
        }
        chosen_rows = [row for row in chosen_rows if
                       (_conflict_place_key(getattr(row["result"], "venue", "")),
                        _conflict_place_key(getattr(row["result"], "city", ""))) in matching_places
                       and (row["strong_titles"] or not row["has_titles"])]
    for source, apply in (("etreedb", _apply_etree_lookup_to_record), ("setlist.fm", _apply_setlistfm_lookup_to_record)):
        available = [row for row in chosen_rows if row["source"] == source]
        if not available:
            continue
        available.sort(key=lambda row: (row["strong_titles"], row["score"], row["hits"]), reverse=True)
        first = available[0]
        tied = [row for row in available if (row["strong_titles"], row["score"], row["hits"]) ==
                (first["strong_titles"], first["score"], first["hits"])]
        identities = {(_conflict_place_key(getattr(row["result"], "venue", "")),
                       _conflict_place_key(getattr(row["result"], "city", ""))) for row in tied}
        if len(identities) > 1:
            observations.append(f"date conflict validation: {source} selected date has multiple equally supported places; metadata withheld")
            continue
        if first["venue_expansion"] and _conflict_place_key(record.venue) == partial_venue:
            complete_venue = compact_ws(getattr(first["result"], "venue", ""))
            observations.append(f"date conflict validation: expanded catalog venue fragment {record.venue} -> {complete_venue} using full folder and header corroboration")
            record.venue = complete_venue
            evidence.setdefault("venue", []).append(Candidate(complete_venue, "date_conflict_validation:catalog_fragment_expansion", 90))
        apply(config, record, evidence, observations, prefetched=[row["result"] for row in tied])


def _append_parentheticals_to_show_name(show_name: str, parentheticals: str) -> str:
    show_name = compact_ws(show_name)
    parentheticals = compact_ws(parentheticals)
    if show_name and parentheticals and not show_name.endswith(parentheticals):
        return compact_ws(f"{show_name} {parentheticals}")
    return show_name


def _apply_selected_day_range_parenthetical(
    record: ShowMetadata,
    date_matches: Sequence[Dict[str, str]],
    observations: List[str],
) -> None:
    """Retain the original multi-day range after its first date is selected.

    Only the same-month multi-day range syntax added for this purpose is
    parenthesized here.  Existing year-range behavior is intentionally left
    unchanged.
    """
    selected = compact_ws(getattr(record, "date", ""))
    if not selected or not _is_complete_normalized_date(selected):
        return
    for match in date_matches or []:
        if compact_ws(match.get("normalized", match.get("date_norm", ""))) != selected:
            continue
        raw = str(match.get("raw", match.get("date_raw", "")) or "").strip()
        if not raw:
            continue
        exact_ranges = [
            item
            for item in _same_month_day_range_candidates(raw)
            if item.get("normalized") == selected
            and int(item.get("start", -1)) == 0
            and int(item.get("end", -1)) == len(raw)
        ]
        if not exact_ranges:
            continue
        parenthetical = f"({raw})"
        merged = _merge_parenthetical_items(record.parentheticals, parenthetical)
        if merged != record.parentheticals:
            record.parentheticals = merged
            observations.append(
                f"multi-day date range retained in parentheticals: {raw}; canonical date {selected}"
            )
        return



def _apply_unknown_date_descriptor_fallback(record: ShowMetadata, observations: List[str]) -> bool:
    """Attach a conservative non-geographic descriptor for unknown-date material.

    This is deliberately not venue/location inference.  It is only eligible
    when the canonical date placeholder is present and both venue and location
    are blank.  The descriptor may describe a collection, release, broadcast,
    session, rehearsal, demo, or other identifying material found in the
    selected setlist/header, setlist filename, or stripped folder residue.
    """
    if compact_ws(getattr(record, "date", "")).casefold() != "xxxx-xx-xx":
        return False
    if compact_ws(getattr(record, "venue", "")) or compact_ws(getattr(record, "location", "")):
        return False
    if compact_ws(getattr(record, "descriptor", "")):
        return True

    candidate = extract_fallback_descriptor(
        setlist_file=getattr(record, "setlist_file", ""),
        setlist_files=getattr(record, "setlist_files", []) or [],
        artist=getattr(record, "artist", ""),
        main_dir_name=getattr(record, "main_dir_name", ""),
    )
    if candidate is None:
        return False

    record.descriptor = compact_ws(candidate.value)
    record.descriptor_source = compact_ws(candidate.source)
    observations.append(
        f"unknown-date descriptor fallback used {record.descriptor_source}: {record.descriptor}"
    )
    return True

def _apply_city_catalog_last_resort(config, record, matcher, evidence, observations):
    """Only fill an empty city when a known leading artist and date prove it.

    Do not override other path/setlist/network metadata, do not reclassify an
    album as a venue, and do not infer any state/country from city spelling.
    """
    if not matcher or not record.artist or not _is_complete_normalized_date(record.date):
        return
    if any((record.city, record.region, record.country, record.location, record.venue, record.album_name)):
        return
    if lookup_artist_master_with_status(record.artist, matcher)[0] != 'matched':
        return
    catalog = _city_catalog(config)
    matching_dates = [item for item in _find_date_matches(record.main_dir_name, allow_slash=True, artist_matcher=matcher)
                      if item.get('normalized') == record.date]
    unique_spans = {(int(item['start']), int(item['end'])) for item in matching_dates}
    if len(unique_spans) > 1:
        # Two indistinguishable dates in one folder provide no trustworthy
        # boundary for location extraction.  Leave geography unidentified.
        return
    raw_date = matching_dates[0]['raw'] if len(unique_spans) == 1 else ''
    # The date and leading artist have already been independently confirmed.
    # Discard *only* terminal source/part qualifiers for city recognition;
    # otherwise they become the final token and mask a valid trailing city.
    city_lookup_name = _strip_trailing_parenthetical_items(record.main_dir_name)
    # A trading/encoding suffix is not part of a city name.  Only remove
    # recognized TERMINAL annotations; never strip arbitrary user text.
    # Repeat to support stacked annotations such as "Berlin [FLAC16] (SBD)".
    annotation = re.compile(
        r"(?:\s*\[(?:\d{2}[-/]\d{2,3}|SBD|AUD|matrix|set\s*\d+|disc\s*\d+|FLAC\s*\d{2}|\d{2}[-/]\d{2,3})\]"
        r"|\s+[-–—]\s*(?:SBD|AUD|matrix|FLAC\s*\d{2}|\d{2}[-/]\d{2,3})"
        r"|\.(?:SBD|AUD)"
        r"|\s+\d{2}[-/]\d{2,3})$", re.IGNORECASE,
    )
    while True:
        trimmed = annotation.sub("", city_lookup_name).strip()
        if trimmed == city_lookup_name:
            break
        city_lookup_name = trimmed
    fields = refine_parsed_fields(
        folder_name=city_lookup_name, artist=record.artist, date=record.date,
        raw_date=raw_date,
        city='', region='', country='', venue='', catalog=catalog,
        artist_is_known=lambda name: lookup_artist_master_with_status(name, matcher)[0] != 'no_match',
    ) if catalog is not None else {'city': ''}
    proposed = fields['city']
    if not proposed and raw_date:
        # The SQLite database is intentionally incomplete.  Only use an
        # independently verified Artist + Date + *entire* city remainder;
        # ambiguous city names still fall through without guessing a state.
        leading = re.match(r'^\s*' + re.escape(record.artist) + r'(?=$|[^\w])', city_lookup_name, re.I)
        if leading:
            after_artist = city_lookup_name[leading.end():]
            date_hit = re.search(r'(?<!\d)' + re.escape(raw_date) + r'(?!\d)', after_artist)
            if date_hit and not after_artist[:date_hit.start()].strip(' ,;:-'):
                proposed = isolated_city_suffix(after_artist[date_hit.end():],
                                               str(getattr(config, 'tlo_dbs_dir', '') or ''))
    if proposed:
        record.city = proposed
        record.location = _join_location(proposed, '', '')
        evidence.setdefault('city', []).append(Candidate(proposed, 'city_catalog_path_only', 48))
        observations.append('catalog city-only name recognized from original folder spelling: ' + proposed)


def _build_show_name(record: ShowMetadata) -> str:
    if not record.artist or not record.date:
        return ""
    parts = [part for part in [record.artist, record.date, record.venue, record.location, record.descriptor] if part]
    show_name = " ".join(parts)
    qualifier = compact_ws(record.qualifier)
    # A detected display qualifier such as "Late Show" must not duplicate
    # an already captured source group such as "(late)". Only compare
    # complete, recognized performance qualifiers; free-form recording notes
    # must not suppress independently established set/show information.
    source_qualifier_present = any(
        TRAILING_PERFORMANCE_QUALIFIER_SUFFIX_RE.fullmatch(group[1:-1].strip())
        and _detect_qualifier([group[1:-1]]).casefold() == qualifier.casefold()
        for group in balanced_parenthetical_groups(record.parentheticals)
    )
    if (qualifier and not source_qualifier_present
            and qualifier.casefold() not in show_name.casefold()
            and qualifier.casefold() not in compact_ws(record.parentheticals).casefold()):
        show_name = compact_ws(f"{show_name} ({qualifier})")
    return _append_parentheticals_to_show_name(show_name, record.parentheticals)


@lru_cache(maxsize=4)
def _event_previous_names(home, stamp):
    result = {}
    for row in read_bootlist_rows(home):
        key = (volume_key(row["Volume"]), normalize_path_for_compare(row["Path"]))
        result.setdefault(key, set()).add(row["Show"])
    return result


def _prior_event_show_names(config, record):
    home = getattr(config, "TLOHome", "")
    if not home:
        return set()
    try:
        stat = os.stat(bootlist_path(home))
    except FileNotFoundError:
        return set()
    names = _event_previous_names(home, (stat.st_mtime_ns, stat.st_size, stat.st_ino))
    if not names:
        return set()
    path = stored_path(home, record.volume_label, record.main_dir_path)
    return names.get((volume_key(record.volume_label), normalize_path_for_compare(path)), set())


def _event_name_fits(record, proposed, config, group=None):
    """Conservative component and path growth check before any media write."""
    def fits(value, limit):
        return len(value.encode("utf-8")) <= limit and len(value.encode("utf-16-le")) // 2 <= limit
    if not fits(proposed, 255):
        return False
    # Check the original and configured copy destination as well as descendants
    # known to the resolver. Use a conservative Windows-compatible limit.
    parents = [os.path.dirname(record.main_dir_path)]
    for attr in ("tag_copy_destination", "tag_copy_and_delete_path", "current_path_copy_destination", "current_path_copy_delete_destination"):
        destination = getattr(config, attr, "")
        if destination:
            parents.append(destination)
    paths = [*record.music_dirs, *record.setlist_files, *((group or {}).get("music_files", []))]
    try:
        suffixes = [""] + [os.path.relpath(path, record.main_dir_path) for path in paths if path]
    except ValueError:
        return False
    return all(fits(os.path.abspath(os.path.join(parent, proposed, suffix)), 259)
               for parent in parents for suffix in suffixes)


def _apply_resolved_event(record: ShowMetadata, config=None, group=None) -> None:
    """Supplement only a resolved, non-conflicted performance identity."""
    if record.show_in_conflict or record.album_name or record.descriptor:
        return
    resolved = ResolvedShow(record.artist, record.date, record.venue, record.location)
    paths = tuple(dict.fromkeys(path for path in [record.setlist_file, *record.setlist_files] if path))
    vocabulary = event_vocabulary_for_config(config)
    decision = detect_event(resolved, folder=record.main_dir_name, setlist_files=paths, vocabulary=vocabulary)
    for item in decision.evidence:
        record.evidence.setdefault("event", []).append(Candidate(item.value, item.source, item.confidence))
    # The inventory may already contain an event from a no-rename run.
    # Preserve it only if that exact prior identity can be reconstructed from
    # the current resolved metadata plus a bounded event. Never import the
    # prior artist/date/place, and never bypass a conflicting core record.
    prior = set()
    prior_event = ""
    try:
        if record.artist and record.show_name and record.venue and record.location:
            prior = _prior_event_show_names(config, record)
    except (OSError, ValueError):
        record.observations.append("event identification: prior inventory unavailable; no event applied")
        return
    prefix = f"{record.artist} {record.date}"
    if len(prior) == 1 and record.show_name.startswith(prefix + " "):
        old = next(iter(prior))
        if old != record.show_name:
            old_decision = detect_event(resolved, folder=old, vocabulary=vocabulary)
            old_event = old_decision.existing
            if old_event and prefix + " " + old_event + record.show_name[len(prefix):] == old:
                prior_event = old_event
                record.evidence.setdefault("event", []).append(Candidate(old_event, "prior:exact-show-identity", 90))
            elif old.startswith(prefix + " ") and old.endswith(record.show_name[len(prefix):]):
                # A previously cataloged exact identity with unchanged artist,
                # date, place and suffix must not be shortened merely because
                # the external lexicon changed or is unavailable. Retention
                # does not classify the old residue as a newly detected event.
                suffix = record.show_name[len(prefix):]
                residue = old[len(prefix) + 1:len(old) - len(suffix)]
                if residue and residue == residue.strip() and old == prefix + " " + residue + suffix:
                    record.show_name = old
                    record.observations.append("event identification: prior exact catalog identity retained")
                    return
    # A previously established identity wins only as retention, not as
    # independent metadata resolution or a new event proposal.
    tribute_events = {item.value for item in record.evidence.get("event", [])
                      if item.source == "setlist:confirmed-tribute-performer" and vocabulary.allows_title(item.value)}
    tribute_event = next(iter(tribute_events)) if len(tribute_events) == 1 else ""
    candidate = prior_event or decision.existing or decision.candidate or tribute_event
    if decision.ambiguous:
        record.observations.append("event identification: competing candidates; no new event applied")
        if not (prior_event or decision.existing):
            return
    if not candidate:
        return
    if not record.artist or not record.show_name:
        record.observations.append(f"event identification: {candidate}; unresolved performance identity, no event applied")
        return
    # Do not reconstruct the show or change the existing suffixes.
    event = event_component(candidate, record.show_name)
    if event and not (record.venue and record.location):
        record.observations.append("event identification: incomplete venue/location; no event applied")
        return
    prefix = f"{record.artist} {record.date}"
    if event and not (record.show_name == prefix or record.show_name.startswith(prefix + " ")):
        record.observations.append("event identification: nonstandard show name; no event applied")
        return
    if event:
        proposed = prefix + " " + event + record.show_name[len(prefix):]
        if prior and prior != {proposed}:
            record.observations.append(f"event identification: {candidate}; existing inventory protected; no new event applied")
            return
        # Existing folder/bootlist identities are retained even in evidence-
        # only mode. Opt in only authorizes new, not previously inventoried, shows.
        already_present = bool(decision.existing or prior_event) or prior == {proposed}
        if not already_present and not getattr(config, "add_identified_events", False):
            record.observations.append(f"event identification: {candidate}; evidence only (Add Identified Events off)")
            return
        if not already_present and not _event_name_fits(record, proposed, config, group):
            record.observations.append(f"event identification: {candidate}; target path too long; no event applied")
            return
        record.show_name = proposed
        if not already_present:
            record.observations.append(f"EVENT_ADD: {candidate}")
    record.event = candidate
    record.observations.append(f"event identification: {record.event}")


def _protect_embedded_recording_duration(record: ShowMetadata) -> None:
    """Preserve a source/duration immediately before the independently resolved location."""
    if not record.venue or not record.location or not record.show_name:
        return
    leaf = record.main_dir_name
    location = r"[\s,]+".join(re.escape(word) for word in re.split(r"[\s,]+", record.location))
    match = re.search(r"(?i)(?<!\w)(AUD|SBD|MTX|matrix)\s*"
                      r"\((\d{1,3}\s*m(?:in(?:s)?)?)\)\s*" + location + r"(?=$|\s*\()",
                      leaf)
    if not match:
        return
    protected = _merge_parenthetical_items(record.parentheticals, f"({match[1]})", f"({match[2]})")
    if protected != record.parentheticals:
        record.parentheticals = protected
        record.show_name = _build_show_name(record)
        record.observations.append("embedded source/duration preserved before resolved location")


def _protect_numbered_show_identity(record: ShowMetadata) -> None:
    """Retain an explicit Show N suffix when venue extraction was incomplete."""
    leaf = compact_ws(getattr(record, 'main_dir_name', '') or '')
    match = re.search(r'(?i)\bshow\s+(\d{1,3})\s*$', leaf)
    current = compact_ws(getattr(record, 'show_name', '') or '')
    if not match or not current or not record.artist or not record.date:
        return
    token = f'Show {int(match.group(1))}'
    if not re.search(rf'(?i)\b{re.escape(token)}\b', current):
        record.show_name = f'{current} ({token})'


def _protect_explicit_regionless_place(config, record: ShowMetadata) -> None:
    """Preserve clearly comma-separated venue/city/region in the folder text.

    Require independent catalog or venue evidence; do not invent locations
    from arbitrary prose and never replace contradictory confirmed metadata.
    """
    if not record.artist or not record.date:
        return
    leaf = _strip_trailing_parenthetical_items(getattr(record, 'main_dir_name', '') or '')
    prefix = re.match(rf'(?i)^\s*{re.escape(record.artist)}\s+{re.escape(record.date)}\s+(.*)$', leaf)
    if not prefix:
        return
    tail = re.sub(r'(?i)\s*[-–—]?\s*show\s+\d{1,3}\s*$', '', prefix.group(1)).strip()
    fields = [compact_ws(part) for part in tail.split(',')]
    if len(fields) not in (2, 3) or any(not item for item in fields):
        return
    raw_venue, raw_city = fields[0], fields[1]
    raw_region = fields[2] if len(fields) == 3 else ''
    if not re.fullmatch(r"[^,\\/:*?<>|]{2,90}", raw_city):
        return
    if raw_region and raw_region.upper() not in REGION_CODES:
        # Explicit country suffixes are preserved only when independently
        # recognized; never convert arbitrary venue text into a country.
        country = COUNTRY_ALIASES.get(raw_region.casefold())
        if not country:
            return
    else:
        country = ''
    venue = _known_venue_exact(config, raw_venue)
    catalog = catalog_for_tlo(getattr(config, 'tlo_dbs_dir', ''),
                              getattr(config, 'TLOHome', ''))
    known_city = catalog.lookup_exact(raw_city) if catalog else None
    if not venue and known_city is None:
        return
    current_city = compact_ws(getattr(record, 'city', '') or '')
    if current_city and normalized_compare_value(current_city) not in {
        normalized_compare_value(raw_city), normalized_compare_value(raw_region)
    }:
        return
    current_venue = compact_ws(getattr(record, 'venue', '') or '')
    if current_venue and normalized_compare_value(current_venue) != normalized_compare_value(raw_venue):
        return
    current_region = compact_ws(getattr(record, 'region', '') or '')
    if current_region and raw_region and current_region.casefold() != raw_region.casefold():
        return
    current_country = compact_ws(getattr(record, 'country', '') or '')
    if current_country and country and current_country.casefold() != country.casefold():
        return
    record.venue = venue or raw_venue
    record.city = raw_city
    if raw_region.upper() in REGION_CODES:
        record.region = raw_region.upper()
    elif country:
        record.country = country
    record.location = _join_location(record.city, record.region, record.country)


def _apply_venue_catalog(config, record, evidence, observations, *, allow_path_fallback=False):
    """Apply only to an isolated venue or a positively recognized complete date tail."""
    db_dir = getattr(config, "tlo_dbs_dir", "")
    if get_matcher(db_dir) is None:
        return
    old = record.venue
    sources = evidence.get("venue", [])
    explicit = any(c.value == old and c.source.startswith(("setlist_metadata:EXPLICIT", "etreeDB", "setlist.fm")) for c in sources)
    if not old and allow_path_fallback and record.artist and record.date and not any((record.city, record.region, record.country, record.location, record.album_name, record.descriptor)):
        # Do not recognize arbitrary words before the artist/date or in album mode.
        leaf = _strip_trailing_parenthetical_items(record.main_dir_name)
        prefix = re.match(rf"(?i)^{re.escape(record.artist)}\s+{re.escape(record.date)}\s+(.+)$", leaf)
        if prefix:
            old = prefix.group(1)
    if not old:
        return
    field, suffix = old, ""
    city, state = record.city, record.region or record.country
    if record.venue and not explicit and not (record.city or record.location):
        # A compliant String2 may be an opaque venue+city+region tail. Never
        # let a catalog alias consume the geographic suffix or change its shape.
        venue, parsed_city, region, country, _ = _parse_string2(old, tlo_dbs_dir=db_dir)
        if venue and parsed_city and (region or country) and old.startswith(venue):
            field, suffix = venue, old[len(venue):]
            city, state = parsed_city, region or country
    c = match_full_venue(field, db_dir, artist=record.artist, city=city,
                         state=state, explicit=explicit)
    if c is None:
        return
    new = safe_venue_display(field, c) + suffix
    if record.venue and new == record.venue:
        return
    previous = record.venue
    record.venue = new
    if previous and record.album_name == previous:
        record.album_name = new
    evidence.setdefault("venue", []).append(Candidate(new, "venues.sqlite:" + c.reason, 75))
    observations.append(f"venue catalog: {old!r} -> {new!r}; {c.reason}; {c.strength}; matched={c.matched!r}; span={c.start}:{c.end}; inferred={c.inferred}")


def _normalize_record_ascii_for_output(record: ShowMetadata) -> ShowMetadata:
    """Normalize user-facing metadata fields before logs, bootlist, folders and tags use them.

    Place-name case is a display-only operation, done once *after* all
    evidence has been resolved. Original source and candidate evidence stay
    unchanged. Preserve artist, date, descriptor and compliant naming rules.
    """
    changes = []
    old_location = getattr(record, "location", "")
    old_venue = getattr(record, "venue", "")
    old_city = getattr(record, "city", "")
    old_region = getattr(record, "region", "")
    old_country = getattr(record, "country", "")
    for field in ("venue", "city", "region", "country"):
        old_value = getattr(record, field, "")
        new_value = display_place_case(old_value, kind=field)
        if new_value != old_value:
            setattr(record, field, new_value)
            if field in ("venue", "city"):
                changes.append((old_value, new_value))
    # Compliant String2 intentionally lives in both venue and album_name.
    # Keep those output fields consistent without changing source evidence or
    # interpreting String2 as structured venue/city/location metadata.
    if getattr(record, "album_name", "") == old_venue and getattr(record, "venue", "") != old_venue:
        record.album_name = record.venue

    # A generated location follows its components exactly. Preserve existing
    # punctuation and any extra manual metadata if it does not.
    original_components = _join_location(
        old_city,
        old_region,
        old_country,
    )
    if old_location and original_components and old_location.casefold() == original_components.casefold():
        record.location = _join_location(getattr(record, "city", ""), getattr(record, "region", ""), getattr(record, "country", ""))
    else:
        record.location = display_place_case(old_location, kind="location")
    if old_location != record.location:
        changes.append((old_location, record.location))
    record.show_name = replace_place_in_show_tail(getattr(record, "show_name", ""), getattr(record, "artist", ""), tuple(changes))
    for attr in (
        "artist", "date", "venue", "city", "region", "country", "location",
        "parentheticals", "album_name", "descriptor", "descriptor_source", "qualifier", "show_name",
    ):
        try:
            value = getattr(record, attr, "")
            if value:
                contains_non_latin = any(
                    char.isalpha() and ord(char) > 127 and
                    not unicodedata.name(char, '').startswith('LATIN')
                    for char in value
                )
                # Preserve all of a composite field when it includes a
                # non-Latin script, not just when transliteration is empty.
                folded = value if contains_non_latin else standard_ascii_text(value)
                setattr(record, attr, folded if folded else value)
        except Exception as exc:  # noqa: BLE001 - best-effort boundary
            debug_suppressed_exception(__name__, exc)
    return record



def _date_evidence_supports_structured_show_name(evidence: Dict[str, List[Candidate]]) -> bool:
    """Return True when date evidence came from a source that should beat a dash-album label.

    Non-compliant ``String1 - String2`` handling intentionally treats String2 as
    an album/release name at first.  Later sources may provide a real performance
    date and/or venue/location.  When that happens, the displayed show name must
    be rebuilt from the same structured metadata used for the generated setlist
    filename; otherwise bootlist rows can say ``Artist - Album`` while the
    setlist filename says ``ArtistYYYY-MM-DDVenueLocation``.
    """
    trusted_fragments = (
        "setlist",
        "flac",
        "tag",
        "music_filename",
        "filename",
        "date_string3",
    )
    for candidate in evidence.get("date", []) or []:
        source = (getattr(candidate, "source", "") or "").lower()
        if any(fragment in source for fragment in trusted_fragments):
            return True
    return False


def _dash_album_mode_should_use_structured_show_name(record: ShowMetadata, evidence: Dict[str, List[Candidate]]) -> bool:
    """Return True when richer metadata should replace an early dash-album name.

    A dash-album guess is useful for folders like ``Artist - Album`` when no show
    metadata is available.  It should not survive after later parsing finds a
    performance date plus venue/location, or a complete setlist/tag/filename date.
    """
    if not (record.artist and record.date):
        return False
    if record.venue or record.location:
        return True
    return _is_complete_normalized_date(record.date) and _date_evidence_supports_structured_show_name(evidence)


def _log_group(config, item: dict, group_number: int) -> None:
    item["group_number"] = group_number
    item["volume_label"] = (getattr(config, "current_volume_label", "") or "").strip()
    config.logs.groups("GROUP_NUMBER: %s", group_number)
    config.logs.groups("MAIN_DIR_NAME: %s", item["main_dir_name"])
    config.logs.groups("MAIN_DIR_PATH: %s", item["main_dir_path"])
    config.logs.groups("MUSIC_FILE_COUNT: %s", item["music_file_count"])
    config.logs.groups("SETLIST_FILE: %s", item["setlist_file"])
    if item.get("setlist_files"):
        config.logs.groups("SETLIST_FILES_JSON: %s", json.dumps(item.get("setlist_files", []), ensure_ascii=False))
    if item.get("music_dirs"):
        config.logs.groups("MUSIC_DIRS_JSON: %s", json.dumps(item.get("music_dirs", []), ensure_ascii=False))
    if item.get("music_media_extensions"):
        config.logs.groups("MUSIC_MEDIA_EXTENSIONS_JSON: %s", json.dumps(item.get("music_media_extensions", []), ensure_ascii=False))
    if item.get("music_sample_files"):
        config.logs.groups("MUSIC_SAMPLE_FILES_JSON: %s", json.dumps(item.get("music_sample_files", []), ensure_ascii=False))
    if item.get("aggregate_album_name"):
        config.logs.groups("AGGREGATE_ALBUM_NAME: %s", item.get("aggregate_album_name", ""))
    if item.get("aggregation_reason"):
        config.logs.groups("AGGREGATION_REASON: %s", item.get("aggregation_reason", ""))
    config.logs.groups("VOLUME_LABEL: %s", item.get("volume_label", ""))
    for txt_file in item.get("txt_files", []):
        config.logs.groups("TXT_FILE: %s", txt_file)
    for music_dir in item.get("music_dirs", []):
        config.logs.groups("MUSIC_DIR: %s", music_dir)
    for music_file in item.get("music_sample_files", []) or item.get("music_files", []):
        config.logs.groups("MUSIC_SAMPLE_FILE: %s", music_file)
    for sample in item.get("flac_tag_samples", []):
        config.logs.groups("FLAC_TAG_FILE: %s", sample.get("file", ""))
        config.logs.groups("FLAC_TAG_ARTIST: %s", sample.get("artist", ""))
        config.logs.groups("FLAC_TAG_ALBUM: %s", sample.get("album", ""))
        config.logs.groups("FLAC_TAG_ALBUMARTIST: %s", sample.get("albumartist", ""))
        config.logs.groups("FLAC_TAG_DATE: %s", sample.get("date", ""))
    config.logs.groups("END_GROUP")
    config.logs.groups("")



def _yes_no(value) -> str:
    return "yes" if bool(value) else "no"


def _format_switches_log_line(config, action: str = "Full Inventory") -> str:
    """Return the per-entry settings line written to meta*.log.

    The generic Tag value means that a tagging-mode mutation is active for this
    specific item: Tag In Place, Tag Copy, or Tag Copy/Delete Original. Convert
    shn is reported separately because it may run without tagging. Per-path
    --/copy and --/copy-delete directives are included in the effective values
    without persisting any additional state.
    """
    action_text = compact_ws(action or "Full Inventory")
    if action_text.casefold() == "add shows":
        # Add Shows intentionally honors Tag In Place and Convert shn only; Tag
        # Copy and Tag Copy/Delete Original are inventory-time transfer modes and
        # are not active for Add Shows entries.
        copy_delete_enabled = False
        tag_copy_enabled = False
        tag_in_place_enabled = bool(getattr(config, "tag_during_inventory", False))
    else:
        path_copy_destination = str(getattr(config, "current_path_copy_destination", "") or "").strip()
        path_copy_delete_destination = str(getattr(config, "current_path_copy_delete_destination", "") or "").strip()
        global_copy_delete_path = str(getattr(config, "tag_copy_and_delete_path", "") or "").strip()
        copy_delete_enabled = bool(global_copy_delete_path or path_copy_delete_destination)
        tag_copy_enabled = bool((not copy_delete_enabled) and (path_copy_destination or getattr(config, "tag_copy_during_inventory", False)))
        tag_in_place_enabled = bool(getattr(config, "tag_during_inventory", False))
    tag_enabled = bool(tag_in_place_enabled or tag_copy_enabled or copy_delete_enabled)
    parts = [
        f"Action: {action_text}",
        f"Compliant: {_yes_no(getattr(config, 'compliant', False))}",
        f"Tag: {_yes_no(tag_enabled)}",
        f"Tag In Place: {_yes_no(tag_in_place_enabled)}",
        f"Tag Copy: {_yes_no(tag_copy_enabled)}",
        f"Tag Copy/Delete Original: {_yes_no(copy_delete_enabled)}",
        f"Rename Compliantly: {_yes_no(getattr(config, 'rename_compliantly', False))}",
        f"Add Identified Events: {_yes_no(getattr(config, 'add_identified_events', False))}",
        f"Convert shn: {_yes_no(getattr(config, 'convert_shn', False))}",
        f"Artist in Album: {_yes_no(getattr(config, 'artist_in_album', True))}",
        f"Delete extra tags: {_yes_no(getattr(config, 'delete_extra_tags', False))}",
        f"As-Is Artist Name: {_yes_no(_as_is_artist_name(config))}",
        f"Proper Grammar: {_yes_no(bool(getattr(config, 'proper_grammar', False)))}",
        f"etreeDB: {_yes_no(getattr(config, 'etree_lookup', False))}",
        f"setlist.fm: {_yes_no(getattr(config, 'setlistfm_lookup', False))}",
        f"setlist.fm Upgrade: {_yes_no(getattr(config, 'setlistfm_upgrade', False))}",
        f"Thorough Setlist Matching: {_yes_no(getattr(config, 'thorough_setlist_matching', False))}",
    ]
    if bool(getattr(config, "compliant", False)):
        parts.append(f"Compliant Artist Mode: {'as-is' if _as_is_artist_name(config) else 'master'}")
    return "Switches -- " + "; ".join(parts) + ";"


def _format_show_metadata_log_lines(record: ShowMetadata, date_matches: List[Dict[str, str]], switches_line: str = "") -> List[str]:
    """Return the exact meta-log entry lines for one show metadata record."""
    lines: List[str] = []
    lines.append(f"SHOW_NAME: {record.show_name}")
    lines.append(f"SHOW_IN_CONFLICT: {'yes' if record.show_in_conflict else 'no'}")
    if switches_line:
        lines.append(compact_ws(switches_line))
    lines.append(f"MAIN_DIR_PATH: {record.main_dir_path}")
    original_main_dir_path = str(getattr(record, "original_main_dir_path", "") or "").strip()
    if original_main_dir_path and os.path.normcase(os.path.normpath(original_main_dir_path)) != os.path.normcase(os.path.normpath(record.main_dir_path)):
        lines.append(f"ORIGINAL_MAIN_DIR_PATH: {original_main_dir_path}")
    lines.append(f"GROUP_NUMBER: {record.group_number}")
    lines.append(f"MAIN_DIR_NAME: {record.main_dir_name}")
    lines.append(f"SETLIST_FILE: {record.setlist_file}")
    if getattr(record, "setlist_files", None):
        lines.append(f"SETLIST_FILES_JSON: {json.dumps(record.setlist_files, ensure_ascii=False)}")
    if getattr(record, "music_dirs", None):
        lines.append(f"MUSIC_DIRS_JSON: {json.dumps(record.music_dirs, ensure_ascii=False)}")
    lines.append(f"MUSIC_FILE_COUNT: {record.music_file_count}")
    lines.append(f"VOLUME_LABEL: {record.volume_label}")
    lines.append(f"ARTIST: {record.artist}")
    if compact_ws(getattr(record, "artist_not_in_database", "")):
        lines.append(f"ARTIST_NOT_IN_DATABASE: {record.artist_not_in_database}")
    lines.append(f"DATE: {record.date}")
    for match in date_matches:
        lines.append(
            "DATE_MATCH: %s | %s | %s"
            % (
                match.get("part", match.get("source", "")),
                match.get("raw", match.get("date_raw", "")),
                match.get("normalized", match.get("date_norm", "")),
            )
        )
    lines.append(f"VENUE: {record.venue}")
    lines.append(f"LOCATION: {record.location}")
    lines.append(f"CITY: {record.city}")
    lines.append(f"REGION: {record.region}")
    lines.append(f"COUNTRY: {record.country}")
    lines.append(f"QUALIFIER: {record.qualifier}")
    lines.append(f"PARENTHETICALS: {record.parentheticals}")
    lines.append(f"ALBUM_NAME: {getattr(record, 'album_name', '')}")
    lines.append(f"DESCRIPTOR: {getattr(record, 'descriptor', '')}")
    lines.append(f"DESCRIPTOR_SOURCE: {getattr(record, 'descriptor_source', '')}")
    if getattr(record, "event", ""):
        lines.append(f"EVENT: {record.event}")
    lines.append(f"IS_24_BIT: {'yes' if record.is_24_bit else 'no'}")
    if getattr(record, "setlistfm_setlist_candidates", None):
        lines.append(f"SETLISTFM_SETLISTS_JSON: {json.dumps(record.setlistfm_setlist_candidates, ensure_ascii=False)}")
    for sample in record.flac_tag_samples:
        lines.append(f"FLAC_TAG_FILE: {sample.get('file', '')}")
        lines.append(f"FLAC_TAG_ARTIST: {sample.get('artist', '')}")
        lines.append(f"FLAC_TAG_ALBUM: {sample.get('album', '')}")
        lines.append(f"FLAC_TAG_ALBUMARTIST: {sample.get('albumartist', '')}")
        lines.append(f"FLAC_TAG_DATE: {sample.get('date', '')}")
    for field_name in ("artist", "date", "venue", "city", "region", "country", "qualifier", "event"):
        for candidate in record.evidence.get(field_name, []):
            lines.append(
                "EVIDENCE_%s: %s | %s | %s"
                % (field_name.upper(), candidate.value, candidate.source, candidate.confidence)
            )
    for conflict in record.conflicts:
        lines.append(f"CONFLICT: {conflict}")
    for observation in getattr(record, "observations", []):
        lines.append(f"OBSERVATION: {observation}")
    for field_name in RELATIONSHIP_FIELDS:
        if getattr(record, field_name, ""):
            lines.append(f"{field_name.upper()}: {getattr(record, field_name)}")
    lines.append("END_SHOW_METADATA")
    return [escape_structured_log_text(line) for line in lines]


def _format_show_metadata_log_entry(record: ShowMetadata, date_matches: List[Dict[str, str]], switches_line: str = "") -> str:
    return "\n".join(_format_show_metadata_log_lines(record, date_matches, switches_line=switches_line)) + "\n"


def _log_show_metadata(config, record: ShowMetadata, date_matches: List[Dict[str, str]], switches_line: str = "") -> None:
    for line in _format_show_metadata_log_lines(record, date_matches, switches_line=switches_line):
        config.logs.show_metadata("%s", line)
    config.logs.show_metadata("")



def _collect_tag_date_candidates(record: ShowMetadata) -> List[Dict[str, str]]:
    matches: List[Dict[str, str]] = []
    for sample in record.flac_tag_samples[:2]:
        raw = (sample.get("date") or "").strip()
        if not raw:
            continue
        for item in _find_date_matches(raw, allow_slash=True):
            result = {
                "raw": item["raw"],
                "normalized": item["normalized"],
                "part": f"DATE tag: {os.path.basename(sample.get('file', ''))}",
                "source": "tag",
            }
            for key in ("date_order", "needs_setlist_confirmation"):
                if item.get(key):
                    result[key] = item[key]
            matches.append(result)
    return matches



NONCOMPLIANT_BLANK_ARTIST_TAG_MARKERS = (
    "unknown",
    "track",
    "artiste inconnu",
    "artista desconocido",
    "interprete desconocido",
    "artista sconosciuto",
    "artista desconhecido",
    "unbekannter kunstler",
    "kunstler unbekannt",
    "onbekende artiest",
    # Standalone foreign-language unknown words that commonly follow
    # artist/artiste/artista/interprete/kunstler/artiest in generic tags.
    "inconnu",
    "inconnue",
    "inconnus",
    "inconnues",
    "desconocido",
    "desconocida",
    "desconocidos",
    "desconocidas",
    "sconosciuto",
    "sconosciuta",
    "sconosciuti",
    "sconosciute",
    "desconhecido",
    "desconhecida",
    "desconhecidos",
    "desconhecidas",
    "unbekannt",
    "unbekannte",
    "unbekannter",
    "onbekend",
    "onbekende",
    "ukjent",
)


def _contains_blankable_noncompliant_artist_tag(value: str, matcher: Optional[ArtistMatcher] = None) -> str:
    term = compact_ws(value)
    if term and _lookup_artist_detail(term, matcher)["status"] == "matched":
        return ""
    folded = standard_ascii_text(term).casefold()
    if folded and not any(ch.isalnum() for ch in folded):
        return "punctuation-only"
    for marker in NONCOMPLIANT_BLANK_ARTIST_TAG_MARKERS:
        if marker in folded:
            return marker
    return ""


def _blank_unusable_artist_tags_for_noncompliant(record: ShowMetadata, observations: Optional[List[str]] = None, matcher: Optional[ArtistMatcher] = None) -> None:
    """Blank unusable non-compliant artist-tag values before tag resolution.

    In non-compliant mode, tag-derived artist values containing generic
    unknown/track markers, including foreign-language unknown artist words,
    are treated as blank so they do not win over path-based artist detection. The metadata
    record is updated too, so meta logs show the ignored artist tag fields as
    blank. This rule is deliberately applied before the shared tag resolver
    and is not applied to compliant-mode extraction.
    """
    changed = False
    for sample in record.flac_tag_samples:
        for field_name, label in (("artist", "ARTIST"), ("albumartist", "ALBUMARTIST")):
            value = (sample.get(field_name) or "").strip()
            marker = _contains_blankable_noncompliant_artist_tag(value, matcher)
            if value and marker:
                sample[field_name] = ""
                changed = True
                if observations is not None:
                    observations.append(f"non-compliant {label} tag contains {marker}; treating tag value as blank: {value}")

    if changed:
        record.flac_tag_artist_values = _unique_preserve([
            compact_ws((sample.get("artist") or "").strip())
            for sample in record.flac_tag_samples
            if (sample.get("artist") or "").strip()
        ])
        record.flac_tag_albumartist_values = _unique_preserve([
            compact_ws((sample.get("albumartist") or "").strip())
            for sample in record.flac_tag_samples
            if (sample.get("albumartist") or "").strip()
        ])


def _obviously_nonartist_tag_reason(value: str, matcher: Optional[ArtistMatcher]) -> str:
    """Return a short reason when an unmatched tag is plainly not an artist.

    DB-backed names are never rejected here, so legitimate numeric artists can
    still resolve through the Artist DB.  This filter is only for unmatched
    garbage such as track numbers or date-like values.
    """
    term = compact_ws(value)
    if not term:
        return ""
    detail = _lookup_artist_detail(term, matcher)
    if detail["status"] == "matched":
        return ""
    if re.fullmatch(r"\d{1,4}", term):
        return "numeric-only"
    from tlo_rename_safety import invalid_artist_placeholder
    if invalid_artist_placeholder(term):
        return "recording/collection placeholder"
    dateish = re.fullmatch(
        r"(?i)(?:(?:19|20)\d{2}|(?:19|20)\d[x]|[x]{4})"
        r"(?:\s*[-_. /]\s*(?:\d{1,2}|x{1,2})){1,2}",
        term,
    )
    if dateish:
        return "date-like"
    for match in _find_date_matches(term, allow_slash=True):
        if not _clean_piece(term[: match["start"]]) and not _clean_piece(term[match["end"] :]):
            return "date-like"
    return ""


def _selected_artist_tag_candidate(
    record: ShowMetadata,
    matcher: Optional[ArtistMatcher] = None,
    observations: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """Return the first usable sampled ALBUMARTIST/ARTIST tag.

    Unmatched numeric/date-like values are skipped rather than monopolizing the
    two-sample tag search.  ALBUMARTIST wins over ARTIST *within tag evidence*,
    while tag evidence as a whole retains its existing low precedence behind
    stronger path/setlist artist identification.
    """
    artist_candidates: List[str] = []
    albumartist_candidates: List[str] = []
    for sample in record.flac_tag_samples[:2]:
        artist = compact_ws((sample.get("artist") or "").strip())
        albumartist = compact_ws((sample.get("albumartist") or "").strip())
        if artist and artist.casefold() not in {item.casefold() for item in artist_candidates}:
            artist_candidates.append(artist)
        if albumartist and albumartist.casefold() not in {item.casefold() for item in albumartist_candidates}:
            albumartist_candidates.append(albumartist)

    for source_label, values in (("flac_tag_albumartist", albumartist_candidates), ("flac_tag_artist", artist_candidates)):
        for term in values:
            reason = _obviously_nonartist_tag_reason(term, matcher)
            if reason:
                if observations is not None:
                    observations.append(f"non-compliant {source_label.replace('flac_tag_', '').upper()} tag is {reason}; ignoring as artist: {term}")
                continue
            return term, source_label
    return "", ""


def _resolve_artist_from_tags(record: ShowMetadata, matcher: Optional[ArtistMatcher], evidence: Dict[str, List[Candidate]], conflicts: List[str], observations: Optional[List[str]] = None, config=None, allow_unmatched: bool = True) -> str:
    """Resolve a show artist from music tags.

    DB-backed tag artists remain high-confidence evidence.  A tag value that
    does not resolve in the Artist DB is only a fallback in non-compliant
    metadata extraction: path and explicit setlist evidence must be allowed to
    identify the artist first.  ``allow_unmatched=True`` preserves the public
    helper's historical raw-tag fallback behavior for direct callers.
    """
    term, tag_source = _selected_artist_tag_candidate(record, matcher, observations)
    if not term:
        return ""

    artist_tag = next((compact_ws((sample.get("artist") or "").strip()) for sample in record.flac_tag_samples[:2] if (sample.get("artist") or "").strip()), "")
    albumartist_tag = next((compact_ws((sample.get("albumartist") or "").strip()) for sample in record.flac_tag_samples[:2] if (sample.get("albumartist") or "").strip()), "")
    if artist_tag and albumartist_tag and artist_tag.casefold() != albumartist_tag.casefold():
        if observations is not None:
            observations.append(f"tag ARTIST and ALBUMARTIST differ; considering usable ALBUMARTIST tags before ARTIST: {albumartist_tag}")

    lookup_term, stripped_qualifier = _split_terminal_performance_qualifier_from_artist(term)
    detail, apostrophe_fallback = _lookup_artist_detail_with_apostrophe_fallback(lookup_term, matcher)
    if detail["status"] == "matched":
        master = detail["masters"][0]
        artist_name = _artist_output_name(config, lookup_term, master)
        evidence.setdefault("artist", []).append(Candidate(artist_name, f"{tag_source}:{term}", 95))
        if stripped_qualifier and not record.qualifier:
            record.qualifier = stripped_qualifier
            evidence.setdefault("qualifier", []).append(
                Candidate(stripped_qualifier, f"{tag_source}_terminal_qualifier:{term}", 70)
            )
        if observations is not None and stripped_qualifier:
            observations.append(
                f"terminal performance qualifier removed from tag artist before Artist DB lookup: {term} -> {lookup_term}"
            )
        if observations is not None and apostrophe_fallback:
            observations.append(
                f"unique apostrophe-insensitive Artist DB match accepted for tag artist: {lookup_term} -> {master}"
            )
        return artist_name

    if not allow_unmatched:
        if observations is not None:
            if detail["status"] == "collision":
                observations.append(_collision_note(f"tag artist query collision; deferring raw tag artist while path/setlist evidence is checked: {term}", detail["masters"]))
            else:
                observations.append(f"tag artist not found in DB; deferring raw tag artist while path/setlist evidence is checked: {term}")
        return ""

    if detail["status"] == "collision" and observations is not None:
        observations.append(_collision_note(f"tag artist query collision; using raw tag artist: {term}", detail["masters"]))
    elif observations is not None:
        observations.append(f"tag artist not found in DB; using raw tag artist: {term}")

    evidence.setdefault("artist", []).append(Candidate(term, f"{tag_source}_unmatched:{term}", 45))
    return term



def _collect_pattern_matches_from_parts(parts: Sequence[Tuple[str, str]], artist_matcher: Optional[ArtistMatcher] = None) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    required_matches: List[Dict[str, str]] = []
    optional_matches: List[Dict[str, str]] = []
    for part_text, part_path in parts:
        required = _string_date_matches(part_text, allow_string2=False, artist_matcher=artist_matcher)
        if required:
            for match in required:
                item = dict(match)
                item["part"] = part_text
                item["part_path"] = part_path
                required_matches.append(item)
        else:
            optional = _string_date_matches(part_text, allow_string2=True, artist_matcher=artist_matcher)
            for match in optional:
                item = dict(match)
                item["part"] = part_text
                item["part_path"] = part_path
                optional_matches.append(item)
    return required_matches, optional_matches


def _collect_pattern_matches(main_dir_path: str, artist_matcher: Optional[ArtistMatcher] = None) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    return _collect_pattern_matches_from_parts(_candidate_path_parts(main_dir_path), artist_matcher)


def _collect_pattern_matches_for_group(group: dict, artist_matcher: Optional[ArtistMatcher] = None) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """Collect path pattern matches plus preserved aggregate-name hints.

    Volume-style aggregation can make the shared parent the logical group path.
    When all volume siblings share the same stripped base, preserve that base as
    a metadata hint so a name like "Artist Date Venue City ST (Volume 1)" can
    still provide Artist/Date/Venue/Location after the folders are grouped.
    """
    parts = _candidate_path_parts(group.get("main_dir_path", ""))
    root = group.get("search_root")
    if root:
        parts = [(part, path) for part, path in parts if _physical_path_is_same_or_under(path, root)]
    required_matches, optional_matches = _collect_pattern_matches_from_parts(parts, artist_matcher)
    hint = compact_ws(group.get("aggregate_release_base", ""))
    if not hint:
        return required_matches, optional_matches
    cleaned = _clean_piece(_strip_trailing_parenthetical_items(hint))
    if not cleaned or _is_wrapper(cleaned):
        return required_matches, optional_matches
    existing_keys = {(m.get("part", "").casefold(), m.get("date_norm", ""), m.get("string2", "").casefold()) for m in required_matches + optional_matches}
    hint_required, hint_optional = _collect_pattern_matches_from_parts([(cleaned, f"{os.path.normpath(group.get('main_dir_path', ''))}::{cleaned}")], artist_matcher)
    for match in hint_required:
        key = (match.get("part", "").casefold(), match.get("date_norm", ""), match.get("string2", "").casefold())
        if key not in existing_keys:
            required_matches.append(match)
            existing_keys.add(key)
    for match in hint_optional:
        key = (match.get("part", "").casefold(), match.get("date_norm", ""), match.get("string2", "").casefold())
        if key not in existing_keys:
            optional_matches.append(match)
            existing_keys.add(key)
    return required_matches, optional_matches




def _pattern_matches_have_abbreviation_candidate(pattern_matches: List[Dict[str, str]]) -> bool:
    return any(bool(match.get("abbr_candidate")) for match in pattern_matches)


def _abbreviation_pattern_matches(pattern_matches: Sequence[Dict[str, str]]) -> List[Dict[str, str]]:
    """Return weak no-space-date artist-prefix matches.

    Short all-upper/all-lower String1 tokens such as ``gd`` in
    ``gd1977-05-08...`` are useful clues, but they are also common music-file
    naming abbreviations.  They must not outrank a full artist name found in
    the path, setlist metadata/filename, or usable audio tags.
    """
    return [match for match in pattern_matches if bool(match.get("abbr_candidate"))]


def _non_abbreviation_pattern_matches(pattern_matches: Sequence[Dict[str, str]]) -> List[Dict[str, str]]:
    return [match for match in pattern_matches if not bool(match.get("abbr_candidate"))]


def _abbreviation_pattern_paths(pattern_matches: Sequence[Dict[str, str]]) -> set:
    return {
        match.get("part_path", "")
        for match in pattern_matches
        if match.get("abbr_candidate") and match.get("part_path")
    }


def _resolve_artist_from_path_before_abbreviation(
    group: dict,
    pattern_matches: List[Dict[str, str]],
    matcher: Optional[ArtistMatcher],
    evidence: Dict[str, List[Candidate]],
    conflicts: List[str],
    config=None,
) -> str:
    """For artist-no-space-date cases, prefer a DB-backed artist elsewhere in path.

    A String1Date pattern can make String1 look like an abbreviation. Before
    resolving that short String1 as an abbreviation, non-compliant mode should
    scan the other path components for a normal DB-backed artist. The matched
    String1Date component is excluded so that the abbreviation itself is not
    counted as the path artist.
    """
    exclude_paths = {
        match.get("part_path", "")
        for match in pattern_matches
        if match.get("abbr_candidate") and match.get("part_path")
    }
    return _resolve_artist_from_subdirs(
        group,
        matcher,
        evidence,
        conflicts,
        pattern_artist="",
        exclude_part_paths=exclude_paths,
        source_label="path_artist_before_abbreviation",
        config=config,
    )

def _resolve_artist_from_pattern_matches(
    pattern_matches: List[Dict[str, str]],
    matcher: Optional[ArtistMatcher],
    evidence: Dict[str, List[Candidate]],
    conflicts: List[str],
    config=None,
    *,
    abbreviation_last_resort: bool = False,
) -> Tuple[str, List[Dict[str, object]]]:
    lookups: List[Dict[str, object]] = []
    if not pattern_matches:
        return "", lookups

    for match in pattern_matches:
        term = _choose_lookup_text(match)
        detail = _lookup_artist_detail(term, matcher)
        lookups.append({
            "match": match,
            "term": term,
            "status": detail["status"],
            "masters": list(detail["masters"]),
            "aliases": detail["aliases"],
        })

    if len(pattern_matches) == 1:
        row = lookups[0]
        if row["status"] == "matched" and row["masters"]:
            master = row["masters"][0]
            raw_artist = row["match"].get("string1", "") or row["term"]
            artist_name = _artist_output_name(config, raw_artist, master)
            if abbreviation_last_resort:
                evidence.setdefault("artist", []).append(Candidate(artist_name, f"path_pattern_abbreviation_last_resort:{row['term']}", 35))
            else:
                evidence.setdefault("artist", []).append(Candidate(artist_name, f"path pattern:{row['term']}", 70))
            return artist_name, lookups
        if row["status"] == "collision":
            conflicts.append(_collision_note(f"artist query collision for String1: {row['term']}", row["masters"]))
        return "", lookups

    matched_masters = [row["masters"][0] for row in lookups if row["status"] == "matched" and row["masters"]]
    if any(row["status"] == "collision" for row in lookups):
        collision_names: List[str] = []
        for row in lookups:
            if row["status"] == "collision":
                collision_names.extend(row["masters"])
        conflicts.append(_collision_note("artist query collision across path pattern matches", collision_names))
        return "", lookups

    unique_masters = _unique_preserve(matched_masters)
    if len(unique_masters) == 1:
        master = unique_masters[0]
        raw_artist = next((row["match"].get("string1", "") for row in lookups if row["status"] == "matched" and row["masters"] and row["masters"][0] == master), master)
        artist_name = _artist_output_name(config, raw_artist, master)
        source = "path_pattern_abbreviation_last_resort_consensus" if abbreviation_last_resort else "path_pattern_consensus"
        confidence = 37 if abbreviation_last_resort else 72
        evidence.setdefault("artist", []).append(Candidate(artist_name, source, confidence))
        return artist_name, lookups
    if len(unique_masters) > 1:
        conflicts.append(_collision_note("artist conflict across path pattern matches", unique_masters))
    return "", lookups



def _reverse_last_first_artist_component(text: str) -> str:
    """Return ``First Last`` for a simple ``Last, First`` path component."""
    value = compact_ws(text)
    if value.count(",") != 1:
        return ""
    last, first = [compact_ws(item) for item in value.split(",", 1)]
    if not last or not first:
        return ""
    return compact_ws(f"{first} {last}")


def _path_artist_hit_is_location_tail(part: str, matched_text: str) -> bool:
    """Return True when a partial DB artist hit is parsed venue/location text.

    Build 414 prevents generic path artist scanning from turning location text
    such as ``Washington, DC`` into artist ``Washington``.  Build 425 extends
    the same protection to the parsed String2 tail of a date-bearing folder, so
    artist ``Attic`` inside venue ``Eddie's Attic`` is not selected.  Exact
    whole-path artist matches remain eligible.
    """
    raw = compact_ws(part)
    phrase = compact_ws(matched_text)
    if not raw or not phrase or normalized_compare_value(raw) == normalized_compare_value(phrase):
        return False

    candidate_tails: List[str] = []
    date_matches = _find_date_matches(raw, allow_slash=True)
    if date_matches:
        for date_match in date_matches:
            tail = _clean_piece(raw[int(date_match.get("end", 0) or 0):])
            if tail:
                candidate_tails.append(tail)
    else:
        candidate_tails.append(raw)

    phrase_norm = _letters_only_compare(phrase)
    if not phrase_norm:
        return False
    for tail in candidate_tails:
        try:
            venue, city, region, country, _parenthetical = _parse_string2(
                tail,
                allow_lowercase_region_codes=_is_consistently_lowercase_path_fragment(tail),
            )
        except Exception:
            continue
        for metadata_value in (venue, city, region, country):
            value_norm = _letters_only_compare(metadata_value)
            if value_norm and phrase_norm in value_norm:
                return True
    return False


def _db_backed_artist_hits_for_path_part(
    part: str, matcher: Optional[ArtistMatcher]
) -> Tuple[List[Tuple[str, str]], List[str]]:
    """Return DB-backed artist hits from one path component.

    Exact whole-component matching remains first.  If it misses, try a simple
    Last, First reversal, then search the component for the longest DB-backed
    artist phrase.  The latter recognizes names embedded in descriptive show
    folders without making arbitrary raw substrings into artists.
    """
    if matcher is None:
        return [], []
    hits: List[Tuple[str, str]] = []
    collisions: List[str] = []
    seen = set()

    def add_lookup(term: str, source_text: str) -> bool:
        detail = _lookup_artist_detail(term, matcher)
        if detail["status"] == "collision":
            collisions.extend(detail["masters"])
            return False
        if detail["status"] == "matched" and detail["masters"]:
            master = detail["masters"][0]
            key = (master.casefold(), source_text.casefold())
            if key not in seen:
                seen.add(key)
                hits.append((master, source_text))
            return True
        return False

    if add_lookup(part, part):
        return hits, collisions

    reversed_name = _reverse_last_first_artist_component(part)
    if reversed_name and add_lookup(reversed_name, reversed_name):
        return hits, collisions

    # Build 620: when an etree-style folder starts with a short unseparated
    # artist/date prefix ("who1974-06-14.flac16 ..."), the remainder is a
    # description, source, venue, and location -- not a second artist search
    # space.  Preserve a real, DB-backed short prefix (including conflicts
    # with an incompatible parent artist), but never let "New York", "Love",
    # "Marcus", etc. embedded after the date become competing performers.
    # Other dated structures retain the normal artist-scanning behavior.
    abbreviation_dates = [
        match for match in _find_date_matches(part)
        if _is_complete_normalized_date(match["normalized"])
        and _is_abbreviation_candidate(part, int(match["start"]), part[: int(match["start"])])
    ]
    if abbreviation_dates and len({(m["start"], m["end"]) for m in abbreviation_dates}) == 1:
        leading = compact_ws(part[: int(abbreviation_dates[0]["start"])])
        add_lookup(leading, leading)
        return hits, _unique_preserve(collisions)

    for master, phrase in match_line_to_artists(part, matcher):
        cleaned_phrase = compact_ws(phrase)
        if _path_artist_hit_is_location_tail(part, cleaned_phrase):
            continue
        key = (master.casefold(), cleaned_phrase.casefold())
        if key not in seen:
            seen.add(key)
            hits.append((master, cleaned_phrase))
    return hits, _unique_preserve(collisions)


def _one_word_setlist_filename_artist_has_strong_structure(remainder: str) -> bool:
    """Return True when a one-word artist is followed by strong filename structure.

    A date counts only when it is the first substantive component after the
    artist; ordinary filename separators may sit between the artist and date.
    This prevents title-like names such as ``Two Gentlemen 1979-10-05`` from
    promoting the DB artist ``Two`` merely because a date appears later.
    """
    remainder = str(remainder or "")
    for date_match in _find_date_matches(remainder, allow_slash=True):
        if not remainder[: int(date_match.get("start", 0) or 0)].strip(" ._-"):
            return True
    # Delimited forms such as ``Prince - Purple Rain Tour`` remain explicit
    # enough to support established setlist filename conventions.
    return bool(re.match(r"^\s*[-_.]\s*\S", remainder))


def _setlist_filename_artist_match_is_credible(stem: str, phrase: str) -> bool:
    """Return whether a partial setlist-filename artist hit is credible.

    Multi-word DB matches retain the historical behavior. A single-word artist
    embedded in a longer filename is accepted only when the whole filename is
    that artist or the leading artist component is followed by strong structure.
    """
    stem_clean = compact_ws(stem or "").strip()
    phrase_clean = compact_ws(phrase or "").strip()
    if not stem_clean or not phrase_clean:
        return False
    phrase_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9'&.+-]*", phrase_clean)
    if len(phrase_tokens) != 1:
        return True
    if _clean_piece(stem_clean).casefold() == _clean_piece(phrase_clean).casefold():
        return True

    leading = re.match(rf"^\s*{re.escape(phrase_clean)}(?=$|[\s._-])", stem_clean, re.I)
    if not leading:
        return False
    return _one_word_setlist_filename_artist_has_strong_structure(stem_clean[leading.end():])


def _resolve_artist_from_setlist_filename(
    record: ShowMetadata,
    matcher: Optional[ArtistMatcher],
    evidence: Dict[str, List[Candidate]],
    observations: List[str],
    config=None,
) -> str:
    """Use a DB-backed artist embedded in the selected setlist filename.

    This is lower-priority than path and explicit setlist-header metadata, but
    higher-priority than an unmatched raw audio ARTIST tag.
    """
    if not record.setlist_file or matcher is None:
        return ""
    stem = _clean_piece(_strip_multi_extension(os.path.basename(record.setlist_file)))
    if not stem:
        return ""
    matches = [
        (master, phrase)
        for master, phrase in match_line_to_artists(stem, matcher)
        if _setlist_filename_artist_match_is_credible(stem, phrase)
    ]
    masters = _unique_preserve([master for master, _phrase in matches])
    if len(masters) != 1:
        if len(masters) > 1:
            observations.append(_collision_note(f"setlist filename artist match ambiguous: {os.path.basename(record.setlist_file)}", masters))
        return ""
    master = masters[0]
    phrase = next((phrase for candidate_master, phrase in matches if candidate_master == master), master)
    artist_name = _artist_output_name(config, phrase, master)
    evidence.setdefault("artist", []).append(Candidate(artist_name, f"setlist_filename:{phrase}", 58))
    observations.append(f"DB-backed artist identified from selected setlist filename: {phrase}")
    return artist_name


def _resolve_artist_from_subdirs(
    group: dict,
    matcher: Optional[ArtistMatcher],
    evidence: Dict[str, List[Candidate]],
    conflicts: List[str],
    pattern_artist: str = "",
    exclude_part_paths: Optional[set] = None,
    source_label: str = "subdirectory",
    config=None,
) -> str:
    hits: List[Tuple[str, str]] = []
    exclude_norm = {os.path.normcase(os.path.normpath(path)) for path in (exclude_part_paths or set()) if path}
    seen = set()
    # Path components are ordered nearest-to-farthest from the audio folder.
    # A distant two-character directory (e.g. /xx/ used as a storage bucket)
    # can coincidentally be an actual Artist DB name.  It must not conflict
    # with an *earlier, exact whole-component* artist directory such as
    # /Weather Report/.  A short artist in the show directory or without a
    # closer full artist directory remains eligible, and longer incompatible
    # artist directories retain the existing conflict guard.
    closer_exact_artist = False
    for part, _part_path in _eligible_artist_path_parts(group):
        if _part_path and os.path.normcase(os.path.normpath(_part_path)) in exclude_norm:
            continue
        part_hits, collision_masters = _db_backed_artist_hits_for_path_part(part, matcher)
        exact_hits = [
            (master, matched_text) for master, matched_text in part_hits
            if normalized_compare_value(part) == normalized_compare_value(matched_text)
        ]
        if closer_exact_artist and len(_letters_only_compare(part)) <= 2 and exact_hits:
            # Do not suppress a collision in the same component or an explicit
            # short artist closer than a stronger directory.
            continue
        if collision_masters:
            conflicts.append(_collision_note(f"artist query collision for {source_label}: {part}", collision_masters))
        for master, matched_text in part_hits:
            key = (master.casefold(), matched_text.casefold())
            if key not in seen:
                seen.add(key)
                hits.append((master, matched_text))
        if any(_normalized_length(master) >= 4 for master, _matched in exact_hits):
            closer_exact_artist = True

    if not hits:
        return pattern_artist

    chosen_master = ""
    chosen_source = ""
    incompatible: List[str] = []

    for master, source_part in sorted(hits, key=lambda item: (-_normalized_length(item[0]), -len(item[1]), item[0].casefold(), item[1].casefold())):
        if pattern_artist and not _has_subset_relationship(master, pattern_artist):
            incompatible.append(master)
            continue
        if not chosen_master:
            chosen_master = master
            chosen_source = source_part
            continue
        if _has_subset_relationship(chosen_master, master):
            if _normalized_length(master) > _normalized_length(chosen_master):
                chosen_master = master
                chosen_source = source_part
            continue
        if _has_subset_relationship(master, chosen_master):
            continue
        incompatible.extend([chosen_master, master])

    if incompatible:
        if pattern_artist:
            conflicts.append(_collision_note(f"artist conflict between pattern artist and {source_label} artist", [pattern_artist] + incompatible))
        else:
            conflicts.append(_collision_note(f"artist conflict across {source_label} matches", incompatible))
        return ""

    if chosen_master:
        artist_name = _artist_output_name(config, chosen_source, chosen_master)
        evidence.setdefault("artist", []).append(Candidate(artist_name, f"{source_label}:{chosen_source}", 60 if not pattern_artist else 62))
        return artist_name
    return pattern_artist



def _collect_path_date_matches(group: dict, artist_matcher: Optional[ArtistMatcher] = None) -> List[Dict[str, str]]:
    matches: List[Dict[str, str]] = []
    for part, part_path in _all_clean_path_parts(group["main_dir_path"]):
        for date_match in _find_date_matches(part, artist_matcher=artist_matcher):
            result = {
                "raw": date_match["raw"],
                "normalized": date_match["normalized"],
                "part": part,
                "part_path": part_path,
                "source": "path",
            }
            for key in ("date_order", "needs_setlist_confirmation"):
                if date_match.get(key):
                    result[key] = date_match[key]
            matches.append(result)
    return matches



def _collect_filename_date_matches(group: dict) -> List[Dict[str, str]]:
    matches: List[Dict[str, str]] = []
    for music_file in _iter_group_media_files(group):
        name = _clean_piece(_strip_multi_extension(os.path.basename(music_file)))
        for date_match in _find_date_matches(name):
            result = {
                "raw": date_match["raw"],
                "normalized": _normalize_filename_date(date_match["normalized"]),
                "part": name,
                "part_path": music_file,
                "source": "filename",
            }
            for key in ("date_order", "needs_setlist_confirmation"):
                if date_match.get(key):
                    result[key] = date_match[key]
            matches.append(result)
    return matches




_SETLIST_AIRDATE_SPLIT_RE = re.compile(r"(?i)\bair\s*date\b\s*[:=-]?.*$")
_SETLIST_BROADCAST_LABEL_RE = re.compile(r"(?i)\b(?:air\s*date|aired|broadcast(?:\s*date)?|simulcast|telecast)\b")
_SETLIST_COLLECTION_RANGE_CLUE_RE = re.compile(
    r"(?i)\b(?:collection|series|archive|archives|complete\s+run|from\s+(?:19|20)?\d{2}\s*[-_]\s*(?:\d{2}|(?:19|20)\d{2})|between)\b"
)


def _setlist_date_specificity_weight(normalized: str) -> int:
    if _is_complete_normalized_date(normalized):
        return 30
    if _is_normalized_year_range(normalized):
        return 5
    return _date_specificity(normalized) * 8


def _setlist_line_date_fragments(line: str) -> List[Tuple[str, int, str]]:
    """Return text fragments to scan for setlist date fallback, with scores.

    Explicit metadata lines are trusted before prose filtering.  For ``VENUE:``
    values, scan only the performance-side text before labels such as
    ``Air date:`` so a performance date embedded after the city outranks the
    later broadcast date.  Paragraph prose remains low confidence and will not
    beat explicit metadata or short header lines.
    """
    raw = compact_ws(str(line or "").strip())
    if not raw:
        return []
    if re.match(r"(?i)^\s*(?:source|lineage|transfer(?:red)?|master(?:ed|ing)|remaster(?:ed|ing)|uploaded|posted|seeded|reseeded|traders'?\s*den|dime(?:adozen)?|taped by|recorded by)\b", raw):
        return []
    if re.fullmatch(r"(?:18|19|20)\d{2}", raw):
        return [(raw + "-xx-xx", 96, "standalone_performance_year")]
    if re.fullmatch(r"(?:18|19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}", raw):
        return [(raw, 100, "standalone_performance_date")]
    matched = explicit_metadata_match(raw)
    if matched:
        key, value = matched
        value = compact_ws(value)
        before_airdate = _SETLIST_AIRDATE_SPLIT_RE.sub("", value).strip(" ,;.-")
        fragments: List[Tuple[str, int, str]] = []
        if key == "date":
            fragments.append((value, 110, "explicit_date"))
        elif key == "venue":
            if before_airdate:
                fragments.append((before_airdate, 105, "explicit_venue_performance_side"))
            # Do not scan the air-date/broadcast tail as performance evidence.
        elif key in {"location", "loc", "city", "state", "region", "province", "country", "place"}:
            if before_airdate:
                fragments.append((before_airdate, 80, f"explicit_{key}"))
        elif before_airdate:
            fragments.append((before_airdate, 70, f"explicit_{key}"))
        return [(frag, score, kind) for frag, score, kind in fragments if frag]

    if _SETLIST_BROADCAST_LABEL_RE.search(raw):
        raw = _SETLIST_AIRDATE_SPLIT_RE.sub("", raw).strip(" ,;.-")
        if not raw:
            return []

    if looks_like_sentence_prose_line(raw):
        score = 12 if _SETLIST_COLLECTION_RANGE_CLUE_RE.search(raw) else 5
        return [(raw, score, "prose_collection_or_commentary")]

    if _SETLIST_COLLECTION_RANGE_CLUE_RE.search(raw):
        return [(raw, 20, "collection_range_clue")]

    return [(raw, 70, "header_like")]


def _ranked_setlist_date_matches(header_lines: Sequence[str]) -> List[Dict[str, str]]:
    ranked: List[Tuple[int, int, int, int, Dict[str, str]]] = []
    serial = 0
    for line_index, line in enumerate(header_lines):
        for fragment, base_score, kind in _setlist_line_date_fragments(line):
            for match in _find_date_matches(fragment, allow_slash=True):
                normalized = match.get("normalized", "")
                if not normalized:
                    continue
                item = dict(match)
                item["line_index"] = str(line_index)
                item["setlist_date_context"] = kind
                item["setlist_date_score"] = str(base_score)
                score = base_score + _setlist_date_specificity_weight(normalized)
                # Collection/prose ranges are clues, not performance dates.  Keep
                # them available only after explicit/header evidence fails.
                if kind in {"prose_collection_or_commentary", "collection_range_clue"} and _is_normalized_year_range(normalized):
                    score -= 8
                ranked.append((score, -line_index, -int(match.get("start", 0)), -serial, item))
                serial += 1
    ranked.sort(reverse=True)
    return [item for _score, _line_neg, _start_neg, _serial_neg, item in ranked]

def _read_text_for_date_fallback(path_name: str) -> str:
    """Read descriptor/date-fallback text through the shared bounded reader."""
    text = read_text_file_full(path_name)
    return text.replace("\r\n", "\n").replace("\r", "\n") if text else ""


def _setlist_content_lines_for_date(text: str, limit: int = 80) -> List[str]:
    """Return setlist lines eligible for date fallback scanning.

    Setlist-file date fallback must be bounded to the same metadata header
    window used for venue/location extraction.  Stop at the first true
    track-list line or checksum/hash/log section so song titles, lineage,
    verification logs, and hashes cannot provide date evidence.
    """
    lines: List[str] = []
    for raw in (text or "").splitlines():
        line = compact_ws(raw.strip("\ufeff"))
        if not line:
            continue
        if line.startswith("--------- End of "):
            continue
        if is_setlist_metadata_scan_boundary(line):
            break
        lines.append(line)
        if len(lines) >= limit:
            break
    return lines


def _collect_setlist_date_matches(group: dict) -> List[Dict[str, str]]:
    """Return the best setlist-text date candidate per unique setlist file.

    Explicit metadata/header evidence is scored higher than prose paragraphs.
    This lets lines such as ``VENUE: ... 23/12/72; Air date: ...`` supply the
    performance date while broad prose such as ``from 1972-75`` remains only a
    low-confidence collection/range clue.
    """
    paths = _unique_preserve([group.get("setlist_file", "")] + list(group.get("setlist_files", []) or []))
    matches: List[Dict[str, str]] = []
    for setlist_path in paths:
        if not setlist_path or not os.path.isfile(setlist_path):
            continue
        text = _read_text_for_date_fallback(setlist_path)
        if not text:
            continue
        header_lines = _setlist_content_lines_for_date(text, limit=80)
        ranked_matches = _ranked_setlist_date_matches(header_lines)
        if not ranked_matches:
            header_text = "\n".join(line for line in header_lines if _setlist_line_date_fragments(line))
            if "," in header_text:
                ranked_matches = _ranked_setlist_date_matches([header_text.replace(",", " ")])
        if not ranked_matches:
            continue
        chosen = ranked_matches[0]
        basename = os.path.basename(setlist_path)
        result = {
            "raw": chosen.get("raw", ""),
            "normalized": chosen.get("normalized", ""),
            "part": basename,
            "part_path": setlist_path,
            "source": f"setlist_file:{basename}:{chosen.get('setlist_date_context', 'date')}",
        }
        for key in ("date_order", "needs_setlist_confirmation", "setlist_date_context", "setlist_date_score"):
            if chosen.get(key):
                result[key] = chosen[key]
        matches.append(result)
    return matches


def _setlist_collection_clue_near_beginning(group: dict) -> bool:
    """Return True when a selected setlist starts like a collection/range file."""
    paths = _unique_preserve([group.get("setlist_file", "")] + list(group.get("setlist_files", []) or []))
    for setlist_path in paths:
        if not setlist_path or not os.path.isfile(setlist_path):
            continue
        text = _read_text_for_date_fallback(setlist_path)
        if not text:
            continue
        header_text = "\n".join(_setlist_content_lines_for_date(text, limit=40))
        if re.search(r"(?i)\bcollection\b", header_text):
            return True
    return False


def _is_normalized_year_range(normalized: str) -> bool:
    return bool(re.fullmatch(r"(?:19|20)\d{2}-(?:19|20)\d{2}", normalized or ""))


def _normalized_year_range_bounds(normalized: str) -> Tuple[int, int]:
    if not _is_normalized_year_range(normalized):
        return (0, 0)
    left, right = normalized.split("-", 1)
    return int(left), int(right)


def _date_specificity(normalized: str) -> int:
    if _is_normalized_year_range(normalized):
        return 1
    parts = (normalized or "").split("-")
    if len(parts) != 3:
        return 0
    score = 0
    for part in parts:
        if part and part.isdigit() and "x" not in part.lower():
            score += 1
    return score

def _is_complete_normalized_date(normalized: str) -> bool:
    return _date_specificity(normalized) == 3


def _dates_compatible(left: str, right: str) -> bool:
    if _is_normalized_year_range(left) or _is_normalized_year_range(right):
        if _is_normalized_year_range(left) and _is_normalized_year_range(right):
            return left == right
        range_value = left if _is_normalized_year_range(left) else right
        date_value = right if range_value == left else left
        parts = (date_value or "").split("-")
        if len(parts) != 3 or not parts[0].isdigit():
            return False
        start_year, end_year = _normalized_year_range_bounds(range_value)
        return start_year <= int(parts[0]) <= end_year
    left_parts = (left or "").split("-")
    right_parts = (right or "").split("-")
    if len(left_parts) != 3 or len(right_parts) != 3:
        return False
    for a, b in zip(left_parts, right_parts):
        a_known = a.isdigit() and "x" not in a.lower()
        b_known = b.isdigit() and "x" not in b.lower()
        if a_known and b_known and a != b:
            return False
    return True

def _most_specific_compatible_date(left: str, right: str) -> str:
    if _date_specificity(right) > _date_specificity(left):
        return right
    return left


def _filtered_preferred_date_candidates(candidates: Sequence[Dict[str, str]]) -> List[Dict[str, str]]:
    filtered = [dict(candidate) for candidate in candidates if candidate.get("normalized")]
    if not filtered:
        return []
    best_specificity = max(_date_specificity(candidate["normalized"]) for candidate in filtered)
    if best_specificity >= 3:
        # A complete date is more reliable than partial path noise such as
        # November2020. If all complete candidates agree, ignore less-specific
        # candidates even if the less-specific value appears in the path too.
        complete = [candidate for candidate in filtered if _is_complete_normalized_date(candidate["normalized"])]
        unique_complete = _unique_preserve([candidate["normalized"] for candidate in complete])
        if len(unique_complete) == 1:
            return complete
    return filtered


def _resolve_date_from_candidates(candidates: Sequence[Dict[str, str]], evidence: Dict[str, List[Candidate]], conflicts: List[str], conflict_label: str) -> Tuple[str, List[Dict[str, str]]]:
    filtered = _filtered_preferred_date_candidates(candidates)
    if not filtered:
        return "", []
    unique_values = _unique_preserve([candidate["normalized"] for candidate in filtered])
    if len(unique_values) == 1:
        normalized = unique_values[0]
        source = filtered[0].get("source", "date")
        evidence.setdefault("date", []).append(Candidate(normalized, source, 65))
        return normalized, filtered
    conflicts.append(conflict_label)
    return "", filtered


def _resolve_date_from_candidates_with_setlist_validation(
    group: dict,
    candidates: Sequence[Dict[str, str]],
    evidence: Dict[str, List[Candidate]],
    conflicts: List[str],
    conflict_label: str,
    observations: List[str],
) -> Tuple[str, List[Dict[str, str]]]:
    filtered_initial = _filtered_preferred_date_candidates(candidates)
    confirmation_needed = [
        candidate for candidate in filtered_initial
        if candidate.get("needs_setlist_confirmation") and str(candidate.get("source", "")).startswith(("path", "filename"))
    ]
    range_only = filtered_initial and all(_is_normalized_year_range(candidate.get("normalized", "")) for candidate in filtered_initial)
    if range_only:
        setlist_matches = _collect_setlist_date_matches(group)
        compatible_complete_hits: List[Tuple[int, str, Dict[str, str], str]] = []
        for candidate in filtered_initial:
            candidate_range = candidate.get("normalized", "")
            for setlist_match in setlist_matches:
                setlist_date = setlist_match.get("normalized", "")
                if not (_is_complete_normalized_date(setlist_date) and _dates_compatible(candidate_range, setlist_date)):
                    continue
                confidence = int(str(setlist_match.get("setlist_date_score", "0") or "0"))
                compatible_complete_hits.append((confidence, setlist_date, setlist_match, candidate_range))
        unique_complete = _unique_preserve([hit[1] for hit in compatible_complete_hits])
        if len(unique_complete) == 1:
            compatible_complete_hits.sort(key=lambda item: (-item[0], item[1], item[2].get("source", "")))
            _confidence, chosen_date, chosen_setlist, candidate_range = compatible_complete_hits[0]
            evidence.setdefault("date", []).append(Candidate(chosen_date, f"setlist_validation:{chosen_setlist.get('source', 'setlist_file')}", 82))
            observations.append(
                "complete selected-setlist date overrides path/range clue: "
                f"{chosen_setlist.get('raw', chosen_date)} is within {candidate_range}; using {chosen_date}"
            )
            return chosen_date, filtered_initial + setlist_matches
        if len(unique_complete) > 1:
            observations.append("selected setlist contains multiple complete dates compatible with the path/range clue")

    if confirmation_needed:
        setlist_matches = _collect_setlist_date_matches(group)
        validation_hits: List[Tuple[int, str, Dict[str, str], str]] = []
        for candidate in confirmation_needed:
            candidate_date = candidate.get("normalized", "")
            for setlist_match in setlist_matches:
                setlist_date = setlist_match.get("normalized", "")
                if candidate_date and setlist_date and _dates_compatible(candidate_date, setlist_date):
                    chosen = _most_specific_compatible_date(candidate_date, setlist_date)
                    validation_hits.append((_date_specificity(chosen), chosen, setlist_match, candidate_date))
        if validation_hits:
            validation_hits.sort(key=lambda item: (-item[0], item[1], item[2].get("source", "")))
            chosen_date = validation_hits[0][1]
            chosen_setlist = validation_hits[0][2]
            evidence.setdefault("date", []).append(Candidate(chosen_date, f"setlist_validation:{chosen_setlist.get('source', 'setlist_file')}", 78))
            observations.append(
                "European-style path date confirmed from selected setlist contents: "
                f"{chosen_setlist.get('raw', chosen_date)} validates {validation_hits[0][3]}; using {chosen_date}"
            )
            return chosen_date, filtered_initial + setlist_matches
        range_candidates = [candidate for candidate in filtered_initial if _is_normalized_year_range(candidate.get("normalized", ""))]
        if range_candidates and _setlist_collection_clue_near_beginning(group):
            chosen_range = sorted(candidate["normalized"] for candidate in range_candidates)[0]
            evidence.setdefault("date", []).append(Candidate(chosen_range, "setlist_collection_clue", 72))
            observations.append(
                "European-style path date was not confirmed; selected setlist begins like a collection, so using range "
                f"{chosen_range}"
            )
            return chosen_range, filtered_initial + setlist_matches
        observations.append("European-style path date found but not confirmed by selected setlist contents")
        return "", filtered_initial + setlist_matches

    before_conflicts = len(conflicts)
    normalized, matches = _resolve_date_from_candidates(candidates, evidence, conflicts, conflict_label)
    if normalized or len(conflicts) == before_conflicts:
        return normalized, matches

    setlist_matches = _collect_setlist_date_matches(group)
    if not setlist_matches:
        # Two readings of a single compact trading-folder date are not two
        # independent performance dates. With no setlist date, allow only
        # agreeing four-digit-year track names with the SAME leading prefix
        # to settle that ambiguity. Never override a conflicting setlist.
        prefix = shorthand_artist_prefix(group.get("main_dir_name", ""))
        values = {item.get("normalized", "") for item in matches}
        origins = {(item.get("part_path", ""), item.get("raw", "")) for item in matches}
        if (prefix and len(values) > 1 and len(origins) == 1
                and all(item.get("source") == "path_pattern" for item in matches)
                and all(_is_complete_normalized_date(value) for value in values)):
            origin, raw = next(iter(origins))
            if (os.path.normcase(origin) == os.path.normcase(group.get("main_dir_path", ""))
                    and re.fullmatch(r"\d{2}-\d{2}-\d{2}", raw)):
                pattern = re.compile(
                    rf"^{re.escape(prefix)}((?:18|19|20)\d{{2}}-\d{{2}}-\d{{2}})"
                    r"(?:d\d+t\d+|t\d+|[-_ .]\d+)?$", re.I
                )
                filenames = []
                for filename in _iter_group_media_files(group):
                    hit = pattern.fullmatch(os.path.splitext(os.path.basename(filename))[0])
                    if hit:
                        if not _is_exact_yyyy_mm_dd_date(hit.group(1)):
                            continue
                        filenames.append({"raw": hit.group(1), "normalized": hit.group(1),
                                          "part": os.path.basename(filename), "part_path": filename,
                                          "source": "filename_shorthand_date_validation"})
                dates = {item["normalized"] for item in filenames}
                if len({item["part"].casefold() for item in filenames}) >= 2 and len(dates) == 1 and dates <= values:
                    chosen = next(iter(dates))
                    del conflicts[before_conflicts:]
                    evidence.setdefault("date", []).append(Candidate(chosen, "filename_shorthand_date_validation", 70))
                    observations.append(f"ambiguous shorthand folder date confirmed by agreeing full-date track filenames: {chosen}")
                    return chosen, matches + filenames
        return "", matches

    conflict_values = _unique_preserve([match["normalized"] for match in matches if match.get("normalized")])
    validation_hits: List[Tuple[int, str, Dict[str, str], str]] = []
    for setlist_match in setlist_matches:
        setlist_date = setlist_match.get("normalized", "")
        if not setlist_date:
            continue
        for conflict_value in conflict_values:
            if not _dates_compatible(conflict_value, setlist_date):
                continue
            chosen = _most_specific_compatible_date(conflict_value, setlist_date)
            validation_hits.append((_date_specificity(chosen), chosen, setlist_match, conflict_value))

    if not validation_hits:
        range_candidates = [value for value in conflict_values if _is_normalized_year_range(value)]
        if range_candidates and _setlist_collection_clue_near_beginning(group):
            chosen_range = sorted(range_candidates)[0]
            del conflicts[before_conflicts:]
            evidence.setdefault("date", []).append(Candidate(chosen_range, "setlist_collection_clue", 72))
            observations.append(
                "date/range conflict resolved as range because selected setlist begins like a collection: "
                f"using {chosen_range}"
            )
            return chosen_range, matches + setlist_matches
        observations.append("setlist date validation did not match any conflicting date candidate")
        return "", matches + setlist_matches

    validation_hits.sort(key=lambda item: (-item[0], item[1], item[2].get("source", "")))
    chosen_date = validation_hits[0][1]
    chosen_setlist = validation_hits[0][2]
    chosen_conflict_value = validation_hits[0][3]
    unique_chosen_dates = _unique_preserve([hit[1] for hit in validation_hits])
    if len(unique_chosen_dates) > 1:
        # Keep the conflict if setlist validation is itself ambiguous.
        observations.append("setlist date validation matched more than one conflicting candidate")
        return "", matches + setlist_matches

    del conflicts[before_conflicts:]
    evidence.setdefault("date", []).append(Candidate(chosen_date, f"setlist_validation:{chosen_setlist.get('source', 'setlist_file')}", 78))
    observations.append(
        "date conflict resolved from setlist contents: "
        f"{chosen_setlist.get('raw', chosen_date)} validates {chosen_conflict_value}; using {chosen_date}"
    )
    return chosen_date, matches + setlist_matches


def _resolve_date_with_structural_precedence(
    group: dict,
    structural_candidates: Sequence[Dict[str, str]],
    tag_candidates: Sequence[Dict[str, str]],
    evidence: Dict[str, List[Candidate]],
    conflicts: List[str],
    observations: List[str],
    structural_conflict_label: str,
) -> Tuple[str, List[Dict[str, str]]]:
    """Resolve path/pattern dates before considering embedded DATE tags.

    A coherent structural date is group-level identity evidence. Embedded tags
    are allowed to refine a compatible partial date or act as a fallback when
    structural evidence cannot establish a date, but an incompatible tag must
    not erase an otherwise established path date.
    """
    structural = [dict(item) for item in structural_candidates if item.get("normalized")]
    tags = [dict(item) for item in tag_candidates if item.get("normalized")]
    conflict_count_before = len(conflicts)

    if structural:
        chosen, structural_matches = _resolve_date_from_candidates_with_setlist_validation(
            group, structural, evidence, conflicts, structural_conflict_label, observations
        )
        combined_matches = structural_matches + tags
        if chosen:
            compatible_tags = [item for item in tags if _dates_compatible(chosen, item.get("normalized", ""))]
            incompatible_tags = [item for item in tags if not _dates_compatible(chosen, item.get("normalized", ""))]
            if compatible_tags:
                refinements = sorted(
                    compatible_tags,
                    key=lambda item: (-_date_specificity(item.get("normalized", "")), item.get("normalized", "")),
                )
                refined = refinements[0].get("normalized", "")
                if _date_specificity(refined) > _date_specificity(chosen):
                    evidence.setdefault("date", []).append(Candidate(refined, refinements[0].get("source", "tag_date_refinement"), 55))
                    observations.append(
                        f"compatible DATE tag refines structural date {chosen} to {refined}"
                    )
                    chosen = refined
            for item in incompatible_tags:
                observations.append(
                    "conflicting DATE tag ignored because structural/setlist date is established: "
                    f"{item.get('normalized', '')} != {chosen}"
                )
            return chosen, combined_matches

        # If structural candidates themselves produced a real conflict, do not
        # let tags decide group identity. The conflict remains for review.
        if len(conflicts) > conflict_count_before:
            return "", structural_matches + tags

    if tags:
        return _resolve_date_from_candidates_with_setlist_validation(
            group, tags, evidence, conflicts, "date conflict across DATE tags", observations
        )
    return "", []


def _apply_string2_to_record(record: ShowMetadata, match: Optional[Dict[str, str]], evidence: Dict[str, List[Candidate]], tlo_dbs_dir: str = "") -> None:
    if not match or not match.get("string2"):
        return
    string2 = match["string2"]
    # Build 620: a media marker immediately AFTER the date is not a place.
    # Only strip it when the original path has the explicit "DATE.flac16"
    # boundary; an ordinary venue whose name begins with e.g. "FM" or
    # "Audio" must not be trimmed.  The remainder can still be interpreted
    # by the existing guarded location parser or later online lookups.
    raw_part = str(match.get("part", ""))
    date_raw = str(match.get("date_raw", ""))
    if date_raw and re.search(
        rf"{re.escape(date_raw)}[._](?:flac(?:16|24)?|shnf?|sbd|aud|wav|mp3)(?=$|[ .,_-])",
        raw_part,
        re.IGNORECASE,
    ):
        string2 = re.sub(
            r"(?i)^(?:flac(?:16|24)?|shnf?|sbd|aud|wav|mp3)(?=$|\s)[\s._-]*",
            "",
            string2,
            count=1,
        )
    venue, city, region, country, extra_parenthetical = _parse_string2(
        string2,
        allow_lowercase_region_codes=_is_consistently_lowercase_path_fragment(string2),
        tlo_dbs_dir=tlo_dbs_dir,
    )
    record.venue = venue
    record.city = city
    record.region = region
    record.country = country
    record.location = _join_location(city, region, country)
    if extra_parenthetical:
        record.parentheticals = _merge_parenthetical_items(record.parentheticals, f"({extra_parenthetical})")
    if record.venue:
        evidence.setdefault("venue", []).append(Candidate(record.venue, f"path_part:{match['part']}", 40))
    if record.city:
        evidence.setdefault("city", []).append(Candidate(record.city, f"path_part:{match['part']}", 35))
    if record.region:
        evidence.setdefault("region", []).append(Candidate(record.region, f"path_part:{match['part']}", 35))
    if record.country:
        evidence.setdefault("country", []).append(Candidate(record.country, f"path_part:{match['part']}", 35))


def _apply_artist_place_date_technical_suffix_path(
    config,
    group: dict,
    record: ShowMetadata,
    evidence: Dict[str, List[Candidate]],
    conflicts: List[str],
    observations: List[str],
    matcher: Optional[ArtistMatcher],
) -> Optional[Dict[str, object]]:
    """Apply the first guarded Artist + place + Date + technical-tail component."""
    for part, part_path in _candidate_path_parts(group.get("main_dir_path", "")):
        match, collision_masters = _match_artist_place_date_technical_suffix(part, matcher)
        if collision_masters:
            conflicts.append(
                _collision_note(
                    f"artist query collision for Artist Place Date TechnicalSuffix: {part}",
                    collision_masters,
                )
            )
            return None
        if not match:
            continue

        raw_artist = str(match["artist_raw"])
        master_artist = str(match["artist_master"])
        candidate_artist = _artist_output_name(config, raw_artist, master_artist)
        if record.artist and not _metadata_values_equivalent(record.artist, candidate_artist):
            # This fallback is deliberately non-disruptive. Stronger existing
            # artist evidence wins rather than creating a new fallback conflict.
            continue
        if not record.artist:
            record.artist = candidate_artist
        if not record.date:
            record.date = str(match["date_norm"])

        evidence.setdefault("artist", []).append(
            Candidate(record.artist, f"artist_place_date_technical_suffix:{part_path}", 74)
        )
        evidence.setdefault("date", []).append(
            Candidate(str(match["date_norm"]), f"artist_place_date_technical_suffix:{part_path}", 67)
        )
        match["part"] = part
        match["part_path"] = part_path
        observations.append(
            "guarded Artist Place Date TechnicalSuffix path pattern matched: "
            f"{record.artist} | {match['place_hint']} | {match['date_norm']} | {match['technical_suffix']}"
        )
        if bool(match.get("apostrophe_fallback")):
            observations.append(
                "unique apostrophe-insensitive Artist DB match accepted for "
                f"Artist Place Date TechnicalSuffix: {raw_artist} -> {master_artist}"
            )
        return match
    return None


def _apply_pre_date_place_hint_strong_fields(
    config,
    record: ShowMetadata,
    match: Optional[Dict[str, object]],
    evidence: Dict[str, List[Candidate]],
    observations: List[str],
) -> str:
    """Apply only strongly classified pre-date place metadata; return hint kind."""
    if not match:
        return ""
    hint = compact_ws(str(match.get("place_hint", "")))
    kind, values = _pre_date_place_hint_kind(config, hint)
    source = f"artist_place_date_technical_suffix:{match.get('part_path', '')}"
    if kind == "structured":
        for field, confidence in (("venue", 40), ("city", 35), ("region", 35), ("country", 35)):
            value = compact_ws(values.get(field, ""))
            if value and not compact_ws(getattr(record, field, "")):
                setattr(record, field, value)
                evidence.setdefault(field, []).append(Candidate(value, source, confidence))
        if not record.location:
            record.location = _join_location(record.city, record.region, record.country)
        extra = compact_ws(values.get("extra_parenthetical", ""))
        if extra:
            record.parentheticals = _merge_parenthetical_items(record.parentheticals, f"({extra})")
        observations.append(f"pre-date place text parsed as structured path venue/location: {hint}")
    elif kind == "venue":
        venue = compact_ws(values.get("venue", ""))
        if venue and not record.venue:
            record.venue = venue
            evidence.setdefault("venue", []).append(Candidate(venue, source, 42))
        observations.append(f"pre-date place text matched venue reference exactly: {hint}")
    return kind


def _apply_pre_date_place_hint_last_resort(
    record: ShowMetadata,
    match: Optional[Dict[str, object]],
    hint_kind: str,
    evidence: Dict[str, List[Candidate]],
    observations: List[str],
) -> None:
    """Use one unanchored place word only when every stronger source stayed blank."""
    if not match or hint_kind != "raw_single_word":
        return
    if any(compact_ws(getattr(record, field, "")) for field in ("venue", "city", "region", "country", "location")):
        return
    hint = compact_ws(str(match.get("place_hint", "")))
    if not hint:
        return
    record.location = hint
    evidence.setdefault("location", []).append(
        Candidate(hint, f"artist_place_date_technical_suffix_hint:{match.get('part_path', '')}", 20)
    )
    observations.append(
        f"no stronger venue/location source resolved; retained single-word pre-date place hint as location text: {hint}"
    )


def _apply_date_artist_venue_location_path(
    config,
    group: dict,
    record: ShowMetadata,
    evidence: Dict[str, List[Candidate]],
    conflicts: List[str],
    observations: List[str],
    matcher: Optional[ArtistMatcher],
) -> Optional[Dict[str, object]]:
    """Apply the first unambiguous date-first artist/show path component."""
    for part, part_path in _candidate_path_parts(group.get("main_dir_path", "")):
        match, collision_masters = _match_date_artist_venue_location(part, matcher, config)
        if collision_masters:
            conflicts.append(
                _collision_note(
                    f"artist query collision for Date Artist Venue Location: {part}",
                    collision_masters,
                )
            )
            return None
        if not match:
            continue

        raw_artist = str(match["artist_raw"])
        master_artist = str(match["artist_master"])
        candidate_artist = _artist_output_name(config, raw_artist, master_artist)
        if record.artist and not _metadata_values_equivalent(record.artist, candidate_artist):
            conflicts.append(
                _collision_note(
                    "artist conflict between existing evidence and Date Artist Venue Location path",
                    [record.artist, candidate_artist],
                )
            )
            return None
        if not record.artist:
            record.artist = candidate_artist
        record.date = str(match["date_norm"])
        record.venue = str(match["venue"])
        record.city = str(match["city"])
        record.region = str(match["region"])
        record.country = str(match["country"])
        record.location = _join_location(record.city, record.region, record.country)
        extra_parenthetical = compact_ws(str(match.get("extra_parenthetical", "")))
        if extra_parenthetical:
            record.parentheticals = _merge_parenthetical_items(
                record.parentheticals, f"({extra_parenthetical})"
            )

        evidence.setdefault("artist", []).append(
            Candidate(record.artist, f"date_artist_venue_location:{part_path}", 76)
        )
        evidence.setdefault("date", []).append(
            Candidate(record.date, f"date_artist_venue_location:{part_path}", 68)
        )
        for field, confidence in (("venue", 40), ("city", 35), ("region", 35), ("country", 35)):
            value = compact_ws(getattr(record, field, ""))
            if value:
                evidence.setdefault(field, []).append(
                    Candidate(value, f"path_part:{part}", confidence)
                )
        observations.append(
            "Date Artist Venue Location path pattern matched: "
            f"{record.date} | {record.artist} | {record.venue} | {record.location}"
        )
        if bool(match.get("apostrophe_fallback")):
            observations.append(
                "unique apostrophe-insensitive Artist DB match accepted for "
                f"Date Artist Venue Location: {raw_artist} -> {master_artist}"
            )
        match["part"] = part
        match["part_path"] = part_path
        return match
    return None


def _resolve_collaborative_artist_header(
    raw_artist: str, matcher: Optional[ArtistMatcher], config=None
) -> Tuple[str, List[str]]:
    """Resolve a conservative multi-artist structured header.

    Every component separated by a standalone ``and``, ``with``, ``&`` or ``+``
    must resolve uniquely in the Artist DB.  Failure or ambiguity contributes no
    artist candidate.  In Master mode the resolved master names are rebuilt with
    the original connector text; As-Is mode preserves the raw combined header.
    """
    raw = compact_ws(raw_artist)
    if not raw or matcher is None:
        return "", []
    pieces = COLLABORATIVE_ARTIST_CONNECTOR_RE.split(raw)
    if len(pieces) < 3:
        return "", []
    components = [compact_ws(pieces[idx]) for idx in range(0, len(pieces), 2)]
    if not 2 <= len(components) <= 4 or any(not component for component in components):
        return "", []
    masters: List[str] = []
    for component in components:
        detail = _lookup_artist_detail(component, matcher)
        if detail["status"] != "matched" or len(detail["masters"]) != 1:
            return "", []
        masters.append(detail["masters"][0])
    if _as_is_artist_name(config):
        return raw, masters
    rebuilt: List[str] = []
    master_index = 0
    for idx, piece in enumerate(pieces):
        if idx % 2 == 0:
            rebuilt.append(masters[master_index])
            master_index += 1
        else:
            rebuilt.append(piece)
    return compact_ws("".join(rebuilt)), masters


def _corroborated_artist_tokens(text: str) -> List[str]:
    """Compare artist spellings without articles, punctuation or `and`/`&` drift."""
    cleaned = standard_ascii_text(compact_ws(text)).casefold()
    values = re.findall(r"[a-z0-9]+|&", cleaned)
    if values[:1] == ["the"]:
        values = values[1:]
    return ["and" if value == "&" else value for value in values]


def _artist_agrees_with_leading_show_folder(setlist_artist: str, folder_name: str) -> bool:
    """Accept independent setlist/folder agreement without requiring an Artist DB hit.

    Compare complete *leading tokens*, never a partial word or arbitrary path
    substring.  Normalize typography, an optional leading `The`, and `&`/`and`
    so common folder/setlist renderings of a collaboration can agree.  Only
    the show folder's name is considered, never a parent directory.
    """
    expected = _corroborated_artist_tokens(setlist_artist)
    actual = _corroborated_artist_tokens(folder_name)
    # A single generic word is weak corroboration.  A single uncommon name
    # may still be legitimate when directly followed by a performance date.
    if not expected or len(actual) < len(expected):
        return False
    if actual[:len(expected)] != expected:
        # etree-style folder names can attach a numeric date directly to a
        # punctuation-compressed artist, e.g. weather-report1975-10-07... .
        # Require the *whole* artist prefix followed immediately by a complete
        # YYYY-MM-DD; do not accept a partial artist-word match.
        name = compact_ws(folder_name)
        attached_date = re.search(r"(?:19|20)\d{2}-\d{2}-\d{2}(?=$|[^0-9])", name)
        if not attached_date:
            return False
        leading = name[:attached_date.start()]
        compressed_leading = "".join(ch for ch in leading.casefold() if ch.isalnum())
        compressed_expected = "".join(ch for ch in compact_ws(setlist_artist).casefold() if ch.isalnum())
        return bool(compressed_expected and compressed_leading == compressed_expected)
    if len(expected) == 1 and len(actual) > 1:
        remainder = actual[len(expected):]
        if not remainder or not re.fullmatch(r"(?:19|20)\d{2}", remainder[0]):
            return False
    return True


def _match_db_artist_venue_city_date_without_string2(
    group: dict, config, matcher: Optional[ArtistMatcher]
) -> Optional[Dict[str, str]]:
    """Recognize ``Artist Venue City State Date`` without a trailing String2.

    The artist must resolve uniquely in the Artist DB, the last token must
    be a full ISO date, and the remaining pre-date phrase must parse into all
    of venue, city and state/country.  This protects album/title/collector
    text and does not attempt to invent a city from an unanchored path.
    """
    if matcher is None:
        return None
    folder = compact_ws(group.get("main_dir_name", ""))
    # Explicit (Live) at/in has its own Artist DB anchored parser.  The older
    # whitespace-based fallback would otherwise fold 'Live at' into the venue.
    if _match_anchored_artist_place_before_date(folder, matcher, config):
        return None
    # Do not choose the venue as a DB-backed artist when the unknown leading
    # performer is followed by an explicit 'at'/'in' boundary.
    if re.search(r"(?i)\b(?:live\s+)?(?:at|in)\s+\S", folder):
        return None
    dates = [item for item in _find_date_matches(folder) if item.get("date_order") == "ymd" and re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", item.get("raw", ""))]
    if len(dates) != 1 or _clean_piece(folder[int(dates[0]["end"]):]):
        return None
    before = _clean_piece(folder[:int(dates[0]["start"])])
    tokens = list(re.finditer(r"[A-Za-z][A-Za-z'&.+-]*", before))
    if len(tokens) < 3:
        return None
    for token in reversed(tokens[:-2]):
        raw_artist = _clean_piece(before[:token.end()])
        place = _clean_piece(before[token.end():])
        venue, city, region, country, _extra = _parse_string2(
            place, tlo_dbs_dir=str(getattr(config, 'tlo_dbs_dir', '') or ''))
        if not (venue and city and (region or country)):
            continue
        detail, _apostrophe_fallback = _lookup_artist_detail_with_apostrophe_fallback(raw_artist, matcher)
        if detail["status"] == "collision":
            return None
        if detail["status"] != "matched" or len(detail["masters"]) != 1:
            continue
        return {
            "artist": _artist_output_name(config, raw_artist, detail["masters"][0]),
            "artist_not_in_db": "", "date": str(dates[0]["normalized"]),
            "venue": venue, "city": city, "region": region, "country": country,
            "source": "db_artist_venue_city_date_no_string2",
        }
    return None


def _match_catalog_artist_venue_city_date(group: dict, config, matcher: Optional[ArtistMatcher]):
    """Conservative DB-backed Artist Venue Multiword-City ISO-Date pattern.

    This intentionally does not process one-word cities, a generic String2,
    or unverified artist prefixes; it cannot supersede setlist/online fields.
    """
    if matcher is None or not _city_catalog(config):
        return None
    folder = compact_ws(group.get('main_dir_name', ''))
    if ',' in folder or re.search(r'(?i)\b(?:live\s+)?(?:at|in)\s+\S', folder):
        return None
    date_hit = re.search(r'\s+((?:19|20)\d{2}-\d{2}-\d{2})$', folder)
    if not date_hit:
        return None
    date_str = date_hit.group(1)
    if not _is_complete_normalized_date(date_str):
        return None
    before = folder[:date_hit.start()].strip()
    # A known full-prefix artist is stronger than a city/title-looking token.
    tokens = list(re.finditer(r'[^\s]+', before))
    if len(tokens) < 4:
        return None
    catalog = _city_catalog(config)
    for boundary in range(len(tokens)-2, 0, -1):
        raw_artist = before[:tokens[boundary].start()].strip()
        rest = before[tokens[boundary].start():].strip()
        detail, _ = _lookup_artist_detail_with_apostrophe_fallback(raw_artist, matcher)
        if detail['status'] != 'matched' or len(detail['masters']) != 1:
            continue
        found = catalog.suffix_match(rest)
        if found is None:
            continue
        city_spelling, cityrow = found
        if len(normalized_city_key(city_spelling).split()) < 2 or not cityrow.country:
            continue
        venue = rest[:-len(city_spelling)].strip(' ,;:-')
        if not venue or len(venue) < 3 or not re.search(r'[A-Za-z]{3}', venue):
            continue
        city_is_artist = lookup_artist_master_with_status(city_spelling, matcher)[0] != 'no_match'
        # If a place also names a performer, *retain the verified leading
        # artist* but leave geography and venue unresolved. Do not let a
        # later suffix-artist heuristic replace the known prefix performer.
        return {'artist': _artist_output_name(config, raw_artist, detail['masters'][0]),
                'artist_not_in_db': '', 'date': date_str,
                'venue': '' if city_is_artist else venue,
                'city': '' if city_is_artist else city_spelling,
                'region': '', 'country': '',
                'source': ('db_artist_catalog_artist_collision' if city_is_artist
                           else 'db_artist_catalog_city_date')}
    return None


def _match_setlist_confirmed_artist_place_date(
    group: dict, config, matcher: Optional[ArtistMatcher], observations: List[str]
) -> Optional[Dict[str, str]]:
    """Guarded ``Artist Venue City Date [source]`` fallback.

    The usual String1 Date String2 split is *not* an artist split when the
    date comes after a venue/location.  Rather than guess arbitrary boundaries,
    require independent confirmation from the selected setlist: exactly one
    complete date agreeing with the folder, an artist starting the *folder*,
    and distinct venue and city tokens in the pre-date remainder, in order.
    The setlist supplies the authoritative venue/location.  Do not apply this
    to a path which lacks that corroboration, and do not promote a guessed
    second field or an arbitrary collector's note into the show name.
    """
    selected = compact_ws(group.get("setlist_file", ""))
    if not selected or not os.path.isfile(selected):
        return None
    result = extract_setlist_venue_location(selected, getattr(config, "tlo_dbs_dir", ""))
    if not (result.artist and result.venue and result.city and result.region and result.artist_confidence >= 85):
        return None
    dates = _collect_setlist_date_matches(group)
    distinct_dates = {item.get("normalized", "") for item in dates if item.get("normalized", "")}
    if len(distinct_dates) != 1:
        return None
    agreed_date = next(iter(distinct_dates))
    if not re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", agreed_date):
        return None
    folder = compact_ws(group.get("main_dir_name", ""))
    full_dates = [row for row in _find_date_matches(folder) if row.get("date_order") == "ymd" and re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", row.get("raw", ""))]
    if len(full_dates) != 1 or full_dates[0].get("normalized") != agreed_date:
        return None
    preceding = compact_ws(folder[:int(full_dates[0]["start"])])
    actual = _corroborated_artist_tokens(preceding)
    artist_tokens = _corroborated_artist_tokens(result.artist)
    if not artist_tokens or actual[:len(artist_tokens)] != artist_tokens:
        return None
    remainder = actual[len(artist_tokens):]
    if len(remainder) < 2 or len(remainder) > 16:
        return None
    # Require a *distinctive* venue term and a subsequent city term. Generic
    # 'the', 'at', 'hall', or 'live' are not enough to corroborate a place.
    ignored = {"the", "at", "a", "an", "live", "venue", "hall", "center", "club", "room"}
    venue_keys = [word for word in _corroborated_artist_tokens(result.venue) if len(word) >= 4 and word not in ignored]
    city_keys = [word for word in _corroborated_artist_tokens(result.city) if len(word) >= 3]
    if not venue_keys or not city_keys:
        return None
    venue_positions = [index for index, word in enumerate(remainder) if word in venue_keys]
    city_positions = [index for index, word in enumerate(remainder) if word in city_keys]
    if not venue_positions or not city_positions or min(venue_positions) >= max(city_positions):
        return None
    detail, _apostrophe_fallback = _lookup_artist_detail_with_apostrophe_fallback(result.artist, matcher)
    if detail["status"] == "collision":
        observations.append("setlist-confirmed Artist Venue City Date fallback withheld: ambiguous Artist DB entry")
        return None
    master = detail["masters"][0] if detail["status"] == "matched" and detail["masters"] else ""
    artist = _artist_output_name(config, result.artist, master)
    return {
        "artist": artist, "artist_not_in_db": artist if detail["status"] == "no_match" else "",
        "date": agreed_date, "venue": result.venue, "city": result.city,
        "region": result.region, "country": result.country,
        "source": selected,
    }


def _record_unlisted_setlist_artist(
    record: ShowMetadata,
    setlist_artist: str,
    folder_agrees: bool,
    db_status: str,
    observations: List[str],
) -> None:
    """Report an accepted, independently corroborated artist missing from DB."""
    if (
        folder_agrees
        and db_status == "no_match"
        and record.artist
        and _artist_agrees_with_leading_show_folder(setlist_artist, record.main_dir_name)
        and not record.artist_not_in_database
    ):
        record.artist_not_in_database = record.artist
        observations.append(
            "artist not in Artist DB; matching selected setlist header and "
            f"leading show folder confirm: {record.artist}"
        )


def _unique_setlist_artist_header_prefix(path, matcher):
    """Find a unique exact multiword master/alias at a selected header's start.

    Never scan tracks, arbitrary interior substrings or a short alias followed
    by prose. Conflicting leading performers are deliberately non-resolvable.
    """
    if matcher is None or not path:
        return ""
    candidates = {}
    for line in selected_artist_header_lines(path):
        raw = compact_ws(line).strip(" *#~_=")
        label = explicit_metadata_match(raw)
        if label:
            if label[0].casefold() not in {"artist", "band", "performer", "act"}:
                continue
            raw = label[1]
        if looks_like_sentence_prose_line(raw):
            continue
        if re.match(r"(?i)^\s*(?:\d{1,3}[.):-]|(?:disc|cd|track|set)\s*\d+)", raw):
            continue
        # Do not discard collaborators just to obtain the first artist.
        for end in sorted(set([len(raw)] + [m.start() for m in re.finditer(r"[\s:\-–—(\[\"]", raw)]), reverse=True):
            prefix = raw[:end].strip(" :–—-")
            if not prefix or len(re.findall(r"[A-Za-z]+", prefix)) < 2:
                continue
            key = standard_ascii_text(prefix).casefold()
            masters = set(matcher.exact_map.get(key, set()))
            if key.startswith("the "):
                masters.update(matcher.exact_map.get(key[4:], set()))
            if not masters:
                continue
            if len(masters) != 1:
                return ""
            remainder = raw[len(prefix):].strip()
            if remainder and re.match(r"(?i)^(?:with\b|featuring\b|feat\.?\b|and\b|[&+/])", remainder):
                return ""
            strong_boundary = not remainder or bool(label) or remainder.startswith(("-", "–", "—", ":", "(", "[", '"'))
            upper_label = prefix.isupper() and len(re.sub(r"[^A-Za-z]", "", prefix)) >= 6
            if not strong_boundary and not upper_label:
                continue
            master = next(iter(masters))
            candidates[master.casefold()] = prefix
            break
    return next(iter(candidates.values())) if len(candidates) == 1 else ""


def _coherent_setlist_header(path, matcher, config, existing_date=""):
    """Interpret a bounded header as a performance, never as a track or credit.

    Reuse the path calendar and place parsers. Require exact artist evidence,
    one complete compatible date, and a coherent geographical suffix for an
    inline tuple. A standalone first-line master is a separate artist clue.
    """
    if not matcher or not path:
        return None
    from tlo_setlist_metadata_lookup import SetlistVenueLocationResult
    from tlo_rename_safety import invalid_artist_placeholder
    lines = selected_artist_header_lines(path)
    candidates = []
    for index, line in enumerate(lines):
        raw = compact_ws(line).strip(" *#~_=")
        if re.match(r"(?i)^(?:source|lineage|transfer|master(?:ing|ed)?|recorded by|taped by|notes|setlist|tracklist)\b", raw):
            break
        if looks_like_sentence_prose_line(raw) or is_setlist_metadata_scan_boundary(raw):
            continue
        label = explicit_metadata_match(raw)
        if label:
            continue
        date_rows = [row for row in _find_date_matches(raw, allow_slash=True)
                     if _is_exact_yyyy_mm_dd_date(row["normalized"])]
        if len({row["normalized"] for row in date_rows}) != 1:
            continue
        date_row = date_rows[0]
        day = date_row["normalized"]
        if existing_date and not _dates_compatible(existing_date, day):
            continue
        before = raw[:date_row["start"]].strip(" ,;:-@(")
        after = raw[date_row["end"]:].strip(" ,;:-@)")
        remainder = compact_ws(" ".join(x for x in (before, after) if x))
        for end in sorted({len(remainder), *(m.start() for m in re.finditer(r"[\s,;:@–—-]", remainder))}, reverse=True):
            artist = remainder[:end].strip(" ,;:-@")
            if not artist or invalid_artist_placeholder(artist):
                continue
            key = standard_ascii_text(artist).casefold()
            masters = set(matcher.exact_map.get(key, ()))
            if key.startswith("the "):
                masters.update(matcher.exact_map.get(key[4:], ()))
            if len(masters) != 1:
                continue
            place = remainder[end:].strip(" ,;:-@")
            if not place or re.match(r"(?i)^(?:with|feat\.?|featuring|and|&|\+)\b", place):
                continue
            # Strip a clearly separated technical note following the date.
            place = re.sub(r'(?i)\s+"?(?:FM|AUD|SBD)\s+(?:master|broadcast)"?$', "", place)
            place = re.sub(r"(?i)\bU\.S\.A\.?$", "", place).strip(" ,")
            venue, city, region, country, _ = _parse_string2(place, tlo_dbs_dir=getattr(config, "tlo_dbs_dir", ""))
            if not (venue and city and (region or country)) or is_recording_position(venue):
                continue
            candidates.append(SetlistVenueLocationResult(
                artist=artist, artist_source="setlist_metadata:COHERENT_INLINE_HEADER",
                artist_confidence=95, venue=venue, city=city, region=region,
                country=country, location=_join_location(city, region, country),
                source="setlist_metadata:COHERENT_INLINE_HEADER", raw=line,
                confidence=95))
            break
    identities = {(r.artist.casefold(), r.venue.casefold(), r.location.casefold()) for r in candidates}
    if len(identities) == 1:
        return candidates[0]
    if candidates or not lines:
        return None
    # Exact first line only; a one-word artist can be legitimate. Do not search
    # arbitrary later lines for single-word masters (cities, songs, credits).
    first = compact_ws(lines[0]).strip(" *#~_=")
    key = standard_ascii_text(first).casefold()
    if invalid_artist_placeholder(first) or len(matcher.exact_map.get(key, ())) != 1:
        return None
    return SetlistVenueLocationResult(artist=first,
        artist_source="setlist_metadata:DB_VERIFIED_FIRST_LINE", artist_confidence=90,
        source="setlist_metadata:DB_VERIFIED_FIRST_LINE", raw=first)


def _refine_performance_date_from_setlist(record, evidence, observations):
    current = record.date
    if current and _is_exact_yyyy_mm_dd_date(current):
        return False
    if not record.setlist_file:
        return False
    text = _read_text_for_date_fallback(record.setlist_file)
    ranked = _ranked_setlist_date_matches(_setlist_content_lines_for_date(text))
    strong = [row for row in ranked if int(row.get("setlist_date_score", "0")) >= 70
              and (not current or _dates_compatible(current, row["normalized"]))]
    if not strong:
        return False
    best = strong[0]["normalized"]
    if current and _date_specificity(best) <= _date_specificity(current):
        return False
    if any(not _dates_compatible(best, row["normalized"]) for row in strong):
        return False
    record.date = best
    evidence.setdefault("date", []).append(Candidate(best, "setlist_metadata:performance_header_date", 90))
    observations.append(f"selected setlist refined performance date: {current} -> {best}")
    return True


def _complete_tribute_header_place(config, record, result):
    context = tribute_context(record.setlist_file)
    if not context:
        return result
    if result.city and result.venue:
        return result
    lines = selected_artist_header_lines(record.setlist_file)
    for index, line in enumerate(lines):
        # Combined event/date/place header: only a year-first complete date
        # followed by an explicit @ venue anchor.
        match = re.search(r"(?i)\b((?:19|20)\d{2})[- /.](\d{1,2})[- /.](\d{1,2})\s*@\s*(.+)$", line)
        if match:
            day = "-".join((match[1], match[2].zfill(2), match[3].zfill(2)))
            if day != record.date:
                continue
            venue, city, region, country, _ = _parse_string2(match[4], tlo_dbs_dir=getattr(config, "tlo_dbs_dir", ""))
            if venue and city and (region or country):
                return replace(result, venue=venue, city=city, region=region, country=country,
                               location=_join_location(city, region, country), confidence=95,
                               source="setlist_metadata:TRIBUTE_INLINE_PLACE")
        if not result.city or index < 1 or not re.search(r"(?i)\b" + re.escape(result.city) + r"\b", line):
            continue
        preceding = lines[index-1]
        if ("tribute" in preceding.casefold() or explicit_metadata_match(preceding)
                or looks_like_sentence_prose_line(preceding) or is_recording_position(preceding)
                or _find_date_matches(preceding, allow_slash=True)):
            continue
        # The immediate line must look like a named venue; a general note or
        # artist line adjacent to a city is not a venue.
        if re.search(r"(?i)\b(?:hall|theatre|theater|casino|house|club|auditorium|arena|room|stage|center|centre|deck)\b", preceding):
            return replace(result, venue=preceding, confidence=95,
                           source="setlist_metadata:TRIBUTE_ADJACENT_PLACE")
    return result


def _apply_tribute_performer(config, record, result, evidence, observations, artist_matcher):
    context = tribute_context(record.setlist_file)
    if not context or not record.date or not _is_exact_yyyy_mm_dd_date(record.date):
        return False
    ranked = _ranked_setlist_date_matches(_setlist_content_lines_for_date(
        _read_text_for_date_fallback(record.setlist_file)))
    dates = {row["normalized"] for row in ranked if int(row["setlist_date_score"]) >= 70
             and _is_exact_yyyy_mm_dd_date(row["normalized"])}
    if result.source == "setlist_metadata:TRIBUTE_INLINE_PLACE":
        dates.add(record.date)
    if dates != {record.date}:
        return False
    # Do not cross an independently established geographic disagreement.
    if record.city and not _metadata_values_equivalent(record.city, result.city):
        return False
    # Honor an independently corroborated performer. Only replace the honoree,
    # event title, generic category or never-resolved artist.
    current = compact_ws(record.artist)
    generic = current.casefold() in {"tributes", "tribute", "benefit", "benefits", "various artists"}
    subject = _corroborated_artist_tokens(context.honoree)
    current_tokens = _corroborated_artist_tokens(current)
    honoree = bool(current_tokens and subject[:len(current_tokens)] == current_tokens)
    event_named = _metadata_values_equivalent(current, context.event)
    if current and not (generic or honoree or event_named or _raw_artist_fallback_only(record, evidence)):
        # A named act already resolved is still useful event evidence.
        if not context.performer or not _metadata_values_equivalent(current, context.performer):
            return False
    if not context.performer:
        # The honoree is not proof of the performer: report unidentified instead.
        if honoree or generic or event_named:
            record.artist = ""
            observations.append("tribute subject is not a performing artist; performer not established")
        return False
    if not (result.venue and result.city and (result.region or result.country)):
        return False
    status, masters = lookup_artist_master_with_status(context.performer, artist_matcher)
    if status == "collision":
        return False
    performer = _artist_output_name(config, context.performer, masters[0] if status == "matched" else "")
    record.artist = performer
    evidence.setdefault("artist", []).append(Candidate(performer, "setlist_metadata:TRIBUTE_PERFORMER", 96))
    evidence.setdefault("event", []).append(Candidate(context.event, "setlist:confirmed-tribute-performer", 96))
    observations.append(f"tribute performer distinguished from honoree: {performer} / {context.honoree}")
    return True


def _apply_setlist_metadata_to_noncompliant_record(config, record: ShowMetadata, evidence: Dict[str, List[Candidate]], observations: List[str], artist_matcher: Optional[ArtistMatcher] = None, conflicts: Optional[List[str]] = None) -> bool:
    """Apply selected-setlist artist/venue/location metadata.

    Normal non-compliant source order remains path, eTreeDB, selected setlist,
    then setlist.fm.  Build 375 adds one narrow correction rule: a selected
    setlist may replace a non-equivalent venue/location component when the
    existing component is supported *only* by lower-confidence ``path_part:``
    evidence.  Stronger sources such as eTreeDB are never displaced by this
    rule.
    """
    if getattr(config, "compliant", False):
        return False
    if not record.setlist_file:
        observations.append("setlist metadata lookup skipped: no selected setlist file")
        return False

    result = extract_setlist_venue_location(record.setlist_file, getattr(config, "tlo_dbs_dir", ""))
    coherent = _coherent_setlist_header(record.setlist_file, artist_matcher, config, record.date)
    if coherent and coherent.venue:
        result = coherent
    elif coherent and lookup_artist_master_with_status(result.artist, artist_matcher)[0] != "matched":
        result = replace(result, artist=coherent.artist, artist_source=coherent.artist_source,
                         artist_confidence=coherent.artist_confidence)
    date_refined = _refine_performance_date_from_setlist(record, evidence, observations)
    result = _complete_tribute_header_place(config, record, result)

    if artist_matcher is not None and (not record.artist or _raw_artist_fallback_only(record, evidence)):
        raw_header = compact_ws(getattr(result, "artist", ""))
        header_status, _ = lookup_artist_master_with_status(raw_header, artist_matcher)
        if header_status == "no_match":
            prefix = _unique_setlist_artist_header_prefix(record.setlist_file, artist_matcher)
            if prefix:
                result = replace(result, artist=prefix,
                                 artist_source="setlist_metadata:DB_VERIFIED_HEADER_PREFIX",
                                 artist_confidence=90)
                observations.append(f"unique exact Artist DB prefix in selected setlist header: {prefix}")
    if not (getattr(result, "artist", "") or result.venue or result.city or result.region or result.country or result.location):
        if result.source and result.source not in {"setlist_metadata:missing_setlist_file"}:
            observations.append(f"setlist metadata lookup found no usable artist/venue/location: {result.source}")
        return date_refined

    applied = date_refined
    confidence = int(result.confidence or 55)
    source = result.source or "setlist_metadata"

    if getattr(result, "artist", ""):
        raw_setlist_artist = compact_ws(result.artist)
        lookup_setlist_artist, stripped_qualifier = _split_terminal_performance_qualifier_from_artist(
            raw_setlist_artist
        )
        artist_source = getattr(result, "artist_source", "") or "setlist_metadata:EXPLICIT_ARTIST_KEY"
        artist_confidence = int(getattr(result, "artist_confidence", 0) or max(confidence, 80))
        structured_unlabeled = artist_source in {
            "setlist_metadata:STRUCTURED_UNLABELED_ARTIST_HEADER",
            "setlist_metadata:RECORDED_LIVE_YEAR_HEADER",
            "setlist_metadata:DB_VERIFIED_HEADER_PREFIX",
            "setlist_metadata:COHERENT_INLINE_HEADER",
            "setlist_metadata:DB_VERIFIED_FIRST_LINE",
        }
        folder_agrees = _artist_agrees_with_leading_show_folder(
            lookup_setlist_artist, record.main_dir_name
        ) or any(
            item.source == "setlist_confirmed_artist_place_date"
            and _corroborated_artist_tokens(item.value) == _corroborated_artist_tokens(lookup_setlist_artist)
            for item in evidence.get("artist", [])
        )
        detail, apostrophe_fallback = _lookup_artist_detail_with_apostrophe_fallback(
            lookup_setlist_artist, artist_matcher
        )
        if stripped_qualifier:
            observations.append(
                "terminal performance qualifier removed from setlist artist before Artist DB lookup: "
                f"{raw_setlist_artist} -> {lookup_setlist_artist}"
            )
        if apostrophe_fallback and detail["status"] == "matched":
            observations.append(
                "unique apostrophe-insensitive Artist DB match accepted for setlist artist: "
                f"{lookup_setlist_artist} -> {detail['masters'][0]}"
            )

        # An unlabeled first line is only promoted to artist metadata when the
        # surrounding header is structurally strong *and* either the complete
        # line resolves uniquely or every component of a conservative
        # collaboration header resolves uniquely.  Explicit Artist: keys keep
        # their historical raw fallback when the DB does not contain the value.
        collaborative_artist = ""
        collaborative_masters: List[str] = []
        if structured_unlabeled and detail["status"] != "matched":
            collaborative_artist, collaborative_masters = _resolve_collaborative_artist_header(
                lookup_setlist_artist, artist_matcher, config
            )

        if structured_unlabeled and detail["status"] != "matched" and not collaborative_artist and not (
            detail["status"] == "no_match" and folder_agrees
        ):
            if detail["status"] == "collision":
                observations.append(
                    _collision_note(
                        f"structured setlist artist header is ambiguous; not using as artist: {raw_setlist_artist}",
                        detail["masters"],
                    )
                )
            else:
                observations.append(
                    f"structured setlist artist header not found uniquely in Artist DB; not using as artist: {raw_setlist_artist}"
                )
        else:
            master = detail["masters"][0] if detail["status"] == "matched" and detail["masters"] else ""
            candidate_artist = collaborative_artist or _artist_output_name(
                config,
                lookup_setlist_artist if master else raw_setlist_artist,
                master,
            )
            if stripped_qualifier and (master or collaborative_artist) and not record.qualifier:
                record.qualifier = stripped_qualifier
                evidence.setdefault("qualifier", []).append(
                    Candidate(stripped_qualifier, f"{artist_source}_terminal_qualifier", artist_confidence)
                )
            if collaborative_artist:
                observations.append(
                    "structured setlist collaboration resolved from unique Artist DB components: "
                    + " + ".join(collaborative_masters)
                )
            if not record.artist:
                record.artist = candidate_artist
                evidence.setdefault("artist", []).append(Candidate(record.artist, artist_source, artist_confidence))
                if structured_unlabeled:
                    if folder_agrees and detail["status"] == "no_match" and not collaborative_artist:
                        observations.append(
                            f"folder-confirmed artist identified from structured unlabeled setlist header: {raw_setlist_artist} -> {record.artist}"
                        )
                    else:
                        observations.append(
                            f"DB-confirmed artist identified from structured unlabeled setlist header: {raw_setlist_artist} -> {record.artist}"
                        )
                    _clear_resolved_weak_path_artist_conflicts(
                        conflicts, record.artist, observations,
                        confirmation_source=("folder" if folder_agrees and detail["status"] == "no_match" and not collaborative_artist else "DB"),
                    )
                applied = True
            elif (
                _metadata_values_equivalent(record.artist, candidate_artist)
                or (folder_agrees and _corroborated_artist_tokens(record.artist) == _corroborated_artist_tokens(lookup_setlist_artist))
            ):
                current_best = max(
                    (c.confidence for c in _matching_evidence_for_value(evidence, "artist", record.artist)),
                    default=0,
                )
                if artist_confidence > current_best:
                    evidence.setdefault("artist", []).append(Candidate(record.artist, artist_source, artist_confidence))
            elif ((structured_unlabeled and _setlist_may_override_weak_path_artist(
                    evidence, record.artist, artist_confidence))
                  or (detail["status"] == "matched" and _raw_artist_fallback_only(record, evidence))):
                old_artist = record.artist
                record.artist = candidate_artist
                evidence.setdefault("artist", []).append(Candidate(record.artist, artist_source, artist_confidence))
                confirmation_source = (
                    "folder" if folder_agrees and detail["status"] == "no_match" and not collaborative_artist else "DB"
                )
                observations.append(
                    f"{confirmation_source}-confirmed structured setlist artist overrode weaker path artist: {old_artist} -> {record.artist}"
                )
                _clear_resolved_weak_path_artist_conflicts(
                    conflicts, record.artist, observations, confirmation_source=confirmation_source
                )
                applied = True
            else:
                _observe_metadata_disagreement(observations, "setlist metadata", "artist", record.artist, candidate_artist)
            if (
                _metadata_values_equivalent(record.artist, candidate_artist)
                or _corroborated_artist_tokens(record.artist) == _corroborated_artist_tokens(lookup_setlist_artist)
            ):
                _record_unlisted_setlist_artist(
                    record, lookup_setlist_artist, folder_agrees,
                    detail["status"], observations,
                )

    # A year attached to a confirmed recorded-live header improves only an
    # entirely unknown date.  Never displace a complete or partial path date,
    # and do not trust a header whose artist was rejected as ambiguous.
    if (
        getattr(result, "year_hint", "")
        and record.date in {"", "xxxx-xx-xx"}
        and getattr(result, "artist", "")
        and record.artist
        and _metadata_values_equivalent(record.artist, result.artist)
    ):
        record.date = f"{result.year_hint}-xx-xx"
        evidence.setdefault("date", []).append(Candidate(record.date, source + ":year_only", 82))
        observations.append(f"selected setlist recorded-live year used as partial date: {record.date}")
        applied = True

    # If a path-anchored city disagrees with the selected setlist city, do
    # not splice that other city's venue/region/country onto the path city.
    # This is especially important with the expanded city catalog, which can
    # recognize a previously unknown path city before reading a setlist.
    city_location_conflict = bool(
        record.city and result.city
        and not _metadata_values_equivalent(record.city, result.city)
    )
    if city_location_conflict:
        winning_sources = [c for c in evidence.get("city", [])
                           if _metadata_values_equivalent(c.value, record.city)]
        winning = max(winning_sources, key=lambda c: c.confidence, default=None)
        winning_source = str(winning.source if winning is not None else "existing metadata")
        observations.append(
            f"setlist venue/region/country withheld: {winning_source} city "
            f"{record.city!r} disagrees with setlist city {result.city!r}"
        )
        if record.venue and result.venue:
            observations.append(f"setlist metadata did not override existing venue: {record.venue}")
        observations.append(f"setlist metadata did not override existing city: {record.city}")
    if not city_location_conflict and _apply_setlist_scalar_field(
        record, evidence, observations, field="venue", candidate_value=result.venue, source=source, confidence=confidence
    ):
        applied = True

    if _apply_setlist_scalar_field(
        record, evidence, observations, field="city", candidate_value=result.city, source=source, confidence=confidence
    ):
        applied = True

    # Region/country are mutually exclusive in the final TLO location.  Allow
    # the selected setlist to switch between them only when the existing
    # opposite field is itself weak path-only evidence.
    if result.region and not city_location_conflict:
        if record.country and not record.region:
            if _setlist_may_override_weak_path_value(evidence, "country", record.country, confidence):
                old_country = record.country
                record.country = ""
                observations.append(f"setlist metadata overrode weaker path country: {old_country} -> (cleared for region {result.region})")
                record.region = result.region
                evidence.setdefault("region", []).append(Candidate(record.region, source, confidence))
                applied = True
            else:
                _observe_metadata_disagreement(observations, "setlist metadata", "region", record.country, result.region)
        elif _apply_setlist_scalar_field(
            record, evidence, observations, field="region", candidate_value=result.region, source=source, confidence=confidence
        ):
            applied = True

    if result.country and not city_location_conflict:
        if record.region and not record.country:
            if _setlist_may_override_weak_path_value(evidence, "region", record.region, confidence):
                old_region = record.region
                record.region = ""
                observations.append(f"setlist metadata overrode weaker path region: {old_region} -> (cleared for country {result.country})")
                record.country = result.country
                evidence.setdefault("country", []).append(Candidate(record.country, source, confidence))
                applied = True
            else:
                _observe_metadata_disagreement(observations, "setlist metadata", "country", record.region, result.country)
        elif _apply_setlist_scalar_field(
            record, evidence, observations, field="country", candidate_value=result.country, source=source, confidence=confidence
        ):
            applied = True

    # Location is derived from the selected city/region/country components.
    # Recompute it after any correction so stale path text cannot survive.
    recomputed_location = _join_location(record.city, record.region, record.country)
    if recomputed_location and record.location != recomputed_location:
        record.location = recomputed_location
        applied = True

    result_location = result.location or _join_location(result.city, result.region, result.country)
    if record.location and result_location and not _metadata_values_equivalent(record.location, result_location):
        _observe_metadata_disagreement(observations, "setlist metadata", "location", record.location, result_location)

    if _apply_tribute_performer(config, record, result, evidence, observations, artist_matcher):
        applied = True
    if applied:
        observations.append(f"setlist metadata lookup used selected setlist file: {os.path.basename(record.setlist_file)}")
        if result.raw:
            observations.append(f"setlist metadata raw match: {result.raw}")
    else:
        observations.append("setlist metadata lookup returned usable data but existing metadata already populated the same fields")
        if result.raw:
            observations.append(f"setlist metadata raw match: {result.raw}")
    return applied



def _extract_metadata_for_group_compliant(config, group: dict, artist_matcher: Optional[ArtistMatcher]) -> Tuple[ShowMetadata, List[Dict[str, str]], List[str]]:
    record = ShowMetadata(
        group_number=group["group_number"],
        main_dir_name=group["main_dir_name"],
        main_dir_path=group["main_dir_path"],
        setlist_file=group.get("setlist_file", ""),
        music_file_count=group.get("music_file_count", 0),
        setlist_files=list(group.get("setlist_files", []) or ([group.get("setlist_file", "")] if group.get("setlist_file") else [])),
        music_dirs=list(group.get("music_dirs", []) or ([group.get("main_dir_path", "")] if group.get("main_dir_path") else [])),
        volume_label=(getattr(config, "current_volume_label", "") or "").strip(),
        flac_tag_samples=[],
        flac_tag_artist_values=[],
        flac_tag_album_values=[],
        flac_tag_albumartist_values=[],
        flac_tag_date_values=[],
        parentheticals=_group_trailing_parentheticals(group),
    )
    evidence: Dict[str, List[Candidate]] = {}
    conflicts: List[str] = []
    observations: List[str] = []
    unresolved_reasons: List[str] = []
    date_matches: List[Dict[str, str]] = []
    compliant_dash_match = False
    compliant_string_date_match = False
    compliant_folder_name_show_match = False
    compliant_mp3_year_show_match = False

    compliant_text, compliant_source_path = _compliant_pattern_text_for_group(record, group, observations)
    matches = _compliant_string_date_matches(compliant_text, allow_string2=False, artist_matcher=artist_matcher)
    if not matches:
        observations.append("unable to find String1 Date String2 in compliant path text")
        dash_date_match = _match_compliant_string_dash_string_date(compliant_text, artist_matcher)
        dash_match = None if dash_date_match else (_match_string_dash_string(compliant_text) or _artist_aware_unspaced_dash_row(compliant_text, artist_matcher))
        dash_artist = ""
        active_dash_match = dash_date_match or dash_match
        if active_dash_match:
            active_dash_match["part"] = compliant_text
            active_dash_match["part_path"] = compliant_source_path
            dash_term = active_dash_match["string1"] if len(re.sub(r"[^A-Za-z]", "", active_dash_match["string1"])) <= 4 and active_dash_match["string1"].isupper() else (active_dash_match["string1_stripped"] or active_dash_match["string1"])
            dash_artist = _set_compliant_artist_from_string1(
                config,
                active_dash_match.get("string1", ""),
                dash_term,
                artist_matcher,
                evidence,
                observations,
                "compliant:string_dash_string_date" if dash_date_match else "compliant:string_dash_string",
                68 if dash_date_match else 66,
                "String1 - String2 Date" if dash_date_match else "String1 - String2",
            )
        else:
            if _compliant_artist_mode(config) == "as-is":
                dash_artist, dash_match = _resolve_compliant_dash_from_group_as_is(group, evidence, observations)
            else:
                dash_artist, dash_match = _resolve_from_string_dash_string(group, artist_matcher, evidence, conflicts, compliant=True, config=config)
        if dash_artist:
            record.artist = dash_artist
        if dash_date_match:
            record.date = dash_date_match.get("date_norm", "")
            if record.date:
                evidence.setdefault("date", []).append(Candidate(record.date, "compliant:string_dash_string_date", 68))
                date_matches.append({"raw": dash_date_match.get("date_raw", ""), "normalized": record.date, "part": compliant_text, "source": "compliant_string_dash_string_date"})
                if dash_date_match.get("date_separator_repaired"):
                    observations.append(f"compliant date separator repair: {dash_date_match.get('date_raw', '')} normalized to {record.date}")
            _set_compliant_string2_raw(
                record,
                dash_date_match.get("string2", ""),
                dash_date_match.get("parentheticals", ""),
                evidence,
                f"compliant:string_dash_string_date:{dash_date_match.get('part_path', '')}",
            )
            observations.append(
                f"compliant String1 - String2 Date matched ({dash_date_match.get('date_position', 'boundary')} date): "
                "complete date extracted from String2; remaining String2 stored as raw venue and album name"
            )
        elif dash_match:
            compliant_dash_match = True
            if dash_match.get("artist_aware_unspaced_dash"):
                observations.append(
                    "compliant artist-aware Artist/Album dash accepted without requiring spaces"
                )
            raw_string2 = compact_ws(dash_match.get("string2", ""))
            stripped_string2, parentheticals = _strip_trailing_parenthetical_items_with_cache(raw_string2)
            # For compliant String1 - String2, String2 is the show title as
            # supplied.  If it is parenthetical-only, do not strip it to an
            # empty value (e.g., "James Taylor - (Live)").
            string2_for_show = stripped_string2 or raw_string2
            parentheticals_for_show = parentheticals if stripped_string2 else ""
            _set_compliant_string2_raw(record, string2_for_show, parentheticals_for_show, evidence, f"compliant:string_dash_string:{dash_match.get('part_path', '')}")
            observations.append("compliant String1 - String2 matched: String2 stored as raw venue and album name; no date assigned")
        else:
            string_date_matches = _compliant_string_date_matches(compliant_text, allow_string2=True, artist_matcher=artist_matcher)
            if string_date_matches:
                chosen = dict(string_date_matches[0])
                candidate_artist = (chosen.get("string1", "") or "").strip()
                artist_term = _strip_string1_articles(candidate_artist)
                record.artist = _set_compliant_artist_from_string1(
                    config,
                    candidate_artist,
                    artist_term,
                    artist_matcher,
                    evidence,
                    observations,
                    "compliant:string_date",
                    68,
                    "String1 Date",
                )
                record.date = chosen.get("date_norm", "")
                if record.date:
                    evidence.setdefault("date", []).append(Candidate(record.date, "compliant:string_date", 68))
                    date_matches.append({"raw": chosen.get("date_raw", ""), "normalized": record.date, "part": compliant_text, "source": "compliant_string_date"})
                    if chosen.get("date_separator_repaired"):
                        observations.append(f"compliant date separator repair: {chosen.get('date_raw', '')} normalized to {record.date}")
                compliant_string_date_match = bool(record.artist and record.date)
                observations.append("compliant String1 Date matched: no venue or location assigned")
            else:
                mp3_year_show_name = _compliant_mp3_year_show_name(group, record.main_dir_name)
                if mp3_year_show_name:
                    record.show_name = mp3_year_show_name
                    compliant_mp3_year_show_match = True
                    observations.append("compliant MP3 year folder matched: using four-digit year as show name")
                else:
                    record.show_name = compliant_text
                    compliant_folder_name_show_match = bool(record.show_name)
                    observations.append("unable to find compliant String1 Date String2, String1 - String2 Date, String1 - String2, or String1 Date pattern")
                    observations.append("compliant fallback matched: using folder name as show name with no artist, date, venue, or location")
    else:
        chosen = dict(matches[0])
        candidate_artist = (chosen.get("string1", "") or "").strip()
        artist_term = _strip_string1_articles(candidate_artist)
        record.artist = _set_compliant_artist_from_string1(
            config,
            candidate_artist,
            artist_term,
            artist_matcher,
            evidence,
            observations,
            "compliant:path_part",
            70,
            "String1 Date String2",
        )

        record.date = chosen.get("date_norm", "")
        if record.date:
            evidence.setdefault("date", []).append(Candidate(record.date, "compliant:path_part", 70))
            date_matches.append({"raw": chosen.get("date_raw", ""), "normalized": record.date, "part": compliant_text, "source": "compliant"})
            if chosen.get("date_separator_repaired"):
                observations.append(f"compliant date separator repair: {chosen.get('date_raw', '')} normalized to {record.date}")

        stripped_string2, parentheticals = _strip_trailing_parenthetical_items_with_cache(chosen.get("string2", ""))
        _set_compliant_string2_raw(record, stripped_string2, parentheticals, evidence, "compliant:string2_raw")
        observations.append("compliant String1 Date String2 matched: String2 used as found without venue/location parsing")

    path_qualifier = _detect_qualifier([record.main_dir_name, record.main_dir_path])
    if path_qualifier:
        record.qualifier = path_qualifier
        if not any(
            normalized_compare_value(candidate.value) == normalized_compare_value(path_qualifier)
            for candidate in evidence.get("qualifier", [])
        ):
            evidence.setdefault("qualifier", []).append(Candidate(record.qualifier, "path", 15))
    record.is_24_bit = _detect_24_bit([record.main_dir_name, record.main_dir_path] + list(_iter_group_media_files(group)))

    lookup_success = _apply_online_lookup_to_record(config, record, evidence, observations)

    # Final compliant-mode safety net: a String1 Date String2 DB miss/collision
    # is not unresolved. If the pattern matched, use String1 as the artist and
    # record only an observation.
    if not record.artist and matches:
        fallback_artist = compact_ws(matches[0].get("string1", ""))
        if fallback_artist:
            record.artist = fallback_artist
            observations.append(f"compliant artist not found in DB; using candidate artist: {fallback_artist}")
            evidence.setdefault("artist", []).append(Candidate(record.artist, f"compliant:path_part_unmatched_safety:{fallback_artist}", 64))

    # In compliant mode, an explicitly delimited Artist, City Date is also
    # a valid path-only show.  Fix the otherwise overlong String1 only when
    # BOTH the leading artist and trailing city are independently verified.
    # Leave ordinary String1 Date String2 venue titles completely unchanged.
    compliant_city = _match_comma_artist_city_date(group, artist_matcher, config)
    if (
        compliant_city and record.date and
        record.date in {m.get('normalized', '') for m in _find_date_matches(compliant_city['raw_date'])} and
        not any((record.venue, record.city, record.region, record.country, record.location))
    ):
        record.artist = compliant_city['artist']
        record.city = compliant_city['city']
        record.location = _join_location(record.city, '', '')
        compliant_string_date_match = True
        evidence.setdefault('city', []).append(Candidate(record.city, 'compliant_comma_city', 66))
        observations.append('compliant explicit Artist, City Date parsed without changing original city spelling')
    _apply_city_catalog_last_resort(config, record, artist_matcher, evidence, observations)
    if not record.artist and not (compliant_folder_name_show_match or compliant_mp3_year_show_match):
        unresolved_reasons.append("unable to identify artist")
    _apply_selected_day_range_parenthetical(record, date_matches, observations)
    _apply_unknown_date_descriptor_fallback(record, observations)
    _apply_proper_grammar_artist_output(config, record, artist_matcher, observations)
    if not compliant_dash_match and record.artist and record.date:
        _apply_venue_catalog(config, record, evidence, observations)
    if compliant_dash_match:
        record.show_name = _build_compliant_dash_show_name(record)
    elif compliant_string_date_match:
        record.show_name = _build_show_name(record) if record.city else _build_compliant_string_date_show_name(record)
    elif record.artist and record.date:
        if lookup_success:
            record.show_name = _build_show_name(record)
        else:
            record.show_name = _build_show_name(record) if record.city and not record.venue else _build_compliant_string2_show_name(record)
    record.show_name = _append_parentheticals_to_show_name(record.show_name, record.parentheticals)
    if not record.show_name:
        unresolved_reasons.append("unable to create show name")

    # Compliant mode deliberately builds show names from folder naming rules,
    # but the selected setlist can independently confirm an unknown artist.
    if record.artist and record.setlist_file and not record.artist_not_in_database:
        setlist_result = extract_setlist_venue_location(
            record.setlist_file, getattr(config, "tlo_dbs_dir", "")
        )
        lookup_artist, _qualifier = _split_terminal_performance_qualifier_from_artist(
            compact_ws(getattr(setlist_result, "artist", ""))
        )
        if (
            lookup_artist
            and _artist_agrees_with_leading_show_folder(lookup_artist, record.main_dir_name)
            and _corroborated_artist_tokens(lookup_artist) == _corroborated_artist_tokens(record.artist)
        ):
            header_detail, _ = _lookup_artist_detail_with_apostrophe_fallback(
                lookup_artist, artist_matcher
            )
            chosen_detail, _ = _lookup_artist_detail_with_apostrophe_fallback(
                record.artist, artist_matcher
            )
            if header_detail["status"] == "no_match" and chosen_detail["status"] == "no_match":
                record.artist_not_in_database = record.artist
                observations.append(
                    "artist not in Artist DB; matching selected setlist header and "
                    f"leading show folder confirm: {record.artist}"
                )

    _mark_terminal_suffix_fallback_artist_not_in_database(record, artist_matcher, observations)
    record.evidence = evidence
    record.conflicts = _unique_preserve(conflicts)
    record.observations = _unique_preserve(observations)
    record.show_in_conflict = bool(record.conflicts)
    _normalize_record_ascii_for_output(record)
    # In compliant mode, observations are written into the metadata record but are not unresolved reasons.
    # An artist DB miss for String1 is only an observation when String1 is used as the artist.
    # Do not return observations as unresolved reasons.
    record.show_name = strip_classification_markers(record.show_name)
    record.parentheticals = strip_classification_markers(record.parentheticals)
    return record, date_matches, _unique_preserve(unresolved_reasons + record.conflicts)



def _resolve_dash_album_or_performance_before_date_resolution(
    record: ShowMetadata,
    dash_album_match: Optional[Dict[str, str]],
    evidence: Dict[str, List[Candidate]],
    date_matches: List[Dict[str, str]],
    observations: List[str],
) -> Tuple[Optional[Dict[str, str]], bool]:
    """Resolve one String1 - String2 row before the general date pipeline."""
    if not dash_album_match:
        return dash_album_match, False

    dash_string2_date = _string_dash_string_tail_date(dash_album_match)
    dash_string2_performance: Dict[str, str] = {}
    if not _commercial_release_from_dash_row(dash_album_match):
        dash_string2_performance = _analyze_dash_string2_before_album(dash_album_match.get("string2", ""))

    if dash_string2_performance:
        _apply_dash_string2_performance(
            record, dash_string2_performance, evidence,
            f"string_dash_performance:{dash_album_match.get('part_path', '')}"
        )
        if record.date:
            date_matches.append({
                "raw": dash_album_match.get("string2", record.date),
                "normalized": record.date,
                "part": dash_album_match.get("part", ""),
                "part_path": dash_album_match.get("part_path", ""),
                "source": "string_dash_performance",
            })
        observations.append(
            "non-compliant String1 - String2 contained performance date/location evidence; "
            "structured metadata used before album fallback"
        )
        return None, False

    if dash_string2_date:
        record.date = dash_string2_date
        date_matches.append({
            "raw": dash_album_match.get("string2", dash_string2_date),
            "normalized": dash_string2_date,
            "part": dash_album_match.get("part", ""),
            "part_path": dash_album_match.get("part_path", ""),
            "source": "string_dash_string_date_tail",
        })
        evidence.setdefault("date", []).append(Candidate(
            dash_string2_date,
            f"string_dash_string_date_tail:{dash_album_match.get('part_path', '')}",
            68,
        ))
        observations.append(
            "non-compliant String1 - String2 matched with date-like String2; String2 treated as date, not album name"
        )
        return None, False

    _apply_string_dash_album_to_record(
        record, dash_album_match, evidence, f"string_dash_album:{dash_album_match.get('part_path', '')}"
    )
    if dash_album_match.get("commercial_release_year"):
        observations.append(
            "commercial-release year prefix recognized and omitted from show name: "
            f"{dash_album_match.get('commercial_release_year')}"
        )
    if dash_album_match.get("redundant_artist_prefix_removed"):
        observations.append("redundant artist prefix removed from String2 album name")
    observations.append("non-compliant String1 - String2 matched: String2 treated as album name; no date assigned")
    return dash_album_match, True

def _record_verified_rename_prefix(record: ShowMetadata, matcher: Optional[ArtistMatcher]) -> None:
    """Authorize an alias expansion only with a unique exact DB entry for this artist."""
    if matcher is None or record.show_in_conflict or not record.artist:
        return
    media_prefix = re.match(r"(?i)^(FLAC|SHN|WAV|MP3)\s*[-–—]\s+", record.main_dir_name)
    if media_prefix and record.album_name:
        status, _ = lookup_artist_master_with_status(record.artist, matcher)
        corroborated = any(c.source.startswith("setlist_metadata:") or c.source.startswith("setlist_filename:")
                           for c in _matching_evidence_for_value(record.evidence, "artist", record.artist))
        if status == "matched" and corroborated:
            record.verified_rename_prefix = media_prefix[1]
            record.observations.append(f"rename identity: verified format-only placeholder {media_prefix[1]} -> {record.artist}")
            return
    if not record.date:
        return
    prefix = shorthand_artist_prefix(record.main_dir_name) or spaced_artist_prefix(record.main_dir_name)
    if not prefix or prefix.casefold() == record.artist.casefold():
        return
    masters = matcher.exact_map.get(prefix.casefold(), set())
    if len(masters) != 1:
        return
    status, selected = lookup_artist_master_with_status(record.artist, matcher)
    if status != "matched" or set(selected) != set(masters):
        return
    record.verified_rename_prefix = prefix
    record.observations.append(f"rename identity: exact Artist DB prefix {prefix} -> {record.artist}")


def _normalize_dotted_place_trading_leaf(config, record: ShowMetadata) -> None:
    """Normalize an explicit trading leaf, dropping the non-parenthesized technical tail.

    The literal full artist/date must already be resolved. Require a known
    venue and city or an agreeing independently extracted place; never repair
    conflicting metadata or invent a venue from an arbitrary dotted string.
    """
    if record.show_in_conflict or record.album_name or record.descriptor:
        return
    match = dotted_source_place_leaf(strip_classification_markers(record.main_dir_name),
                                     record.artist, record.date)
    if not match:
        return
    raw_venue, raw_city, region, note = (match[key].strip() for key in ("venue", "city", "region", "note"))
    city = dotted_place_city(raw_city, region)
    db_dir = getattr(config, "tlo_dbs_dir", "")
    city_match = resolve_city(city, region, db_dir)
    city_known = city != raw_city or bool(city_match and city_match.get("status") in {"EXACT", "ALIAS"})
    venue_match = match_full_venue(raw_venue, db_dir, city=city, state=region)
    venue = safe_venue_display(raw_venue, venue_match) if venue_match else raw_venue
    key = normalized_compare_value
    same_city = not record.city or key(record.city) in {key(raw_city), key(city)}
    same_venue = not record.venue or key(record.venue) in {key(raw_venue), key(venue)}
    if not (same_city and same_venue and (not record.region or record.region == region)
            and (not record.country or record.country in {"USA", "United States"})):
        return
    # An already structured, matching place is sufficient even when databases
    # are unavailable; otherwise require positive catalog evidence for both.
    if not (city_known and venue_match) and not (record.venue and record.city and record.region == region):
        return
    record.venue = record.venue or venue
    # Keep valid raw aliases except the established, explicitly qualified SF
    # shorthand; normalize the comma/spacing from the components.
    record.city = city if not record.city or key(record.city) == key(raw_city) else record.city
    record.region = region
    record.country = ""
    record.location = _join_location(record.city, region, "")
    record.show_name = _build_show_name(record)
    for field in ("venue", "city", "region"):
        record.evidence.setdefault(field, []).append(Candidate(getattr(record, field), "dotted_trading_leaf", 70))
    record.observations.append(f"explicit dotted trading place recognized; excluded non-parenthesized technical tail: {note}")


def _preserve_corroborated_trading_notes(config, record: ShowMetadata) -> None:
    """Move proven technical codes into notes, not venue or artist fields.

    Selected setlist must independently confirm the exact date and location.
    The legacy compact artist alias is never invented. If the DB does not
    authorize expanding it, retain the entire original compact code.
    """
    if record.show_in_conflict or not (record.artist and _is_exact_yyyy_mm_dd_date(record.date) and record.venue and record.city and record.setlist_file):
        return
    leaf = strip_classification_markers(record.main_dir_name)
    compact = compact_source_leaf(leaf)
    analog = re.search(r"(?i)(?<!\w)aau[-_ .](?P<gen>\d{1,2})\.?(?=\s)", leaf)
    if not (compact or analog):
        return
    dates = _collect_setlist_date_matches({"setlist_file": record.setlist_file})
    if len(dates) != 1 or dates[0]["normalized"] != record.date:
        return
    header = extract_setlist_venue_location(record.setlist_file, getattr(config, "tlo_dbs_dir", ""))
    if not (header.artist and header.venue and header.city
            and _metadata_values_equivalent(record.venue, header.venue)
            and _metadata_values_equivalent(record.city, header.city)):
        return
    if record.region and header.region and record.region.casefold() != header.region.casefold():
        return
    resolved_artist = _corroborated_artist_tokens(record.artist)
    header_artist = _corroborated_artist_tokens(header.artist)
    if resolved_artist != header_artist and not (analog and len(resolved_artist) >= 2
            and header_artist[:len(resolved_artist)] == resolved_artist
            and header_artist[len(resolved_artist):len(resolved_artist)+1] == ["and"]):
        return
    text = _read_text_for_date_fallback(record.setlist_file)
    header_text = "\n".join(_setlist_content_lines_for_date(text, limit=80))
    # Source/mastering notes may follow the date; bound raw evidence to the
    # initial 40 nonempty lines, stopping before a real song-list boundary.
    early = []
    for line in text.splitlines()[:80]:
        if is_setlist_metadata_scan_boundary(line):
            break
        if line.strip():
            early.append(line)
        if len(early) >= 40:
            break
    raw_source = "\n".join(early) or header_text
    note = ""
    if analog:
        if record.date not in leaf or not _artist_agrees_with_leading_show_folder(record.artist, leaf):
            return
        generation = re.search(r"(?im)^\s*gen(?:eration)?\s*:\s*(\d{1,2})(?:st|nd|rd|dr|th)?\b", raw_source)
        if not generation or int(generation[1]) != int(analog["gen"]):
            return
        if not re.search(r"(?im)^\s*source\s*:\s*analog(?:ue)?\s+audience\b", raw_source):
            return
        note = analog.group(0).rstrip(".")
        # Do not mistake the literal recording designation for a venue.
        if normalized_compare_value(record.venue) == normalized_compare_value(note):
            return
    elif compact:
        if compact["date"] != date.fromisoformat(record.date).strftime("%y%m%d"):
            return
        if not re.search(r"(?im)^\s*source\s*:\s*" + re.escape(compact["source"]) + r"\b", raw_source):
            return
        if record.verified_rename_prefix and record.verified_rename_prefix.casefold() == compact["prefix"].casefold():
            note = compact_ws(" ".join([compact["source"], compact["mic"] or "",
                                        compact["format"] if compact["format"].casefold() == "flac24" else ""]))
        else:
            note = compact.group(0)
    if note:
        record.parentheticals = _merge_parenthetical_items(record.parentheticals, f"({note})")
        record.show_name = _append_parentheticals_to_show_name(
            _build_show_name(record), record.parentheticals)
        record.observations.append(f"selected setlist confirmed source code; preserved as recording note: {note}")


def _extract_metadata_for_group(config, group: dict, artist_matcher: Optional[ArtistMatcher]) -> Tuple[ShowMetadata, List[Dict[str, str]], List[str]]:
    if getattr(config, "compliant", False):
        return _extract_metadata_for_group_compliant(config, group, artist_matcher)

    record = ShowMetadata(
        group_number=group["group_number"],
        main_dir_name=group["main_dir_name"],
        main_dir_path=group["main_dir_path"],
        setlist_file=group.get("setlist_file", ""),
        music_file_count=group.get("music_file_count", 0),
        setlist_files=list(group.get("setlist_files", []) or ([group.get("setlist_file", "")] if group.get("setlist_file") else [])),
        music_dirs=list(group.get("music_dirs", []) or ([group.get("main_dir_path", "")] if group.get("main_dir_path") else [])),
        volume_label=(getattr(config, "current_volume_label", "") or "").strip(),
        flac_tag_samples=group.get("flac_tag_samples", []),
        flac_tag_artist_values=group.get("flac_tag_artist_values", []),
        flac_tag_album_values=group.get("flac_tag_album_values", []),
        flac_tag_albumartist_values=group.get("flac_tag_albumartist_values", []),
        flac_tag_date_values=group.get("flac_tag_date_values", []),
        parentheticals=_group_trailing_parentheticals(group),
    )

    evidence: Dict[str, List[Candidate]] = {}
    conflicts: List[str] = []
    observations: List[str] = []
    unresolved_reasons: List[str] = []
    date_matches: List[Dict[str, str]] = []

    required_matches, optional_matches = _collect_pattern_matches_for_group(group, artist_matcher)
    string_date_string_found = bool(required_matches)
    string_date_found = bool(optional_matches)
    pattern_matches = required_matches if required_matches else optional_matches
    abbreviation_matches = _abbreviation_pattern_matches(pattern_matches)
    strong_pattern_matches = _non_abbreviation_pattern_matches(pattern_matches)
    abbreviation_exclude_paths = _abbreviation_pattern_paths(pattern_matches)

    if not string_date_string_found and not string_date_found:
        observations.append("unable to find String1 Date String2 or String1 Date in path")

    pattern_artist = ""
    deferred_tag_artist = ""
    deferred_tag_source = ""
    dash_album_match: Optional[Dict[str, str]] = None
    dash_album_mode = False
    comma_city_match: Optional[Dict[str, str]] = None
    artist_place_date_technical_suffix_match: Optional[Dict[str, object]] = None
    artist_place_date_technical_suffix_hint_kind = ""
    aggregate_album_name = compact_ws(group.get("aggregate_album_name", ""))
    if aggregate_album_name:
        observations.append(f"wrapper-suffixed related folders aggregated as album: {aggregate_album_name}")

    # The artist can precede a venue and city before the date.  In that
    # arrangement, neither String1 nor String2 is a reliable metadata field.
    # Check the selected local setlist before using the generic path pattern.
    setlist_place_date = None
    if not config.current_slam and not aggregate_album_name:
        setlist_place_date = _match_setlist_confirmed_artist_place_date(
            group, config, artist_matcher, observations
        ) or _match_db_artist_venue_city_date_without_string2(group, config, artist_matcher) \
          or _match_catalog_artist_venue_city_date(group, config, artist_matcher)
    if setlist_place_date:
        record.artist = setlist_place_date["artist"]
        record.date = setlist_place_date["date"]
        record.venue = setlist_place_date["venue"]
        record.city = setlist_place_date["city"]
        record.region = setlist_place_date["region"]
        record.country = setlist_place_date["country"]
        record.location = _join_location(record.city, record.region, record.country)
        record.artist_not_in_database = setlist_place_date["artist_not_in_db"]
        date_matches.append({
            "raw": record.date, "normalized": record.date,
            "part": record.main_dir_name, "part_path": record.main_dir_path,
            "source": "setlist_confirmed_artist_place_date",
        })
        for name, value in (("artist", record.artist), ("date", record.date),
                            ("venue", record.venue), ("city", record.city),
                            ("region", record.region), ("country", record.country)):
            if value:
                evidence.setdefault(name, []).append(Candidate(value, "setlist_confirmed_artist_place_date", 90))
        path_mode = ("DB-confirmed Artist Venue City Date without String2" if
                     setlist_place_date["source"] == "db_artist_venue_city_date_no_string2" else
                     "DB-confirmed catalog Venue City Date" if
                     setlist_place_date["source"] == "db_artist_catalog_city_date" else
                     "setlist-confirmed Artist Venue City Date")
        observations.append(
            f"{path_mode} fallback: ignored unreliable String1/String2 split; "
            f"{record.artist} | {record.date} | {record.venue} | {record.location}"
        )
        if record.artist_not_in_database:
            observations.append(f"artist not in Artist DB; independent setlist and folder agreement: {record.artist}")
        # Do not later parse the collector's tail after the date as String2.
        required_matches = []
        optional_matches = []
        pattern_matches = []
        abbreviation_matches = []
        strong_pattern_matches = []
        abbreviation_exclude_paths = set()
        string_date_string_found = False
        string_date_found = False

    if config.current_slam:
        record.artist = config.current_slam.strip()
        evidence.setdefault("artist", []).append(Candidate(record.artist, "slam_override", 100))
        if not string_date_string_found:
            dash_album_match = _find_string_dash_string_match(group, artist_matcher)
    else:
        _blank_unusable_artist_tags_for_noncompliant(record, observations, artist_matcher)
        # Tag artist metadata is deliberately deferred until structural path and
        # selected-setlist evidence have had the opportunity to identify the
        # group. A single stale/foreign FLAC tag must not override a coherent
        # folder/filename/setlist identity merely because the tag happens to be
        # a valid Artist DB entry.
        deferred_tag_artist, deferred_tag_source = _selected_artist_tag_candidate(record, artist_matcher, observations)
        if deferred_tag_artist:
            deferred_lookup_term, _deferred_qualifier = _split_terminal_performance_qualifier_from_artist(deferred_tag_artist)
            deferred_detail, _deferred_apostrophe = _lookup_artist_detail_with_apostrophe_fallback(
                deferred_lookup_term, artist_matcher
            )
            if deferred_detail["status"] != "matched":
                observations.append(
                    f"deferring raw tag artist while path/setlist evidence is checked: {deferred_tag_artist}"
                )

        # Build 621: a literal comma after a uniquely matched artist gives a
        # usable City boundary, even when the terminal numeric date is
        # ambiguous.  Do not select a date here; let selected setlist evidence
        # and the bounded online candidate comparison do so later.
        if not record.artist and not setlist_place_date and not aggregate_album_name and len(conflicts) == 0:
            comma_city_match = _match_comma_artist_city_date(group, artist_matcher, config)
            if comma_city_match:
                record.artist = comma_city_match["artist"]
                record.city = comma_city_match["city"]
                record.location = record.city
                evidence.setdefault("artist", []).append(Candidate(record.artist, "comma_artist_city_date", 76))
                evidence.setdefault("city", []).append(Candidate(record.city, "comma_artist_city_date", 65))
                observations.append(
                    f"guarded Artist, City Date fallback: {record.artist} | {record.city} | "
                    f"date token {comma_city_match['raw_date']} awaiting validation"
                )

        # A terminal date after an explicit performance preposition is not a
        # generic String1 Date artist boundary.  Parse the full DB artist
        # prefix and the remaining place before the dash-album fallback can
        # misclassify 'Live at ...' as an album.
        anchored_place_date = None
        if not record.artist and not setlist_place_date and not aggregate_album_name and len(conflicts) == 0:
            anchored_place_date = _apply_anchored_artist_place_before_date(
                config, group, record, evidence, observations, artist_matcher
            )
            if anchored_place_date:
                date_matches.append({
                    "raw": anchored_place_date["date_raw"],
                    "normalized": anchored_place_date["date_norm"],
                    "part": anchored_place_date["part"],
                    "part_path": anchored_place_date["part_path"],
                    "source": "anchored_artist_place_date",
                })

        if not string_date_string_found and not anchored_place_date:
            if record.artist:
                dash_album_match = _find_string_dash_string_match(group)
            else:
                dash_artist, dash_album_match = _resolve_noncompliant_from_string_dash_string(
                    group,
                    artist_matcher,
                    evidence,
                    conflicts,
                    observations,
                    config=config,
                )
                if dash_artist:
                    record.artist = dash_artist

        if not record.artist and not dash_album_match and pattern_matches:
            if abbreviation_matches:
                conflict_count_before_path_artist = len(conflicts)
                path_artist_before_abbreviation = _resolve_artist_from_path_before_abbreviation(
                    group,
                    pattern_matches,
                    artist_matcher,
                    evidence,
                    conflicts,
                    config=config,
                )
                if path_artist_before_abbreviation:
                    record.artist = path_artist_before_abbreviation
                    observations.append(
                        "artist-no-space-date abbreviation found; using DB-backed artist found elsewhere in path instead: "
                        f"{path_artist_before_abbreviation}"
                    )
                elif len(conflicts) == conflict_count_before_path_artist:
                    observations.append(
                        "artist-no-space-date abbreviation found; deferring the short prefix until stronger artist sources are exhausted"
                    )
            if not record.artist and len(conflicts) == 0 and strong_pattern_matches:
                pattern_artist, _lookups = _resolve_artist_from_pattern_matches(
                    strong_pattern_matches, artist_matcher, evidence, conflicts, config=config
                )
                record.artist = pattern_artist
        date_artist_venue_location_match: Optional[Dict[str, object]] = None
        if not dash_album_match and not setlist_place_date and len(conflicts) == 0:
            date_artist_venue_location_match = _apply_date_artist_venue_location_path(
                config,
                group,
                record,
                evidence,
                conflicts,
                observations,
                artist_matcher,
            )
            if date_artist_venue_location_match:
                date_matches.append({
                    "raw": str(date_artist_venue_location_match["date_raw"]),
                    "normalized": record.date,
                    "part": str(date_artist_venue_location_match["part"]),
                    "part_path": str(date_artist_venue_location_match["part_path"]),
                    "source": "date_artist_venue_location",
                })

        if not dash_album_match and not setlist_place_date and len(conflicts) == 0 and not date_artist_venue_location_match:
            artist_place_date_technical_suffix_match = _apply_artist_place_date_technical_suffix_path(
                config,
                group,
                record,
                evidence,
                conflicts,
                observations,
                artist_matcher,
            )
            if artist_place_date_technical_suffix_match:
                date_matches.append({
                    "raw": str(artist_place_date_technical_suffix_match["date_raw"]),
                    "normalized": str(artist_place_date_technical_suffix_match["date_norm"]),
                    "part": str(artist_place_date_technical_suffix_match["part"]),
                    "part_path": str(artist_place_date_technical_suffix_match["part_path"]),
                    "source": "artist_place_date_technical_suffix",
                })

        if not record.artist and not dash_album_match and len(conflicts) == 0:
            if not string_date_string_found and string_date_found:
                observations.append("String1 Date retry match found in path")
            record.artist = _resolve_artist_from_subdirs(
                group,
                artist_matcher,
                evidence,
                conflicts,
                pattern_artist=pattern_artist,
                exclude_part_paths=abbreviation_exclude_paths,
                config=config,
            )

    if aggregate_album_name and not dash_album_match and not string_date_string_found:
        if not record.artist and len(conflicts) == 0:
            record.artist = _resolve_artist_from_subdirs(
                group,
                artist_matcher,
                evidence,
                conflicts,
                pattern_artist=pattern_artist,
                exclude_part_paths=abbreviation_exclude_paths,
                config=config,
            )
        if record.artist:
            dash_album_mode = True
            record.album_name = aggregate_album_name
            evidence.setdefault("album", []).append(Candidate(aggregate_album_name, "wrapper_part_aggregation", 72))
            observations.append("non-compliant wrapper-part aggregation matched: stripped folder base treated as album name; no date assigned")

    dash_album_match, dash_album_mode = _resolve_dash_album_or_performance_before_date_resolution(
        record, dash_album_match, evidence, date_matches, observations
    )

    tag_date_matches = _collect_tag_date_candidates(record)
    date_candidates: List[Dict[str, str]] = []
    chosen_string2_match: Optional[Dict[str, str]] = None

    if not dash_album_mode:
        if record.date:
            if pattern_matches:
                for match in pattern_matches:
                    if match.get("date_norm") == record.date and match.get("string2"):
                        chosen_string2_match = match
                        break
        elif pattern_matches:
            for match in pattern_matches:
                item = {
                    "raw": match["date_raw"],
                    "normalized": match["date_norm"],
                    "part": match["part"],
                    "part_path": match["part_path"],
                    "source": "path_pattern",
                }
                for key in ("date_order", "needs_setlist_confirmation"):
                    if match.get(key):
                        item[key] = match[key]
                date_candidates.append(item)
            if comma_city_match:
                _add_optional_dmy_candidate(date_candidates, comma_city_match["raw_date"])
            record.date, date_matches = _resolve_date_with_structural_precedence(
                group, date_candidates, tag_date_matches, evidence, conflicts, observations,
                "date conflict across path pattern matches",
            )
            if record.date:
                for match in required_matches:
                    if match.get("date_norm") == record.date and match.get("string2"):
                        chosen_string2_match = match
                        break
        else:
            path_date_only = _collect_path_date_matches(group, artist_matcher)
            if path_date_only:
                record.date, date_matches = _resolve_date_with_structural_precedence(
                    group, path_date_only, tag_date_matches, evidence, conflicts, observations,
                    "date conflict across path parts",
                )
            else:
                if tag_date_matches:
                    record.date, date_matches = _resolve_date_from_candidates_with_setlist_validation(group, tag_date_matches, evidence, conflicts, "date conflict across DATE tags", observations)
                if not record.date:
                    filename_date_matches = _collect_filename_date_matches(group)
                    if filename_date_matches:
                        record.date, date_matches = _resolve_date_from_candidates_with_setlist_validation(group, filename_date_matches, evidence, conflicts, "date conflict across music filenames", observations)
                    else:
                        setlist_date_matches = []
                        if not any("date conflict" in conflict.lower() for conflict in conflicts):
                            setlist_date_matches = _collect_setlist_date_matches(group)
                        if setlist_date_matches:
                            record.date, date_matches = _resolve_date_from_candidates(
                                setlist_date_matches,
                                evidence,
                                conflicts,
                                "date conflict across setlist files",
                            )
                            if record.date:
                                observations.append("date fallback used selected setlist file contents")
                            else:
                                observations.append("setlist date fallback found conflicting dates")
                        else:
                            observations.append("unable to identify date in path, DATE tags, music filenames, or setlist file")

        # Build 621: compare each plausible interpretation of one ambiguous
        # terminal numeric date only AFTER the selected-setlist resolver has
        # declined to choose.  Keep unrelated conflict flags intact.
        for date_conflict in ("date conflict across path pattern matches", "date conflict across path parts"):
            if (not record.date and date_conflict in conflicts and record.artist
                    and not _conflicting_tag_dates(record, date_matches, tag_date_matches)):
                online_date = _resolve_ambiguous_dates_from_online(
                    config, record, group, date_matches, evidence, observations
                )
                if online_date:
                    record.date = online_date
                    conflicts.remove(date_conflict)
                    date_matches.append({"raw": online_date, "normalized": online_date,
                                         "source": "ambiguous_date_online_corroboration"})
                break

        if chosen_string2_match:
            _apply_string2_to_record(record, chosen_string2_match, evidence,
                                     str(getattr(config, "tlo_dbs_dir", "") or ""))

        artist_place_date_technical_suffix_hint_kind = _apply_pre_date_place_hint_strong_fields(
            config,
            record,
            artist_place_date_technical_suffix_match,
            evidence,
            observations,
        )

        pending_tag_date_conflict = (
            _conflicting_tag_dates(record, date_matches, tag_date_matches)
            if getattr(config, "etree_lookup", False) or getattr(config, "setlistfm_lookup", False)
            else []
        )
        etree_success = False
        etree_lookup_key = None
        if not pending_tag_date_conflict and not dash_album_mode and record.artist and record.date:
            etree_lookup_key = _online_lookup_key(record)
            etree_success = _apply_etree_lookup_to_record(config, record, evidence, observations)

        _apply_setlist_metadata_to_noncompliant_record(config, record, evidence, observations, artist_matcher, conflicts)
        if not record.artist or _raw_artist_fallback_only(record, evidence):
            filename_artist = _resolve_artist_from_setlist_filename(record, artist_matcher, evidence, observations, config=config)
            if filename_artist:
                record.artist = filename_artist

        if not record.artist and deferred_tag_artist:
            resolved_tag_artist = _resolve_artist_from_tags(
                record, artist_matcher, evidence, conflicts, observations, config=config, allow_unmatched=False
            )
            if resolved_tag_artist:
                record.artist = resolved_tag_artist
                observations.append(
                    f"no stronger path or selected-setlist artist identified; using DB-backed deferred tag artist: {record.artist}"
                )
            else:
                record.artist = deferred_tag_artist
                evidence.setdefault("artist", []).append(
                    Candidate(record.artist, f"{deferred_tag_source}_unmatched:{deferred_tag_artist}", 45)
                )
                observations.append(
                    f"no DB-backed path or explicit setlist artist identified; using deferred raw tag artist: {deferred_tag_artist}"
                )
            # A tag-derived artist may still enable online venue/location lookup,
            # but only after stronger local artist evidence has failed.
            if not pending_tag_date_conflict and not dash_album_mode and record.date and not etree_success:
                etree_lookup_key = _online_lookup_key(record)
                etree_success = _apply_etree_lookup_to_record(config, record, evidence, observations)

        if not pending_tag_date_conflict and not dash_album_mode:
            etree_success, etree_lookup_key = _apply_setlistfm_only_after_etree_fallback(
                config, record, evidence, observations, etree_success, etree_lookup_key
            )

        # Build 619: online/setlist sources retain precedence.  Only when
        # none supplied place fields may the explicit at/in path contribute a
        # conservative right-anchored city/venue inference.  Do not combine a
        # guessed city with an independently populated venue or location.
        if (
            anchored_place_date and not dash_album_mode and
            not any((record.venue, record.city, record.region, record.country, record.location))
        ):
            inferred_venue, inferred_city, inference_source = _infer_anchored_city_suffix(
                config, anchored_place_date.get("place_raw", ""),
                anchored_place_date.get("preposition", ""), artist_matcher,
            )
            if inferred_city:
                record.venue = inferred_venue
                record.city = inferred_city
                record.location = _join_location(record.city, "", "")
                if inferred_venue:
                    evidence.setdefault("venue", []).append(Candidate(inferred_venue, "anchored_city_suffix_inference", 38))
                evidence.setdefault("city", []).append(Candidate(inferred_city, "anchored_city_suffix_inference", 38))
                observations.append(
                    "medium-confidence right-to-left venue/city inference "
                    f"after online/setlist lookups ({inference_source}): "
                    f"place={anchored_place_date.get('place_raw', '')!r}; "
                    f"venue={inferred_venue!r}; city={inferred_city!r}; no state inferred"
                )

        _apply_pre_date_place_hint_last_resort(
            record,
            artist_place_date_technical_suffix_match,
            artist_place_date_technical_suffix_hint_kind,
            evidence,
            observations,
        )

        if not record.artist:
            date_string3_artist, date_string3_date, date_string3_raw = _resolve_artist_from_date_string3(group, artist_matcher, evidence, conflicts, config=config)
            if date_string3_artist:
                record.artist = date_string3_artist
                if not record.date:
                    record.date = date_string3_date
                    date_matches.append({"raw": date_string3_raw or date_string3_date, "normalized": date_string3_date, "part": group["main_dir_path"], "source": "date_string3"})

        # A short no-space-date prefix (for example, the kind of artist
        # abbreviation commonly carried at the front of traded-music file
        # names) is deliberately the final local artist fallback.  It must not
        # drive eTree/setlist.fm lookup until path, setlist, tags, and the other
        # structured artist fallbacks have all failed.
        if not record.artist and abbreviation_matches and (
            not conflicts or (pending_tag_date_conflict and all("date conflict" in item.casefold() for item in conflicts))
        ):
            abbreviation_artist, _abbr_lookups = _resolve_artist_from_pattern_matches(
                abbreviation_matches,
                artist_matcher,
                evidence,
                conflicts,
                config=config,
                abbreviation_last_resort=True,
            )
            if abbreviation_artist:
                record.artist = abbreviation_artist
                raw_abbreviations = _unique_preserve([
                    compact_ws(match.get("string1", "")) for match in abbreviation_matches if compact_ws(match.get("string1", ""))
                ])
                observations.append(
                    "no stronger artist evidence found; using short artist abbreviation as last resort: "
                    + (", ".join(raw_abbreviations) if raw_abbreviations else abbreviation_artist)
                    + f" -> {abbreviation_artist}"
                )

                # If online lookup is enabled and the performance date is
                # usable, a successful artist/date lookup provides an
                # additional confirmation of the weak abbreviation before the
                # final metadata is emitted.
                abbreviation_confirmed_online = False
                if not pending_tag_date_conflict and record.date and _is_exact_yyyy_mm_dd_date(record.date):
                    if getattr(config, "etree_lookup", False):
                        abbreviation_confirmed_online = _apply_etree_lookup_to_record(
                            config, record, evidence, observations
                        )
                        if abbreviation_confirmed_online:
                            observations.append(
                                f"last-resort artist abbreviation confirmed by eTreeDB for {record.artist} on {record.date}"
                            )
                    if not abbreviation_confirmed_online and getattr(config, "setlistfm_lookup", False):
                        abbreviation_confirmed_online = _apply_setlistfm_lookup_to_record(
                            config, record, evidence, observations
                        )
                        if abbreviation_confirmed_online:
                            observations.append(
                                f"last-resort artist abbreviation confirmed by setlist.fm for {record.artist} on {record.date}"
                            )
                if not abbreviation_confirmed_online:
                    observations.append(
                        "last-resort artist abbreviation remained unconfirmed by stronger local or enabled online evidence"
                    )
        if pending_tag_date_conflict:
            _resolve_tag_date_conflict(config, record, group, pending_tag_date_conflict,
                                       date_matches, evidence, conflicts, observations)
    else:
        # Even album-style String1 - String2 folders may have selected setlist
        # files with explicit Artist:/Date:/Venue:/Location: labels. Apply the
        # same non-compliant source order: path, eTreeDB, setlist metadata,
        # setlist.fm. Each source fills blanks only and logs non-equivalent
        # disagreements without overwriting.
        etree_success = False
        etree_lookup_key = None
        album_conflict_dates = (
            _conflicting_tag_dates(record, date_matches, tag_date_matches)
            if (getattr(config, "etree_lookup", False) or getattr(config, "setlistfm_lookup", False))
            and _is_exact_yyyy_mm_dd_date(record.date) else []
        )
        if record.artist and record.date and not album_conflict_dates:
            etree_lookup_key = _online_lookup_key(record)
            etree_success = _apply_etree_lookup_to_record(config, record, evidence, observations)
        _apply_setlist_metadata_to_noncompliant_record(config, record, evidence, observations, artist_matcher, conflicts)
        if not record.artist or _raw_artist_fallback_only(record, evidence):
            filename_artist = _resolve_artist_from_setlist_filename(record, artist_matcher, evidence, observations, config=config)
            if filename_artist:
                record.artist = filename_artist
        if not record.artist and deferred_tag_artist:
            record.artist = deferred_tag_artist
            evidence.setdefault("artist", []).append(
                Candidate(record.artist, f"{deferred_tag_source}_unmatched:{deferred_tag_artist}", 45)
            )
            observations.append(
                f"no DB-backed path or explicit setlist artist identified; using deferred raw tag artist: {deferred_tag_artist}"
            )
        if not record.date:
            setlist_date_matches = _collect_setlist_date_matches(group)
            if setlist_date_matches:
                record.date, date_matches = _resolve_date_from_candidates(
                    setlist_date_matches,
                    evidence,
                    conflicts,
                    "date conflict across setlist files",
                )
                if record.date:
                    observations.append("date fallback used selected setlist file contents in String1 - String2 album mode")
        if getattr(config, "etree_lookup", False) or getattr(config, "setlistfm_lookup", False):
            if _is_exact_yyyy_mm_dd_date(record.date):
                album_conflict_dates = _conflicting_tag_dates(record, date_matches, tag_date_matches)
        if album_conflict_dates:
            _resolve_tag_date_conflict(config, record, group, album_conflict_dates,
                                       date_matches, evidence, conflicts, observations)
            # A known conflicting performance must not fall back to an album
            # name that would allow tagging/transfer despite the unresolved date.
            if not record.date:
                dash_album_mode = False
        else:
            etree_success, etree_lookup_key = _apply_setlistfm_only_after_etree_fallback(
                config, record, evidence, observations, etree_success, etree_lookup_key
            )

    path_qualifier = _detect_qualifier([record.main_dir_name, record.main_dir_path])
    if path_qualifier:
        record.qualifier = path_qualifier
        if not any(
            normalized_compare_value(candidate.value) == normalized_compare_value(path_qualifier)
            for candidate in evidence.get("qualifier", [])
        ):
            evidence.setdefault("qualifier", []).append(Candidate(record.qualifier, "path", 15))
    record.is_24_bit = _detect_24_bit([record.main_dir_name, record.main_dir_path] + list(_iter_group_media_files(group)))

    if not dash_album_mode and not aggregate_album_name:
        _apply_reverse_artist_lookup(config, record, artist_matcher, evidence, conflicts, observations)
    if record.artist and record.setlist_file:
        context = tribute_context(record.setlist_file)
        if context and not context.performer:
            subject = _corroborated_artist_tokens(context.honoree)
            current = _corroborated_artist_tokens(record.artist)
            if current and subject[:len(current)] == current:
                observations.append("unresolved tribute performer; honoree rejected")
                record.artist = ""
    if record.artist and _obviously_nonartist_tag_reason(record.artist, artist_matcher):
        observations.append(f"invalid non-compliant artist rejected: {record.artist}")
        record.artist = ""
    if not record.artist:
        unresolved_reasons.append("unable to identify artist")
    _apply_city_catalog_last_resort(config, record, artist_matcher, evidence, observations)
    _apply_selected_day_range_parenthetical(record, date_matches, observations)
    if record.artist and not _as_is_artist_name(config):
        status, masters = lookup_artist_master_with_status(record.artist, artist_matcher)
        if status == "matched" and len(masters) == 1 and record.artist.casefold() == masters[0].casefold():
            record.artist = masters[0]
    _apply_proper_grammar_artist_output(config, record, artist_matcher, observations)
    if not dash_album_mode:
        _apply_venue_catalog(config, record, evidence, observations, allow_path_fallback=True)
    if dash_album_mode:
        if _dash_album_mode_should_use_structured_show_name(record, evidence):
            record.show_name = _build_show_name(record)
            observations.append("dash-album show name rebuilt from structured date/venue metadata to match generated setlist filename")
        else:
            record.show_name = _build_dash_album_show_name(record)
    else:
        if not record.date and not any("date conflict" in conflict.lower() for conflict in conflicts):
            record.date = "xxxx-xx-xx"
        _apply_unknown_date_descriptor_fallback(record, observations)
        if record.artist and record.date:
            record.show_name = _build_show_name(record)
    record.show_name = _append_parentheticals_to_show_name(record.show_name, record.parentheticals)
    if not record.show_name:
        unresolved_reasons.append("unable to create show name")

    _mark_terminal_suffix_fallback_artist_not_in_database(record, artist_matcher, observations)
    record.evidence = evidence
    record.conflicts = _unique_preserve(conflicts)
    record.observations = _unique_preserve(observations)
    record.show_in_conflict = bool(record.conflicts)
    previous_place = (record.venue, record.city, record.region, record.country, record.location)
    _protect_explicit_regionless_place(config, record)
    if not dash_album_mode:
        _apply_venue_catalog(config, record, evidence, observations)
        record.observations = _unique_preserve(observations)
    if previous_place != (record.venue, record.city, record.region, record.country, record.location) and record.artist and record.date:
        # Recompose only when explicit, independently known venue evidence was
        # recovered. Never rewrite a previously valid show name gratuitously.
        record.show_name = _build_show_name(record)
    if not dash_album_mode and not record.show_in_conflict:
        _protect_embedded_recording_duration(record)
    _protect_numbered_show_identity(record)
    _record_verified_rename_prefix(record, artist_matcher)
    if not dash_album_mode:
        _preserve_corroborated_trading_notes(config, record)
        _normalize_dotted_place_trading_leaf(config, record)
    _normalize_record_ascii_for_output(record)
    if not dash_album_mode:
        _apply_resolved_event(record, config, group)
    record.show_name = strip_classification_markers(record.show_name)
    record.parentheticals = strip_classification_markers(record.parentheticals)
    return record, date_matches, _unique_preserve(unresolved_reasons + record.conflicts)





def _representative_music_file_for_complete_log(group: dict) -> str:
    for key in ("music_sample_files", "music_files"):
        for path_name in group.get(key, []) or []:
            clean = os.path.normpath(str(path_name or ""))
            if clean:
                return clean
    for music_dir in group.get("music_dirs", []) or []:
        clean_dir = os.path.normpath(str(music_dir or ""))
        if not clean_dir or not os.path.isdir(clean_dir):
            continue
        try:
            names = sorted(os.listdir(clean_dir), key=lambda value: value.lower())
        except OSError:
            continue
        for name in names:
            candidate = os.path.join(clean_dir, name)
            if os.path.isfile(candidate):
                return os.path.normpath(candidate)
    return ""


def _physical_path_is_same_or_under(path_name: str, root_path: str) -> bool:
    if not path_name or not root_path:
        return False
    try:
        path_norm = os.path.normcase(os.path.abspath(os.path.normpath(path_name)))
        root_norm = os.path.normcase(os.path.abspath(os.path.normpath(root_path)))
        return os.path.commonpath([path_norm, root_norm]) == root_norm
    except (OSError, ValueError):
        return False


def _replace_complete_paths_log_with_inventory_samples(config, groups: Sequence[dict], source_root: str = "") -> None:
    """Replace this run's original-path samples with current inventory samples.

    Phase 1 records the original source path before Stage 3 can move or rename
    folders.  Copy/Delete Original and in-place Rename Compliantly therefore
    replace those source samples with representative paths from the final
    inventoried locations while preserving unrelated existing log entries.
    """
    log_path = getattr(getattr(config, "logs", None), "paths", None)
    complete_path = getattr(log_path, "complete_paths", "") if log_path is not None else ""
    if not complete_path:
        return
    samples = []
    seen = set()
    for group in groups or []:
        sample = _representative_music_file_for_complete_log(group)
        if not sample:
            continue
        sample = os.path.normpath(sample)
        key = os.path.normcase(sample)
        if key in seen:
            continue
        seen.add(key)
        samples.append(sample)
    if not samples:
        return
    try:
        with open(complete_path, "r", encoding="utf-8", errors="ignore") as infile:
            lines = infile.readlines()
    except OSError:
        lines = []
    header = []
    body_start = len(lines)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("SEARCH_PATH:"):
            header.append(line)
            continue
        body_start = index
        break
    body = lines[body_start:] if body_start < len(lines) else []
    preserved = []
    for line in body:
        clean = line.strip()
        if not clean:
            continue
        key = os.path.normcase(os.path.normpath(clean))
        if key in seen:
            continue
        if source_root and _physical_path_is_same_or_under(clean, source_root):
            continue
        preserved.append(os.path.normpath(clean))
    if header and header[-1].strip():
        header.append("\n")
    with open(complete_path, "w", encoding="utf-8", newline="\n") as outfile:
        outfile.writelines(header)
        for line in preserved:
            outfile.write(line + "\n")
        for sample in samples:
            outfile.write(sample + "\n")

def _record_is_unidentified_for_mutation(record, unresolved_reasons: Sequence[str]) -> bool:
    """Return True when the show should not be copied, moved, renamed, or tagged.

    Inventory output can still include unresolved/original-path records, but any
    operation that mutates the source tree must wait until a show name exists.
    """
    if not compact_ws(getattr(record, "show_name", "")):
        return True
    lowered = {compact_ws(reason).lower() for reason in (unresolved_reasons or [])}
    return any("unable to create show name" in reason for reason in lowered)


def _copy_delete_artist_problem(record, issues, matcher, config) -> str:
    if getattr(config, "compliant", False) or getattr(config, "current_slam", ""):
        return ""
    artist = compact_ws(getattr(record, "artist", ""))
    if not artist:
        return "unable to identify artist"
    if any("artist conflict" in str(reason).casefold() or "artist query collision" in str(reason).casefold()
           for reason in issues):
        return "artist identity is in conflict"
    status, _ = lookup_artist_master_with_status(artist, matcher)
    if status == "collision":
        return "artist alias is ambiguous in Artist DB"
    if status != "matched" and _raw_artist_fallback_only(record):
        return "artist not identified independently: only unmatched folder or audio-tag text"
    return ""


def _corruption_tag_write_check_enabled(config, tag_during_inventory: bool) -> bool:
    """Return whether pre-mutation corruption validation may write a probe tag."""
    return bool(tag_during_inventory and not getattr(config, "dry_run", False))


def _show_identity_collisions(extracted: Sequence[tuple]) -> set[int]:
    """Indices of separate groups with an identical final Show / ALBUM identity.

    Never let a previous group's tag/rename commit make a later collision
    irreversible. Index every planned identity before the first mutation.
    """
    by_identity: dict[str, list[int]] = {}
    for index, (record, _dates, _issues) in enumerate(extracted):
        name = compact_ws(getattr(record, "show_name", "") or "")
        if name:
            by_identity.setdefault(name.casefold(), []).append(index)
    return {index for positions in by_identity.values() if len(positions) > 1
            for index in positions}


def _copy_delete_issue(config, path, reason, *, status="skipped", unidentified=False, destination="", relationship=""):
    """An independent outcome stream survives omission of a metadata record."""
    entry = {"source": str(path), "destination": str(destination), "status": status,
             "reason": str(reason), "unidentified": bool(unidentified), "relationship": str(relationship)}
    config.current_search_copy_delete_outcomes.append(entry)
    log = config.logs.tag if status == "transferred" else config.logs.conflicts
    log("COPY_DELETE_OUTCOME_JSON: %s", json.dumps(entry, ensure_ascii=False))
    if status == "skipped":
        config.logs.conflicts("COPY_DELETE_FAILED_NOT_INVENTORIED: %s | %s", path, reason)


def _copy_delete_setlist_identity(record, matcher):
    """Independent artist and unambiguous performance date from a selected header."""
    if not record.setlist_file or not _is_exact_yyyy_mm_dd_date(record.date):
        return False
    status, masters = lookup_artist_master_with_status(record.artist, matcher)
    if status != "matched" or len(masters) != 1:
        return False
    # Check the selected file itself: stronger path/tag evidence can suppress
    # addition of an otherwise agreeing setlist evidence row.
    header = _unique_setlist_artist_header_prefix(record.setlist_file, matcher)
    lines = selected_artist_header_lines(record.setlist_file)
    for line in lines:
        label = explicit_metadata_match(line)
        raw = compact_ws(line).strip(" *#~_=")
        if label and label[0] in {"artist", "artists", "performer", "performers", "band"}:
            raw = label[1]
        line_status, line_masters = lookup_artist_master_with_status(raw, matcher)
        if line_status == "collision" or (line_status == "matched" and
                not any(_same_artist_component(m, masters[0]) for m in line_masters)):
            return False
    if not header:
        header = compact_ws(lines[0]).strip(" *#~_=") if lines else ""
    artist_status, artist_masters = lookup_artist_master_with_status(header, matcher)
    evidence_agrees = any(
        c.source.startswith("setlist_metadata:") and c.confidence >= 88
        for c in _matching_evidence_for_value(record.evidence, "artist", record.artist))
    if not evidence_agrees and not (artist_status == "matched" and len(artist_masters) == 1
                                    and _same_artist_component(artist_masters[0], masters[0])):
        return False
    rows = _ranked_setlist_date_matches(_setlist_content_lines_for_date(
        _read_text_for_date_fallback(record.setlist_file)))
    strong = [row["normalized"] for row in rows if int(row.get("setlist_date_score", "0")) >= 70]
    return record.date in strong and all(_dates_compatible(record.date, day) for day in strong)


def _copy_delete_collision_preservation(prepared, conflicts, matcher):
    """Identified recordings may transfer unchanged without asserting a relationship.

    Cohorts require agreeing sampled artist/album tags or an independent
    selected-setlist artist/date. A lone stale marker requires the latter.
    Contradictory artist samples, unresolved metadata, and overlapping sources
    remain blocked. Neutral labels never authorize a merge or deletion.
    """
    from tlo_relationships import physical_key
    by_name = {}
    used = {compact_ws(r.show_name).casefold() for r, _dates, _issues in prepared}
    for index in sorted(conflicts):
        record, _dates, _issues = prepared[index]
        if record.show_name:
            by_name.setdefault(compact_ws(record.show_name).casefold(), []).append(index)
    allowed = set()
    for indexes in by_name.values():
        paths = [physical_key(prepared[i][0].main_dir_path) for i in indexes]
        if len(set(paths)) != len(paths) or any(_is_path_below(a, b) for a in paths for b in paths if a != b):
            continue

        def corroborated(i):
            r, _dates, issues = prepared[i]
            if issues or r.show_in_conflict or not r.artist or not standard_ascii_text(r.artist):
                return False
            if lookup_artist_master_with_status(r.artist, matcher)[0] == "collision":
                return False
            samples = [v for v in r.flac_tag_artist_values if compact_ws(v)]
            albums = [v for v in r.flac_tag_album_values if compact_ws(v) and compact_ws(v).casefold() != "unknown"]
            for sample in samples:
                if _corroborated_artist_tokens(sample) == _corroborated_artist_tokens(r.artist):
                    continue
                status, masters = lookup_artist_master_with_status(sample, matcher)
                if status != "matched" or len(masters) != 1 or not _same_artist_component(masters[0], r.artist):
                    return False
            return (len(indexes) > 1 and bool(samples and albums)) or _copy_delete_setlist_identity(r, matcher)

        if not all(corroborated(i) for i in indexes):
            continue
        for i in indexes:
            r = prepared[i][0]
            base = compact_ws(r.show_name)
            ordinal = 1
            while f"{base} (collision{ordinal})".casefold() in used:
                ordinal += 1
            marker = f"(collision{ordinal})"
            r.show_name = f"{base} {marker}"
            used.add(r.show_name.casefold())
            r.parentheticals = _merge_parenthetical_items(r.parentheticals, marker)
            r.relationship_kind = "uncertain"
            r.relationship_suffix = compact_ws(f"{r.relationship_suffix} {marker}")
            r.relationship_reason = "identified show; recording relationship unverified; source tags preserved"
            allowed.add(i)
    return allowed


def _copy_delete_nested_children(groups):
    """Map one-based group index to all independently discovered descendants."""
    from tlo_relationships import physical_key
    indexes = {physical_key(g["main_dir_path"]): n for n, g in enumerate(groups, 1)}
    nested = {}
    for child, number in indexes.items():
        parent = os.path.dirname(child)
        while parent and parent != os.path.dirname(parent):
            if parent in indexes:
                nested.setdefault(indexes[parent], []).append(number)
            parent = os.path.dirname(parent)
    return nested


def process_groups_for_search_path_v2(config, artist_matcher: Optional[ArtistMatcher]) -> List[ShowMetadata]:
    groups = _build_groups_from_search_path(config, config.current_search_path)
    config.current_search_groups_prepared = len(groups)
    config.current_search_corruption_groups_removed = 0
    config.current_search_corruption_removed_paths = []
    config.current_search_copy_delete_outcomes = []
    console_print(config, f"Stage 2 complete: {config.current_search_path} | show groups prepared: {len(groups)}")
    console_print(config, f"Stage 3 starting: {config.current_search_path}")

    records: List[ShowMetadata] = []
    unresolved_paths: List[Tuple[str, str]] = []
    tag_in_place_during_inventory = bool(getattr(config, "tag_during_inventory", False))
    path_copy_destination = str(getattr(config, "current_path_copy_destination", "") or "").strip()
    path_copy_delete_destination = str(getattr(config, "current_path_copy_delete_destination", "") or "").strip()
    global_copy_delete_path = str(getattr(config, "tag_copy_and_delete_path", "") or "").strip()

    # A filled global Tag Copy and Delete Path overrides any per-path --/copy or
    # --/copy-delete directive.  Otherwise a per-path directive overrides the
    # global Tag Copy checkbox/destination for this one search path.
    tag_copy_and_delete_path = global_copy_delete_path or path_copy_delete_destination
    tag_copy_and_delete_enabled = bool(tag_copy_and_delete_path)
    if tag_copy_and_delete_enabled:
        config.tag_copy_and_delete_path = tag_copy_and_delete_path
        config.tag_copy_during_inventory = False
        config.tag_copy_destination = ""
        tag_copy_during_inventory = False
    elif path_copy_destination:
        config.tag_copy_and_delete_path = ""
        config.tag_copy_during_inventory = True
        config.tag_copy_destination = path_copy_destination
        tag_copy_during_inventory = True
    else:
        tag_copy_during_inventory = bool(getattr(config, "tag_copy_during_inventory", False))

    # A copy/copy-delete directive is an inventory-time tagging mode. Tag Copy
    # keeps inventory ownership with the original tree. Tag Copy/Delete Original
    # reads metadata from the original tree, transfers the show, then inventories
    # the transferred destination and tags that destination. Convert shn can also
    # be requested by itself; in that case the run converts SHN/SHNF files in the
    # inventoried folder without writing tags.
    tag_during_inventory = tag_in_place_during_inventory or tag_copy_during_inventory or tag_copy_and_delete_enabled
    convert_shn_without_tagging = bool(getattr(config, "convert_shn", False)) and not tag_during_inventory
    rename_in_place_only = bool(getattr(config, "rename_compliantly", False)) and not tag_during_inventory
    tag_totals = {"groups": 0, "tagged": 0, "skipped": 0, "errors": 0, "comma_item_folders": [], "comma_line_folders": []}
    shn_conversion_totals = {"groups": 0, "converted": 0, "errors": 0}
    copy_delete_inventory_groups: List[dict] = []
    renamed_inventory_groups: List[dict] = []
    rename_totals = {"renamed": 0, "skipped": 0}
    if bool(getattr(config, "deep_audio_check", False)):
        config.logs.tag("DEEP_AUDIO_CHECK: Reading and hashing/decoding every audio file can be very slow. Dry Run does not probe or decode files.")
    if tag_during_inventory:
        tag_mode = "copy-and-delete" if tag_copy_and_delete_enabled else ("copy" if tag_copy_during_inventory else "in-place")
        tag_destination = tag_copy_and_delete_path if tag_copy_and_delete_enabled else (getattr(config, "tag_copy_destination", "") if tag_copy_during_inventory else "")
        config.logs.tag(
            "TAG_DURING_INVENTORY: mode=%s | convert shn=%s | rename compliantly=%s | copy destination=%s",
            tag_mode,
            "yes" if bool(getattr(config, "convert_shn", False)) else "no",
            "yes" if bool(getattr(config, "rename_compliantly", False)) else "no",
            tag_destination,
        )
    else:
        config.logs.tag("TAG_DURING_INVENTORY: disabled")
    if convert_shn_without_tagging:
        config.logs.tag("CONVERT_SHN_DURING_INVENTORY: enabled | tagging=disabled")
    if rename_in_place_only:
        config.logs.tag("RENAME_COMPLIANTLY: enabled | mode=in-place | tagging=disabled")
    if tag_copy_and_delete_enabled:
        config.logs.tag("TAG_COPY_AND_DELETE: enabled | destination=%s", tag_copy_and_delete_path)

    # Metadata preflight is read-only. A first-come-first-tagged strategy is
    # unsafe: subsequent groups might resolve to the same Show/ALBUM. Resolve
    # all identities before any rename, transfer, SHN conversion, or tag write.
    prepared = []
    for group_number, group in enumerate(groups, start=1):
        throttle_point(config)
        group["group_number"] = group_number
        prepared.append(_extract_metadata_for_group(config, group, artist_matcher))
    from tlo_relationships import apply_relationship_plan, relationship_conflicts
    if getattr(config, "relationship_preflight_plan", None):
        apply_relationship_plan(config.relationship_preflight_plan, config.current_search_path,
                                prepared, groups, title_reader=read_record_titles)
    else:
        classify_recordings([entry[0] for entry in prepared], groups, title_reader=read_record_titles)
    conflicts = relationship_conflicts(prepared)
    preserve_only = _copy_delete_collision_preservation(prepared, conflicts, artist_matcher) if tag_copy_and_delete_enabled else set()
    conflicts -= preserve_only

    if (bool(getattr(config, "rename_compliantly", False))
            and not tag_copy_during_inventory and not tag_copy_and_delete_enabled
            and not bool(getattr(config, "dry_run", False))):
        from tlo_relationship_aggregation import apply_relationship_aggregations, preflight_aggregation_corruption
        blocked = conflicts | {i for i, (r, _d, issues) in enumerate(prepared)
                               if issues or _record_is_unidentified_for_mutation(r, issues)
                               or not standard_ascii_text(r.artist)}
        check_write = _corruption_tag_write_check_enabled(config, tag_during_inventory)
        deep = bool(getattr(config, "deep_audio_check", False))
        blocked = preflight_aggregation_corruption(config, prepared, groups, blocked,
            enabled=check_write or deep, check_tag_write=check_write, deep_audio_check=deep)
        throttle_point(config)
        apply_relationship_aggregations(config, prepared, groups, blocked)

    # A physical child must transfer before its ancestor. A retained child
    # prevents moving its ancestor out from under it. Explicit supplements
    # have already been folded into their single owning group.
    work = list(enumerate(zip(groups, prepared), start=1))
    nested_children = {}
    if tag_copy_and_delete_enabled:
        from tlo_relationships import physical_key
        nested_children = _copy_delete_nested_children(groups)
        # Only change order where necessary; depth then original order.
        work.sort(key=lambda item: (-len(physical_key(item[1][0]["main_dir_path"]).split(os.sep)), item[0]))
    completed_transfers = set()
    for group_number, (group, extracted) in work:
        throttle_point(config)
        record, date_matches, unresolved_reasons = extracted
        outcome_start = len(config.current_search_copy_delete_outcomes)
        preserving = group_number - 1 in preserve_only
        if tag_copy_and_delete_enabled and any(n not in completed_transfers for n in nested_children.get(group_number, ())):
            _log_group(config, group, group_number)
            reason = "independent nested recording remains at source; ancestor retained to avoid moving it implicitly"
            _copy_delete_issue(config, record.main_dir_path, reason)
            unresolved_paths.append((record.main_dir_path, reason))
            rename_totals["skipped"] += int(bool(getattr(config, "rename_compliantly", False)))
            tag_totals["groups"] += 1
            tag_totals["skipped"] += 1
            continue
        if group_number - 1 in conflicts:
            unresolved_reasons.append(
                'unable to create show name uniquely: multiple folders resolved to the same Show/ALBUM; '
                'no destructive operation permitted until identity is disambiguated'
            )
            config.logs.conflicts(
                'SHOW_IDENTITY_COLLISION: %s | %s | tag/copy/delete/rename skipped',
                record.show_name, record.main_dir_path,
            )
        if group_number - 1 in conflicts:
            # A collision has no safe mutation path. Do not run corruption
            # probes, SHN conversion, rename, copying, or tagging at all.
            # Still publish an unresolved inventory record for user review.
            _log_group(config, group, group_number)
            unresolved_paths.append((record.main_dir_path, "; ".join(unresolved_reasons)))
            config.logs.conflicts("UNRESOLVED_MAIN_DIR_PATH: %s | %s", record.main_dir_path, "; ".join(unresolved_reasons))
            if tag_copy_and_delete_enabled:
                _copy_delete_issue(config, record.main_dir_path, "show identity collision; source retained", unidentified=True)
            else:
                _log_show_metadata(config, record, date_matches, switches_line=_format_switches_log_line(config, action="Full Inventory"))
                records.append(record)
            if bool(getattr(config, "rename_compliantly", False)):
                rename_totals["skipped"] += 1
            if tag_during_inventory:
                tag_totals["groups"] += 1
                tag_totals["skipped"] += 1
            continue
        if not record.show_name and "unable to create show name" not in unresolved_reasons:
            unresolved_reasons.append("unable to create show name")
        if not record.artist and "unable to identify artist" not in unresolved_reasons:
            unresolved_reasons.append("unable to identify artist")
        artist_problem = _copy_delete_artist_problem(record, unresolved_reasons, artist_matcher, config) if tag_copy_and_delete_enabled else ""
        if tag_copy_and_delete_enabled and (
                _record_is_unidentified_for_mutation(record, unresolved_reasons)
                or not record.artist or not standard_ascii_text(record.artist) or artist_problem):
            reason = "; ".join(dict.fromkeys([*unresolved_reasons, *([artist_problem] if artist_problem else [])])) or "show identity unsafe for transfer"
            _log_group(config, group, group_number)
            _copy_delete_issue(config, record.main_dir_path, reason, unidentified=True)
            config.logs.tag("TAG_COPY_AND_DELETE_SKIP: %s | show unidentified; leaving original folder untouched", record.main_dir_path)
            config.logs.tag("TAG_SKIP: %s | show unidentified; no tags written", record.main_dir_path)
            unresolved_paths.append((record.main_dir_path, reason))
            rename_totals["skipped"] += int(bool(getattr(config, "rename_compliantly", False)))
            tag_totals["groups"] += 1
            tag_totals["skipped"] += 1
            continue
        tag_group = group
        tag_record = record
        inventory_group = group
        inventory_record = record
        tag_group_ready = True

        from tlo_corruption import assess_group_corruption, handle_group_corruption
        deep_audio_check = bool(getattr(config, "deep_audio_check", False)) and not bool(getattr(config, "dry_run", False))
        if preserving:
            # An uncertain relationship must never authorize modifying or
            # discarding audio, including the temporary tag-write probe.
            # Honor an explicit Deep Audio Check solely as a read-only gate.
            corruption_unverifiable = False
            if deep_audio_check:
                try:
                    assessment = assess_group_corruption(group, check_tag_write=False, deep_audio_check=True)
                    corruption_unverifiable = bool(assessment.unverifiable or assessment.corrupt_files)
                except Exception as exc:
                    corruption_unverifiable = True
                    config.logs.conflicts("COPY_DELETE_PRESERVE_AUDIO_CHECK_FAILED: %s | %s", record.main_dir_path, exc)
        else:
            safe_corrupt_files, safe_corrupt_folders, safe_corrupt_threshold = defensive_corruption_policy_values(config)
            corruption_outcome = group.pop("_relationship_corruption_outcome", None) or handle_group_corruption(
                config, group, record,
                corrupt_files=safe_corrupt_files,
                corrupt_folders=safe_corrupt_folders,
                folder_threshold=safe_corrupt_threshold,
                check_tag_write=_corruption_tag_write_check_enabled(config, tag_during_inventory),
                deep_audio_check=bool(getattr(config, "deep_audio_check", False)) and not bool(getattr(config, "dry_run", False)),
            )
            corruption_unverifiable = corruption_outcome.unverifiable
            if corruption_outcome.show_removed:
                if tag_copy_and_delete_enabled:
                    _copy_delete_issue(config, record.main_dir_path, "source removed by configured corruption policy", status="corruption_removed")
                continue
        unidentified_for_mutation = _record_is_unidentified_for_mutation(record, unresolved_reasons)
        # No destructive tag/rename operation when a Unicode artist cannot be
        # safely represented by the legacy ASCII tag and folder pipeline.
        if record.artist and not standard_ascii_text(record.artist):
            unidentified_for_mutation = True
            config.logs.tag("UNICODE_ARTIST_MUTATION_SKIP: %s | preserving original tags and folder", record.main_dir_path)
        if corruption_unverifiable:
            console_print(config, f"Deep Audio Check: unverifiable audio in {record.main_dir_path}; tagging and renaming skipped. Re-encode with complete FLAC STREAMINFO or review without Deep Audio Check.")
            if bool(getattr(config, "rename_compliantly", False)):
                rename_totals["skipped"] += 1
            if tag_during_inventory:
                tag_totals["groups"] += 1
                tag_totals["skipped"] += 1
            tag_group_ready = False
        elif unidentified_for_mutation and (tag_during_inventory or tag_copy_and_delete_enabled or bool(getattr(config, "rename_compliantly", False))):
            if tag_copy_and_delete_enabled:
                config.logs.tag(
                    "TAG_COPY_AND_DELETE_SKIP: %s | show unidentified; leaving original folder untouched",
                    record.main_dir_path,
                )
            if tag_during_inventory:
                tag_totals["groups"] += 1
                tag_totals["skipped"] += 1
                config.logs.tag(
                    "TAG_SKIP: %s | show unidentified; no tags written (see unresolved metadata report)",
                    record.main_dir_path,
                )
            elif bool(getattr(config, "rename_compliantly", False)):
                config.logs.tag(
                    "RENAME_COMPLIANTLY_SKIP: %s | show unidentified; leaving original folder untouched",
                    record.main_dir_path,
                )
                rename_totals["skipped"] += 1
            tag_group_ready = False
        elif tag_during_inventory or tag_copy_and_delete_enabled or rename_in_place_only:
            try:
                from tlo_tag_lib import CopyDeleteCleanupError, prepare_inventory_copy_delete_target, prepare_inventory_tagging_target

                def _tag_prepare_emit(text: str) -> None:
                    line = str(text or "").rstrip("\r\n")
                    if line:
                        if line.startswith(("RENAME_COMPLIANTLY: ", "RENAME_COMPLIANTLY_TRANSFERRED: ")):
                            rename_totals["renamed"] += 1
                        elif line.startswith("RENAME_COMPLIANTLY_SKIP: "):
                            rename_totals["skipped"] += 1
                        config.logs.tag("%s", line)

                if tag_copy_and_delete_enabled:
                    if preserving:
                        tag_group, tag_record = prepare_inventory_copy_delete_target(config, tag_group, tag_record, emit=_tag_prepare_emit, preserve_name=True)
                    else:
                        tag_group, tag_record = prepare_inventory_copy_delete_target(config, tag_group, tag_record, emit=_tag_prepare_emit)
                    completed_transfers.add(group_number)
                    inventory_group = tag_group
                    inventory_record = tag_record
                if (tag_during_inventory or rename_in_place_only) and not preserving:
                    tag_group, tag_record = prepare_inventory_tagging_target(config, tag_group, tag_record, emit=_tag_prepare_emit)
                    if not tag_copy_and_delete_enabled:
                        inventory_group = tag_group
                        inventory_record = tag_record
                    if rename_in_place_only:
                        renamed_inventory_groups.append(inventory_group)
            except Exception as exc:
                config.logs.tag("ERROR_TAG_TARGET_PREP: %s | rename/tag/copy-delete target preparation failed: %s", record.main_dir_path, exc)
                tag_group_ready = False
                if getattr(config, "rename_compliantly", False):
                    unresolved_reasons.append(f"Rename Compliantly failed: {exc}")
                if tag_copy_and_delete_enabled:
                    cleanup_failed = isinstance(exc, CopyDeleteCleanupError)
                    _copy_delete_issue(
                        config, record.main_dir_path, str(exc),
                        status="cleanup_review" if cleanup_failed else ("moved_tag_review" if group_number in completed_transfers else "skipped"),
                        destination=exc.destination if cleanup_failed else (inventory_record.main_dir_path if group_number in completed_transfers else ""),
                        relationship=record.relationship_kind,
                    )
                    if group_number not in completed_transfers:
                        continue
                    tag_group_ready = False

        if tag_copy_and_delete_enabled and not tag_group_ready and group_number not in completed_transfers:
            # A pre-transfer safety refusal is not a successful destination
            # inventory. Keep the original and report the exact skip; do not
            # add a new bootlist/setlist entry for an unmoved source.
            reason = "audio verification failed or was inconclusive" if corruption_unverifiable else "show identity unsafe for transfer"
            _copy_delete_issue(config, record.main_dir_path, reason + "; source retained", unidentified=unidentified_for_mutation)
            unresolved_paths.append((record.main_dir_path, reason))
            continue

        if convert_shn_without_tagging and tag_group_ready and group_number - 1 not in conflicts:
            try:
                from tlo_tag_lib import convert_group_shn_files_only, merge_shn_conversion_stats

                def _convert_log_emit(text: str) -> None:
                    line = str(text or "").rstrip("\r\n")
                    if line:
                        config.logs.tag("%s", line)

                subtotal = convert_group_shn_files_only(
                    config,
                    inventory_group,
                    emit=_convert_log_emit,
                    context="full inventory",
                )
                merge_shn_conversion_stats(shn_conversion_totals, subtotal)
            except Exception as exc:
                shn_conversion_totals["groups"] += 1
                shn_conversion_totals["errors"] += 1
                config.logs.tag("ERROR_CONVERT_SHN: %s | inventory SHN conversion failed: %s", inventory_record.main_dir_path, exc)

        _log_group(config, inventory_group, group_number)
        switches_line = _format_switches_log_line(config, action="Full Inventory")
        meta_log_entry = _format_show_metadata_log_entry(inventory_record, date_matches, switches_line=switches_line)
        _log_show_metadata(config, inventory_record, date_matches, switches_line=switches_line)
        if tag_copy_and_delete_enabled and tag_group_ready and not unidentified_for_mutation:
            copy_delete_inventory_groups.append(inventory_group)
        if preserving and tag_group_ready:
            _copy_delete_issue(config, record.main_dir_path, "recording relationship unverified; moved with original folder name and tags preserved", status="moved_untagged", destination=inventory_record.main_dir_path, relationship="uncertain")
            tag_totals["groups"] += 1
            tag_totals["skipped"] += 1
        elif tag_during_inventory and tag_group_ready and not unidentified_for_mutation:
            try:
                from tlo_tag_lib import tag_group_with_record, merge_tag_stats

                def _tag_log_emit(text: str) -> None:
                    line = str(text or "").rstrip("\r\n")
                    if line:
                        config.logs.tag("%s", line)

                subtotal = tag_group_with_record(
                    config,
                    tag_group,
                    tag_record,
                    emit=_tag_log_emit,
                    allow_unknown_metadata=True,
                    fallback_to_filenames_on_track_problem=True,
                    fallback_to_title_tags_on_track_problem=True,
                    metadata_problems=unresolved_reasons,
                    meta_log_entry=meta_log_entry,
                )
                merge_tag_stats(tag_totals, subtotal)
                if tag_copy_and_delete_enabled and (subtotal.get("errors") or subtotal.get("skipped")):
                    _copy_delete_issue(config, record.main_dir_path, "transfer succeeded; tagging incomplete (see tag error log)", status="moved_tag_review", destination=inventory_record.main_dir_path)
                if subtotal.get("show_removed"):
                    if tag_copy_and_delete_enabled:
                        _copy_delete_issue(config, record.main_dir_path, "destination removed by configured corruption policy", status="corruption_removed", destination=inventory_record.main_dir_path, relationship=record.relationship_kind)
                    if inventory_group in copy_delete_inventory_groups:
                        copy_delete_inventory_groups.remove(inventory_group)
                    continue
            except Exception as exc:
                tag_totals["groups"] += 1
                tag_totals["errors"] += 1
                config.logs.tag("ERROR_TAGGING: %s | inventory-time tagging failed: %s", record.main_dir_path, exc)
                if tag_copy_and_delete_enabled:
                    _copy_delete_issue(config, record.main_dir_path, str(exc), status="moved_tag_review", destination=inventory_record.main_dir_path)
        elif tag_during_inventory and not tag_group_ready and not unidentified_for_mutation and not corruption_unverifiable:
            tag_totals["groups"] += 1
            tag_totals["errors"] += 1
        if unresolved_reasons:
            unresolved_paths.append((inventory_record.main_dir_path, "; ".join(unresolved_reasons)))
            config.logs.conflicts("UNRESOLVED_MAIN_DIR_PATH: %s | %s", inventory_record.main_dir_path, "; ".join(unresolved_reasons))
        if tag_copy_and_delete_enabled and group_number in completed_transfers and len(config.current_search_copy_delete_outcomes) == outcome_start:
            _copy_delete_issue(config, record.main_dir_path, "transfer completed", status="transferred", destination=inventory_record.main_dir_path, relationship=record.relationship_kind)
        records.append(inventory_record)

    if tag_copy_and_delete_enabled and copy_delete_inventory_groups:
        _replace_complete_paths_log_with_inventory_samples(config, copy_delete_inventory_groups, config.current_search_path)
    elif renamed_inventory_groups:
        _replace_complete_paths_log_with_inventory_samples(config, renamed_inventory_groups, config.current_search_path)

    if tag_during_inventory:
        from tlo_tag_lib import emit_tag_fallback_summary, emit_tag_problem_summary

        def _tag_summary_emit(text: str) -> None:
            line = str(text or "").rstrip("\r\n")
            if line:
                config.logs.tag("%s", line)

        emit_tag_fallback_summary(tag_totals, _tag_summary_emit)
        emit_tag_problem_summary(config, _tag_summary_emit)
        config.logs.tag(
            "TAG_SUMMARY: folders=%s tagged_files=%s unchanged_files=%s skipped_folders=%s file_errors=%s",
            tag_totals["groups"],
            tag_totals["tagged"],
            int(tag_totals.get("unchanged", 0) or 0),
            tag_totals["skipped"],
            tag_totals["errors"],
        )
    if convert_shn_without_tagging:
        config.logs.tag(
            "CONVERT_SHN_SUMMARY: folders=%s converted_files=%s file_errors=%s",
            shn_conversion_totals["groups"],
            shn_conversion_totals["converted"],
            shn_conversion_totals["errors"],
        )

    if bool(getattr(config, "rename_compliantly", False)):
        config.logs.tag("RENAME_COMPLIANTLY_SUMMARY: renamed=%s skipped=%s",
                        rename_totals["renamed"], rename_totals["skipped"])
        console_print(config, "Rename Compliantly: "
                      f"{rename_totals['renamed']} renamed, {rename_totals['skipped']} skipped "
                      "(see tag error log for reasons)")

    if unresolved_paths:
        config.logs.conflicts("UNRESOLVED_PATH_COUNT: %s", len(unresolved_paths))
        for path_name, reason in unresolved_paths:
            config.logs.conflicts("UNRESOLVED_PATH: %s | %s", path_name, reason)

    console_print(config, f"Stage 3 complete: {config.current_search_path} | show groups processed: {len(records)}")
    return records
