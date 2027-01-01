"""Protect FLAC payload growth from interrupted in-place metadata resizing."""
import os
import shutil
import tempfile

from mutagen.flac import FLAC
from tlo_version import VERSION as _TLO_CANONICAL_VERSION

__version__ = _TLO_CANONICAL_VERSION


class _GrowthRequired(Exception):
    pass


def _fixed_padding(info):
    if info.padding < 0:
        raise _GrowthRequired()
    return info.padding


def save_audio_tags(audio, path):
    """Keep existing FLAC size if tags fit; atomically publish growth otherwise.

    Mutagen computes padding before resize_bytes. Refusing insufficient padding
    at this point leaves the original untouched. Existing non-FLAC paths retain
    their normal save semantics.
    """
    if not isinstance(audio, FLAC):
        audio.save()
        return
    try:
        audio.save(padding=_fixed_padding)
        return
    except _GrowthRequired:
        pass
    before = os.stat(path, follow_symlinks=False)
    if os.path.islink(path) or before.st_nlink != 1:
        raise OSError("FLAC tag growth requires an ordinary, singly-linked source")
    fd, temp = tempfile.mkstemp(prefix=".tlo-tag-growth-", suffix=".flac", dir=os.path.dirname(os.path.abspath(path)))
    os.close(fd)
    try:
        shutil.copy2(path, temp)
        audio.save(temp)
        # Windows requires a writable handle to flush file buffers.
        with open(temp, "r+b") as stream:
            os.fsync(stream.fileno())
        current = os.stat(path, follow_symlinks=False)
        if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_nlink) != (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_nlink):
            raise OSError("FLAC source changed during tag growth; source retained")
        os.replace(temp, path)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)
