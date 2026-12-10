"""Portable resolved-show naming and legacy trading-evidence helpers.

Production rename callers use resolved_show_target, never the retired
source-identity comparison in safe_rename_target (historical tests only).
"""
from __future__ import annotations

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

import re
import unicodedata
from datetime import date as calendar_date

from tlo_constants import MONTHS, US_STATE_CODE_TO_NAME
from tlo_relationships import strip_classification_markers
from tlo_text_utils import compact_ws, split_trailing_parenthetical_groups, standard_ascii_text
from tlo_security import windows_reserved_folder_name

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
_NUMBER = re.compile(r"(?<!\d)\d+(?!\d)")
_FULL_DATE = re.compile(r"(?<!\d)(?:18|19|20)\d{2}-\d{2}-\d{2}(?!\d)")
_YEAR = re.compile(r"(?<!\d)(?:18|19|20)\d{2}(?!\d)")
_UNCERTAIN_DATE = re.compile(r"\b(?:xxxx|xx)(?:[-/.](?:xx|\d{2})){0,2}\b", re.I)
# Date words are allowed to disappear when a date is normalized to YYYY-MM-DD.
_GENERIC = frozenset("bad folder name original ready music directory unknown incoming temp staged raw source".split())
_DATE_MONTH_WORDS = frozenset(MONTHS)
# Only month words that truly participate in a recognised spelled-out date may
# disappear. In particular, never remove May from Brian May or New from New Riders.
_MONTH_WORD = "|".join(sorted((re.escape(m) for m in MONTHS), key=len, reverse=True))
_SPELLED_DATE = re.compile(
    rf"(?<!\w)(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?P<month_after>{_MONTH_WORD})\s*,?\s*\d{{4}}|"
    rf"(?P<month_before>{_MONTH_WORD})\s+\d{{1,2}}(?:st|nd|rd|th)?\s*,?\s*\d{{4}})(?!\w)", re.I)


def _fold_text(value: str) -> str:
    # This applies the *same* accent folding to both names without dropping
    # Cyrillic and other non-Latin identifiers that lack ASCII equivalents.
    value = value.translate(str.maketrans({
        "ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE",
        "ß": "ss", "ð": "d", "Ð": "D", "ł": "l", "Ł": "L",
    }))
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _date_months(source: str) -> set[str]:
    found: set[str] = set()
    for match in _SPELLED_DATE.finditer(source):
        word = match.group("month_after") or match.group("month_before")
        found.add(_fold_text(word).casefold())
    return found



def _words(value: str) -> set[str]:
    normalized = _fold_text(value)
    # Regional abbreviations W.V. / N.Y. retain identity as WV / NY.
    normalized = re.sub(r"\b(?:[A-Za-z]\.){2,}", lambda match: match.group().replace(".", ""), normalized)
    return {word.casefold() for word in _WORD.findall(normalized)}


