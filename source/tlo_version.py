"""Central release-version constants for the TLO Inventory bundle."""

VERSION = "v786"
__version__ = VERSION
PUBLIC_VERSION = "2.0"
OFFICIAL_GITHUB_OWNER = "onaracstlo-lab"
OFFICIAL_GITHUB_REPO = "TradersLittleOrganizer"
BUNDLE_BUILD = 786
DISPLAY_VERSION = "v2.0 Build 786"
VERSION_SUMMARY = "Align legacy Compliant-mode regression expectations."
def versioned_title(base_title: str) -> str:
    """Return a GUI title containing the public version/build string."""
    base = str(base_title or "").strip()
    return f"{base} {DISPLAY_VERSION}".strip()
