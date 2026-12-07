#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

usage() {
    cat <<'USAGE'
Usage:
  createMacOSDist.sh BUNDLE_NUMBER [SOURCE_ROOT] [DIST_ROOT]

Arguments:
  BUNDLE_NUMBER  Numeric bundle number supplied at run time.
  SOURCE_ROOT    Directory containing the TLO Python sources. Defaults to the
                 directory containing this script.
  DIST_ROOT      Output release tree. Defaults to:
                 $HOME/tloDist-V<PUBLIC_VERSION>Build<BUNDLE_NUMBER>

Environment variables:
  PYTHON_BIN                    Python executable to use. Default: python3
  TLO_MACOS_CODESIGN_IDENTITY  Optional Apple code-signing identity.
  TLO_MACOS_ENTITLEMENTS       Optional path to a macOS entitlements file.
  TLO_MACOS_TARGET_ARCH        Optional: x86_64, arm64, or universal2.
USAGE
}

fail() {
    echo "ERROR: $*" >&2
    exit 1
}

[[ "$(uname -s)" == "Darwin" ]] || fail "createMacOSDist.sh must run on macOS."
[[ $# -ge 1 && $# -le 3 ]] || { usage; exit 2; }

BUNDLE_NUMBER="$1"
[[ "$BUNDLE_NUMBER" =~ ^[0-9]+$ ]] || fail "BUNDLE_NUMBER must contain digits only."

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SOURCE_ROOT="${2:-$SCRIPT_DIR}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

[[ -d "$SOURCE_ROOT" ]] || fail "SOURCE_ROOT does not exist: $SOURCE_ROOT"
SOURCE_ROOT="$(cd -- "$SOURCE_ROOT" && pwd -P)"
VERSION_FILE="${SOURCE_ROOT}/tlo_version.py"
[[ -f "$VERSION_FILE" ]] || fail "Required version module not found: $VERSION_FILE"
PUBLIC_VERSION="$(awk -F'"' '/^PUBLIC_VERSION[[:space:]]*=[[:space:]]*"[0-9]+(\.[0-9]+)*"[[:space:]]*$/ { print $2; exit }' "$VERSION_FILE")"
[[ -n "$PUBLIC_VERSION" ]] || fail "Could not read PUBLIC_VERSION from $VERSION_FILE"
SOURCE_BUNDLE_BUILD="$(awk '/^BUNDLE_BUILD[[:space:]]*=[[:space:]]*[0-9]+[[:space:]]*$/ { print $3; exit }' "$VERSION_FILE")"
[[ -n "$SOURCE_BUNDLE_BUILD" ]] || fail "Could not read BUNDLE_BUILD from $VERSION_FILE"
[[ "$BUNDLE_NUMBER" == "$SOURCE_BUNDLE_BUILD" ]] || fail "Bundle number mismatch: supplied $BUNDLE_NUMBER but tlo_version.BUNDLE_BUILD is $SOURCE_BUNDLE_BUILD."
DIST_ROOT="${3:-$HOME/tloDist-V${PUBLIC_VERSION}Build${BUNDLE_NUMBER}}"

mkdir -p -- "$DIST_ROOT"
DIST_ROOT="$(cd -- "$DIST_ROOT" && pwd -P)"

TARGET_DIR="${DIST_ROOT}/apps/macOS"
REPORT_DIR="${DIST_ROOT}/scan-reports"
REPORT_PATH="${REPORT_DIR}/macos.json"
SCAN_SCRIPT="${SOURCE_ROOT}/scan_release_artifacts.py"
VERIFY_ENV_SCRIPT="${SOURCE_ROOT}/verify_build_environment.py"
PREPARE_FFMPEG_SCRIPT="${SOURCE_ROOT}/prepare_ffmpeg.py"
TOOL_RECEIPT="${REPORT_DIR}/macos-build-tool-versions.txt"

command -v "$PYTHON_BIN" >/dev/null 2>&1 || fail "Python executable not found: $PYTHON_BIN"
[[ -f "$VERIFY_ENV_SCRIPT" ]] || fail "Required build-environment verifier not found: $VERIFY_ENV_SCRIPT"
[[ -f "$PREPARE_FFMPEG_SCRIPT" ]] || fail "Required ffmpeg preparation utility not found: $PREPARE_FFMPEG_SCRIPT"
"$PYTHON_BIN" "$VERIFY_ENV_SCRIPT" || fail "Pinned macOS build environment verification failed."
# Ensure a physical TLO_DBs/cities.sqlite is shipped alongside the master DB files.
"$PYTHON_BIN" "${SOURCE_ROOT}/tools/stage_city_database.py" --source-root "$SOURCE_ROOT" --dist-root "$DIST_ROOT" || fail "City database staging failed"
"$PYTHON_BIN" "${SOURCE_ROOT}/tools/stage_venue_database.py" --source-root "$SOURCE_ROOT" --dist-root "$DIST_ROOT" || fail "Venue database staging failed"
"$PYTHON_BIN" "${SOURCE_ROOT}/tools/stage_event_vocabulary.py" --source-root "$SOURCE_ROOT" --dist-root "$DIST_ROOT" || fail "Event vocabulary staging failed"
[[ -f "$SCAN_SCRIPT" ]] || fail "Required scan utility not found: $SCAN_SCRIPT"

if [[ -n "${TLO_MACOS_ENTITLEMENTS:-}" && ! -f "$TLO_MACOS_ENTITLEMENTS" ]]; then
    fail "TLO_MACOS_ENTITLEMENTS does not name a file: $TLO_MACOS_ENTITLEMENTS"
fi

case "${TLO_MACOS_TARGET_ARCH:-}" in
    ""|x86_64|arm64|universal2) ;;
    *) fail "TLO_MACOS_TARGET_ARCH must be x86_64, arm64, or universal2." ;;
