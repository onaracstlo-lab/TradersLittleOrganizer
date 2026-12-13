from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION
import logging
from contextlib import contextmanager
import os
import re
import string
import tempfile
import time
from dataclasses import dataclass
from tlo_security import escape_structured_log_text

from tlo_bootlist_volume_policy import format_log_volume_path, format_volume_path


TLO_DBS_DIRNAME = "TLO_DBs"
LOGS_DIRNAME = "logs"
ARTIST_SQLITE_DB_FILENAME = "artists.sqlite"
VENUE_SQLITE_DB_FILENAME = "venues.sqlite"
LOG_FILE_PREFIXES = {
    "dead_end": "dead",
    "duplicate": "dups",
    "complete_paths": "comp",
    "groups": "groups",
    "conflicts": "conf",
    "show_metadata": "meta",
    "tag_success": "tags",
    "tag_error": "tage",
    # Retained so cleanup/prune logic removes legacy tagN.log files.
    "tag_legacy": "tag",
}
LOG_TOKEN_CHARS = string.digits + string.ascii_uppercase
LOG_TOKEN_PATTERN = re.compile(r"^(?:groups|tags|tage|conf|dead|comp|dups|meta|tag)([A-Za-z0-9]+)\.(?:log|txt)$")


def sanitize_scope_label(label):
    cleaned = str(label or "search").strip()
    if not cleaned:
        cleaned = "search"

    cleaned = cleaned.replace("/", "_").replace("\\", "_")
    cleaned = cleaned.replace(":", "_")
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned).strip("_.-")
    return cleaned or "search"


def _token_to_string(number):
    if number < 0:
        raise ValueError("token number must be non-negative")
    if number == 0:
        return LOG_TOKEN_CHARS[0]
    chars = []
    base = len(LOG_TOKEN_CHARS)
    while number:
        number, remainder = divmod(number, base)
        chars.append(LOG_TOKEN_CHARS[remainder])
    return "".join(reversed(chars))


def logs_dir_for_home(tlo_home):
    return os.path.join(tlo_home, LOGS_DIRNAME)


def ensure_logs_dir(tlo_home):
    logs_dir = logs_dir_for_home(tlo_home)
    os.makedirs(logs_dir, exist_ok=True)
    return logs_dir


def _log_file_extension_for_prefix(prefix: str) -> str:
    return ".txt" if str(prefix or "") in {"tags", "tage"} else ".log"


def _log_path_for_prefix(logs_dir: str, prefix: str, token: str) -> str:
    return os.path.join(logs_dir, f"{prefix}{token}{_log_file_extension_for_prefix(prefix)}")


def _format_logger_message(message, args) -> str:
    if args:
        try:
            return str(message) % args
        except Exception:
            return " ".join([str(message)] + [str(arg) for arg in args])
    return str(message)


def _tag_line_is_error(line: str) -> bool:
    # Only the leading event code is authoritative; paths and artist names can
    # legitimately contain words such as "Failed Takes".
    match = re.match(r"^([A-Z][A-Z0-9_ ]*):", str(line or "").strip(), re.I)
    if not match:
        return False
    code = match.group(1).upper()
    # Known numeric summary formats have no path payload; preserve actionable
    # nonzero totals in the error log without inspecting arbitrary message text.
    if code in {"COMPLETE", "CONVERT_SHN_SUMMARY", "ADD_SHOWS_CONVERT_SHN_SUMMARY", "ADD_SHOWS_TAG_SUMMARY"}:
        count = re.search(r"\bfile_errors=(\d+)\b", str(line))
        if count and int(count.group(1)) > 0:
            return True
    return (code.startswith(("ERROR", "WARN", "SKIP", "CANCELLED", "TAG_SKIP",
                             "TAG_COPY_AND_DELETE_SKIP", "RENAME_COMPLIANTLY_SKIP"))
            or "_FAILED" in code or " FAILED" in code or "FILE_ERROR" in code
            or "CONVERT_SHN_ERROR" in code)


