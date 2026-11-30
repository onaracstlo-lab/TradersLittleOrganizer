"""Central release-version constants for the TLO Inventory bundle."""

VERSION = "v761"
__version__ = VERSION
PUBLIC_VERSION = "2.0"
OFFICIAL_GITHUB_OWNER = "onaracstlo-lab"
OFFICIAL_GITHUB_REPO = "TradersLittleOrganizer"
BUNDLE_BUILD = 761
DISPLAY_VERSION = "v2.0 Build 761"
VERSION_SUMMARY = "Native Windows MSI progress smoke fixture isolated from signer parameters; production worker and installation safeguards unchanged."
def versioned_title(base_title: str) -> str:
    """Return a GUI title containing the public version/build string."""
    base = str(base_title or "").strip()
    return f"{base} {DISPLAY_VERSION}".strip()
