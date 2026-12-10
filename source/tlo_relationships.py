"""Read-only recording relationship primitives and deterministic classification.

A filename suffix is a presentation of evidence, never evidence of duplication.
Transfer verification and deletion safety deliberately remain separate.
"""
from __future__ import annotations

import os
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from hashlib import sha256

from tlo_media_rules import has_media_extension
from tlo_path_policy import is_tlo_work_directory
from tlo_text_utils import compact_ws, split_trailing_parenthetical_groups
from tlo_version import VERSION as _TLO_CANONICAL_VERSION

__version__ = _TLO_CANONICAL_VERSION

RELATIONSHIP_FIELDS = ("relationship_family", "relationship_base", "relationship_kind",
                       "relationship_suffix", "relationship_reason", "recording_id",
                       "relationship_part")

_LEGACY = re.compile(r"\(\s*(copy|alt|dup)\s*([0-9]*)\s*\)", re.I)
_PART = re.compile(r"\(\s*p([0-9]+)\s*\)", re.I)
_PART_HINT = re.compile(r"(?i)(?:^|[\s(._-])(?:cd|disc|disk|set|part|tape|side)\s*[-_. ]*(\d{1,3}|one|two|three|four|a|b)(?=$|[\s)_.-])")
_TIME_HINT = re.compile(r"(?i)\b(early|late|afternoon|evening|matinee)\b")
_SOURCE_HINT = re.compile(r"(?i)\b(aud|audience|sbd|soundboard|matrix|mtx|fm|remaster(?:ed)?|transfer|mastering|mic(?:s|rophones?)?)\b")
_NUM = re.compile(r"(?i)^(?:d\d+|s\d+|cd\d+)?[._ -]*t?(\d{1,3})\b")


def split_classification_markers(value: str, *, include_parts: bool = False) -> tuple[str, tuple[str, ...]]:
    """Strip only complete, top-level classification groups, anywhere in text.

    A nested group inside a recording note and an incomplete group are never
    removed. The returned spelling of each marker is available for auditing.
    """
    text = str(value or "")
    stack, start, cursor = [], 0, 0
    kept, markers = [], []
    pairs = {')': '(', ']': '['}
    for end, character in enumerate(text):
        if character in ('(', '['):
            if not stack:
                start = end
            stack.append(character)
        elif character in pairs and stack:
            if stack[-1] != pairs[character]:
                # Do not remove ambiguous or malformed annotation text.
                continue
            stack.pop()
            if not stack:
                group = text[start:end + 1]
                if _LEGACY.fullmatch(group) or (include_parts and _PART.fullmatch(group)):
                    kept.append(text[cursor:start])
                    kept.append(" ")
                    cursor = end + 1
                    markers.append(group)
    kept.append(text[cursor:])
    return compact_ws("".join(kept)), tuple(markers)


def strip_classification_markers(value: str, *, include_parts: bool = False) -> str:
    return split_classification_markers(value, include_parts=include_parts)[0]


def physical_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def same_physical_folder(left: str, right: str) -> bool:
    if not left or not right:
        return False
    try:
        return os.path.samefile(left, right)
    except OSError:
        return physical_key(left) == physical_key(right)


def flac_manifest(root: str) -> tuple[tuple[str, int, int], ...] | None:
    """Nonempty multiset of exact (basename, size, multiplicity); fail closed.

    Non-FLAC media, symlinks, zero-byte audio or traversal/stat errors make
    the recording ineligible for automatic copy classification. Ancillary
    regular files and directory structure do not affect the FLAC identity.
    """
    if not root or not os.path.isdir(root) or os.path.islink(root):
        return None
    counts: Counter[tuple[str, int]] = Counter()
    stack = [root]
    try:
        while stack:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        return None
                    if entry.is_dir(follow_symlinks=False):
                        if not is_tlo_work_directory(entry.name) and not entry.name.casefold().endswith("-ignoredir"):
                            stack.append(entry.path)
                        continue
                    if entry.name.casefold().endswith(".flac"):
                        if not entry.is_file(follow_symlinks=False):
                            return None
                        size = entry.stat(follow_symlinks=False).st_size
                        if size <= 0:
                            return None
                        counts[(entry.name, size)] += 1
                    elif has_media_extension(entry.name):
                        return None
    except OSError:
        return None
    return tuple(sorted((name, size, count) for (name, size), count in counts.items())) or None


