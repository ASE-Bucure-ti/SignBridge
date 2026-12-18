#!/bin/bash
# ════════════════════════════════════════════════════════════════════════
#  SignBridge — Linux Installer Builder (.deb + .rpm)
#
#  Packages the PyInstaller one-dir build into reproducible .deb and .rpm
#  installers using fpm, reading APP_VERSION from host/signbridge/config.py:
#    - Installs SignBridge to /opt/signbridge/
#    - Registers native messaging host for Chrome, Chromium, Edge, Brave, Firefox
#    - Preserves native messaging manifests across upgrades (1.0.0 -> 1.1.0+)
#    - Cleans up manifests on full package removal
#
#  Prerequisites:
#    1. Build the host first:  host/build_linux.sh
#    2. Install fpm & rpmbuild:
#         sudo apt install ruby-dev build-essential rpm
#         sudo gem install fpm
#
#  Usage:
#    ./build-installer.sh                        # build both .deb and .rpm
#    ./build-installer.sh --deb                  # build .deb only
#    ./build-installer.sh --rpm                  # build .rpm only
#    ./build-installer.sh --version 1.1.0        # override version
#    ./build-installer.sh --dist-dir /path/dist  # custom PyInstaller bundle dir
#    ./build-installer.sh --output-dir /path/out # custom output dir
#
#  Output:
#    host/installers/linux/signbridge_<version>_amd64.deb
#    host/installers/linux/signbridge-<version>-1.x86_64.rpm
# ════════════════════════════════════════════════════════════════════════

set -euo pipefail
export LC_ALL=C.UTF-8
export TZ=UTC

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
CONFIG_PY="$HOST_DIR/signbridge/config.py"
cd "$HOST_DIR"

# ─── Extract default version from host/signbridge/config.py ────────────
detect_version_from_config() {
    if [ ! -f "$CONFIG_PY" ]; then
        echo "ERROR: Configuration file not found: $CONFIG_PY" >&2
        exit 1
    fi
    local ver
    ver="$(sed -nE 's/^[[:space:]]*APP_VERSION[[:space:]]*=[[:space:]]*["'\'']([^"'\'']+)["'\''].*/\1/p' "$CONFIG_PY" | tr -d '\r' | head -n 1)"
    if [ -z "$ver" ]; then
        echo "ERROR: Could not parse APP_VERSION from $CONFIG_PY" >&2
        exit 1
    fi
    printf '%s\n' "$ver"
}

# ─── Configuration defaults ────────────────────────────────────────────
APP_NAME="signbridge"
APP_VERSION="${APP_VERSION:-$(detect_version_from_config)}"
ITERATION="${ITERATION:-1}"
APP_DESCRIPTION="SignBridge - Generic Web HSM Signing Native Host"
APP_URL="https://signbridge.ase.ro"
MAINTAINER="ASE Bucuresti <signbridge@ase.ro>"
VENDOR="Academia de Studii Economice din Bucuresti (ASE)"
LICENSE="MIT"

INSTALL_DIR="/opt/signbridge"
EXE_NAME="SignBridge"

DIST_DIR="${DIST_DIR:-$HOST_DIR/dist/SignBridge}"
SCRIPTS_DIR="$HOST_DIR/packagers/linux/scripts"
UNINSTALL_SCRIPT="$HOST_DIR/packagers/linux/uninstall.sh"
OUTPUT_DIR="${OUTPUT_DIR:-$HOST_DIR/installers/linux}"

BUILD_DEB=true
BUILD_RPM=true

# ─── Parse CLI arguments ───────────────────────────────────────────────
while [ $# -gt 0 ]; do
    case "$1" in
        --deb)
            BUILD_DEB=true
            BUILD_RPM=false
            shift
            ;;
        --rpm)
            BUILD_DEB=false
            BUILD_RPM=true
            shift
            ;;
        --version)
            APP_VERSION="$2"
            shift 2
            ;;
        --iteration)
            ITERATION="$2"
            shift 2
            ;;
        --dist-dir)
            DIST_DIR="$2"
            shift 2
            ;;
        --output-dir)
            OUTPUT_DIR="$2"
            shift 2
            ;;
        --source-date-epoch)
            SOURCE_DATE_EPOCH="$2"
            shift 2
            ;;
        -h|--help)
            sed -n '2,29p' "${BASH_SOURCE[0]}"
            exit 0
            ;;
        *)
            echo "ERROR: Unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

