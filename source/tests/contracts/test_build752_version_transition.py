"""Version transition and narrow hamburger label/routing contract."""
import ast
from pathlib import Path

import pytest

from tlo_github_updates import _asset_release_identity
from tlo_version import BUNDLE_BUILD, DISPLAY_VERSION, PUBLIC_VERSION

pytestmark = pytest.mark.contract
ROOT = Path(__file__).resolve().parents[2]


def test_search_menu_labels_keep_database_arguments():
    tree = ast.parse((ROOT / "tlo-main.py").read_text(encoding="utf-8"))
    mappings = [
        ast.literal_eval(node.iter)
        for node in ast.walk(tree)
        if isinstance(node, ast.For)
        and isinstance(node.target, ast.Tuple)
        and [getattr(x, "id", "") for x in node.target.elts] == ["label", "database"]
        and isinstance(node.iter, ast.Tuple)
    ]
    assert mappings == [(("Inventory", "Inventory"), ("Artist DB", "Artist"),
                         ("City DB", "City"), ("Venue DB", "Venue"))]


def test_public_identity_and_legacy_asset_compatibility():
    assert PUBLIC_VERSION == "2.0"
    assert DISPLAY_VERSION == f"v{PUBLIC_VERSION} Build {BUNDLE_BUILD}"
    assert BUNDLE_BUILD >= 752
    for prefix in ("1.7", PUBLIC_VERSION):
        for platform, key in (("Windows", "windows"), ("Windows_onedir", "windows_onedir"),
                              ("Linux", "linux"), ("macOS", "macos")):
            for kind in ("complete", "update"):
                name = f"TLO_V{prefix}Build{BUNDLE_BUILD}_{kind}_{platform}.zip"
                assert _asset_release_identity(name) == (BUNDLE_BUILD, kind, key)
        assert _asset_release_identity(f"TLO_V{prefix}Build{BUNDLE_BUILD}_Windows_x64.msi") == (BUNDLE_BUILD, "msi", "windows_msi")
