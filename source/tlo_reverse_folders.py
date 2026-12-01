"""Folder-only reversal for logged TLO rename/copy/copy-delete operations."""
from __future__ import annotations

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
import re
import shutil
import stat
from typing import Callable, Iterable, Optional

from logging_lib import ensure_logs_dir
from tlo_file_listing import scandir_matching_files
from tlo_path_inputs import normalize_platform_input_path, resolve_tlo_home, strip_optional_quotes


class ReverseFoldersError(RuntimeError):
    pass


_TRANSFER_RE = re.compile(
    r"^(?P<code>TAG_COPY_DELETE_(?:MOVE|COPY)|TAG_COPY|RENAME_COMPLIANTLY):\s+"
    r"(?P<source>.+?)\s+->\s+(?P<destination>.+?)\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FolderOperation:
    log_path: str
    line_number: int
    code: str
    source: str
    destination: str
    completed_ns: int | None = None
    copy_manifest: dict | None = None
    master_history: dict | None = None

    @property
    def operation(self) -> str:
        code = self.code.upper()
        if code == "RELATIONSHIP_MASTER":
            return "relationship-master"
        if code.startswith("TAG_COPY_DELETE_"):
            return "copy-delete"
        if code == "TAG_COPY":
            return "copy"
        return "rename"


@dataclass(frozen=True)
class ReversePlan:
    tlo_home: str
    requested_path: str
    log_path: str
    operations: tuple[FolderOperation, ...]
    skipped_log_lines: int = 0


@dataclass
class ReverseFoldersResult:
    planned: int = 0
    reversed: int = 0
    already_reversed: int = 0
    conflicts: int = 0
    skipped: int = 0
    errors: int = 0
    messages: list[str] | None = None

    def __post_init__(self) -> None:
        if self.messages is None:
            self.messages = []


def _norm(value: str) -> str:
    raw = strip_optional_quotes(value or "").strip()
    if not raw:
        return ""
    return os.path.normpath(normalize_platform_input_path(raw))


def _key(value: str) -> str:
    return os.path.normcase(os.path.normpath(value))


def _same_or_under(path_name: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.abspath(path_name), os.path.abspath(root)]) == os.path.abspath(root)
    except (ValueError, OSError):
        return False


def _related(path_name: str, requested: str) -> bool:
    return _key(path_name) == _key(requested) or _same_or_under(path_name, requested) or _same_or_under(requested, path_name)


def _candidate_tag_logs(tlo_home: str) -> list[str]:
    logs_dir = os.path.join(tlo_home, "logs")
    found: list[str] = []
    for pattern in ("tags*.txt", "tag*.log", "folderOperations.log"):
        found.extend(scandir_matching_files(logs_dir, pattern))
    return sorted({os.path.normpath(p) for p in found if os.path.isfile(p)})


def operations_from_log(log_path: str, skipped: list | None = None) -> list[FolderOperation]:
    from tlo_storage_identities import OPERATION_PREFIX, _validated_operation, StorageIdentityError
    from dataclasses import replace
    result = []
    stamps = {}
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as infile:
            for line_number, raw in enumerate(infile, start=1):
                try:
                    if raw.startswith(OPERATION_PREFIX):
                        record = _validated_operation(json.loads(raw[len(OPERATION_PREFIX):]))
                        if record["code"] == "TAG_COPY":
                            key = (_key(_norm(record["source"])), _key(_norm(record["destination"])))
                            bucket = stamps.setdefault(key, (set(), {}))
                            if "recorded_ns" in record:
                                bucket[0].add(record["recorded_ns"])
                            if "completed_ns" in record:
                                stamp = record["completed_ns"]
                                manifest = record.get("copy_manifest")
                                if stamp in bucket[1] and bucket[1][stamp] != manifest:
                                    bucket[0].add(-1)  # contradictory completion evidence
                                bucket[1][stamp] = manifest
                        continue
                    match = _TRANSFER_RE.match(raw.strip())
                    if not match:
                        continue
                    source = _norm(match.group("source"))
                    destination = _norm(match.group("destination"))
                    if not source or not destination:
                        raise ValueError("missing endpoint")
                    result.append(FolderOperation(log_path, line_number, match.group("code").upper(), source, destination))
                except (ValueError, OSError, StorageIdentityError, KeyError, TypeError):
                    if skipped is not None:
                        skipped.append(line_number)
    except OSError:
        return []
    # Archive deduplication may leave several distinct events for the same
    # paths. Never choose a timestamp from another copy of those paths.
    for index, operation in enumerate(result):
        if operation.code == "TAG_COPY":
            started, completed = stamps.get((_key(operation.source), _key(operation.destination)), (set(), {}))
            if len(started) == len(completed) == 1 and min(started) <= min(completed):
                result[index] = replace(operation, completed_ns=min(completed), copy_manifest=completed[min(completed)])
    return result