esac

find_script() {
    local name="$1"
    local candidate
    for candidate in \
        "${SOURCE_ROOT}/${name}" \
        "${SOURCE_ROOT}/searchApps/${name}"
    do
        if [[ -f "$candidate" ]]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    fail "Required source script not found: $name"
}

find_required_icon() {
    local name="$1"
    local candidate
    for candidate in \
        "${SOURCE_ROOT}/icons/${name}" \
        "${SOURCE_ROOT}/UtilityData-Apps/iconInfo/${name}"
    do
        if [[ -f "$candidate" ]]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    fail "Required macOS icon file not found: $name"
}

build_windowed_with_icon() {
    local script_path="$1"
    local icon_path="$2"
    shift 2

    build_one "$script_path" yes --icon "$icon_path" "$@"
}

rm -rf -- "$TARGET_DIR"
rm -f -- "$REPORT_PATH"
mkdir -p -- "$TARGET_DIR" "$REPORT_DIR"

BUILD_ROOT="${DIST_ROOT}/.build-macOS"
rm -rf -- "$BUILD_ROOT"
mkdir -p -- "$BUILD_ROOT"

FFMPEG_STAGE="${BUILD_ROOT}/tlo_ffmpeg_bin"
FFMPEG_PREPARE_ARGS=(--platform macos --output-dir "$FFMPEG_STAGE" --cache-dir "${BUILD_ROOT}/ffmpeg-cache")
case "${TLO_MACOS_TARGET_ARCH:-}" in
    x86_64) FFMPEG_PREPARE_ARGS+=(--arch x64) ;;
    arm64) FFMPEG_PREPARE_ARGS+=(--arch arm64) ;;
    universal2) FFMPEG_PREPARE_ARGS+=(--arch universal2) ;;
esac
"$PYTHON_BIN" "$PREPARE_FFMPEG_SCRIPT" "${FFMPEG_PREPARE_ARGS[@]}" || fail "Pinned ffmpeg preparation failed."
FFMPEG_BINARY="${FFMPEG_STAGE}/ffmpeg"
[[ -f "$FFMPEG_BINARY" && -x "$FFMPEG_BINARY" ]] || fail "Prepared ffmpeg binary is missing: $FFMPEG_BINARY"
"$PYTHON_BIN" "${SOURCE_ROOT}/ffmpeg_license_guard.py" "$FFMPEG_BINARY" || fail "FFmpeg license check failed"
"$PYTHON_BIN" "${SOURCE_ROOT}/ffmpeg_redistribution_assets.py" --dist "$TARGET_DIR" --binary "$FFMPEG_BINARY" --cache "${BUILD_ROOT}/ffmpeg-cache" || fail "FFmpeg source/license attachment failed for macOS"
FFMPEG_ADD_BINARY="${FFMPEG_BINARY}:tlo_ffmpeg_bin"

