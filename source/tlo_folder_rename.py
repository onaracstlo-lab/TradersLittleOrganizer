"""Shared helpers for exact-case folder renames."""

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

import os
import uuid
import ctypes
import errno
import sys

from tlo_diagnostics import debug_suppressed_exception


def folder_name_write_needed(source_root: str, target_leaf: str) -> bool:
    """Return True when the intended folder path differs byte-for-byte in name.

    Do not use os.path.normcase() here.  On Windows it lowercases both paths and
    would incorrectly suppress capitalization-only compliant renames.
    """
    source = os.path.normpath(str(source_root or ""))
    target = str(target_leaf or "").strip()
    if not source or not target:
        return False
    intended = os.path.normpath(os.path.join(os.path.dirname(source), target))
    return intended != source


def same_existing_entry(left: str, right: str) -> bool:
    """Return True when two existing spellings identify the same filesystem entry."""
    left_path = os.path.normpath(str(left or ""))
    right_path = os.path.normpath(str(right or ""))
    if not left_path or not right_path:
        return False
    if not os.path.lexists(left_path) or not os.path.lexists(right_path):
        return False
    try:
        return os.path.samefile(left_path, right_path)
    except (OSError, ValueError):
        return False


def _temporary_case_rename_path(source_root: str) -> str:
    parent = os.path.dirname(source_root)
    leaf = os.path.basename(source_root) or "TLO"
    for _ in range(50):
        candidate = os.path.join(parent, f".tlo-case-rename-{uuid.uuid4().hex}-{leaf}")
        if not os.path.lexists(candidate):
            return candidate
    raise OSError(f"Could not allocate temporary folder name beside {source_root}")


def _rename_noreplace(source: str, destination: str) -> None:
    """Atomic same-filesystem rename; never replace even an empty destination."""
    if os.name == "nt":
        os.rename(source, destination)  # Windows refuses existing destinations.
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux"):
        fn = getattr(libc, "renameat2", None)
        if fn is None:
            raise OSError(errno.ENOTSUP, "Atomic non-overwriting rename unavailable")
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        result = fn(-100, os.fsencode(source), -100, os.fsencode(destination), 1)  # RENAME_NOREPLACE
    elif sys.platform == "darwin":
        fn = getattr(libc, "renamex_np", None)
        if fn is None:
            raise OSError(errno.ENOTSUP, "Atomic non-overwriting rename unavailable")
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        result = fn(os.fsencode(source), os.fsencode(destination), 4)  # RENAME_EXCL
    else:
        raise OSError(errno.ENOTSUP, "Atomic non-overwriting rename unavailable")
    if result != 0:
        err = ctypes.get_errno()
        if err in {errno.EINVAL, errno.ENOTSUP, errno.ENOSYS}:
            raise OSError(err, "Filesystem does not support atomic no-overwrite rename; "
                               "use compatible storage or native Windows. Source retained.", destination)
        raise OSError(err, os.strerror(err), destination)


def rename_folder_exact_case(source_root: str, destination_root: str, *, no_replace: bool = False) -> str:
    """Rename a folder while reliably applying capitalization-only changes.

    On case-insensitive filesystems the differently-cased destination spelling
    can resolve to the source itself.  In that situation use a temporary sibling
    as an intermediate hop so the filesystem records the exact requested case.
    If the final hop fails, make a best-effort rollback to the original path.
    """
    source = os.path.normpath(str(source_root or ""))
    destination = os.path.normpath(str(destination_root or ""))
    if not source or not destination:
        raise OSError("Source and destination folder paths are required")
    if source == destination:
        return destination

    rename = _rename_noreplace if no_replace else os.rename
    if same_existing_entry(source, destination):
        temporary = _temporary_case_rename_path(source)
        rename(source, temporary)
        try:
            rename(temporary, destination)
        except OSError as exc:
            try:
                rename(temporary, source)
            except OSError as rollback_exc:
                debug_suppressed_exception("case-only folder rename rollback", rollback_exc)
                if os.path.lexists(temporary):
                    current = temporary
                elif os.path.lexists(destination):
                    current = destination
                elif os.path.lexists(source):
                    current = source
                else:
                    current = "<folder location could not be determined>"
                raise OSError(
                    "Rename failed and could not be undone; "
                    f"the folder is currently at {current}. "
                    f"Final rename error: {exc}. Rollback error: {rollback_exc}"
                ) from exc
            raise
    else:
        rename(source, destination)
    return destination