# ─── Reproducible timestamp (SOURCE_DATE_EPOCH) ────────────────────────
if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
    if command -v git &>/dev/null && git -C "$HOST_DIR" rev-parse --is-inside-work-tree &>/dev/null; then
        SOURCE_DATE_EPOCH="$(git -C "$HOST_DIR" log -1 --format=%ct 2>/dev/null || date +%s)"
    else
        SOURCE_DATE_EPOCH="$(date +%s)"
    fi
fi
export SOURCE_DATE_EPOCH

echo "========================================"
echo " SignBridge - Installer Build (Linux)"
echo "========================================"
echo "Version:           ${APP_VERSION}-${ITERATION}"
echo "SOURCE_DATE_EPOCH: ${SOURCE_DATE_EPOCH}"
echo "Formats:           $(${BUILD_DEB} && echo -n '.deb ')$(${BUILD_RPM} && echo -n '.rpm')"
echo

# ─── Check fpm is installed ────────────────────────────────────────────
if ! command -v fpm &>/dev/null; then
    echo "ERROR: fpm is not installed." >&2
    echo "Install it with:" >&2
    echo "  sudo apt install ruby-dev build-essential rpm" >&2
    echo "  sudo gem install fpm" >&2
    exit 1
fi

# ─── Check for rpmbuild if building .rpm ────────────────────────────────
if $BUILD_RPM && ! command -v rpmbuild &>/dev/null; then
    echo "ERROR: rpmbuild not found. Install 'rpm' package: sudo apt install rpm" >&2
    exit 1
fi

# ─── Verify PyInstaller build exists ────────────────────────────────────
if [ ! -f "$DIST_DIR/$EXE_NAME" ]; then
    echo "ERROR: $DIST_DIR/$EXE_NAME not found." >&2
    echo "Run host/build_linux.sh first (or pass --dist-dir)." >&2
    exit 1
fi
echo "[1/4] Binary payload verified: $DIST_DIR/$EXE_NAME"

# ─── Build isolated staging & normalized scripts directory ──────────────
WORK_TMP="$(mktemp -d "${TMPDIR:-/tmp}/signbridge-pkg-build.XXXXXX")"
trap 'rm -rf "$WORK_TMP"' EXIT

STAGING_DIR="$WORK_TMP/staging"
NORM_SCRIPTS_DIR="$WORK_TMP/scripts"
mkdir -p "$STAGING_DIR${INSTALL_DIR}" "$NORM_SCRIPTS_DIR" "$OUTPUT_DIR"

echo "[2/4] Preparing deterministic installer payload..."
cp -R "$DIST_DIR/." "$STAGING_DIR${INSTALL_DIR}/"
chmod 0755 "$STAGING_DIR${INSTALL_DIR}/$EXE_NAME"
# The build runner's libstdc++ shadows the system runtime via PyInstaller.
# It lacks GLIBCXX_3.4.32, so even recent desktops cannot load IDPlug.
rm -f "$STAGING_DIR${INSTALL_DIR}/_internal/libstdc++.so.6"

# Include standalone uninstall helper with LF line endings
if [ -f "$UNINSTALL_SCRIPT" ]; then
    tr -d '\r' < "$UNINSTALL_SCRIPT" > "$STAGING_DIR${INSTALL_DIR}/uninstall.sh"
    chmod 0755 "$STAGING_DIR${INSTALL_DIR}/uninstall.sh"
fi

# fpm embeds these snippets in /bin/sh functions and ignores their shebangs.
# Invoke Bash explicitly: on Debian /bin/sh is dash, not Bash.
for hook in postinstall preremove; do
    {
        printf '%s\n' "/bin/bash -s -- \"\$@\" <<'SIGNBRIDGE_BASH'"
        tr -d '\r' < "$SCRIPTS_DIR/$hook"
        printf '\nSIGNBRIDGE_BASH\n'
    } > "$NORM_SCRIPTS_DIR/$hook"
    chmod 0755 "$NORM_SCRIPTS_DIR/$hook"
done

# Normalize permissions and mtimes across staging tree for reproducibility
find "$STAGING_DIR" -type d -exec chmod 0755 {} +
find "$STAGING_DIR" "$NORM_SCRIPTS_DIR" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +

# ─── Common fpm arguments ──────────────────────────────────────────────
FPM_COMMON=(
    --name "$APP_NAME"
    --version "$APP_VERSION"
    --iteration "$ITERATION"
    --description "$APP_DESCRIPTION"
    --url "$APP_URL"
    --maintainer "$MAINTAINER"
    --vendor "$VENDOR"
    --license "$LICENSE"
    --architecture "amd64"
    --category "utils"
    --depends bash
    --source-date-epoch-default "$SOURCE_DATE_EPOCH"

    # Maintainer scripts (install, upgrade, removal)
    --after-install  "$NORM_SCRIPTS_DIR/postinstall"
    --after-upgrade  "$NORM_SCRIPTS_DIR/postinstall"
    --before-remove  "$NORM_SCRIPTS_DIR/preremove"

    # Input
    --input-type dir
    --chdir "$STAGING_DIR"
    --force
    .
)