def flac_recordings_match(left: str, right: str) -> bool:
    if same_physical_folder(left, right):
        return False
    first = flac_manifest(left)
    return first is not None and first == flac_manifest(right)


def _value(record, key: str) -> str:
    return str((record.get(key, "") if isinstance(record, dict) else getattr(record, key, "")) or "")


def _assign(record, key, value):
    if isinstance(record, dict):
        record[key] = value
    else:
        setattr(record, key, value)


def _path(record) -> str:
    return _value(record, "main_dir_path")


def _within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([physical_key(path), physical_key(root)]) == physical_key(root)
    except ValueError:
        return False


def _date_key(value: str) -> str:
    try:
        return value if date.fromisoformat(value).isoformat() == value else ""
    except ValueError:
        return ""


def _id(*values: str) -> str:
    return sha256("\0".join(values).encode("utf-8", "surrogatepass")).hexdigest()[:24]


def _kind_hints(record) -> tuple[str, int]:
    # Prefer explicit folder/qualifier text, not arbitrary track titles.
    leaf = os.path.basename(_path(record))
    after_date = leaf.split(_value(record,"date"), 1)[-1] if _value(record,"date") else leaf
    # Remove resolved place tokens only from the folder-derived text. Explicit
    # trailing groups remain independent evidence; venue words aren't hints.
    for place in (_value(record, "venue"), _value(record, "location")):
        words = re.findall(r"[^\W_]+", place)
        if words:
            pattern = r"(?<!\w)" + r"[\W_]+".join(map(re.escape, words)) + r"(?!\w)"
            after_date = re.sub(pattern, " ", after_date, count=1, flags=re.I)
    qualifier = _value(record, "qualifier")
    if qualifier and _comparison_key(qualifier) in _comparison_key(
            _value(record, "venue") + " " + _value(record, "location")):
        qualifier = ""
    view = compact_ws(" ".join([after_date, qualifier, _value(record, "parentheticals")]))
    timing = next(iter(reversed(list(_TIME_HINT.finditer(view)))), None)
    part = next(iter(reversed(list(_PART_HINT.finditer(view)))), None)
    if part:
        token = part[1].casefold()
        number = int(token) if token.isdigit() else {"one":1,"two":2,"three":3,"four":4,"a":1,"b":2}.get(token, 0)
    else:
        number = 0
        _, groups = split_trailing_parenthetical_groups(leaf)
        for group in groups:
            match = _PART.fullmatch(group)
            if match:
                number = int(match[1])
    return timing[1].casefold() if timing else "", number


def _core(record) -> str:
    name = split_trailing_parenthetical_groups(strip_classification_markers(_value(record, "show_name"), include_parts=True))[0]
    # Only the master drops explicit part/time suffixes; the child keeps them.
    name = re.sub(r"(?i)\s+(?:early|late|afternoon|evening|matinee)(?:\s+show)?$", "", name)
    return compact_ws(re.sub(r"(?i)\s+(?:cd|disc|disk|set|part|tape|side)\s*[-_. ]*(?:\d{1,3}|one|two|three|four|a|b)$", "", name))


def read_record_titles(record, group):
    """Use recording-local setlists, otherwise complete FLAC filename titles."""
    from tlo_tag_lib import parse_setlist_tracks, track_title_from_audio_filename
    root = _path(record)
    paths = [getattr(record, "setlist_file", "")] if not isinstance(record, dict) else [record.get("setlist_file", "")]
    for candidate in paths:
        if candidate and _within(candidate, root):
            titles = [str(track.get("title", "")) for track in parse_setlist_tracks(candidate)]
            if len(titles) >= 2:
                return titles
    manifest = flac_manifest(root)
    if manifest:
        return [track_title_from_audio_filename(name) for name, _size, count in manifest for _ in range(count)]
    return []


