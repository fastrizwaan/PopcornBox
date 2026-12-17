#!/usr/bin/env bash
# Rewrites maven-sources.json, the list (URL + sha256) of every Maven artifact
# the bridge build needs, which the Flatpak manifest downloads for the offline
# build. Run it after changing gradle/libs.versions.toml or a build file's
# dependencies. It resolves everything online into a fresh Gradle home, so the
# list holds exactly what the build uses.
set -euo pipefail
cd "$(dirname "$0")/.."

JDK=$(./install.sh --print-jdk)
GRADLE=$JDK/../../gradle/bin/gradle
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

JAVA_HOME="$JDK" GRADLE_USER_HOME="$TMP" "$GRADLE" --no-daemon --console=plain -q \
    --no-configuration-cache -PonlineRepos -I tools/resolve-all.init.gradle.kts \
    -Porg.gradle.java.installations.auto-download=false \
    -Porg.gradle.java.installations.paths="$JDK" \
    installDist testClasses :testplugin:jar :testpluginui:jar resolveAll

python3 -I tools/maven-sources.py "$TMP/caches/modules-2/files-2.1" maven-sources.json
