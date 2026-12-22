# PopcornBox AppImage: replaces the runtime's sitecustomize.py.
#
# In the Flatpak, the runtime's sitecustomize adds /app's site-packages to
# sys.path. Here the app's tree is wherever the AppImage is mounted.

import os
import sys
import sysconfig

_prefix = os.environ.get("POPCORNBOX_PREFIX") or "/app"
_path = os.path.join(_prefix, sysconfig.get_config_var("platlibdir"),
                     "python" + sysconfig.get_config_var("py_version_short"), "site-packages")

for _position, _item in enumerate(sys.path):  # noqa: B007
    if _item.startswith(sys.base_prefix) and _item.endswith("site-packages"):
        break
else:
    _position = -1
sys.path.insert(_position, _path)


def _install_find_library():
    # ctypes.util.find_library asks the host's ldconfig cache, which doesn't
    # know the AppImage's libraries (python-mpv finds libmpv this way).
    import ctypes.util

    original = ctypes.util.find_library

    def find_library(name):
        wanted = f"lib{name}.so"
        for d in os.environ.get("POPCORNBOX_LIBPATH", "").split(":"):
            try:
                names = os.listdir(d) if d else ()
            except OSError:
                continue
            hits = sorted(n for n in names if n == wanted or n.startswith(wanted + "."))
            if hits:
                return os.path.join(d, hits[0])
        return original(name)

    ctypes.util.find_library = find_library


if os.environ.get("POPCORNBOX_LIBPATH"):
    _install_find_library()
