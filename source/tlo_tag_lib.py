"""Tagging engine and shared tagging/conversion helpers."""

from tlo_event_detector import event_component
from tlo_event_vocabulary import refresh_event_vocabulary
from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

from tlo_diagnostics import debug_suppressed_exception
import os
import re
import shutil
import subprocess
import tempfile
import copy
import ctypes
import errno
import sys
import unicodedata
import html
import hashlib
import uuid
import difflib
from datetime import date
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from mutagen import File as MutagenFile
from console_output_lib import console_emit

try:
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3, ID3NoHeaderError, TALB, TIT2, TPE1, TRCK
    from mutagen.mp4 import MP4
except Exception:  # pragma: no cover - optional fallback imports vary by mutagen build
    FLAC = None
    ID3 = None
    ID3NoHeaderError = Exception
    TALB = TIT2 = TPE1 = TRCK = None
    MP4 = None

from inventory_parser_lib import Config
from tlo_path_inputs import strip_optional_quotes, normalize_platform_input_path, resolve_tlo_home as resolve_tlo_home_common
from tlo_options import defensive_corruption_policy_values, validate_compliant_rename_exclusivity, validate_corruption_policy, validate_setlistfm_upgrade_environment
from logging_lib import ARTIST_SQLITE_DB_FILENAME, TLO_DBS_DIRNAME, VENUE_SQLITE_DB_FILENAME, setup_logging
from tlo_artist_db import load_artist_matcher
from tlo_audio_tags import collect_group_flac_tag_info
from tlo_db_validation import validate_required_databases
from tlo_tree_compare import directory_trees_exactly_match
from tlo_path_policy import is_tlo_work_directory
from tlo_phase23_v2 import (
    _build_groups_from_search_path,
    _extract_metadata_for_group,
    _unique_paths_preserve_order,
    _volume_part_parent_info,
    _wrapper_part_parent_info,
    _wrapper_release_aggregation_info,
)
from tlo_runtime_control import clear_cancel_request, is_cancel_requested, throttle_point, wait_if_paused
from tlo_etree_lookup import lookup_setlists_by_performance
from tlo_setlistfm_lookup import MAX_REQUESTS_PER_RUN, MIN_REQUEST_INTERVAL_SECONDS, UPGRADE_MAX_REQUESTS_PER_DAY, UPGRADE_REQUESTS_PER_SECOND
from initial_dir_walk_lib import initial_dir_walk
from tlo_setlist_file_selection import find_setlist_files_for_music_dir
from tlo_text_utils import compact_ws, normalized_compare_value, read_text_file_full, setlist_text_requests_generated_from_music_files, standard_ascii_text
from tlo_postprocess import _adjust_show_name_for_output, _candidate_setlist_name, _setlist_base_from_record
from tlo_wrapper_rules import (
    split_parenthesized_numeric_part_suffix,
    split_wrapper_part_suffix,
)
from tlo_tree_compare import has_exact_tree_match_in_family
from tlo_folder_rename import folder_name_write_needed, rename_folder_exact_case, same_existing_entry
from tlo_rename_safety import resolved_show_target, commit_resolved_show_name, safe_compliant_folder_name
from tlo_ffmpeg import bundled_ffmpeg_executable as _bundled_ffmpeg_executable


READY_FOR_XFER_DIRNAME = "readyForXfer"

# Audio formats with common metadata containers.  SHN/SHNF are intentionally
# omitted because they are normally not taggable through mutagen.
from tlo_media_rules import TagFormatError, checked_tag_container
from tlo_media_rules import TAG_WRITABLE as TAGGABLE_AUDIO_EXTENSIONS, COUNTED_AUDIO as AUDIO_EXTENSIONS_FOR_COUNTING, SHN_AUDIO as SHN_AUDIO_EXTENSIONS, has_media_extension


UNWANTED_TOTAL_DISC_TAG_KEYS = {"tracktotal", "discnumber", "disctotal"}
UNWANTED_TOTAL_DISC_ID3_TXXX_DESCS = {"TRACKTOTAL", "DISCNUMBER", "DISCTOTAL"}



TAG_TITLE_PRINTABLE_TRANSLATION = str.maketrans({
    "\u00a0": " ",   # no-break space
    "\u1680": " ",
    "\u2000": " ",
    "\u2001": " ",
    "\u2002": " ",
    "\u2003": " ",
    "\u2004": " ",
    "\u2005": " ",
    "\u2006": " ",
    "\u2007": " ",
    "\u2008": " ",
    "\u2009": " ",
    "\u200a": " ",
    "\u202f": " ",
    "\u205f": " ",
    "\u3000": " ",
    "\u2010": "-",
    "\u2011": "-",
    "\u2012": "-",
    "\u2013": "-",
    "\u2014": "-",
    "\u2015": "-",
    "\u2212": "-",
    "\ufe58": "-",
    "\ufe63": "-",
    "\uff0d": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
    "\u2032": "'",
    "\u2035": "'",
    "\u0060": "'",
    "\u00b4": "'",
    "\uff07": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201e": '"',
    "\u201f": '"',
    "\u2033": '"',
    "\u2036": '"',
    "\uff02": '"',
    "\u2026": "...",
    "\u00ad": "",
    "\ufeff": "",
    "\ufffd": "",
})


def normalize_tag_title_printable(title: str) -> str:
    """Return a tag title containing regular printable ASCII characters only."""
    # Keep the v268 punctuation/control cleanup behavior, but v269 also forces
    # accented and other non-ASCII characters to standard ASCII before any audio
    # metadata is written.
    value = unicodedata.normalize("NFKC", str(title or ""))
    value = value.translate(TAG_TITLE_PRINTABLE_TRANSLATION)
    return standard_ascii_text(value)

def _delete_mapping_key_case_insensitive(mapping, key_name: str) -> None:
    target = str(key_name).lower()
    for existing in list(getattr(mapping, "keys", lambda: [])()):
        if str(existing).lower() == target:
            try:
                del mapping[existing]
            except Exception:
                try:
                    mapping.pop(existing, None)
                except Exception as exc:  # noqa: BLE001 - best-effort boundary
                    debug_suppressed_exception(__name__, exc)


def _clear_total_disc_easy_tags(audio) -> None:
    """Remove track-total/disc tags from mutagen Easy-style mappings.

    TLO writes only Artist, Album, Title and TrackNo.  Older tags such as
    TRACKTOTAL, DISCNUMBER and DISCTOTAL can mislead players, so clear them
    every time tagging writes the file.  Mutagen exposes these with lowercase
    Easy keys for most containers, while Vorbis/FLAC comments may preserve
    arbitrary case.
    """
    for key in UNWANTED_TOTAL_DISC_TAG_KEYS:
        _delete_mapping_key_case_insensitive(audio, key)


def _clear_total_disc_id3_tags(tags) -> None:
    """Remove ID3 disc/total fields corresponding to requested cleared tags."""
    try:
        tags.delall("TPOS")  # DISCNUMBER / disc position
    except Exception as exc:  # noqa: BLE001 - best-effort boundary
        debug_suppressed_exception(__name__, exc)
    for frame_key in list(getattr(tags, "keys", lambda: [])()):
        frame = tags.get(frame_key)
        desc = str(getattr(frame, "desc", "") or "").upper()
        frame_id = str(getattr(frame, "FrameID", "") or "").upper()
        if frame_id == "TXXX" and desc in UNWANTED_TOTAL_DISC_ID3_TXXX_DESCS:
            try:
                tags.delall(frame_key)
            except Exception:
                try:
                    del tags[frame_key]
                except Exception as exc:  # noqa: BLE001 - best-effort boundary
                    debug_suppressed_exception(__name__, exc)


def _clear_total_disc_mp4_tags(audio) -> None:
    # MP4 has no literal TRACKTOTAL key; track total is the second value in trkn.
    # Preserve track number with total=0 in _write_mp4_tags and remove disc info.
    for key in ("disk", "----:com.apple.iTunes:TRACKTOTAL", "----:com.apple.iTunes:DISCNUMBER", "----:com.apple.iTunes:DISCTOTAL"):
        try:
            if key in audio:
                del audio[key]
        except Exception as exc:  # noqa: BLE001 - best-effort boundary
            debug_suppressed_exception(__name__, exc)

AUDIO_FILENAME_EXT_RE = re.compile(
    r"\.(?:" + "|".join(sorted(ext[1:] for ext in AUDIO_EXTENSIONS_FOR_COUNTING)) + r")$",
    re.IGNORECASE,
)
SAMPLE_AUDIO_STEM_RE = re.compile(r"(?i)(?:^|[ _.-])sample(?:[ _.-]*\d*)?$")

PRUNE_DIR_NAMES = {"$recycle.bin", "system volume information", "__pycache__"}
TRACK_SECTION_RE = re.compile(
    r"(?ix)^\s*(?:the\s+)?(?:"
    r"(?:tracks?|songs?|contents?)(?:\s+0*\d{1,2})?\s*:?"
    r"|track\s*list(?:\s+(?:0*\d{1,2}|[ivx]{1,5}|one|two|three|four|five|six|seven|eight|nine|ten))?\s*:?"
    r"|set\s*list(?:\s+(?:0*\d{1,2}|[ivx]{1,5}|one|two|three|four|five|six|seven|eight|nine|ten))?\s*:?"
    r")\s*$"
)