DEB_FILE="$OUTPUT_DIR/${APP_NAME}_${APP_VERSION}_amd64.deb"
RPM_FILE="$OUTPUT_DIR/${APP_NAME}-${APP_VERSION}-${ITERATION}.x86_64.rpm"

# ─── Build .deb ─────────────────────────────────────────────────────────
if $BUILD_DEB; then
    echo "[3/4] Building .deb package..."
    rm -f "$DEB_FILE"
    # Qt (XCB/Wayland) and both vendor modules load system libraries that
    # PyInstaller does not bundle. --version alone never imports the GUI.
    fpm \
        --output-type deb \
        --package "$DEB_FILE" \
        --depends "libxcb1" \
        --depends "libstdc++6" \
        --depends "libgl1" \
        --depends "libegl1" \
        --depends "libxcb-icccm4" \
        --depends "libxcb-keysyms1" \
        --depends "libxcb-shape0" \
        --depends "libxcb-xkb1" \
        --depends "libxkbcommon-x11-0" \
        --depends "libwayland-client0" \
        --depends "libwayland-cursor0" \
        --depends "libwayland-egl1" \
        --depends "libpcsclite1" \
        --depends "util-linux" \
        --deb-priority "optional" \
        --deb-compression "xz" \
        --deb-use-file-permissions \
        --deb-user root \
        --deb-group root \
        "${FPM_COMMON[@]}"
    touch -d "@$SOURCE_DATE_EPOCH" "$DEB_FILE"
    echo "  ✓ .deb package created: $DEB_FILE"
else
    echo "[3/4] Skipping .deb build."
fi

# ─── Build .rpm ─────────────────────────────────────────────────────────
if $BUILD_RPM; then
    echo "[4/4] Building .rpm package..."
    rm -f "$RPM_FILE"
    # Note: --rpm-posttrans ensures that even when upgrading from 1.0.0-1
    # (whose legacy %preun ran unconditionally after new %post), native
    # messaging manifests are restored at the end of the RPM transaction.
    fpm \
        --output-type rpm \
        --package "$RPM_FILE" \
        --depends "libxcb" \
        --depends "libstdc++.so.6()(64bit)" \
        --depends "libGL.so.1()(64bit)" \
        --depends "libEGL.so.1()(64bit)" \
        --depends "libxcb-icccm.so.4()(64bit)" \
        --depends "libxcb-keysyms.so.1()(64bit)" \
        --depends "libxcb-shape.so.0()(64bit)" \
        --depends "libxcb-xkb.so.1()(64bit)" \
        --depends "libxkbcommon-x11.so.0()(64bit)" \
        --depends "libwayland-client.so.0()(64bit)" \
        --depends "libwayland-cursor.so.0()(64bit)" \
        --depends "libwayland-egl.so.1()(64bit)" \
        --depends "libpcsclite.so.1()(64bit)" \
        --depends "/usr/bin/setpriv" \
        --rpm-digest "sha256" \
        --rpm-compression "xz" \
        --rpm-os "linux" \
        --rpm-use-file-permissions \
        --rpm-user root \
        --rpm-group root \
        --rpm-posttrans "$NORM_SCRIPTS_DIR/postinstall" \
        --rpm-rpmbuild-define "_rpmformat 4" \
        --rpm-rpmbuild-define "source_date_epoch_from_changelog 0" \
        --rpm-rpmbuild-define "clamp_mtime_to_source_date_epoch 1" \
        --rpm-rpmbuild-define "use_source_date_epoch_as_buildtime 1" \
        "${FPM_COMMON[@]}"
    touch -d "@$SOURCE_DATE_EPOCH" "$RPM_FILE"
    echo "  ✓ .rpm package created: $RPM_FILE"
else
    echo "[4/4] Skipping .rpm build."
fi

echo
echo "========================================"
echo " INSTALLER BUILD SUCCESSFUL"
echo "========================================"
echo "Output directory: $OUTPUT_DIR"
$BUILD_DEB && echo "  .deb: $(basename "$DEB_FILE")"
$BUILD_RPM && echo "  .rpm: $(basename "$RPM_FILE")"
echo
