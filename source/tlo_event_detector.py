"""Read-only event evidence, deliberately downstream of metadata resolution.

No database access, artist selection, geographic inference, or folder writes.
A weak/ambiguous residual is never an automatic event.
"""
from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

from dataclasses import dataclass
import re
import unicodedata

from tlo_setlist_metadata_lookup import (
    is_setlist_metadata_scan_boundary, looks_like_sentence_prose_line,
    explicit_metadata_match,
)
from tlo_text_utils import compact_ws, read_text_file_sample, standard_ascii_text
from tlo_recording_position import is_recording_position

# Strong signals from preview v5. Weak generic live/concert/night/session
# words are not sufficient to identify an event. Tours are explicit vetoes.
TRIGGER = re.compile(
    r"\b(?:festival(?:s)?|fest|festiva|jamboree|benefits?(?: concert)?|"
    r"tributes?(?: concert)?|birthday (?:bash|jam)|legacy celebration|celebrating|celebration(?: of life)?|battle of the bands|"
    r"fundraiser|fund raiser|telethon|showcase|convention|conference|symposium|"
    r"anniversary|memorial|concert for|in memory of|in hono[u]?r of)\b", re.I)
NAMED = re.compile(
    r"\b(?:Bridge School Benefit|Woodstock|Live Aid|Farm Aid|Live 8|"
    r"Concert for Bangladesh|The Last Waltz|Monsters of Rock|Lollapalooza|"
    r"Bonnaroo|Coachella)\b", re.I)
WEAK = re.compile(r"\b(?:tributes?|anniversary|memorial|showcase|convention|conference|symposium)\b", re.I)
DEDICATION = re.compile(r"^\s*in (?:memory|hono[u]?r) of\b", re.I)
TOUR = re.compile(r"\b(?:tour|tours|touring)\b", re.I)
NON_EVENT = re.compile(
    r"\b(?:concert halls?|festival (?:hall|theatre|theater|grounds|site|stage)|"
    r"memorial (?:gym(?:nasium)?|hall|auditorium|stadium|arena|park|theatre|"
    r"theater|field|cent[er]+|centre|coliseum)|tribute band|live album|"
    r"war memorial|convention (?:hall|cent(?:er|re))|festival pier|memorial coliseum)\b", re.I)
TECH = re.compile(
    r"\b(?:aud|sbd|mtx|matrix|soundboard|audience|flac\d*|shn|wav|mp3|"
    r"source|lineage|transfer|taper|microphones?|mk\s*\d+|\d{2}\s*[-/]\s*44\.1|"
    r"\d{2}\s*bit)\b|(?:>|->|=>)", re.I)
STOP = re.compile(
    r"^\s*(?:source|transfer|lineage|tracking|mastering|recorded by|taped by|"
    r"notes?|equipment|checksums?|fingerprints?|performers|line[- ]?up|"
    r"setlist|tracklist|tracks)\s*(?::|=|$)", re.I)
EXPLICIT = re.compile(r"^\s*(?:event|festival|event info)\s*[:=]\s*(.+)$", re.I)
GENERIC = set("annual yearly first second third music musical live show concert "
              "concerts festival festivals fest festiva benefit benefits tribute tributes anniversary "
              "memorial event fundraiser telethon showcase conference convention "
              "symposium jamboree birthday bash celebration life of the a an for "
              "in honor honour memory battle bands".split())


@dataclass(frozen=True)
class ResolvedShow:
    artist: str
    date: str
    venue: str
    location: str


@dataclass(frozen=True)
class EventEvidence:
    value: str
    source: str
    confidence: int
    raw: str


@dataclass(frozen=True)
class EventDecision:
    candidate: str = ""
    evidence: tuple[EventEvidence, ...] = ()
    ambiguous: bool = False
    existing: str = ""  # independently bounded folder evidence


@dataclass(frozen=True)
class TributeContext:
    performer: str
    event: str
    honoree: str


