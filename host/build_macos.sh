#!/bin/bash
# Build an Apple Silicon app. Developer ID is only used in the packaging step.
set -euo pipefail
cd "$(dirname "$0")"
# The SSH job directory stays private (0700); installed resources must not be.
umask 022
[[ "$(uname -s)-$(uname -m)" = Darwin-arm64 ]] || {
    echo "Build on an Apple Silicon Mac, without Rosetta." >&2
    exit 1
}
for library in libeToken.dylib libcrypto.1.1.dylib libidplug-pkcs11.dylib; do
    lipo -verify_arch arm64 "libs/$library"
done

# Homebrew's interpreter can bring in libraries that require the build Mac's
# version of macOS. Use it only to bootstrap a pinned, portable interpreter.
export MACOSX_DEPLOYMENT_TARGET=14.0
export UV_PYTHON_INSTALL_DIR="$PWD/build/macos-python"
export UV_CACHE_DIR="$PWD/build/macos-cache"
tools="$PWD/build/macos-tools"
if [[ ! -x "$tools/bin/python3" ]]; then
    "${PYTHON:-python3.12}" -m venv "$tools"
fi
"$tools/bin/python3" -m pip install --only-binary=:all: uv==0.14.0
"$tools/bin/uv" --no-config python install 3.12.16 --no-bin
python=$("$tools/bin/uv" --no-config python find --managed-python --no-project 3.12.16)
"$python" -m venv build/macos-venv
source build/macos-venv/bin/activate
python3 -c 'import platform, sys; assert platform.machine() == "arm64" and sys.version_info[:3] == (3, 12, 16)'
python3 -m pip install -r requirements.txt

mkdir -p build/SignBridge.iconset
for size in 16 32 128 256 512; do
    sips -z "$size" "$size" logo.png --out "build/SignBridge.iconset/icon_${size}x${size}.png" >/dev/null
    sips -z "$((size*2))" "$((size*2))" logo.png --out "build/SignBridge.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns -o build/SignBridge.icns build/SignBridge.iconset
SIGNBRIDGE_SIGNING=0 python3 -m PyInstaller --clean --noconfirm signbridge.spec
python3 packagers/macos/bundle.py prepare
echo "Built dist/SignBridge.app. Use packagers/macos/build-installer.sh to create the installer."
