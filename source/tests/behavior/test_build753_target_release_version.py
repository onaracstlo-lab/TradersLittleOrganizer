"""Update UI must identify the target release, even across public versions."""
import hashlib
from pathlib import Path

import pytest

import tlo_github_updates as U
from tests.behavior.test_build458_updater_package_matrix import _write_package

pytestmark = pytest.mark.behavior


@pytest.mark.parametrize("installed,target,build", [("1.7", "2.0", 752), ("2.0", "3.1", 754)])
@pytest.mark.parametrize("kind,platform,suffix", [
    ("msi", "windows_msi", "Windows_x64.msi"),
    ("update", "linux", "update_Linux.zip"),
    ("complete", "macos", "complete_macOS.zip"),
])
@pytest.mark.parametrize("automatic", [False, True])
def test_target_version_for_discovery_new_download_and_cached_download(
    monkeypatch, tmp_path, installed, target, build, kind, platform, suffix, automatic,
):
    monkeypatch.setattr(U, "BUNDLE_BUILD", build - 2)
    monkeypatch.setattr(U, "DISPLAY_VERSION", f"v{installed} Build {build - 2}")
    monkeypatch.setattr(U, "PUBLIC_VERSION", installed)
    name = f"TLO_V{target}Build{build}_{suffix}"
    tag = f"v{target}-build{build}"
    source = tmp_path / "source"
    if kind == "msi":
        source.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + b"test")
    else:
        _write_package(source, kind=kind, platform_key=platform, build=build, databases=(kind == "complete"))
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    asset = {"name": name, "size": len(data),
             "browser_download_url": f"https://github.com/onaracstlo-lab/TradersLittleOrganizer/releases/download/{tag}/{name}"}
    release = {"tag_name": tag, "name": f"TLO v{target} Build {build}", "assets": [asset],
               "draft": False, "prerelease": False}
    record = {"name": name, "sha256": digest, "size": len(data), "build": build,
              "kind": kind, "platform_key": platform}
    monkeypatch.setattr(U, "_fetch_latest_release", lambda *_: release)
    monkeypatch.setattr(U, "_load_verified_release_metadata",
                        lambda _: {"build": build, "release_tag": tag, "assets": [record]})
    # Select platform/layout without altering the host's atomic rename implementation.
    monkeypatch.setattr(U, "_choose_asset", lambda *_: (asset, kind, platform))
    monkeypatch.setattr(U, "_downloads_dir", lambda: tmp_path / "Downloads")

    def transfer(_asset, destination):
        Path(destination).write_bytes(data)
        return True

    monkeypatch.setattr(U, "_download_asset", transfer)
    home = tmp_path / "home"
    if automatic:
        available = U.check_for_updates(home, download=False)
        assert available.status == "available", available.message
        assert f"Latest: v{target} Build {build}" in available.message
        assert f"Installed: v{installed} Build {build - 2}" in available.message
        result = U.download_update(available, home)
    else:
        result = U.check_for_updates(home)
    assert result.status == "downloaded", result.message
    assert result.message.startswith(f"TLO v{target} Build {build} ")
    assert f"v{installed} Build {build} " not in result.message
    assert Path(result.path).read_bytes() == data
    cached = U.check_for_updates(home)
    assert cached.status == "already_downloaded", cached.message
    assert cached.message.startswith(f"TLO v{target} Build {build} ")
    assert "already available at:" in cached.message


@pytest.mark.parametrize("build", [750, 753])
def test_older_or_equal_release_reports_actual_version(monkeypatch, tmp_path, build):
    monkeypatch.setattr(U, "BUNDLE_BUILD", 753)
    monkeypatch.setattr(U, "DISPLAY_VERSION", "v2.0 Build 753")
    monkeypatch.setattr(U, "_fetch_latest_release", lambda *_: {
        "tag_name": f"v1.7-build{build}", "assets": [], "draft": False, "prerelease": False})
    result = U.check_for_updates(tmp_path, download=False)
    assert result.status == "up_to_date"
    assert f"v1.7 Build {build}" in result.message
    assert "Installed: v2.0 Build 753" in result.message


def test_missing_asset_reports_signed_target_tag(monkeypatch, tmp_path):
    build = U.BUNDLE_BUILD + 1
    tag = f"v3.0-build{build}"
    monkeypatch.setattr(U, "_fetch_latest_release", lambda *_: {
        "tag_name": tag, "assets": [], "draft": False, "prerelease": False})
    monkeypatch.setattr(U, "_load_verified_release_metadata", lambda _: {
        "build": build, "release_tag": tag, "assets": []})
    result = U.check_for_updates(tmp_path)
    assert result.status == "no_asset"
    assert f"Latest: v3.0 Build {build}" in result.message


def test_unknown_target_version_does_not_invent_installed_version():
    assert U._release_display_version(752, "Build 752", "v2.0-build751") == "Build 752"
    assert U._release_display_version(752, "TLO v2.0 Build 752") == "v2.0 Build 752"
