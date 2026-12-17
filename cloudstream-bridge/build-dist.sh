#!/usr/bin/env bash
# Builds the prebuilt CloudStream bridge the Flatpak manifest unpacks:
#   cloudstream-bridge/dist/popcornbox-cloudstream-bridge.tar.gz
# with lib/ (the bridge and its jars), jre/ (a Java 21 runtime trimmed with jlink)
# and the notices. As in Stream Goat, the Java build runs here (with network for
# Gradle), not inside flatpak-builder.
#
# Needs a JDK 21, best the Flatpak openjdk21 SDK extension of the app's runtime
# (flatpak install flathub org.freedesktop.Sdk.Extension.openjdk21//26.08), whose
# libraries match the GNOME runtime; JAVA_HOME is the fallback.
set -euo pipefail
cd "$(dirname "$0")"

DEVUZ_URL=https://github.com/devadobe11-pixel/Devuz.git
DEVUZ_COMMIT=6db5285fc82aa93ed9883eb7cb7fdee7cd9f786e
OUT=dist/popcornbox-cloudstream-bridge.tar.gz
# What plugins get: Android gives them about java.base; the rest is for TLS, Jackson, Rhino, OkHttp and images
# (Stream Goat's list).
MODULES=java.base,java.desktop,java.logging,java.management,java.naming,java.net.http,java.prefs,java.scripting,java.sql,java.xml,jdk.charsets,jdk.crypto.ec,jdk.localedata,jdk.unsupported,jdk.zipfs,jdk.httpserver

find_jdk() {
    local candidates=()
    for base in "$HOME/.local/share/flatpak" /var/lib/flatpak; do
        for d in "$base"/runtime/org.freedesktop.Sdk.Extension.openjdk21/*/*/active/files/jvm/openjdk-21; do
            candidates+=("$d")
        done
    done
    candidates+=("${JAVA_HOME:-}")
    for d in "${candidates[@]}"; do
        if [ -n "$d" ] && [ -x "$d/bin/jlink" ] && "$d/bin/java" -version 2>&1 | grep -q '"21'; then
            echo "$d"
            return
        fi
    done
    return 1
}

JDK=$(find_jdk) || { echo "No JDK 21 found: install org.freedesktop.Sdk.Extension.openjdk21//26.08 or set JAVA_HOME" >&2; exit 1; }
echo "JDK: $JDK"

# Its own clone at the pinned commit (DEVUZ_DIR to use another checkout as it is).
DEVUZ=${DEVUZ_DIR:-build/devuz}
if [ -z "${DEVUZ_DIR:-}" ] && [ ! -d "$DEVUZ/.git" ]; then
    echo "Fetching Devuz $DEVUZ_COMMIT..."
    git init -q "$DEVUZ"
    git -C "$DEVUZ" remote add origin "$DEVUZ_URL"
fi
if [ -z "${DEVUZ_DIR:-}" ] && [ "$(git -C "$DEVUZ" rev-parse HEAD 2>/dev/null)" != "$DEVUZ_COMMIT" ]; then
    git -C "$DEVUZ" fetch -q --depth 1 origin "$DEVUZ_COMMIT"
    git -C "$DEVUZ" checkout -q "$DEVUZ_COMMIT"
fi

JAVA_HOME="$JDK" ./gradlew --no-daemon --console=plain -q \
    -PdevuzDir="$(cd "$DEVUZ" && pwd)" \
    -Porg.gradle.java.installations.auto-download=false \
    -Porg.gradle.java.installations.paths="$JDK" \
    installDist

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/cloudstream-bridge"
cp -r build/install/popcornbox-cloudstream-bridge/lib "$STAGE/cloudstream-bridge/"
"$JDK/bin/jlink" --add-modules "$MODULES" --strip-debug --no-man-pages --no-header-files \
    --compress=zip-6 --output "$STAGE/cloudstream-bridge/jre"
test -x "$STAGE/cloudstream-bridge/jre/bin/java" || { echo "jlink made no bin/java" >&2; exit 1; }
install -m644 NOTICE.md "$STAGE/cloudstream-bridge/NOTICE.md"
install -m644 "$DEVUZ/LICENSE" "$STAGE/cloudstream-bridge/LICENSE.Devuz"
install -m644 "$DEVUZ/THIRD_PARTY_NOTICES.md" "$STAGE/cloudstream-bridge/THIRD_PARTY_NOTICES.Devuz.md"

mkdir -p dist
tar -C "$STAGE" -czf "$OUT.tmp" cloudstream-bridge
mv "$OUT.tmp" "$OUT"
echo "Built cloudstream-bridge/$OUT ($(du -h "$OUT" | cut -f1))"
