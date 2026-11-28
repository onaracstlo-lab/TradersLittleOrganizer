"""Central release-version constants for the TLO Inventory bundle."""

VERSION = "v749"
__version__ = VERSION
PUBLIC_VERSION = "1.7"
OFFICIAL_GITHUB_OWNER = "onaracstlo-lab"
OFFICIAL_GITHUB_REPO = "TradersLittleOrganizer"
BUNDLE_BUILD = 749
DISPLAY_VERSION = "v1.7 Build 749"
VERSION_SUMMARY = 'Address Build 746 review: fail-closed copy reversal using immutable completion evidence; normalized hardware placeholders; isolated Add Shows discovery; markerless ancestor resolution; portable reverse parsing and case preservation; validated migration; compact identity history and improved registration. Remove obsolete venue text catalog; stage exactly three external SQLite masters, with backed-up data repair and quality checks. Correct duplicate-repair requirements.'
def versioned_title(base_title: str) -> str:
    """Return a GUI title containing the public version/build string."""
    base = str(base_title or "").strip()
    return f"{base} {DISPLAY_VERSION}".strip()
