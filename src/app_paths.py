# app_paths.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Where the app's own files are installed.

The Flatpak installs them under /app. The AppImage carries the same tree and
names its location in POPCORNBOX_PREFIX, since its mount point changes every
time it starts.
"""

import os

PREFIX = os.environ.get("POPCORNBOX_PREFIX") or "/app"
PKGDATADIR = os.path.join(PREFIX, "share", "popcorn-box")

# Where a host other than the Flatpak (Android, a headless engine) keeps the
# app's data and cache. Unset: the Flatpak's folders.
DATA_DIR_OVERRIDE = os.environ.get("POPCORNBOX_DATA_DIR") or None
CACHE_DIR_OVERRIDE = os.environ.get("POPCORNBOX_CACHE_DIR") or None


def prefix_path(*parts) -> str:
    """A path inside the app's install tree, e.g. prefix_path("bin", "deno")."""
    return os.path.join(PREFIX, *parts)


def appimage_dir():
    """The AppImage's mounted folder when running from the AppImage, else None."""
    return os.environ.get("POPCORNBOX_APPDIR") or None