def _tag_reason_code_from_line(line: str) -> str:
    text = str(line or "").strip()
    if not text or text.startswith("SEARCH_PATH:") or text.startswith("#"):
        return ""
    if text.startswith("WARN_SUMMARY:"):
        return ""
    match = re.match(r"^([A-Z][A-Z0-9_]+):", text)
    if match:
        code = match.group(1)
        if code.startswith(("SKIP", "WARN", "ERROR", "CANCELLED", "CONVERT_SHN", "TAG_SKIP", "TAG_COPY", "RENAME")):
            return code
    upper = text.upper()
    if upper.startswith("ERROR"):
        return "ERROR_TAGGING"
    if upper.startswith("WARN"):
        return "WARN_TAGGING"
    if upper.startswith(("SKIP", "TAG_SKIP")):
        return "SKIP_TAGGING"
    if upper.startswith("CANCELLED"):
        return "SKIP_CANCELLED"
    return ""


def existing_short_log_tokens(tlo_home):
    used = set()
    logs_dir = logs_dir_for_home(tlo_home)
    try:
        names = os.listdir(logs_dir)
    except OSError:
        return used
    for name in names:
        match = LOG_TOKEN_PATTERN.match(name)
        if match:
            used.add(match.group(1))
    return used


# Preserve all legacy one-character filenames exactly.  Multi-character tokens
# begin at 10 after the 36 one-character tokens; the existing log-name parser
# already permits alphanumerics of arbitrary length.
MAX_LOG_TOKENS = len(LOG_TOKEN_CHARS) ** 2


def allocate_log_tokens(tlo_home, count):
    requested = max(0, int(count or 0))
    if requested > MAX_LOG_TOKENS:
        raise ValueError(
            f"Too many simultaneous log tokens requested: {requested}. "
            f"The current log-token range supports at most {MAX_LOG_TOKENS} active paths or groups."
        )

    if requested == 0:
        return []
    used = existing_short_log_tokens(tlo_home)
    available = []
    for index in range(MAX_LOG_TOKENS):
        token = _token_to_string(index)
        if token not in used:
            available.append(token)
            if len(available) == requested:
                break
    if requested > len(available):
        raise ValueError(
            f"Not enough log tokens available: requested {requested}, available {len(available)}. "
            "Preserve existing log files for Reverse history; use a different TLOHome if necessary."
        )
    return available[:requested]


def _validated_log_tokens(tokens):
    """Return normalized alphanumeric log tokens or fail before path construction."""
    token_texts = []
    for token in tokens or []:
        token_text = str(token or "").strip()
        if not token_text:
            continue
        if re.fullmatch(r"[A-Za-z0-9]+", token_text) is None:
            raise ValueError(f"Invalid log token: {token_text!r}")
        token_texts.append(token_text)
    return token_texts


def delete_logs_for_tokens(tlo_home, tokens):
    """Delete token-scoped logs after validating every token.

    Log tokens become path components, so reject malformed input before performing
    any deletion.  Current tokens are alphanumeric; accepting path separators or
    punctuation here would turn this cleanup helper into an unsafe deletion
    primitive if a future caller passed untrusted state.
    """
    token_texts = _validated_log_tokens(tokens)

    archive_folder_operations(tlo_home, token_texts)
    deleted = []
    logs_dir = logs_dir_for_home(tlo_home)
    for token_text in token_texts:
        for prefix in LOG_FILE_PREFIXES.values():
            log_file = _log_path_for_prefix(logs_dir, prefix, token_text)
            try:
                if os.path.exists(log_file):
                    os.remove(log_file)
                    deleted.append(log_file)
            except OSError:
                continue
    return deleted



_FOLDER_OPERATION_LINE = re.compile(
    r"^(?:RENAME_COMPLIANTLY|TAG_COPY(?:_DELETE_(?:MOVE|COPY))?):\s+.+?\s+->\s+.+$",
    re.IGNORECASE,
)


