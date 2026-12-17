#!/usr/bin/env bash
# Builds the CloudStream bridge and installs it with its own trimmed Java 21:
#   ./install.sh /app/share/popcorn-box/cloudstream-bridge
# puts lib/ (the bridge and its jars), jre/ (made with jlink) and the notices
# there. The Flatpak manifest runs it inside flatpak-builder, where the JDK
# and Gradle come from the org.freedesktop.Sdk.Extension.openjdk21 SDK
# extension. The build is offline: flatpak-builder has put every Maven artifact
# in maven-repo/ (maven-sources.json in the manifest).
set -euo pipefail
cd "$(dirname "$0")"

# What plugins get: Android gives them about java.base; the rest is for TLS, Jackson, Rhino, OkHttp and images.
MODULES=java.base,java.desktop,java.logging,java.management,java.naming,java.net.http,java.prefs,java.scripting,java.sql,java.xml,jdk.charsets,jdk.crypto.ec,jdk.localedata,jdk.unsupported,jdk.zipfs,jdk.httpserver

# The SDK extension: mounted at /usr/lib/sdk/openjdk21 inside flatpak-builder;
# outside it (tools/update-maven-sources.sh, local work) the installed extension.
find_jdk() {
    local d
    for d in /usr/lib/sdk/openjdk21/jvm/openjdk-21 \
             "$HOME"/.local/share/flatpak/runtime/org.freedesktop.Sdk.Extension.openjdk21/*/*/active/files/jvm/openjdk-21 \
             /var/lib/flatpak/runtime/org.freedesktop.Sdk.Extension.openjdk21/*/*/active/files/jvm/openjdk-21; do
        if [ -x "$d/bin/jlink" ]; then
            echo "$d"
            return
        fi
    done
    return 1
}

JDK=$(find_jdk) || { echo "No JDK 21: flatpak install flathub org.freedesktop.Sdk.Extension.openjdk21//26.08" >&2; exit 1; }
if [ "${1:-}" = --print-jdk ]; then echo "$JDK"; exit 0; fi
DEST=${1:?usage: install.sh DEST}

export JAVA_HOME="$JDK"
export GRADLE_USER_HOME=${GRADLE_USER_HOME:-$PWD/.gradle/home}
"$JDK/../../gradle/bin/gradle" --no-daemon --console=plain -q --offline \
    -Pkotlin.compiler.execution.strategy=in-process \
    -Porg.gradle.java.installations.auto-download=false \
    -Porg.gradle.java.installations.paths="$JDK" \
    installDist

rm -rf "$DEST"
mkdir -p "$DEST"
cp -r build/install/popcornbox-cloudstream-bridge/lib "$DEST/"
"$JDK/bin/jlink" --add-modules "$MODULES" --strip-debug --no-man-pages --no-header-files \
    --compress=zip-6 --output "$DEST/jre"
test -x "$DEST/jre/bin/java" || { echo "jlink made no bin/java" >&2; exit 1; }
install -m644 NOTICE.md third_party/LICENSE.Devuz third_party/THIRD_PARTY_NOTICES.Devuz.md "$DEST/"
echo "Installed the CloudStream bridge in $DEST"