def _operation_is_current(op: FolderOperation) -> bool:
    if op.master_history:
        from tlo_relationship_reverse import master_state
        home = os.path.dirname(os.path.dirname(os.path.dirname(op.log_path)))
        return master_state(home, op.master_history)[0] == "current"
    src = os.path.isdir(op.source)
    dst = os.path.isdir(op.destination)
    if op.operation == "copy":
        return src and dst
    return dst and not os.path.exists(op.source)


def _operation_is_already_reversed(op: FolderOperation) -> bool:
    if op.master_history:
        from tlo_relationship_reverse import master_state
        home = os.path.dirname(os.path.dirname(os.path.dirname(op.log_path)))
        return master_state(home, op.master_history)[0] == "restored"
    src = os.path.isdir(op.source)
    dst = os.path.exists(op.destination)
    if op.operation == "copy":
        return src and not dst
    return src and not dst


def _matching_operations(log_path: str, requested_path: str, skipped=None) -> list[FolderOperation]:
    return [op for op in operations_from_log(log_path, skipped) if _related(op.source, requested_path) or _related(op.destination, requested_path)]


def prepare_reverse_plan(
    path: str,
    *,
    tlo_home: str = "",
    my_tlo: str = "",
    log_path: str = "",
) -> ReversePlan:
    resolved_home = resolve_tlo_home(tlo_home=tlo_home, my_tlo=my_tlo, error_type=ReverseFoldersError, app_name="tlo-reverse")
    requested = _norm(path)
    if not requested or not os.path.isabs(requested):
        raise ReverseFoldersError("Path must be a fully qualified folder path.")

    from tlo_relationship_reverse import master_history_paths, load_master_history, master_state
    master_ops = []
    for history in master_history_paths(resolved_home):
        if log_path and _key(_norm(log_path)) != _key(history):
            continue
        try:
            payload = load_master_history(resolved_home, history)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        final = payload["final_path"]
        if _related(final, requested) or any(_related(row["original"], requested) for row in payload["members"]):
            master_ops.append(FolderOperation(history, 1, "RELATIONSHIP_MASTER", final, final,
                                              master_history=payload))
    # Restored histories are historical evidence, not active operations.
    # An explicit history log can still be inspected after restoration.
    pending_masters = [op for op in master_ops
                       if master_state(resolved_home, op.master_history)[0] != "restored"]
    selected = master_ops if log_path and master_ops else pending_masters
    if selected:
        if len({op.destination for op in selected}) != len(selected):
            raise ReverseFoldersError("Multiple relationship master histories match; select the specific history log.")
        if not log_path:
            # Ordinary operations outside a master are independently reversible.
            # Never silently drop them from a broad-root selection.
            ordinary = [op for candidate in _candidate_tag_logs(resolved_home)
                        for op in _matching_operations(candidate, requested)
                        if _operation_is_current(op)]
            independent = [op for op in ordinary if not any(
                _related(op.destination, master.destination) or
                any(_related(op.destination, row["original"]) for row in master.master_history["members"])
                for master in selected)]
            if independent:
                raise ReverseFoldersError("Both relationship masters and ordinary operations match. "
                                          "Select a narrower folder or specify the history with --log.")
        return ReversePlan(resolved_home, requested, selected[0].log_path, tuple(selected))
    skipped = []
    if log_path:
        chosen = _norm(log_path)
        if not os.path.isfile(chosen):
            raise ReverseFoldersError(f"Specified log does not exist: {chosen}")
        ops = _matching_operations(chosen, requested, skipped)
        if not ops:
            raise ReverseFoldersError("The specified log contains no folder operation matching the requested path.")
        return ReversePlan(resolved_home, requested, chosen, tuple(ops), len(skipped))

    candidates: list[tuple[str, list[FolderOperation], int, float, int]] = []
    for candidate in _candidate_tag_logs(resolved_home):
        candidate_skipped = []
        ops = _matching_operations(candidate, requested, candidate_skipped)
        if not ops:
            continue
        current_count = sum(1 for op in ops if _operation_is_current(op))
        already_count = sum(1 for op in ops if _operation_is_already_reversed(op))
        active_score = current_count * 100 + already_count
        try:
            mtime = os.path.getmtime(candidate)
        except OSError:
            mtime = 0.0
        candidates.append((candidate, ops, active_score, mtime, len(candidate_skipped)))

    if not candidates:
        exact_restored = [op for op in master_ops if _key(op.destination) == _key(requested)]
        if len(exact_restored) == 1:
            return ReversePlan(resolved_home, requested, exact_restored[0].log_path, tuple(exact_restored))
        raise ReverseFoldersError(f"No logged folder operation matches: {requested}")

    # Existing destination/source state identifies the run in normal cases.
    best_score = max(item[2] for item in candidates)
    best = [item for item in candidates if item[2] == best_score]
    if best_score == 0:
        raise ReverseFoldersError(
            "Matching historical log entries were found, but none match the current folder state. "
            "Nothing was selected automatically. Use a narrower path or --log."
        )

    # If more than one run is still active for the same broad path, never guess.
    active_best = [item for item in best if any(_operation_is_current(op) for op in item[1])]
    if len(active_best) > 1:
        # A historical archive and a still-active token log may contain the
        # same operation.  Treat exact duplicate identities as one record.
        def identities(item):
            return {(op.code.upper(), _key(op.source), _key(op.destination)) for op in item[1]
                    if _operation_is_current(op)}
        if all(identities(item) == identities(active_best[0]) for item in active_best):
            active_best = [max(active_best, key=lambda item: (
                os.path.basename(item[0]) != 'folderOperations.log', item[3]))]
    if len(active_best) > 1:
        names = ", ".join(os.path.basename(item[0]) for item in sorted(active_best, key=lambda x: x[3], reverse=True))
        raise ReverseFoldersError(
            "More than one logged run matches the requested path and current folder state: " + names + ". Use a narrower path or --log."
        )
    chosen = active_best[0] if active_best else max(best, key=lambda item: item[3])
    return ReversePlan(resolved_home, requested, chosen[0], tuple(chosen[1]), chosen[4])