DISC_OR_SET_RE = re.compile(
    r"(?ix)^\s*"
    r"[-–—_=*~#\[\]{}()<>/\\| .:]*"
    r"(?:"
    r"(?:cd|disc|disk|set)\s*(?:\#\s*)?(?:0*\d+|[ivx]{1,5}|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"(?:\s+(?:cd|disc|disk|set)\s*(?:\#\s*)?(?:0*\d+|[ivx]{1,5}|one|two|three|four|five|six|seven|eight|nine|ten))*"
    r"|\d+(?:st|nd|rd|th)\s+set"
    r"|(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+set"
    r"|set\s+(?:one|two|three|four|five|six|seven|eight|nine|ten)"
    r"|encore"
    r")"
    r"[-–—_=*~#\[\]{}()<>/\\| .:]*\s*$"
)
DISC_OR_SET_HEADING_RE = re.compile(
    r"(?ix)^\s*"
    r"(?:cd|disc|disk|set)\s*"
    r"(?:0*\d{1,2}|[ivx]{1,5}|one|two|three|four|five|six|seven|eight|nine|ten)\b"
    r"(?!\s*(?:t|track)\b)"
    r"(?=.*(?:\bset\b|\bdisc\b|\bdisk\b|\bcd\b|\d{1,2}:\d{2}|\d{1,3}\s*(?:min|mins|minutes?)\b))"
    r".*$"
)
DISC_OR_SET_SHOW_HEADING_RE = re.compile(
    r"(?ix)^\s*"
    r"(?:cd|disc|disk|set)\s*"
    r"(?:0*\d+|[ivx]{1,5}|one|two|three|four|five|six|seven|eight|nine|ten)\b"
    r"(?!\s*(?:t|track)\b)"
    r"(?:\s*[/\-–—:]\s*(?:early|late|first|second|third|matinee|evening|afternoon|night)\s+show)?"
    r"(?:\s*[-–—:]?\s*\d{1,2}:\d{2})?"
    r"\s*:?\s*$"
)


def _is_disc_or_set_heading(line: str) -> bool:
    raw = str(line or "").strip()
    return bool(DISC_OR_SET_RE.match(raw) or DISC_OR_SET_HEADING_RE.match(raw) or DISC_OR_SET_SHOW_HEADING_RE.match(raw))


SHOW_SECTION_RE = re.compile(r"(?i)^\s*(?:early|late|first|second|third|matinee|evening|afternoon|night)\s+show\b.*$")

# Build 412: date-labelled filler/continuation dividers sometimes appear inside
# an explicitly delimited Set/CD/Disc/Disk song region.  They separate source
# material but are not titles and must not end the list when the audio count
# shows that following titles belong to the same tagging sequence.
TRACK_SUBSECTION_DATE_HEADING_RE = re.compile(
    r"(?ix)^\s*(?:on\s+)?(?:"
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,|\s)\s*(?:19|20)\d{2}"
    r"|\d{1,2}(?:st|nd|rd|th)?\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(?:19|20)\d{2}"
    r"|\d{1,2}[-./]\d{1,2}[-./](?:\d{2}|(?:19|20)\d{2})"
    r")\s*:?\s*$"
)

# Build 413: dated broadcast/show subsection headings may carry venue/source
# text after the date, e.g. ``30.10.1948 - Royal Roost, NY - WMCA Radio
# broadcast``.  These are section dividers, never numbered track 30.  Require a
# four-digit modern year and validate the calendar date before treating a
# numeric prefix as a boundary.
TRACK_DATE_PREFIX_RE = re.compile(
    r"(?x)^\s*(?:"
    r"(?P<year_first>(?:19|20)\d{2})(?P<sep_first>[-./])(?P<month_first>\d{1,2})(?P=sep_first)(?P<day_first>\d{1,2})"
    r"|(?P<first>\d{1,2})(?P<sep_last>[-./])(?P<second>\d{1,2})(?P=sep_last)(?P<year_last>(?:19|20)\d{2})"
    r")(?P<tail>\s*(?:(?:[-–—:|]\s*)|(?:\s+))\S.*)?\s*$"
)

# A few old text files lose a newline between a duration and the next dated
# broadcast heading when copied/normalized, e.g. ``... 5'1923.10.1948 - ...``.
# Keep the track row and discard only the accidentally attached date-heading
# tail.  This deliberately requires an apostrophe-style duration immediately
# before a valid-looking four-digit-year date token.
EMBEDDED_DATE_AFTER_APOSTROPHE_DURATION_RE = re.compile(
    r"(?ix)^(?P<keep>.*?\b\d{1,3}'\d{2})(?P<date>\d{1,2}[-./]\d{1,2}[-./](?:19|20)\d{2})(?P<tail>\s*(?:[-–—:|]\s*|\s+)\S.*)$"
)


def _is_track_list_boundary(line: str) -> bool:
    """Return True for explicit or continuation song-list boundaries."""
    raw = str(line or "").strip()
    return bool(TRACK_SECTION_RE.match(raw) or _is_disc_or_set_heading(raw))


def _is_track_region_start_boundary(line: str) -> bool:
    """Return True for a boundary strong enough to discard preceding headers.

    Bare Encore headings are continuation markers, not start-of-list evidence:
    an unnumbered list may legitimately contain songs before and after Encore.
    """
    raw = str(line or "").strip()
    if re.fullmatch(r"(?i)\s*encores?\s*[-–—:>.]*\s*", raw):
        return False
    return bool(TRACK_SECTION_RE.match(raw) or _is_disc_or_set_heading(raw))


def _numeric_track_date_prefix_is_valid(raw: str) -> bool:
    """Return True when *raw* begins with a valid numeric calendar date.

    Dot-separated forms are interpreted day.month.year. Slash/dash forms are
    accepted when either day/month or month/day is a valid calendar date, since
    bootleg setlists use both conventions.
    """
    match = TRACK_DATE_PREFIX_RE.match(str(raw or "").strip())
    if not match:
        return False
    try:
        if match.group("year_first"):
            year = int(match.group("year_first"))
            month = int(match.group("month_first"))
            day = int(match.group("day_first"))
            date(year, month, day)
            return True
        year = int(match.group("year_last"))
        first = int(match.group("first"))
        second = int(match.group("second"))
        sep = match.group("sep_last")
    except (TypeError, ValueError):
        return False

    candidates = [(second, first)] if sep == "." else [(second, first), (first, second)]
    for month, day in candidates:
        try:
            date(year, month, day)
            return True
        except ValueError:
            continue
    return False


def _is_track_subsection_date_heading(line: str) -> bool:
    raw = str(line or "").strip()
    if not raw:
        return False
    if TRACK_SUBSECTION_DATE_HEADING_RE.match(raw):
        return True
    return _numeric_track_date_prefix_is_valid(raw)


def _strip_embedded_date_boundary_tail_from_track_line(line: str) -> str:
    """Repair a lost newline between a track duration and dated subsection."""
    raw = str(line or "").strip()
    match = EMBEDDED_DATE_AFTER_APOSTROPHE_DURATION_RE.match(raw)
    if not match:
        return raw
    date_and_tail = f"{match.group('date')}{match.group('tail')}"
    if not _numeric_track_date_prefix_is_valid(date_and_tail):
        return raw
    return match.group("keep").rstrip()

TRACK_LIST_TERMINATOR_RE = re.compile(
    r"(?i)^\s*[*#>]*\s*(?:note(?:s)?\b|note\s+to\b|comments?\b|collectors?\b|"
    r"lineage\b|source\b|transfer\b|taper\b|recording\s+info\b|"
    r"technical\s+notes?\b|editing\s+by\b|(?:thanks?\s+to\b|thank\s+you\b)|checksum\b|patch\b)"
)
DECORATED_THANKS_TERMINATOR_RE = re.compile(r"(?i)^\s*\*+\s*thanks?\b")
FILE_HASH_LINE_RE = re.compile(
    r"(?i)^\s*"
    r"[\w .,'+()\[\]{}-]+\.(?:flac|mp3|wav|m4a|aac|ogg|oga|opus|aiff?|ape|wv|alac|shn|shnf)"
    r"\s*[:=]\s*[a-f0-9]{32,64}\s*$"
)
HASH_LINE_RE = re.compile(
    r"(?i)^\s*(?:"
    r"[a-f0-9]{32,64}(?:\s+\S.*)?|"
    r"[\w .,'+()\[\]{}-]+\.(?:flac|mp3|wav|m4a|aac|ogg|oga|opus|aiff?|ape|wv|alac|shn|shnf)"
    r"\s*[:=]\s*[a-f0-9]{32,64}"
    r")\s*$"
)
CHECKSUM_SECTION_RE = re.compile(r"(?i)^\s*(?:checksums?|fingerprints?|ffp|md5|st5|sfv|shntool|verify|verification|aucdtect|trader'?s\s+little\s+helper)\b")
AUCDTECT_RESULT_LINE_RE = re.compile(
    r"(?i)^\s*"
    r"(?:d\d{1,2}t)?\d{1,3}\s+"
    r".+?\.(?:wav|flac|shn|aiff?|ape|wv|mp3|m4a)"
    r"\s*:\s*track\s+looks\s+like\s+CDDA\s+with\s+probability\s+\d{1,3}%\.?\s*$"
)
SHNTOOL_LENGTH_ROW_RE = re.compile(
    r"(?i)^\s*\d{1,3}:\d{2}(?:\.\d{2})?\s+.+?\.(?:flac|mp3|wav|m4a|aac|ogg|oga|opus|aiff?|ape|wv|alac|shn|shnf)(?:\s|$)"
)
EAC_TECHNICAL_SECTION_START_RE = re.compile(
    r"(?i)^\s*(?:exact\s+audio\s+copy\b|eac\s+extraction\s+logfile\b|toc\s+of\s+the\s+extracted\s+cd\b)"
)
EAC_TOC_COLUMN_HEADER_RE = re.compile(
    r"(?i)^\s*track\s*\|\s*start\s*\|\s*length\s*\|\s*start\s+sector\s*\|\s*end\s+sector\s*$"
)
EAC_TOC_ROW_RE = re.compile(
    r"(?i)^\s*\d{1,3}\s*\|\s*\d{1,3}:\d{2}(?:\.\d{1,3})?\s*\|\s*"
    r"\d{1,3}:\d{2}(?:\.\d{1,3})?\s*\|\s*\d+\s*\|\s*\d+\s*$"
)
EXTINF_TRACK_RE = re.compile(r"(?i)^\s*#EXTINF\s*:\s*[^,]*,\s*(?:\[(?P<num>\d{1,3})\]\s*)?(?P<title>\S.*)$")
BRACKETED_TRACK_RE = re.compile(r"(?i)^\s*(?:(?:cd|disc|disk|d|set|s)\s*\d{1,2}\s*\\?[/_. -]*)?\[(?P<num>\d{1,3})\]\s*(?P<title>\S.*)$")
DISC_DASH_TRACK_RE = re.compile(r"(?i)^\s*(?P<disc>\d{1,2})\s*[-]\s*(?P<num>\d{1,3})\s+(?P<title>\S.*)$")
SIDE_LETTER_TRACK_RE = re.compile(r"(?i)^\s*(?P<side>[A-H])\s*(?P<num>\d{1,3})\s*(?:[.)\-_:]+\s*|\s+)(?P<title>\S.*)$")
DATE_WORD_LIKE_RE = re.compile(r"(?i)^\s*\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|january|feb|february|mar|march|apr|april|may|jun|june|jul|july|aug|august|sep|sept|september|oct|october|nov|november|dec|december)\.?\s+(?:\d{2}|(?:19|20)\d{2})\b")
COMMA_ITEM_WORD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9&\'./+()\[\]{}>:-]*(?:\s+[A-Za-z0-9][A-Za-z0-9&\'./+()\[\]{}>:-]*){0,7}$")
DURATION_STAMP_RE_PART = r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?"
TIME_PREFIX_RE = re.compile(
    rf"^\s*(?:\[{DURATION_STAMP_RE_PART}\]|\({DURATION_STAMP_RE_PART}\)|{DURATION_STAMP_RE_PART})(?:\s+|\s*[-–—:;,.]+\s*|$)"
)
TIME_SUFFIX_RE = re.compile(
    rf"(?:\s*[-–—:;,.]+\s*|\s*)(?:\[{DURATION_STAMP_RE_PART}\]|\({DURATION_STAMP_RE_PART}\)|{DURATION_STAMP_RE_PART})\s*$"
)
DATE_LIKE_RE = re.compile(r"^\s*(?:(?:19|20)\d{2}[-./ ]\d{1,2}[-./ ]\d{1,2}|\d{1,2}[-./ ]\d{1,2}[-./ ](?:\d{2}|(?:19|20)\d{2}))\s*$")
DURATION_ONLY_RE = re.compile(rf"^\s*{DURATION_STAMP_RE_PART}\s*$")
SAMPLE_RATE_OR_BIT_DEPTH_RE = re.compile(
    r"(?ix)^\s*"
    r"(?:"
    r"\d{1,3}(?:\.\d+)?\s*(?:k?hz|bit|bits?)(?:\b|\d)"
    r"|"
    r"\d{1,3}\s*/\s*\d{1,3}(?:\.\d+)?\s*(?:k?hz|bit|bits?)(?:\b|\d)"
    r")"
)

TRACK_PATTERNS = [
    # s2t01 Song, s2t01 - Song, cd1t01 Song, d01t01: Song, disc 1 track 01 Song.
    re.compile(r"(?i)^\s*(?:(?:s|set)\s*\d{1,2}|(?:cd|d|disc|disk)\s*\d{1,2})\s*(?:t|track)\s*(?P<num>\d{1,3})\s*(?:[.)\-:]\s*|\s+)(?P<title>\S.*)$"),
    re.compile(r"(?i)^\s*(?:(?:s|set)\s*\d{1,2}|(?:cd|d|disc|disk)\s*\d{1,2})\s*(?:t|track)\s*(?P<num>\d{1,3})(?P<title>[A-Za-z(][^\r\n]*)$"),
    # t01 - Song, trk01 - Song, track01 - Song, Track 01 - Song, 01. Song, 1)Song, 1 - Song, 01: Song
    re.compile(r"(?i)^\s*(?:t|trk|track)\s*(?P<num>\d{1,3})\s*(?:[.)\-_:]+\s*|\s+)(?P<title>\S.*)$"),
    re.compile(r"(?i)^\s*(?:track\s*)?(?P<num>\d{1,3})\s*(?:[.)\-:]\s*|\s+)(?P<title>\S.*)$"),
    # 01[08:23] Song or 01 [08:23] Song
    re.compile(r"(?i)^\s*(?:track\s*)?(?P<num>\d{1,3})\s*(?P<title>(?:\[[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?\]\s*)+\S.*)$"),
    # Compact form requested by the user: 1Name / 01Name.  Keep this last and
    # require an alphabetic first title character so dates and hashes do not match.
    re.compile(r"(?i)^\s*(?P<num>\d{1,2})(?P<title>[A-Za-z][^\r\n]*)$"),
]


class TaggerError(RuntimeError):
    pass


class CopyDeleteCleanupError(TaggerError):
    """A verified destination exists, but removing the source failed."""

    def __init__(self, message: str, destination: str):
        super().__init__(message)
        self.destination = destination


def _emit(emit: Optional[Callable[[str], None]], text: str) -> None:
    line = str(text or "")
    if emit is None:
        console_emit(line)
        return
    emit(line if line.endswith("\n") else line + "\n")


def _validate_existing_directory(path_name: str, label: str) -> str:
    original = strip_optional_quotes(path_name).strip()
    cleaned = normalize_platform_input_path(original)
    if not cleaned:
        raise TaggerError(f"{label} is blank.")
    if not os.path.isabs(cleaned):
        raise TaggerError(f"{label} must be a fully qualified directory path: {cleaned}")
    if not os.path.exists(cleaned):
        raise TaggerError(f"{label} does not exist: {cleaned}")
    if not os.path.isdir(cleaned):
        raise TaggerError(f"{label} exists but is not a directory: {cleaned}")
    return os.path.normpath(cleaned)


def resolve_tlo_home(tlo_home: str = "", my_tlo: str = "") -> str:
    return resolve_tlo_home_common(tlo_home=tlo_home, my_tlo=my_tlo, error_type=TaggerError, app_name="tlo-tag")


def resolve_tagging_path(tlo_home: str, tag_path: str = "") -> str:
    override = strip_optional_quotes(tag_path).strip()
    if override:
        return _validate_existing_directory(override, "tagPath")
    return os.path.normpath(os.path.join(tlo_home, READY_FOR_XFER_DIRNAME))


def default_tagging_path(tlo_home: str = "", my_tlo: str = "", tag_path: str = "") -> str:
    resolved_home = resolve_tlo_home(tlo_home=tlo_home, my_tlo=my_tlo)
    override = strip_optional_quotes(tag_path).strip()
    if override:
        return normalize_platform_input_path(override)
    return os.path.normpath(os.path.join(resolved_home, READY_FOR_XFER_DIRNAME))


def build_tagger_config(
    tlo_home: str = "",
    my_tlo: str = "",
    compliant: bool = False,
    etree_lookup: bool = False,
    setlistfm_lookup: bool = False,
    setlistfm_upgrade: bool = False,
    thorough_setlist_matching: bool = False,
    corrupt_files: str = "keep",
    corrupt_folders: str = "never",
    corrupt_folder_threshold: int = 100,
    debug: bool = False,
    rename_compliantly: bool = False,
    convert_shn: bool = False,
    artist_in_album: bool = True,
    delete_extra_tags: bool = False,
    as_is_artist_name: bool = False,
    proper_grammar: bool = False,
    deep_audio_check: bool = False,
    add_identified_events: bool = False,
) -> Config:
    try:
        validate_compliant_rename_exclusivity({
            "compliant": bool(compliant),
            "rename_compliantly": bool(rename_compliantly),
        })
    except ValueError as exc:
        raise TaggerError(str(exc)) from exc
    if bool(setlistfm_lookup) and not bool(etree_lookup):
        raise TaggerError("setlist.fm lookup requires eTreeDB lookup.")
    try:
        validate_setlistfm_upgrade_environment({"setlistfm_upgrade": bool(setlistfm_upgrade), "setlistfm_lookup": bool(setlistfm_lookup)})
    except ValueError as exc:
        raise TaggerError(str(exc)) from exc
    corruption_values = {
        "corrupt_files": corrupt_files,
        "corrupt_folders": corrupt_folders,
        "corrupt_folder_threshold": corrupt_folder_threshold,
    }
    try:
        validate_corruption_policy(corruption_values, require_explicit_threshold=False)
    except ValueError as exc:
        raise TaggerError(str(exc)) from exc
    resolved_home = resolve_tlo_home(tlo_home=tlo_home, my_tlo=my_tlo)
    config = Config(
        debug=bool(debug),
        silent=False,
        TLOHome=resolved_home,
        search_path_override="",
        search_path_slam_override="",
        compliant=bool(compliant),
        compliant_artist_mode=("as-is" if bool(as_is_artist_name) else "master"),
        as_is_artist_name=bool(as_is_artist_name),
        proper_grammar=bool(proper_grammar),
        deep_audio_check=bool(deep_audio_check),
        # The standalone tagger always writes tags directly to the selected
        # tagging path. These shared Config fields remain fixed so inventory-only
        # copy controls cannot leak into standalone Tag processing.
        tag_during_inventory=True,
        tag_copy_during_inventory=False,
        tag_copy_destination="",
        rename_compliantly=bool(rename_compliantly),
        add_identified_events=bool(add_identified_events),
        etree_lookup=bool(etree_lookup),
        setlistfm_lookup=bool(setlistfm_lookup),
        setlistfm_upgrade=bool(setlistfm_upgrade),
        thorough_setlist_matching=bool(thorough_setlist_matching),
        corrupt_files=str(corruption_values["corrupt_files"]),
        corrupt_folders=str(corruption_values["corrupt_folders"]),
        corrupt_folder_threshold=int(100 if corruption_values.get("corrupt_folder_threshold", 100) is None else corruption_values.get("corrupt_folder_threshold", 100)),
        performance_mode="gentle",
        max_workers=1,
        convert_shn=bool(convert_shn),
        artist_in_album=bool(artist_in_album),
        delete_extra_tags=bool(delete_extra_tags),
    )
    if config.setlistfm_lookup and config.setlistfm_upgrade:
        config.setlistfm_min_interval_seconds = 1.0 / UPGRADE_REQUESTS_PER_SECOND
        config.setlistfm_max_calls = 0
        config.setlistfm_max_calls_per_day = UPGRADE_MAX_REQUESTS_PER_DAY
    else:
        config.setlistfm_min_interval_seconds = MIN_REQUEST_INTERVAL_SECONDS
        config.setlistfm_max_calls = MAX_REQUESTS_PER_RUN
        config.setlistfm_max_calls_per_day = 0
    config.standalone_tagger_corruption_enabled = True
    config.tlo_dbs_dir = os.path.join(config.TLOHome, TLO_DBS_DIRNAME)
    config.artist_sqlite_db_file = os.path.join(config.tlo_dbs_dir, ARTIST_SQLITE_DB_FILENAME)
    config.venue_sqlite_db_file = os.path.join(config.tlo_dbs_dir, VENUE_SQLITE_DB_FILENAME)
    return config


def _should_prune_dir(dir_name: str) -> bool:
    lowered = str(dir_name or "").strip().lower()
    return lowered in PRUNE_DIR_NAMES or lowered.endswith("-ignoredir")


def _is_audio_file(path_name: str) -> bool:
    if not path_name or not os.path.isfile(path_name):
        return False
    return has_media_extension(path_name, AUDIO_EXTENSIONS_FOR_COUNTING)


def _is_sample_audio_file(path_name: str) -> bool:
    """Return True for short torrent sample audio files that are not tracks."""
    if not path_name:
        return False
    stem, ext = os.path.splitext(os.path.basename(path_name))
    if ext.lower() not in AUDIO_EXTENSIONS_FOR_COUNTING:
        return False
    return bool(SAMPLE_AUDIO_STEM_RE.search(stem.strip()))


def _is_taggable_audio_file(path_name: str) -> bool:
    if not path_name or not os.path.isfile(path_name):
        return False
    return has_media_extension(path_name, TAGGABLE_AUDIO_EXTENSIONS)


def _natural_sort_key(path_name: str) -> List[object]:
    name = os.path.basename(path_name or "")
    parts = re.split(r"(\d+)", name.casefold())
    key: List[object] = []
    for part in parts:
        if part.isdigit():
            key.append(int(part))
        else:
            key.append(part)
    return key


def _walk_tagging_path(config: Config, tagging_path: str) -> Tuple[List[str], Dict[str, List[str]]]:
    all_paths: List[str] = []
    media_by_dir: Dict[str, List[str]] = {}
    root = os.path.normpath(tagging_path)

    for current_dir, dir_names, file_names in os.walk(root):
        throttle_point(config)
        dir_names[:] = sorted([d for d in dir_names if not _should_prune_dir(d)], key=lambda value: value.lower())
        current_dir = os.path.normpath(current_dir)
        all_paths.append(current_dir)
        for dir_name in dir_names:
            all_paths.append(os.path.normpath(os.path.join(current_dir, dir_name)))
        for file_name in sorted(file_names, key=lambda value: value.lower()):
            path_name = os.path.normpath(os.path.join(current_dir, file_name))
            all_paths.append(path_name)
            if _is_audio_file(path_name):
                media_by_dir.setdefault(current_dir, []).append(path_name)

    for key in list(media_by_dir.keys()):
        media_by_dir[key] = sorted(media_by_dir[key], key=_natural_sort_key)
    return _unique_paths_preserve_order(all_paths), media_by_dir


def _group_music_dirs(config: Config, all_logged_paths: List[str], media_by_dir: Dict[str, List[str]]) -> List[dict]:
    """Legacy tagger grouping helper retained for compatibility tests.

    The live tagger path now uses ``_groups_from_inventory_discovery`` so that
    music-file discovery, setlist discovery, wrapper aggregation, and metadata
    inputs are the same as inventory.
    """
    buckets: Dict[str, dict] = {}
    grouping_entries = [{"music_dir": music_dir} for music_dir in media_by_dir.keys()]
    volume_parent_info = _volume_part_parent_info(grouping_entries)
    wrapper_parent_info = _wrapper_part_parent_info(grouping_entries)
    if getattr(config, "compliant", False):
        for music_dir, music_files in sorted(media_by_dir.items(), key=lambda item: item[0].lower()):
            key = f"single::{os.path.normcase(os.path.normpath(music_dir))}"
            buckets[key] = {
                "main_dir_path": os.path.normpath(music_dir),
                "main_dir_name": os.path.basename(os.path.normpath(music_dir)),
                "music_dirs": [os.path.normpath(music_dir)],
                "music_files": sorted(music_files, key=_natural_sort_key),
                "aggregate_album_name": "",
                "aggregate_release_base": "",
                "aggregation_reason": "",
            }
    else:
        for music_dir, music_files in sorted(media_by_dir.items(), key=lambda item: item[0].lower()):
            throttle_point(config)
            music_dir = os.path.normpath(music_dir)
            info = _wrapper_release_aggregation_info(music_dir, volume_parent_info, wrapper_parent_info)
            if info:
                key = info["aggregation_key"]
                bucket = buckets.setdefault(key, {
                    "main_dir_path": os.path.normpath(info["main_dir_path"]),
                    "main_dir_name": info["main_dir_name"],
                    "music_dirs": [],
                    "music_files": [],
                    "aggregate_album_name": info.get("aggregate_album_name", ""),
                    "aggregate_release_base": info.get("aggregate_release_base", ""),
                    "aggregation_reason": info.get("aggregation_reason", ""),
                })
            else:
                key = f"single::{os.path.normcase(music_dir)}"
                bucket = buckets.setdefault(key, {
                    "main_dir_path": music_dir,
                    "main_dir_name": os.path.basename(music_dir),
                    "music_dirs": [],
                    "music_files": [],
                    "aggregate_album_name": "",
                    "aggregate_release_base": "",
                    "aggregation_reason": "",
                })
            bucket["music_dirs"].append(music_dir)
            bucket["music_files"].extend(music_files)

    groups: List[dict] = []
    for _key, bucket in sorted(buckets.items(), key=lambda item: (item[1]["main_dir_path"].lower(), item[0].lower())):
        music_dirs = _unique_paths_preserve_order(bucket.get("music_dirs", []))
        music_files = _unique_paths_preserve_order(sorted(bucket.get("music_files", []), key=_natural_sort_key))
        main_dir_path = os.path.normpath(bucket["main_dir_path"])
        setlist_files: List[str] = []
        for music_dir in music_dirs:
            setlist_files.extend(find_setlist_files_for_music_dir(all_logged_paths, music_dir, main_dir_path))
        setlist_files = _unique_paths_preserve_order(setlist_files)
        chosen = setlist_files[0] if setlist_files else ""
        item = {
            "main_dir_path": main_dir_path,
            "main_dir_name": bucket["main_dir_name"],
            "music_dirs": music_dirs,
            "music_files": music_files,
            "txt_files": setlist_files,
            "setlist_files": setlist_files,
            "setlist_file": chosen,
            "aggregate_album_name": bucket.get("aggregate_album_name", ""),
            "aggregate_release_base": bucket.get("aggregate_release_base", ""),
            "aggregation_reason": bucket.get("aggregation_reason", ""),
            "music_file_count": len(music_files),
        }
        if getattr(config, "compliant", False):
            item.update({
                "flac_tag_samples": [],
                "flac_tag_artist_values": [],
                "flac_tag_album_values": [],
                "flac_tag_albumartist_values": [],
                "flac_tag_date_values": [],
            })
        else:
            item.update(collect_group_flac_tag_info(item["music_files"]))
        groups.append(item)
    return groups


def _groups_from_inventory_discovery(config: Config, tagging_path: str) -> List[dict]:
    """Discover taggable groups with the same Stage 1/2 logic as inventory."""
    config.current_search_path = os.path.normpath(tagging_path)
    config.current_log_token = "T"
    if getattr(getattr(config, "logs", None), "current_log_token", "") != "T":
        config.logs.start_search_path(config.current_search_path, config.current_search_index,
                                  log_token=config.current_log_token, display_full_path=True)
    initial_dir_walk(config, config.current_search_path)
    return _build_groups_from_search_path(config, config.current_search_path)


def _read_text(path_name: str) -> str:
    return read_text_file_full(path_name)


def _clean_track_title(title: str) -> str:
    value = html.unescape(str(title or "")).strip()
    if re.fullmatch(r"[?\s]+", value) and "?" in value:
        return "unknown"
    value = TIME_PREFIX_RE.sub("", value).strip()
    # Drop duration-plus-note tails such as "12:20 (end cut)" before the
    # simpler bare-duration suffix pass.  These are timing/condition notes,
    # not part of the song title.
    value = re.sub(rf"\s+{DURATION_STAMP_RE_PART}\s+\([^)]{{1,80}}\)\s*$", "", value).strip()
    value = TIME_SUFFIX_RE.sub("", value).strip()
    # Drop inline duration notes and trailing tape-flip annotations from track
    # rows such as "The Dance/ [12:25] tape flip".
    value = re.sub(rf"\s*(?:\[{DURATION_STAMP_RE_PART}\]|\({DURATION_STAMP_RE_PART}\))\s*(?=(?:tape\s+flip)\b)", " ", value, flags=re.I).strip()
    value = re.sub(r"(?i)\s+tape\s+flip\s*$", "", value).strip()
    value = re.sub(r"\s+", " ", value)
    value = value.strip(" \t-–—:.;/\\")
    # Drop list-position prefixes that survive numeric-prefix stripping, e.g.
    # "4 of 28 Song Title" -> "Song Title" after the track number has
    # already been separated, and title tags that still contain the full form.
    full_of_total = re.match(r"(?i)^\s*\d{1,3}\s+of\s+\d{1,3}\s+(?P<title>\S.*)$", value)
    if full_of_total:
        value = full_of_total.group("title").strip()
    leading_of_total = re.match(r"(?i)^\s*of\s+\d{1,3}\s+(?P<title>\S.*)$", value)
    if leading_of_total:
        value = leading_of_total.group("title").strip()
    # Drop common trailing footnote markers from setlist titles, e.g. "Song*".
    value = re.sub(r"(?<=[A-Za-z0-9)])\s*[*†‡]+$", "", value).strip()
    # Also remove inline footnote markers before medley delimiters, e.g.
    # "Jam**>Flute Down**" -> "Jam>Flute Down".
    value = re.sub(r"(?<=[A-Za-z0-9)])\s*[*†‡]+\s*(?=>)", "", value).strip()
    # When a setlist line gives a bare audio filename, use the filename stem as
    # the best available title.
    if AUDIO_FILENAME_EXT_RE.search(value) and len(value.split()) <= 2:
        value = AUDIO_FILENAME_EXT_RE.sub("", os.path.basename(value)).strip()
        value = re.sub(r"(?i)^(?:(?:s|set)\s*\d{1,2}|(?:d|cd|disc|disk)\s*\d{1,2})\s*t\s*\d{1,3}\s*[-_. ]*", "", value).strip()
        value = re.sub(r"^\d{1,3}\s*[-_. ]*", "", value).strip()
    # Drop common encore prefixes when they are embedded in a numbered title
    # row, e.g. "09. E: Midnight Hour" or "09. Encore: Midnight Hour".
    value = re.sub(r"(?i)^(?:e|enc|encore)\s*:\s+", "", value).strip()
    value = compact_ws(value)
    # Some release-style filenames append the show date token after the title,
    # e.g. "101-Introduction 11-26.flac".  Drop only a trailing numeric
    # month-day token after an otherwise alphabetic title.
    value = re.sub(r"(?i)(?<=[A-Za-z)])\s+\d{1,2}[-_.]\d{1,2}$", "", value).strip()
    value = normalize_tag_title_printable(value)
    if not re.search(r"[A-Za-z0-9]", value):
        return ""
    return value


BUILD408_GENERIC_TITLE_WORDS = frozenset({"title", "titled", "titles"})


def _is_build408_generic_title_word(value: str) -> bool:
    """Return True for complete generic title words that are never song names.

    Build 408 treats Title, Titled, and Titles (case-insensitively) as generic
    placeholders when they are supplied by a setlist or an existing audio
    title tag. Longer legitimate names that merely contain one of those words
    are not affected.
    """
    return compact_ws(value).casefold() in BUILD408_GENERIC_TITLE_WORDS


def _clean_setlist_track_title(title: str) -> str:
    """Clean one setlist-supplied title and apply Build 408 placeholders."""
    value = _clean_track_title(title)
    if _is_build408_generic_title_word(value):
        return "Unknown"
    return value


def _raw_title_part_is_unknown_placeholder(raw_title_part: str) -> bool:
    """Return True when a numbered setlist row supplies only a placeholder.

    Rows such as ``10 ?`` or ``12 ?// 6:52`` are real numbered track rows even
    though the title is unknown.  They must count toward the local setlist so a
    strong numbered 1..N list is not thrown away in favor of header or lineage
    prose.
    """
    value = str(raw_title_part or "").strip()
    value = TIME_PREFIX_RE.sub("", value).strip()
    value = TIME_SUFFIX_RE.sub("", value).strip()
    value = re.sub(r"(?i)\btape\s*flip\b", " ", value).strip()
    value = compact_ws(value)
    if re.fullmatch(r"(?i)(?:unknown|unk|untitled|no\s+title)", value):
        return True
    stripped = value.strip(" \t-–—:.;,/\\")
    if re.fullmatch(r"[?]+", stripped):
        return True
    return bool(stripped and not re.search(r"[A-Za-z0-9]", stripped) and "?" in stripped)


def _looks_like_aucdtect_result_line(line: str) -> bool:
    return bool(AUCDTECT_RESULT_LINE_RE.match(str(line or "").strip()))


def _looks_like_numeric_table_track_row(line: str) -> bool:
    """Return True for numbered numeric table rows masquerading as tracks.

    Ripper/analysis tables often start with a row number and then contain
    timestamp/sector columns separated by vertical bars.  A sequence of those
    rows can otherwise look exactly like a strong numbered 1..N song list.
    """
    raw = str(line or "").strip()
    if raw.count("|") < 2:
        return False
    if not re.match(r"^\d{1,3}\s*\|", raw):
        return False
    duration_cells = re.findall(r"\b\d{1,3}:\d{2}(?:\.\d{1,3})?\b", raw)
    numeric_cells = re.findall(r"(?<![A-Za-z])\d+(?![A-Za-z])", raw)
    return len(duration_cells) >= 1 and len(numeric_cells) >= 4


def _is_plausible_numbered_song_title(title: str, source_line: str = "") -> bool:
    """Reject obvious technical/table values before accepting a song title.

    This deliberately stays conservative so numeric song titles such as
    ``1999`` remain valid.  It rejects only structures carrying strong table or
    extraction-log evidence rather than requiring titles to contain words.
    """
    value = compact_ws(title)
    raw = str(source_line or "").strip()
    if not value:
        return False
    if EAC_TOC_ROW_RE.match(raw) or EAC_TOC_COLUMN_HEADER_RE.match(raw):
        return False
    if _looks_like_numeric_table_track_row(raw):
        return False
    if value.count("|") >= 2:
        duration_cells = re.findall(r"\b\d{1,3}:\d{2}(?:\.\d{1,3})?\b", value)
        if duration_cells and not re.search(r"[A-Za-z]", value):
            return False
    if re.search(r"(?i)\b(?:start\s+sector|end\s+sector|peak\s+level|track\s+quality|copy\s+crc)\b", value):
        return False
    return True


def _is_non_song_technical_track_line(line: str) -> bool:
    """Return True for technical rows that can look like numbered songs.

    auCDtect reports and extraction/ripper tables can contain leading track
    numbers followed by technical values.  Those rows must never become song
    titles merely because their numbers form a valid sequence.
    """
    raw = str(line or "").strip()
    return bool(
        _looks_like_aucdtect_result_line(raw)
        or SHNTOOL_LENGTH_ROW_RE.match(raw)
        or EAC_TOC_COLUMN_HEADER_RE.match(raw)
        or EAC_TOC_ROW_RE.match(raw)
        or _looks_like_numeric_table_track_row(raw)
    )


def _numbered_tracks_start_like_song_list(tracks: Sequence[Dict[str, object]]) -> bool:
    """True when parsed numbered rows begin like a real song list.

    TLO setlists should begin with track 1, occasionally 0, or no numbers at
    all.  This prevents venue/header rows such as ``5-øren Copenhagen`` from
    blocking the unnumbered-song fallback.
    """
    rows = list(tracks or [])
    if not rows:
        return False
    try:
        first = int(rows[0].get("original_number", -9999))
    except Exception:
        return False
    return _numbered_track_start_allowed(first)


def _parse_track_line(line: str) -> Optional[Tuple[int, str]]:
    raw = str(line or "").strip()
    if not raw:
        return None
    raw = _strip_embedded_date_boundary_tail_from_track_line(raw)
    if _is_non_song_technical_track_line(raw):
        return None
    if (
        DATE_LIKE_RE.match(raw)
        or DATE_WORD_LIKE_RE.match(raw)
        or DURATION_ONLY_RE.match(raw)
        or SAMPLE_RATE_OR_BIT_DEPTH_RE.match(raw)
        or HASH_LINE_RE.match(raw)
        or CHECKSUM_SECTION_RE.match(raw)
    ):
        return None
    if _is_disc_or_set_heading(raw) or TRACK_SECTION_RE.match(raw):
        return None

    extinf_match = EXTINF_TRACK_RE.match(raw)
    if extinf_match:
        number = int(extinf_match.group("num") or 0)
        title = _clean_setlist_track_title(extinf_match.group("title"))
        title = re.sub(r"^\[\d{1,3}\]\s*", "", title).strip()
        if title and _is_plausible_numbered_song_title(title, raw):
            return number, title

    bracketed_match = BRACKETED_TRACK_RE.match(raw)
    if bracketed_match and not AUDIO_FILENAME_EXT_RE.search(raw):
        number = int(bracketed_match.group("num") or 0)
        title = _clean_setlist_track_title(bracketed_match.group("title"))
        if title and _is_plausible_numbered_song_title(title, raw):
            return number, title

    # Disc/set dash rows such as "1-1 Back Seat Betty 8:29" encode
    # disc/set number and track number separately.  Convert to the existing
    # CD/set-prefixed integer form (101, 102, 201, ...), so sequence checks
    # stay conservative and do not mistake these rows for repeated track 1.
    disc_dash_match = DISC_DASH_TRACK_RE.match(raw)
    if disc_dash_match and not AUDIO_FILENAME_EXT_RE.search(raw):
        try:
            disc = int(disc_dash_match.group("disc") or 0)
            track = int(disc_dash_match.group("num") or 0)
        except Exception:
            disc = 0
            track = 0
        if 1 <= disc <= 9 and 0 <= track <= 99:
            title = _clean_setlist_track_title(disc_dash_match.group("title"))
            if title and _is_plausible_numbered_song_title(title, raw):
                return disc * 100 + track, title

    side_letter_match = SIDE_LETTER_TRACK_RE.match(raw)
    if side_letter_match and not AUDIO_FILENAME_EXT_RE.search(raw):
        try:
            number = int(side_letter_match.group("num") or 0)
        except Exception:
            number = 0
        if 0 <= number <= 999:
            title = _clean_setlist_track_title(side_letter_match.group("title"))
            if title and _is_plausible_numbered_song_title(title, raw):
                return number, title

    for pattern in TRACK_PATTERNS:
        match = pattern.match(raw)
        if not match:
            continue
        try:
            number = int(match.group("num"))
        except Exception:
            number = 0
        if number < 0:
            continue
        raw_title_part = str(match.group("title") or "")
        # Do not let compact number+letter parsing turn ordinal prose/header
        # lines into tracks, e.g. "9th Annual Eddie Moore Jazz Festival".
        if re.match(r"(?i)^\s*(?:st|nd|rd|th)\b", raw_title_part) and re.match(r"(?i)^\s*\d{1,2}(?:st|nd|rd|th)\b", raw):
            continue
        if _raw_title_part_is_unknown_placeholder(raw_title_part):
            return number, "unknown"
        title = _clean_setlist_track_title(raw_title_part)
        if not title:
            # A numbered placeholder such as "17 ??" is still a supplied
            # track-title value, not a parser failure.  Tag it as unknown but
            # do not mark it as a generated Unknown-title fallback.
            if _raw_title_part_is_unknown_placeholder(raw_title_part):
                return number, "unknown"
            continue
        lowered = title.lower()
        if lowered in {"flac", "mp3", "wav", "shn", "aiff", "aif"}:
            continue
        if CHECKSUM_SECTION_RE.search(title):
            continue
        if not _is_plausible_numbered_song_title(title, raw):
            continue
        return number, title
    return None


FILENAME_TRACK_PATTERNS = [
    re.compile(r"(?i)^\s*(?:d|cd|disc|disk)\d{1,2}[\s,._-]*(?:t|track)\s*\d{1,3}\s*(?:[.)\-_:]+\s*|\s+)(?P<title>\S.*)$"),
    re.compile(r"(?i)^\s*(?:d|cd|disc|disk)\d{1,2}[\s,._-]*(?:t|track)\s*\d{1,3}(?P<title>[A-Za-z][^\r\n]*)$"),
    re.compile(r"(?i)^\s*(?:track\s*)?\d{1,3}\s*(?:[.)\-_:]+\s*|\s+)(?P<title>\S.*)$"),
    re.compile(r"(?i)^\s*\d{1,3}(?P<title>[A-Za-z][^\r\n]*)$"),
]


def _filename_stem_for_track_title(path_name: str) -> str:
    stem = os.path.basename(path_name or "")
    while True:
        new_stem, ext = os.path.splitext(stem)
        if not ext or ext.lower() not in AUDIO_EXTENSIONS_FOR_COUNTING:
            break
        stem = new_stem
    stem = stem.replace("_", " ")
    stem = re.sub(r"\s+", " ", stem).strip()
    return stem


DISC_TRACK_TOKEN_SEPARATOR_RE = r"[\s,._-]*"
FILENAME_DISC_TRACK_RE = re.compile(rf"(?i)^\s*(?:d|cd|disc|disk)(?P<disc>\d{{1,2}}){DISC_TRACK_TOKEN_SEPARATOR_RE}(?:t|track)\s*(?P<track>\d{{1,3}})")
FILENAME_DISC_TRACK_ANYWHERE_RE = re.compile(rf"(?i)(?<![A-Za-z])(?:d|cd|disc|disk)(?P<disc>\d{{1,2}}){DISC_TRACK_TOKEN_SEPARATOR_RE}(?:t|track)\s*(?P<track>\d{{1,3}})(?=\D|$)")
FILENAME_SET_TRACK_ANYWHERE_RE = re.compile(rf"(?i)(?<![A-Za-z])s(?P<set>\d{{1,2}}){DISC_TRACK_TOKEN_SEPARATOR_RE}(?:t|track)\s*(?P<track>\d{{1,3}})(?=\D|$)")
FILENAME_TRACK_ANYWHERE_RE = re.compile(r"(?i)(?:t|track)\s*(?P<track>\d{1,3})(?=\D|$)")
FILENAME_LEADING_TRACK_RE = re.compile(r"(?i)^\s*(?:track\s*)?(?P<track>\d{1,3})(?=\D|$)")
FILENAME_EMBEDDED_TRACK_TITLE_PATTERNS = [
    re.compile(r"(?i)^.*?(?:^|[^A-Za-z0-9])s\d{1,2}\s*t\s*\d{1,3}\s*(?:[.)\-_:]+\s*|\s+)(?P<title>\S.*)$"),
    re.compile(r"(?i)^.*?(?:^|[^A-Za-z0-9])(?:d|cd|disc|disk)\d{1,2}[\s,._-]*(?:t|track)\s*\d{1,3}\s*(?:[.)\-_:]+\s*|\s+)(?P<title>\S.*)$"),
    re.compile(r"(?i)^.*?t\s*\d{1,3}\s*(?:[.)\-_:]+\s*|\s+)(?P<title>\S.*)$"),
]

GENERIC_FILENAME_TITLE_RE_LIST = [
    re.compile(r"(?i)^\s*(?:track|trk|title|song|audio\s*track|unknown|untitled|no\s*title|none|null)\s*$"),
    re.compile(r"(?i)^\s*(?:track|trk|title|song|audio\s*track)\s*0*\d{1,3}\s*$"),
    re.compile(r"(?i)^\s*(?:d|cd|disc|disk)\d{1,2}\s*t\s*\d{1,3}\s*$"),
    re.compile(r"(?i)^\s*s\d{1,2}\s*t\s*\d{1,3}\s*$"),
    re.compile(r"(?i)^\s*t\s*\d{1,3}\s*$"),
]


def _is_generic_filename_title(title: str) -> bool:
    value = compact_ws(title)
    if not value:
        return True
    if re.fullmatch(r"\d{1,3}", value):
        return True
    return any(pattern.match(value) for pattern in GENERIC_FILENAME_TITLE_RE_LIST)


def _wrapper_suffix_number(suffix: str) -> int:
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


def _parent_wrapper_disc_index(path_name: str) -> int:
    """Return a zero-based part index from at most four direct ancestors.

    Multi-disc releases sometimes use generic filenames such as Track01.flac in
    each Disc/CD folder.  In that case the filename alone cannot distinguish
    Disc 1 Track 01 from Disc 2 Track 01, so use the wrapper folder name as the
    first sort key. The bounded walk permits Release D2/FLAC without looking at
    sibling folders or leaving the file's own ancestor chain.
    """
    current = os.path.dirname(os.path.normpath(path_name or ""))
    for depth in range(4):
        parent = os.path.basename(current)
        containing_name = os.path.basename(os.path.dirname(current))
        match = re.search(
            r"(?i)(?:^|[\s._-]+)(?:cd|disc|disk|set|part|side|tape|d)[\s._-]*(?P<num>\d{1,2})(?:\b|$)",
            parent,
        )
        if match:
            if depth == 0:
                return max(0, int(match.group("num")) - 1)
            part_base, part_suffix = split_wrapper_part_suffix(parent)
            if part_suffix and normalized_compare_value(part_base) == normalized_compare_value(containing_name):
                number = _wrapper_suffix_number(part_suffix)
                if number > 0:
                    return number - 1
        explicit_part = re.search(r"(?i)\(p(\d+)\)$", parent)
        if explicit_part:
            return max(0, int(explicit_part[1]) - 1)
        base, _suffix, numeric_part = split_parenthesized_numeric_part_suffix(parent)
        if numeric_part > 0 and (
            depth == 0 or normalized_compare_value(base) == normalized_compare_value(containing_name)
        ):
            return numeric_part - 1
        alt_match = re.fullmatch(
            r"(?i)(?P<base>.+?)\s*\(\s*alt[\s._-]*(?P<num>\d{1,3})\s*\)", parent
        )
        if alt_match and normalized_compare_value(alt_match.group("base")) == normalized_compare_value(containing_name):
            return max(0, int(alt_match.group("num")))
        next_current = os.path.dirname(current)
        if not next_current or next_current == current:
            break
        current = next_current
    return 0


def _audio_track_order(path_name: str) -> Tuple[int, int, str]:
    stem = _filename_stem_for_track_title(path_name)
    parent_disc_index = _parent_wrapper_disc_index(path_name)
    match = FILENAME_DISC_TRACK_RE.match(stem)
    if match:
        return (max(0, int(match.group("disc")) - 1), int(match.group("track")), os.path.basename(path_name).casefold())
    matches = list(FILENAME_DISC_TRACK_ANYWHERE_RE.finditer(stem))
    if matches:
        match = matches[-1]
        return (max(0, int(match.group("disc")) - 1), int(match.group("track")), os.path.basename(path_name).casefold())
    matches = list(FILENAME_SET_TRACK_ANYWHERE_RE.finditer(stem))
    if matches:
        match = matches[-1]
        return (max(0, int(match.group("set")) - 1), int(match.group("track")), os.path.basename(path_name).casefold())
    matches = list(FILENAME_TRACK_ANYWHERE_RE.finditer(stem))
    if matches:
        match = matches[-1]
        return (parent_disc_index, int(match.group("track")), os.path.basename(path_name).casefold())
    match = FILENAME_LEADING_TRACK_RE.match(stem)
    if match:
        return (parent_disc_index, int(match.group("track")), os.path.basename(path_name).casefold())
    return (parent_disc_index if parent_disc_index else 9999, 9999, os.path.basename(path_name).casefold())


def track_title_from_audio_filename(path_name: str) -> str:
    """Return a title parsed from a numbered audio filename, or ``unknown``.

    The trusted forms are ordinary leading track numbers, dNtNN/sNtNN prefixes,
    and release-style names where an artist/date prefix is followed by a
    set/track token and then the song title, e.g.
    ``artist1998-08-12s2t07 Encore Yourself.flac``.
    """
    stem = _filename_stem_for_track_title(path_name)
    for pattern in FILENAME_TRACK_PATTERNS:
        match = pattern.match(stem)
        if not match:
            continue
        title = _clean_track_title(match.group("title"))
        if _is_generic_filename_title(title):
            return "unknown"
        return title or "unknown"
    for pattern in FILENAME_EMBEDDED_TRACK_TITLE_PATTERNS:
        match = pattern.match(stem)
        if not match:
            continue
        title = _clean_track_title(match.group("title"))
        if _is_generic_filename_title(title):
            return "unknown"
        return title or "unknown"
    return "unknown"


def tracks_from_audio_filenames(music_files: Sequence[str]) -> List[Dict[str, object]]:
    tracks: List[Dict[str, object]] = []
    audio_files = sorted([path for path in music_files if _is_audio_file(path)], key=_audio_track_order)
    for idx, audio_path in enumerate(audio_files, start=1):
        tracks.append({
            "original_number": idx,
            "normalized_number": idx,
            "title": track_title_from_audio_filename(audio_path),
            "source_line": os.path.basename(audio_path),
            "source": "filename",
        })
    return tracks


TITLE_TAG_NUMBER_PREFIX_RE = re.compile(r"^\s*\d{1,3}\s*[.)\-_:]+\s*(?P<title>\S.*)$")
TITLE_TAG_OF_TOTAL_PREFIX_RE = re.compile(r"(?i)^\s*\d{1,3}\s+of\s+\d{1,3}\s+(?P<title>\S.*)$")
TITLE_LEADING_OF_TOTAL_RE = re.compile(r"(?i)^\s*of\s+\d{1,3}\s+(?P<title>\S.*)$")
GENERIC_TITLE_TAG_RE_LIST = [
    re.compile(r"(?i)^\s*(?:d|cd|disc|disk)\d{1,2}\s*t\s*\d{1,3}\s*$"),
    re.compile(r"(?i)^\s*s\d{1,2}\s*t\s*\d{1,3}\s*$"),
    re.compile(r"(?i)^\s*(?:track|trk|title|song|audio\s*track)\s*$"),
    re.compile(r"(?i)^\s*(?:track|trk|title|song|audio\s*track)\s*0*\d{1,3}\s*$"),
    re.compile(r"(?i)^\s*(?:track|trk|title|song|audio\s*track)\s*[x#]+\s*$"),
    re.compile(r"(?i)^\s*(?:untitled|unknown|no\s*title|none|null)\s*\d*\s*$"),
]


def _first_tag_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        for item in value:
            text = _first_tag_text(item)
            if text:
                return text
        return ""
    text_attr = getattr(value, "text", None)
    if text_attr is not None and text_attr is not value:
        text = _first_tag_text(text_attr)
        if text:
            return text
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8", errors="replace")
        except Exception:
            return ""
    return str(value or "")


def read_existing_audio_title_tag(path_name: str) -> str:
    """Return the current audio title tag, if one can be read."""
    if not path_name or not os.path.isfile(path_name):
        return ""
    try:
        audio = MutagenFile(path_name, easy=True)
        tags = getattr(audio, "tags", None) if audio is not None else None
        if tags is not None:
            try:
                title = _first_tag_text(tags.get("title"))
            except Exception:
                title = ""
            if compact_ws(title):
                return compact_ws(title)
    except Exception as exc:  # noqa: BLE001 - best-effort boundary
        debug_suppressed_exception(__name__, exc)

    try:
        audio = MutagenFile(path_name)
        tags = getattr(audio, "tags", None) if audio is not None else None
    except Exception:
        tags = None
    if tags is None:
        return ""

    for key in ("TIT2", "\xa9nam", "TITLE", "Title", "title"):
        try:
            value = tags.get(key)
        except Exception:
            value = None
        title = _first_tag_text(value)
        if compact_ws(title):
            return compact_ws(title)
    return ""


def _is_generic_audio_title_tag(title: str) -> bool:
    value = compact_ws(title)
    if not value:
        return True
    for pattern in GENERIC_TITLE_TAG_RE_LIST:
        if pattern.match(value):
            return True
    # A bare one-to-three digit title is just another generic track number.
    if re.fullmatch(r"\d{1,3}", value):
        return True
    return False


def _usable_title_from_audio_title_tag(raw_title: str) -> Tuple[str, bool]:
    """Return (title, usable) from an existing title tag.

    Valid last-resort title tags are normal strings with spaces, short single
    tokens, or numbered tags such as ``01. Song`` where the numeric prefix can
    be stripped. Empty/generic values become ``Unknown``.
    """
    raw = compact_ws(raw_title)
    if not raw:
        return "Unknown", False
    candidate = _clean_track_title(raw)
    numbered = TITLE_TAG_NUMBER_PREFIX_RE.match(candidate)
    if numbered:
        candidate = _clean_track_title(numbered.group("title"))
    if candidate.casefold() == "unknown" or _is_generic_audio_title_tag(candidate) or _is_build408_generic_title_word(candidate):
        return "Unknown", False
    if not re.search(r"[A-Za-z]", candidate):
        return "Unknown", False
    if " " in candidate:
        return candidate, True
    if len(candidate) <= 40:
        return candidate, True
    return "Unknown", False


def tracks_from_audio_title_tags(music_files: Sequence[str]) -> Tuple[List[Dict[str, object]], int]:
    """Build one track-title row per audio file from existing title tags.

    The row count intentionally matches the audio-file count. Bad, generic, or
    missing title tags are represented as ``Unknown`` so tagging can proceed
    while the tag log records that the source titles were not usable.
    """
    tracks: List[Dict[str, object]] = []
    invalid_count = 0
    audio_files = sorted([path for path in music_files if _is_audio_file(path)], key=_audio_track_order)
    for idx, audio_path in enumerate(audio_files, start=1):
        raw_title = read_existing_audio_title_tag(audio_path)
        title, usable = _usable_title_from_audio_title_tag(raw_title)
        if not usable:
            invalid_count += 1
        tracks.append({
            "original_number": idx,
            "normalized_number": idx,
            "title": title,
            "source_line": raw_title or os.path.basename(audio_path),
            "source": "title-tags",
            "title_unknown_fallback": not usable,
        })
    return tracks, invalid_count


def _is_file_hash_run(lines: Sequence[str], idx: int) -> bool:
    """Return True when a filename.ext:<hex> checksum line is part of a run.

    Fingerprint/checksum sections commonly list one hash row per audio file,
    such as ``01 Song.flac:81b2...``.  The leading track number and title make
    those lines look like tracks unless the checksum form is recognized first.
    Requiring a neighboring checksum row prevents one isolated line from being
    treated as the start/end of a checksum block, while still excluding the line
    itself from track parsing.
    """
    if idx < 0 or idx >= len(lines):
        return False
    if not FILE_HASH_LINE_RE.match(str(lines[idx] or "").strip()):
        return False
    for neighbor in (idx - 1, idx + 1):
        if 0 <= neighbor < len(lines) and FILE_HASH_LINE_RE.match(str(lines[neighbor] or "").strip()):
            return True
    return False


def _disc_or_set_prefixed_track_part(number: int) -> Optional[int]:
    """Return the track part from set/CD-prefixed numbers such as 101 or 201.

    Some setlists encode disc/set plus track number as one integer, e.g.
    101, 102, ... for CD/set 1 and 201, 202, ... for CD/set 2.
    Treat the final two digits as the track number for start/sequence checks
    while preserving the original number in diagnostics.
    """
    try:
        value = int(number)
    except Exception:
        return None
    if 100 <= value <= 999:
        disc_or_set = value // 100
        track_part = value % 100
        if 1 <= disc_or_set <= 9 and 0 <= track_part <= 99:
            return track_part
    return None


def _disc_or_set_prefixed_disc_part(number: int) -> Optional[int]:
    try:
        value = int(number)
    except Exception:
        return None
    if 100 <= value <= 999:
        disc_or_set = value // 100
        track_part = value % 100
        if 1 <= disc_or_set <= 9 and 0 <= track_part <= 99:
            return disc_or_set
    return None


def _is_next_disc_or_set_prefixed_start(previous: int, current: int) -> bool:
    """True for transitions like 104 -> 201 without a section header.

    A few info files use disc-track row numbers (1-1, 1-2, 2-1) without a
    separate Disc 2 heading.  After conversion to 101, 102, 201, this allows
    a new disc/set to start at track 0 or 1 while still requiring the disc/set
    number to increase.
    """
    prev_disc = _disc_or_set_prefixed_disc_part(previous)
    cur_disc = _disc_or_set_prefixed_disc_part(current)
    cur_track = _disc_or_set_prefixed_track_part(current)
    if prev_disc is None or cur_disc is None or cur_track is None:
        return False
    return cur_disc > prev_disc and cur_track in (0, 1)


def _track_sequence_part(number: int) -> Optional[int]:
    """Return the list-sequence track number for reset/sequence checks."""
    try:
        value = int(number)
    except Exception:
        return None
    prefixed = _disc_or_set_prefixed_track_part(value)
    if prefixed is not None:
        return prefixed
    return value


def _is_implicit_numbered_reset_start(previous: int, current: int) -> bool:
    """True when a new unheaded numbered section appears to restart at 1.

    Some setlists omit Disc/CD/Set headings entirely and simply number rows as
    1, 2, 3, 4, 1, 2, 3.  Treat the second 1 as a candidate reset only after
    an established ascending run; the caller confirms it by requiring the next
    parsed row to continue as 2 before accepting it.
    """
    previous_part = _track_sequence_part(previous)
    current_part = _track_sequence_part(current)
    if previous_part is None or current_part is None:
        return False
    return previous_part >= 1 and current_part == 1



def _has_later_valid_numbered_continuation(
    lines: Sequence[str],
    start_index: int,
    expected_next: Optional[int],
    previous_original_number: int,
) -> bool:
    """Return True if later numbered rows continue/restart the current list.

    Info files sometimes include source notes, URLs, personnel, comments, or
    entire mini writeups between two numbered song-list blocks.  A terminator
    line such as ``Note:`` should not end parsing when the next numbered row
    still continues the song sequence.  This helper looks ahead without adding
    any titles and accepts only high-confidence continuations:

    * the next numbered row equals the current expected number;
    * a disc/set-prefixed next section begins, e.g. 112 -> 201;
    * an implicit restart to 0/1 is confirmed by the following numbered row.
    """
    if not lines:
        return False
    first_candidate: Optional[Tuple[int, str]] = None
    for future_line in lines[start_index + 1:]:
        line = str(future_line or "").strip()
        if not line:
            continue
        if CHECKSUM_SECTION_RE.match(line) or HASH_LINE_RE.match(line) or _is_non_song_technical_track_line(line):
            return False
        if TRACK_SECTION_RE.match(line) or _is_disc_or_set_heading(line) or SHOW_SECTION_RE.match(line):
            continue
        parsed = _parse_track_line(line)
        if parsed is None:
            continue
        number, title = parsed
        if expected_next is not None and number == expected_next:
            return True
        if _is_next_disc_or_set_prefixed_start(previous_original_number, number):
            return True
        if first_candidate is None:
            if _numbered_track_start_allowed(number):
                first_candidate = (number, title)
                continue
            return False
        first_number, _first_title = first_candidate
        return number == _next_expected_track_number(first_number)
    return False

BARE_TRACK_NUMBER_RE = re.compile(r"(?i)^\s*(?:track\s*)?(?P<num>\d{1,3})\s*(?:[.)\-:]+\s*[-–—]*|)$")


def _parse_bare_track_number_line(line: str) -> Optional[int]:
    """Return the number from a bare track-number row, if present."""
    match = BARE_TRACK_NUMBER_RE.match(str(line or ""))
    if not match:
        return None
    try:
        return int(match.group("num"))
    except Exception:
        return None


def _leading_bare_track_is_confirmed(lines: Sequence[str], index: int, number: int) -> bool:
    """Confirm a leading bare 0/1 row from the next numbered song row.

    A bare ``01`` is ambiguous before a song list has started.  Accept it as an
    Unknown track only when the next meaningful numbered song row continues the
    sequence (for example ``01`` followed by ``02 Day Waves``).  This preserves
    standalone numeric notes while allowing explicitly blank first tracks.
    """
    if not _numbered_track_start_allowed(number):
        return False
    expected = _next_expected_track_number(number)
    for future_line in lines[index + 1:]:
        line = str(future_line or "").strip()
        if not line:
            continue
        if (
            CHECKSUM_SECTION_RE.match(line)
            or HASH_LINE_RE.match(line)
            or _is_non_song_technical_track_line(line)
            or TRACK_LIST_TERMINATOR_RE.match(line)
        ):
            return False
        if TRACK_SECTION_RE.match(line) or _is_disc_or_set_heading(line) or SHOW_SECTION_RE.match(line):
            continue
        parsed = _parse_track_line(line)
        if parsed is not None:
            return int(parsed[0]) == expected
        # Another bare number is only useful if it is exactly the expected row,
        # but without a title it still does not prove that this is a song list.
        if _parse_bare_track_number_line(line) is not None:
            return False
        # Header/prose between the blank track and the next numbered row makes
        # the interpretation too uncertain; do not manufacture an Unknown row.
        return False
    return False


def _numbered_track_start_allowed(number: int) -> bool:
    try:
        value = int(number)
    except Exception:
        return False
    if value in (0, 1):
        return True
    prefixed = _disc_or_set_prefixed_track_part(value)
    return prefixed in (0, 1)


def _next_expected_track_number(number: int) -> int:
    value = int(number)
    track_part = _disc_or_set_prefixed_track_part(value)
    if track_part is not None:
        return value + 1
    return 1 if value == 0 else value + 1


def parse_setlist_tracks(setlist_file: str) -> List[Dict[str, object]]:
    if not setlist_file or not os.path.isfile(setlist_file):
        return []
    text = _read_text(setlist_file)
    if setlist_text_requests_generated_from_music_files(text):
        return []
    tracks: List[Dict[str, object]] = []
    pending_high_start: Optional[Tuple[int, str, str]] = None
    pending_implicit_reset: Optional[Tuple[int, str, str]] = None
    pending_forward_gap: Optional[Tuple[int, str, str, int]] = None
    seen_track_section = False
    section_boundary_since_track = False
    expected_next: Optional[int] = None
    lines = [raw_line.strip() for raw_line in text.splitlines()]

    def append_track(original_number: int, title: str, source_line: str) -> None:
        nonlocal expected_next, section_boundary_since_track, pending_high_start, pending_implicit_reset, pending_forward_gap
        tracks.append({
            "original_number": original_number,
            "normalized_number": len(tracks) + 1,
            "title": title,
            "source_line": source_line,
        })
        expected_next = _next_expected_track_number(original_number)
        section_boundary_since_track = False
        pending_high_start = None
        pending_implicit_reset = None
        pending_forward_gap = None

    for idx, line in enumerate(lines):
        if not line:
            continue
        # Exact Audio Copy appends a machine-generated extraction report after
        # any human setlist text.  Nothing after this marker is a song list.
        if EAC_TECHNICAL_SECTION_START_RE.match(line):
            break
        if TRACK_LIST_TERMINATOR_RE.match(line) and seen_track_section and not tracks:
            # An explicit Setlist/Songs/Tracks section can be entirely
            # unnumbered.  Once its terminator (for example Notes:) is reached,
            # do not scan later numbered prose such as 1), 2), 3) as songs.
            break
        if tracks and TRACK_LIST_TERMINATOR_RE.match(line):
            if (
                len(tracks) == 1
                and not seen_track_section
                and int(tracks[0].get("original_number", 0) or 0) > 20
            ):
                tracks = []
                expected_next = None
                continue
            if re.match(r"(?i)^\s*patch\b", line):
                break
            previous_original_number = int(tracks[-1].get("original_number", -9999) or -9999)
            if _has_later_valid_numbered_continuation(lines, idx, expected_next, previous_original_number):
                section_boundary_since_track = True
                pending_high_start = None
                pending_implicit_reset = None
                pending_forward_gap = None
                continue
            break
        if (
            CHECKSUM_SECTION_RE.match(line)
            or HASH_LINE_RE.match(line)
            or _is_file_hash_run(lines, idx)
            or _is_non_song_technical_track_line(line)
        ):
            if tracks:
                break
            continue
        if TRACK_SECTION_RE.match(line) or _is_disc_or_set_heading(line) or SHOW_SECTION_RE.match(line):
            seen_track_section = True
            pending_high_start = None
            if tracks:
                section_boundary_since_track = True
            continue
        if _is_track_subsection_date_heading(line):
            # Build 413: valid dated broadcast/show dividers are boundaries, not
            # numbered tracks.  This specifically prevents ``30.10.1948 - ...``
            # from becoming normalized track 8 after a 01..07 run.
            pending_high_start = None
            pending_implicit_reset = None
            pending_forward_gap = None
            if tracks:
                section_boundary_since_track = True
            continue
        parsed = _parse_track_line(line)
        if parsed is None:
            bare_number = _parse_bare_track_number_line(line)
            if bare_number is not None and (
                seen_track_section
                or tracks
                or _leading_bare_track_is_confirmed(lines, idx, bare_number)
            ):
                parsed = (bare_number, "Unknown")
        if parsed is None:
            continue
        original_number, title = parsed

        if pending_implicit_reset is not None:
            pending_number, pending_title, pending_line = pending_implicit_reset
            if original_number == _next_expected_track_number(pending_number):
                append_track(pending_number, pending_title, pending_line)
                append_track(original_number, title, line)
                continue
            pending_implicit_reset = None

        if pending_forward_gap is not None:
            gap_number, gap_title, gap_line, missing_number = pending_forward_gap
            pending_forward_gap = None
            if original_number == gap_number and gap_number == missing_number + 1:
                # Some otherwise valid setlists have a one-number typo at a
                # section boundary or encore break, e.g. 1..7, 9, 9 where the
                # first 9 is really track 8.  Accept both rows only when the
                # duplicate immediately confirms the skipped number.
                append_track(missing_number, gap_title, gap_line)
                append_track(original_number, title, line)
                continue
            if original_number == missing_number:
                # Build 413: a high numbered-looking row followed by the exact
                # number we were waiting for is a false positive, not a giant
                # forward gap.  Discard the provisional high row and let the
                # resumed sequence continue normally.
                pass
            else:
                append_track(gap_number, gap_title, gap_line)

        if not tracks:
            # A real numbered song list normally starts at 0 or 1.  Ignore a
            # stray greater-than-one line unless the next parsed numbered line
            # proves it is part of a consecutive numbered block.  This keeps
            # lines like "20 feet away..." and "5-øren..." from poisoning the
            # list while preserving rare setlist excerpts that begin at 10/11.
            if not _numbered_track_start_allowed(original_number):
                if pending_high_start and original_number == pending_high_start[0] + 1:
                    append_track(*pending_high_start)
                    append_track(original_number, title, line)
                else:
                    pending_high_start = (original_number, title, line)
                continue
            pending_high_start = None
            append_track(original_number, title, line)
            continue

        if expected_next is not None and original_number == expected_next:
            append_track(original_number, title, line)
            continue

        previous_original_number = int(tracks[-1].get("original_number", -9999) or -9999)
        if _is_next_disc_or_set_prefixed_start(previous_original_number, original_number):
            append_track(original_number, title, line)
            continue

        if _numbered_track_start_allowed(original_number):
            if len(tracks) == 1 and not section_boundary_since_track:
                # If the next numbered-looking line starts at 0/1 again, the
                # first match was likely a false positive.  Throw it away and
                # start the real list here.
                tracks = []
                expected_next = None
                append_track(original_number, title, line)
                continue
            if section_boundary_since_track or line.lstrip().lower().startswith("#extinf"):
                # Multiple-disc/multiple-set lists legitimately restart at 0/1
                # after a delimiter.  M3U EXTINF rows can also restart by disc
                # without an intervening human-readable delimiter.
                append_track(original_number, title, line)
                continue
            previous_original_number = int(tracks[-1].get("original_number", -9999) or -9999)
            if _is_implicit_numbered_reset_start(previous_original_number, original_number):
                # Some files omit set/disc headings and simply restart at 1.
                # Hold this row until the next parsed row confirms the restart
                # by continuing to 2, so a single stray note beginning with 1
                # does not become a song title.
                pending_implicit_reset = (original_number, title, line)
                continue
            # A second 0/1 without a boundary or confirming continuation is most
            # likely unrelated text or a separate list; ignore it.
            continue

        if expected_next is not None and original_number > expected_next:
            if len(tracks) > 1 or seen_track_section:
                # Keep a forward gap in an otherwise established run so later
                # gap-fill logic can repair damaged rows such as "0+. Song".
                # For the common typo 1..7, 9, 9, hold the first high row
                # briefly; if the next parsed row repeats the same number, the
                # first high row is treated as the missing number and both
                # titles are preserved.
                pending_forward_gap = (original_number, title, line, expected_next)
                continue
            # A single first row followed by the wrong number is not a proven
            # list.  Throw away the false first match and keep looking.
            tracks = []
            expected_next = None
            pending_high_start = (original_number, title, line)
            continue

    if pending_forward_gap is not None:
        gap_number, gap_title, gap_line, _missing_number = pending_forward_gap
        append_track(gap_number, gap_title, gap_line)
        pending_forward_gap = None

    if pending_high_start and not tracks:
        # One isolated greater-than-one row is not enough evidence for a track list.
        pending_high_start = None
    if tracks and not seen_track_section and not _numbered_tracks_start_like_song_list(tracks):
        return []
    return tracks


def _split_comma_track_items(line: str, min_items: int = 5) -> List[str]:
    """Return comma-separated candidate titles from one long setlist line.

    This supports old-style setlists where a whole set is one comma-separated
    sentence rather than numbered track rows.  Each item must be one to eight
    words and a line must contain at least five valid items to be trusted as a
    comma-track source. Commas do not need to be followed by spaces; trailing
    footnote markers such as asterisks are stripped before validation.
    """
    raw = str(line or "").strip()
    if not raw or "," not in raw:
        return []
    if HASH_LINE_RE.match(raw) or CHECKSUM_SECTION_RE.match(raw) or DATE_LIKE_RE.match(raw):
        return []
    pieces = [_clean_setlist_track_title(part) for part in raw.split(",")]
    pieces = [part for part in pieces if part]
    minimum = max(2, int(min_items or 5))
    if len(pieces) < minimum:
        return []
    for piece in pieces:
        words = [word for word in piece.split() if word]
        if not (1 <= len(words) <= 8):
            return []
        if not COMMA_ITEM_WORD_RE.match(piece):
            return []
    return pieces


def parse_setlist_text_tracks(text: str) -> List[Dict[str, object]]:
    """Parse numbered track lines from already-loaded setlist text."""
    tracks: List[Dict[str, object]] = []
    lines = [raw_line.strip() for raw_line in str(text or "").splitlines()]
    for idx, line in enumerate(lines):
        if not line:
            continue
        if tracks and TRACK_LIST_TERMINATOR_RE.match(line):
            break
        if (
            CHECKSUM_SECTION_RE.match(line)
            or HASH_LINE_RE.match(line)
            or _is_file_hash_run(lines, idx)
            or _is_non_song_technical_track_line(line)
        ):
            if tracks:
                break
            continue
        if TRACK_SECTION_RE.match(line) or _is_disc_or_set_heading(line):
            continue
        parsed = _parse_track_line(line)
        if parsed is None:
            continue
        original_number, title = parsed
        tracks.append({
            "original_number": original_number,
            "normalized_number": len(tracks) + 1,
            "title": title,
            "source_line": line,
            "source": "etreedb",
        })
    return tracks



UNNUMBERED_PROSE_PREFIX_RE = re.compile(
    r"(?i)^\s*(?:source|transfer|lineage|master|taper|recorded|recording|notes?|comments?|"
    r"enjoy|total\s+time|personnel|musicians?|with|http|www\.|venue|location|date|artist|"
    r"style|city|country|sound\s+quality|quality|promoted\s+album)\b"
)
UNNUMBERED_THANKS_PROSE_RE = re.compile(r"(?i)^\s*(?:thanks?\s+to\b|thank\s+you\b)")


UNNUMBERED_CONTEXT_PROSE_RE = re.compile(
    r"(?ix)^\s*(?:"
    r"filler\s*:|songs?\s*\#|w/|wxrt\b|nak\b|samplitude\b|deck\s+with\b|"
    r"by\s+.+\b\d{1,2}/\d{1,2}/(?:\d{2}|\d{4})\b|"
    r"from\s+.+\b(?:collection|archive|cassette|tape|master)\b|"
    r"(?:band|personnel|musicians?)\s*:?\s*$|"
    r"md5'?s?\b|fingerprints?\b"
    r")"
)


UNNUMBERED_DURATION_SUMMARY_RE = re.compile(
    r"(?ix)^\s*(?:total\s+)?(?:time\s*[:=-]?\s*)?"
    r"(?:(?:min(?:ute)?s?\.?|mins?\.?)\s*)?"
    r"\d{1,3}:\d{2}(?::\d{2})?"
    r"(?:\s*(?:min(?:ute)?s?\.?|mins?\.?))?\s*$"
)


def _looks_like_duration_summary_line(line: str) -> bool:
    return bool(UNNUMBERED_DURATION_SUMMARY_RE.match(compact_ws(line)))


def _looks_like_unnumbered_song_title(line: str) -> bool:
    raw = compact_ws(line)
    if not raw:
        return False
    if TRACK_LIST_TERMINATOR_RE.match(raw) or CHECKSUM_SECTION_RE.match(raw):
        return False
    if DATE_LIKE_RE.match(raw) or HASH_LINE_RE.match(raw) or _is_non_song_technical_track_line(raw):
        return False
    if _looks_like_duration_summary_line(raw):
        return False
    if TRACK_SECTION_RE.match(raw) or _is_disc_or_set_heading(raw):
        return False
    if re.match(r"^[A-Za-z .'-]+,\s*[A-Z]{2}$", raw):
        return False
    if UNNUMBERED_PROSE_PREFIX_RE.match(raw) or UNNUMBERED_THANKS_PROSE_RE.match(raw):
        return False
    if UNNUMBERED_CONTEXT_PROSE_RE.match(raw):
        return False
    if re.fullmatch(r"(?i)(?:encores?|encore\s*\d+)\s*:?(?:\s*[-–—:.>]*)?", raw):
        return False
    if ":" in raw and re.match(r"(?i)^(?:source|transfer|lineage|record(?:ed|ing)?|taper|location|venue|date|artist|notes?|comments?|personnel|band)\s*:", raw):
        return False
    if len(raw) > 120:
        return False
    if not re.search(r"[A-Za-z]", raw):
        # Numeric song names do exist (for example "69" and "1999").  The
        # unstructured fallback applies the context-sensitive bare-track guard
        # when a short numeric row would otherwise start a candidate block.
        if not re.fullmatch(r"\d{1,4}", raw):
            return False
    words = [w for w in re.split(r"\s+", raw) if w]
    if len(words) > 14:
        return False
    return True


def parse_unnumbered_section_tracks(setlist_file: str, expected_count: int = 0) -> Tuple[List[Dict[str, object]], str]:
    """Parse unnumbered song lists inside explicit Set/CD/Disc/Disk regions.

    Build 412 treats an explicit song-list boundary as stronger evidence than
    header prose before it.  Once a boundary such as ``Set 1``, ``Disc 1``,
    ``Disk 1``, ``CD 1``, ``Setlist 1``, ``Tracks:``, or ``Songs:`` is seen,
    only plausible titles after that boundary can enter this candidate.

    Blank lines may separate title blocks inside the explicit region.  A
    date-labelled subsection such as ``on July 7, 1967:`` is treated as a
    divider rather than a title, allowing filler/continuation songs to remain
    aligned with the audio count.  A real notes/source/checksum/technical
    terminator or a decorative separator ends the region.
    """
    if not setlist_file or not os.path.isfile(setlist_file):
        return [], ""
    text = _read_text(setlist_file)
    if setlist_text_requests_generated_from_music_files(text):
        return [], ""

    titles: List[Tuple[str, str]] = []
    active = False
    saw_boundary = False
    had_title_in_region = False

    for raw_line in text.splitlines():
        line = str(raw_line or "").strip()

        if EAC_TECHNICAL_SECTION_START_RE.match(line):
            if saw_boundary:
                break
            continue

        if _is_track_list_boundary(line):
            active = True
            saw_boundary = True
            continue

        if not line:
            # Blank lines are common between sets, encores, and filler blocks.
            # Keep an explicitly delimited region alive; stronger structural
            # markers below decide when it really ends.
            continue

        if re.match(r"^[\-_=*~#]{5,}$", line):
            if saw_boundary and had_title_in_region:
                break
            active = False
            continue

        if (
            TRACK_LIST_TERMINATOR_RE.match(line)
            or DECORATED_THANKS_TERMINATOR_RE.match(line)
            or CHECKSUM_SECTION_RE.match(line)
            or HASH_LINE_RE.match(line)
            or _is_file_hash_run([line], 0)
            or _is_non_song_technical_track_line(line)
        ):
            if saw_boundary and had_title_in_region:
                break
            active = False
            continue

        if not active:
            continue

        if _is_track_subsection_date_heading(line):
            # A date-labelled filler/continuation divider is not a title and
            # does not close an explicit song region.
            continue

        # If true numbered tracks exist inside the explicit region, let the
        # primary numbered parser handle the file rather than mixing numbered
        # and unnumbered interpretations.
        if _parse_track_line(line) is not None:
            return [], ""

        if not _looks_like_unnumbered_song_title(line) or _looks_like_personnel_or_credit_line(line):
            # Once titles have begun, an unrecognized non-title line is safer
            # as the end of the explicit region unless it matched one of the
            # continuation/boundary forms above.
            if had_title_in_region:
                break
            continue

        title = _clean_unstructured_title_line(line)
        if title:
            titles.append((title, line))
            had_title_in_region = True

    expected = int(expected_count or 0)
    if expected > 0 and len(titles) != expected:
        return [], ""

    tracks: List[Dict[str, object]] = []
    for idx, (title, source_line) in enumerate(titles, start=1):
        tracks.append({
            "original_number": idx,
            "normalized_number": idx,
            "title": title,
            "source_line": source_line,
            "source": "unnumbered-sections",
        })
    return tracks, "unnumbered-sections" if tracks else ""


def _clean_unstructured_title_line(line: str) -> str:
    value = compact_ws(line)
    value = re.sub(r"(?i)^(?:e|enc|encore)\s*[:.\-–—>]+\s*", "", value).strip()
    value = re.sub(r"\s*[-–—>]+\s*$", "", value).strip()
    value = re.sub(r"\*+$", "", value).strip()
    return _clean_setlist_track_title(value)


def _looks_like_personnel_or_credit_line(line: str) -> bool:
    raw = compact_ws(line).casefold()
    if not raw:
        return False
    credit_words = r"(?:guitar|vocals?|bass|drums?|keyboards?|sax(?:ophone)?|trombone|trumpet|flute|percussion|vibraphone|vibes?|piano|organ|taper|recorded|transferred|mastered|lineage|source|transfer)"
    if re.match(r"^(?:source|transfer|lineage|recorded|taped|transferred|mastered)\b", raw):
        return True
    # Personnel lines commonly look like "Name - guitar" or "Name: vocals".
    # Collector info files also use compact trailing role abbreviations such as
    # "Gary Burton(vib)" and "Chick Corea (p)".  Restrict parenthetical
    # matching to a controlled role vocabulary so ordinary song parentheticals
    # such as "Song Name (Live)" remain valid titles.
    if re.search(rf"\s[-–—:]\s*.*\b{credit_words}\b", raw):
        return True
    role_abbrev = (
        r"(?:p|pno|piano|g|gtr|guitar|b|bs|bass|dr|dms|drums?|perc|percussion|"
        r"vib|vibes?|vibraphone|sax|tenor\s+sax|alto\s+sax|ss|ts|as|"
        r"tpt|trumpet|tb|tbn|trombone|fl|flute|keys?|keyboards?|org|organ|"
        r"vox|voc|vocals?)"
    )
    if re.match(rf"^.+?\s*\(\s*{role_abbrev}\s*\)\s*$", raw):
        return True
    return False


def parse_unstructured_unnumbered_tracks(setlist_file: str, expected_count: int = 0) -> Tuple[List[Dict[str, object]], str]:
    """Parse plain one-song-per-line setlists without CD/Set delimiters.

    This is intentionally count-gated: it only returns a block that matches the
    number of audio files, so header/credit prose blocks are not used as song
    titles by accident.
    """
    expected = int(expected_count or 0)
    if expected <= 0 or not setlist_file or not os.path.isfile(setlist_file):
        return [], ""
    text = _read_text(setlist_file)
    if setlist_text_requests_generated_from_music_files(text):
        return [], ""

    blocks: List[List[Tuple[str, str]]] = []
    current: List[Tuple[str, str]] = []
    explicit_boundary_seen = False

    def flush() -> None:
        nonlocal current
        if current:
            blocks.append(current)
            current = []

    for raw_line in text.splitlines():
        line = str(raw_line or "").strip()
        if EAC_TECHNICAL_SECTION_START_RE.match(line):
            flush()
            break

        if _is_track_list_boundary(line):
            flush()
            if _is_track_region_start_boundary(line):
                if not explicit_boundary_seen:
                    # Build 412: an explicit Set/CD/Disc/Disk/Setlist boundary
                    # invalidates header-shaped unnumbered blocks collected above
                    # it.  Only post-boundary material can compete as song titles.
                    blocks = []
                explicit_boundary_seen = True
            # Encore is a continuation boundary: it separates blocks without
            # invalidating titles that appeared before it.
            continue

        if _is_track_subsection_date_heading(line) and explicit_boundary_seen:
            flush()
            continue

        if not line:
            flush()
            continue

        if re.match(r"^[\-_=*~#]{5,}$", line):
            flush()
            if explicit_boundary_seen and blocks:
                break
            continue
        if (
            TRACK_LIST_TERMINATOR_RE.match(line)
            or DECORATED_THANKS_TERMINATOR_RE.match(line)
            or CHECKSUM_SECTION_RE.match(line)
            or HASH_LINE_RE.match(line)
            or _is_file_hash_run([line], 0)
            or _is_non_song_technical_track_line(line)
        ):
            flush()
            if blocks:
                break
            continue
        # Let the numbered parser handle true numbered lists.  This function is
        # only for plain title-per-line blocks.
        if _parse_track_line(line) is not None:
            flush()
            continue
        if line.count(",") >= 4:
            flush()
            continue
        if _looks_like_duration_summary_line(line):
            flush()
            continue
        title = _clean_unstructured_title_line(line)
        if not title or not _looks_like_unnumbered_song_title(title) or _looks_like_personnel_or_credit_line(line):
            flush()
            continue
        # A short numeric row that starts an unstructured block is much more
        # likely to be a bare track number than a song title (the reported
        # failure began with an isolated "01").  Numeric song names remain
        # valid when they are embedded inside an already-established multi-line
        # song block, preserving known titles such as "69".
        if re.fullmatch(r"\d{1,3}", title) and not current:
            flush()
            continue
        current.append((title, line))
    flush()

    def build_tracks(block_rows: List[Tuple[str, str]], source_name: str) -> List[Dict[str, object]]:
        tracks: List[Dict[str, object]] = []
        for idx, (title, source_line) in enumerate(block_rows, start=1):
            tracks.append({
                "original_number": idx,
                "normalized_number": idx,
                "title": title,
                "source_line": source_line,
                "source": source_name,
            })
        return tracks

    for block in blocks:
        if len(block) == expected:
            return build_tracks(block, "unnumbered-lines"), "unnumbered-lines"

    # Some old multi-CD/set info files have several blank-separated title blocks,
    # and encores may be separated by one or two blank lines.  Try contiguous
    # block runs that sum to the expected audio count.  Require at least one
    # multi-line block so isolated header/venue lines do not become a setlist.
    for start in range(len(blocks)):
        combined: List[Tuple[str, str]] = []
        has_multi_line_block = False
        for end in range(start, len(blocks)):
            block = blocks[end]
            combined.extend(block)
            has_multi_line_block = has_multi_line_block or len(block) >= 2
            if len(combined) == expected and has_multi_line_block:
                return build_tracks(combined, "unnumbered-line-blocks"), "unnumbered-line-blocks"
            if len(combined) > expected:
                break

    # If no contiguous run works, keep the older conservative behavior of
    # combining all multi-line title blocks.
    eligible_blocks = [block for block in blocks if len(block) >= 2]
    if len(eligible_blocks) > 1:
        combined: List[Tuple[str, str]] = []
        for block in eligible_blocks:
            combined.extend(block)
        if len(combined) == expected:
            return build_tracks(combined, "unnumbered-line-blocks"), "unnumbered-line-blocks"

    return [], ""


def _explicit_unnumbered_track_section_candidate(setlist_file: str) -> List[Dict[str, object]]:
    """Return a plausible explicit ``Songs:``/``Tracks:`` block without count-gating.

    This is diagnostic evidence only.  TLO still requires a one-to-one count
    match before using an unnumbered block for tags, but retaining the candidate
    lets the caller explain a real 5-title-vs-4-file mismatch instead of acting
    as though no local song list existed.
    """
    if not setlist_file or not os.path.isfile(setlist_file):
        return []
    text = _read_text(setlist_file)
    if setlist_text_requests_generated_from_music_files(text):
        return []
    active = False
    started = False
    rows: List[Dict[str, object]] = []
    for raw_line in text.splitlines():
        line = str(raw_line or "").strip()
        if EAC_TECHNICAL_SECTION_START_RE.match(line):
            break
        if TRACK_SECTION_RE.match(line):
            if rows:
                break
            active = True
            started = False
            continue
        if not active:
            continue
        if not line:
            if started:
                break
            continue
        if (
            TRACK_LIST_TERMINATOR_RE.match(line)
            or DECORATED_THANKS_TERMINATOR_RE.match(line)
            or CHECKSUM_SECTION_RE.match(line)
            or HASH_LINE_RE.match(line)
            or _is_non_song_technical_track_line(line)
        ):
            break
        if _parse_track_line(line) is not None:
            break
        title = _clean_unstructured_title_line(line)
        if not title or not _looks_like_unnumbered_song_title(title) or _looks_like_personnel_or_credit_line(line):
            if started:
                break
            continue
        rows.append({
            "original_number": len(rows) + 1,
            "normalized_number": len(rows) + 1,
            "title": title,
            "source_line": line,
            "source": "explicit-unnumbered-section",
        })
        started = True
    return rows


_NORMALIZED_TITLE_CHAR_RE = re.compile(r"[^a-z0-9]+")


def _normalize_title_for_confirmation(value: str) -> str:
    return _NORMALIZED_TITLE_CHAR_RE.sub(" ", str(value or "").casefold()).strip()


def _filename_title_confirmed_by_setlist(title: str, setlist_text: str) -> bool:
    candidate = _normalize_title_for_confirmation(title)
    haystack = _normalize_title_for_confirmation(setlist_text)
    if not candidate or not haystack:
        return False
    if candidate in haystack:
        return True
    words = [word for word in candidate.split() if len(word) > 1]
    return bool(words and all(word in haystack for word in words))


def tracks_from_audio_filenames_confirmed_by_setlist(
    music_files: Sequence[str],
    setlist_file: str = "",
) -> Tuple[List[Dict[str, object]], str]:
    """Return filename-derived tracks, confirmed by setlist text when present."""
    audio_files = sorted([path for path in music_files if _is_audio_file(path)], key=_audio_track_order)
    if not audio_files:
        return [], ""
    setlist_text = ""
    if setlist_file and os.path.isfile(setlist_file):
        setlist_text = _read_text(setlist_file)
    tracks: List[Dict[str, object]] = []
    for idx, audio_path in enumerate(audio_files, start=1):
        title = track_title_from_audio_filename(audio_path)
        if _is_generic_audio_title_tag(title):
            return [], ""
        if setlist_text and not _filename_title_confirmed_by_setlist(title, setlist_text):
            return [], ""
        tracks.append({
            "original_number": idx,
            "normalized_number": idx,
            "title": title,
            "source_line": os.path.basename(audio_path),
            "source": "filenames-confirmed" if setlist_text else "filenames",
        })
    return tracks, "filenames-confirmed" if setlist_text else "filenames"

def _record_artist_and_date(record) -> Tuple[str, str]:
    artist = compact_ws(getattr(record, "artist", "") if record is not None else "")
    date_text = compact_ws(getattr(record, "date", "") if record is not None else "")
    if not re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", date_text or ""):
        date_text = ""
    return artist, date_text


def tracks_from_etreedb_setlist(
    config: Config,
    record,
    expected_count: int,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    """Return eTreeDB setlist tracks when the GUI/CLI eTree option is enabled.

    When eTreeDB returns multiple performances for the same artist/date, each
    performance's set1/set2/set3 text is combined independently and scored by
    track-count fit. This avoids flattening unrelated same-date performances
    into one oversized setlist.
    """
    if not bool(getattr(config, "etree_lookup", False)):
        return []
    artist, date_text = _record_artist_and_date(record)
    if not artist or not date_text:
        _emit(emit, f"INFO: {folder} | eTreeDB setlist fallback skipped; artist/date not available")
        return []
    try:
        performance_candidates = lookup_setlists_by_performance(
            artist=artist,
            date_yyyy_mm_dd=date_text,
            debug=bool(getattr(config, "debug", False)),
        )
    except Exception as exc:
        _emit(emit, f"WARN: {folder} | eTreeDB setlist fallback failed for {artist} {date_text}: {exc}")
        return []
    if not performance_candidates:
        _emit(emit, f"INFO: {folder} | eTreeDB returned no setlist titles for {artist} {date_text}")
        return []

    expected = int(expected_count or 0)
    parsed_candidates: List[Tuple[int, int, object, List[Dict[str, object]]]] = []
    for ordinal, (performance, normalized_setlists) in enumerate(performance_candidates):
        tracks = parse_setlist_text_tracks("\n".join(normalized_setlists))
        if not tracks:
            continue
        parsed_candidates.append((abs(len(tracks) - expected), ordinal, performance, tracks))

    if not parsed_candidates:
        _emit(emit, f"INFO: {folder} | eTreeDB returned setlist text but no parseable track titles")
        return []

    exact_matches = [item for item in parsed_candidates if len(item[3]) == expected]
    if exact_matches:
        _distance, _ordinal, performance, tracks = exact_matches[0]
        suffix = ""
        if len(performance_candidates) > 1:
            suffix = f"; selected performance id {getattr(performance, 'performance_id', '')} from {len(performance_candidates)} same-date matches"
        _emit(emit, f"INFO: {folder} | using eTreeDB setlist titles for {artist} {date_text}{suffix}")
        return tracks

    parsed_candidates.sort(key=lambda item: (item[0], item[1]))
    _distance, _ordinal, performance, tracks = parsed_candidates[0]
    _emit(
        emit,
        f"WARN: {folder} | eTreeDB setlist track count mismatch: best_performance_id={getattr(performance, 'performance_id', '')} "
        f"etree={len(tracks)} audio_files={expected} matches={len(performance_candidates)}",
    )
    return []


def tracks_from_cached_setlistfm_setlist(
    record,
    expected_count: int,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    """Return setlist.fm titles cached during the venue/location lookup call.

    This function never calls setlist.fm.  It only consumes setlist text already
    attached to the metadata record by ``_apply_setlistfm_lookup_to_record``.
    Different same-date setlist.fm performances remain separate candidates and
    are scored independently by track count.
    """
    candidates = getattr(record, "setlistfm_setlist_candidates", None) if record is not None else None
    if not candidates:
        return []
    expected = int(expected_count or 0)
    parsed_candidates: List[Tuple[int, int, Dict[str, object], List[Dict[str, object]]]] = []
    for ordinal, candidate in enumerate(candidates):
        if not isinstance(candidate, dict):
            continue
        setlists = [str(text or "").strip() for text in (candidate.get("setlists") or []) if str(text or "").strip()]
        if not setlists:
            continue
        tracks = parse_setlist_text_tracks("\n".join(setlists))
        if not tracks:
            continue
        parsed_candidates.append((abs(len(tracks) - expected), ordinal, candidate, tracks))

    if not parsed_candidates:
        _emit(emit, f"INFO: {folder} | setlist.fm cached setlist text contained no parseable track titles")
        return []

    exact_matches = [item for item in parsed_candidates if len(item[3]) == expected]
    if exact_matches:
        _distance, _ordinal, candidate, tracks = exact_matches[0]
        url = compact_ws(str(candidate.get("url") or ""))
        suffix = f" from {url}" if url else ""
        if len(parsed_candidates) > 1:
            suffix += f"; selected 1 of {len(parsed_candidates)} same-date cached result(s)"
        _emit(emit, f"INFO: {folder} | using cached setlist.fm setlist titles{suffix}")
        return tracks

    parsed_candidates.sort(key=lambda item: (item[0], item[1]))
    _distance, _ordinal, candidate, tracks = parsed_candidates[0]
    _emit(
        emit,
        f"WARN: {folder} | cached setlist.fm setlist track count mismatch: "
        f"best={len(tracks)} audio_files={expected} matches={len(parsed_candidates)}",
    )
    return []


def parse_unnumbered_comma_tracks(setlist_file: str, expected_count: int) -> Tuple[List[Dict[str, object]], str]:
    """Parse unnumbered comma-separated setlist content for tagging fallback.

    Returns ``(tracks, source)`` where source is ``comma-items`` when comma
    items become the track titles, ``comma-lines`` when each long comma line is
    used as one title, or blank when no fallback applies.
    """
    if not setlist_file or not os.path.isfile(setlist_file) or int(expected_count or 0) <= 0:
        return [], ""
    text = _read_text(setlist_file)
    if setlist_text_requests_generated_from_music_files(text):
        return [], ""
    candidate_lines: List[Tuple[str, List[str]]] = []
    active_set_section = False
    for raw_line in text.splitlines():
        line = str(raw_line or "").strip()
        if not line:
            active_set_section = False
            continue
        if TRACK_SECTION_RE.match(line) or _is_disc_or_set_heading(line):
            active_set_section = True
            continue
        # This fallback is only for setlists without numbered tracks.  A line
        # that parses as a numbered track is not a comma-fallback line.
        if _parse_track_line(line) is not None:
            active_set_section = False
            continue
        items = _split_comma_track_items(line, min_items=2 if active_set_section else 5)
        if items:
            candidate_lines.append((line, items))
            continue
        active_set_section = False
    if not candidate_lines:
        return [], ""

    flattened: List[str] = []
    for _line, items in candidate_lines:
        flattened.extend(items)
    if len(flattened) == expected_count:
        tracks = []
        for idx, title in enumerate(flattened, start=1):
            tracks.append({
                "original_number": idx,
                "normalized_number": idx,
                "title": title or "unknown",
                "source_line": title,
                "source": "comma-items",
            })
        return tracks, "comma-items"

    if len(candidate_lines) == expected_count:
        tracks = []
        for idx, (line, _items) in enumerate(candidate_lines, start=1):
            title = _clean_track_title(line) or "unknown"
            tracks.append({
                "original_number": idx,
                "normalized_number": idx,
                "title": title,
                "source_line": line,
                "source": "comma-lines",
            })
        return tracks, "comma-lines"

    return [], ""


def format_tag_track_number(track_number: int, total_tracks: int) -> str:
    """Return the track number string written to file tags.

    Folders with up to 99 tracks use 2 digits (01, 02, ...).  Folders with
    more than 99 tracks use 3 digits (001, 002, ...), so the first number
    starts with 00 as requested.
    """
    try:
        number = int(track_number)
    except Exception:
        number = 0
    try:
        total = int(total_tracks)
    except Exception:
        total = 0
    width = 3 if total > 99 else 2
    return str(max(0, number)).zfill(width)

def _base_album_for_record(config: Config, record) -> str:
    parentheticals = compact_ws(getattr(record, "parentheticals", ""))
    if getattr(config, "compliant", False):
        return getattr(record, "album_name", "") or ""
    else:
        # Artist - Album / commercial-release extraction deliberately stores the
        # release title in album_name and leaves date/venue/location blank.
        # Build 418 discarded that value here and therefore wrote Unknown.
        album_piece = compact_ws(getattr(record, "album_name", ""))
        if album_piece:
            base = album_piece
        else:
            base = compact_ws(" ".join(part for part in [
                getattr(record, "date", ""),
                event_component(getattr(record, "event", ""), getattr(record, "venue", ""),
                                getattr(record, "location", ""), parentheticals),
                getattr(record, "venue", ""),
                getattr(record, "location", ""),
            ] if compact_ws(part)))
    if base and parentheticals and not base.endswith(parentheticals):
        return compact_ws(f"{base} {parentheticals}")
    return base


def _album_for_record(config: Config, record) -> str:
    album = _base_album_for_record(config, record)
    if getattr(config, "compliant", False):
        return album
    artist = compact_ws(getattr(record, "artist", ""))
    if not compact_ws(getattr(record, "date", "")) and compact_ws(getattr(record, "album_name", "")):
        return album
    if bool(getattr(config, "artist_in_album", True)) and artist and album:
        return compact_ws(f"{artist} {album}")
    return album


def _safe_message_parts(messages: Sequence[str]) -> str:
    return "; ".join(compact_ws(str(item)) for item in messages if compact_ws(str(item)))


def _is_invalid_flac_error(path_name: str, exc: BaseException) -> bool:
    if os.path.splitext(path_name)[1].lower() != ".flac":
        return False
    message = str(exc).lower()
    return "not a valid flac file" in message or "not a flac file" in message


def _normalize_tag_write_error(path_name: str, exc: BaseException) -> str:
    if _is_invalid_flac_error(path_name, exc):
        return "Not a valid FLAC file"
    return compact_ws(str(exc)) or exc.__class__.__name__


def _quote_log_path(path_name: str) -> str:
    return "'" + str(path_name).replace("'", "\\'") + "'"


def _format_tag_file_error_line(path_name: str, error_text: str, code: str = "ERROR_AUDIO_FILE") -> str:
    reason_code = compact_ws(str(code or "ERROR_AUDIO_FILE")).upper().replace(" ", "_")
    if not reason_code.startswith("ERROR"):
        reason_code = "ERROR_" + reason_code
    return f"{reason_code}: {_quote_log_path(path_name)} - {error_text}"


CORRUPT_FLACS_FILENAME = "CorruptFlacs.txt"
SHN_CONVERSION_TIMEOUT_SECONDS = 30 * 60


def _corrupt_flacs_log_path(config: Config) -> str:
    tlo_home = str(getattr(config, "TLOHome", "") or "").strip()
    if not tlo_home:
        return ""
    return os.path.join(tlo_home, CORRUPT_FLACS_FILENAME)


def ensure_corrupt_flacs_log(config: Config) -> None:
    """Create TLOHome/CorruptFlacs.txt if TLOHome is available (historical filename).

    This file is an operator-friendly list of FLAC files that failed during
    tagging because the file could not be opened or written successfully.
    The function is intentionally best-effort so corrupt-file logging never
    interrupts an inventory or tag run.
    """
    try:
        log_path = _corrupt_flacs_log_path(config)
        if not log_path:
            return
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8"):
            pass
    except Exception as exc:  # noqa: BLE001 - best-effort boundary
        debug_suppressed_exception(__name__, exc)


def record_corrupt_flac(config: Config, path_name: str) -> None:
    """Append one full FLAC/MP3 path to TLOHome/CorruptFlacs.txt.

    Only FLAC paths are recorded.  Duplicates are allowed because repeated
    failures across runs are useful evidence that the file still needs repair
    or replacement.
    """
    try:
        if os.path.splitext(str(path_name or ""))[1].lower() != ".flac":
            return
        log_path = _corrupt_flacs_log_path(config)
        if not log_path:
            return
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8", newline="") as outfile:
            outfile.write(os.path.normpath(str(path_name)) + "\n")
    except Exception as exc:  # noqa: BLE001 - best-effort boundary
        debug_suppressed_exception(__name__, exc)


def _skip_reason_code(reason: str) -> str:
    text = compact_ws(str(reason or "")).casefold()
    if "cancel" in text:
        return "SKIP_CANCELLED"
    if "no parseable tracks" in text:
        return "SKIP_TITLE_PARSE"
    if "track count mismatch" in text or "setlist contained" in text:
        return "SKIP_TITLE_COUNT"
    if "no setlist found" in text or "no readable" in text or "setlist file" in text and "found" in text:
        return "SKIP_SETLIST_MISSING"
    if "unreadable" in text or "decode" in text or "could not read" in text:
        return "SKIP_SETLIST_UNREADABLE"
    if "artist not found" in text or "album metadata not found" in text or "metadata" in text or "show name" in text:
        return "SKIP_METADATA"
    if "tag target preparation" in text or "rename compliantly" in text or "copy" in text and "failed" in text:
        return "SKIP_TARGET_PREP"
    if "audio files" in text and "no" in text:
        return "SKIP_NO_AUDIO"
    return "SKIP_TAGGING"


def _warning_line(folder: str, reason: str, emit: Optional[Callable[[str], None]], code: str = "WARN_TAGGING") -> None:
    reason_code = compact_ws(str(code or "WARN_TAGGING")).upper().replace(" ", "_")
    if not reason_code.startswith("WARN"):
        reason_code = "WARN_" + reason_code
    _emit(emit, f"{reason_code}: {folder} | {reason}")


def _tag_output_line_is_error(line: str) -> bool:
    text = str(line or "").strip()
    upper = text.upper()
    if not text:
        return False
    if upper.startswith(("RENAME_COMPLIANTLY:", "RENAME_COMPLIANTLY_UNCHANGED:",
                         "RENAME_COMPLIANTLY_TRANSFERRED:", "RENAME_COMPLIANTLY_COMPLETED_WITHOUT_HISTORY:",
                         "RENAME_COMPLIANTLY_SUMMARY:")):
        return False
    if upper.startswith(("ERROR", "WARN", "SKIP", "CANCELLED")):
        return True
    if upper.startswith(("TAG_SKIP", "TAG_COPY_AND_DELETE_SKIP", "RENAME_COMPLIANTLY_SKIP")):
        return True
    if "_FAILED" in upper or " FAILED" in upper or "FILE_ERROR" in upper or "CONVERT_SHN_ERROR" in upper:
        return True
    match = re.search(r"\bfile_errors=(\d+)", text, re.IGNORECASE)
    if match and int(match.group(1) or 0) > 0:
        return True
    return False




def _mapping_values(mapping, key_name: str) -> List[str]:
    """Return all values for one case-insensitive mapping key as strings."""
    target = str(key_name or "").casefold()
    for key in getattr(mapping, "keys", lambda: [])():
        if str(key).casefold() != target:
            continue
        values = mapping.get(key)
        if values is None:
            return []
        if not isinstance(values, (list, tuple)):
            values = [values]
        return [str(value) for value in values]
    return []


def _mapping_has_any_key(mapping, names: Sequence[str]) -> bool:
    wanted = {str(name).casefold() for name in names}
    return any(str(key).casefold() in wanted for key in getattr(mapping, "keys", lambda: [])())


def _easy_audio_tags_match_target(audio, artist: str, album: str, track_number: object, title: str) -> bool:
    if audio is None or getattr(audio, "tags", None) is None:
        return False
    if _mapping_has_any_key(audio, UNWANTED_TOTAL_DISC_TAG_KEYS):
        return False
    return (
        _mapping_values(audio, "artist") == [artist]
        and _mapping_values(audio, "album") == [album]
        and _mapping_values(audio, "title") == [title]
        and _mapping_values(audio, "tracknumber") == [str(track_number)]
    )


def _id3_tags_match_target(path_name: str, artist: str, album: str, track_number: object, title: str) -> bool:
    if ID3 is None:
        return False
    try:
        tags = ID3(path_name)
    except Exception:
        return False
    if tags.getall("TPOS"):
        return False
    for frame in tags.values():
        if str(getattr(frame, "FrameID", "")).upper() == "TXXX" and str(getattr(frame, "desc", "")).upper() in UNWANTED_TOTAL_DISC_ID3_TXXX_DESCS:
            return False
    def exact_text(frame_id: str, expected: str) -> bool:
        frames = tags.getall(frame_id)
        if len(frames) != 1:
            return False
        text = getattr(frames[0], "text", [])
        if not isinstance(text, (list, tuple)):
            text = [text]
        return [str(value) for value in text] == [expected]
    return (
        exact_text("TPE1", artist)
        and exact_text("TALB", album)
        and exact_text("TIT2", title)
        and exact_text("TRCK", str(track_number))
    )


def _mp4_tags_match_target(path_name: str, artist: str, album: str, track_number: object, title: str) -> bool:
    if MP4 is None:
        return False
    try:
        audio = MP4(path_name)
    except Exception:
        return False
    if any(key in audio for key in ("disk", "----:com.apple.iTunes:TRACKTOTAL", "----:com.apple.iTunes:DISCNUMBER", "----:com.apple.iTunes:DISCTOTAL")):
        return False
    try:
        expected_track = int(str(track_number).lstrip("0") or "0")
        actual_track = int((audio.get("trkn") or [(0, 0)])[0][0])
        actual_total = int((audio.get("trkn") or [(0, 0)])[0][1])
    except Exception:
        return False
    return (
        list(audio.get("\xa9ART") or []) == [artist]
        and list(audio.get("\xa9alb") or []) == [album]
        and list(audio.get("\xa9nam") or []) == [title]
        and actual_track == expected_track
        and actual_total == 0
    )


def _easy_audio_tags_exact_cleanup_target(audio, artist: str, album: str, track_number: object, title: str) -> bool:
    if not _easy_audio_tags_match_target(audio, artist, album, track_number, title):
        return False
    allowed = {"artist", "album", "title", "tracknumber"}
    return {str(key).casefold() for key in getattr(audio, "keys", lambda: [])()} == allowed


def _flac_tags_exact_cleanup_target(path_name: str, artist: str, album: str, track_number: object, title: str) -> bool:
    if FLAC is None:
        return False
    try:
        audio = FLAC(path_name)
    except Exception:
        return False
    if not _easy_audio_tags_match_target(audio, artist, album, track_number, title):
        return False
    allowed = {"artist", "album", "title", "tracknumber"}
    if {str(key).casefold() for key in audio.keys()} != allowed:
        return False
    return not bool(getattr(audio, "pictures", []))


def _id3_tags_exact_cleanup_target(path_name: str, artist: str, album: str, track_number: object, title: str) -> bool:
    if not _id3_tags_match_target(path_name, artist, album, track_number, title):
        return False
    try:
        tags = ID3(path_name)
    except Exception:
        return False
    allowed = {"TPE1", "TALB", "TIT2", "TRCK"}
    return all(str(getattr(frame, "FrameID", "")).upper() in allowed for frame in tags.values())


def _mp4_tags_exact_cleanup_target(path_name: str, artist: str, album: str, track_number: object, title: str) -> bool:
    if not _mp4_tags_match_target(path_name, artist, album, track_number, title):
        return False
    try:
        audio = MP4(path_name)
    except Exception:
        return False
    return set(audio.keys()) == {"\xa9ART", "\xa9alb", "\xa9nam", "trkn"}


def _audio_tags_already_match(path_name: str, artist: str, album: str, track_number: object, title: str, delete_extra_tags: bool = False) -> bool:
    """Return True only when a tag write would make no requested metadata change."""
    ext = os.path.splitext(path_name)[1].lower()
    if delete_extra_tags and ext == ".mp3":
        return _id3_tags_exact_cleanup_target(path_name, artist, album, track_number, title)
    if delete_extra_tags and ext == ".flac":
        return _flac_tags_exact_cleanup_target(path_name, artist, album, track_number, title)
    if delete_extra_tags and ext in {".m4a", ".alac"}:
        return _mp4_tags_exact_cleanup_target(path_name, artist, album, track_number, title)
    if ext in {".m4a", ".alac"}:
        return _mp4_tags_match_target(path_name, artist, album, track_number, title)
    try:
        audio = MutagenFile(path_name, easy=True)
        if delete_extra_tags:
            if _easy_audio_tags_exact_cleanup_target(audio, artist, album, track_number, title):
                return True
        elif _easy_audio_tags_match_target(audio, artist, album, track_number, title):
            return True
    except Exception as exc:  # noqa: BLE001 - read-only optimization boundary
        debug_suppressed_exception(__name__, exc)
    if ext == ".mp3":
        return _id3_tags_match_target(path_name, artist, album, track_number, title)
    return False

def _write_easy_tags(path_name: str, artist: str, album: str, track_number: object, title: str) -> None:
    audio = MutagenFile(path_name, easy=True)
    if audio is None:
        raise TaggerError("mutagen could not identify audio type")
    if getattr(audio, "tags", None) is None:
        audio.add_tags()
    _clear_total_disc_easy_tags(audio)
    audio["artist"] = [artist]
    audio["album"] = [album]
    audio["title"] = [title]
    audio["tracknumber"] = [str(track_number)]
    from tlo_atomic_audio import save_audio_tags
    save_audio_tags(audio, path_name)


def _write_id3_tags(path_name: str, artist: str, album: str, track_number: object, title: str) -> None:
    if ID3 is None:
        raise TaggerError("ID3 fallback unavailable")
    try:
        tags = ID3(path_name)
    except ID3NoHeaderError:
        tags = ID3()
    tags.delall("TPE1")
    tags.delall("TALB")
    tags.delall("TIT2")
    tags.delall("TRCK")
    _clear_total_disc_id3_tags(tags)
    tags.add(TPE1(encoding=3, text=[artist]))
    tags.add(TALB(encoding=3, text=[album]))
    tags.add(TIT2(encoding=3, text=[title]))
    tags.add(TRCK(encoding=3, text=[str(track_number)]))
    tags.save(path_name)


def _write_flac_tags(path_name: str, artist: str, album: str, track_number: object, title: str) -> None:
    if FLAC is None:
        raise TaggerError("FLAC fallback unavailable")
    audio = FLAC(path_name)
    _clear_total_disc_easy_tags(audio)
    audio["artist"] = artist
    audio["album"] = album
    audio["title"] = title
    audio["tracknumber"] = str(track_number)
    from tlo_atomic_audio import save_audio_tags
    save_audio_tags(audio, path_name)


def _write_mp4_tags(path_name: str, artist: str, album: str, track_number: object, title: str, total_tracks: int) -> None:
    if MP4 is None:
        raise TaggerError("MP4 fallback unavailable")
    audio = MP4(path_name)
    _clear_total_disc_mp4_tags(audio)
    audio["\xa9ART"] = [artist]
    audio["\xa9alb"] = [album]
    audio["\xa9nam"] = [title]
    audio["trkn"] = [(int(str(track_number).lstrip("0") or "0"), 0)]
    from tlo_atomic_audio import save_audio_tags
    save_audio_tags(audio, path_name)


def _write_clean_id3_tags(path_name: str, artist: str, album: str, track_number: object, title: str) -> None:
    if ID3 is None:
        raise TaggerError("ID3 fallback unavailable")
    try:
        tags = ID3(path_name)
    except ID3NoHeaderError:
        tags = ID3()
    tags.clear()
    tags.add(TPE1(encoding=3, text=[artist]))
    tags.add(TALB(encoding=3, text=[album]))
    tags.add(TIT2(encoding=3, text=[title]))
    tags.add(TRCK(encoding=3, text=[str(track_number)]))
    tags.save(path_name)


def _write_clean_flac_tags(path_name: str, artist: str, album: str, track_number: object, title: str) -> None:
    if FLAC is None:
        raise TaggerError("FLAC fallback unavailable")
    audio = FLAC(path_name)
    audio.clear()
    clear_pictures = getattr(audio, "clear_pictures", None)
    if callable(clear_pictures):
        clear_pictures()
    audio["artist"] = artist
    audio["album"] = album
    audio["title"] = title
    audio["tracknumber"] = str(track_number)
    from tlo_atomic_audio import save_audio_tags
    save_audio_tags(audio, path_name)


def _write_clean_mp4_tags(path_name: str, artist: str, album: str, track_number: object, title: str) -> None:
    if MP4 is None:
        raise TaggerError("MP4 fallback unavailable")
    audio = MP4(path_name)
    if getattr(audio, "tags", None) is None:
        audio.add_tags()
    audio.tags.clear()
    audio["\xa9ART"] = [artist]
    audio["\xa9alb"] = [album]
    audio["\xa9nam"] = [title]
    audio["trkn"] = [(int(str(track_number).lstrip("0") or "0"), 0)]
    from tlo_atomic_audio import save_audio_tags
    save_audio_tags(audio, path_name)


def _write_clean_easy_tags(path_name: str, artist: str, album: str, track_number: object, title: str) -> None:
    audio = MutagenFile(path_name, easy=True)
    if audio is None:
        raise TaggerError("mutagen could not identify audio type")
    if getattr(audio, "tags", None) is None:
        audio.add_tags()
    clear = getattr(audio, "clear", None)
    if callable(clear):
        clear()
    elif getattr(audio, "tags", None) is not None and hasattr(audio.tags, "clear"):
        audio.tags.clear()
    else:
        raise TaggerError("audio tag container cannot be cleared")
    audio["artist"] = [artist]
    audio["album"] = [album]
    audio["title"] = [title]
    audio["tracknumber"] = [str(track_number)]
    from tlo_atomic_audio import save_audio_tags
    save_audio_tags(audio, path_name)


def _write_cleanup_tags(path_name: str, artist: str, album: str, track_number: object, title: str) -> None:
    ext = os.path.splitext(path_name)[1].lower()
    if ext == ".mp3":
        _write_clean_id3_tags(path_name, artist, album, track_number, title)
        return
    if ext == ".flac":
        _write_clean_flac_tags(path_name, artist, album, track_number, title)
        return
    if ext in {".m4a", ".alac"}:
        _write_clean_mp4_tags(path_name, artist, album, track_number, title)
        return
    _write_clean_easy_tags(path_name, artist, album, track_number, title)


def _check_tag_format(path_name, track_number, delete_extra_tags):
    ext = os.path.splitext(path_name)[1].lower()
    from mutagen import MutagenError
    try:
        audio = checked_tag_container(path_name)
    except MutagenError as exc:
        raise TagFormatError(_normalize_tag_write_error(path_name, exc)) from exc
    if ext in {".wv", ".ape"} and "Track" in audio:
        # The generic writer sets TrackNumber. Preserve an existing APEv2 Track.
        current = str(audio["Track"]).strip()
        if delete_extra_tags or current.lstrip("0") != str(track_number).lstrip("0"):
            raise TagFormatError(f"Existing APEv2 Track {current!r} would conflict or be removed")


def write_audio_tags(path_name: str, artist: str, album: str, track_number: object, title: str, total_tracks: int = 0, delete_extra_tags: bool = False) -> bool:
    """Write requested tags only when the file would actually change.

    Returns True when a save occurred and False when the existing requested
    metadata already matched exactly (including absence of obsolete total/disc
    tags).
    """
    ext = os.path.splitext(path_name)[1].lower()
    _check_tag_format(path_name, track_number, delete_extra_tags)
    if not _is_taggable_audio_file(path_name):
        raise TaggerError(f"unsupported or non-taggable audio extension: {ext or '(none)'}")
    artist = standard_ascii_text(artist, fallback="Unknown") or "Unknown"
    album = standard_ascii_text(album, fallback="Unknown") or "Unknown"
    title = normalize_tag_title_printable(title) or "unknown"
    if _audio_tags_already_match(path_name, artist, album, track_number, title, delete_extra_tags=bool(delete_extra_tags)):
        return False
    if delete_extra_tags:
        try:
            _write_cleanup_tags(path_name, artist, album, track_number, title)
            return True
        except Exception as cleanup_exc:
            raise TaggerError(_normalize_tag_write_error(path_name, cleanup_exc)) from cleanup_exc
    try:
        _write_easy_tags(path_name, artist, album, track_number, title)
        return True
    except Exception as first_exc:
        fallback_exc = first_exc
    try:
        if ext == ".mp3":
            _write_id3_tags(path_name, artist, album, track_number, title)
            return True
        if ext == ".flac":
            _write_flac_tags(path_name, artist, album, track_number, title)
            return True
        if ext in {".m4a", ".alac"}:
            _write_mp4_tags(path_name, artist, album, track_number, title, int(total_tracks or 0))
            return True
    except Exception as second_exc:
        fallback_exc = second_exc
    raise TaggerError(_normalize_tag_write_error(path_name, fallback_exc))


def _folder_label(group: dict) -> str:
    return group.get("main_dir_path", "") or group.get("main_dir_name", "") or "(unknown folder)"


def _rescan_group_audio_files(group: dict) -> List[str]:
    """Return all audio files from the known group folders.

    Phase 1 intentionally carries only a representative media path per folder.
    Tagging is different: when tags are actually being written, every eligible
    audio file in the already-identified folder(s) must be visited.  Rescan the
    known music directories at tagging time, and use the carried sample paths
    only as a fallback for older tests/logs or inaccessible folders.
    """
    seen = set()
    audio_files: List[str] = []

    def add(path_name: str) -> None:
        normalized = os.path.normpath(path_name or "")
        if not normalized:
            return
        key = normalized.casefold()
        if key in seen or not _is_audio_file(normalized):
            return
        seen.add(key)
        audio_files.append(normalized)

    for music_dir in group.get("music_dirs", []) or []:
        normalized_dir = os.path.normpath(music_dir or "")
        if not normalized_dir or not os.path.isdir(normalized_dir):
            continue
        try:
            with os.scandir(normalized_dir) as entries:
                children = sorted(list(entries), key=lambda entry: entry.name.lower())
        except (OSError, PermissionError):
            continue
        for entry in children:
            try:
                if entry.is_file(follow_symlinks=False):
                    add(entry.path)
            except (OSError, PermissionError):
                continue

    if audio_files:
        return sorted(audio_files, key=_audio_track_order)

    for path_name in group.get("music_files", []) or []:
        add(path_name)
    return sorted(audio_files, key=_audio_track_order)


def _is_shn_audio_file(path_name: str) -> bool:
    return os.path.splitext(str(path_name or ""))[1].lower() in SHN_AUDIO_EXTENSIONS


def _compliant_rename_show_name_from_record(record) -> str:
    return resolved_show_target(record)[0]


def _folder_name_write_needed(source_root: str, target_name: str) -> bool:
    """Return True when Rename Compliantly would change spelling or capitalization."""
    return folder_name_write_needed(source_root, target_name)

def _unique_destination_path(parent_dir: str, folder_name: str, source_root: str = "") -> str:
    """Allocate a collision-safe destination classified as copy or alt.

    A plain target name is used when available. If the target name already
    exists, `(copyN)` is permitted only when the incoming source tree exactly
    matches an existing directory in that target-name family. Otherwise the
    collision receives a neutral `(collisionN)` marker, not an unproved alternate.
    Copy means matching FLAC filenames and exact sizes (no byte hashing).
    """
    base = safe_compliant_folder_name(folder_name)
    candidate = os.path.normpath(os.path.join(parent_dir, base))
    if not os.path.exists(candidate):
        return candidate

    source_root = os.path.normpath(str(source_root)) if source_root else ""
    is_exact_copy = bool(source_root) and has_exact_tree_match_in_family(source_root, parent_dir, base)
    suffix = "copy" if is_exact_copy else "collision"
    for idx in range(1, 10000):
        candidate = os.path.normpath(os.path.join(parent_dir, f"{base} ({suffix}{idx})"))
        if not os.path.exists(candidate):
            return candidate
    raise TaggerError(f"could not allocate unique {suffix} destination folder under {parent_dir}")


def _copy_tree_into_reserved_directory(source_root: str, destination_root: str) -> None:
    if _tree_contains_symlink(source_root):
        raise TaggerError(f"Tag Copy refuses a source tree containing symbolic links: {source_root}")
    shutil.copytree(source_root, destination_root, symlinks=True, dirs_exist_ok=True, ignore=_ignore_held_shn_originals)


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
    except Exception:
        return path_name


def _rewrite_group_paths(group: dict, old_root: str, new_root: str, *, mutate: bool = False) -> dict:
    target = group if mutate else dict(group)
    for key in ("main_dir_path", "setlist_file"):
        if target.get(key):
            target[key] = _rewrite_path_under_root(target[key], old_root, new_root)
    for key in ("music_dirs", "music_files", "music_sample_files", "txt_files", "setlist_files"):
        values = target.get(key, []) or []
        target[key] = [_rewrite_path_under_root(value, old_root, new_root) for value in values]
    if target.get("flac_tag_samples"):
        target["flac_tag_samples"] = [dict(sample, file=_rewrite_path_under_root(sample.get("file", ""), old_root, new_root))
                                      for sample in target["flac_tag_samples"]]
    if target.get("main_dir_path"):
        target["main_dir_name"] = os.path.basename(os.path.normpath(target["main_dir_path"]))
    return target


def _rewrite_record_paths(record, old_root: str, new_root: str, *, mutate: bool = False):
    target = record if mutate else copy.copy(record)
    # Re-inventory reconciliation needs to distinguish a real disappearance from
    # a folder that this run renamed or transferred. Preserve the first physical
    # MAIN_DIR_PATH before any rewrite; later rewrites keep that original source.
    if hasattr(target, "original_main_dir_path") and not getattr(target, "original_main_dir_path", ""):
        setattr(target, "original_main_dir_path", os.path.normpath(str(old_root or "")))
    for attr in ("main_dir_path", "setlist_file"):
        value = getattr(target, attr, "")
        if value:
            setattr(target, attr, _rewrite_path_under_root(value, old_root, new_root))
    music_dirs = list(getattr(target, "music_dirs", []) or [])
    if music_dirs:
        setattr(target, "music_dirs", [_rewrite_path_under_root(value, old_root, new_root) for value in music_dirs])
    setlist_files = list(getattr(target, "setlist_files", []) or [])
    if setlist_files:
        setattr(target, "setlist_files", [_rewrite_path_under_root(value, old_root, new_root) for value in setlist_files])
    if getattr(target, "flac_tag_samples", None):
        target.flac_tag_samples = [dict(sample, file=_rewrite_path_under_root(sample.get("file", ""), old_root, new_root))
                                   for sample in target.flac_tag_samples]
    if getattr(target, "main_dir_path", ""):
        leaf = os.path.basename(os.path.normpath(getattr(target, "main_dir_path")))
        setattr(target, "main_dir_name", leaf)
        planned = safe_compliant_folder_name(_compliant_rename_show_name_from_record(target))
        allocated = re.fullmatch(re.escape(planned) + r" (\((?:copy|collision)\d+\))", leaf)
        if allocated:
            marker = allocated[1]
            target.show_name = compact_ws(f"{target.show_name} {marker}")
            target.parentheticals = compact_ws(f"{getattr(target, 'parentheticals', '')} {marker}")
            if hasattr(target, "relationship_kind"):
                target.relationship_kind = "copy" if marker.startswith("(copy") else "uncertain"
                target.relationship_suffix = compact_ws(f"{target.relationship_suffix} {marker}")
                target.relationship_reason = "destination allocation: matching FLAC manifest" if marker.startswith("(copy") else "unresolved destination collision"
    return target


def _path_is_under(path_name: str, parent: str) -> bool:
    try:
        normalized_path = os.path.normpath(path_name)
        normalized_parent = os.path.normpath(parent)
        return os.path.commonpath([normalized_path, normalized_parent]) == normalized_parent
    except Exception:
        return False


def _paths_on_same_filesystem(path_a: str, path_b: str) -> bool:
    try:
        return os.stat(path_a).st_dev == os.stat(path_b).st_dev
    except OSError:
        return False


def _raise_verification_walk_error(error: OSError) -> None:
    raise error


def _file_size_map(root: str) -> Dict[str, int]:
    """Return relative file sizes or fail verification on any unreadable stat."""
    result: Dict[str, int] = {}
    for current_dir, _dir_names, file_names in os.walk(root, onerror=_raise_verification_walk_error):
        _dir_names[:] = [name for name in _dir_names if not is_tlo_work_directory(name)]
        for file_name in file_names:
            full_path = os.path.join(current_dir, file_name)
            relative = os.path.relpath(full_path, root)
            key = os.path.normcase(os.path.normpath(relative))
            try:
                result[key] = os.path.getsize(full_path)
            except OSError as exc:
                raise TaggerError(f"Copy verification could not stat {full_path}: {exc}") from exc
    return result


def _directory_path_set(root: str) -> set[str]:
    """Return every descendant directory path, including empty directories."""
    result: set[str] = set()
    for current_dir, dir_names, _file_names in os.walk(root, onerror=_raise_verification_walk_error):
        dir_names[:] = [name for name in dir_names if not is_tlo_work_directory(name)]
        for dir_name in dir_names:
            full_path = os.path.join(current_dir, dir_name)
            relative = os.path.relpath(full_path, root)
            result.add(os.path.normcase(os.path.normpath(relative)))
    return result


def _tree_contains_symlink(root: str) -> bool:
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        for name in list(dirs) + list(files):
            if os.path.islink(os.path.join(current, name)):
                return True
    return False


def _ignore_held_shn_originals(_directory: str, names) -> set[str]:
    """Recovery-only originals must never be copied to a trader's directory."""
    return {name for name in names if is_tlo_work_directory(name)}


def _copy_entire_directory_tree(source_root: str, destination_root: str) -> None:
    """Copy the complete source folder, refusing untrusted symlink trees."""
    if _tree_contains_symlink(source_root):
        raise TaggerError(f"Tag Copy refuses a source tree containing symbolic links: {source_root}")
    shutil.copytree(source_root, destination_root, symlinks=True, ignore=_ignore_held_shn_originals)


def _owned_partial_copy_path(destination_root: str) -> str:
    """Return a non-existent, Phase-1-pruned sibling path for compatibility."""
    parent = os.path.dirname(destination_root)
    for _ in range(20):
        candidate = os.path.join(parent, f".tlo-partial-{uuid.uuid4().hex}")
        if not os.path.lexists(candidate):
            return candidate
    raise TaggerError("Could not allocate a unique temporary copy path")


def _create_owned_partial_copy(parent_dir: str) -> str:
    """Create this invocation's exclusive staging directory beside the final tree."""
    return tempfile.mkdtemp(prefix=".tlo-partial-", dir=parent_dir)


def _cleanup_owned_partial(path_name: str) -> None:
    """Clean only the exact work tree created by this invocation."""
    if path_name and os.path.basename(path_name).startswith(".tlo-partial-") and os.path.isdir(path_name) and not os.path.islink(path_name):
        shutil.rmtree(path_name, ignore_errors=True)


def _publish_staged_directory_noreplace(stage: str, target: str) -> None:
    """Atomically publish a complete tree, without ever replacing a foreign target.

    os.replace and ordinary POSIX os.rename may overwrite an existing empty
    directory. Use native no-replace rename APIs instead; fail closed if none
    is available. The final show name is never exposed while bytes are copied.
    """
    if os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, "Destination already exists", target)
    if os.name == "nt":
        # Windows rename fails when a directory already exists at destination.
        os.rename(stage, target)
        return
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        fn = getattr(libc, "renameat2", None)
        if fn is None:
            raise TaggerError("Atomic non-overwriting directory publish is unavailable")
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        result = fn(-100, os.fsencode(stage), -100, os.fsencode(target), 1)  # RENAME_NOREPLACE
    elif sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        fn = getattr(libc, "renamex_np", None)
        if fn is None:
            raise TaggerError("Atomic non-overwriting directory publish is unavailable")
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        result = fn(os.fsencode(stage), os.fsencode(target), 0x00000004)  # RENAME_EXCL
    else:
        raise TaggerError("Atomic non-overwriting directory publish is unavailable on this platform")
    if result != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), target)