def archive_folder_operations(tlo_home, tokens, operation_lines=None):
    """Persist reversibility before any token log is truncated or pruned.

    The archive is outside the token-file naming scheme, so subsequent inventory
    and cleanup cannot erase the history needed by tlo-reverse. If archiving
    fails, abort the destructive log rewrite rather than silently lose undo data.
    """
    logs_dir = ensure_logs_dir(tlo_home)
    from tlo_storage_identities import IDENTITY_PREFIX, ARCHIVED_PREFIX, OPERATION_PREFIX, OBSERVATION_PREFIX, compact_identity_lines
    preserved = []
    if operation_lines is not None:
        for line in operation_lines:
            if line.startswith(IDENTITY_PREFIX):
                preserved.append(ARCHIVED_PREFIX + line[len(IDENTITY_PREFIX):])
            elif line.startswith((OPERATION_PREFIX, OBSERVATION_PREFIX)) or _FOLDER_OPERATION_LINE.match(line.strip()):
                preserved.append(line)
    else:
        for token in _validated_log_tokens(tokens):
            for prefix in ('tags', 'tag', 'groups'):
                original = _log_path_for_prefix(logs_dir, prefix, token)
                if not os.path.isfile(original):
                    continue
                with _suspend_file_log_handlers(original):
                    with open(original, 'r', encoding='utf-8', errors='surrogateescape') as stream:
                        for line in stream:
                            if prefix == "groups" and not (line.startswith(("#", "SEARCH_PATH:")) or not line.strip()):
                                break
                            if line.startswith(IDENTITY_PREFIX):
                                preserved.append(ARCHIVED_PREFIX + line[len(IDENTITY_PREFIX):])
                            elif line.startswith((OPERATION_PREFIX, OBSERVATION_PREFIX)) or (
                                    prefix != "groups" and _FOLDER_OPERATION_LINE.match(line.strip())):
                                preserved.append(line)
    if not preserved:
        return 0
    destination = os.path.join(logs_dir, 'folderOperations.log')
    with _suspend_file_log_handlers(destination):
        try:
            with open(destination, 'r', encoding='utf-8', errors='surrogateescape', newline='') as stream:
                original = stream.readlines()
        except FileNotFoundError:
            original = []
        existing = {line.rstrip("\r\n") for line in original}
        new_lines = []
        for line in preserved:
            key = line.rstrip("\r\n")
            if key not in existing:
                existing.add(key)
                new_lines.append(key + "\n")
        if new_lines:
            if original and not original[-1].endswith("\n"):
                original[-1] += "\n"
            _atomic_rewrite_log(destination, compact_identity_lines(original + new_lines))
    return len(new_lines)


def truncate_logs_for_tokens(tlo_home, tokens):
    """Replace existing related log files for tokens without changing names.

    Used when the existing-inventory prompt returns re-inventory.  This clears every
    conf/dead/comp/dups/groups/meta/tag log tied to the old volume token before
    the fresh inventory writes to the reused token.
    """
    token_list = _validated_log_tokens(tokens)
    archive_folder_operations(tlo_home, token_list)
    truncated = []
    logs_dir = ensure_logs_dir(tlo_home)
    for token_text in token_list:
        for prefix in LOG_FILE_PREFIXES.values():
            log_file = _log_path_for_prefix(logs_dir, prefix, token_text)
            try:
                with open(log_file, "w", encoding="utf-8"):
                    pass
                truncated.append(log_file)
            except OSError:
                continue
    return truncated



def _line_path_after_prefix(line: str, prefix: str) -> str:
    stripped = (line or "").strip()
    if not stripped.startswith(prefix):
        return ""
    return stripped.split(prefix, 1)[1].strip()


def _path_under_any_scope(path_name: str, root_paths) -> bool:
    if not path_name:
        return False
    try:
        from tlo_bootlist_volume_policy import path_is_same_or_under
        return any(path_is_same_or_under(path_name, root) for root in (root_paths or []) if str(root or "").strip())
    except Exception:
        normalized = os.path.normcase(os.path.normpath(str(path_name or "")))
        for root in root_paths or []:
            root_norm = os.path.normcase(os.path.normpath(str(root or "")))
            if normalized == root_norm or normalized.startswith(root_norm + os.sep):
                return True
        return False


def _structured_block_path(block_lines):
    candidate = ""
    for line in block_lines:
        for prefix in ("MAIN_DIR_PATH:", "MUSIC_DIR:", "MUSIC_SAMPLE_FILE:", "MUSIC_FILE:", "TXT_FILE:", "SETLIST_FILE:"):
            value = _line_path_after_prefix(line, prefix)
            if value:
                candidate = value
                if prefix == "MAIN_DIR_PATH:":
                    return candidate
    return candidate


