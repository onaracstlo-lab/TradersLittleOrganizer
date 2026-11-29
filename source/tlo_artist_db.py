from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Set, Tuple
from collections import OrderedDict, deque

from tlo_db_validation import validate_artist_sqlite
from tlo_text_utils import compact_ws, standard_ascii_text

THE_PREFIX_RE = re.compile(r"^(?:the|a)\s+", re.IGNORECASE)
THE_SUFFIX_RE = re.compile(r",\s*(?:the|a)$", re.IGNORECASE)
TERMINAL_ARTIST_SUFFIX_RE = re.compile(
    r"(?:"
    r"(?:\s+|-\s*)all(?:\s*-\s*|\s+)stars?\s+band"
    r"|\s+group"
    r"|\s+band"
    r"|(?:\s+|-\s*)all(?:\s*-\s*|\s*)stars?"
    r")$",
    re.IGNORECASE,
)


def _strip_article_forms(text: str) -> str:
    value = compact_ws(text)
    if not value:
        return ""
    value = THE_PREFIX_RE.sub("", value)
    value = THE_SUFFIX_RE.sub("", value)
    return compact_ws(value)


def _letters_only(text: str) -> str:
    return "".join(ch for ch in (text or "").lower() if ch.isalpha())


def _compressed_artist_key(text: str) -> str:
    """Artist DB compressed spelling: lowercase alphanumerics, no punctuation/spaces.

    Digits are significant (for example 10cc is not the same as cc).
    """
    return "".join(ch for ch in standard_ascii_text(text or "").casefold() if ch.isalnum())


def _split_terminal_artist_suffix(text: str) -> Tuple[str, str]:
    """Return ``(base_artist, stripped_suffix)`` for one supported terminal suffix.

    The suffix is retained so a successful *base* Artist DB lookup can identify
    the performance without discarding the performance-specific wording.  A
    leading dash is preserved (for example ``Example-AllStar`` ->
    ``("Example", "-AllStar")``); whitespace-separated forms are returned
    without their leading whitespace.
    """
    cleaned = compact_ws(text)
    if not cleaned:
        return "", ""
    match = TERMINAL_ARTIST_SUFFIX_RE.search(cleaned)
    if not match:
        return "", ""
    base = compact_ws(cleaned[:match.start()])
    raw_suffix = cleaned[match.start():]
    if not base or base.casefold() == cleaned.casefold():
        return "", ""
    suffix = raw_suffix.strip()
    return base, suffix


def _strip_terminal_artist_suffix(text: str) -> str:
    """Return *text* without one recognized terminal artist-group suffix."""
    base, _suffix = _split_terminal_artist_suffix(text)
    return base


def _restore_terminal_artist_suffix(master: str, suffix: str) -> str:
    """Reapply a fallback-only suffix to the DB-resolved base artist.

    If the resolved DB master already ends in a supported grouping suffix, do
    not append another one.  This preserves established masters such as
    ``The Marshall Tucker Band`` instead of producing ``... Band Band``.
    """
    base_master = compact_ws(master)
    raw_suffix = compact_ws(suffix) if not str(suffix or "").lstrip().startswith("-") else str(suffix or "").strip()
    if not base_master or not raw_suffix:
        return base_master
    _existing_base, existing_suffix = _split_terminal_artist_suffix(base_master)
    if existing_suffix:
        return base_master
    if raw_suffix.startswith("-"):
        return compact_ws(base_master + raw_suffix)
    return compact_ws(f"{base_master} {raw_suffix}")


PROPER_GRAMMAR_ARTICLE_SUFFIX_RE = re.compile(r"^(.+?),\s*(The|A)$", re.IGNORECASE)
PROPER_GRAMMAR_COLLAB_CONNECTOR_RE = re.compile(r"(\s+(?:and|with)\s+|\s*&\s*|\s*\+\s*)", re.IGNORECASE)


def _master_for_exact_artist_output_name(text: str, matcher: Optional["ArtistMatcher"]) -> str:
    """Return one DB master when *text* exactly names that master or one alias."""
    value = compact_ws(text)
    if not value or matcher is None:
        return ""
    folded = value.casefold()
    direct = _exact_master_names(value, matcher)
    if direct:
        return direct[0] if len(direct) == 1 else ""
    matches: List[str] = []
    for master, aliases in matcher.master_aliases.items():
        names = [master] + list(aliases or [])
        if any(compact_ws(name).casefold() == folded for name in names if compact_ws(name)):
            matches.append(master)
    unique = []
    seen = set()
    for master in matches:
        key = master.casefold()
        if key not in seen:
            seen.add(key)
            unique.append(master)
    return unique[0] if len(unique) == 1 else ""