cleanup() {
    rm -rf -- "$BUILD_ROOT"
}
trap cleanup EXIT

COMMON_SIGNING_ARGS=()
if [[ -n "${TLO_MACOS_CODESIGN_IDENTITY:-}" ]]; then
    COMMON_SIGNING_ARGS+=(--codesign-identity "$TLO_MACOS_CODESIGN_IDENTITY")
fi
if [[ -n "${TLO_MACOS_ENTITLEMENTS:-}" ]]; then
    COMMON_SIGNING_ARGS+=(--osx-entitlements-file "$TLO_MACOS_ENTITLEMENTS")
fi
if [[ -n "${TLO_MACOS_TARGET_ARCH:-}" ]]; then
    COMMON_SIGNING_ARGS+=(--target-arch "$TLO_MACOS_TARGET_ARCH")
fi

# build_one SCRIPT WINDOWED_FLAG [additional PyInstaller arguments...]
build_one() {
    local script_path="$1"
    local windowed="$2"
    shift 2

    local base
    base="$(basename -- "$script_path" .py)"
    local work_dir="${BUILD_ROOT}/${base}"
    rm -rf -- "$work_dir"
    mkdir -p -- "$work_dir"

    local args=(
        --noconfirm
        --clean
        --onefile
        --noupx
        --workpath "${work_dir}/work"
        --specpath "$work_dir"
        --distpath "$TARGET_DIR"
        --paths "$SOURCE_ROOT"
    )

    if [[ "$windowed" == "yes" ]]; then
        args+=(--windowed --osx-bundle-identifier "org.traderslittleorganizer.${base}")
    fi

    if [[ ${#COMMON_SIGNING_ARGS[@]} -gt 0 ]]; then
        args+=("${COMMON_SIGNING_ARGS[@]}")
    fi
    args+=("$@")
    args+=("$script_path")

    echo "Building macOS artifact: $base"
    "$PYTHON_BIN" -m PyInstaller "${args[@]}"

    local executable="${TARGET_DIR}/${base}"
    [[ -f "$executable" && -x "$executable" ]] || \
        fail "Expected macOS executable was not created: $executable"

    if [[ "$windowed" == "yes" ]]; then
        local app_bundle="${TARGET_DIR}/${base}.app"
        [[ -d "$app_bundle" ]] || \
            fail "Expected macOS app bundle was not created: $app_bundle"
    fi
}

MAIN_ICON="$(find_required_icon tlo-main-icon.icns)"
SEARCH_ICON="$(find_required_icon tlo-search-icon.icns)"
TAG_ICON="$(find_required_icon tlo-tag-icon.icns)"

build_one "$(find_script searchAuxDBs.py)" yes
build_windowed_with_icon "$(find_script tlo-search.py)" "$SEARCH_ICON" \
    --add-data "${SOURCE_ROOT}/icons/tlo-search-icon.png:icons"
build_one "$(find_script tlo-gi.py)" no \
    --collect-all mutagen \
    --add-binary "$FFMPEG_ADD_BINARY"
build_one "$(find_script tlo-research.py)" no
build_one "$(find_script tlo-reverse.py)" no
build_windowed_with_icon "$(find_script tlo-main.py)" "$MAIN_ICON" \
    --add-data "${SOURCE_ROOT}/icons/tlo-main-icon.png:icons" \
    --collect-all mutagen \
    --add-binary "$FFMPEG_ADD_BINARY" \
    --collect-all tkinterdnd2
build_one "$(find_script tlo-tag.py)" no \
    --icon "$TAG_ICON" \
    --collect-all mutagen \
    --add-binary "$FFMPEG_ADD_BINARY"

build_one "$(find_script tlo-deleteDupes.py)" no \
    --add-binary "$FFMPEG_ADD_BINARY"

IMAGEIO_FFMPEG_EXE=/usr/bin/true TLO_PACKAGING_SMOKE_TEST=1 "${TARGET_DIR}/tlo-gi" || fail "Frozen tlo-gi packaging smoke test failed."

{
    "$PYTHON_BIN" --version
    "$PYTHON_BIN" -m PyInstaller --version | sed 's/^/PyInstaller /'
    "$FFMPEG_BINARY" -version | head -n 1
    printf 'requirements-build.txt sha256 %s\n' "$(shasum -a 256 "${SOURCE_ROOT}/requirements-build.txt" | awk '{print $1}')"
} > "$TOOL_RECEIPT"

EXPECTED_EXECUTABLES=(
    searchAuxDBs
    tlo-search
    tlo-gi
    tlo-research
    tlo-reverse
    tlo-main
    tlo-tag
    tlo-deleteDupes
)
EXPECTED_APP_BUNDLES=(
    searchAuxDBs.app
    tlo-search.app
    tlo-main.app
)

for name in "${EXPECTED_EXECUTABLES[@]}"; do
    path="${TARGET_DIR}/${name}"
    [[ -f "$path" && -x "$path" ]] || fail "Required executable missing before scan: $path"
done
for name in "${EXPECTED_APP_BUNDLES[@]}"; do
    path="${TARGET_DIR}/${name}"
    [[ -d "$path" ]] || fail "Required app bundle missing before scan: $path"
done

# PyInstaller performs ad-hoc signing by default on macOS. When a real identity
# is supplied, verify the resulting executables and app bundles before scanning.
if [[ -n "${TLO_MACOS_CODESIGN_IDENTITY:-}" ]]; then
    command -v codesign >/dev/null 2>&1 || fail "codesign was not found."
    for name in "${EXPECTED_EXECUTABLES[@]}"; do
        codesign --verify --strict --verbose=2 "${TARGET_DIR}/${name}"
    done
    for name in "${EXPECTED_APP_BUNDLES[@]}"; do
        codesign --verify --deep --strict --verbose=2 "${TARGET_DIR}/${name}"
    done
fi

# Homebrew ClamAV 1.5.4_1 with OpenSSL 4 fails CVD signature verification
# on GitHub macOS runners. The *only* CI alternative is a deferred, mandatory
# ClamAV scan in the Linux final packaging job. It scans the complete macOS
# build artifact and binds macos.json to the very same file hashes; the final
# assembler rejects any absent/invalid scan receipt. Local builds still scan.
if [[ "${TLO_DEFER_MACOS_SCAN_TO_PACKAGE:-0}" == "1" ]]; then
    if [[ "${GITHUB_ACTIONS:-false}" != "true" ]]; then
        fail "Deferred macOS scan is permitted only in GitHub Actions; local build must scan."
    fi
    [[ ! -e "$REPORT_PATH" ]] || fail "Unexpected preexisting macOS scan receipt while scan is deferred."
    printf 'macOS scanner deferred to mandatory Linux release-packaging scan.\n'
else
    "$PYTHON_BIN" "$SCAN_SCRIPT" \
        --platform macos \
        --artifact-dir "$TARGET_DIR" \
        --report "$REPORT_PATH"

    [[ -s "$REPORT_PATH" ]] || fail "Clean scan receipt was not created: $REPORT_PATH"
fi

# Recheck after the scanner has had time to quarantine or remove a file.
sleep 2
for name in "${EXPECTED_EXECUTABLES[@]}"; do
    path="${TARGET_DIR}/${name}"
    [[ -f "$path" && -x "$path" ]] || \
        fail "Executable disappeared after scanning, possibly due to quarantine: $path"
done
for name in "${EXPECTED_APP_BUNDLES[@]}"; do
    path="${TARGET_DIR}/${name}"
    [[ -d "$path" ]] || \
        fail "App bundle disappeared after scanning, possibly due to quarantine: $path"
done

printf '\nmacOS build completed successfully.\n'
printf 'Executables and app bundles: %s\n' "$TARGET_DIR"
if [[ "${TLO_DEFER_MACOS_SCAN_TO_PACKAGE:-0}" == "1" ]]; then
    printf 'ClamAV scan required at release packaging: %s\n' "$REPORT_PATH"
else
    printf 'Clean scan receipt: %s\n' "$REPORT_PATH"
fi
