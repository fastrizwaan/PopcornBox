#!/usr/bin/env bash

# Builds the local PopcornBox 5.1.1 using its Flatpak manifest
set -euo pipefail
cd "$(dirname "$0")"

MANIFEST=build-aux/flatpak/io.github.fastrizwaan.PopcornBox.json
FLATHUB_REPO=https://dl.flathub.org/repo/flathub.flatpakrepo

# Runtimes, SDKs and extensions go in the system installation; only the app
# itself is built and installed for the user.
need() {
    if flatpak info --system "$1" >/dev/null 2>&1; then
        return
    fi
    echo "Installing $1 (system)..."
    flatpak remote-add --system --if-not-exists flathub "$FLATHUB_REPO"
    flatpak install --system -y flathub "$1"
}

GNOME=$(sed -n 's/.*"runtime-version": *"\([^"]*\)".*/\1/p' "$MANIFEST" | head -n1)
[ -n "$GNOME" ] || { echo "No runtime-version in $MANIFEST" >&2; exit 1; }
need "org.gnome.Platform//$GNOME"
need "org.gnome.Sdk//$GNOME"

# The SDK extension the CloudStream bridge is built with. Its branch is the
# freedesktop version the GNOME SDK is based on (26.08 for GNOME 51), not the
# GNOME one that flatpak-builder names when the extension is missing.
JDK_BRANCH=$(flatpak info --system -m "org.gnome.Sdk//$GNOME" |
    awk '/^\[/ { in_ext = ($0 == "[Extension org.freedesktop.Sdk.Extension]") }
         in_ext && /^version *=/ { sub(/^version *= */, ""); v = $0 }
         END { print v }')
[ -n "$JDK_BRANCH" ] || { echo "org.gnome.Sdk//$GNOME names no SDK extension version" >&2; exit 1; }
need "org.freedesktop.Sdk.Extension.openjdk21//$JDK_BRANCH"

# The CloudStream bridge's source, as one reproducible tar: flatpak-builder
# caches a file source by its content (a dir source is rebuilt every run), so
# the bridge is only rebuilt when something in cloudstream-bridge/ changed.
./cloudstream-bridge/tools/pack-source.sh

echo "Building PopcornBox 5.1.1 flatpak..."
flatpak-builder --user --install --force-clean --disable-rofiles-fuse build-dir "$MANIFEST"
echo "Build complete! You can run it with: 
flatpak run io.github.fastrizwaan.PopcornBox"