@contextmanager
def _suspend_file_log_handlers(path_name):
    """Hold in-process writers off a log while its contents are read/replaced.

    A Windows FileHandler normally keeps its destination open without delete
    sharing, making an otherwise valid os.replace fail with WinError 5/32.
    Acquire the handler locks for the entire read/modify/replace transaction,
    release the open streams, and let the next emit reopen in *append* mode.
    Closing just after reading is too late: another writer might append then.
    """
    destination = os.path.normcase(os.path.abspath(path_name))
    active = []
    for logger in list(logging.Logger.manager.loggerDict.values()):
        if not isinstance(logger, logging.Logger):
            continue
        for handler in logger.handlers:
            if (isinstance(handler, logging.FileHandler)
                    and os.path.normcase(os.path.abspath(handler.baseFilename)) == destination
                    and handler not in active):
                active.append(handler)
    active.sort(key=id)
    acquired = []
    try:
        for handler in active:
            handler.acquire()
            acquired.append(handler)
        for handler in active:
            if handler.stream is not None:
                handler.flush()
                handler.stream.close()
                handler.stream = None
            # The next write must append to the rewritten log, not truncate it.
            handler.mode = "a"
        yield
    finally:
        for handler in reversed(acquired):
            handler.release()


def _atomic_rewrite_log(path_name, lines):
    """Rewrite one UTF-8 log atomically while round-tripping undecodable bytes."""
    path_name = os.path.abspath(path_name)
    directory = os.path.dirname(path_name) or "."
    temporary_name = None
    try:
        fd, temporary_name = tempfile.mkstemp(prefix=f".{os.path.basename(path_name)}.", suffix=".tmp", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as outfile:
            outfile.writelines(lines)
            outfile.flush()
            os.fsync(outfile.fileno())
        try:
            os.chmod(temporary_name, os.stat(path_name).st_mode & 0o7777)
        except OSError:
            pass
        # Antivirus/indexing tools can briefly hold a log even after all TLO
        # FileHandlers have released it. Retry only Windows sharing/access
        # conflicts; never swallow a persistent failure or delete the source.
        for attempt in range(5):
            try:
                os.replace(temporary_name, path_name)
                temporary_name = None
                break
            except PermissionError as exc:
                if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32) or attempt == 4:
                    raise
                time.sleep(0.05 * (2 ** attempt))
    finally:
        if temporary_name:
            try:
                os.remove(temporary_name)
            except OSError:
                pass


def _prune_structured_log(path_name, root_paths, end_marker):
    with _suspend_file_log_handlers(path_name):
        try:
            with open(path_name, "r", encoding="utf-8", errors="surrogateescape") as infile:
                lines = infile.readlines()
        except OSError:
            return False
        out = []
        block = []
        changed = False
        in_block = False
        for line in lines:
            if not in_block and (line.startswith("GROUP_NUMBER:") or line.startswith("SHOW_NAME:")):
                in_block = True
                block = [line]
                continue
            if in_block:
                block.append(line)
                if line.strip() == end_marker:
                    block_path = _structured_block_path(block)
                    if _path_under_any_scope(block_path, root_paths):
                        changed = True
                    else:
                        out.extend(block)
                    block = []
                    in_block = False
                continue
            out.append(line)
        if block:
            out.extend(block)
        if changed:
            _atomic_rewrite_log(path_name, out)
        return changed


def _line_mentions_pruned_path(line, root_paths):
    # Extract obvious path fragments from the log line and compare by subtree.
    text = (line or "").strip()
    if not text or text.startswith("#") or text.startswith("SEARCH_PATH:"):
        return False
    candidates = []
    if ":" in text:
        candidates.append(text.split(":", 1)[1].strip())
    if "|" in text:
        candidates.extend(part.strip() for part in text.split("|"))
    parts = text.split()
    candidates.extend(part.strip() for part in parts if part.startswith("/") or (len(part) >= 2 and part[1:2] == ":"))
    return any(_path_under_any_scope(candidate, root_paths) for candidate in candidates)


def _prune_line_log(path_name, root_paths, *, archive_home=None):
    with _suspend_file_log_handlers(path_name):
        try:
            with open(path_name, "r", encoding="utf-8", errors="surrogateescape") as infile:
                lines = infile.readlines()
        except OSError:
            return False
        removed = [line for line in lines if _line_mentions_pruned_path(line, root_paths)]
        if removed:
            # Persist exactly the operations being removed, not the unrelated
            # surviving operations in another branch of the same volume.
            if archive_home is not None:
                from tlo_storage_identities import (
                    IDENTITY_PREFIX, OBSERVATION_PREFIX, OPERATION_PREFIX, folder_operation_key, operation_evidence_key,
                )
                keys = {key for line in removed if (key := folder_operation_key(line))}
                evidence = [line for line in lines if line.startswith(OPERATION_PREFIX)
                            and operation_evidence_key(line) in keys]
                if keys:
                    evidence.extend(line for line in lines if line.startswith((IDENTITY_PREFIX, OBSERVATION_PREFIX)))
                archive_folder_operations(archive_home, (), operation_lines=evidence + removed)
            out = [line for line in lines if not _line_mentions_pruned_path(line, root_paths)]
            _atomic_rewrite_log(path_name, out)
            return True
        return False


