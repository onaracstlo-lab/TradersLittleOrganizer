from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION
from mutagen import File as MutagenFile, MutagenError
from mutagen.flac import FLAC
from mutagen.monkeysaudio import MonkeysAudio
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wavpack import WavPack

import json
import os
from tlo_path_policy import is_ignorable_filesystem_artifact

VIDEO_EXTENSIONS = {
    ".mp4",
    ".m4v",
    ".mkv",
    ".avi",
    ".mov",
    ".wmv",
    ".mpg",
    ".mpeg",
    ".vob",
    ".ts",
    ".m2ts",
    ".webm",
    ".flv",
    ".3gp",
}

# Discovery includes all supported videos and recognized audio containers.
TAG_CONTAINERS = {
    ".flac": FLAC,
    ".mp3": MP3,
    ".m4a": MP4,
    ".alac": MP4,
    ".ogg": (OggVorbis, OggOpus),
    ".oga": (OggVorbis, OggOpus),
    ".opus": OggOpus,
    ".wv": WavPack,
    ".ape": MonkeysAudio,
}
TAG_WRITABLE = frozenset(TAG_CONTAINERS)
SHN_AUDIO = frozenset({".shn", ".shnf"})
COUNTED_AUDIO = TAG_WRITABLE | SHN_AUDIO | {".wma", ".tta", ".wav", ".aif", ".aiff", ".aac"}
DISCOVERY = COUNTED_AUDIO | VIDEO_EXTENSIONS
MEDIA_EXTENSIONS = DISCOVERY  # historical public name

def has_media_extension(path_name: str, extensions=DISCOVERY) -> bool:
    return (not is_ignorable_filesystem_artifact(path_name)
            and os.path.splitext(str(path_name or ""))[1].lower() in extensions)



MUSIC_DIR_MARKER_PREFIX = "__TLO_MUSIC_DIR__\t"


def music_dir_marker_line(directory: str, sample_file: str, extension: str, count: int) -> str:
    """Return a compact complete-path log marker for a discovered music directory.

    Phase 1 does not need to carry every media filename forward.  The marker
    records the identified directory, one representative file, its extension,
    and a count so later phases know the media type and can rescan the known
    directory only if deeper metadata is needed.
    """
    payload = {
        "dir": os.path.normpath(directory or ""),
        "sample": os.path.normpath(sample_file or "") if sample_file else "",
        "ext": (extension or os.path.splitext(sample_file or "")[1]).lower(),
        "count": max(0, int(count or 0)),
    }
    return MUSIC_DIR_MARKER_PREFIX + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def parse_music_dir_marker(line: str):
    """Parse a Phase 1 music-directory marker; return None for normal paths."""
    text = str(line or "").strip()
    if not text.startswith(MUSIC_DIR_MARKER_PREFIX):
        return None
    try:
        payload = json.loads(text[len(MUSIC_DIR_MARKER_PREFIX):])
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    directory = os.path.normpath(str(payload.get("dir") or ""))
    if not directory:
        return None
    sample = str(payload.get("sample") or "")
    if sample:
        sample = os.path.normpath(sample)
    ext = str(payload.get("ext") or os.path.splitext(sample)[1]).lower()
    try:
        count = int(payload.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    return {"dir": directory, "sample": sample, "ext": ext, "count": max(0, count)}


def is_media_file(path_name: str) -> bool:
    """Return True only for real files whose extension is inventoried media."""
    if not path_name or not os.path.isfile(path_name):
        return False
    return has_media_extension(path_name)


def is_video_file(path_name: str) -> bool:
    """Return True only for real files whose extension is an inventoried video format."""
    if not path_name or not os.path.isfile(path_name):
        return False
    return has_media_extension(path_name, VIDEO_EXTENSIONS)


class TagFormatError(ValueError):
    """A metadata compatibility problem is insufficient evidence of audio corruption."""


def checked_tag_container(path):
    """Read the actual container before a probe or a real tag write."""
    extension = os.path.splitext(path)[1].lower()
    if extension not in TAG_WRITABLE:
        raise TagFormatError(f"unsupported or non-taggable audio extension: {extension or '(none)'}")
    try:
        audio = MutagenFile(path)
    except MutagenError as exc:
        # Extension scoring can select the wrong parser, e.g. FLAC named .mp3.
        # Check only unambiguous headers before treating a parse failure as damage.
        with open(path, "rb") as stream:
            header = stream.read(12)
        signatures = {b"fLaC": {".flac"}, b"OggS": {".ogg", ".oga", ".opus"},
                      b"wvpk": {".wv"}, b"MAC ": {".ape"}}
        expected = signatures.get(header[:4])
        # ADTS sync uses twelve one bits with zero layer bits. ID3 can
        # precede several streams, so only reject it for incompatible types.
        if len(header) >= 2 and header[0] == 0xff and (header[1] & 0xf6) == 0xf0:
            expected = set()
        if header.startswith(b"ID3") and extension != ".mp3":
            from mutagen.mp3 import HeaderNotFoundError
            try:
                MP3(path)
            except HeaderNotFoundError:
                pass
            else:
                expected = {".mp3"}
        if header[4:8] == b"ftyp":
            expected = {".m4a", ".alac"}
        if (header[:4], header[8:12]) in {(b"RIFF", b"WAVE"), (b"FORM", b"AIFF"), (b"FORM", b"AIFC")}:
            expected = set()
        if expected is not None and extension not in expected:
            raise TagFormatError(f"Audio header does not match {extension}") from exc
        raise
    if not isinstance(audio, TAG_CONTAINERS[extension]):
        detected = type(audio).__name__ if audio is not None else "unknown format"
        raise TagFormatError(f"Cannot tag {extension} as {detected}")
    return audio
