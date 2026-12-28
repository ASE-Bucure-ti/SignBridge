#!/bin/bash
# Script-free Apple Silicon installer. No login session, profile or browser required.
set -euo pipefail
umask 022
cd "$(dirname "$0")/../.."
tools=packagers/macos
python=./build/macos-venv/bin/python3
version=$("$python" -c 'from signbridge.config import APP_VERSION; print(APP_VERSION)')
identifier=com.ase.signbridge
out="$PWD/installers/macos/SignBridge-$version.pkg"
stage=$(mktemp -d "$PWD/build/installer.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
mkdir -p installers/macos
product=(--product "$stage/requirements.plist" --package "$stage/component.pkg"
         --identifier "$identifier" --version "$version")
case "${1:-}" in
    --sign)
        : "${DEVELOPER_ID_APP:?Missing Developer ID Application identity}"
        : "${DEVELOPER_ID_INST:?Missing Developer ID Installer identity}"
        : "${APPLE_TEAM_ID:?Missing Apple team ID}"
        : "${NOTARY_PROFILE:?Set NOTARY_PROFILE to your notarytool Keychain profile}"
        [[ "$DEVELOPER_ID_APP" == *"($APPLE_TEAM_ID)" && "$DEVELOPER_ID_INST" == *"($APPLE_TEAM_ID)" ]]
        "$python" "$tools/bundle.py" sign
        product+=(--sign "$DEVELOPER_ID_INST")
        ;;
    "") ;;
    *) echo "Usage: $0 [--sign]" >&2; exit 2 ;;
esac

"$python" "$tools/bundle.py" stage --directory "$stage"
pkgbuild --root "$stage/payload" --install-location / --ownership recommended \
    --component-plist "$stage/components.plist" \
    --identifier "$identifier" --version "$version" "$stage/component.pkg"
productbuild "${product[@]}" "$stage/product.pkg"
"$python" "$tools/verify_pkg.py" "$stage/product.pkg" "$version"

if [[ "${1:-}" == --sign ]]; then
    pkgutil --check-signature "$stage/product.pkg" | grep -F "$DEVELOPER_ID_INST"
    xcrun notarytool submit "$stage/product.pkg" --keychain-profile "$NOTARY_PROFILE" \
        --wait --output-format plist > "$stage/receipt.plist"
    plutil -p "$stage/receipt.plist"
    [[ "$(plutil -extract status raw -o - "$stage/receipt.plist")" == Accepted ]]
    xcrun stapler staple "$stage/product.pkg"
    xcrun stapler validate "$stage/product.pkg"
    spctl --assess --type install -v "$stage/product.pkg"
fi
mv "$stage/product.pkg" "$out"
echo "Built $out"
