#!/usr/bin/env bash

# Builds the local PopcornBox 3.3 using its Flatpak manifest
cd "$(dirname "$0")"

# The CloudStream bridge and its Java runtime are prebuilt, offline, from what
# is in cloudstream-bridge/: rebuilt when its sources changed since the last tarball.
BRIDGE_DIST=cloudstream-bridge/dist/popcornbox-cloudstream-bridge.tar.gz
if [ ! -f "$BRIDGE_DIST" ] || [ -n "$(find cloudstream-bridge -path cloudstream-bridge/dist -prune -o \
        -path cloudstream-bridge/maven-repo -prune -o -path cloudstream-bridge/gradle-dist -prune -o -path '*/build' -prune -o -path '*/.gradle' -prune -o -path '*/.kotlin' -prune -o -type f -newer "$BRIDGE_DIST" -print -quit)" ]; then
    echo "Building the CloudStream bridge..."
    ./cloudstream-bridge/build-dist.sh
fi

echo "Building PopcornBox 3.3 flatpak..."
flatpak-builder --user --install --force-clean --disable-rofiles-fuse build-dir build-aux/flatpak/io.github.fastrizwaan.PopcornBox.json
echo "Build complete! You can run it with: 
flatpak run io.github.fastrizwaan.PopcornBox"