def prune_logs_for_tokens_and_paths(tlo_home, tokens, root_paths):
    """Remove prior log entries under root_paths from reused token logs.

    This supports child-path re-inventory of a broader previously inventoried
    search path.  The existing token is kept, but records for the child subtree
    are removed before the new child inventory is appended.
    """
    pruned = []
    roots = [str(root or "").strip() for root in (root_paths or []) if str(root or "").strip()]
    if not roots:
        return pruned
    token_list = _validated_log_tokens(tokens)
    logs_dir = ensure_logs_dir(tlo_home)
    for token_text in token_list:
        group_path = os.path.join(logs_dir, f"groups{token_text}.log")
        if _prune_structured_log(group_path, roots, "END_GROUP"):
            pruned.append(group_path)
        meta_path = os.path.join(logs_dir, f"meta{token_text}.log")
        if _prune_structured_log(meta_path, roots, "END_SHOW_METADATA"):
            pruned.append(meta_path)
        for prefix in ("dead", "dups", "comp", "conf", "tag", "tags", "tage"):
            log_path = _log_path_for_prefix(logs_dir, prefix, token_text)
            if _prune_line_log(log_path, roots, archive_home=tlo_home if prefix in ('tag', 'tags') else None):
                pruned.append(log_path)
    return pruned

def delete_logs_for_search_paths(tlo_home, search_paths):
    # Retained for compatibility with earlier bundles. Current cleanup uses token-based names.
    deleted = []
    for search_path in search_paths or []:
        scope_label = sanitize_scope_label(search_path)
        for legacy_base_name in ("deadEndLog", "duplicatesLog", "completePathLog", "groupsLog", "conflictLog", "showMetadataLog"):
            log_file = os.path.join(tlo_home, f"{legacy_base_name}_{scope_label}.log")
            try:
                if os.path.exists(log_file):
                    os.remove(log_file)
                    deleted.append(log_file)
            except OSError:
                continue
    return deleted


def _dedupe_preserve_order(values):
    out = []
    for value in values or []:
        clean = str(value or "").strip()
        if clean and clean not in out:
            out.append(clean)
    return out


def _split_search_path_header_tail(tail):
    return [piece.strip() for piece in re.split(r"\s+\|\s+", str(tail or "")) if piece.strip()]


def _extract_existing_search_path_header(lines):
    """Return (header_paths, body_start_index) for an existing short log file."""
    values = []
    body_start = 0
    for index, line in enumerate(lines or []):
        stripped = (line or "").strip()
        if not stripped:
            body_start = index + 1
            continue
        if stripped.startswith("SEARCH_PATH:"):
            values.append(stripped.split(":", 1)[1].strip())
            body_start = index + 1
            continue
        if stripped.startswith(("# STORAGE_IDENTITY: ", "# STORAGE_OBSERVATION: ")):
            body_start = index + 1
            continue
        if stripped.startswith("#"):
            matched = False
            for marker in ("for search paths:", "for search path:"):
                if marker in stripped:
                    values.extend(_split_search_path_header_tail(stripped.split(marker, 1)[1].strip()))
                    body_start = index + 1
                    matched = True
                    break
            if matched:
                continue
        break
    return _dedupe_preserve_order(values), body_start


def _descriptive_header(prefix_name, search_paths):
    paths = _dedupe_preserve_order(search_paths if isinstance(search_paths, (list, tuple)) else [search_paths])
    paths = [escape_structured_log_text(path) for path in paths]
    if len(paths) <= 1:
        return f"# {prefix_name} for search path: {paths[0] if paths else ''}"
    return f"# {prefix_name} for search paths: {' | '.join(paths)}"


def _header_lines(prefix_name, search_paths):
    paths = [escape_structured_log_text(path) for path in _dedupe_preserve_order(search_paths)]
    if not paths:
        paths = [format_volume_path("", "")]
    lines = [_descriptive_header(prefix_name, paths) + "\n"]
    lines.extend(f"SEARCH_PATH: {path}\n" for path in paths)
    return lines