def _proper_grammar_alias_for_master(master: str, matcher: Optional["ArtistMatcher"]) -> str:
    """Choose a conservative ``last, first`` or ``Band, The`` DB spelling.

    A comma by itself is never enough: person-style aliases must reverse to a
    different known spelling for the same master.  This prevents ordinary
    comma-bearing band names (for example ``Emerson, Lake & Palmer``) from
    being mistaken for proper-grammar aliases.  ``Name, The``/``Name, A`` are
    intrinsically recognizable article-suffix forms and only need to exist in
    that artist's alias set.
    """
    if matcher is None:
        return compact_ws(master)
    aliases = list(matcher.master_aliases.get(master, [master]) or [master])
    cleaned_aliases: List[str] = []
    seen = set()
    for alias in [master] + aliases:
        value = compact_ws(alias)
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            cleaned_aliases.append(value)

    # Article-suffix spellings are unambiguous proper-grammar forms.
    for alias in cleaned_aliases:
        if PROPER_GRAMMAR_ARTICLE_SUFFIX_RE.fullmatch(alias):
            return alias

    # Person-style comma forms must have a swapped counterpart in the same
    # artist's master/alias family.  Compare letters only so punctuation in
    # initials does not prevent B.B. King <-> King, B.B. style matches.
    norms = {_letters_only(name) for name in cleaned_aliases if _letters_only(name)}
    for alias in cleaned_aliases:
        if alias.count(",") != 1:
            continue
        left, right = [compact_ws(part) for part in alias.split(",", 1)]
        if not left or not right:
            continue
        if re.search(r"(?:\band\b|&|\+)", left, re.IGNORECASE) or re.search(r"(?:\band\b|&|\+)", right, re.IGNORECASE):
            continue
        swapped = compact_ws(f"{right} {left}")
        swapped_norm = _letters_only(swapped)
        alias_norm = _letters_only(alias)
        if swapped_norm and swapped_norm != alias_norm and swapped_norm in norms:
            return alias
    return compact_ws(master)


def proper_grammar_artist_name(text: str, matcher: Optional["ArtistMatcher"]) -> str:
    """Return the DB-backed Proper Grammar output spelling for *text* when known.

    The full artist is tried first.  If it is not itself one DB artist, a
    conservative collaboration split lets independently known artists adopt
    their own proper-grammar aliases while preserving the original connectors.
    Unknown components retain their current spelling.
    """
    raw = compact_ws(text)
    if not raw or matcher is None:
        return raw
    master = _master_for_exact_artist_output_name(raw, matcher)
    if master:
        return _proper_grammar_alias_for_master(master, matcher) or raw

    pieces = PROPER_GRAMMAR_COLLAB_CONNECTOR_RE.split(raw)
    if len(pieces) < 3:
        return raw
    changed = False
    rebuilt: List[str] = []
    for idx, piece in enumerate(pieces):
        if idx % 2:
            rebuilt.append(piece)
            continue
        component = compact_ws(piece)
        component_master = _master_for_exact_artist_output_name(component, matcher)
        if not component_master:
            rebuilt.append(piece)
            continue
        preferred = _proper_grammar_alias_for_master(component_master, matcher) or component
        if preferred.casefold() != component.casefold() or preferred != component:
            changed = True
        # Preserve connector spacing, but normalize the artist component itself.
        rebuilt.append(preferred)
    return compact_ws("".join(rebuilt)) if changed else raw


def artist_search_variants(text: str) -> List[str]:
    variants: List[str] = []
    seen = set()
    for candidate in (compact_ws(text), _strip_article_forms(text)):
        cleaned = compact_ws(candidate)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            variants.append(cleaned)
    return variants


@dataclass
class ArtistMatcher:
    db_path: str
    exact_map: Dict[str, Set[str]] = field(default_factory=dict)
    compressed_map: Dict[str, Set[str]] = field(default_factory=dict)
    master_aliases: Dict[str, List[str]] = field(default_factory=dict)
    master_norms: Dict[str, Set[str]] = field(default_factory=dict)
    query_cache: "OrderedDict[str, Tuple[str, Tuple[str, ...]]]" = field(default_factory=OrderedDict)
    query_cache_max_entries: int = 4096
    recent_masters: Deque[str] = field(default_factory=lambda: deque(maxlen=5))
    # Build 418: maps original/restored suffix-fallback names to the DB base
    # used to identify them.  These names are performance artists, not full
    # Artist DB entries, and are persisted for later database review.
    terminal_suffix_fallback_info: Dict[str, Dict[str, str]] = field(default_factory=dict)
    exact_master_map: Dict[str, Set[str]] = field(default_factory=dict)


