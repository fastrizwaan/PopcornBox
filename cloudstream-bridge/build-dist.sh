#!/usr/bin/env bash
# Builds the prebuilt CloudStream bridge the Flatpak manifest unpacks:
#   cloudstream-bridge/dist/popcornbox-cloudstream-bridge.tar.gz
# with lib/ (the bridge and its jars), jre/ (a Java 21 runtime trimmed with jlink)
# and the notices. The Java build runs here, not inside flatpak-builder, and
# offline: the Maven artifacts it needs are in maven-repo/.
#
# Needs a JDK 21, best the Flatpak openjdk21 SDK extension of the app's runtime
# (flatpak install flathub org.freedesktop.Sdk.Extension.openjdk21//26.08), whose
# libraries match the GNOME runtime; JAVA_HOME is the fallback.
set -euo pipefail
cd "$(dirname "$0")"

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
if [ "${1:-}" = --print-jdk ]; then echo "$JDK"; exit 0; fi
echo "JDK: $JDK"

# --offline: every Maven artifact comes from maven-repo/ (tools/update-maven-repo.sh).
JAVA_HOME="$JDK" ./gradlew --no-daemon --console=plain -q --offline \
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
install -m644 third_party/LICENSE.Devuz third_party/THIRD_PARTY_NOTICES.Devuz.md "$STAGE/cloudstream-bridge/"

mkdir -p dist
tar -C "$STAGE" -czf "$OUT.tmp" cloudstream-bridge
mv "$OUT.tmp" "$OUT"
echo "Built cloudstream-bridge/$OUT ($(du -h "$OUT" | cut -f1))"