_TRIBUTE_TITLE = re.compile(r"(?i)^(?:(?:an? |all[- ]star )?tribute to |celebrating |celebration of |for )(.+)$")
_NAMED_TRIBUTE_ACT = re.compile(r"(?i)^(.+?)\s*[:–—-]\s*(tribute to .+)$")
_FEATURED_TRIBUTE_ACT = re.compile(r"(?i)^(tribute to .+?)\s+(?:featuring|feat\.?)\s+(.+)$")
_LINEUP_ENTRY = re.compile(r"(?i)^\S[^:]{1,80}\s+[-–—:]\s*(?:vocals?|guitars?|bass|drums?|piano|keyboards?|sax(?:ophone)?|trumpet|banjo|fiddle|percussion)\b")


def tribute_context(path: str) -> TributeContext | None:
    """Read a bounded event title and explicitly credited performer.

    A named act or a credible multi-person lineup is positive evidence; an
    honoree alone never becomes the performer. The inventory caller must
    independently validate the date and place before applying this result.
    """
    lines = []
    for raw in read_text_file_sample(path).splitlines():
        line = compact_ws(raw.strip(" \t*#~=\""))
        if not line:
            continue
        if is_setlist_metadata_scan_boundary(line) or STOP.match(line):
            break
        lines.append(line)
        if len(lines) >= 18:
            break
    for index, line in enumerate(lines[:4]):
        if TOUR.search(line) or TECH.search(line):
            continue
        # A title can be followed by an unmistakable full year-first date.
        line = re.split(r"\s+[-–—]\s+(?:(?:19|20)\d{2}[- /.]\d{1,2}[- /.]\d{1,2})\b", line, maxsplit=1)[0]
        named = _NAMED_TRIBUTE_ACT.fullmatch(line)
        featured = _FEATURED_TRIBUTE_ACT.fullmatch(line)
        if named:
            performer, event = named.groups()
        elif featured:
            event, performer = featured.groups()
        else:
            event = line
            performer = ""
        match = _TRIBUTE_TITLE.fullmatch(event)
        if not match:
            continue
        honoree = match.group(1).strip(" ,;-")
        if not honoree or len(event) > 100 or looks_like_sentence_prose_line(event):
            continue
        if performer:
            if (len(performer) > 80 or looks_like_sentence_prose_line(performer)
                    or TECH.search(performer) or is_recording_position(performer)):
                continue
        elif sum(bool(_LINEUP_ENTRY.match(v)) for v in lines[index+1:]) >= 2:
            performer = "Various Artists"
        elif index and len(lines[index-1].split(",")) >= 3 and not TECH.search(lines[index-1]):
            # A separate comma-listed lineup before the tribute title.
            performer = "Various Artists"
        return TributeContext(performer, event, honoree)
    return None


