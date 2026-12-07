"""Load literal event vocabulary from a user-owned file; no compiled-in list."""
from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

from dataclasses import dataclass
import logging
from pathlib import Path
import re

from tlo_text_utils import compact_ws

EVENTS_FILENAME = "events.txt"
_SECTIONS = (
    "Triggers", "Named Events", "Exclusions", "Weak Triggers",
    "Short Title Triggers", "Dedication Prefixes", "Generic Words",
)
_MAX_BYTES = 256 * 1024
_MAX_ENTRIES = 4096


@dataclass(frozen=True)
class EventVocabulary:
    triggers: re.Pattern[str]
    named: re.Pattern[str]
    exclusions: re.Pattern[str]
    weak: re.Pattern[str]
    short_title: re.Pattern[str]
    dedication: re.Pattern[str]
    generic: frozenset[str]

    def allows_title(self, title: str) -> bool:
        """Lexical gate for separately corroborated tribute-event proposals."""
        return bool((self.triggers.search(title) or self.named.search(title))
                    and not self.exclusions.search(title) and not self.dedication.search(title))


def _pattern(terms, *, prefix=False):
    if not terms:
        return re.compile(r"(?!)")
    # Literal text (including punctuation), sorted longest-first, never user regex.
    alternatives = "|".join(re.escape(term) for term in sorted(terms, key=lambda term: (-len(term), term)))
    return re.compile((r"^\s*" if prefix else r"(?<!\w)") + "(?:" + alternatives + r")(?!\w)", re.IGNORECASE)


def parse_event_vocabulary(text: str) -> EventVocabulary:
    sections = {}
    current = None
    canonical = {name.casefold(): name for name in _SECTIONS}
    count = 0
    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            match = re.fullmatch(r"\[([^\[\]]+)\]", line)
            current = canonical.get(match[1].strip().casefold()) if match else None
            if current is None or current in sections:
                raise ValueError(f"line {number}: unknown, malformed or repeated section: {line}")
            sections[current] = set()
            continue
        if current is None:
            raise ValueError(f"line {number}: entry before a section")
        if len(line) > 120 or any(ord(char) < 32 and char != "\t" for char in line) or not any(char.isalnum() for char in line):
            raise ValueError(f"line {number}: invalid event vocabulary entry")
        term = compact_ws(line).casefold()
        if current == "Generic Words" and not re.fullmatch(r"\w+", term):
            raise ValueError(f"line {number}: Generic Words requires one word per line")
        sections[current].add(term)
        count += 1
        if count > _MAX_ENTRIES:
            raise ValueError("too many event vocabulary entries")
    missing = set(_SECTIONS) - sections.keys()
    if missing:
        raise ValueError("missing section(s): " + ", ".join(sorted(missing)))
    return EventVocabulary(
        _pattern(sections["Triggers"]), _pattern(sections["Named Events"]),
        _pattern(sections["Exclusions"]), _pattern(sections["Weak Triggers"]),
        _pattern(sections["Short Title Triggers"]), _pattern(sections["Dedication Prefixes"], prefix=True),
        frozenset(sections["Generic Words"]),
    )


def read_event_bytes(path: Path) -> bytes:
    with path.open("rb") as handle:
        data = handle.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("event vocabulary exceeds 256 KiB")
    return data


EMPTY_EVENT_VOCABULARY = parse_event_vocabulary("\n".join(f"[{name}]" for name in _SECTIONS))


def load_event_vocabulary(path: Path) -> EventVocabulary:
    return parse_event_vocabulary(read_event_bytes(path).decode("utf-8-sig"))


def refresh_event_vocabulary(config) -> EventVocabulary:
    """Read the authoritative managed reference once per operation; never write it."""
    if config is None:
        return EMPTY_EVENT_VOCABULARY
    config.event_vocabulary_warning = ""
    home = getattr(config, "TLOHome", "")
    result = EMPTY_EVENT_VOCABULARY
    if home:
        path = Path(home) / "TLO_DBs" / EVENTS_FILENAME
        try:
            result = load_event_vocabulary(path)
        except (OSError, UnicodeError, ValueError) as exc:
            message = f"Event vocabulary {path}: {exc}; new event recognition disabled"
            logging.getLogger(__name__).warning(message)
            config.event_vocabulary_warning = message
    config.event_vocabulary = result
    return result


def event_vocabulary_for_config(config) -> EventVocabulary:
    """Reuse a run's snapshot, including previews and multiprocessing workers."""
    existing = getattr(config, "event_vocabulary", None)
    return existing if existing is not None else refresh_event_vocabulary(config)