def _publish_verified_transfer(stage: str, parent: str, name: str, match_root: str) -> str:
    """Publish an owned, verified staging tree without overwriting existing folders."""
    for _ in range(100):
        target = _unique_destination_path(parent, name, match_root)
        try:
            _publish_staged_directory_noreplace(stage, target)
            return target
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                continue
            raise
    raise TaggerError(f"Could not atomically publish verified transfer under {parent}")


def _verify_copy_exact(source_root: str, destination_root: str) -> None:
    """Require complete structure, size, and SHA-256 identity before deletion."""
    if not directory_trees_exactly_match(source_root, destination_root):
        raise TaggerError("Copy verification failed: SHA-256 tree comparison did not match")


def _verify_copy_by_file_size(source_root: str, destination_root: str) -> None:
    # Verification covers the complete recursive tree. File paths and sizes
    # prove file contents were copied; directory paths additionally prove empty
    # and non-music descendant folders were retained.
    source_sizes = _file_size_map(source_root)
    destination_sizes = _file_size_map(destination_root)
    source_dirs = _directory_path_set(source_root)
    destination_dirs = _directory_path_set(destination_root)
    if source_sizes != destination_sizes or source_dirs != destination_dirs:
        missing = sorted(set(source_sizes) - set(destination_sizes))[:5]
        extra = sorted(set(destination_sizes) - set(source_sizes))[:5]
        mismatched = sorted(
            rel for rel in set(source_sizes) & set(destination_sizes)
            if source_sizes.get(rel) != destination_sizes.get(rel)
        )[:5]
        missing_dirs = sorted(source_dirs - destination_dirs)[:5]
        extra_dirs = sorted(destination_dirs - source_dirs)[:5]
        details = []
        if missing:
            details.append(f"missing={missing}")
        if extra:
            details.append(f"extra={extra}")
        if mismatched:
            details.append(f"size_mismatch={mismatched}")
        if missing_dirs:
            details.append(f"missing_dirs={missing_dirs}")
        if extra_dirs:
            details.append(f"extra_dirs={extra_dirs}")
        raise TaggerError("Copy verification failed" + (": " + "; ".join(details) if details else ""))