def _key(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def _contains(text: str, value: str) -> bool:
    return bool(value and f" {_key(value)} " in f" {_key(text)} ")


def event_component(event: str, *existing: str) -> str:
    """Avoid repeating an event already present in the resolved show."""
    return "" if not event or any(_contains(value, event) for value in existing) else event


def _remove_field(text: str, field: str) -> str:
    if not field:
        return text
    pattern = r"(?<!\w)" + r"[\s,]+".join(re.escape(word) for word in re.split(r"[\s,]+", field)) + r"(?!\w)"
    return re.sub(pattern, " | ", text, flags=re.I)


def _candidate(raw: str, show: ResolvedShow, *, explicit: bool = False, bounded: bool = False) -> str:
    value = compact_ws(raw.strip(" \t*#~=\"'|;,-"))
    if not value or len(value) > 100 or len(value.split()) > 14:
        return ""
    if DEDICATION.search(value) or TOUR.search(value) or NON_EVENT.search(value) or TECH.search(value) or is_recording_position(value):
        return ""
    if value.startswith("@") or re.search(r"\b(?:gymnasium|gym|amphitheat[er]+|"
                                           r"auditorium|stadium|arena|theatre|theater)\b", value, re.I):
        return ""
    if re.search(r"[<>:\\/|?*\x00-\x1f]", value):
        return ""
    if any(_key(value).removeprefix("the ") == _key(field).removeprefix("the ") for field in (show.artist, show.location, show.date)) or (
            show.location and _contains(show.location, value)):
        return ""
    if (show.venue and _contains(value, show.venue) and _key(value) != _key(show.venue)):
        return ""
    if show.location and _contains(value, show.location):
        return ""
    if show.artist and _key(value).startswith(_key(show.artist) + " ") and re.search(r"\s[-–—]\s", value):
        return ""
    if not explicit and not bounded and (
            WEAK.search(value) or len(_key(value).split()) == 1
            or (re.search(r"\bbenefit\b", value, re.I) and len(_key(value).split()) <= 2 and not NAMED.search(value))):
        return ""
    if not (TRIGGER.search(value) or NAMED.search(value)):
        return ""
    if not NAMED.search(value) and not any(w not in GENERIC and not w.isdigit()
                                          and not re.fullmatch(r"\d+(?:st|nd|rd|th)", w)
                                          for w in _key(value).split()):
        return ""
    if not explicit and looks_like_sentence_prose_line(value):
        return ""
    # The ASCII output contract must not silently discard meaningful letters.
    # Accented Latin letters may be folded; other scripts require review.
    if any(c.isalpha() and ord(c) > 127 and ("LATIN" not in unicodedata.name(c, "") or not standard_ascii_text(c)) for c in value):
        return ""
    folded = standard_ascii_text(value)
    if not folded or not (TRIGGER.search(folded) or NAMED.search(folded)):
        return ""
    if not NAMED.search(folded) and not any(w not in GENERIC and not w.isdigit()
            and not re.fullmatch(r"\d+(?:st|nd|rd|th)", w) for w in _key(folded).split()):
        return ""
    return folded


def _folder_candidates(folder: str, show: ResolvedShow) -> list[EventEvidence]:
    # Require the resolved date to bound the leaf. Never scan unrelated parents.
    date_match = re.search(r"(?<!\d)" + re.escape(show.date) + r"(?!\d)", folder)
    if not date_match:
        return []
    tail = folder[date_match.end():]
    # Keep parentheses separate, never concatenate around technical notes.
    parts = []
    start = depth = 0
    for index, char in enumerate(tail):
        if char == "(":
            if depth == 0:
                parts.append(tail[start:index])
                start = index
            depth += 1
        elif char == ")":
            if depth == 0:
                return []
            depth -= 1
            if depth == 0:
                parts.append(tail[start:index + 1])
                start = index + 1
    if depth == 0:
        parts.append(tail[start:])
    results = []
    # Residual text outside parentheses is eligible only when both resolved
    # place fields are visibly present and can be subtracted. Do not promote
    # text from a mismatching path spelling or an unrelated venue.
    outside = " ".join(part for part in parts if not part.startswith("("))
    bounded = bool(show.venue and show.location
                   and _remove_field(outside, show.venue) != outside
                   and _remove_field(outside, show.location) != outside)
    for part in parts:
        if not part or "(" in part[1:-1] or ")" in part[1:-1]:
            continue
        if part.startswith("(") and part.endswith(")"):
            segments = [part[1:-1]]
        else:
            if not bounded:
                continue
            # Remove known geography only by exact literal boundaries.
            residual = _remove_field(part, show.location)
            residual = _remove_field(residual, show.venue)
            residual = re.sub(r"(?i)\b(?:aud|sbd|mtx|matrix|flac\d*|shn)\s*$", "", residual)
            # Only our field-removal sentinel is a boundary. Punctuation inside
            # a real event title must round-trip without fragmenting it.
            segments = residual.split("|")
        for segment in segments:
            value = _candidate(segment, show, bounded=True)
            if value:
                results.append(EventEvidence(value, "folder:bounded-residue", 90, part))
    return results


def _setlist_candidates(path: str, show: ResolvedShow, folder_keys: set[str]) -> list[EventEvidence]:
    if not path:
        return []
    results = []
    count = 0
    place_seen = set()
    header_closed = False
    date_seen = False
    text = read_text_file_sample(path)
    lines = text.splitlines()
    if len(text) == 20000 and not text.endswith(("\n", "\r")):
        lines = lines[:-1]
    for line_no, raw_line in enumerate(lines, 1):
        line = compact_ws(raw_line.strip("\ufeff"))
        if not line:
            if date_seen or place_seen == {"venue", "location"}:
                header_closed = True
            continue
        if STOP.match(line) or is_setlist_metadata_scan_boundary(line):
            break
        count += 1
        if count > 12:
            break
        # A different explicit/standalone complete date rejects this file.
        date_line = re.fullmatch(r"(?i)(?:date\s*[:=]\s*)?(\d{4}-\d{2}-\d{2})", line)
        if date_line:
            if date_line.group(1) != show.date:
                return []
            date_seen = True
        for field in ("venue", "location"):
            if _contains(line, getattr(show, field)):
                place_seen.add(field)
        explicit = EXPLICIT.match(line)
        if header_closed and not explicit:
            if date_line or explicit_metadata_match(line) or any(_key(line) == _key(field) for field in (show.artist, show.venue, show.location) if field):
                continue
            break
        if not explicit and explicit_metadata_match(line):
            continue
        # Unlabelled lines must be standalone event titles, not metadata
        # fragments, track notes, tour names, or recording annotations.
        raw = explicit.group(1) if explicit else line
        if explicit:
            # A separately resolved place suffix may accompany an event label.
            # Only strip exact, comma-delimited resolved fields.
            for field in (show.location, show.venue):
                if field:
                    raw = re.sub(r",\s*" + re.escape(field) + r"\s*$", "", raw, flags=re.I)
        elif place_seen == {"venue", "location"} and not any(_contains(line, field) for field in (show.venue, show.location)):
            # Unlabelled text after the complete heading can be a song even
            # without a blank line. Require independent folder corroboration.
            if _key(raw) not in folder_keys:
                break
        if not explicit and ("," in raw or "(" in raw or ")" in raw or
                             re.search(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", raw)):
            continue
        value = _candidate(raw, show, explicit=bool(explicit), bounded=_key(raw) in folder_keys)
        if value:
            results.append(EventEvidence(value, f"setlist:{path}:{line_no}",
                                         95 if explicit else 85, raw_line))
    return results


def detect_event(show: ResolvedShow, *, folder: str = "", setlist_files: tuple[str, ...] = ()) -> EventDecision:
    """Return evidence only. The caller owns conflict handling and naming."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", show.date):
        return EventDecision()
    candidates = _folder_candidates(folder, show)
    folder_keys = {_key(item.value) for item in candidates}
    folder_existing = candidates[0].value if len(folder_keys) == 1 else ""
    for path in dict.fromkeys(setlist_files):
        candidates.extend(_setlist_candidates(path, show, folder_keys))
    # A true festival may itself be the resolved venue. It is not an
    # independent competing proposal and must not block a separate event.
    existing = _candidate(show.venue, show, bounded=True)
    if existing and (not candidates or _key(existing) in {_key(item.value) for item in candidates}):
        candidates.append(EventEvidence(existing, "resolved-venue", 90, show.venue))
    groups: dict[str, list[EventEvidence]] = {}
    for item in candidates:
        groups.setdefault(_key(item.value), []).append(item)
    evidence = tuple(candidates)
    if len(groups) > 1:
        return EventDecision(evidence=evidence, ambiguous=True, existing=folder_existing)
    if not groups:
        return EventDecision()
    best = max(candidates, key=lambda item: item.confidence)
    return EventDecision(best.value, evidence, existing=folder_existing)
