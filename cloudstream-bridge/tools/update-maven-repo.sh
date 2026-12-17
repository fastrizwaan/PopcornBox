#!/usr/bin/env bash
# Refills maven-repo/, the bridge's offline copy of every Maven artifact its
# build needs (Gradle plugins, the Kotlin compiler, the libraries). Run it after
# changing gradle/libs.versions.toml or a build file's dependencies: it is the
# only step that goes online. It resolves everything into a fresh Gradle home
# from Maven Central, Google and JitPack, then lays those files out as a Maven
# repository, so maven-repo/ holds exactly what the build uses.
set -euo pipefail
cd "$(dirname "$0")/.."

JDK=${JDK:-$(./build-dist.sh --print-jdk)}
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
# Reuse the Gradle distribution already downloaded by the wrapper, if any.
if [ -d "${GRADLE_USER_HOME:-$HOME/.gradle}/wrapper/dists" ]; then
    mkdir -p "$TMP/wrapper"
    cp -r "${GRADLE_USER_HOME:-$HOME/.gradle}/wrapper/dists" "$TMP/wrapper/"
fi

JAVA_HOME="$JDK" GRADLE_USER_HOME="$TMP" ./gradlew --no-daemon --console=plain -q \
    --no-configuration-cache -PonlineRepos -I tools/resolve-all.init.gradle.kts \
    -Porg.gradle.java.installations.auto-download=false \
    -Porg.gradle.java.installations.paths="$JDK" \
    installDist testClasses :testplugin:jar :testpluginui:jar resolveAll

rm -rf maven-repo.new
CACHE="$TMP/caches/modules-2/files-2.1"
( cd "$CACHE" && find . -type f ) | while read -r f; do
    IFS=/ read -r _ group module version _hash name <<<"$f"
    dest="maven-repo.new/${group//.//}/$module/$version"
    mkdir -p "$dest"
    cp "$CACHE/$f" "$dest/$name"
done
rm -rf maven-repo
mv maven-repo.new maven-repo
echo "maven-repo: $(find maven-repo -type f | wc -l) files, $(du -sh maven-repo | cut -f1)"
