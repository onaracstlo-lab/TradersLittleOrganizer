"""Windows FLAC growth and stage-specific inventory diagnostics."""
import errno
import os
from pathlib import Path

from mutagen.flac import FLAC
import pytest

import tlo_atomic_audio as atomic
import tlo_corruption as checks

pytestmark = pytest.mark.behavior


@pytest.fixture
def track(tmp_path):
    path = tmp_path / "Riverfront Park 01.flac"
    path.write_bytes((Path(__file__).parents[1] / "fixtures" / "build543_silence.flac").read_bytes())
    audio = FLAC(path)
    audio["artist"] = "Original"
    audio.save(padding=lambda _: 0)
    return str(path)


def test_writable_growth_flush_and_restore(track, monkeypatch):
    original = FLAC(track)
    synced = []
    real_sync = os.fsync

    def windows_sync(fd):
        # A zero-byte write checks descriptor access without changing content.
        assert os.write(fd, b"") == 0
        real_sync(fd)
        synced.append(True)

    monkeypatch.setattr(atomic.os, "fsync", windows_sync)
    assert checks.classify_audio_paths([track], check_tag_write=True) == ([], [])
    assert synced
    after = FLAC(track)
    assert dict(after) == dict(original)
    assert checks._TAG_TEST_KEY not in after
    assert after.info.md5_signature == original.info.md5_signature
    assert not list(Path(track).parent.glob(".tlo-tag-growth-*"))


def test_failed_sync_preserves_source_and_blocks_cleanup(track, monkeypatch):
    before = Path(track).read_bytes()

    def failed_sync(fd):
        raise OSError(errno.EBADF, "Bad file descriptor")

    monkeypatch.setattr(atomic.os, "fsync", failed_sync)
    result = checks.assess_group_corruption({"music_dirs": [str(Path(track).parent)]}, check_tag_write=True)
    assert result.unverifiable and result.action == "none" and not result.corrupt_files
    assert Path(track).read_bytes() == before
    assert not list(Path(track).parent.glob(".tlo-tag-growth-*"))
    message = checks.verification_skip_message("", result.unverifiable_details)
    assert "Temporary tag check" in message and "Bad file descriptor" in message
    assert "Deep Audio Check" not in message and "re-encode" not in message.lower()


@pytest.mark.parametrize("deep", [False, True])
def test_restore_failure_message(track, monkeypatch, deep):
    save = atomic.save_audio_tags

    def fail_restore(audio, path):
        if checks._TAG_TEST_KEY not in audio:
            raise OSError(errno.EBADF, "Bad file descriptor")
        save(audio, path)

    monkeypatch.setattr(atomic, "save_audio_tags", fail_restore)
    monkeypatch.setattr(checks, "_deep_audio_stream_status", lambda _: pytest.fail("decoder invoked"))
    bad, details = checks.classify_audio_paths([track], check_tag_write=True, deep_audio_check=deep)
    assert not bad and len(details) == 1
    message = checks.verification_skip_message("", details * 22)
    assert "Temporary tag restoration" in message and "Bad file descriptor" in message
    assert track in message and "+21 more" in message and "skipped" in message
    assert "Deep Audio Check" not in message and "STREAMINFO" not in message


def test_deep_checker_inconclusive(track, monkeypatch):
    monkeypatch.setattr(checks, "_deep_audio_stream_status", lambda _: None)
    bad, details = checks.classify_audio_paths([track], deep_audio_check=True)
    message = checks.verification_skip_message("", details)
    assert not bad and "Deep Audio Check" in message and track in message
    assert "re-encode" not in message.lower()


def test_flac_without_padding_block(track, monkeypatch):
    """Reproduce the second growth attempt seen on the reported FLAC layout."""
    path = Path(track)
    data = path.read_bytes()
    offset = 4
    previous = 0
    while not data[offset] & 128:
        previous = offset
        offset += 4 + int.from_bytes(data[offset + 1:offset + 4], "big")
    # Strip the final padding block and mark the preceding metadata block last.
    assert previous and data[offset] & 127 == 1
    end = offset + 4 + int.from_bytes(data[offset + 1:offset + 4], "big")
    path.write_bytes(data[:previous] + bytes([data[previous] | 128]) + data[previous + 1:offset] + data[end:])
    original = FLAC(path)
    sync = os.fsync

    def require_write(fd):
        os.write(fd, b"")
        sync(fd)

    monkeypatch.setattr(atomic.os, "fsync", require_write)
    assert checks.classify_audio_paths([track], check_tag_write=True) == ([], [])
    assert dict(FLAC(path)) == dict(original)
    assert FLAC(path).info.md5_signature == original.info.md5_signature
    assert not list(path.parent.glob(".tlo-tag-growth-*"))
