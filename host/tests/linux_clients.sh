#!/usr/bin/env bash
# Run only on the disposable fixture repository (text-only installers).
# Uses isolated containers, never modifies the workstation's package database.
set -euo pipefail
repo=$(realpath "${1:?Expected fixture repository root}")
[[ -f "$repo/signbridge-archive-keyring.gpg" ]]
mount=(--rm -i -v "$repo:/fixture:ro")

docker run "${mount[@]}" debian:bookworm-slim bash -eu <<'DEBIAN'
useradd -m -s /bin/bash pilot
cp /fixture/signbridge-archive-keyring.gpg /etc/apt/keyrings/
sed 's@https://packages.ase.ro/signbridge@file:/fixture@g' /fixture/apt/signbridge.sources >/etc/apt/sources.list.d/signbridge.sources
apt-get -qq update
apt-get -y --no-install-recommends install signbridge=1.0.0-1 >/dev/null
test "$(/opt/signbridge/SignBridge --version)" = 1.0.0
apt-get -y install --only-upgrade signbridge >/dev/null
test "$(/opt/signbridge/SignBridge --version)" = 1.1.0
for lib in libGL.so.1 libEGL.so.1 libxkbcommon-x11.so.0 libxcb-icccm.so.4 libpcsclite.so.1; do
    ldconfig -p | grep -Fq "$lib "
done
test -s /home/pilot/.config/google-chrome/NativeMessagingHosts/com.ase.signer.json
test -s /home/pilot/.mozilla/native-messaging-hosts/com.ase.signer.json
test "$(stat -c %U /home/pilot/.mozilla/native-messaging-hosts/com.ase.signer.json)" = pilot
apt-get -y remove signbridge >/dev/null
test ! -e /home/pilot/.mozilla/native-messaging-hosts/com.ase.signer.json
echo 'Debian: signed APT install, upgrade, browser registration and removal OK'
DEBIAN

docker run "${mount[@]}" fedora:43 bash -eu <<'FEDORA'
useradd -m -s /bin/bash pilot
mkdir -p /etc/pki/rpm-gpg
cp /fixture/signbridge-archive-keyring.asc /etc/pki/rpm-gpg/
sed 's@https://packages.ase.ro/signbridge@file:///fixture@g' /fixture/rpm/signbridge.repo >/etc/yum.repos.d/signbridge.repo
# Keep distro repositories available for dependencies, not for SignBridge.
dnf -y --setopt=install_weak_deps=False --setopt=fedora.excludepkgs=signbridge --setopt=updates.excludepkgs=signbridge install signbridge-1.0.0-1.x86_64 >/dev/null
test "$(/opt/signbridge/SignBridge --version)" = 1.0.0
dnf -y --repo=signbridge upgrade signbridge >/dev/null
test "$(/opt/signbridge/SignBridge --version)" = 1.1.0
for lib in libGL.so.1 libEGL.so.1 libxkbcommon-x11.so.0 libxcb-icccm.so.4 libpcsclite.so.1; do
    ldconfig -p | grep -Fq "$lib "
done
test -s /home/pilot/.config/google-chrome/NativeMessagingHosts/com.ase.signer.json
test -s /home/pilot/.mozilla/native-messaging-hosts/com.ase.signer.json
test "$(stat -c %U /home/pilot/.mozilla/native-messaging-hosts/com.ase.signer.json)" = pilot
dnf -y --repo=signbridge remove signbridge >/dev/null
test ! -e /home/pilot/.mozilla/native-messaging-hosts/com.ase.signer.json
echo 'Fedora: signed DNF install, upgrade, browser registration and removal OK'
FEDORA