def load_artist_matcher(config) -> ArtistMatcher:
    db_path = validate_artist_sqlite(config)
    matcher = ArtistMatcher(db_path=db_path)

    from tlo_catalog_io import open_catalog_readonly
    conn = open_catalog_readonly(db_path)
    try:
        cur = conn.cursor()
        artist_rows = cur.execute("SELECT artist_id, master_name FROM artists ORDER BY artist_id").fetchall()
        term_rows = cur.execute(
            "SELECT artist_id, term_text FROM terms ORDER BY artist_id, term_order"
        ).fetchall()
    except sqlite3.Error as exc:
        raise RuntimeError(f"Artist database query failed: {db_path} | {exc}") from exc
    finally:
        conn.close()

    artist_by_id = {int(artist_id): compact_ws(master_name) for artist_id, master_name in artist_rows}
    master_aliases: Dict[str, List[str]] = {}
    master_norms: Dict[str, Set[str]] = {}
    exact_map: Dict[str, Set[str]] = {}
    compressed_map: Dict[str, Set[str]] = {}

    for master in artist_by_id.values():
        master_aliases[master] = [master]
        key = _compressed_artist_key(master)
        if key:
            compressed_map.setdefault(key, set()).add(master)
        norm = _letters_only(master)
        master_norms[master] = {norm} if norm else set()

    for artist_id, term_text in term_rows:
        master = artist_by_id.get(int(artist_id), "")
        term = compact_ws(term_text)
        if not master or not term:
            continue
        aliases = master_aliases.setdefault(master, [master])
        if term.casefold() not in {item.casefold() for item in aliases}:
            aliases.append(term)
        exact_map.setdefault(term.casefold(), set()).add(master)
        key = _compressed_artist_key(term)
        if key:
            compressed_map.setdefault(key, set()).add(master)
        norm = _letters_only(term)
        if norm:
            master_norms.setdefault(master, set()).add(norm)

    # Write/read symmetry: TLO's compliant folder names are ASCII folded.
    # Index every master and alias under that same spelling; preserve collision
    # reporting instead of guessing when two masters fold to one spelling.
    for master, aliases in master_aliases.items():
        for alias in aliases:
            folded = standard_ascii_text(alias).casefold()
            if folded:
                exact_map.setdefault(folded, set()).add(master)

    matcher.exact_map = exact_map
    matcher.compressed_map = compressed_map
    matcher.master_aliases = master_aliases
    matcher.master_norms = master_norms
    for master in master_aliases:
        matcher.exact_master_map.setdefault(master.casefold(), set()).add(master)
    return matcher


def _cache_key(variants: List[str]) -> str:
    return "|".join(value.casefold() for value in variants)


def _query_matches_cached_aliases(variants: List[str], matcher: ArtistMatcher) -> List[str]:
    variant_folded = {value.casefold() for value in variants}
    for master in list(matcher.recent_masters):
        aliases = matcher.master_aliases.get(master, [master])
        alias_folded = {alias.casefold() for alias in aliases}
        if variant_folded & alias_folded:
            indexed = set().union(*(matcher.exact_map.get(key, set()) for key in variant_folded))
            if indexed == {master}:
                return [master]
    return []


def _update_recent_master(matcher: ArtistMatcher, master: str) -> None:
    if master in matcher.recent_masters:
        matcher.recent_masters.remove(master)
    matcher.recent_masters.appendleft(master)


def _cache_query_result(matcher: ArtistMatcher, cache_key: str, status: str, masters: Tuple[str, ...]) -> None:
    matcher.query_cache[cache_key] = (status, masters)
    try:
        matcher.query_cache.move_to_end(cache_key)
    except AttributeError:
        pass
    max_entries = max(1, int(getattr(matcher, "query_cache_max_entries", 4096) or 4096))
    while len(matcher.query_cache) > max_entries:
        try:
            matcher.query_cache.popitem(last=False)
        except TypeError:
            # Plain dict fallback for old pickled/test objects; remove the oldest insertion key.
            first_key = next(iter(matcher.query_cache), None)
            if first_key is None:
                break
            matcher.query_cache.pop(first_key, None)