def _raise_walk_error(error: OSError) -> None:
    raise error


def _os_sidecar(name: str) -> bool:
    leaf = name.casefold()
    return (leaf in {".ds_store", "thumbs.db", "desktop.ini"} or leaf.startswith("._")
            or bool(re.fullmatch(r"albumart(?:small|_.*)?\.(?:jpg|jpeg|png)", leaf)))


def _relative_file_names(root: str) -> set[str]:
    found: set[str] = set()
    for current, _dirs, files in os.walk(root, onerror=_raise_walk_error):
        for name in files:
            full = os.path.join(current, name)
            if _os_sidecar(name) and not os.path.islink(full):
                continue
            found.add(os.path.normcase(os.path.normpath(os.path.relpath(os.path.join(current, name), root))))
    return found


def _same_filesystem(path_name: str, parent: str) -> bool:
    return os.stat(path_name).st_dev == os.stat(parent).st_dev


def _sha256(path_name: str) -> str:
    digest = hashlib.sha256()
    with open(path_name, "rb") as infile:
        for block in iter(lambda: infile.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _tree_manifest_preserving_symlinks(root: str):
    directories: set[str] = set()
    files: dict[str, tuple[int, str]] = {}
    links: dict[str, str] = {}
    for current, dir_names, file_names in os.walk(root, topdown=True, followlinks=False, onerror=_raise_walk_error):
        for name in list(dir_names):
            full = os.path.join(current, name)
            relative = os.path.normcase(os.path.normpath(os.path.relpath(full, root)))
            if os.path.islink(full):
                links[relative] = os.readlink(full)
                dir_names.remove(name)
            else:
                directories.add(relative)
        for name in file_names:
            full = os.path.join(current, name)
            relative = os.path.normcase(os.path.normpath(os.path.relpath(full, root)))
            if os.path.islink(full):
                links[relative] = os.readlink(full)
                continue
            if not os.path.isfile(full):
                raise OSError(f"unsupported non-file entry during reversal verification: {full}")
            files[relative] = (os.path.getsize(full), _sha256(full))
    return directories, files, links


def _trees_exactly_match_preserving_symlinks(left_root: str, right_root: str) -> bool:
    try:
        return _tree_manifest_preserving_symlinks(left_root) == _tree_manifest_preserving_symlinks(right_root)
    except OSError:
        return False


def copy_completion_manifest(root: str) -> dict:
    """Immutable content manifest of a successful copy; no directory time or ctime."""
    result = {}
    def ordinary(path):
        info = os.stat(path, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            raise OSError(f"Linked path cannot be safely removed by Reverse: {path}")
        return info
    if not stat.S_ISDIR(ordinary(root).st_mode):
        raise OSError(f"Copy folder does not exist: {root}")
    for current, dirs, files in os.walk(root, topdown=True, onerror=_raise_walk_error, followlinks=False):
        for name in dirs:
            full = os.path.join(current, name)
            if not stat.S_ISDIR(ordinary(full).st_mode):
                raise OSError(f"Unsupported folder entry: {full}")
            result[os.path.relpath(full, root).replace(os.sep, "/")] = ["directory"]
        for name in files:
            full = os.path.join(current, name)
            before = ordinary(full)
            if not stat.S_ISREG(before.st_mode):
                raise OSError(f"Unsupported file entry: {full}")
            if _os_sidecar(name):
                continue
            digest = _sha256(full)
            after = ordinary(full)
            if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                raise OSError(f"File changed while recording copy evidence: {full}")
            result[os.path.relpath(full, root).replace(os.sep, "/")] = ["file", after.st_size, digest]
    return result


def _possible_post_copy_replacements(op: FolderOperation) -> list[str]:
    """Compare content, not OS metadata; keep legacy timestamp checks fail-closed."""
    if op.copy_manifest is not None:
        current = copy_completion_manifest(op.destination)
        return sorted(path for path in current.keys() | op.copy_manifest.keys()
                      if current.get(path) != op.copy_manifest.get(path))
    if op.completed_ns is None:
        return []
    # Build 749 evidence predates content manifests. Keep the conservative
    # original check rather than guessing whether a timestamp change was safe.
    cutoff = op.completed_ns
    suspicious = []
    for root, dirs, files in os.walk(op.destination, onerror=_raise_walk_error, followlinks=False):
        for destination in [root, *(os.path.join(root, name) for name in dirs + files)]:
            if destination != root and _os_sidecar(os.path.basename(destination)) and not os.path.islink(destination):
                continue
            info = os.stat(destination, follow_symlinks=False)
            if info.st_mtime_ns > cutoff or (os.name != "nt" and info.st_ctime_ns > cutoff) or (os.name == "nt" and getattr(info, "st_birthtime_ns", info.st_ctime_ns) > cutoff):
                relative = os.path.relpath(destination, op.destination)
                suspicious.append("the folder itself" if relative == "." else relative)
    return sorted(set(suspicious))


def _append_audit(tlo_home: str, lines: Iterable[str]) -> str:
    target = os.path.join(ensure_logs_dir(tlo_home), "reverseFolders.log")
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %I:%M:%S %p %Z").lstrip("0")
    with open(target, "a", encoding="utf-8", newline="\n") as out:
        out.write(f"Reverse Folders | {stamp}\n")
        for line in lines:
            out.write(str(line).rstrip("\r\n") + "\n")
        out.write("\n")
    return target


def _reverse_partial_path(source: str) -> str:
    """Return the pruned TLO-owned sibling used for cross-filesystem restore."""
    source = os.path.normpath(str(source or ""))
    parent = os.path.dirname(source)
    leaf = os.path.basename(source) or "TLO"
    return os.path.join(parent, f".tlo-restore-{leaf}")


def reverse_folder_operations(
    plan: ReversePlan,
    *,
    dry_run: bool = False,
    emit: Optional[Callable[[str], None]] = None,
    confirm_unrecorded: Optional[Callable[[str], bool]] = None,
) -> ReverseFoldersResult:
    result = ReverseFoldersResult(planned=len(plan.operations))
    audit = [
        f"Requested path: {plan.requested_path}",
        f"Selected log: {plan.log_path}",
        f"Operations: {len(plan.operations)}",
        f"Dry run: {'yes' if dry_run else 'no'}",
    ]

    def report(text: str) -> None:
        result.messages.append(text)
        audit.append(text)
        if emit:
            emit(text)

    if plan.skipped_log_lines:
        report(f"Skipped {plan.skipped_log_lines} unsupported or malformed log evidence line(s) in {os.path.basename(plan.log_path)}.")
    # Reverse deepest destinations first so nested mappings cannot invalidate parents.
    operations = sorted(plan.operations, key=lambda op: (op.destination.count(os.sep), op.line_number), reverse=True)
    from tlo_storage_identities import check_folder_operation
    verified = {}
    for op in operations:
        if op.master_history:
            from tlo_relationship_reverse import restore_master
            try:
                state, reason = restore_master(plan.tlo_home, op.master_history, dry_run=dry_run)
                if state == "restored":
                    result.already_reversed += 1
                    report(f"ALREADY_REVERSED: relationship master {op.destination}")
                elif state == "conflict":
                    result.conflicts += 1
                    report(f"CONFLICT: relationship master {op.destination} | {reason}")
                else:
                    result.reversed += 1
                    report(("WOULD_RESTORE" if dry_run else "RESTORED") + f" relationship master {op.destination}")
                    for row in op.master_history["members"]:
                        report(f"  {row['staged_name']} -> {row['original']}")
                    if not dry_run:
                        report("Run Full Inventory on the restored paths to refresh existing Search and setlist associations.")
            except (OSError, ValueError, RuntimeError) as exc:
                result.errors += 1
                report(f"ERROR: relationship master {op.destination} | {exc}")
            continue
        src_exists = os.path.isdir(op.source)
        dst_exists = os.path.isdir(op.destination)
        prefix = f"{op.operation.upper()} line {op.line_number}"

        if _operation_is_already_reversed(op):
            result.already_reversed += 1
            report(f"ALREADY_REVERSED: {prefix}: {op.destination} -> {op.source}")
            continue

        try:
            from tlo_relationship_reverse import guard_master_directory_move
            guard_master_directory_move(plan.tlo_home, op.destination, op.source if op.operation != "copy" else "",
                                        retire_restored=not dry_run)
        except OSError as exc:
            result.conflicts += 1
            report(f"CONFLICT: {prefix}: {exc}")
            continue

        try:
            if not check_folder_operation(plan.tlo_home, op.code, op.source, op.destination, verified, evidence_path=plan.log_path, confirm_unrecorded=confirm_unrecorded):
                result.conflicts += 1
                reason = verified.get("operation-conflict-reason", "Logged storage identity cannot be verified")
                report(f"CONFLICT: {reason}; folders left untouched | {op.source} | {op.destination}")
                continue
        except Exception as exc:
            result.errors += 1
            report(f"ERROR: storage identity verification failed; folders left untouched | {exc}")
            continue
        if op.operation == "copy":
            if (_same_or_under(op.source, op.destination) or _same_or_under(op.destination, op.source)
                    or os.path.islink(op.source) or os.path.islink(op.destination)):
                result.conflicts += 1
                report(f"CONFLICT: {prefix}: original/copy overlap or are linked; folders left untouched | {op.destination}")
                continue
            if not src_exists or not dst_exists:
                result.skipped += 1
                report(f"SKIPPED: {prefix}: expected both original and copied folder to exist | {op.source} | {op.destination}")
                continue
            # Tag Copy may change the copied audio tags, so only compare the
            # original's relative file names; verify the copy against its own
            # successful-completion evidence instead.
            if op.completed_ns is None:
                result.conflicts += 1
                report(f"CONFLICT: {prefix}: no reliable copy-completion evidence (legacy, incomplete or ambiguous copy). Review the copy and delete it manually only if no longer needed | {op.destination}")
                continue
            try:
                if _relative_file_names(op.source) != _relative_file_names(op.destination):
                    result.conflicts += 1
                    report(f"CONFLICT: {prefix}: copy contents no longer have the same relative file set; copy left untouched | {op.destination}")
                    continue
                suspicious = _possible_post_copy_replacements(op)
                if suspicious:
                    result.conflicts += 1
                    sample = ", ".join(suspicious[:5])
                    suffix = "" if len(suspicious) <= 5 else f" (+{len(suspicious) - 5} more)"
                    report(
                        f"CONFLICT: {prefix}: " + ("Copy contents changed since completion" if op.copy_manifest is not None else "Legacy timestamp evidence cannot prove the copy is unchanged") + "; copy left untouched | "
                        f"{sample}{suffix} | {op.destination}"
                    )
                    continue
            except OSError as exc:
                result.errors += 1
                report(f"ERROR: {prefix}: {exc}")
                continue
            if dry_run:
                result.reversed += 1
                report(f"WOULD_REMOVE_COPY: {op.destination} (original retained at {op.source})")
                continue
            try:
                shutil.rmtree(op.destination)
                result.reversed += 1
                report(f"REMOVED_COPY: {op.destination} (original retained at {op.source})")
            except (OSError, ReverseFoldersError, shutil.Error) as exc:
                result.errors += 1
                report(f"ERROR: {prefix}: {exc}")
            continue

        if src_exists and dst_exists:
            result.conflicts += 1
            report(f"CONFLICT: {prefix}: original and destination both exist; left untouched | {op.destination} -> {op.source}")
            continue
        if not dst_exists:
            result.skipped += 1
            report(f"SKIPPED: {prefix}: logged destination is absent | {op.destination}")
            continue

        parent = os.path.dirname(op.source)
        if dry_run:
            result.reversed += 1
            report(f"WOULD_RESTORE_{op.operation.upper()}: {op.destination} -> {op.source}")
            continue
        try:
            os.makedirs(parent, exist_ok=True)
            if os.path.lexists(op.source):
                raise ReverseFoldersError("original path appeared during reversal")
            same_fs = _same_filesystem(op.destination, parent)
            if same_fs:
                os.rename(op.destination, op.source)
            else:
                temp = _reverse_partial_path(op.source)
                if os.path.lexists(temp):
                    raise ReverseFoldersError(f"temporary reverse path already exists: {temp}")
                shutil.copytree(op.destination, temp, symlinks=True)
                if not _trees_exactly_match_preserving_symlinks(op.destination, temp):
                    shutil.rmtree(temp, ignore_errors=True)
                    raise ReverseFoldersError("cross-filesystem reverse verification failed")
                os.rename(temp, op.source)
                shutil.rmtree(op.destination)
            result.reversed += 1
            report(f"RESTORED_{op.operation.upper()}: {op.destination} -> {op.source}")
        except (OSError, ReverseFoldersError, shutil.Error) as exc:
            result.errors += 1
            report(f"ERROR: {prefix}: {exc}")

    report(
        f"Complete: planned={result.planned} reversed={result.reversed} already_reversed={result.already_reversed} "
        f"conflicts={result.conflicts} skipped={result.skipped} errors={result.errors}"
    )
    _append_audit(plan.tlo_home, audit)
    return result