def _copy_verify_and_publish(source: str, parent: str, name: str, *, exact: bool) -> str:
    """Stage complete copy and atomically publish; SHA-256 gates source deletion.

    For ordinary Tag Copy, exact=False means recursive path/size verification.
    For cross-volume Copy/Delete, exact=True adds bytewise SHA-256 identity.
    Neither path can expose a half-copied normal show folder.
    """
    stage = _create_owned_partial_copy(parent)
    try:
        _copy_tree_into_reserved_directory(source, stage)
        if _tree_contains_symlink(stage):
            raise TaggerError(f"Copied tree contains a symbolic link: {stage}")
        _verify_copy_by_file_size(source, stage)
        if exact:
            _verify_copy_exact(source, stage)
        return _publish_verified_transfer(stage, parent, name, source)
    finally:
        _cleanup_owned_partial(stage)


def _move_via_owned_stage(source: str, parent: str, name: str) -> str:
    """Atomic same-filesystem moves through pruned staging, with safe rollback.

    A crash after the first rename leaves the whole show at its marked staging
    path, never a partly populated published show. When publication fails, an
    atomic no-overwrite rollback restores the original source if possible.
    """
    if _tree_contains_symlink(source):
        raise TaggerError(f"Copy/Delete refuses a source tree containing symbolic links: {source}")
    from tlo_staging_recovery import clear_move_journal, record_same_volume_move

    stage = _owned_partial_copy_path(os.path.join(parent, name))
    # fsync the record before the first rename, when the original path exists.
    # A crash before publication can then be restored explicitly by Reverse.
    journal = record_same_volume_move(source, stage, os.path.join(parent, name))
    try:
        _publish_staged_directory_noreplace(source, stage)
    except BaseException:
        clear_move_journal(journal)
        raise
    try:
        result = _publish_verified_transfer(stage, parent, name, stage)
        clear_move_journal(journal)
        return result
    except BaseException as error:
        try:
            _publish_staged_directory_noreplace(stage, source)
        except Exception as rollback_error:
            raise TaggerError(
                f"Copy/Delete publication failed and source rollback failed: {error}; "
                f"show retained in excluded staging folder {stage}; "
                f"recover with tlo-reverse --recover-staging {parent}; "
                f"rollback error: {rollback_error}"
            ) from error
        clear_move_journal(journal)
        raise