def _get_query_result(matcher: ArtistMatcher, cache_key: str) -> Tuple[str, Tuple[str, ...]] | None:
    cached = matcher.query_cache.get(cache_key)
    if cached is not None:
        try:
            matcher.query_cache.move_to_end(cache_key)
        except AttributeError:
            pass
    return cached

def _exact_master_names(text: str, matcher: ArtistMatcher) -> List[str]:
    key = compact_ws(text).casefold()
    indexed = getattr(matcher, "exact_master_map", {})
    # In-memory matchers used by older integrations may not have this index.
    names = indexed.get(key, set()) if indexed else {master for master in matcher.master_aliases if compact_ws(master).casefold() == key}
    return sorted(names, key=str.casefold)


def lookup_artist_masters(
    text: str, matcher: Optional[ArtistMatcher], *, _allow_terminal_artist_suffix_fallback: bool = True
) -> List[str]:
    if matcher is None:
        return []
    variants = artist_search_variants(text)
    if not variants:
        return []

    primary = _exact_master_names(text, matcher)
    if primary:
        if len(primary) == 1:
            _update_recent_master(matcher, primary[0])
        return primary
    cache_key = _cache_key(variants)
    cached = _get_query_result(matcher, cache_key)
    if cached is not None:
        _status, masters = cached
        if len(masters) == 1:
            _update_recent_master(matcher, masters[0])
        return list(masters)

    cached_recent = _query_matches_cached_aliases(variants, matcher)
    if cached_recent:
        _cache_query_result(matcher, cache_key, "matched", tuple(cached_recent))
        _update_recent_master(matcher, cached_recent[0])
        return cached_recent

    found: Set[str] = set()
    for variant in variants:
        found.update(matcher.exact_map.get(variant.casefold(), set()))
    if not found:
        for variant in variants:
            folded = standard_ascii_text(variant).casefold()
            if folded:
                found.update(matcher.exact_map.get(folded, set()))

    # Use the existing Artist DB compressed-name representation as a fallback.
    # Exact masters/aliases always win; never pick one of multiple compressed
    # collisions (e.g. distinct masters differing only by punctuation).
    if not found:
        compressed = getattr(matcher, "compressed_map", None)
        # Allow older/in-memory test matchers that populate exact_map directly.
        # Production matchers already have this index from load_artist_matcher.
        if compressed is not None and not compressed and matcher.exact_map:
            for term, masters in matcher.exact_map.items():
                normalized = _compressed_artist_key(term)
                if normalized:
                    compressed.setdefault(normalized, set()).update(masters)
        for variant in variants:
            key = _compressed_artist_key(variant)
            if key and compressed:
                found.update(compressed.get(key, set()))

    # Secondary fallback for potential artist names ending in ``Band``,
    # ``Group``, a supported ``All Star(s)`` spelling, or a terminal
    # ``All Star Band``/``All-Star Band`` form.  Never mix the stripped form into the
    # primary variant set: if the full artist name exists in the DB, that
    # exact/full result must win.  Only a unique stripped-form result is
    # accepted; ambiguous stripped matches leave the original candidate
    # unresolved.
    if not found and _allow_terminal_artist_suffix_fallback:
        stripped_artist, stripped_suffix = _split_terminal_artist_suffix(text)
        if stripped_artist and stripped_suffix:
            stripped_masters = lookup_artist_masters(
                stripped_artist, matcher, _allow_terminal_artist_suffix_fallback=False
            )
            if len(stripped_masters) == 1:
                db_master = stripped_masters[0]
                performance_artist = _restore_terminal_artist_suffix(db_master, stripped_suffix)
                if performance_artist:
                    found.add(performance_artist)
                    info = {
                        "candidate": compact_ws(text),
                        "base_query": stripped_artist,
                        "db_master": db_master,
                        "suffix": stripped_suffix,
                        "performance_artist": performance_artist,
                    }
                    for key_text in (text, performance_artist):
                        key = compact_ws(key_text).casefold()
                        if key:
                            matcher.terminal_suffix_fallback_info[key] = dict(info)
                    # Returned fallback values intentionally represent the
                    # performance artist rather than a literal DB master.
                    # Seed alias/norm data so repeated queries and downstream
                    # alias helpers continue to work normally.
                    aliases = [performance_artist]
                    for alias in matcher.master_aliases.get(db_master, [db_master]):
                        if alias.casefold() not in {item.casefold() for item in aliases}:
                            aliases.append(alias)
                    matcher.master_aliases.setdefault(performance_artist, aliases)
                    matcher.master_norms.setdefault(
                        performance_artist, set(matcher.master_norms.get(db_master, set()))
                    )

    masters = tuple(sorted(found, key=lambda item: item.casefold()))
    status = "matched" if len(masters) == 1 else ("collision" if len(masters) > 1 else "no_match")
    _cache_query_result(matcher, cache_key, status, masters)
    if len(masters) == 1:
        _update_recent_master(matcher, masters[0])
    return list(masters)