def _comparison_key(text):
    return compact_ws("".join(c if c.isalnum() else " " for c in unicodedata.normalize("NFKC", text).casefold()))


def _titles(record, group, reader) -> tuple[str, ...]:
    if reader:
        try:
            titles = tuple(_comparison_key(str(item)) for item in reader(record, group))
            titles = tuple(t for t in titles if t and not re.fullmatch(r"(?:track|song|unknown|untitled|intro|outro|tuning|banter)\s*\d*", t))
            if len(titles) >= 2:
                return titles
        except (OSError, ValueError):
            pass
    return ()


def _same_titles(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    if min(len(left),len(right)) < 2:
        return False
    overlap = len(set(left)&set(right))
    ratio = SequenceMatcher(None, left, right, autojunk=False).ratio()
    return (ratio >= .75 and overlap >= min(3,len(left),len(right)))


def _nonoverlap(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    return min(len(left),len(right)) >= 2 and not (set(left)&set(right))


def _venue_key(value: str) -> str:
    value = re.sub(r"^the ", "", _comparison_key(split_trailing_parenthetical_groups(value)[0]))
    return re.sub(r"\b(theatre|centre)\b", lambda m: {"theatre": "theater", "centre": "center"}[m.group()], value)


def _similar_venue(left: str, right: str) -> bool:
    a, b = _venue_key(left), _venue_key(right)
    if not a or not b:
        return False
    if a == b:
        return True
    aw,bw = a.split(),b.split()
    if min(len(aw),len(bw)) == 1:
        # Narrow abbreviation match, not arbitrary substring matching.
        if len(aw) == 1 and len(bw) >= 3 and a == "".join(w[0] for w in bw):
            return True
        if len(bw) == 1 and len(aw) >= 3 and b == "".join(w[0] for w in aw):
            return True
    return min(len(a),len(b)) >= 8 and SequenceMatcher(None,a,b,autojunk=False).ratio() >= .88


@dataclass
class _Item:
    record: object
    group: dict
    manifest: tuple | None
    timing: str
    part: int
    titles: tuple[str, ...]
    path: str

    @property
    def rank(self):
        _, markers = split_classification_markers(os.path.basename(self.path), include_parts=True)
        # Prefer the prior primary (including an existing numbered part), then
        # another recording, then a known copy. Never flip primary/alternate
        # solely because "(alt1)" sorts before "(p01)" in some folder names.
        old_rank = 2 if any(re.match(r"\(\s*(?:copy|dup)", m, re.I) for m in markers) else (
            1 if any(_LEGACY.fullmatch(m) for m in markers) else 0)
        return old_rank, self.path.casefold(), self.path


def _location_conflicts(a: _Item, b: _Item) -> bool:
    left, right = (_venue_key(_value(x.record,"location")) for x in (a,b))
    # Parser canonical location is preferred. For identical spelling apart
    # from punctuation normalized_compare_value already agrees.
    return bool(left and right and not _similar_venue(left, right))


def _same_performance(a: _Item, b: _Item, *, allow_timing=False) -> bool:
    if not allow_timing and a.timing and b.timing and a.timing != b.timing:
        return False
    if a.manifest is not None and a.manifest == b.manifest:
        return True
    if _location_conflicts(a,b):
        return False
    av,bv = (_value(x.record,"venue") for x in (a,b))
    if av and bv and not _similar_venue(av,bv):
        # Independent title evidence does not override two opposed places.
        return False
    if _similar_venue(av,bv):
        return True
    return _same_titles(a.titles,b.titles)


def _alternate(a: _Item,b: _Item) -> bool:
    if not _same_performance(a,b):
        return False
    if a.manifest is None or b.manifest is None or a.manifest == b.manifest:
        return False
    if a.part and b.part and a.part != b.part:
        return False
    def names_only(manifest):
        counts = Counter()
        for name, _size, count in manifest:
            counts[name] += count
        return counts
    if names_only(a.manifest) == names_only(b.manifest) and any(
            re.search(r"\(\s*(?:copy|dup)\d*\s*\)", os.path.basename(item.path), re.I)
            for item in (a, b)):
        # Tag padding changes can alter physical size without changing audio.
        # A historical copy is not promoted to alternate on size alone.
        return False
    if _same_titles(a.titles,b.titles):
        return True
    # The same complete, distinctive filenames with different byte sizes are
    # useful evidence even without a readable setlist.
    def names(manifest):
        result = Counter()
        for name, _size, count in manifest:
            result[name] += count
        return result
    a_names, b_names = names(a.manifest), names(b.manifest)
    if a_names == b_names and len(a_names) >= 2 and not _nonoverlap(a.titles,b.titles):
        if any(len(re.sub(r"(?i)\b(?:d|s|t|cd|track|song|flac)\b|\d|[^a-z]", "", name)) >= 4 for name in a_names):
            return True
    # Positive source note AND compatible place. Never infer from disjoint
    # song lists alone, which may be separate parts.
    if a.titles and b.titles:
        # When both setlists are usable, a source hint cannot override a
        # conflicting or only partially overlapping sequence.
        return False
    notes = [_value(x.record,"parentheticals") for x in (a,b)]
    return bool(_similar_venue(_value(a.record,"venue"),_value(b.record,"venue")) and
                notes[0] != notes[1] and any(_SOURCE_HINT.search(note) for note in notes))


def _parts(items: list[_Item]) -> bool:
    if len(items) < 2 or any(item.manifest is None for item in items):
        return False
    if len(items) == 2 and {x.timing for x in items} in ({"early", "late"}, {"afternoon", "evening"}, {"matinee", "evening"}) and _same_performance(*items, allow_timing=True):
        for item in items:
            item.part = 1 if item.timing in {"early", "afternoon", "matinee"} else 2
        return True
    numbers = sorted(x.part for x in items)
    if numbers == list(range(1,len(items)+1)) and all(
        _same_performance(a,b) and a.manifest != b.manifest
        and not _same_titles(a.titles,b.titles)
        for i,a in enumerate(items) for b in items[i+1:]):
        return True
    # Explicit consecutive track numbers and complementary usable title
    # sequences corroborate a split without trusting the old copy/alt suffix.
    def track_range(item):
        names = [name for name, _size, count in (item.manifest or ()) for _ in range(count)]
        tracks = []
        for path in names:
            match = _NUM.match(os.path.basename(path))
            if not match:
                return []
            tracks.append(int(match[1]))
        tracks.sort()
        return tracks if tracks and tracks == list(range(tracks[0],tracks[-1]+1)) else []
    series = [(track_range(item),item) for item in items]
    if any(not numbers for numbers,_ in series):
        return False
    series.sort(key=lambda value:value[0][0])
    if series[0][0][0] != 1:
        return False
    if not all(a[-1]+1 == b[0] for (a,_),(b,_) in zip(series,series[1:])):
        return False
    if not all(_same_performance(a,b) and _nonoverlap(a.titles,b.titles)
               for i,a in enumerate(items) for b in items[i+1:]):
        return False
    for index,(_,item) in enumerate(series,1):
        item.part = index
    return True


def _part_slots(items: list[_Item]) -> list[list[_Item]]:
    """Flat numbered slots. Only collapse positively verified alternates.

    First accept an ordinary complementary split. For a mixed collection,
    require explicit consistent part/show markers OR complementary track
    ranges; alternates within each slot must have independent evidence.
    Do not guess a part association for an alternate of the whole show.
    """
    if _parts(items):
        return [[item] for item in sorted(items, key=lambda x: x.part)]
    if len(items) < 3 or any(item.manifest is None for item in items):
        return []
    timing_numbers = {"early": 1, "afternoon": 1, "matinee": 1, "late": 2, "evening": 2}
    explicit = [item.part or timing_numbers.get(item.timing, 0) for item in items]
    if all(explicit):
        buckets = {}
        for number, item in zip(explicit, items):
            buckets.setdefault(number, []).append(item)
        ordered = [buckets[number] for number in sorted(buckets)]
        if sorted(buckets) != list(range(1, len(buckets) + 1)):
            return []
    elif not any(explicit):
        buckets = {}
        for item in items:
            tracks = []
            for name, _size, count in item.manifest:
                match = _NUM.match(name)
                if not match:
                    return []
                tracks.extend([int(match[1])] * count)
            tracks.sort()
            if not tracks or tracks != list(range(tracks[0], tracks[-1] + 1)):
                return []
            buckets.setdefault(tuple(tracks), []).append(item)
        ranges = sorted(buckets)
        if ranges[0][0] != 1 or any(a[-1] + 1 != b[0] for a, b in zip(ranges, ranges[1:])):
            return []
        ordered = [buckets[key] for key in ranges]
    else:
        return []
    if len(ordered) < 2:
        return []
    # Complete-link alternate evidence, no transitive chain guessing.
    if any(not _alternate(a, b) for slot in ordered
           for i, a in enumerate(slot) for b in slot[i+1:]):
        return []
    # Check every cross-slot pair. Explicit labels still need compatible
    # venue/location; inferred ranges need complementary song titles.
    for i, slot in enumerate(ordered):
        for other in ordered[i+1:]:
            for a in slot:
                for b in other:
                    if not _same_performance(a, b, allow_timing=True):
                        return []
                    if not all(explicit) and not _nonoverlap(a.titles, b.titles):
                        return []
                    if _same_titles(a.titles, b.titles) and not (a.timing and b.timing and a.timing != b.timing):
                        return []
    for number, slot in enumerate(ordered, 1):
        for item in slot:
            item.part = number
    return ordered


def _write(item: _Item, family: str, base: str, kind: str, suffix: str, reason: str, recording: str, *, part: int = 0):
    r = item.record
    existing = strip_classification_markers(_value(r,"parentheticals"), include_parts=True)
    name = strip_classification_markers(_value(r,"show_name"), include_parts=True)
    # Keep original descriptive groups and resolved place spelling. The
    # relationship base is separate; it is not permission to remove words.
    tail = compact_ws(" ".join([existing,suffix]))
    if existing and not name.endswith(existing):
        groups = split_trailing_parenthetical_groups(existing)[1]
        current = split_trailing_parenthetical_groups(name)[1]
        for qualifier in groups:
            if qualifier not in current:
                name = compact_ws(f"{name} {qualifier}")
        if not groups:
            name = compact_ws(f"{name} {existing}")
    if suffix:
        name = compact_ws(f"{name} {suffix}")
    for key,val in {
        "show_name":name, "parentheticals":tail, "relationship_family":family,
        "relationship_base":base, "relationship_kind":kind, "relationship_suffix":suffix,
        "relationship_reason":reason, "recording_id":recording, "relationship_part":part,
    }.items():
        _assign(r,key,val)


def classify_recordings(records, groups=None, *, artist_key=None, title_reader=None) -> None:
    """Classify complete-date candidates before any media changes.

    Groups can be omitted for catalog-only reconciliation. This never moves
    files, rewrites metadata sources, or proves an unavailable folder a copy.
    Existing assigned suffixes are rebuilt from evidence, not trusted.
    """
    records = list(records)
    groups = list(groups) if groups is not None else [{} for _ in records]
    if len(records) != len(groups):
        raise ValueError("one group per recording required")
    buckets = {}
    for record,group in zip(records,groups):
        artist = _value(record,"artist")
        day = _date_key(_value(record,"date"))
        if not artist or not day or not _value(record,"show_name") or _value(record,"show_in_conflict").lower() in {"yes","true"}:
            continue
        key = (artist_key(artist) if artist_key else _comparison_key(artist),day)
        if not key[0]:
            continue
        buckets.setdefault(key,[]).append((record, group))
    for (artist,day), candidates in buckets.items():
        family = _id(artist,day)
        if len(candidates) == 1:
            record,group = candidates[0]
            _,markers = split_classification_markers(os.path.basename(_path(record)),include_parts=True)
            # A single old classification may refer to an offline recording.
            # Never retain it as a verified copy or infer alternate from absence.
            if any(_LEGACY.fullmatch(m) for m in markers):
                timing,part = _kind_hints(record)
                item = _Item(record,group,None,timing,part,(),_path(record))
                suffix = f"(p{part:02d})" if part and any(_PART.fullmatch(m) for m in markers) else ""
                _write(item,family,_core(record),"uncertain",suffix,"no other inspected recording",_id(family,physical_key(item.path)),part=part if suffix else 0)
            elif not _value(record,"relationship_kind"):
                timing,part = _kind_hints(record)
                item = _Item(record,group,None,timing,part,(),_path(record))
                suffix = f"(p{part:02d})" if part and any(_PART.fullmatch(m) for m in markers) else ""
                _write(item,family,_core(record),"part" if suffix else "primary",suffix,"single inspected recording",_id(family,physical_key(item.path)),part=part if suffix else 0)
            continue
        items = []
        for record,group in candidates:
            path = _path(record)
            if not path:
                continue
            timing,part = _kind_hints(record)
            items.append(_Item(record,group,flac_manifest(path),timing,part,_titles(record,group,title_reader),path))
        items.sort(key=lambda item:item.rank)
        for item in items:
            if any(not same_physical_folder(item.path, other.path) and
                   (_within(item.path, other.path) or _within(other.path, item.path))
                   for other in items if other is not item):
                item.manifest = None
                item.titles = ()
        
        # Complete-link grouping prevents A~B~C from merging incompatible A/C.
        performances: list[list[_Item]] = []
        for item in items:
            match = next((cluster for cluster in performances if all(_same_performance(item,x,allow_timing=True) and (not item.timing or not x.timing or item.timing == x.timing or {item.timing,x.timing} in ({"early","late"},{"afternoon","evening"},{"matinee","evening"})) for x in cluster)),None)
            if match is None:
                performances.append([item])
            else:
                match.append(item)
        for cluster in performances:
            base = _core(cluster[0].record)
            performance = _id(family,_venue_key(_value(cluster[0].record,"venue")),_venue_key(_value(cluster[0].record,"location")),cluster[0].timing)
            # Find all duplicate equivalence classes, independent of historical
            # base spelling; repeated scans of one directory are not copies.
            unique, copies = [], {}
            for item in cluster:
                same = next((x for x in unique if same_physical_folder(item.path, x.path)), None)
                if same is not None:
                    _write(item,family,base,"uncertain","","same physical folder observed more than once",_id(performance,physical_key(item.path)))
                    continue
                match = next((x for x in unique if item.manifest is not None and x.manifest == item.manifest and not same_physical_folder(item.path,x.path)),None)
                if match is None:
                    unique.append(item)
                else:
                    copies.setdefault(match.path,[]).append(item)
            # Try confirmed parts before treating distinct recordings as alt.
            slots = _part_slots(unique)
            part_group = bool(slots)
            slot_indices = {}
            if part_group:
                unique = [item for slot in slots for item in slot]
                slot_indices = {item.path: index for slot in slots for index, item in enumerate(slot)}
            alt_index = 0
            for index,item in enumerate(unique):
                recording = _id(performance,repr(item.manifest)) if item.manifest is not None else _id(performance,physical_key(item.path))
                if part_group:
                    ordinal = slot_indices[item.path]
                    suffix = f"(p{item.part:02d})"
                    if ordinal:
                        kind, suffix, reason = "alternate", f"{suffix} (alt{ordinal})", "alternate recording of identified part"
                    else:
                        kind, reason = "part", "complementary numbered/ordered parts"
                elif index == 0:
                    historical = split_classification_markers(os.path.basename(item.path))[1]
                    verified = bool(copies.get(item.path)) or any(_alternate(item, x) for x in unique[1:])
                    if historical and not verified:
                        kind,suffix,reason = "uncertain","","historical marker unverified"
                    else:
                        kind,suffix,reason = "primary","","preferred inspected recording"
                elif any(_alternate(item,prior) for prior in unique[:index]):
                    alt_index += 1
                    kind,suffix,reason = "alternate",f"(alt{alt_index})","compatible performance and recording evidence"
                else:
                    kind,suffix,reason = "uncertain","","same artist/date; relationship not established"
                _write(item,family,base,kind,suffix,reason,recording,part=item.part if part_group else 0)
                for number,duplicate in enumerate(copies.get(item.path,[]),1):
                    copy_suffix = compact_ws(f"{suffix} (copy{number})")
                    _write(duplicate,family,base,"copy",copy_suffix,"matching complete FLAC name/size manifest",recording,part=item.part if part_group else 0)


# Only presentation fields are carried from a global read-only preflight.
# The worker still extracts metadata locally and must prove the evidence is
# unchanged before using a planned identity.
_PLAN_FIELDS = ("show_name", "parentheticals", *RELATIONSHIP_FIELDS)


def relationship_fingerprint(record, group, title_reader=None):
    path = _path(record)
    fields = ("artist", "date", "venue", "location", "show_name",
              "parentheticals", "qualifier", "show_in_conflict", "verified_rename_prefix")
    return (tuple(_value(record, name) for name in fields),
            flac_manifest(path), _titles(record, group, title_reader),
            tuple(sorted(physical_key(p) for p in group.get("music_files", []) if p)),
            tuple(sorted(physical_key(p) for p in group.get("setlist_files", []) if p)))


def build_relationship_plan(root_batches, *, title_reader=None):
    """Classify every root together; return a pickle-safe plan per root.

    root_batches contains (root, prepared metadata tuples, discovered groups).
    Records are updated in place; the map contains the original evidence.
    """
    records, groups, plan, seen = [], [], {}, set()
    for root, prepared, local_groups in root_batches:
        key = physical_key(root)
        if key in plan or any(_within(key, earlier) or _within(earlier, key) for earlier in plan):
            raise RuntimeError("Relationship preflight requires distinct, non-overlapping search roots")
        plan[key] = {}
        for (record, _dates, _issues), group in zip(prepared, local_groups, strict=True):
            path = physical_key(_path(record))
            if not _path(record) or path in seen or not _within(path, key):
                raise RuntimeError("Relationship preflight found an overlapping or out-of-root recording")
            seen.add(path)
            fingerprint = relationship_fingerprint(record, group, title_reader)
            plan[key][path] = (fingerprint, {})
            records.append(record)
            groups.append(group)
    classify_recordings(records, groups, title_reader=title_reader)
    by_path = {physical_key(_path(record)): record for record in records}
    for entries in plan.values():
        for path, (fingerprint, _fields) in entries.items():
            record = by_path[path]
            entries[path] = (fingerprint, {name: getattr(record, name) for name in _PLAN_FIELDS})
    return plan


def apply_relationship_plan(plan, root, prepared, groups, *, title_reader=None):
    """Refuse stale/missing/extra evidence before the root's first mutation."""
    key = physical_key(root)
    if key not in plan:
        raise RuntimeError("Relationship preflight did not include search root: " + str(root))
    entries = plan[key]
    current = {}
    for (record, _dates, _issues), group in zip(prepared, groups, strict=True):
        path = physical_key(_path(record))
        if path in current or path not in entries:
            raise RuntimeError("Relationship preflight group changed; rerun inventory: " + str(path))
        current[path] = record
        if relationship_fingerprint(record, group, title_reader) != entries[path][0]:
            raise RuntimeError("Relationship preflight evidence changed; rerun inventory: " + str(path))
    if set(current) != set(entries):
        raise RuntimeError("Relationship preflight recording set changed; rerun inventory: " + str(root))
    for path, record in current.items():
        for name, value in entries[path][1].items():
            _assign(record, name, value)


def relationship_conflicts(prepared):
    """Shared mutation guard for ambiguous Show names or stale legacy markers."""
    by_name, blocked = {}, set()
    for index, (record, _dates, _issues) in enumerate(prepared):
        name = compact_ws(_value(record, "show_name")).casefold()
        if name:
            by_name.setdefault(name, []).append(index)
        if _value(record, "relationship_kind") == "uncertain" and split_classification_markers(
                os.path.basename(_path(record)))[1]:
            blocked.add(index)
    blocked.update(index for indexes in by_name.values() if len(indexes) > 1 for index in indexes)
    return blocked