def prepare_inventory_copy_delete_target(
    config: Config,
    group: dict,
    record,
    emit: Optional[Callable[[str], None]] = None,
    *, preserve_name: bool = False,
) -> Tuple[dict, object]:
    """Copy/move the original inventory folder away after metadata capture.

    The returned group/record point at the moved/copied folder. Inventory-time
    callers should use the returned record for log/bootlist output because
    Copy/Delete Original removes the source and makes the destination the
    inventoried tree.
    """
    destination_parent = os.path.normpath(str(getattr(config, "tag_copy_and_delete_path", "") or "").strip())
    if not destination_parent:
        return group, record
    if not os.path.isabs(destination_parent) or not os.path.isdir(destination_parent):
        raise TaggerError(f"Tag Copy and Delete Path is not a valid existing full path: {destination_parent}")

    source_root = os.path.normpath(group.get("main_dir_path", "") or "")
    if not source_root or not os.path.isdir(source_root):
        raise TaggerError(f"Tag Copy and Delete source folder is not a valid directory: {source_root}")
    if os.path.normcase(source_root) == os.path.normcase(destination_parent) or _path_is_under(destination_parent, source_root):
        raise TaggerError("Tag Copy and Delete destination must not be the source folder or a child of it")

    # Never delete or transfer recovery data as a side effect of moving a show.
    for current, directories, _files in os.walk(source_root, onerror=_raise_verification_walk_error):
        if any(is_tlo_work_directory(name) for name in directories):
            raise TaggerError(f"Copy/Delete refused: TLO recovery/work directory under {current}; move it to a safe separate location first")
    source_leaf = os.path.basename(source_root) or compact_ws(getattr(record, "main_dir_name", "")) or "TLO Show"
    use_compliant_name = not preserve_name and bool(getattr(config, "rename_compliantly", False))
    destination_leaf = source_leaf
    if use_compliant_name:
        destination_leaf, reason = resolved_show_target(record, source_leaf)
        if not destination_leaf:
            raise TaggerError(f"Rename Compliantly refused: {reason}")
        commit_resolved_show_name(record, destination_leaf)
    accepted_leaf = destination_leaf if use_compliant_name else ""
    from tlo_relationship_reverse import guard_master_directory_move
    guard_master_directory_move(getattr(config, "TLOHome", ""), source_root,
                                os.path.join(destination_parent, destination_leaf))
    if _paths_on_same_filesystem(source_root, destination_parent):
        try:
            destination_root = _move_via_owned_stage(source_root, destination_parent, destination_leaf)
        except TaggerError:
            raise
        except Exception as exc:
            raise TaggerError(f"Tag Copy and Delete staged move failed: {exc}") from exc
        _emit(emit, f"TAG_COPY_DELETE_MOVE: {source_root} -> {destination_root}")
    else:
        try:
            # The original is untouched until every file has passed both
            # recursive size/structure and SHA-256 checks and the verified
            # staging directory has been atomically published.
            destination_root = _copy_verify_and_publish(
                source_root, destination_parent, destination_leaf, exact=True,
            )
        except TaggerError:
            raise
        except Exception as exc:
            raise TaggerError(f"Tag Copy and Delete staged copy failed (source retained): {exc}") from exc
        try:
            shutil.rmtree(source_root)
        except Exception as exc:
            # Do not remove the published verified destination; the original
            # may be partially removed and requires explicit reconciliation.
            raise CopyDeleteCleanupError(
                f"Tag Copy and Delete source cleanup failed after destination verification: {exc}. "
                f"Destination verified; source may be partially removed at {source_root}; destination={destination_root}",
                destination_root,
            ) from exc
        _emit(emit, f"TAG_COPY_DELETE_COPY: {source_root} -> {destination_root}")

    if accepted_leaf and accepted_leaf != source_leaf:
        _emit(emit, f"RENAME_COMPLIANTLY_TRANSFERRED: {destination_root}")

    return (
        _rewrite_group_paths(group, source_root, destination_root, mutate=False),
        _rewrite_record_paths(record, source_root, destination_root, mutate=False),
    )


def prepare_inventory_tagging_target(
    config: Config,
    group: dict,
    record,
    emit: Optional[Callable[[str], None]] = None,
) -> Tuple[dict, object]:
    """Return the group/record that inventory-time tagging should modify."""
    source_root = os.path.normpath(group.get("main_dir_path", "") or "")
    if not source_root or not os.path.isdir(source_root):
        return group, record

    original_name = os.path.basename(source_root) or compact_ws(getattr(record, "main_dir_name", "")) or "TLO Show"
    use_compliant_name = bool(getattr(config, "rename_compliantly", False))
    target_name = original_name
    if use_compliant_name:
        target_name, reason = resolved_show_target(record, original_name)
        if not target_name:
            _emit(emit, f"RENAME_COMPLIANTLY_SKIP: {source_root} | {reason}")
            return group, record
        commit_resolved_show_name(record, target_name)

    if bool(getattr(config, "tag_copy_during_inventory", False)):
        destination_parent = os.path.normpath(str(getattr(config, "tag_copy_destination", "") or ""))
        if not destination_parent or not os.path.isdir(destination_parent):
            raise TaggerError(f"Tag Copy destination is not a valid directory: {destination_parent}")
        if _path_is_under(destination_parent, source_root):
            raise TaggerError("Tag Copy destination must not be the source folder or a child of it")
        try:
            from tlo_relationship_reverse import guard_master_directory_move
            guard_master_directory_move(getattr(config, "TLOHome", ""), "",
                                        os.path.join(destination_parent, target_name))
            destination_root = _copy_verify_and_publish(
                source_root, destination_parent, target_name, exact=False,
            )
            _emit(emit, f"TAG_COPY: {source_root} -> {destination_root}")
        except TaggerError:
            raise
        except Exception as exc:
            raise TaggerError(f"Tag Copy failed: {exc}") from exc
        copied_group = _rewrite_group_paths(group, source_root, destination_root, mutate=False)
        copied_group["_tag_copy_endpoints"] = (source_root, destination_root)
        return copied_group, _rewrite_record_paths(record, source_root, destination_root, mutate=False)

    if use_compliant_name:
        parent_dir = os.path.dirname(source_root)
        if not _folder_name_write_needed(source_root, target_name):
            _emit(emit, f"RENAME_COMPLIANTLY_UNCHANGED: {source_root}")
            return group, record
        direct_target = os.path.normpath(os.path.join(parent_dir, target_name))
        if os.path.lexists(direct_target) and not same_existing_entry(source_root, direct_target):
            destination_root = _unique_destination_path(parent_dir, target_name, source_root)
        else:
            destination_root = direct_target
        try:
            from tlo_relationship_reverse import guard_master_directory_move
            guard_master_directory_move(getattr(config, "TLOHome", ""), source_root, destination_root)
            rename_folder_exact_case(source_root, destination_root, no_replace=True)
        except Exception as exc:
            _emit(emit, f"RENAME_COMPLIANTLY_SKIP: {source_root} | filesystem rename failed: {exc}")
            raise TaggerError(f"Rename Compliantly failed: {exc}") from exc
        # The filesystem operation has committed. Rebase the inventory before
        # notifying observers: a logging failure cannot undo the rename.
        _rewrite_group_paths(group, source_root, destination_root, mutate=True)
        _rewrite_record_paths(record, source_root, destination_root, mutate=True)
        try:
            _emit(emit, f"RENAME_COMPLIANTLY: {source_root} -> {destination_root}")
        except Exception as exc:
            debug_suppressed_exception("committed compliant rename notification", exc)
            warning = (f"WARN_RENAME_HISTORY: {destination_root} | rename succeeded; "
                       f"success notification/history could not be recorded: {exc}. "
                       "Reverse history may be incomplete.")
            try:
                _emit(emit, warning)
            except Exception as notify_exc:
                debug_suppressed_exception("rename warning notification", notify_exc)
                console_emit(warning, error=True)
    return group, record



def _hidden_windows_subprocess_kwargs(platform_name: Optional[str] = None) -> dict:
    """Return subprocess options that prevent console windows on native Windows.

    PyInstaller one-file GUI builds otherwise allow console executables such as
    the bundled ffmpeg converter to create short-lived Windows Terminal tabs.
    Non-Windows platforms receive no extra subprocess options.
    """
    if (platform_name or os.name) != "nt":
        return {}
    kwargs = {}
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if creationflags:
        kwargs["creationflags"] = creationflags
    startupinfo_type = getattr(subprocess, "STARTUPINFO", None)
    startf_use_showwindow = getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
    if startupinfo_type is not None and startf_use_showwindow:
        startupinfo = startupinfo_type()
        startupinfo.dwFlags |= startf_use_showwindow
        if hasattr(startupinfo, "wShowWindow"):
            startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        kwargs["startupinfo"] = startupinfo
    return kwargs


def _shn_converter_available() -> bool:
    return bool(_bundled_ffmpeg_executable())

def _converted_flac_path_for_shn(path_name: str) -> str:
    stem, _ext = os.path.splitext(os.path.normpath(path_name or ""))
    return stem + ".flac"