def lookup_artist_master_with_status(text: str, matcher: Optional[ArtistMatcher]) -> Tuple[str, List[str]]:
    if matcher is None:
        return "no_match", []
    variants = artist_search_variants(text)
    if not variants:
        return "no_match", []
    primary = _exact_master_names(text, matcher)
    if primary:
        return ("matched" if len(primary) == 1 else "collision"), primary
    cache_key = _cache_key(variants)
    cached = _get_query_result(matcher, cache_key)
    if cached is not None:
        status, masters = cached
        if status == "matched" and masters:
            _update_recent_master(matcher, masters[0])
        return status, list(masters)

    masters = lookup_artist_masters(text, matcher)
    if not masters:
        return "no_match", []
    if len(masters) == 1:
        return "matched", masters
    return "collision", masters


def terminal_suffix_fallback_info_for_artist(
    artist: str, matcher: Optional[ArtistMatcher]
) -> Optional[Dict[str, str]]:
    """Return Build 418 suffix-fallback metadata for *artist*, if applicable."""
    if matcher is None:
        return None
    key = compact_ws(artist).casefold()
    if not key:
        return None
    info = matcher.terminal_suffix_fallback_info.get(key)
    return dict(info) if info else None


def aliases_for_artist(artist: str, matcher: ArtistMatcher) -> List[str]:
    status, masters = lookup_artist_master_with_status(artist, matcher)
    if status == "matched" and masters:
        return list(matcher.master_aliases.get(masters[0], [masters[0]]))
    if artist in matcher.master_aliases:
        return list(matcher.master_aliases[artist])
    return []


_OPAQUE_ARTIST_STOPWORDS = frozenset({
    "as", "be", "to", "the", "a", "an", "and", "or", "in", "on", "at", "of", "it", "is", "by",
    "from", "for", "with", "live", "jam", "session", "show", "concert", "tribute", "music", "band",
    "set", "disc", "track", "tape", "night", "day", "tour", "recording", "unknown", "love",
})


def _credible_embedded_artist_word(phrase: str, text: str) -> bool:
    normalized = _compressed_artist_key(phrase)
    if len(normalized) <= 2 or normalized in _OPAQUE_ARTIST_STOPWORDS:
        return False
    if len(normalized) >= 4:
        return True
    # Three-character words need a leading capitalized token adjacent to a date.
    return phrase[0].isupper() and bool(re.match(r"^" + re.escape(phrase) + r"[ ._-]*\d{4}[-.]\d{2}[-.]\d{2}\b", text))


def match_line_to_artists(text: str, matcher: ArtistMatcher) -> List[Tuple[str, str]]:
    cleaned = compact_ws(text)
    if not cleaned:
        return []
    status, masters = lookup_artist_master_with_status(cleaned, matcher)
    if status in {"matched", "collision"}:
        return [(master, cleaned) for master in masters]
    tokens = re.findall(r"[A-Za-z][A-Za-z'&.+-]*", cleaned)
    results: List[Tuple[str, str]] = []
    seen = set()
    for width in range(len(tokens), 0, -1):
        for start in range(0, len(tokens) - width + 1):
            phrase = " ".join(tokens[start:start + width]).strip()
            if width == 1 and not _credible_embedded_artist_word(phrase, cleaned):
                continue
            status, masters = lookup_artist_master_with_status(phrase, matcher)
            for master in masters:
                key = (master.casefold(), phrase.casefold())
                if key not in seen:
                    seen.add(key)
                    results.append((master, phrase))
        if results:
            break
    return results


def artist_norms_for_master(master_name: str, matcher: Optional[ArtistMatcher]) -> Set[str]:
    if matcher is None:
        return set()
    master = compact_ws(master_name)
    return set(matcher.master_norms.get(master, set()))