def _ensure_appended_log_header(log_file, prefix_name, display_search_path, storage_header=""):
    """Refresh the header atomically without discarding body or old identities."""
    from tlo_storage_identities import IDENTITY_PREFIX, OBSERVATION_PREFIX, merge_storage_headers
    display_search_path = escape_structured_log_text(display_search_path)
    with _suspend_file_log_handlers(log_file):
        try:
            with open(log_file, "r", encoding="utf-8", errors="surrogateescape", newline="") as infile:
                lines = infile.readlines()
        except FileNotFoundError:
            lines = []
        existing_paths, body_start = _extract_existing_search_path_header(lines)
        paths = _dedupe_preserve_order(existing_paths + [display_search_path])
        old_storage = [line for line in lines[:body_start]
                       if line.startswith((IDENTITY_PREFIX, OBSERVATION_PREFIX))]
        body = lines[body_start:]
        new_lines = _header_lines(prefix_name, paths)
        new_lines.extend(merge_storage_headers(old_storage, storage_header))
        if body and (new_lines[-1].strip() or body[0].strip()):
            new_lines.append("\n")
        new_lines.extend(body)
        _atomic_rewrite_log(log_file, new_lines)


@dataclass
class LogPaths:
    dead_end: str
    duplicate: str
    complete_paths: str
    groups: str
    conflicts: str
    show_metadata: str
    tag_success: str
    tag_error: str
    tag_legacy: str = ""

    @property
    def tag(self) -> str:
        # Compatibility: older code/tests that ask for paths.tag receive the
        # success tag log. New code should use tag_success/tag_error.
        return self.tag_success


