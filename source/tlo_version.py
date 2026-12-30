"""Central release-version constants for the TLO Inventory bundle."""

VERSION = "v787"
__version__ = VERSION
PUBLIC_VERSION = "2.0"
OFFICIAL_GITHUB_OWNER = "onaracstlo-lab"
OFFICIAL_GITHUB_REPO = "TradersLittleOrganizer"
BUNDLE_BUILD = 787
DISPLAY_VERSION = "v2.0 Build 787"
VERSION_SUMMARY = "Preserve location when venue is unknown and reject conflicting online place tuples."
def versioned_title(base_title: str) -> str:
    """Return a GUI title containing the public version/build string."""
    base = str(base_title or "").strip()
    return f"{base} {DISPLAY_VERSION}".strip()