def _normalize_verifiable_source_date(source: str, target: str) -> str:
    """Replace only a source date proven equivalent to the exact proposed ISO date.

    This allows explicit language/ordinal or two-digit-year date normalization,
    not arbitrary deletion of numeric trading IDs or non-date descriptors.
    """
    target_hit = _FULL_DATE.search(target)
    if not target_hit:
        return source
    iso = target_hit.group()
    year, month, day = (int(part) for part in iso.split("-"))

    # A complete source date is never rewritten by this helper: the existing
    # independent guard checks that it cannot change.
    if _FULL_DATE.search(source):
        return source

    # YY-MM-DD encodes an explicit calendar date only when the entire date
    # matches the normalized candidate, including its century.
    short_pattern = re.compile(r"(?<!\d)(\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
    for match in short_pattern.finditer(source):
        if (int(match.group(1)) == year % 100 and
                int(match.group(2)) == month and int(match.group(3)) == day):
            return source[:match.start()] + iso + source[match.end():]

    month_pattern = "|".join(sorted((re.escape(m) for m in MONTHS), key=len, reverse=True))
    # The source's accented month spelling is matched directly; only a date
    # with the same year/month/day as target may be normalized.
    spelled = re.compile(
        rf"(?<!\w)(?P<day>\d{{1,2}})(?:st|nd|rd|th|er)?\.?\s+"
        rf"(?P<month>{month_pattern})\s*,?\s*(?P<year>\d{{4}})(?!\w)", re.I,
    )
    for match in spelled.finditer(source):
        if (int(match.group('day')) == day and
                int(match.group('year')) == year and
                MONTHS.get(match.group('month').casefold()) == month):
            return source[:match.start()] + iso + source[match.end():]
    return source


# Explicit part/collision markers are governed by grouping and duplicate validation,
# not the ordinary recording-qualifier preservation rule.
_STRUCTURAL_SUFFIX = re.compile(
    r"\((?:(?:copy|alt|disc|cd|set)\s*\d+|one|two|three|four|five)\)", re.I
)


def _ordinary_suffixes_preserved(source: str, target: str) -> bool:
    """Keep every complete ordinary source group, in its original order.

    A set of words is insufficient: (late) can be lost even when "late"
    appears in the venue, and (AUD (Remaster)) is not two separate groups.
    Accept normal accent/quote/case folding, but do not weaken the existing
    identifier or copy/alt guards. Extra metadata-derived groups are allowed.
    """
    def key(group: str) -> str:
        return compact_ws(_fold_text(group)).casefold()

    required = (key(group) for group in split_trailing_parenthetical_groups(source)[1]
                if not _STRUCTURAL_SUFFIX.fullmatch(group))
    proposed = iter(key(group) for group in split_trailing_parenthetical_groups(target)[1])
    return all(any(item == needed for item in proposed) for needed in required)


# A narrowly defined trading-directory convention, not a generic extension
# remover. An alphanumeric alias must match an exact Artist DB entry.
# The compact dotted source/ordinary-format convention (e.g. aud.flac16)
# describes trading media, not performance identity. Do not strip arbitrary
# identifiers, recording notes, higher-resolution designators or parentheticals.
_PLAIN_MEDIA = r"(?:flac|shnf?|wav|mp3)"
_SOURCE_MEDIA = r"(?:aud|sbd|sdb|matrix|fm|soundboard|audience)"
_ORDINARY_MEDIA = r"(?:flac16|flac|shnf?|wav|mp3)"
_SHORTHAND_LEAF = re.compile(
    r"(?P<prefix>[A-Za-z][A-Za-z0-9]{0,3}?)"
    r"(?P<date>(?:[0-9]{4}|[0-9]{2})-[0-9]{2}-[0-9]{2})"
    rf"(?:\.(?P<tail>(?:{_SOURCE_MEDIA}\.)?{_ORDINARY_MEDIA}))?", re.I
)


_COMPACT_SOURCE_LEAF = re.compile(
    r"(?P<prefix>[A-Za-z][A-Za-z0-9]{0,5}?)(?P<date>\d{6})"
    r"[._-](?P<source>aud|sbd|mtx|matrix)(?:[._-](?P<mic>[A-Za-z][A-Za-z0-9]{0,7}))?"
    r"\.(?P<format>flac16|flac24|flac)", re.I)


def compact_source_leaf(source: str):
    core, _ = split_trailing_parenthetical_groups(source)
    return _COMPACT_SOURCE_LEAF.fullmatch(core.strip())


# Full artist/date plus an explicitly delimited venue.city,STATE.source...flac
# trading name. This explicit, non-parenthesized technical tail is extraneous
# to the compliant identity. Do not treat arbitrary periods in ordinary show
# names as separators or remove an unrecognized tail. Parentheticals remain
# independently protected.
_DOTTED_PLACE_TAIL = re.compile(
    r"(?P<venue>[^,()]+?)\.(?P<city>[^.,()]+),\s*(?P<region>[A-Z]{2})\."
    r"(?P<note>(?i:aud|sbd|sdb|mtx|matrix|fm|soundboard|audience)"
    r"(?:\.[A-Za-z0-9_-]{1,40}){0,8}\.(?i:flac(?:16|24)?(?:44|48|88|96|176|192)?))"
)


def dotted_source_place_leaf(source: str, artist: str, date: str):
    """Recognize only a full literal artist and exact calendar date."""
    if not artist or not _FULL_DATE.fullmatch(date):
        return None
    try:
        calendar_date.fromisoformat(date)
    except ValueError:
        return None
    core, _ = split_trailing_parenthetical_groups(source)
    prefix = re.match(re.escape(artist.strip()) + r"\s+" + re.escape(date) + r"\s+", core, re.I)
    match = _DOTTED_PLACE_TAIL.fullmatch(core[prefix.end():].strip()) if prefix else None
    if not match or match["region"] not in US_STATE_CODE_TO_NAME:
        return None
    if not match["venue"].strip() or not match["city"].strip():
        return None
    return match


def dotted_place_city(city: str, region: str) -> str:
    """The existing SF shortcut is unambiguous only with explicit California."""
    if city.strip().casefold() == "sf" and region == "CA":
        return "San Francisco"
    return city.strip()


def shorthand_artist_prefix(source: str) -> str:
    core, _ = split_trailing_parenthetical_groups(source)
    match = _SHORTHAND_LEAF.fullmatch(core.strip()) or compact_source_leaf(core)
    return match.group("prefix") if match else ""


def spaced_artist_prefix(source: str) -> str:
    """Return a literal leading artist before a complete, space-delimited date."""
    core, _ = split_trailing_parenthetical_groups(source)
    match = re.match(r"^(.+?)\s+(?:18|19|20)\d{2}-\d{2}-\d{2}(?=$|\s)", core.strip())
    return match[1] if match else ""


def _normalize_verified_trading_leaf(source: str, target: str, artist: str,
                                     date: str, verified_prefix: str) -> str:
    core, suffixes = split_trailing_parenthetical_groups(source)
    # An exact catalog alias before a space-delimited performance date is
    # equivalent to its master. Keep the remainder byte-for-byte in the
    # comparison; ordinary venue, number and parenthetical guards still apply.
    prefix = spaced_artist_prefix(source)
    if (prefix and verified_prefix and prefix.casefold() == verified_prefix.casefold()
            and artist and _FULL_DATE.fullmatch(date)
            and date in _FULL_DATE.findall(target)):
        tail = core[len(prefix):]
        if re.match(r"^\s+" + re.escape(date) + r"(?=$|\s)", tail):
            return compact_ws(" ".join([artist + tail, *suffixes]))
    compact = compact_source_leaf(core)
    if compact and verified_prefix:
        try:
            selected = calendar_date.fromisoformat(date)
        except ValueError:
            return source
        if (compact["prefix"].casefold() == verified_prefix.casefold()
                and compact["date"] == selected.strftime("%y%m%d")
                and date in _FULL_DATE.findall(target)):
            # Keep all source-qualified information (SBD/MG, etc.) protected;
            # normal 16-bit FLAC format is redundant, 24-bit must survive.
            note = compact_ws(" ".join([compact["source"], compact["mic"] or "",
                                        compact["format"] if compact["format"].casefold() == "flac24" else ""]))
            return compact_ws(" ".join([artist, date, f"({note})", *suffixes]))
    match = _SHORTHAND_LEAF.fullmatch(core.strip())
    if not match or not artist.strip() or not _FULL_DATE.fullmatch(date):
        return source
    try:
        selected_date = calendar_date.fromisoformat(date)
    except ValueError:
        return source
    if date not in _FULL_DATE.findall(target):
        return source
    if match.group("date") not in (date, selected_date.strftime("%y-%m-%d")):
        return source
    prefix = match.group("prefix")
    tail = match.group("tail") or ""
    if prefix.casefold() == verified_prefix.casefold():
        # The extraction pipeline established a unique Artist DB alias for
        # the selected artist; the resolved date matches the original leaf.
        # The entire tail has already matched the narrow technical grammar.
        artist_text = artist
    elif prefix.casefold() in _words(artist) and (
            not tail or re.fullmatch(_PLAIN_MEDIA, tail, re.I)):
        # Preserve the old literal-word exception for plain formats only.
        # An alphanumeric alias or richer technical tail requires DB proof.
        artist_text = prefix
    else:
        return source
    return compact_ws(" ".join([artist_text, date, *suffixes]))


def spaced_album_separator(show_name: str, artist: str, date: str) -> str:
    """Normalize only the separator following the resolved artist on undated shows."""
    if not artist or date:
        return show_name
    match = re.fullmatch(re.escape(artist.strip()) + r"\s*[-–—]\s*(.+)", show_name, re.IGNORECASE)
    return f"{artist.strip()} - {match.group(1)}" if match else show_name


def invalid_artist_placeholder(value: str) -> bool:
    """Unmatched structural artifacts; exact real Artist DB matches win upstream."""
    text = compact_ws(value).strip(" ._-").casefold()
    return bool(re.fullmatch(
        r"(?:\d{1,4}(?:[. _-]+(?:intro|outro|track\s*\d*))?|"
        r"(?:d(?:isc)?|cd|dvd|set)\s*\d+(?:[ ._-]*t(?:rack)?\s*\d+)?|"
        r"(?:track|t)\s*\d+|my recording|my torrents|album artist|tributes|benefits)", text))


def _collapse_repeated_iso_date(source: str, date: str) -> str:
    if not _FULL_DATE.fullmatch(date):
        return source
    # Collapse only identical adjacent calendar dates, not unrelated identifiers.
    return re.sub(rf"(?<!\d){re.escape(date)}(?:[ _,-]+{re.escape(date)})+(?!\d)", date, source)


def safe_rename_target(source_leaf: str, candidate_leaf: str, *, artist: str = "", date: str = "", verified_prefix: str = "", relationship_reclassification: bool = False, verified_setlist_artist: bool = False, verified_place_replacements: tuple[tuple[str, str], ...] = ()) -> tuple[str, str]:
    """Retired Build 777 comparison retained for historical evidence tests only.

    Return (accepted target, reason); empty target means do not rename.

    Except for exact case and lossless undated Artist/Album separator repairs,
    requires a positively identified artist and a date. The normalized candidate
    must retain all source identity words other than verified shorthand and
    date spelling; known years and meaningful recording qualifiers remain protected. A punctuation-only *removal* is not a reason
    to rename a previously compliant folder again.
    """
    source = str(source_leaf or "").strip()
    target = str(candidate_leaf or "").strip()
    if not source or not target:
        return "", "show identity or date is uncertain"
    # Exact identity with capitalization-only correction never discards data.
    if source.casefold() == target.casefold():
        return target, ""
    # A verified media-format placeholder may be replaced only when the
    # independently resolved artist is the new prefix and the entire album
    # tail (including dates, numbers and parentheticals) is unchanged.
    if verified_prefix.casefold() in {"flac", "shn", "wav", "mp3"} and artist.strip():
        old_album = re.fullmatch(re.escape(verified_prefix) + r"\s*[-–—]\s*(.+)", source, re.I)
        new_album = re.fullmatch(re.escape(artist.strip()) + r" - (.+)", target, re.I)
        if old_album and new_album and old_album[1].casefold() == new_album[1].casefold():
            return target, ""
    # Undated Artist - Album folders may undergo a lossless separator repair.
    # Match the resolved artist literally; leave every interior album dash,
    # recording qualifier, year and other identifying character untouched.
    if not date.strip() and artist.strip():
        prefix = re.escape(artist.strip())
        source_match = re.fullmatch(prefix + r"\s*[-–—]\s*(.+)", source, re.IGNORECASE)
        target_match = re.fullmatch(prefix + r" - (.+)", target, re.IGNORECASE)
        if source_match and target_match and source_match.group(1).casefold() == target_match.group(1).casefold():
            return target, ""
    # A complete, specifically resolved Show can be enough when old callers
    # supply a record without separate artist/date fields. A missing or partial
    # proposed date is not enough to authorize a destructive rename.
    has_complete_date = re.search(r"(?<!\d)(?:18|19|20)\d{2}-\d{2}-\d{2}(?!\d)", target)
    partial_refinement = False
    if verified_setlist_artist and date:
        old_partial = re.search(r"(?<!\w)(?:\d{4}|xxxx)-(?:\d{2}|xx)-(?:\d{2}|xx)(?!\w)", source, re.I)
        if old_partial and _UNCERTAIN_DATE.search(old_partial.group()) and re.fullmatch(r"\d{4}-(?:\d{2}|xx)-(?:\d{2}|xx)", date):
            partial_refinement = all(a == b or set(a.lower()) == {"x"} for a, b in zip(old_partial.group().split("-"), date.split("-"))) and old_partial.group() != date
    if (not date.strip() and not has_complete_date) or (date.strip() and _UNCERTAIN_DATE.search(date) and not partial_refinement):
        return "", "show identity or date is uncertain"
    if artist.strip() and not _words(artist).issubset(_words(target)):
        return "", "resolved artist missing from proposed name"
    # Recognize a *proved equivalent* human-readable source date.  The rest
    # of the source identity remains protected from deletion.
    identity_source = strip_classification_markers(source, include_parts=True) if relationship_reclassification else source
    comparable_source = _normalize_verified_trading_leaf(identity_source, target, artist, date, verified_prefix)
    if partial_refinement:
        comparable_source = comparable_source.replace(old_partial.group(), date, 1)
    comparable_source = _normalize_verifiable_source_date(comparable_source, target)
    comparable_source = _collapse_repeated_iso_date(comparable_source, date)
    if verified_setlist_artist and artist and date:
        # Replace a known placeholder before the exact date. No ordinary artist
        # or unrelated number is discarded, and place/suffix checks still run.
        hit = re.search(rf"(?<!\d){re.escape(date)}(?!\d)", comparable_source)
        if hit and invalid_artist_placeholder(comparable_source[:hit.start()]):
            comparable_source = artist + " " + comparable_source[hit.start():]

    if verified_setlist_artist and verified_place_replacements and date:
        hit = re.search(rf"(?<!\d){re.escape(date)}(?!\d)", comparable_source)
        if hit:
            head, tail = comparable_source[:hit.end()], comparable_source[hit.end():]
            core, suffixes = split_trailing_parenthetical_groups(tail)
            for old, new in verified_place_replacements:
                if old and new and not _NUMBER.search(old) and _words(new).issubset(_words(target)):
                    core = re.sub(rf"(?<!\w){re.escape(old)}(?!\w)", lambda _: new, core, count=1, flags=re.I)
            comparable_source = compact_ws(" ".join([head, core, *suffixes]))
    # These geographical terms are exact display equivalents. Only normalize
    # a trailing geographical field when the proposed target actually uses it.
    if re.search(r"(?i),\s*Netherlands(?:\s*\(|$)", target):
        comparable_source = re.sub(r"(?i)\bHolland\b(?=\s*(?:\(|$))", "Netherlands", comparable_source)
    if re.search(r"(?i)\btheater\b", target):
        comparable_source = re.sub(r"(?i)\btheatre\b", "Theater", comparable_source)
    if re.search(r"(?i)\btheatre\b", target):
        comparable_source = re.sub(r"(?i)\btheater\b", "Theatre", comparable_source)
    dotted = dotted_source_place_leaf(identity_source, artist, date)
    if dotted:
        # Only discard the recognized, explicitly delimited non-parenthesized
        # technical tail. Keep the original venue, city, state and all actual
        # source parentheticals subject to the ordinary identity guards.
        core, suffixes = split_trailing_parenthetical_groups(identity_source)
        head = core[:len(core) - len(dotted[0])].strip()
        city = dotted["city"].strip()
        canonical = dotted_place_city(city, dotted["region"])
        if re.search(rf"(?<!\w){re.escape(canonical)},\s*{dotted['region']}(?!\w)", target, re.I):
            city = canonical
        comparable_source = compact_ws(" ".join([
            head, dotted["venue"].strip(), city + ",", dotted["region"], *suffixes
        ]))
    # A year cannot disappear, and yyyy-xx-xx never replaces a known full date.
    source_years = set(_YEAR.findall(comparable_source))
    target_years = set(_YEAR.findall(target))
    if not source_years.issubset(target_years):
        return "", "known year would be lost"
    if _UNCERTAIN_DATE.search(target) and not _UNCERTAIN_DATE.search(source):
        return "", "proposed date is less specific"
    source_full_dates = set(_FULL_DATE.findall(comparable_source))
    target_full_dates = set(_FULL_DATE.findall(target))
    if source_full_dates and not source_full_dates.issubset(target_full_dates):
        return "", "known full date would change"
    # Preserve source identifiers (etree shnid, 24-96, recording numbers).
    # Permit 8 May -> 08 in a normalized date, but never simply discard a
    # numeric run or change a known yyyy-mm-dd date.
    from collections import Counter
    source_numbers = Counter(int(value) for value in _NUMBER.findall(comparable_source))
    target_numbers = Counter(int(value) for value in _NUMBER.findall(target))
    if source_numbers - target_numbers:
        return "", "numeric show or source identifier would be lost"
    missing = (_words(comparable_source) - _date_months(comparable_source) - _GENERIC) - _words(target)
    if missing:
        return "", "source identifying text would be lost: " + ", ".join(sorted(missing))
    if not _ordinary_suffixes_preserved(identity_source, target):
        return "", "trailing recording parenthetical would be lost or altered"
    # Case changes remain permitted. Prevent losing commas/other punctuation
    # alone, which otherwise causes run-two rename churn.
    if source != target and re.sub(r"[,;]", "", source) == re.sub(r"[,;]", "", target):
        return "", "punctuation-only reduction"
    return target, ""


INVALID_FOLDER_CHARS_RE = re.compile(r'[<>:"/\\|?*]+')


def safe_compliant_folder_name(show_name: str, fallback: str = "TLO Show") -> str:
    fallback_ascii = standard_ascii_text(fallback, fallback="TLO Show") or "TLO Show"
    value = standard_ascii_text(show_name, fallback=fallback_ascii)
    value = INVALID_FOLDER_CHARS_RE.sub(" ", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    if windows_reserved_folder_name(value):
        value = f"{value} - TLO"
    return value or fallback_ascii or "TLO Show"




def _record_value(record, key):
    return record.get(key, "") if isinstance(record, dict) else getattr(record, key, "")


def resolved_show_target(record, source_leaf="") -> tuple[str, str]:
    """Project the already resolved Show onto a portable directory leaf.

    No source-word/date/number comparisons, lookups or confidence scoring.
    Source terminal annotations are retained; relationship markers are owned
    by relationship preflight, not inferred from the old filename.
    """
    name = compact_ws(_record_value(record, "show_name"))
    if not name:
        return "", "show unidentified"
    artist = compact_ws(_record_value(record, "artist"))
    date = compact_ws(_record_value(record, "date"))
    name = spaced_album_separator(name, artist, date)
    core, groups = split_trailing_parenthetical_groups(name)
    # A field/name inconsistency is not a valid resolved show. Do not attempt
    # to repair it by reading the old folder's identity.
    if artist and date:
        # The record may already contain the portable spelling from an earlier
        # projection (e.g. AC/DC -> AC DC). Compare that same representation,
        # not a different identity or any evidence from the old folder.
        portable_core = safe_compliant_folder_name(core).casefold()
        portable_artist = safe_compliant_folder_name(artist).casefold()
        if not (core.casefold() == artist.casefold() or core.casefold().startswith(artist.casefold() + " ")
                or portable_core == portable_artist or portable_core.startswith(portable_artist + " ")):
            return "", "resolved Show does not start with its resolved artist"
    source = strip_classification_markers(source_leaf, include_parts=True)
    suffixes = list(split_trailing_parenthetical_groups(source)[1])
    for item in (*groups, *split_trailing_parenthetical_groups(_record_value(record, "parentheticals"))[1]):
        if item.casefold() not in {part.casefold() for part in suffixes}:
            suffixes.append(item)
    name = compact_ws(" ".join([core, *suffixes]))
    if not standard_ascii_text(name):
        return "", "resolved Show cannot be represented by the ASCII naming policy"
    if not INVALID_FOLDER_CHARS_RE.sub(" ", standard_ascii_text(name)).strip(" ."):
        return "", "resolved Show has no usable folder characters"
    target = safe_compliant_folder_name(name)
    return target, ""


def commit_resolved_show_name(record, target):
    """Keep the committed Show, annotation field and physical leaf identical."""
    suffix = " ".join(split_trailing_parenthetical_groups(target)[1])
    if isinstance(record, dict):
        record.update(show_name=target, parentheticals=suffix)
    else:
        record.show_name = target
        record.parentheticals = suffix
