"""Central release-version constants for the TLO Inventory bundle."""

VERSION = "v762"
__version__ = VERSION
PUBLIC_VERSION = "2.0"
OFFICIAL_GITHUB_OWNER = "onaracstlo-lab"
OFFICIAL_GITHUB_REPO = "TradersLittleOrganizer"
BUNDLE_BUILD = 762
DISPLAY_VERSION = "v2.0 Build 762"
VERSION_SUMMARY = "Manual Tweaks full-path bulk moves with normal inventory and guarded rollback."
def versioned_title(base_title: str) -> str:
    """Return a GUI title containing the public version/build string."""
    base = str(base_title or "").strip()
    return f"{base} {DISPLAY_VERSION}".strip()