class LogManager:
    def __init__(self, tlo_home):
        self.tlo_home = tlo_home
        self.logs_dir = ensure_logs_dir(tlo_home)
        self.tlo_dbs_dir = self._tlo_dbs_dir()
        self.artist_sqlite_db_file = os.path.join(self.tlo_dbs_dir, ARTIST_SQLITE_DB_FILENAME)
        self.venue_sqlite_db_file = os.path.join(self.tlo_dbs_dir, VENUE_SQLITE_DB_FILENAME)
        self.search_counter = 0
        self.current_scope_label = ""
        self.current_log_token = ""

        self.paths = LogPaths("", "", "", "", "", "", "", "")
        self._dead_end_logger = self._null_logger("deadEndLog")
        self._duplicate_logger = self._null_logger("duplicatesLog")
        self._complete_paths_logger = self._null_logger("completePathLog")
        self._groups_logger = self._null_logger("groupsLog")
        self._conflicts_logger = self._null_logger("conflictLog")
        self._show_metadata_logger = self._null_logger("showMetadataLog")
        self._tag_success_logger = self._null_logger("tagSuccessLog")
        self._tag_error_logger = self._null_logger("tagErrorLog")
        self._tag_logger = self._tag_success_logger
        self.tag_reason_counts = {}
        self._emitting_tag_reason_summary = False

    def _sanitize_scope_label(self, label):
        cleaned = str(label or "search").strip()
        if not cleaned:
            cleaned = "search"

        cleaned = cleaned.replace("/", "_").replace("\\", "_")
        cleaned = cleaned.replace(":", "_")
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned).strip("_.-")
        return cleaned or "search"

    def _build_log_file(self, prefix, token):
        return _log_path_for_prefix(self.logs_dir, prefix, token)

    def _tlo_dbs_dir(self):
        db_dir = os.path.join(self.tlo_home, TLO_DBS_DIRNAME)
        os.makedirs(db_dir, exist_ok=True)
        return db_dir

    def _null_logger(self, logger_name):
        logger = logging.getLogger(f"{logger_name}:null:{id(self)}")
        logger.handlers.clear()
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.addHandler(logging.NullHandler())
        return logger

    def _configure_logger(self, logger_name, log_file, mode="w"):
        logger = logging.getLogger(f"{logger_name}:{log_file}")
        # removeHandler() alone does not close FileHandler streams. On Windows
        # they keep prior token logs locked and break later atomic re-inventory.
        for previous in tuple(logger.handlers):
            logger.removeHandler(previous)
            previous.close()
        logger.setLevel(logging.INFO)
        logger.propagate = False
        safe_mode = "a" if str(mode or "w").lower().startswith("a") else "w"
        handler = logging.FileHandler(log_file, mode=safe_mode, encoding="utf-8", errors="backslashreplace")
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        return logger

    def _close_scope_handlers(self):
        """Release all old scope streams before changing the active token."""
        for logger in (
            self._dead_end_logger, self._duplicate_logger,
            self._complete_paths_logger, self._groups_logger,
            self._conflicts_logger, self._show_metadata_logger,
            self._tag_success_logger, self._tag_error_logger,
        ):
            for handler in tuple(logger.handlers):
                logger.removeHandler(handler)
                handler.close()

    def _switch_to_scope(self, scope_label, token, search_path, log_mode="w", storage_header=""):
        self._close_scope_handlers()
        if not str(log_mode or 'w').lower().startswith('a'):
            archive_folder_operations(self.tlo_home, [str(token or '')])
        self.current_scope_label = sanitize_scope_label(scope_label)
        self.current_log_token = str(token or "")
        self.paths = LogPaths(
            dead_end=self._build_log_file(LOG_FILE_PREFIXES["dead_end"], self.current_log_token),
            duplicate=self._build_log_file(LOG_FILE_PREFIXES["duplicate"], self.current_log_token),
            complete_paths=self._build_log_file(LOG_FILE_PREFIXES["complete_paths"], self.current_log_token),
            groups=self._build_log_file(LOG_FILE_PREFIXES["groups"], self.current_log_token),
            conflicts=self._build_log_file(LOG_FILE_PREFIXES["conflicts"], self.current_log_token),
            show_metadata=self._build_log_file(LOG_FILE_PREFIXES["show_metadata"], self.current_log_token),
            tag_success=self._build_log_file(LOG_FILE_PREFIXES["tag_success"], self.current_log_token),
            tag_error=self._build_log_file(LOG_FILE_PREFIXES["tag_error"], self.current_log_token),
            tag_legacy=self._build_log_file(LOG_FILE_PREFIXES["tag_legacy"], self.current_log_token),
        )
        append_mode = str(log_mode or "w").lower().startswith("a")
        prefix_by_attr = [
            (self.paths.dead_end, "deadEndLog"),
            (self.paths.duplicate, "duplicatesLog"),
            (self.paths.complete_paths, "completePathLog"),
            (self.paths.groups, "groupsLog"),
            (self.paths.conflicts, "conflictLog"),
            (self.paths.show_metadata, "showMetadataLog"),
            (self.paths.tag_success, "tagSuccessLog"),
            (self.paths.tag_error, "tagErrorLog"),
        ]
        if append_mode:
            for log_file, prefix_name in prefix_by_attr:
                _ensure_appended_log_header(log_file, prefix_name, search_path, storage_header)

        self._dead_end_logger = self._configure_logger("deadEndLog", self.paths.dead_end, log_mode)
        self._duplicate_logger = self._configure_logger("duplicatesLog", self.paths.duplicate, log_mode)
        self._complete_paths_logger = self._configure_logger("completePathLog", self.paths.complete_paths, log_mode)
        self._groups_logger = self._configure_logger("groupsLog", self.paths.groups, log_mode)
        self._conflicts_logger = self._configure_logger("conflictLog", self.paths.conflicts, log_mode)
        self._show_metadata_logger = self._configure_logger("showMetadataLog", self.paths.show_metadata, log_mode)
        self._tag_success_logger = self._configure_logger("tagSuccessLog", self.paths.tag_success, log_mode)
        self._tag_error_logger = self._configure_logger("tagErrorLog", self.paths.tag_error, log_mode)
        self._tag_logger = self._tag_success_logger
        if not append_mode:
            self._dead_end_logger.info(_descriptive_header("deadEndLog", search_path))
            self._duplicate_logger.info(_descriptive_header("duplicatesLog", search_path))
            self._complete_paths_logger.info(_descriptive_header("completePathLog", search_path))
            self._groups_logger.info(_descriptive_header("groupsLog", search_path))
            self._conflicts_logger.info(_descriptive_header("conflictLog", search_path))
            self._show_metadata_logger.info(_descriptive_header("showMetadataLog", search_path))
            self._tag_success_logger.info(_descriptive_header("tagSuccessLog", search_path))
            self._tag_error_logger.info(_descriptive_header("tagErrorLog", search_path))

    def start_search_path(self, search_path, index=None, log_token=None, volume_label="", log_mode="w", display_full_path=False, refresh_storage=True):
        self.search_counter = index or 0
        scope_label = sanitize_scope_label(search_path)
        token = str(log_token or self.search_counter or "0")
        from tlo_storage_identities import stored_path, storage_log_header
        storage_header = storage_log_header(self.tlo_home, search_path, volume_label, refresh=refresh_storage)
        canonical_path = stored_path(self.tlo_home, volume_label, search_path) if volume_label else search_path
        display_search_path = str(search_path) if display_full_path else format_log_volume_path(volume_label, canonical_path)
        append_mode = str(log_mode or "w").lower().startswith("a")
        self._switch_to_scope(scope_label, token, display_search_path, log_mode=log_mode, storage_header=storage_header)
        if not append_mode:
            self.complete_paths("SEARCH_PATH: %s", display_search_path)
            self.groups("SEARCH_PATH: %s", display_search_path)
            self.conflicts("SEARCH_PATH: %s", display_search_path)
            self.show_metadata("SEARCH_PATH: %s", display_search_path)
            self.tag_success("SEARCH_PATH: %s", display_search_path)
            self.tag_error("SEARCH_PATH: %s", display_search_path)
            if storage_header:
                for logger in (self._dead_end_logger, self._duplicate_logger,
                               self._complete_paths_logger, self._groups_logger,
                               self._conflicts_logger, self._show_metadata_logger,
                               self._tag_success_logger, self._tag_error_logger):
                    logger.info("%s", storage_header.rstrip("\n"))

    def _safe_log(self, logger, message, args=()):
        text = escape_structured_log_text(_format_logger_message(message, args))
        logger.info("%s", text)

    def dead_end(self, message, *args):
        self._safe_log(self._dead_end_logger, message, args)

    def duplicate(self, message, *args):
        self._safe_log(self._duplicate_logger, message, args)

    def complete_paths(self, message, *args):
        self._safe_log(self._complete_paths_logger, message, args)

    def groups(self, message, *args):
        self._safe_log(self._groups_logger, message, args)

    def conflicts(self, message, *args):
        self._safe_log(self._conflicts_logger, message, args)

    def show_metadata(self, message, *args):
        self._safe_log(self._show_metadata_logger, message, args)

    def tag_success(self, message, *args):
        from tlo_storage_identities import folder_operation_identity_line
        line = _format_logger_message(message, args)
        try:
            evidence = folder_operation_identity_line(self.tlo_home, line)
        except Exception as exc:
            # A completed rename must not be reported as a failed filesystem
            # operation because its separate Reverse evidence could not be read.
            # Do not emit an actionable Reverse entry without that evidence.
            from tlo_storage_identities import folder_operation_key
            key = folder_operation_key(line)
            if not key or key[0] != "RENAME_COMPLIANTLY":
                raise
            from tlo_diagnostics import debug_suppressed_exception
            debug_suppressed_exception("committed rename storage history", exc)
            endpoints = line.partition(": ")[2]
            destination = endpoints.partition(" -> ")[2]
            self._safe_log(self._tag_success_logger, "RENAME_COMPLIANTLY_COMPLETED_WITHOUT_HISTORY: %s", (endpoints,))
            self.tag_error("WARN_RENAME_HISTORY: %s | rename succeeded; Reverse evidence unavailable: %s", destination, exc)
            return
        if evidence:
            self._tag_success_logger.info("%s", evidence.rstrip("\n"))
        self._safe_log(self._tag_success_logger, message, args)

    def tag_error(self, message, *args):
        text = escape_structured_log_text(_format_logger_message(message, args))
        self.record_tag_reason_line(text)
        self._tag_error_logger.info("%s", text)

    def record_tag_reason_line(self, line):
        if getattr(self, "_emitting_tag_reason_summary", False):
            return
        code = _tag_reason_code_from_line(line)
        if not code:
            return
        self.tag_reason_counts[code] = int(self.tag_reason_counts.get(code, 0) or 0) + 1

    def tag(self, message, *args):
        text = escape_structured_log_text(_format_logger_message(message, args))
        if _tag_line_is_error(text):
            self.record_tag_reason_line(text)
            self._tag_error_logger.info("%s", text)
        else:
            self.tag_success(message, *args)


def setup_logging(config):
    config.logs = LogManager(config.TLOHome)
    config.tlo_dbs_dir = config.logs.tlo_dbs_dir
    config.logs_dir = config.logs.logs_dir
    config.artist_sqlite_db_file = config.logs.artist_sqlite_db_file
    config.venue_sqlite_db_file = config.logs.venue_sqlite_db_file
    return config.logs
