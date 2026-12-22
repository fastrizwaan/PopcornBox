#!/usr/bin/env bash
# Builds the PopcornBox AppImage from the Flatpak build's /app tree and the
# installed GNOME runtime it runs on (plus Mesa, the extra codecs and, when
# installed, the runtime's translations).
#
# usage: build-appimage.sh APP_TREE OUTPUT.AppImage
#   APP_TREE  the Flatpak's /app (flatpak-builder's build-dir/files)
#
# Needs: flatpak with org.gnome.Platform, org.freedesktop.Platform.GL.default
# and org.freedesktop.Platform.codecs-extra installed for this architecture;
# curl, tar, sha256sum. Downloads (checked by sha256) go to $DL.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
APP_TREE=$(realpath "${1:?usage: build-appimage.sh APP_TREE OUTPUT.AppImage}")
OUT=$(realpath -m "${2:?usage: build-appimage.sh APP_TREE OUTPUT.AppImage}")
APP_ID=io.github.fastrizwaan.PopcornBox
MANIFEST=$REPO/build-aux/flatpak/$APP_ID.json
ARCH=${ARCH:-$(uname -m)}
WORK=${WORK:-$(mktemp -d)}
DL=${DL:-$WORK/downloads}
APPDIR=$WORK/AppDir

# Pinned downloads: the Java runtime for the CloudStream bridge (built for old
# glibc, so it runs on any distribution), appimagetool and the AppImage runtime.
JDK_VERSION=21.0.13.1_2
JDK_TAG=jdk-21.0.13.1%2B2
case $ARCH in
    x86_64)
        LDSO=ld-linux-x86-64.so.2; JARCH=x64
        JDK_SHA=bb8a93f9ae6e7a693b2b721e85dbeff26ae1a77447985a8d7afcdd9c7cf6222e
        TOOL_SHA=ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0
        RUNTIME_SHA=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d ;;
    aarch64)
        LDSO=ld-linux-aarch64.so.1; JARCH=aarch64
        JDK_SHA=8c72816a6b308842d5ed1f13e5826b69c567da4784f7238d7e800efa71fe54b1
        TOOL_SHA=f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158
        RUNTIME_SHA=00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444 ;;
    *) echo "Unsupported architecture: $ARCH" >&2; exit 1 ;;
esac
TRIPLET=$ARCH-linux-gnu
# Library folders, relative to the AppDir, in the Flatpak's order: the app,
# Mesa, the extra codecs, the runtime, then the runtime's private folders its
# libraries name by absolute path.
LIBDIRS="app/lib runtime/lib/$TRIPLET/GL/default/lib runtime/lib/$TRIPLET/codecs-extra/lib runtime/lib/$TRIPLET
runtime/lib runtime/lib/$TRIPLET/pulseaudio runtime/lib/$TRIPLET/gvfs runtime/lib/$TRIPLET/libproxy
runtime/lib/$TRIPLET/tinysparql-3.0"
LIBDIRS=$(echo $LIBDIRS)

fetch() {  # url sha256 file
    local url=$1 sha=$2 file=$DL/$3
    mkdir -p "$DL"
    if ! echo "$sha  $file" | sha256sum -c --status 2>/dev/null; then
        echo "Downloading $url" >&2
        curl -sSLf --retry 3 -o "$file.part" "$url"
        echo "$sha  $file.part" | sha256sum -c --status || { echo "Checksum mismatch: $url" >&2; exit 1; }
        mv "$file.part" "$file"
    fi
    echo "$file"
}

location() { flatpak info --show-location "$1" 2>/dev/null || true; }

GNOME=$(sed -n 's/.*"runtime-version": *"\([^"]*\)".*/\1/p' "$MANIFEST" | head -n1)
PLATFORM=$(location "org.gnome.Platform/$ARCH/$GNOME")
[ -n "$PLATFORM" ] || { echo "org.gnome.Platform//$GNOME ($ARCH) is not installed" >&2; exit 1; }
# The extension branches the runtime names for itself (26.08, 26.08-extra).
ext_version() {
    flatpak info -m "org.gnome.Platform/$ARCH/$GNOME" |
        awk -v want="[Extension $1]" '/^\[/ { on = ($0 == want) }
            on && /^version *=/ { sub(/^version *= */, ""); print; exit }'
}
CODECS_BRANCH=$(ext_version org.freedesktop.Platform.codecs-extra)
GL_BRANCH=${CODECS_BRANCH%-extra}
GL=$(location "org.freedesktop.Platform.GL.default/$ARCH/$GL_BRANCH")
CODECS=$(location "org.freedesktop.Platform.codecs-extra/$ARCH/$CODECS_BRANCH")
LOCALE=$(location "org.gnome.Platform.Locale/$ARCH/$GNOME")
[ -n "$GL" ] || { echo "org.freedesktop.Platform.GL.default//$GL_BRANCH ($ARCH) is not installed" >&2; exit 1; }
[ -n "$CODECS" ] || { echo "org.freedesktop.Platform.codecs-extra//$CODECS_BRANCH ($ARCH) is not installed" >&2; exit 1; }