def _verified_pcm_fingerprint(ffmpeg: str, path: str, demuxer: str) -> Tuple[str, int]:
    """Decode *all* audio to canonical 32-bit PCM; hash and count output bytes.

    A temporary file avoids buffering large concert recordings in RAM.  The
    bundled minimal FFmpeg supports pcm_s32le, but not md5/framemd5 muxers.
    Identical PCM bytes and length establish a lossless, sample-for-sample
    conversion without accepting a self-consistent but truncated FLAC MD5.
    """
    command = [
        ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-xerror",
        "-f", demuxer, "-protocol_whitelist", "file", "-i", path,
        "-map", "0:a:0", "-c:a", "pcm_s32le", "-f", "s32le", "pipe:1",
    ]
    with tempfile.TemporaryFile(mode="w+b") as pcm:
        try:
            result = subprocess.run(
                command, stdout=pcm, stderr=subprocess.PIPE, text=True,
                timeout=SHN_CONVERSION_TIMEOUT_SECONDS,
                **_hidden_windows_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TaggerError("SHN lossless PCM verification timed out") from exc
        error_text = compact_ws(result.stderr or "")
        if result.returncode != 0 or error_text:
            raise TaggerError(
                f"SHN lossless PCM verification failed ({demuxer}, exit {result.returncode})"
                + (f": {error_text[-250:]}" if error_text else "")
            )
        pcm.seek(0)
        digest = hashlib.md5(usedforsecurity=False)  # noqa: S324 - non-security audio equivalence checksum
        byte_count = 0
        for chunk in iter(lambda: pcm.read(1024 * 1024), b""):
            digest.update(chunk)
            byte_count += len(chunk)
        if byte_count == 0 or byte_count % 4:
            raise TaggerError("SHN lossless PCM verification produced no complete samples")
        return digest.hexdigest(), byte_count


def _hold_converted_shn_original(source: str) -> str:
    """Recoverably move an original to a private holding folder on its volume.

    The folder is within the SHN's parent, so USB, exFAT and WSL mounts need
    no root-directory privileges or working native Trash implementation.
    Phase-1 traversal ignores this TLO-owned holding folder.
    """
    holder = os.path.join(os.path.dirname(source), ".tlo-shn-originals")
    if os.path.islink(holder):
        raise TaggerError(f"SHN holding folder is a symbolic link: {holder}")
    try:
        os.makedirs(holder, mode=0o700, exist_ok=True)
        if os.path.islink(holder) or not os.path.isdir(holder):
            raise TaggerError(f"Unsafe SHN holding folder: {holder}")
        if os.stat(holder).st_dev != os.lstat(source).st_dev:
            raise TaggerError("SHN holding folder is not on the source volume")
        for _ in range(16):
            unique_holder = os.path.join(holder, uuid.uuid4().hex)
            try:
                os.mkdir(unique_holder, mode=0o700)
            except FileExistsError:
                continue
            target = os.path.join(unique_holder, os.path.basename(source))
            try:
                if os.path.lexists(target):
                    raise TaggerError(f"Unsafe held SHN destination already exists: {target}")
                os.rename(source, target)  # same-volume, never copy/delete
                if os.path.lexists(source) or not os.path.isfile(target):
                    raise TaggerError(f"SHN holding move could not be confirmed: {target}")
                return target
            finally:
                if os.path.isdir(unique_holder) and not os.listdir(unique_holder):
                    os.rmdir(unique_holder)
    except OSError as exc:
        raise TaggerError(f"SHN holding move failed, original retained when possible: {exc}") from exc
    raise TaggerError("Could not select a collision-free SHN holding filename")


def _trash_converted_shn_original(source: str) -> str:
    """Use native Trash first, then a recoverable same-volume holding folder."""
    from tlo_corruption import move_to_trash
    try:
        move_to_trash(source)
    except Exception:
        # If Trash has already moved the file, its state is uncertain: never
        # move unrelated data, and do not assume the original was lost.
        if not os.path.lexists(source):
            raise TaggerError("Trash reported failure after the SHN source disappeared; manual recovery required")
        return _hold_converted_shn_original(source)
    if os.path.lexists(source):
        # Some Trash backends report success without relocating the file.
        # Preserve the source using the same-volume holding fallback.
        return _hold_converted_shn_original(source)
    return "Trash"


def convert_shn_to_flac(path_name: str, emit: Optional[Callable[[str], None]] = None) -> str:
    """Convert SHN losslessly, retain original until PCM equality is proven.

    Error, truncation and unverified output fail closed. If native Trash is
    unavailable, the verified SHN is renamed into a same-volume recoverable
    holding folder. The source is never permanently deleted by the converter.
    """
    source = os.path.abspath(os.path.normpath(str(path_name or "")))
    if not _is_shn_audio_file(source):
        raise TaggerError(f"not an SHN file: {source}")
    if os.path.islink(source) or not os.path.isfile(source):
        raise TaggerError(f"SHN source must be a local regular file, not a symbolic link: {source}")
    source_stat = os.stat(source, follow_symlinks=False)
    target = _converted_flac_path_for_shn(source)
    if os.path.lexists(target):
        raise TaggerError(f"FLAC destination already exists: {target}")
    converter = _bundled_ffmpeg_executable()
    if not converter:
        raise TaggerError("bundled native SHN converter is unavailable; rebuild the application with the source-hash-pinned LGPL ffmpeg binary included")
    temp_fd, temp_target = tempfile.mkstemp(
        prefix=".tlo-convert-", suffix=".tmp.flac", dir=os.path.dirname(target) or "."
    )
    os.close(temp_fd)
    reserved_target = False
    published_target = False
    try:
        command = [
            converter, "-nostdin", "-y", "-hide_banner", "-v", "error", "-xerror",
            "-f", "shn", "-protocol_whitelist", "file", "-i", source,
            "-compression_level", "5", temp_target,
        ]
        try:
            result = subprocess.run(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                timeout=SHN_CONVERSION_TIMEOUT_SECONDS,
                **_hidden_windows_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TaggerError(f"bundled SHN converter timed out after {SHN_CONVERSION_TIMEOUT_SECONDS} seconds") from exc
        errors = compact_ws(result.stderr or "")
        if result.returncode != 0 or errors:
            raise TaggerError(
                f"bundled SHN converter failed with exit code {result.returncode}"
                + (f": {errors[-250:]}" if errors else "")
            )
        if not os.path.isfile(temp_target) or os.path.getsize(temp_target) <= 0:
            raise TaggerError("ffmpeg did not create a non-empty FLAC output")

        original_digest, original_bytes = _verified_pcm_fingerprint(converter, source, "shn")
        converted_digest, converted_bytes = _verified_pcm_fingerprint(converter, temp_target, "flac")
        if (original_digest, original_bytes) != (converted_digest, converted_bytes):
            raise TaggerError(
                "SHN->FLAC PCM mismatch: decoded sample data or count differs; original retained"
            )
        # Verify the source still refers to the original path before mutation.
        if not os.path.isfile(source) or os.path.islink(source):
            raise TaggerError("SHN source changed during conversion; refusing removal")
        current_stat = os.stat(source, follow_symlinks=False)
        if (current_stat.st_dev, current_stat.st_ino, current_stat.st_size,
                current_stat.st_mtime_ns) != (source_stat.st_dev, source_stat.st_ino,
                source_stat.st_size, source_stat.st_mtime_ns):
            raise TaggerError("SHN source identity changed during verification; refusing removal")
        try:
            reservation_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(reservation_fd)
            reserved_target = True
        except FileExistsError as exc:
            raise TaggerError(f"FLAC destination appeared during conversion; refusing overwrite: {target}") from exc
        except OSError as exc:
            raise TaggerError(f"could not reserve FLAC destination exclusively: {target}: {exc}") from exc
        os.replace(temp_target, target)
        reserved_target = False
        published_target = True
        # Deleting only *after* both independent decodes succeed and the
        # complete output is published avoids loss if ffmpeg silently truncates.
        original_location = _trash_converted_shn_original(source) or "Trash"
        _emit(emit,
              f"  CONVERTED SHN: {os.path.basename(source)} -> {os.path.basename(target)} "
              f"| verified_pcm_md5={original_digest} | pcm_bytes={original_bytes} "
              f"| original={original_location} | converter=app-bundled")
        return target
    except Exception:
        try:
            if os.path.lexists(temp_target):
                os.remove(temp_target)
        except Exception as exc:  # noqa: BLE001 - best-effort boundary
            debug_suppressed_exception(__name__, exc)
        # When the original was not relocated, remove only this run's FLAC.
        # A successfully held original remains recoverable in its own folder.
        if reserved_target or (published_target and os.path.lexists(source)):
            try:
                if os.path.lexists(target):
                    os.remove(target)
            except Exception as exc:  # noqa: BLE001 - best-effort boundary
                debug_suppressed_exception(__name__, exc)
        raise


def _tag_exclusion_reason(path_name: str) -> str:
    """Return a reason to skip an inventory-only audio format before tagging."""
    if has_media_extension(path_name, TAGGABLE_AUDIO_EXTENSIONS):
        return ""
    if _is_shn_audio_file(path_name):
        return "SHN is not directly taggable; enable Convert shn to convert before tagging"
    return f"no supported tag writer for {os.path.splitext(path_name)[1].lower() or '(none)'}"


def _prepare_audio_files_for_tagging(
    config: Config,
    group: dict,
    audio_files: Sequence[str],
    emit: Optional[Callable[[str], None]] = None,
) -> Tuple[List[str], int]:
    """Convert SHN files when requested and retain real audio track positions.

    SHN files are inventory media but not directly taggable.  When --convert-shn
    is enabled, convert them before title selection so the setlist/audio count is
    compared against the complete audio sequence. Inventory-only files retain
    their track positions but are excluded from tag writes. Failed conversions
    are logged and skipped; successful conversions replace the SHN path with the
    verified FLAC path and move the original to Trash.
    """
    converted_or_existing: List[str] = []
    errors = 0
    convert_enabled = bool(getattr(config, "convert_shn", False))
    for audio_path in sorted(list(audio_files or []), key=_audio_track_order):
        path = os.path.normpath(str(audio_path or ""))
        if not path:
            continue
        if _is_sample_audio_file(path):
            _emit(emit, f"  SKIP SAMPLE AUDIO: {os.path.basename(path)}")
            continue
        if _is_shn_audio_file(path):
            if not convert_enabled:
                converted_or_existing.append(path)
                continue
            try:
                converted_or_existing.append(convert_shn_to_flac(path, emit=emit))
            except Exception as exc:
                errors += 1
                _emit(emit, _format_tag_file_error_line(path, f"SHN conversion failed: {exc}"))
            continue
        converted_or_existing.append(path)
    # Keep the group's file list current for debug copies and later fallbacks.
    group["music_files"] = list(converted_or_existing)
    return sorted(converted_or_existing, key=_audio_track_order), errors


def empty_shn_conversion_stats() -> Dict[str, int]:
    return {"groups": 0, "converted": 0, "errors": 0}


def merge_shn_conversion_stats(total: Dict[str, int], subtotal: Dict[str, int]) -> Dict[str, int]:
    for key in ("groups", "converted", "errors"):
        total[key] = int(total.get(key, 0) or 0) + int(subtotal.get(key, 0) or 0)
    return total


def convert_group_shn_files_only(
    config: Config,
    group: dict,
    emit: Optional[Callable[[str], None]] = None,
    context: str = "",
) -> Dict[str, int]:
    """Convert SHN/SHNF files for an already-discovered group without tagging.

    This is used when the user checks Convert shn but does not enable a tagging
    mode.  It performs the same conservative conversion as tagging preparation:
    the app-bundled converter is required, an existing FLAC destination is never
    overwritten, and the original SHN/SHNF file is deleted only after the FLAC is
    successfully written.
    """
    stats = empty_shn_conversion_stats()
    if not bool(getattr(config, "convert_shn", False)):
        return stats

    raw_audio_files = _rescan_group_audio_files(group)
    shn_files = [
        os.path.normpath(path_name)
        for path_name in raw_audio_files
        if _is_shn_audio_file(path_name) and not _is_sample_audio_file(path_name)
    ]
    if not shn_files:
        group["music_files"] = sorted(list(raw_audio_files or []), key=_audio_track_order)
        return stats

    stats["groups"] = 1
    folder = _folder_label(group)
    context_note = compact_ws(str(context or ""))
    context_suffix = f" | {context_note}" if context_note else ""
    _emit(emit, f"INFO: {folder} | SHN files detected: {len(shn_files)}; convert shn=yes | tagging=no{context_suffix}")

    replacements: Dict[str, str] = {}
    for shn_path in sorted(shn_files, key=_audio_track_order):
        try:
            replacements[os.path.normcase(os.path.normpath(shn_path))] = convert_shn_to_flac(shn_path, emit=emit)
            stats["converted"] += 1
        except Exception as exc:
            stats["errors"] += 1
            _emit(emit, _format_tag_file_error_line(shn_path, f"SHN conversion failed: {exc}"))

    updated_files: List[str] = []
    seen = set()
    for path_name in sorted(list(raw_audio_files or []), key=_audio_track_order):
        key = os.path.normcase(os.path.normpath(path_name))
        replacement = replacements.get(key, os.path.normpath(path_name))
        replacement_key = os.path.normcase(os.path.normpath(replacement))
        if replacement_key in seen:
            continue
        seen.add(replacement_key)
        updated_files.append(os.path.normpath(replacement))
    group["music_files"] = sorted(updated_files, key=_audio_track_order)
    return stats


def _problem(folder: str, reason: str, emit: Optional[Callable[[str], None]], code: str = "") -> None:
    reason_code = compact_ws(str(code or _skip_reason_code(reason))).upper().replace(" ", "_")
    if not reason_code.startswith("SKIP"):
        reason_code = "SKIP_" + reason_code
    _emit(emit, f"{reason_code}: {folder} | {reason}")


def _title_tag_fallback_tracks(
    audio_files: Sequence[str],
    folder: str,
    reason: str,
    emit: Optional[Callable[[str], None]] = None,
    require_any_usable: bool = False,
) -> Tuple[List[Dict[str, object]], str, Optional[str]]:
    if not audio_files:
        return [], "", f"{reason}; no audio files found for title-tag fallback"
    fallback_tracks, invalid_count = tracks_from_audio_title_tags(audio_files)
    if require_any_usable and invalid_count >= len(fallback_tracks):
        return [], "", f"{reason}; no usable existing audio title tags found"
    _warning_line(folder, f"{reason}; using existing audio title tags as last-resort track titles", emit, code="WARN_TITLE_FALLBACK")
    if invalid_count:
        _warning_line(folder, f"{invalid_count} audio title tag(s) were empty, generic, or unusable; writing Unknown for those title(s)", emit, code="WARN_TITLE_PARTIAL")
    return fallback_tracks, "title-tags", None


def _debug_unknown_title_copy_enabled(config: Config) -> bool:
    return bool(getattr(config, "debug", False) and getattr(config, "TLOHome", ""))


def _debug_safe_filename(name: str) -> str:
    base = os.path.basename(str(name or "")).strip() or "unknown-setlist"
    base = re.sub(r'[\\/:*?"<>|]+', "_", base)
    base = compact_ws(base).replace(" ", "_") or "unknown-setlist"
    stem, _ext = os.path.splitext(base)
    return (stem or "unknown-setlist") + ".txt"


def _unique_debug_output_path(debug_dir: str, source_name: str) -> str:
    safe_name = _debug_safe_filename(source_name)
    stem, ext = os.path.splitext(safe_name)
    candidate = os.path.join(debug_dir, safe_name)
    idx = 1
    while os.path.exists(candidate):
        idx += 1
        candidate = os.path.join(debug_dir, f"{stem}(debug{idx}){ext or '.txt'}")
    return candidate


def _record_to_postprocess_dict(record) -> Dict[str, str]:
    keys = (
        "show_name", "artist", "date", "event", "venue", "album_name", "location",
        "parentheticals", "main_dir_path", "setlist_file",
    )
    return {key: str(getattr(record, key, "") or "") for key in keys}


def _inventory_setlist_debug_filename(group: dict, record) -> str:
    try:
        base = _setlist_base_from_record(_record_to_postprocess_dict(record), fallback="Show")
        return _candidate_setlist_name(base or "Show")
    except Exception:
        show_name = compact_ws(str(getattr(record, "show_name", "") or ""))
        if show_name:
            safe = re.sub(r'[^A-Za-z0-9()&-]+', '', standard_ascii_text(show_name)) or "Show"
        else:
            safe = os.path.basename(os.path.normpath(str(group.get("main_dir_path", "") or ""))) or "Show"
            safe = _debug_safe_filename(safe).rsplit(".", 1)[0]
        return (safe or "Show") + ".txt"


def _fallback_meta_log_entry(record) -> str:
    lines = [
        f"SHOW_NAME: {compact_ws(getattr(record, 'show_name', ''))}",
        f"SHOW_IN_CONFLICT: {'yes' if getattr(record, 'show_in_conflict', False) else 'no'}",
        f"MAIN_DIR_PATH: {getattr(record, 'main_dir_path', '')}",
        f"GROUP_NUMBER: {getattr(record, 'group_number', '')}",
        f"MAIN_DIR_NAME: {getattr(record, 'main_dir_name', '')}",
        f"SETLIST_FILE: {getattr(record, 'setlist_file', '')}",
        f"MUSIC_FILE_COUNT: {getattr(record, 'music_file_count', '')}",
        f"VOLUME_LABEL: {getattr(record, 'volume_label', '')}",
        f"ARTIST: {getattr(record, 'artist', '')}",
        f"DATE: {getattr(record, 'date', '')}",
        f"VENUE: {getattr(record, 'venue', '')}",
        f"LOCATION: {getattr(record, 'location', '')}",
        f"CITY: {getattr(record, 'city', '')}",
        f"REGION: {getattr(record, 'region', '')}",
        f"COUNTRY: {getattr(record, 'country', '')}",
        f"QUALIFIER: {getattr(record, 'qualifier', '')}",
        f"PARENTHETICALS: {getattr(record, 'parentheticals', '')}",
        f"ALBUM_NAME: {getattr(record, 'album_name', '')}",
        f"EVENT: {getattr(record, 'event', '')}",
        f"DESCRIPTOR: {getattr(record, 'descriptor', '')}",
        f"DESCRIPTOR_SOURCE: {getattr(record, 'descriptor_source', '')}",
        f"IS_24_BIT: {'yes' if getattr(record, 'is_24_bit', False) else 'no'}",
        "END_SHOW_METADATA",
    ]
    return "\n".join(lines) + "\n"


def _debug_music_file_lines(group: dict, audio_files: Sequence[str] = ()) -> List[str]:
    music_file_lines = [str(path) for path in audio_files if str(path or "").strip()]
    if not music_file_lines:
        music_file_lines = [str(path) for path in group.get("music_files", []) or [] if str(path or "").strip()]
    if not music_file_lines:
        music_file_lines = ["(no music filenames available)"]
    return music_file_lines


def _is_unknown_title_debug_track(track: Dict[str, object], track_source: str = "") -> bool:
    """Return True when an Unknown title represents a TLO fallback/failure.

    A literal setlist title such as "unknown" or "(unknown title)" is still a
    title supplied by the setlist and should not create an Unknown-title debug
    failure.  Debug Unknown-title diagnostics are intended for generated
    Unknown values, especially unusable existing audio title tags.
    """
    title = str((track or {}).get("title") or "").strip().casefold()
    if title != "unknown":
        return False
    if bool((track or {}).get("title_unknown_fallback")):
        return True
    return str(track_source or "").strip().casefold() not in {"setlist", "comma-items", "comma-lines", "etreedb", "setlist.fm"}


def _write_tag_debug_setlist_copy(
    config: Config,
    group: dict,
    record,
    reason: str,
    tracks: Sequence[Dict[str, object]] = (),
    track_source: str = "",
    audio_files: Sequence[str] = (),
    meta_log_entry: str = "",
    emit: Optional[Callable[[str], None]] = None,
    force: bool = False,
) -> None:
    if not _debug_unknown_title_copy_enabled(config):
        return
    if group.get("_tag_debug_setlist_copy_written") and not force:
        return

    setlist_file = str(group.get("setlist_file", "") or getattr(record, "setlist_file", "") or "")
    unknown_numbers = [
        str(track.get("normalized_number", ""))
        for track in tracks
        if _is_unknown_title_debug_track(track, track_source)
    ]

    try:
        debug_dir = os.path.join(str(getattr(config, "TLOHome", "")), "debug")
        os.makedirs(debug_dir, exist_ok=True)
        meta_entry = str(meta_log_entry or "").strip("\r\n")
        if not meta_entry:
            meta_entry = _fallback_meta_log_entry(record).strip("\r\n")
        music_file_lines = _debug_music_file_lines(group, audio_files)

        readable_setlist = bool(setlist_file and os.path.isfile(setlist_file))
        if readable_setlist:
            original_text = _read_text(setlist_file)
        else:
            original_text = "(no readable selected setlist file)\n"
        source_name = _inventory_setlist_debug_filename(group, record)

        debug_lines = [
            meta_entry,
            "----- TAG DEBUG -----",
            "DEBUG_REASON: " + compact_ws(reason or "tagging diagnostic"),
            "DEBUG_UNKNOWN_TITLE_TRACKS: " + (", ".join(unknown_numbers) if unknown_numbers else "(none)"),
            "DEBUG_TRACK_TITLE_SOURCE: " + str(track_source or ""),
            "DEBUG_ORIGINAL_SETLIST_FILE: " + (setlist_file or "(none)"),
            "----- MUSIC FILES -----",
            "\n".join(music_file_lines),
            "----- ORIGINAL SETLIST FILE -----",
            original_text,
        ]
        output_path = _unique_debug_output_path(debug_dir, source_name)
        with open(output_path, "w", encoding="utf-8", newline="") as outfile:
            outfile.write("\n".join(debug_lines))
        group["_tag_debug_setlist_copy_written"] = True
        _emit(emit, f"DEBUG: {_folder_label(group)} | wrote tag debug setlist copy: {output_path}")
    except Exception as exc:
        _emit(emit, f"WARN: {_folder_label(group)} | could not write tag debug setlist copy: {exc}")



def _renormalize_track_rows(rows: Sequence[Dict[str, object]]) -> List[Dict[str, object]]:
    normalized: List[Dict[str, object]] = []
    for idx, row in enumerate(rows, start=1):
        copy = dict(row)
        copy["normalized_number"] = idx
        normalized.append(copy)
    return normalized


def _coerce_tracks_to_expected_count(
    tracks: Sequence[Dict[str, object]],
    expected_count: int,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    """Return an exact-count numbered run when headers/tails were misparsed.

    Some info files contain date/event headers like ``20 April 1974`` before a
    proper 01..NN setlist, or checksum/analysis tables after it.  If a clean
    contiguous run matching the audio-file count is present, prefer that run
    over falling through to title tags.
    """
    rows = list(tracks or [])
    expected = int(expected_count or 0)
    if expected <= 0 or len(rows) == expected:
        return rows

    for start_idx, row in enumerate(rows):
        try:
            first_num = int(row.get("original_number", -9999))
        except Exception:
            continue
        if first_num not in (0, 1):
            continue
        candidate = rows[start_idx:start_idx + expected]
        if len(candidate) != expected:
            continue
        try:
            nums = [int(item.get("original_number", -9999)) for item in candidate]
        except Exception:
            continue
        if nums == list(range(first_num, first_num + expected)):
            if start_idx or len(rows) > expected:
                _emit(emit, f"INFO: {folder} | selected {expected} contiguous setlist track row(s) from {len(rows)} parseable row(s); ignored likely header/footer rows")
            return _renormalize_track_rows(candidate)

    # Handle multi-disc lists with track numbers reset to 1.  Trust this only
    # when the combined rows with plausible resets exactly match the audio count.
    selected: List[Dict[str, object]] = []
    last = None
    started = False
    for row in rows:
        try:
            num = int(row.get("original_number", -9999))
        except Exception:
            continue
        if not started:
            if num not in (0, 1):
                continue
            started = True
            selected = [row]
            last = num
            continue
        if num == (last or 0) + 1 or num in (0, 1):
            selected.append(row)
            last = num
            if len(selected) == expected:
                _emit(emit, f"INFO: {folder} | selected {expected} reset-aware setlist track row(s) from {len(rows)} parseable row(s); ignored likely header/footer rows")
                return _renormalize_track_rows(selected)
        else:
            if num in (0, 1):
                selected = [row]
                last = num
            else:
                selected = []
                last = None
                started = False
    return rows



def _fill_missing_numbered_track_rows_from_filenames(
    tracks: Sequence[Dict[str, object]],
    audio_files: Sequence[str],
    expected_count: int,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    """Fill small numbered-track gaps using the matching audio filename title.

    This is for otherwise clear numbered setlists with one or a few damaged rows,
    such as a typo in the track number.  It is more useful than writing Unknown
    when the corresponding audio filename contains a real song title.
    """
    rows = list(tracks or [])
    expected = int(expected_count or 0)
    if expected <= 0 or len(rows) == expected or not rows:
        return rows
    by_num: Dict[int, Dict[str, object]] = {}
    for row in rows:
        try:
            num = int(row.get("original_number", -1))
        except Exception:
            return rows
        if num < 1 or num > expected or num in by_num:
            return rows
        by_num[num] = row
    if not by_num or max(by_num) != expected:
        return rows
    missing = [num for num in range(1, expected + 1) if num not in by_num]
    if not missing or len(missing) > max(3, expected // 5):
        return rows
    filename_tracks = tracks_from_audio_filenames(audio_files)
    if len(filename_tracks) != expected:
        return rows
    filled: List[Dict[str, object]] = []
    used_filename_titles: List[int] = []
    for idx in range(1, expected + 1):
        if idx in by_num:
            copy = dict(by_num[idx])
        else:
            candidate = dict(filename_tracks[idx - 1])
            title = compact_ws(str(candidate.get("title", "")))
            if _is_generic_filename_title(title):
                return rows
            copy = {
                "original_number": idx,
                "title": title,
                "source_line": os.path.basename(str(candidate.get("source_line", ""))) or f"audio filename track {idx}",
                "source": "setlist+filename-gap",
            }
            used_filename_titles.append(idx)
        copy["normalized_number"] = idx
        filled.append(copy)
    if used_filename_titles:
        _emit(emit, f"WARN: {folder} | filled missing setlist track title(s) {', '.join(str(n) for n in used_filename_titles)} from audio filename(s)")
    return filled

def _fill_missing_numbered_track_rows(
    tracks: Sequence[Dict[str, object]],
    expected_count: int,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    rows = list(tracks or [])
    expected = int(expected_count or 0)
    if expected <= 0 or len(rows) == expected or not rows:
        return rows
    by_num: Dict[int, Dict[str, object]] = {}
    for row in rows:
        try:
            num = int(row.get("original_number", -1))
        except Exception:
            return rows
        if num < 1 or num > expected or num in by_num:
            return rows
        by_num[num] = row
    if not by_num or max(by_num) != expected:
        return rows
    missing = [num for num in range(1, expected + 1) if num not in by_num]
    if not missing:
        return rows
    # Fill small gaps in otherwise clear 1..N lists.  Do not synthesize a large
    # portion of the titles from blanks.
    if len(missing) > max(3, expected // 5):
        return rows
    filled: List[Dict[str, object]] = []
    for idx in range(1, expected + 1):
        if idx in by_num:
            copy = dict(by_num[idx])
        else:
            copy = {
                "original_number": idx,
                "title": "Unknown",
                "source_line": f"missing track {idx}",
                "title_unknown_fallback": True,
            }
        copy["normalized_number"] = idx
        filled.append(copy)
    _emit(emit, f"WARN: {folder} | setlist skipped track number(s) {', '.join(str(n) for n in missing)}; filled missing title(s) as Unknown")
    return filled


def _filename_tracks_have_usable_titles(tracks: Sequence[Dict[str, object]], require_all: bool = True) -> bool:
    rows = list(tracks or [])
    if not rows:
        return False
    usable = [str(row.get("title", "")).strip().casefold() != "unknown" for row in rows]
    if require_all:
        return all(usable)
    return any(usable)


def _has_strong_numbered_track_run(tracks: Sequence[Dict[str, object]]) -> bool:
    rows = list(tracks or [])
    if len(rows) < 3:
        return False
    try:
        nums = [int(row.get("original_number", -9999)) for row in rows]
    except Exception:
        return False
    if not nums or not _numbered_track_start_allowed(nums[0]):
        return False
    consecutive_pairs = 0
    for prev, cur in zip(nums, nums[1:]):
        if cur == prev + 1 or _is_next_disc_or_set_prefixed_start(prev, cur):
            consecutive_pairs += 1
    return consecutive_pairs >= max(2, len(nums) - 2)


def _has_convincing_numbered_setlist_evidence(setlist_file: str) -> bool:
    """Return True when local text contains a clear numbered song sequence.

    This is a safety gate for unnumbered fallbacks.  Even if the primary
    numbered parser rejects a damaged/incomplete list, three consecutive
    numbered song rows are strong evidence that later short prose should not be
    scavenged merely because its line count happens to equal the audio count.
    """
    if not setlist_file or not os.path.isfile(setlist_file):
        return False
    text = _read_text(setlist_file)
    lines = [str(raw or "").strip() for raw in text.splitlines()]
    run: List[int] = []
    seen_track_section = False
    for idx, line in enumerate(lines):
        if not line:
            continue
        if TRACK_SECTION_RE.match(line) or _is_disc_or_set_heading(line) or SHOW_SECTION_RE.match(line):
            seen_track_section = True
            run = []
            continue
        if TRACK_LIST_TERMINATOR_RE.match(line) and seen_track_section:
            break
        bare = _parse_bare_track_number_line(line)
        parsed = _parse_track_line(line)
        if bare is not None and parsed is None and _leading_bare_track_is_confirmed(lines, idx, bare):
            number = bare
        elif parsed is not None:
            number = int(parsed[0])
        else:
            # Metadata/prose may appear before or after a list.  Once a run has
            # two rows, unrelated prose ends that candidate rather than joining
            # later numbers across arbitrary sections.
            if len(run) >= 2:
                run = []
            continue
        if not run:
            run = [number]
        elif number == _next_expected_track_number(run[-1]) or _is_next_disc_or_set_prefixed_start(run[-1], number):
            run.append(number)
        elif _numbered_track_start_allowed(number):
            run = [number]
        else:
            run = [number]
        if len(run) >= 3:
            return True
    return False


def _exact_count_unnumbered_candidates(
    setlist_file: str,
    expected_count: int,
) -> List[Tuple[List[Dict[str, object]], str]]:
    """Return exact-count local unnumbered candidates without numbered gating.

    Build 411 compares these candidates with a numbered parse *before* a short
    numbered run can be padded with Unknown rows.  This is intentionally a
    candidate collector only; choosing a winner is handled separately.
    """
    expected = int(expected_count or 0)
    if expected <= 0:
        return []
    candidates: List[Tuple[List[Dict[str, object]], str]] = []
    seen: set = set()

    def add(rows: Sequence[Dict[str, object]], source: str) -> None:
        items = list(rows or [])
        if len(items) != expected:
            return
        key = tuple(_normalize_title_for_confirmation(str(row.get("title", ""))) for row in items)
        if not key or key in seen:
            return
        seen.add(key)
        candidates.append((items, source))

    explicit = _explicit_unnumbered_track_section_candidate(setlist_file)
    add(explicit, "explicit-unnumbered-section")
    rows, source = parse_unnumbered_section_tracks(setlist_file, expected)
    add(rows, source)
    rows, source = parse_unstructured_unnumbered_tracks(setlist_file, expected)
    add(rows, source)
    rows, source = parse_unnumbered_comma_tracks(setlist_file, expected)
    add(rows, source)
    return candidates


def _candidate_title_reinforcement(
    tracks: Sequence[Dict[str, object]],
    audio_files: Sequence[str],
) -> Tuple[int, int, List[int]]:
    """Return positive filename/tag corroboration for a candidate list.

    A non-match is deliberately neutral.  Only a positive match contributes to
    the score, as requested for Build 411.  A candidate title can be reinforced
    when its normalized text appears in the corresponding filename, when the
    filename parser extracts the same title, or when the existing audio TITLE
    tag matches it.
    """
    rows = list(tracks or [])
    files = sorted([path for path in audio_files if _is_audio_file(path)], key=_audio_track_order)
    if not rows or len(rows) != len(files):
        return 0, 0, []
    filename_hits = 0
    tag_hits = 0
    hit_positions: List[int] = []
    for idx, (row, audio_path) in enumerate(zip(rows, files), start=1):
        candidate = _normalize_title_for_confirmation(str(row.get("title", "")))
        if not candidate or candidate in {"unknown", "untitled", "no title"}:
            continue
        row_hit = False

        filename_title = track_title_from_audio_filename(audio_path)
        parsed_filename = _normalize_title_for_confirmation(filename_title)
        filename_stem = _normalize_title_for_confirmation(_filename_stem_for_track_title(audio_path))
        if (
            parsed_filename
            and parsed_filename not in {"unknown", "untitled", "no title"}
            and parsed_filename == candidate
        ) or (candidate and filename_stem and candidate in filename_stem):
            filename_hits += 1
            row_hit = True

        raw_tag = read_existing_audio_title_tag(audio_path)
        tag_title, tag_usable = _usable_title_from_audio_title_tag(raw_tag)
        normalized_tag = _normalize_title_for_confirmation(tag_title)
        if tag_usable and normalized_tag == candidate:
            tag_hits += 1
            row_hit = True

        if row_hit:
            hit_positions.append(idx)
    return filename_hits, tag_hits, hit_positions


def _short_numbered_candidate_is_embedded_notes(
    setlist_file: str,
    tracks: Sequence[Dict[str, object]],
) -> bool:
    """Return True for a short numbered run embedded in prose/collector notes.

    This structural signal is independent of filename/tag corroboration.  It is
    used only when an exact-count unnumbered candidate also exists, preventing a
    three-item collector checklist such as ``1) Boost the volume`` from beating
    a real song block merely because both happen to contain three rows.
    """
    rows = list(tracks or [])
    if not setlist_file or not os.path.isfile(setlist_file) or not (2 <= len(rows) <= 5):
        return False
    try:
        lines = [str(raw or "").strip() for raw in _read_text(setlist_file).splitlines()]
    except Exception:
        return False
    source_lines = [compact_ws(str(row.get("source_line", ""))) for row in rows]
    if not all(source_lines):
        return False

    start = -1
    for idx in range(0, max(0, len(lines) - len(source_lines) + 1)):
        if [compact_ws(line) for line in lines[idx:idx + len(source_lines)]] == source_lines:
            start = idx
            break
    if start < 0:
        return False
    end = start + len(source_lines) - 1

    def nearest_nonblank(index: int, step: int) -> str:
        while 0 <= index < len(lines):
            value = compact_ws(lines[index])
            if value:
                return value
            index += step
        return ""

    before = nearest_nonblank(start - 1, -1)
    after = nearest_nonblank(end + 1, 1)
    before_words = len(before.split())
    after_words = len(after.split())
    prose_before = bool(before and (len(before) >= 90 or before_words >= 12 or (before.endswith(":") and before_words >= 6)))
    prose_after = bool(after and (len(after) >= 90 or after_words >= 12))
    explicit_track_context = bool(before and (TRACK_SECTION_RE.match(before) or _is_disc_or_set_heading(before)))
    return (prose_before or prose_after) and not explicit_track_context


def _choose_between_exact_local_candidates(
    numbered_tracks: Sequence[Dict[str, object]],
    unnumbered_candidates: Sequence[Tuple[List[Dict[str, object]], str]],
    audio_files: Sequence[str],
    setlist_file: str,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> Optional[Tuple[List[Dict[str, object]], str]]:
    """Choose between exact-count numbered and unnumbered local lists.

    Positive filename/title-tag matches can reinforce either candidate but
    absent matches never subtract confidence.  Ties retain numbered precedence
    unless the short numbered run is structurally embedded in prose/notes.
    """
    numbered = list(numbered_tracks or [])
    candidates = list(unnumbered_candidates or [])
    expected = len(audio_files)
    if not candidates:
        return None

    # Pick the strongest unnumbered candidate by positive corroboration; source
    # order is a deterministic tie-break only, not a negative score.
    ranked_unnumbered = []
    for ordinal, (rows, source) in enumerate(candidates):
        f_hits, t_hits, positions = _candidate_title_reinforcement(rows, audio_files)
        ranked_unnumbered.append((f_hits + t_hits, f_hits, t_hits, -ordinal, rows, source, positions))
    ranked_unnumbered.sort(key=lambda item: item[:4], reverse=True)
    u_total, u_file, u_tag, _neg_ord, u_rows, u_source, u_positions = ranked_unnumbered[0]

    if len(numbered) != expected:
        _emit(
            emit,
            f"INFO: {folder} | exact-count unnumbered setlist candidate has {expected} title(s) while numbered candidate has {len(numbered)}; using exact-count list",
        )
        if u_total:
            _emit(emit, f"INFO: {folder} | unnumbered candidate additionally reinforced by filename/title-tag matches at track(s) {', '.join(str(n) for n in u_positions)}")
        return u_rows, u_source

    n_file, n_tag, n_positions = _candidate_title_reinforcement(numbered, audio_files)
    n_total = n_file + n_tag
    if u_total > n_total:
        _emit(
            emit,
            f"INFO: {folder} | exact-count unnumbered candidate selected over numbered candidate by positive filename/title-tag reinforcement ({u_total} vs {n_total})",
        )
        return u_rows, u_source
    if n_total > u_total:
        _emit(
            emit,
            f"INFO: {folder} | exact-count numbered candidate retained by positive filename/title-tag reinforcement ({n_total} vs {u_total})",
        )
        return numbered, "setlist"

    if _short_numbered_candidate_is_embedded_notes(setlist_file, numbered):
        _emit(
            emit,
            f"INFO: {folder} | equally sized short numbered candidate is embedded in prose/notes; using exact-count unnumbered song block",
        )
        return u_rows, u_source

    # No corroboration is not negative evidence.  Preserve the normal numbered
    # precedence when structural evidence does not distinguish the candidates.
    return numbered, "setlist"


def _local_setlist_fallback_tracks(
    setlist_file: str,
    expected_count: int,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> Tuple[List[Dict[str, object]], str]:
    """Try local non-numbered setlist formats after numbered parsing fails.

    These fallbacks are count-gated and are also useful when a stray numbered
    venue/header line caused the primary parser to produce the wrong count.
    They are not allowed to scavenge prose when the file already contains a
    convincing consecutive numbered-song sequence *unless* Build 411's
    candidate comparison has already identified an exact-count alternative.
    """
    if _has_convincing_numbered_setlist_evidence(setlist_file):
        _emit(emit, f"INFO: {folder} | numbered song-sequence evidence found; not using unnumbered prose fallback")
        return [], ""
    candidates = _exact_count_unnumbered_candidates(setlist_file, expected_count)
    if not candidates:
        return [], ""
    tracks, source = candidates[0]
    if source == "unnumbered-sections":
        _emit(emit, f"INFO: {folder} | using unnumbered CD/Set section lines as track titles")
    elif source in {"unnumbered-lines", "unnumbered-line-blocks", "explicit-unnumbered-section"}:
        _emit(emit, f"INFO: {folder} | using unnumbered one-title-per-line block as track titles")
    elif source == "comma-items":
        _emit(emit, f"INFO: {folder} | using comma-separated items as track titles")
    else:
        _emit(emit, f"INFO: {folder} | using comma-separated lines as track titles")
    return tracks, source


def _best_local_setlist_candidate_by_position(setlist_file: str) -> List[Dict[str, object]]:
    """Return the longest local title candidate for filling sparse unknowns.

    This does not choose the source for tagging by itself.  It is only used to
    fill a small number of unknown title-tag fallbacks when local evidence has a
    title at the same position.
    """
    candidates: List[List[Dict[str, object]]] = []
    numbered = parse_setlist_tracks(setlist_file)
    if numbered:
        candidates.append(numbered)
    try:
        text = _read_text(setlist_file) if setlist_file and os.path.isfile(setlist_file) else ""
    except Exception:
        text = ""
    if text and not setlist_text_requests_generated_from_music_files(text):
        # Include comma items even when their total is not an exact count.
        flat: List[Dict[str, object]] = []
        for raw_line in text.splitlines():
            items = _split_comma_track_items(str(raw_line or ""))
            for title in items:
                flat.append({
                    "original_number": len(flat) + 1,
                    "normalized_number": len(flat) + 1,
                    "title": title,
                    "source_line": raw_line,
                    "source": "comma-items",
                })
        if flat:
            candidates.append(flat)
    if not candidates:
        return []
    candidates.sort(key=lambda rows: len(rows), reverse=True)
    return candidates[0]


def _fill_unknown_title_tracks_from_position_candidate(
    tracks: Sequence[Dict[str, object]],
    candidate_tracks: Sequence[Dict[str, object]],
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    rows = [dict(row) for row in (tracks or [])]
    candidates = list(candidate_tracks or [])
    if not rows or not candidates or len(candidates) < len(rows):
        return rows
    filled: List[int] = []
    for idx, row in enumerate(rows):
        title = compact_ws(str(row.get("title", "")))
        if title and title.casefold() not in {"unknown", "untitled", "no title"}:
            continue
        if idx >= len(candidates):
            continue
        replacement = compact_ws(str(candidates[idx].get("title", "")))
        if not replacement or replacement.casefold() in {"unknown", "untitled", "no title", "?", "??"}:
            continue
        row["title"] = replacement
        row["source_line"] = candidates[idx].get("source_line", replacement)
        row["source"] = "title-tags+setlist-fill"
        filled.append(idx + 1)
    if filled:
        _emit(emit, f"WARN: {folder} | filled unknown title-tag track(s) {', '.join(str(n) for n in filled)} from local setlist position(s)")
    return rows


def _trim_probable_trailing_nontracks(
    tracks: Sequence[Dict[str, object]],
    expected_count: int,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    """Trim obvious prose accidentally parsed after a complete track list.

    A real missing-file mismatch such as setlist tracks 1-13 vs 12 audio files
    should still fall through to the last-resort title-tag path.  This only
    fixes cases where the first N tracks are a complete contiguous list matching
    the audio-file count and later prose is misread as a much larger track
    number, such as ``40 years...`` in collector notes.
    """
    expected = int(expected_count or 0)
    track_rows = list(tracks or [])
    if expected <= 0 or len(track_rows) <= expected:
        return track_rows
    head = track_rows[:expected]
    tail = track_rows[expected:]
    try:
        numbers = [int(row.get("original_number", -9999)) for row in head]
        tail_numbers = [int(row.get("original_number", -9999)) for row in tail]
    except Exception:
        return track_rows
    if not numbers or numbers[0] not in (0, 1):
        return track_rows
    if numbers != list(range(numbers[0], numbers[0] + expected)):
        return track_rows
    next_real = numbers[-1] + 1
    if any(num <= next_real + 3 for num in tail_numbers):
        return track_rows
    _emit(
        emit,
        f"WARN: {folder} | setlist contained {len(track_rows)} parseable track-like line(s) "
        f"for {expected} audio file(s); ignored {len(tail)} probable non-track note/prose line(s) after the complete track list",
    )
    trimmed: List[Dict[str, object]] = []
    for idx, row in enumerate(head, start=1):
        copy = dict(row)
        copy["normalized_number"] = idx
        trimmed.append(copy)
    return trimmed


def _looks_like_short_consecutive_numbered_run(tracks: Sequence[Dict[str, object]]) -> bool:
    rows = list(tracks or [])
    if len(rows) < 2:
        return False
    try:
        nums = [int(row.get("original_number", -9999)) for row in rows]
    except Exception:
        return False
    if not nums or not _numbered_track_start_allowed(nums[0]):
        return False
    return all(cur == prev + 1 or _is_next_disc_or_set_prefixed_start(prev, cur) for prev, cur in zip(nums, nums[1:]))


def _strong_numbered_partial_tracks_to_expected_count(
    tracks: Sequence[Dict[str, object]],
    expected_count: int,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    """Pad a strong but short local numbered setlist with Unknown rows.

    Some folders have more audio files than listed songs because the audio adds
    intro, crowd, tuning, or banter tracks.  When the local setlist is already a
    strong numbered run, preserve the known titles instead of discarding them and
    mark only the unlisted tail tracks as Unknown.  Do not truncate long setlists
    here; a long setlist may indicate an unsafe offset or extra listed encore.
    """
    expected = int(expected_count or 0)
    rows = [dict(row) for row in (tracks or [])]
    if expected <= 0 or not rows or len(rows) >= expected:
        return rows
    if not (_has_strong_numbered_track_run(rows) or _looks_like_short_consecutive_numbered_run(rows)):
        return rows
    padded = _renormalize_track_rows(rows)
    for idx in range(len(padded) + 1, expected + 1):
        padded.append({
            "original_number": idx,
            "normalized_number": idx,
            "title": "Unknown",
            "source_line": "(no local setlist title for this audio file)",
            "source": "setlist-partial",
            "title_unknown_fallback": True,
        })
    _emit(
        emit,
        f"WARN: {folder} | found a strong numbered setlist run with {len(rows)} title row(s) "
        f"for {expected} audio file(s); using listed titles and marking {expected - len(rows)} unmatched audio file(s) Unknown",
    )
    return padded


def _exact_count_bare_number_track_candidate(
    setlist_file: str, expected_count: int
) -> List[Dict[str, object]]:
    """Return Unknown-title rows for one exact-count bare-number block.

    Bare numeric lines are track positions, never song names.  Promote them
    only when there is exactly one contiguous consecutive block beginning at
    0/1 whose length exactly matches the audio-file count.  Count mismatches or
    multiple competing blocks remain neutral and produce no candidate.
    """
    expected = int(expected_count or 0)
    if expected <= 0 or not setlist_file or not os.path.isfile(setlist_file):
        return []
    lines = _read_text(setlist_file).splitlines()
    blocks: List[List[Tuple[int, str]]] = []
    current: List[Tuple[int, str]] = []

    def finish() -> None:
        nonlocal current
        if current:
            blocks.append(current)
            current = []

    for raw_line in lines:
        stripped = str(raw_line or "").strip()
        number = _parse_bare_track_number_line(stripped) if stripped else None
        if number is None:
            finish()
            continue
        if not current:
            if _numbered_track_start_allowed(number):
                current = [(number, stripped)]
            continue
        expected_next = _next_expected_track_number(current[-1][0])
        if number == expected_next:
            current.append((number, stripped))
        else:
            finish()
            if _numbered_track_start_allowed(number):
                current = [(number, stripped)]
    finish()

    matches = [block for block in blocks if len(block) == expected]
    if len(matches) != 1:
        return []
    rows: List[Dict[str, object]] = []
    for idx, (number, source_line) in enumerate(matches[0], start=1):
        rows.append({
            "original_number": number,
            "normalized_number": idx,
            "title": "Unknown",
            "source_line": source_line,
            "source": "bare-number-positions",
            "title_unknown_fallback": True,
        })
    return rows




def _track_candidate_source_family(source: str) -> str:
    value = str(source or "").casefold()
    if value == "etreedb":
        return "etreedb"
    if value == "setlist.fm":
        return "setlist.fm"
    return "local"


def _track_candidate_key(tracks: Sequence[Dict[str, object]]) -> Tuple[str, ...]:
    return tuple(_normalize_title_for_confirmation(str(row.get("title", ""))) for row in (tracks or []))


def _title_similarity(left: str, right: str) -> float:
    a = _normalize_title_for_confirmation(left)
    b = _normalize_title_for_confirmation(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) >= 5 and len(b) >= 5 and (a in b or b in a):
        return 0.92
    return difflib.SequenceMatcher(None, a, b).ratio()


def _candidate_sequence_similarity(left: Sequence[Dict[str, object]], right: Sequence[Dict[str, object]]) -> float:
    a = list(_track_candidate_key(left))
    b = list(_track_candidate_key(right))
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _audio_evidence_titles(audio_files: Sequence[str]) -> List[List[str]]:
    evidence: List[List[str]] = []
    for audio_path in sorted([path for path in audio_files if _is_audio_file(path)], key=_audio_track_order):
        values: List[str] = []
        filename_title = track_title_from_audio_filename(audio_path)
        if not _is_generic_audio_title_tag(filename_title):
            values.append(filename_title)
        raw_tag = read_existing_audio_title_tag(audio_path)
        tag_title, usable = _usable_title_from_audio_title_tag(raw_tag)
        if usable and tag_title and all(_normalize_title_for_confirmation(tag_title) != _normalize_title_for_confirmation(item) for item in values):
            values.append(tag_title)
        evidence.append(values)
    return evidence


def _candidate_audio_alignment(
    tracks: Sequence[Dict[str, object]],
    audio_files: Sequence[str],
) -> Tuple[List[Optional[Dict[str, object]]], int, float, int]:
    """Align candidate songs to audio positions using filename/TITLE evidence.

    Returns ``(mapping, corroborated_positions, evidence_coverage, gap_count)``.
    ``mapping`` has one item per audio file; ``None`` means the recording has an
    audio-only position such as Intro/Tuning/Crowd that is absent from the
    candidate setlist. Candidate-only rows are dropped by the alignment.
    """
    rows = list(tracks or [])
    evidence = _audio_evidence_titles(audio_files)
    n, m = len(evidence), len(rows)
    if n <= 0:
        return [], 0, 0.0, 0

    # Dynamic-programming alignment. Matching evidence earns positive weight;
    # neutral positions do not force a mismatch. Gaps are inexpensive enough to
    # permit Intro/Tuning/Encore skew, but not so cheap that arbitrary shifting
    # beats a well-correlated positional mapping.
    neg = -10**9
    dp = [[neg] * (m + 1) for _ in range(n + 1)]
    back: List[List[Optional[Tuple[int, int, str]]]] = [[None] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0
    for i in range(1, n + 1):
        dp[i][0] = dp[i - 1][0] - 1.35
        back[i][0] = (i - 1, 0, "audio-gap")
    for j in range(1, m + 1):
        dp[0][j] = dp[0][j - 1] - 1.35
        back[0][j] = (0, j - 1, "candidate-gap")

    for i in range(1, n + 1):
        for j in range(1, m + 1):
            title = str(rows[j - 1].get("title", ""))
            sims = [_title_similarity(value, title) for value in evidence[i - 1]]
            best_sim = max(sims) if sims else 0.0
            if sims:
                match_delta = (best_sim * 5.0) - (1.15 if best_sim < 0.50 else 0.0)
            else:
                match_delta = 0.15
            options = [
                (dp[i - 1][j - 1] + match_delta, i - 1, j - 1, "match"),
                (dp[i - 1][j] - 1.35, i - 1, j, "audio-gap"),
                (dp[i][j - 1] - 1.35, i, j - 1, "candidate-gap"),
            ]
            score, pi, pj, op = max(options, key=lambda item: item[0])
            dp[i][j] = score
            back[i][j] = (pi, pj, op)

    mapping: List[Optional[Dict[str, object]]] = [None] * n
    corroborated = 0
    gaps = 0
    i, j = n, m
    while i or j:
        step = back[i][j]
        if step is None:
            break
        pi, pj, op = step
        if op == "match":
            row = rows[j - 1]
            mapping[i - 1] = row
            if evidence[i - 1]:
                sim = max(_title_similarity(value, str(row.get("title", ""))) for value in evidence[i - 1])
                if sim >= 0.72:
                    corroborated += 1
        else:
            gaps += 1
        i, j = pi, pj

    evidence_positions = sum(1 for values in evidence if values)
    coverage = (corroborated / evidence_positions) if evidence_positions else 0.0
    return mapping, corroborated, coverage, gaps


def _materialize_aligned_candidate_tracks(
    mapping: Sequence[Optional[Dict[str, object]]],
    audio_files: Sequence[str],
    source: str,
) -> List[Dict[str, object]]:
    files = sorted([path for path in audio_files if _is_audio_file(path)], key=_audio_track_order)
    if len(mapping) != len(files):
        return []
    output: List[Dict[str, object]] = []
    for idx, (row, audio_path) in enumerate(zip(mapping, files), start=1):
        if row is not None:
            title = normalize_tag_title_printable(str(row.get("title", ""))) or "Unknown"
            source_line = str(row.get("source_line", "") or "")
        else:
            title = track_title_from_audio_filename(audio_path)
            if _is_generic_audio_title_tag(title):
                raw_tag = read_existing_audio_title_tag(audio_path)
                tag_title, usable = _usable_title_from_audio_title_tag(raw_tag)
                title = tag_title if usable else "Unknown"
            source_line = os.path.basename(audio_path)
        output.append({
            "original_number": idx,
            "normalized_number": idx,
            "title": title or "Unknown",
            "source_line": source_line,
            "source": source,
            "title_unknown_fallback": (str(title or "").casefold() == "unknown"),
        })
    return output


def _add_track_candidate(
    candidates: List[Dict[str, object]],
    seen: set,
    *,
    source: str,
    label: str,
    tracks: Sequence[Dict[str, object]],
    expected_count: int,
    venue: str = "",
    location: str = "",
    identifier: str = "",
) -> None:
    rows = list(tracks or [])
    if not rows:
        return
    distance = abs(len(rows) - int(expected_count or 0))
    if distance > 2:
        return
    key = (source, _track_candidate_key(rows), compact_ws(venue), compact_ws(location))
    if key in seen:
        return
    seen.add(key)
    candidates.append({
        "source": source,
        "family": _track_candidate_source_family(source),
        "label": label,
        "tracks": rows,
        "venue": compact_ws(venue),
        "location": compact_ws(location),
        "identifier": compact_ws(identifier),
        "distance": distance,
    })


def _collect_local_track_candidates_for_thorough(
    setlist_file: str,
    audio_files: Sequence[str],
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    expected = len(audio_files)
    candidates: List[Dict[str, object]] = []
    seen: set = set()
    if not setlist_file or not os.path.isfile(setlist_file):
        return candidates

    tracks = parse_setlist_tracks(setlist_file)
    if not tracks:
        tracks = _exact_count_bare_number_track_candidate(setlist_file, expected)
    if tracks:
        repaired = list(tracks)
        if len(repaired) != expected:
            repaired = _coerce_tracks_to_expected_count(repaired, expected, folder, emit=emit)
        if repaired and len(repaired) != expected:
            repaired = _trim_probable_trailing_nontracks(repaired, expected, folder, emit=emit)
        if repaired and len(repaired) != expected:
            repaired = _fill_missing_numbered_track_rows_from_filenames(repaired, audio_files, expected, folder, emit=emit)
        if repaired and len(repaired) != expected:
            repaired = _fill_missing_numbered_track_rows(repaired, expected, folder, emit=emit)
        if repaired and len(repaired) != expected:
            padded = _strong_numbered_partial_tracks_to_expected_count(repaired, expected, folder, emit=emit)
            if padded:
                repaired = padded
        _add_track_candidate(
            candidates, seen, source="setlist", label="local-numbered", tracks=repaired or tracks,
            expected_count=expected,
        )

    for rows, source_label in _exact_count_unnumbered_candidates(setlist_file, expected):
        _add_track_candidate(
            candidates, seen, source="setlist", label=source_label or "local-unnumbered",
            tracks=rows, expected_count=expected,
        )

    explicit = _explicit_unnumbered_track_section_candidate(setlist_file)
    if explicit:
        _add_track_candidate(
            candidates, seen, source="setlist", label="explicit-unnumbered-section",
            tracks=explicit, expected_count=expected,
        )

    fallback_rows, fallback_source = _local_setlist_fallback_tracks(setlist_file, expected, folder, emit=emit)
    if fallback_rows:
        _add_track_candidate(
            candidates, seen, source="setlist", label=fallback_source or "local-fallback",
            tracks=fallback_rows, expected_count=expected,
        )
    return candidates


def _collect_etreedb_track_candidates_for_thorough(
    config: Config,
    record,
    expected_count: int,
    folder: str,
    emit: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, object]]:
    if not bool(getattr(config, "etree_lookup", False)):
        return []
    artist, date_text = _record_artist_and_date(record)
    if not artist or not date_text:
        return []
    try:
        performances = lookup_setlists_by_performance(
            artist=artist,
            date_yyyy_mm_dd=date_text,
            debug=bool(getattr(config, "debug", False)),
        )
    except Exception as exc:
        _emit(emit, f"WARN: {folder} | Thorough Setlist Matching eTreeDB collection failed: {exc}")
        return []
    candidates: List[Dict[str, object]] = []
    seen: set = set()
    for performance, normalized_setlists in performances:
        tracks = parse_setlist_text_tracks("\n".join(normalized_setlists))
        location = compact_ws(", ".join(part for part in (getattr(performance, "city", ""), getattr(performance, "state", "")) if str(part or "").strip()))
        _add_track_candidate(
            candidates, seen, source="etreedb", label="eTreeDB",
            tracks=tracks, expected_count=expected_count,
            venue=str(getattr(performance, "venue", "") or ""), location=location,
            identifier=str(getattr(performance, "performance_id", "") or ""),
        )
    return candidates


def _collect_setlistfm_track_candidates_for_thorough(
    record,
    expected_count: int,
) -> List[Dict[str, object]]:
    raw_candidates = getattr(record, "setlistfm_setlist_candidates", None) if record is not None else None
    if not raw_candidates:
        return []
    candidates: List[Dict[str, object]] = []
    seen: set = set()
    for candidate in raw_candidates:
        if not isinstance(candidate, dict):
            continue
        setlists = [str(text or "").strip() for text in (candidate.get("setlists") or []) if str(text or "").strip()]
        tracks = parse_setlist_text_tracks("\n".join(setlists)) if setlists else []
        location = compact_ws(", ".join(part for part in (candidate.get("city", ""), candidate.get("state_code", "") or candidate.get("country", "")) if str(part or "").strip()))
        _add_track_candidate(
            candidates, seen, source="setlist.fm", label="setlist.fm",
            tracks=tracks, expected_count=expected_count,
            venue=str(candidate.get("venue") or ""), location=location,
            identifier=str(candidate.get("url") or ""),
        )
    return candidates


def _candidate_structure_prior(candidate: Dict[str, object]) -> float:
    source = str(candidate.get("source") or "")
    label = str(candidate.get("label") or "").casefold()
    if source == "etreedb" or source == "setlist.fm":
        return 22.0
    if "numbered" in label:
        return 30.0
    if "explicit" in label or "comma" in label:
        return 26.0
    return 20.0


def _metadata_candidate_match_score(candidate: Dict[str, object], record) -> float:
    score = 0.0
    record_venue = _normalize_title_for_confirmation(str(getattr(record, "venue", "") or ""))
    record_location = _normalize_title_for_confirmation(str(getattr(record, "location", "") or ""))
    candidate_venue = _normalize_title_for_confirmation(str(candidate.get("venue") or ""))
    candidate_location = _normalize_title_for_confirmation(str(candidate.get("location") or ""))
    if record_venue and candidate_venue and (record_venue == candidate_venue or record_venue in candidate_venue or candidate_venue in record_venue):
        score += 8.0
    if record_location and candidate_location and (record_location == candidate_location or record_location in candidate_location or candidate_location in record_location):
        score += 6.0
    return score


def _score_thorough_track_candidates(
    candidates: List[Dict[str, object]],
    audio_files: Sequence[str],
    record,
) -> None:
    expected = len(audio_files)
    for candidate in candidates:
        tracks = list(candidate.get("tracks") or [])
        distance = abs(len(tracks) - expected)
        score = _candidate_structure_prior(candidate)
        score += {0: 45.0, 1: 25.0, 2: 12.0}.get(distance, -100.0)
        unknown_count = sum(1 for row in tracks if _normalize_title_for_confirmation(str(row.get("title", ""))) in {"", "unknown", "untitled", "no title"})
        score -= unknown_count * 7.0
        filename_hits, tag_hits, _positions = _candidate_title_reinforcement(tracks, audio_files)
        score += filename_hits * 5.0 + tag_hits * 6.0
        mapping, corroborated, coverage, gaps = _candidate_audio_alignment(tracks, audio_files)
        candidate["alignment"] = mapping
        candidate["alignment_corroborated"] = corroborated
        candidate["alignment_coverage"] = coverage
        candidate["alignment_gaps"] = gaps
        if corroborated:
            score += corroborated * 5.0 + coverage * 10.0
        score += _metadata_candidate_match_score(candidate, record)
        candidate["score"] = score

    # Independent-source agreement is strong corroboration. Alternatives from
    # the same source do not vote for each other.
    for index, candidate in enumerate(candidates):
        score = float(candidate.get("score", 0.0))
        family = str(candidate.get("family") or "")
        for other_index, other in enumerate(candidates):
            if index == other_index or family == str(other.get("family") or ""):
                continue
            similarity = _candidate_sequence_similarity(candidate.get("tracks") or [], other.get("tracks") or [])
            if similarity >= 0.96:
                score += 24.0
            elif similarity >= 0.80:
                score += 12.0
        candidate["score"] = score


def _select_tracks_for_tagging_thorough(
    config: Config,
    group: dict,
    audio_files: Sequence[str],
    emit: Optional[Callable[[str], None]],
    record,
) -> Tuple[List[Dict[str, object]], str, Optional[str]]:
    folder = _folder_label(group)
    expected = len(audio_files)
    candidates: List[Dict[str, object]] = []
    setlist_file = group.get("setlist_file", "") or ""
    candidates.extend(_collect_local_track_candidates_for_thorough(setlist_file, audio_files, folder, emit=emit))
    candidates.extend(_collect_etreedb_track_candidates_for_thorough(config, record, expected, folder, emit=emit))
    candidates.extend(_collect_setlistfm_track_candidates_for_thorough(record, expected))
    if not candidates:
        return [], "", None

    _score_thorough_track_candidates(candidates, audio_files, record)
    candidates.sort(key=lambda item: (-float(item.get("score", 0.0)), int(item.get("distance", 99)), str(item.get("family", ""))))
    for candidate in candidates:
        source = str(candidate.get("source") or "")
        label = str(candidate.get("label") or source)
        identifier = str(candidate.get("identifier") or "")
        _emit(
            emit,
            f"INFO: {folder} | Thorough Setlist Matching candidate source={label} tracks={len(candidate.get('tracks') or [])} "
            f"distance={candidate.get('distance')} score={float(candidate.get('score', 0.0)):.1f} "
            f"audio_matches={candidate.get('alignment_corroborated', 0)}{(' id=' + identifier) if identifier else ''}",
        )

    winner = candidates[0]
    if len(candidates) > 1:
        runner_up = candidates[1]
        score_gap = float(winner.get("score", 0.0)) - float(runner_up.get("score", 0.0))
        similarity = _candidate_sequence_similarity(winner.get("tracks") or [], runner_up.get("tracks") or [])
        if (
            str(winner.get("family") or "") != str(runner_up.get("family") or "")
            and score_gap <= 4.0
            and similarity < 0.65
        ):
            message = (
                f"Thorough Setlist Matching ambiguity: top candidates disagree materially "
                f"({winner.get('label')} score={float(winner.get('score', 0.0)):.1f}; "
                f"{runner_up.get('label')} score={float(runner_up.get('score', 0.0)):.1f})"
            )
            _emit(emit, f"WARN: {folder} | {message}")
            return [], "", message

    winner_tracks = list(winner.get("tracks") or [])
    source = str(winner.get("source") or "")
    if len(winner_tracks) == expected:
        # Equal counts can still be skewed by one recording-only Intro plus one
        # performance-only Encore. Use alignment only when actual audio evidence
        # supports a gapped mapping; otherwise preserve the candidate sequence.
        mapping = list(winner.get("alignment") or [])
        corroborated = int(winner.get("alignment_corroborated", 0) or 0)
        coverage = float(winner.get("alignment_coverage", 0.0) or 0.0)
        gaps = int(winner.get("alignment_gaps", 0) or 0)
        if mapping and gaps >= 2 and corroborated >= 2 and coverage >= 0.50:
            materialized = _materialize_aligned_candidate_tracks(mapping, audio_files, source)
            if materialized:
                _emit(emit, f"INFO: {folder} | Thorough Setlist Matching corrected equal-count sequence skew using audio evidence")
                winner_tracks = materialized
    else:
        mapping = list(winner.get("alignment") or [])
        corroborated = int(winner.get("alignment_corroborated", 0) or 0)
        coverage = float(winner.get("alignment_coverage", 0.0) or 0.0)
        if mapping and corroborated >= 2 and coverage >= 0.50:
            materialized = _materialize_aligned_candidate_tracks(mapping, audio_files, source)
            if materialized:
                _emit(
                    emit,
                    f"INFO: {folder} | Thorough Setlist Matching aligned {len(winner_tracks)} setlist title(s) to {expected} audio file(s) "
                    f"with {corroborated} corroborated position(s)",
                )
                winner_tracks = materialized
        if len(winner_tracks) != expected:
            _emit(
                emit,
                f"WARN: {folder} | Thorough Setlist Matching best candidate was near-count but could not be safely aligned; falling back to normal selection",
            )
            return [], "", None

    _emit(
        emit,
        f"INFO: {folder} | Thorough Setlist Matching selected {winner.get('label') or source} with score={float(winner.get('score', 0.0)):.1f}",
    )
    return winner_tracks, source, None


def _select_tracks_for_tagging(
    config: Config,
    group: dict,
    audio_files: Sequence[str],
    emit: Optional[Callable[[str], None]] = None,
    fallback_to_filenames_on_track_problem: bool = False,
    fallback_to_title_tags_on_track_problem: bool = False,
    record=None,
) -> Tuple[List[Dict[str, object]], str, Optional[str]]:
    folder = _folder_label(group)
    setlist_file = group.get("setlist_file", "") or ""
    if bool(getattr(config, "thorough_setlist_matching", False)):
        thorough_tracks, thorough_source, thorough_error = _select_tracks_for_tagging_thorough(
            config, group, audio_files, emit, record
        )
        if thorough_tracks:
            return thorough_tracks, thorough_source, thorough_error
        if thorough_error:
            return [], thorough_source, thorough_error
    if setlist_file:
        tracks = parse_setlist_tracks(setlist_file)
        if not tracks:
            tracks = _exact_count_bare_number_track_candidate(setlist_file, len(audio_files))
        if tracks and len(tracks) != len(audio_files):
            tracks = _coerce_tracks_to_expected_count(tracks, len(audio_files), folder, emit=emit)
        if tracks and len(tracks) != len(audio_files):
            tracks = _trim_probable_trailing_nontracks(tracks, len(audio_files), folder, emit=emit)
        if tracks and len(tracks) != len(audio_files):
            tracks = _fill_missing_numbered_track_rows_from_filenames(tracks, audio_files, len(audio_files), folder, emit=emit)
        if tracks and len(tracks) != len(audio_files):
            tracks = _fill_missing_numbered_track_rows(tracks, len(audio_files), folder, emit=emit)

        # Build 411: compare any exact-count unnumbered song-list candidate
        # before a short numbered run can be padded with Unknown rows.  Count
        # agreement is primary evidence; filename/title-tag agreement is
        # positive-only reinforcement when candidates have the same count.
        if tracks:
            exact_unnumbered = _exact_count_unnumbered_candidates(setlist_file, len(audio_files))
            choice = _choose_between_exact_local_candidates(
                tracks, exact_unnumbered, audio_files, setlist_file, folder, emit=emit
            )
            if choice is not None:
                chosen_tracks, chosen_source = choice
                if len(chosen_tracks) == len(audio_files):
                    return chosen_tracks, chosen_source, None

        if tracks and len(tracks) != len(audio_files):
            tracks = _strong_numbered_partial_tracks_to_expected_count(tracks, len(audio_files), folder, emit=emit)
        if tracks and len(tracks) == len(audio_files):
            return tracks, "setlist", None
        if tracks and _has_strong_numbered_track_run(tracks):
            _emit(emit, f"INFO: {folder} | found a strong numbered setlist run with {len(tracks)} row(s) for {len(audio_files)} audio file(s); not using unnumbered prose fallback")
        else:
            explicit_candidate = _explicit_unnumbered_track_section_candidate(setlist_file)
            if explicit_candidate and len(explicit_candidate) != len(audio_files):
                _emit(
                    emit,
                    f"WARN: {folder} | found explicit local Songs/Tracks section with {len(explicit_candidate)} plausible title(s) "
                    f"for {len(audio_files)} audio file(s); not mapping titles because the counts do not match",
                )
            fallback_tracks, fallback_source = _local_setlist_fallback_tracks(setlist_file, len(audio_files), folder, emit=emit)
            if fallback_tracks:
                return fallback_tracks, fallback_source, None

        etree_tracks = tracks_from_etreedb_setlist(config, record, len(audio_files), folder, emit=emit)
        if etree_tracks:
            return etree_tracks, "etreedb", None

        setlistfm_tracks = tracks_from_cached_setlistfm_setlist(record, len(audio_files), folder, emit=emit)
        if setlistfm_tracks:
            return setlistfm_tracks, "setlist.fm", None

        if fallback_to_filenames_on_track_problem or fallback_to_title_tags_on_track_problem:
            if not tracks:
                reason = f"no parseable tracks in setlist: {setlist_file}"
            else:
                reason = f"track count mismatch: setlist={len(tracks)} audio_files={len(audio_files)}"
            if fallback_to_filenames_on_track_problem:
                filename_tracks, filename_source = tracks_from_audio_filenames_confirmed_by_setlist(audio_files, setlist_file)
                if filename_tracks:
                    _emit(emit, f"INFO: {folder} | {reason}; using filename-derived track titles confirmed by setlist text")
                    return filename_tracks, filename_source, None
            fallback_tracks, fallback_source, fallback_error = _title_tag_fallback_tracks(
                audio_files,
                folder,
                reason,
                emit=emit,
                require_any_usable=fallback_to_title_tags_on_track_problem and not fallback_to_filenames_on_track_problem,
            )
            if fallback_tracks:
                position_candidate = _best_local_setlist_candidate_by_position(setlist_file)
                fallback_tracks = _fill_unknown_title_tracks_from_position_candidate(fallback_tracks, position_candidate, folder, emit=emit)
            return fallback_tracks, fallback_source, fallback_error
        if not tracks:
            return [], "", f"no parseable tracks in setlist: {setlist_file}"
        return [], "", f"track count mismatch: setlist={len(tracks)} audio_files={len(audio_files)}"

    etree_tracks = tracks_from_etreedb_setlist(config, record, len(audio_files), folder, emit=emit)
    if etree_tracks:
        return etree_tracks, "etreedb", None

    setlistfm_tracks = tracks_from_cached_setlistfm_setlist(record, len(audio_files), folder, emit=emit)
    if setlistfm_tracks:
        return setlistfm_tracks, "setlist.fm", None

    if fallback_to_filenames_on_track_problem:
        filename_tracks = tracks_from_audio_filenames(audio_files)
        if _filename_tracks_have_usable_titles(filename_tracks, require_all=True):
            _emit(emit, f"INFO: {folder} | no setlist found; using filename-derived track titles")
            return filename_tracks, "filenames", None
        return _title_tag_fallback_tracks(audio_files, folder, "no setlist found", emit=emit)

    tracks = tracks_from_audio_filenames(audio_files)
    if fallback_to_title_tags_on_track_problem and not _filename_tracks_have_usable_titles(tracks, require_all=True):
        fallback_tracks, fallback_source, fallback_error = _title_tag_fallback_tracks(
            audio_files,
            folder,
            "no setlist found",
            emit=emit,
            require_any_usable=True,
        )
        if fallback_tracks:
            return fallback_tracks, fallback_source, fallback_error
    if not tracks:
        return [], "", "no audio files found for filename-based track fallback"
    _emit(emit, f"INFO: {folder} | no setlist found; using filename-derived track titles")
    return tracks, "filenames", None


def _apply_confirmed_tag_write_failures(config, group, record, bad_paths, access_errors, emit=None):
    """Apply existing threshold policy to failures discovered by actual tag writes.

    The pre-operation reversible probe catches most failures, but a real tag
    write can still fail after the probe.  Use those confirmed errors directly
    without running any more audio checks. Access failures block deletion.
    """
    if not bad_paths and not access_errors:
        return False
    if bool(getattr(config, "manual_tweaks_tagging", False)):
        return False
    from tlo_corruption import (
        apply_corruption_assessment, assess_corruption_snapshot, group_audio_snapshot,
    )
    if getattr(config, "logs", None) is None:
        return False
    audio_files, read_errors = group_audio_snapshot(group)
    normalized_audio = {os.path.normcase(os.path.abspath(p)) for p in audio_files}
    bad = list(dict.fromkeys(os.path.normpath(p) for p in bad_paths))
    unknown = list(access_errors) + list(read_errors)
    if any(os.path.normcase(os.path.abspath(p)) not in normalized_audio for p in bad):
        unknown.append((str(getattr(record, "main_dir_path", "")), "failed tagged file no longer in show snapshot"))
    safe_files, safe_folders, threshold = defensive_corruption_policy_values(config)
    assessment = assess_corruption_snapshot(
        group, audio_files, bad, unknown, safe_files, safe_folders, threshold,
    )
    _emit(emit, f"CORRUPTION_TAG_WRITE: {record.main_dir_path} | {len(bad)} corrupt, {len(unknown)} unverified; applying existing file/folder policy")
    outcome = apply_corruption_assessment(config, group, record, assessment)
    return outcome.show_removed


def tag_group_with_record(
    config: Config,
    group: dict,
    record,
    emit: Optional[Callable[[str], None]] = None,
    allow_unknown_metadata: bool = False,
    fallback_to_filenames_on_track_problem: bool = False,
    fallback_to_title_tags_on_track_problem: bool = False,
    metadata_problems: Optional[Sequence[str]] = None,
    meta_log_entry: str = "",
) -> Dict[str, int]:
    """Tag one already-discovered inventory/tagger group.

    The standalone tagger requires usable metadata but can now use existing
    audio title tags as a final title source when setlist titles are missing or
    count-mismatched. Inventory-time tagging remains more permissive: it can use
    Unknown for artist/album when no show name is available and can fall back to
    filename titles when setlist titles cannot be used.
    """
    folder = _folder_label(group)
    stats = {"groups": 1, "tagged": 0, "unchanged": 0, "skipped": 0, "errors": 0, "comma_item_folders": [], "comma_line_folders": [], "etreedb_folders": [], "title_tag_folders": [], "setlistfm_folders": []}
    if is_cancel_requested():
        stats["skipped"] += 1
        _problem(folder, "cancel requested", emit)
        return stats

    problems = list(metadata_problems or [])
    if problems and not allow_unknown_metadata:
        stats["skipped"] += 1
        reason = _safe_message_parts(problems)
        _problem(folder, reason, emit)
        return stats

    album = _album_for_record(config, record)
    artist = compact_ws(getattr(record, "artist", ""))
    show_name = compact_ws(getattr(record, "show_name", ""))

    if allow_unknown_metadata:
        if not show_name:
            if problems:
                _emit(emit, f"WARN: {folder} | {_safe_message_parts(problems)}")
            _emit(emit, f"WARN: {folder} | show name not determined; tagging artist and album as Unknown")
            artist = "Unknown"
            album = "Unknown"
        else:
            if not artist:
                _emit(emit, f"WARN: {folder} | artist not determined; tagging artist as Unknown")
                artist = "Unknown"
            if not album:
                _emit(emit, f"WARN: {folder} | album metadata not determined; tagging album as Unknown")
                album = "Unknown"
    else:
        metadata_problems = []
        if not artist:
            metadata_problems.append("artist not found")
        if not album:
            metadata_problems.append("album metadata not found")
        if metadata_problems:
            stats["skipped"] += 1
            reason = _safe_message_parts(metadata_problems)
            _problem(folder, reason, emit)
            return stats

    raw_audio_files = _rescan_group_audio_files(group)
    shn_count = sum(1 for path_name in raw_audio_files if _is_shn_audio_file(path_name))
    if shn_count:
        _emit(emit, f"INFO: {folder} | SHN files detected: {shn_count}; convert shn={'yes' if bool(getattr(config, 'convert_shn', False)) else 'no'}")
    audio_files, conversion_errors = _prepare_audio_files_for_tagging(config, group, raw_audio_files, emit=emit)
    remaining_shn_after_prepare = [path_name for path_name in audio_files if _is_shn_audio_file(path_name)]
    if remaining_shn_after_prepare and bool(getattr(config, "convert_shn", False)):
        stats["errors"] += len(remaining_shn_after_prepare)
        for shn_path in remaining_shn_after_prepare:
            _emit(emit, _format_tag_file_error_line(shn_path, "convert shn is enabled, but the file remained SHN after conversion preparation; skipping non-taggable source"))
        remaining_keys = {os.path.normpath(path).casefold() for path in remaining_shn_after_prepare}
        audio_files = [path for path in audio_files if os.path.normpath(path).casefold() not in remaining_keys]
        group["music_files"] = list(audio_files)
    if conversion_errors:
        stats["errors"] += conversion_errors
    excluded = {}
    for path in audio_files:
        reason = _tag_exclusion_reason(path)
        if reason:
            excluded[path] = reason
            _emit(emit, f"TAG_EXCLUDED: {_quote_log_path(path)} | {reason}")
    if audio_files and len(excluded) == len(audio_files):
        # No taggable tracks means there is no title selection or write work.
        tracks, track_source, track_error = [], "", None
    else:
        tracks, track_source, track_error = _select_tracks_for_tagging(
            config,
            group,
            audio_files,
            emit=emit,
            fallback_to_filenames_on_track_problem=fallback_to_filenames_on_track_problem,
            fallback_to_title_tags_on_track_problem=fallback_to_title_tags_on_track_problem,
            record=record,
        )
    if track_error:
        stats["skipped"] += 1
        _problem(folder, track_error, emit)
        setlist_for_debug = str(group.get("setlist_file", "") or getattr(record, "setlist_file", "") or "")
        if setlist_for_debug and os.path.isfile(setlist_for_debug):
            _write_tag_debug_setlist_copy(
                config,
                group,
                record,
                reason="TAG_SKIP: " + str(track_error),
                tracks=(),
                track_source=track_source,
                audio_files=audio_files,
                meta_log_entry=meta_log_entry,
                emit=emit,
            )
        return stats

    if track_source == "comma-items":
        stats["comma_item_folders"].append(folder)
    elif track_source == "comma-lines":
        stats["comma_line_folders"].append(folder)
    elif track_source == "etreedb":
        stats["etreedb_folders"].append(folder)
    elif track_source == "setlist.fm":
        stats["setlistfm_folders"].append(folder)
    elif track_source == "title-tags":
        stats["title_tag_folders"].append(folder)

    # Do not create TLOHome/debug setlist copies merely because one or
    # more song titles are written as Unknown.  Unknown titles are already
    # logged through WARN_TITLE_PARTIAL / WARN_TITLE_FALLBACK lines, while
    # debug copies remain reserved for skipped title-selection problems that
    # have an actual setlist file to inspect.

    tag_write_corrupt = []
    tag_write_unverifiable = []
    for audio_path, track in zip(audio_files, tracks):
        if is_cancel_requested():
            stats["skipped"] += 1
            _emit(emit, f"CANCELLED: {folder} | stopping before {os.path.basename(audio_path)}")
            break
        if audio_path in excluded:
            continue
        normalized_number = int(track["normalized_number"])
        tag_track_number = format_tag_track_number(normalized_number, len(tracks))
        title = _clean_track_title(str(track.get("title") or "unknown")) or "unknown"
        if title.casefold() == "unknown":
            title = "Unknown"
        try:
            if bool(getattr(config, "delete_extra_tags", False)):
                changed = write_audio_tags(
                    audio_path, artist, album, tag_track_number, title,
                    total_tracks=len(tracks), delete_extra_tags=True,
                )
            else:
                changed = write_audio_tags(audio_path, artist, album, tag_track_number, title, total_tracks=len(tracks))
            stats["tagged"] += 1
            if changed is False:
                stats["unchanged"] += 1
                _emit(emit, f"  TAG UNCHANGED: {os.path.basename(audio_path)}")
        except TagFormatError as exc:
            stats["errors"] += 1
            _emit(emit, _format_tag_file_error_line(audio_path, str(exc)))
        except Exception as exc:
            stats["errors"] += 1
            error_text = _normalize_tag_write_error(audio_path, exc)
            from tlo_corruption import _exception_chain, _transient_access_error
            transient = any(_transient_access_error(cause) for cause in _exception_chain(exc))
            if not transient and not bool(getattr(config, "manual_tweaks_tagging", False)):
                tag_write_corrupt.append(audio_path)
                record_corrupt_flac(config, audio_path)
                _emit(emit, _format_tag_file_error_line(audio_path, error_text))
                _emit(emit, f"CORRUPT_TAG_WRITE: {_quote_log_path(audio_path)} | tag write failed; no further corruption inspection")
            else:
                if transient:
                    tag_write_unverifiable.append((audio_path, "tag write access/resource error: " + error_text))
                _emit(emit, _format_tag_file_error_line(audio_path, error_text))
                if transient:
                    _emit(emit, f"CORRUPTION_UNVERIFIABLE_TAG_ACCESS: {_quote_log_path(audio_path)} | transient access/resource failure")
    if (tag_write_corrupt or tag_write_unverifiable) and not is_cancel_requested():
        stats["show_removed"] = _apply_confirmed_tag_write_failures(
            config, group, record, tag_write_corrupt, tag_write_unverifiable, emit=emit
        )
    endpoints = group.get("_tag_copy_endpoints")
    if endpoints and not (stats["skipped"] or stats["errors"] or stats.get("show_removed") or is_cancel_requested()):
        _emit(emit, f"TAG_COPY_COMPLETE: {endpoints[0]} -> {endpoints[1]}")
    return stats


def process_tagging_group(
    config: Config,
    group: dict,
    artist_matcher,
    emit: Optional[Callable[[str], None]] = None,
) -> Dict[str, int]:
    folder = _folder_label(group)
    stats = {"groups": 1, "tagged": 0, "unchanged": 0, "skipped": 0, "errors": 0, "comma_item_folders": [], "comma_line_folders": [], "etreedb_folders": [], "title_tag_folders": [], "setlistfm_folders": []}
    if is_cancel_requested():
        stats["skipped"] += 1
        _problem(folder, "cancel requested", emit)
        return stats

    try:
        prepared = group.pop("_relationship_prepared", None)
        record, _date_matches, unresolved_reasons = prepared if prepared is not None else _extract_metadata_for_group(config, group, artist_matcher)
        if group.pop("_relationship_blocked", False):
            stats["skipped"] += 1
            _problem(folder, "relationship unresolved or Show/ALBUM collision; no mutation performed", emit)
            return stats
    except Exception as exc:
        stats["errors"] += 1
        _problem(folder, f"metadata extraction failed: {exc}", emit)
        return stats

    if bool(getattr(config, "standalone_tagger_corruption_enabled", False)):
        from tlo_corruption import handle_group_corruption
        safe_corrupt_files, safe_corrupt_folders, safe_corrupt_threshold = defensive_corruption_policy_values(config)
        corruption_outcome = group.pop("_relationship_corruption_outcome", None) or handle_group_corruption(
            config, group, record,
            corrupt_files=safe_corrupt_files,
            corrupt_folders=safe_corrupt_folders,
            folder_threshold=safe_corrupt_threshold,
            check_tag_write=True,
            deep_audio_check=bool(getattr(config, "deep_audio_check", False)),
        )
        if corruption_outcome.show_removed:
            stats["skipped"] += 1
            _emit(emit, f"SKIP: {folder} | show removed by corruption policy")
            return stats
        if corruption_outcome.unverifiable:
            stats["skipped"] += 1
            detail = "; ".join(str(item[1]) for item in corruption_outcome.assessment.unverifiable_details if isinstance(item, (tuple, list)) and len(item) > 1)
            _problem(folder, f"corruption status unverifiable; tagging skipped{': ' + detail if detail else ''}", emit)
            return stats

    album = _album_for_record(config, record)
    metadata_problems = []
    if not compact_ws(getattr(record, "artist", "")):
        metadata_problems.append("artist not found")
    if not album:
        metadata_problems.append("album metadata not found")
    if unresolved_reasons:
        metadata_problems.extend(unresolved_reasons)

    if metadata_problems:
        # Do not copy, move, rename, or tag an unidentified standalone tagger
        # group.  Report the metadata problem against the original folder and
        # leave the source tree untouched.
        return tag_group_with_record(
            config,
            group,
            record,
            emit=emit,
            allow_unknown_metadata=False,
            fallback_to_filenames_on_track_problem=False,
            fallback_to_title_tags_on_track_problem=True,
            metadata_problems=metadata_problems,
        )

    if str(getattr(config, "tag_copy_and_delete_path", "") or "").strip():
        try:
            group, record = prepare_inventory_copy_delete_target(config, group, record, emit=emit)
            folder = _folder_label(group)
        except Exception as exc:
            stats["errors"] += 1
            _problem(folder, f"tag copy/delete target preparation failed: {exc}", emit)
            return stats
    elif bool(getattr(config, "tag_copy_during_inventory", False)) or bool(getattr(config, "rename_compliantly", False)):
        try:
            group, record = prepare_inventory_tagging_target(config, group, record, emit=emit)
            folder = _folder_label(group)
        except Exception as exc:
            stats["errors"] += 1
            _problem(folder, f"tag target preparation failed: {exc}", emit)
            return stats

    return tag_group_with_record(
        config,
        group,
        record,
        emit=emit,
        allow_unknown_metadata=False,
        fallback_to_filenames_on_track_problem=False,
        fallback_to_title_tags_on_track_problem=True,
        metadata_problems=metadata_problems,
    )



def build_dry_run_group_plan(
    config: Config,
    group: dict,
    artist_matcher,
    *,
    include_tags: bool,
    standalone_tagger: bool = False,
    extracted=None,
) -> Dict[str, object]:
    """Resolve one group exactly as a real run would, without changing content.

    Metadata extraction and title selection reuse the production inventory/tagger
    code.  SHN conversion is simulated: the planned FLAC target is reported, but
    neither the FLAC nor any tags are written.
    """
    folder = _folder_label(group)
    plan: Dict[str, object] = {
        "folder": folder,
        "show_name": "",
        "artist": "",
        "album": "",
        "unresolved": [],
        "notes": [],
        "issues": [],
        "track_source": "",
        "tags": [],
        "audio_files": [],
        "shn_files": 0,
    }

    try:
        record, _date_matches, unresolved_reasons = extracted if extracted is not None else _extract_metadata_for_group(config, group, artist_matcher)
    except Exception as exc:
        plan["issues"].append(f"metadata extraction failed: {exc}")
        return plan

    if getattr(config, "rename_compliantly", False):
        planned_name, _reason = resolved_show_target(record, os.path.basename(group.get("main_dir_path", "")))
        if planned_name:
            record = copy.copy(record)
            commit_resolved_show_name(record, planned_name)

    plan["_record"] = record

    output_record = {
        "artist": getattr(record, "artist", "") or "",
        "date": getattr(record, "date", "") or "",
        "venue": getattr(record, "venue", "") or "",
        "location": getattr(record, "location", "") or "",
        "parentheticals": getattr(record, "parentheticals", "") or "",
        "album_name": getattr(record, "album_name", "") or "",
        "show_name": getattr(record, "show_name", "") or "",
    }
    show_name = _adjust_show_name_for_output(output_record)
    artist = compact_ws(getattr(record, "artist", ""))
    album = _album_for_record(config, record)
    unresolved = [compact_ws(str(reason)) for reason in (unresolved_reasons or []) if compact_ws(str(reason))]

    plan["show_name"] = show_name
    plan["artist"] = artist
    plan["album"] = album
    plan["unresolved"] = unresolved
    plan["notes"].extend(note for note in getattr(record, "observations", []) if note.startswith(("EVENT_ADD:", "event identification:")))

    raw_audio_files = sorted(_rescan_group_audio_files(group), key=_audio_track_order)
    plan["audio_files"] = list(raw_audio_files)
    plan["shn_files"] = sum(1 for path_name in raw_audio_files if _is_shn_audio_file(path_name))

    if not include_tags:
        return plan

    if standalone_tagger:
        metadata_problems = []
        if not artist:
            metadata_problems.append("artist not found")
        if not album:
            metadata_problems.append("album metadata not found")
        metadata_problems.extend(unresolved)
        if metadata_problems:
            plan["issues"].append(_safe_message_parts(metadata_problems))
            return plan
    else:
        # Inventory-time tagging deliberately permits Unknown values.
        if not show_name:
            artist = "Unknown"
            album = "Unknown"
            plan["notes"].append("Show name was not determined; Artist and Album would be tagged as Unknown.")
        else:
            if not artist:
                artist = "Unknown"
                plan["notes"].append("Artist was not determined; Artist would be tagged as Unknown.")
            if not album:
                album = "Unknown"
                plan["notes"].append("Album was not determined; Album would be tagged as Unknown.")
        plan["artist"] = artist
        plan["album"] = album

    selection_audio_files: List[str] = []
    target_paths: Dict[str, str] = {}
    skipped_reasons: Dict[str, str] = {}
    convert_enabled = bool(getattr(config, "convert_shn", False))

    for path_name in raw_audio_files:
        normalized = os.path.normpath(path_name)
        if _is_sample_audio_file(normalized):
            skipped_reasons[normalized] = "sample audio is skipped"
            plan["notes"].append(f"Sample audio would be skipped: {os.path.basename(normalized)}")
            continue
        if _is_shn_audio_file(normalized):
            if convert_enabled:
                target = _converted_flac_path_for_shn(normalized)
                if os.path.exists(target):
                    skipped_reasons[normalized] = f"FLAC destination already exists: {target}"
                    plan["issues"].append(f"{normalized}: FLAC destination already exists: {target}")
                    continue
                target_paths[normalized] = target
                selection_audio_files.append(normalized)
            else:
                target_paths[normalized] = normalized
                selection_audio_files.append(normalized)
            continue
        target_paths[normalized] = normalized
        selection_audio_files.append(normalized)

    # Unsupported audio still occupies its original position in a mixed show.
    # When none of the tracks can be written, no title matching is necessary.
    if selection_audio_files and all(
        _tag_exclusion_reason(path) and target_paths[path] == path
        for path in selection_audio_files
    ):
        for path in selection_audio_files:
            skipped_reasons[path] = _tag_exclusion_reason(path)
        selection_audio_files = []
        tracks = []
    else:
        emitted: List[str] = []
        tracks, track_source, track_error = _select_tracks_for_tagging(
            config,
            dict(group),
            selection_audio_files,
            emit=emitted.append,
            fallback_to_filenames_on_track_problem=not standalone_tagger,
            fallback_to_title_tags_on_track_problem=standalone_tagger,
            record=record,
        )
        plan["track_source"] = track_source
        for line in emitted:
            clean = compact_ws(line)
            if clean:
                plan["notes"].append(clean)
        if track_error:
            plan["issues"].append(track_error)
            return plan

    for audio_path, track in zip(selection_audio_files, tracks):
        normalized_number = int(track.get("normalized_number", 0) or 0)
        tag_track_number = format_tag_track_number(normalized_number, len(tracks))
        title = _clean_track_title(str(track.get("title") or "unknown")) or "unknown"
        if title.casefold() == "unknown":
            title = "Unknown"
        target_path = target_paths.get(audio_path, audio_path)
        action = "would tag"
        reason = ""
        if _is_shn_audio_file(audio_path) and convert_enabled:
            action = "would convert to FLAC, then tag"
        elif _tag_exclusion_reason(audio_path):
            action = "would not tag"
            reason = _tag_exclusion_reason(audio_path)
            tag_track_number = ""
            title = ""
        else:
            try:
                _check_tag_format(audio_path, tag_track_number, getattr(config, "delete_extra_tags", False))
            except (TagFormatError, OSError) as exc:
                action = "would not tag"
                reason = str(exc)
        plan["tags"].append({
            "source_path": audio_path,
            "target_path": target_path,
            "artist": artist,
            "album": album,
            "track": tag_track_number,
            "title": title,
            "action": action,
            "reason": reason,
        })

    for skipped_path, reason in skipped_reasons.items():
        plan["tags"].append({
            "source_path": skipped_path,
            "target_path": skipped_path,
            "artist": artist,
            "album": album,
            "track": "",
            "title": "",
            "action": "would skip",
            "reason": reason,
        })
    return plan


TAG_STATS_NUMERIC_KEYS = ("groups", "tagged", "unchanged", "skipped", "errors")
TAG_STATS_LIST_KEYS = ("comma_item_folders", "comma_line_folders", "etreedb_folders", "setlistfm_folders", "title_tag_folders")


def empty_tag_stats() -> Dict[str, object]:
    return {"groups": 0, "tagged": 0, "unchanged": 0, "skipped": 0, "errors": 0, "comma_item_folders": [], "comma_line_folders": [], "etreedb_folders": [], "title_tag_folders": [], "setlistfm_folders": []}


def merge_tag_stats(totals: Dict[str, object], subtotal: Dict[str, object]) -> Dict[str, object]:
    for key in TAG_STATS_NUMERIC_KEYS:
        totals[key] = int(totals.get(key, 0) or 0) + int(subtotal.get(key, 0) or 0)
    for key in TAG_STATS_LIST_KEYS:
        bucket = totals.setdefault(key, [])
        if not isinstance(bucket, list):
            bucket = []
            totals[key] = bucket
        for item in subtotal.get(key, []) or []:
            if item and item not in bucket:
                bucket.append(item)
    return totals


def emit_tag_fallback_summary(totals: Dict[str, object], emit: Optional[Callable[[str], None]]) -> None:
    comma_items = list(totals.get("comma_item_folders", []) or [])
    comma_lines = list(totals.get("comma_line_folders", []) or [])
    etreedb = list(totals.get("etreedb_folders", []) or [])
    setlistfm = list(totals.get("setlistfm_folders", []) or [])
    title_tags = list(totals.get("title_tag_folders", []) or [])
    if comma_items:
        _emit(emit, "SUMMARY: comma-separated setlist items used for track titles in " + str(len(comma_items)) + " folder(s): " + "; ".join(comma_items))
    if comma_lines:
        _emit(emit, "SUMMARY: comma-separated setlist lines used as track titles in " + str(len(comma_lines)) + " folder(s): " + "; ".join(comma_lines))
    if etreedb:
        _emit(emit, "SUMMARY: eTreeDB setlist titles used for tagging in " + str(len(etreedb)) + " folder(s): " + "; ".join(etreedb))
    if setlistfm:
        _emit(emit, "SUMMARY: cached setlist.fm setlist titles used for tagging in " + str(len(setlistfm)) + " folder(s): " + "; ".join(setlistfm))
    if title_tags:
        _emit(emit, "SUMMARY: existing audio title tags used as last-resort track titles in " + str(len(title_tags)) + " folder(s): " + "; ".join(title_tags))


def emit_tag_problem_summary(config: Config, emit: Optional[Callable[[str], None]]) -> None:
    counts = {}
    try:
        counts = dict(getattr(getattr(config, "logs", None), "tag_reason_counts", {}) or {})
    except Exception:
        counts = {}
    if not counts:
        return
    try:
        setattr(getattr(config, "logs", None), "_emitting_tag_reason_summary", True)
    except Exception as exc:  # noqa: BLE001 - best-effort boundary
        debug_suppressed_exception(__name__, exc)
    _emit(emit, "WARN_SUMMARY: tagging problem summary by reason code")
    for code in sorted(counts):
        _emit(emit, f"WARN_SUMMARY: {code}: {counts[code]}")
    try:
        setattr(getattr(config, "logs", None), "_emitting_tag_reason_summary", False)
    except Exception as exc:  # noqa: BLE001 - best-effort boundary
        debug_suppressed_exception(__name__, exc)

def _append_tag_log_line(config: Config, log_line: str) -> None:
    """Append one line directly to the active success/error tag log.

    Standalone/GUI tagging creates tagsT.txt and tageT.txt through LogManager.
    Direct append keeps progress logging deterministic and mirrors the same
    success/error split used by inventory-time tagging.
    """
    try:
        paths = getattr(getattr(config, "logs", None), "paths", None)
        if paths is None:
            return
        log_path = getattr(paths, "tag_error", "") if _tag_output_line_is_error(log_line) else getattr(paths, "tag_success", "")
        if not log_path:
            return
        log_dir = os.path.dirname(log_path)
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
        if log_path == getattr(paths, "tag_error", ""):
            recorder = getattr(getattr(config, "logs", None), "record_tag_reason_line", None)
            if callable(recorder):
                recorder(log_line)
        with open(log_path, "a", encoding="utf-8", newline="") as outfile:
            outfile.write(str(log_line or "") + "\n")
    except Exception as exc:  # noqa: BLE001 - best-effort boundary
        # Tag logging must never stop a tagging run or GUI update.
        debug_suppressed_exception(__name__, exc)


def _build_tag_log_emit(config: Config, emit: Optional[Callable[[str], None]]) -> Callable[[str], None]:
    """Return an emit callback that mirrors tagger output to tagsN.txt/tageN.txt."""
    def tag_emit(text: str) -> None:
        line = str(text or "")
        if emit is None:
            console_emit(line, end="" if line.endswith("\n") else "\n")
        else:
            emit(line if line.endswith("\n") else line + "\n")
        for log_line in (line.rstrip("\r\n").splitlines() or [""]):
            _append_tag_log_line(config, log_line)
    return tag_emit


def _standalone_relationship_preflight(config, groups, artist_matcher):
    """Classify before any standalone mutations and share the inventory guard."""
    from tlo_relationships import (apply_relationship_plan, classify_recordings,
                                   read_record_titles, relationship_conflicts)
    valid_groups, prepared = [], []
    for index, group in enumerate(groups, 1):
        group["group_number"] = index
        try:
            extracted = _extract_metadata_for_group(config, group, artist_matcher)
        except Exception as exc:
            # A malformed individual input must not abort unrelated folders.
            # The existing per-folder boundary will report the extraction error.
            if getattr(config, "relationship_preflight_plan", None):
                raise TaggerError("Relationship preflight metadata changed: " + str(exc)) from exc
            continue
        valid_groups.append(group)
        prepared.append(extracted)
    if getattr(config, "relationship_preflight_plan", None):
        apply_relationship_plan(config.relationship_preflight_plan, config.current_search_path,
                                prepared, valid_groups, title_reader=read_record_titles)
    else:
        classify_recordings([item[0] for item in prepared], valid_groups, title_reader=read_record_titles)
    blocked = relationship_conflicts(prepared)
    if (getattr(config, "rename_compliantly", False) and not getattr(config, "tag_copy_during_inventory", False)
            and not getattr(config, "tag_copy_and_delete_path", "")):
        from tlo_relationship_aggregation import apply_relationship_aggregations, preflight_aggregation_corruption
        blocked_for_move = blocked | {i for i, (r, _d, issues) in enumerate(prepared)
                                      if issues or not r.artist or not r.show_name or not standard_ascii_text(r.artist)}
        enabled = bool(getattr(config, "standalone_tagger_corruption_enabled", False))
        blocked_for_move = preflight_aggregation_corruption(config, prepared, valid_groups, blocked_for_move,
            enabled=enabled, check_tag_write=True, deep_audio_check=bool(getattr(config, "deep_audio_check", False)))
        throttle_point(config)
        apply_relationship_aggregations(config, prepared, valid_groups, blocked_for_move)
    for index, (group, extracted) in enumerate(zip(valid_groups, prepared)):
        group["_relationship_prepared"] = extracted
        group["_relationship_blocked"] = index in blocked


def _process_standalone_tagging_group(
    config: Config,
    group: dict,
    artist_matcher,
    *,
    emit: Optional[Callable[[str], None]],
) -> Dict[str, object]:
    """Process one standalone-tagging folder without aborting unrelated folders."""
    try:
        return process_tagging_group(config, group, artist_matcher, emit=emit)
    except Exception as exc:  # noqa: BLE001 - deliberate per-folder isolation boundary
        subtotal = empty_tag_stats()
        subtotal["groups"] = 1
        subtotal["errors"] = 1
        folder = _folder_label(group) or str(group.get("main_dir_path") or "unknown folder")
        _emit(emit, f"ERROR_TAGGING: {folder} | standalone tagging failed: {exc}")
        return subtotal


def run_tagger_jobs(config: Config, jobs, emit: Optional[Callable[[str], None]] = None) -> Dict[str, int]:
    """Run GUI Tag against one or more master Search Path jobs.

    Each job is a mapping containing at least ``path`` and optionally ``slam``,
    ``volume_label``, ``copy_mode`` and ``copy_destination``.  Main-window tag
    mode selections are treated as global.  When no global tag mode is selected,
    an inline Search Path copy directive may supply the mode for that one job.
    """
    clear_cancel_request()
    ensure_corrupt_flacs_log(config)
    # GUI Tag uses the main window Config, whose database fields are not
    # populated until logging sets up the TLOHome-derived locations.
    setup_logging(config)
    validate_required_databases(config)
    refresh_event_vocabulary(config)
    artist_matcher = load_artist_matcher(config)
    tag_emit = _build_tag_log_emit(config, emit)

    job_list = list(jobs or [])
    if not job_list:
        raise TaggerError("Tag requires at least one Search Path.")

    global_in_place = bool(getattr(config, "tag_during_inventory", False))
    global_copy = bool(getattr(config, "tag_copy_during_inventory", False))
    global_copy_destination = str(getattr(config, "tag_copy_destination", "") or "").strip()
    global_copy_delete_destination = str(getattr(config, "tag_copy_and_delete_path", "") or "").strip()
    global_mode_selected = bool(global_in_place or global_copy or global_copy_delete_destination)

    _emit(
        tag_emit,
        "Starting TLO Tag | paths=%d | compliant=%s | etreeDB=%s | setlist.fm=%s | "
        "setlist.fm upgrade=%s | thorough setlist matching=%s | tag mode=%s | "
        "rename compliantly=%s | convert shn=%s | delete extra tags=%s"
        % (
            len(job_list),
            "yes" if config.compliant else "no",
            "yes" if config.etree_lookup else "no",
            "yes" if config.setlistfm_lookup else "no",
            "yes" if getattr(config, "setlistfm_upgrade", False) else "no",
            "yes" if getattr(config, "thorough_setlist_matching", False) else "no",
            "copy-delete" if global_copy_delete_destination else ("copy" if global_copy else "in-place"),
            "yes" if config.rename_compliantly else "no",
            "yes" if config.convert_shn else "no",
            "yes" if getattr(config, "delete_extra_tags", False) else "no",
        ),
    )
    _emit(tag_emit, f"TLOHome: {config.TLOHome}")

    config.relationship_preflight_plan = {}
    config.relationship_lookup_cache = None
    if len(job_list) > 1:
        config.relationship_lookup_cache = {}
        from tlo_ux import preview_operation
        preview = preview_operation(config, operation="Tag", tag_jobs=job_list, sample_limit=None, preserve_event_vocabulary=True)
        if preview.truncated or any(issue.severity == "error" for issue in preview.issues):
            raise TaggerError("Multi-root Tag relationship preflight incomplete; no mutation performed")
        by_show = {}
        for item in preview.samples:
            if not item.show_name:
                continue
            key = " ".join(item.show_name.split()).casefold()
            prior = by_show.setdefault(key, item.path)
            if prior != item.path:
                raise TaggerError("SHOW_IDENTITY_COLLISION across Tag roots: " + item.show_name)
        config.relationship_preflight_plan = preview.relationship_plan

    totals = empty_tag_stats()
    group_number = 0
    for job_index, job in enumerate(job_list, start=1):
        wait_if_paused(config)
        if is_cancel_requested():
            _emit(tag_emit, "Tag cancelled.")
            break

        tagging_path = _validate_existing_directory(str(job.get("path") or ""), "Search Path")
        job_copy_mode = str(job.get("copy_mode") or "").strip().lower()
        job_copy_destination = str(job.get("copy_destination") or "").strip()

        # Global main-window modes win.  Otherwise, preserve any per-path copy
        # directive embedded in the master Search Path/control file.
        config.tag_during_inventory = global_in_place
        config.tag_copy_during_inventory = global_copy
        config.tag_copy_destination = global_copy_destination
        config.tag_copy_and_delete_path = global_copy_delete_destination
        if not global_mode_selected:
            if job_copy_mode == "copy":
                config.tag_copy_during_inventory = True
                config.tag_copy_destination = job_copy_destination
            elif job_copy_mode == "copy-delete":
                config.tag_copy_and_delete_path = job_copy_destination

        config.current_search_path = os.path.normpath(tagging_path)
        config.current_search_index = job_index
        config.current_slam = str(job.get("slam") or "").strip()
        config.current_volume_label = str(job.get("volume_label") or "").strip()
        config.current_volume_key = str(job.get("volume_key") or "").strip()
        config.current_log_token = "T"
        config.logs.start_search_path(
            config.current_search_path,
            config.current_search_index,
            log_token=config.current_log_token,
            volume_label=config.current_volume_label,
            log_mode="w" if job_index == 1 else "a",
        )
        _emit(tag_emit, f"Tag Search Path {job_index}/{len(job_list)}: {tagging_path}")

        groups = _groups_from_inventory_discovery(config, tagging_path)
        if not groups:
            _emit(tag_emit, f"INFO: {tagging_path} | no folders with audio files were found")
            continue
        _standalone_relationship_preflight(config, groups, None if config.current_slam else artist_matcher)
        for group in groups:
            wait_if_paused(config)
            if is_cancel_requested():
                _emit(tag_emit, "Tag cancelled.")
                break
            group_number += 1
            group["group_number"] = group_number
            subtotal = _process_standalone_tagging_group(
                config, group, artist_matcher, emit=tag_emit
            )
            merge_tag_stats(totals, subtotal)
        if is_cancel_requested():
            break

    # Restore the global mode values so completion/review code sees the user's
    # actual main-window selection rather than the final per-path override.
    config.tag_during_inventory = global_in_place
    config.tag_copy_during_inventory = global_copy
    config.tag_copy_destination = global_copy_destination
    config.tag_copy_and_delete_path = global_copy_delete_destination

    emit_tag_fallback_summary(totals, tag_emit)
    emit_tag_problem_summary(config, tag_emit)
    _emit(tag_emit, f"Complete: folders={totals['groups']} tagged_files={totals['tagged']} skipped_folders={totals['skipped']} file_errors={totals['errors']}")
    return totals


def run_tagger(
    tlo_home: str = "",
    my_tlo: str = "",
    compliant: bool = False,
    tag_path: str = "",
    etree_lookup: bool = False,
    setlistfm_lookup: bool = False,
    setlistfm_upgrade: bool = False,
    thorough_setlist_matching: bool = False,
    corrupt_files: str = "keep",
    corrupt_folders: str = "never",
    corrupt_folder_threshold: int = 100,
    debug: bool = False,
    rename_compliantly: bool = False,
    convert_shn: bool = False,
    artist_in_album: bool = True,
    delete_extra_tags: bool = False,
    as_is_artist_name: bool = False,
    proper_grammar: bool = False,
    deep_audio_check: bool = False,
    emit: Optional[Callable[[str], None]] = None,
    add_identified_events: bool = False,
) -> Dict[str, int]:
    clear_cancel_request()
    config = build_tagger_config(
        tlo_home=tlo_home,
        my_tlo=my_tlo,
        compliant=compliant,
        etree_lookup=etree_lookup,
        setlistfm_lookup=setlistfm_lookup,
        setlistfm_upgrade=setlistfm_upgrade,
        thorough_setlist_matching=thorough_setlist_matching,
        corrupt_files=corrupt_files,
        corrupt_folders=corrupt_folders,
        corrupt_folder_threshold=corrupt_folder_threshold,
        debug=debug,
        rename_compliantly=rename_compliantly,
        add_identified_events=add_identified_events,
        convert_shn=convert_shn,
        artist_in_album=artist_in_album,
        delete_extra_tags=delete_extra_tags,
        as_is_artist_name=as_is_artist_name,
        proper_grammar=proper_grammar,
        deep_audio_check=deep_audio_check,
    )
    ensure_corrupt_flacs_log(config)
    tagging_path = resolve_tagging_path(config.TLOHome, tag_path=tag_path)
    setup_logging(config)
    validate_required_databases(config)
    refresh_event_vocabulary(config)
    config.current_search_path = os.path.normpath(tagging_path)
    config.current_search_index = 1
    config.current_slam = ""
    config.current_volume_label = ""
    config.current_volume_key = ""
    config.current_log_token = "T"
    config.logs.start_search_path(config.current_search_path, config.current_search_index,
                                  log_token=config.current_log_token, display_full_path=True)
    tag_emit = _build_tag_log_emit(config, emit)
    artist_matcher = load_artist_matcher(config)

    if bool(getattr(config, "deep_audio_check", False)):
        _emit(tag_emit, "DEEP_AUDIO_CHECK: Checking every full audio stream can be very slow, especially on large collections.")
    _emit(tag_emit, f"Starting TLO Tagger | compliant={'yes' if config.compliant else 'no'} | etreeDB fallback={'yes' if config.etree_lookup else 'no'} | setlist.fm fallback={'yes' if config.setlistfm_lookup else 'no'} | setlist.fm upgrade={'yes' if getattr(config, 'setlistfm_upgrade', False) else 'no'} | thorough setlist matching={'yes' if getattr(config, 'thorough_setlist_matching', False) else 'no'} | corrupt files={getattr(config, 'corrupt_files', 'keep')} | corrupt folders={getattr(config, 'corrupt_folders', 'never')} | corrupt folder threshold={getattr(config, 'corrupt_folder_threshold', 100)}% | rename compliantly={'yes' if config.rename_compliantly else 'no'} | convert shn={'yes' if config.convert_shn else 'no'} | artist in album={'yes' if getattr(config, 'artist_in_album', True) else 'no'} | delete extra tags={'yes' if getattr(config, 'delete_extra_tags', False) else 'no'} | as-is artist name={'yes' if getattr(config, 'as_is_artist_name', False) else 'no'} | proper grammar={'yes' if getattr(config, 'proper_grammar', False) else 'no'} | deep audio check={'yes' if getattr(config, 'deep_audio_check', False) else 'no'} | debug={'yes' if config.debug else 'no'}")
    _emit(tag_emit, f"TLOHome: {config.TLOHome}")
    _emit(tag_emit, f"Tagging Path: {tagging_path}")

    groups = _groups_from_inventory_discovery(config, tagging_path)
    if not groups:
        _emit(tag_emit, "No folders with audio files were found.")
        return empty_tag_stats()

    _standalone_relationship_preflight(config, groups, artist_matcher)
    totals = empty_tag_stats()
    for idx, group in enumerate(groups, start=1):
        wait_if_paused(config)
        if is_cancel_requested():
            _emit(tag_emit, "Tagger cancelled.")
            break
        group["group_number"] = idx
        subtotal = _process_standalone_tagging_group(
            config, group, artist_matcher, emit=tag_emit
        )
        merge_tag_stats(totals, subtotal)

    emit_tag_fallback_summary(totals, tag_emit)
    emit_tag_problem_summary(config, tag_emit)
    _emit(tag_emit, f"Complete: folders={totals['groups']} tagged_files={totals['tagged']} skipped_folders={totals['skipped']} file_errors={totals['errors']}")
    return totals
