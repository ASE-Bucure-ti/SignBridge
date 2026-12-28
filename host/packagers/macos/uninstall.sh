#!/bin/sh
# Embedded at build time in the signed Finder executable. No user-supplied
# paths, interpreter arguments or external script files run as administrator.
set -eu
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
app=/Applications/SignBridge.app
host="$app/Contents/MacOS/SignBridgeHost"
test "$(id -u)" = 0
test ! -L "$app"
test "$(stat -f %u "$app")" = 0
test "$(plutil -extract CFBundleIdentifier raw -o - "$app/Contents/Info.plist")" = com.ase.signbridge
test -f "$host"
if pgrep -x SignBridgeHost >/dev/null; then exit 75; fi

set -- /Library/Google/Chrome/NativeMessagingHosts/com.ase.signer.json \
       /Library/Microsoft/Edge/NativeMessagingHosts/com.ase.signer.json \
       "/Library/Application Support/Mozilla/NativeMessagingHosts/com.ase.signer.json"
# Fail before changing anything if another installer owns a registration.
for file do
    test ! -L "$file"
    if test -e "$file"; then
        test -f "$file"
        test "$(cd -P "${file%/*}" && pwd -P)" = "${file%/*}"
        test "$(stat -f %u "$file")" = 0
        test "$(plutil -extract name raw -o - "$file")" = com.ase.signer
        test "$(plutil -extract path raw -o - "$file")" = "$host"
    fi
done
for file do
    if test -f "$file"; then rm "$file"; fi
done
rm -rf "$app"
if pkgutil --pkg-info com.ase.signbridge >/dev/null 2>&1; then
    pkgutil --forget com.ase.signbridge >/dev/null
fi
