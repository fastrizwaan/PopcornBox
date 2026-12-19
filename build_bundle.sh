#!/usr/bin/env bash

# Builds the local PopcornBox 4.0 using its Flatpak manifest
cd "$(dirname "$0")"

# The SDK extension the CloudStream bridge is built with (system or user install).
JDK_EXT=org.freedesktop.Sdk.Extension.openjdk21//26.08
if ! flatpak info "$JDK_EXT" >/dev/null 2>&1; then
    echo "Installing $JDK_EXT..."
    flatpak install --user -y --noninteractive flathub "$JDK_EXT"
fi

# The CloudStream bridge's source, as one reproducible tar: flatpak-builder
# caches a file source by its content (a dir source is rebuilt every run), so
# the bridge is only rebuilt when something in cloudstream-bridge/ changed.
./cloudstream-bridge/tools/pack-source.sh

echo "Building PopcornBox 4.0 flatpak..."
flatpak-builder --user --install --force-clean --disable-rofiles-fuse build-dir build-aux/flatpak/io.github.fastrizwaan.PopcornBox.json
echo "Build complete! You can run it with: 
flatpak run io.github.fastrizwaan.PopcornBox"
