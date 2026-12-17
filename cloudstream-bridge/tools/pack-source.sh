#!/usr/bin/env bash
# Packs cloudstream-bridge/ (without build output) into
# dist/cloudstream-bridge-src.tar, the source the Flatpak manifest builds the
# bridge from. A "dir" source is rebuilt on every flatpak-builder run; a "file"
# source is cached by its content. The tar is reproducible (sorted names, fixed
# times and owners), so the same files give the same tar and a cache hit.
set -euo pipefail
cd "$(dirname "$0")/.."

OUT=dist/cloudstream-bridge-src.tar
mkdir -p dist
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --format=gnu \
    --anchored --exclude=./dist --exclude=./maven-repo --exclude=./build --exclude=./.gradle --exclude=./.kotlin \
    --exclude='./*/build' \
    -cf "$OUT.tmp" .
# Keep the old file when nothing changed.
if cmp -s "$OUT.tmp" "$OUT"; then rm "$OUT.tmp"; else mv "$OUT.tmp" "$OUT"; fi