echo "Assembling the AppDir in $APPDIR"
rm -rf "$APPDIR"
mkdir -p "$APPDIR"
RT=$APPDIR/runtime
LIB=$RT/lib/$TRIPLET
cp -a "$PLATFORM/files" "$RT"
mkdir -p "$LIB/GL"
cp -a "$GL/files" "$LIB/GL/default"
cp -a "$CODECS/files" "$LIB/codecs-extra"
if [ -n "$LOCALE" ]; then
    # Only the languages PopcornBox is translated into.
    mkdir -p "$RT/share/runtime/locale"
    for po in "$REPO"/po/*.po; do
        lang=$(basename "$po" .po); lang=${lang%%_*}
        [ -d "$LOCALE/files/$lang" ] && cp -a "$LOCALE/files/$lang" "$RT/share/runtime/locale/"
    done
fi
cp -a "$APP_TREE" "$APPDIR/app"
rm -f "$APPDIR/app/manifest.json" "$APPDIR/app/.ref" "$RT/.ref" "$LIB/GL/default/.ref" "$LIB/codecs-extra/.ref"

# What PopcornBox never uses: WebKit, GJS, OpenCL, debug symbols, docs.
rm -rf "$LIB"/libwebkit* "$LIB"/libjavascriptcoregtk* "$LIB"/libmozjs* "$LIB"/libgjs* \
       "$RT"/libexec/webkit* "$RT"/share/i18n "$RT"/share/mythes "$RT"/share/doc "$RT"/share/man \
       "$RT"/share/info "$RT"/share/gtk-doc "$RT"/lib/debug "$LIB"/codecs-extra/lib/debug \
       "$LIB"/GL/default/OpenCL "$LIB"/GL/default/lib/libRusticlOpenCL* \
       "$LIB"/GL/default/lib/libclang-cpp* "$LIB"/GL/default/share/clc

# Absolute links point into the Flatpak's mounts (/usr, /etc, /app): make
# them relative to where those trees are now.
find "$APPDIR" -type l -lname '/*' -print0 | while IFS= read -r -d '' link; do
    target=$(readlink "$link")
    case $target in
        /app/*) new=$APPDIR/app/${target#/app/} ;;
        /usr/*) new=$RT/${target#/usr/} ;;
        /etc/*|/lib/*|/lib64/*|/bin/*|/sbin/*) new=$RT$target ;;
        *) continue ;;
    esac
    ln -sfn "$(realpath -m --relative-to="$(dirname "$link")" "$new")" "$link"
done

# Programs built against the runtime start through its glibc loader. Each
# keeps its name; the real binary sits beside it as .NAME.real. The wrapper
# finds everything from its own location: glycin starts its loaders with an
# empty environment.
wrap() {
    local bin=$1 dir name root
    dir=$(dirname "$bin"); name=$(basename "$bin")
    [ -f "$bin" ] && [ ! -L "$bin" ] || { echo "cannot wrap $bin" >&2; exit 1; }
    root=$(realpath --relative-to="$dir" "$APPDIR")
    mv "$bin" "$dir/.$name.real"
    cat > "$bin" <<EOF
#!/bin/sh
d=\$(dirname "\$(readlink -f "\$0")")
r=\$d/$root
p=
for l in $LIBDIRS; do p=\${p:+\$p:}\$r/\$l; done
exec "\$r/runtime/lib/$TRIPLET/$LDSO" --library-path "\$p" --argv0 "\$d/\${0##*/}" "\$d/.$name.real" "\$@"
EOF
    chmod 755 "$bin"
}
PYTHON=$(basename "$(readlink -f "$RT/bin/python3")")
# Python finds the app's modules and libraries in the AppImage, not under /app.
install -m644 "$HERE/sitecustomize.py" "$RT/lib/$PYTHON/sitecustomize.py"
wrap "$RT/bin/$PYTHON"
for b in ffmpeg ffprobe notify-send gio; do wrap "$RT/bin/$b"; done
wrap "$RT/bin/bwrap"
for b in "$RT"/libexec/glycin-loaders/*/*; do wrap "$b"; done
wrap "$APPDIR/app/bin/mpv"

# PATH: the runtime's tools the app runs by name, yt-dlp with the bundled
# Python, and xdg-open from the host.
mkdir -p "$APPDIR/path"
for b in ffmpeg ffprobe notify-send; do ln -s "../runtime/bin/$b" "$APPDIR/path/$b"; done
ln -s ../app/bin/mpv "$APPDIR/path/mpv"
ln -s ../app/bin/deno "$APPDIR/path/deno"
cat > "$APPDIR/path/yt-dlp" <<'EOF'
#!/bin/sh
exec "$POPCORNBOX_APPDIR/runtime/bin/python3" "$POPCORNBOX_PREFIX/bin/yt-dlp" "$@"
EOF
cat > "$APPDIR/path/xdg-open" <<'EOF'
#!/bin/sh
exec "$POPCORNBOX_APPDIR/host-exec" xdg-open "$@"
EOF
# Glycin looks for bwrap on PATH and sandboxes its image loaders with it, but
# its sandbox only mounts the host's /usr. A bwrap that fails makes glycin run
# the bundled loaders directly. (The plugin sandbox uses the real bwrap.)
# (glycin treats a failure as "no bwrap" only on messages it knows.)
cat > "$APPDIR/path/bwrap" <<'EOF'
#!/bin/sh
echo "bwrap: No permissions to create a new namespace" >&2
exit 1
EOF
chmod 755 "$APPDIR/path/yt-dlp" "$APPDIR/path/xdg-open" "$APPDIR/path/bwrap"

# The CloudStream bridge's Java: the same modules, from a JDK built for old
# glibc, since Java can't start through the bundled loader.
JDK_TAR=$(fetch "https://github.com/adoptium/temurin21-binaries/releases/download/$JDK_TAG/OpenJDK21U-jdk_${JARCH}_linux_hotspot_$JDK_VERSION.tar.gz" \
    "$JDK_SHA" "temurin-$JDK_VERSION-$JARCH.tar.gz")
rm -rf "$WORK/jdk" && mkdir -p "$WORK/jdk"
tar -xzf "$JDK_TAR" -C "$WORK/jdk" --strip-components=1
MODULES=$(sed -n 's/^MODULES=//p' "$REPO/cloudstream-bridge/install.sh")
BRIDGE=$APPDIR/app/share/popcorn-box/cloudstream-bridge
rm -rf "$BRIDGE/jre"
"$WORK/jdk/bin/jlink" --add-modules "$MODULES" --strip-debug --no-man-pages --no-header-files \
    --compress=zip-6 --output "$BRIDGE/jre"
"$BRIDGE/jre/bin/java" -version 2>&1 | head -n1

# The AppImage's own files.
sed -e "s|@TRIPLET@|$TRIPLET|g" -e "s|@LIBDIRS@|$LIBDIRS|g" "$HERE/AppRun" > "$APPDIR/AppRun"
install -m755 "$HERE/host-exec" "$APPDIR/host-exec"
chmod 755 "$APPDIR/AppRun"
cp "$APPDIR/app/share/applications/$APP_ID.desktop" "$APPDIR/"
cp "$APPDIR/app/share/icons/hicolor/scalable/apps/$APP_ID.svg" "$APPDIR/"
ln -s "$APP_ID.svg" "$APPDIR/.DirIcon"
mkdir -p "$APPDIR/usr/share/metainfo"
cp "$APPDIR/app/share/metainfo/$APP_ID.metainfo.xml" "$APPDIR/usr/share/metainfo/$APP_ID.appdata.xml"

TOOL=$(fetch "https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-$ARCH.AppImage" "$TOOL_SHA" "appimagetool-$ARCH.AppImage")
RUNTIME=$(fetch "https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-$ARCH" "$RUNTIME_SHA" "runtime-$ARCH")
chmod +x "$TOOL"
du -sh "$APPDIR"
ARCH=$ARCH "$TOOL" --appimage-extract-and-run --no-appstream --comp zstd \
    --runtime-file "$RUNTIME" "$APPDIR" "$OUT"
ls -l "$OUT"
