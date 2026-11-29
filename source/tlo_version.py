"""Central release-version constants for the TLO Inventory bundle."""

VERSION = "v750"
__version__ = VERSION
PUBLIC_VERSION = "1.7"
OFFICIAL_GITHUB_OWNER = "onaracstlo-lab"
OFFICIAL_GITHUB_REPO = "TradersLittleOrganizer"
BUNDLE_BUILD = 750
DISPLAY_VERSION = "v1.7 Build 750"
VERSION_SUMMARY = 'Remediate Build 749 review: recover pre-registration Reverse safely, record content-based Tag Copy completion, isolate failing inventory roots, repair legacy registration migration, preserve venue punctuation, prioritize exact artist names, constrain ambiguous artist aliases, and make MSI progress display best-effort. Clarify errors, donation details, and documentation. External masters unchanged.'
def versioned_title(base_title: str) -> str:
    """Return a GUI title containing the public version/build string."""
    base = str(base_title or "").strip()
    return f"{base} {DISPLAY_VERSION}".strip()
