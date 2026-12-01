"""Recognize unmistakable recording-position annotations, not geography."""
from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

import re

_POSITION = re.compile(
    r"\b(?:\d+(?:\.\d+)?\s*(?:feet|foot|ft\.?|meters?|metres?|m|['′])\s*"
    r"(?:away\s+)?(?:from|off|back from)\s+(?:the\s+)?stage|"
    r"(?:slightly\s+)?(?:left|right)\s+of\s+(?:the\s+)?cent(?:er|re)|"
    r"front\s+of\s+(?:the\s+)?(?:soundboard|stage)|"
    r"(?:mic|microphone|taper|recording)\s+position|"
    r"(?:cent(?:er|re)|left|right)\s*@\s*(?:the\s+)?soundboard|"
    r"\d+(?:\.\d+)?\s*(?:ft|feet|foot)\s+high)\b", re.I)


def is_recording_position(value: str) -> bool:
    return bool(_POSITION.search(str(value or "")))
