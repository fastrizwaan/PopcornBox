# utils.py
#
# Copyright 2026 Diego Povliuk
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

import gi
import os
import sys
import subprocess
import webbrowser
import ctypes
import logging
from urllib.parse import urlparse

gi.require_version("Gdk", "4.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("GdkX11", "4.0")
gi.require_version("GdkWayland", "4.0")
from gi.repository import Gdk, Gio, GLib
from gi.repository import (
    GdkX11,
    GdkWayland,  # pyright: ignore[reportAttributeAccessIssue]
)

logger = logging.getLogger("popcornbox")
logging.basicConfig(format="%(levelname)s: [%(filename)s:%(lineno)d] %(message)s")

import time
import threading

_APP_START_TIME = time.perf_counter()

def debug_log(step_name, detail=""):
    elapsed = time.perf_counter() - _APP_START_TIME
    thread_name = threading.current_thread().name
    msg = f"[DEBUG-STARTUP +{elapsed:6.3f}s | {thread_name}] {step_name}"
    if detail:
        msg += f" -> {detail}"
    print(msg, flush=True)

# --- Playback startup timing (diagnostic) ------------------------------------
# Records wall-clock steps from the user's click to the first decoded frame in
# CONFIG_DIR/playback-timing.log so a slow start can be attributed to database
# writes, provider/network latency, or mpv buffering.
_playback_trace_lock = threading.Lock()
_playback_trace_start = 0.0
_playback_trace_last = 0.0
_playback_trace_active = False

def playback_trace_active():
    return _playback_trace_active

def _playback_trace_disabled():
    return "unittest" in sys.modules or "pytest" in sys.modules

_main_loop_watch_last = 0.0
_main_loop_watch_armed = False

# While playback is traced, a main loop stuck this long has every thread's
# stack written to CONFIG_DIR/stall-stacks.log. faulthandler's watchdog is a
# C thread that needs neither the main loop nor the GIL, so the stacks show
# where the freeze is while it lasts (the trace above only sees it end).
STALL_STACKS_AFTER_SECONDS = 5
_STALL_STACKS_MAX_BYTES = 1024 * 1024
_stall_stacks_file = None

def _stall_stacks_log():
    global _stall_stacks_file
    if _stall_stacks_file is not None:
        return _stall_stacks_file
    conf = globals().get("CONFIG_DIR")
    if not conf:
        return None
    path = os.path.join(conf, "stall-stacks.log")
    try:
        if os.path.getsize(path) > _STALL_STACKS_MAX_BYTES:
            os.truncate(path, 0)
    except OSError:
        pass
    try:
        _stall_stacks_file = open(path, "a", buffering=1)
    except OSError:
        return None
    return _stall_stacks_file

def _arm_stall_stacks():
    import faulthandler
    f = _stall_stacks_log()
    if f is None:
        return
    try:
        faulthandler.cancel_dump_traceback_later()
        faulthandler.dump_traceback_later(STALL_STACKS_AFTER_SECONDS, repeat=False, file=f)
    except Exception:
        pass

def _disarm_stall_stacks():
    import faulthandler
    try:
        faulthandler.cancel_dump_traceback_later()
    except Exception:
        pass

def _main_loop_stall_watch():
    global _main_loop_watch_last, _main_loop_watch_armed
    now = time.perf_counter()
    lag = now - _main_loop_watch_last
    _main_loop_watch_last = now
    if lag >= 0.25:
        playback_trace("main loop stalled", f"{lag:.2f}s without processing events")
        if lag >= STALL_STACKS_AFTER_SECONDS and _stall_stacks_file is not None:
            try:
                _stall_stacks_file.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} main loop was stalled "
                                         f"{lag:.2f}s (stacks above were taken during it)\n\n")
            except Exception:
                pass
    if not playback_trace_active():
        _main_loop_watch_armed = False
        _disarm_stall_stacks()
        return False
    _arm_stall_stacks()
    return True

def _start_main_loop_watch():
    global _main_loop_watch_last, _main_loop_watch_armed
    if _main_loop_watch_armed or _playback_trace_disabled():
        return
    _main_loop_watch_last = time.perf_counter()
    _main_loop_watch_armed = True
    try:
        _arm_stall_stacks()
        GLib.timeout_add(100, _main_loop_stall_watch)
    except Exception:
        _main_loop_watch_armed = False

def _playback_trace_write(line):
    if _playback_trace_disabled():
        return
    try:
        conf = globals().get("CONFIG_DIR")
        if conf:
            log_path = os.path.join(conf, "playback-timing.log")
            try:
                if os.path.getsize(log_path) > 512 * 1024:
                    os.truncate(log_path, 0)
            except OSError:
                pass
            with open(log_path, "a") as f:
                f.write(line + "\n")
    except Exception:
        pass
    print(f"[PLAYBACK-TIMING] {line}", flush=True)

def stream_search_log(line):
    """Append a line to stream-search.log (beside playback-timing.log): when a
    details page searched, each provider tier's start, every provider's answer
    and the search's end, to see where a slow search spent its time."""
    if _playback_trace_disabled():
        return
    try:
        conf = globals().get("CONFIG_DIR")
        if not conf:
            return
        log_path = os.path.join(conf, "stream-search.log")
        try:
            if os.path.getsize(log_path) > 512 * 1024:
                os.truncate(log_path, 0)
        except OSError:
            pass
        with _playback_trace_lock:
            with open(log_path, "a") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {line}\n")
    except Exception:
        pass


def playback_trace_begin(source=""):
    global _playback_trace_start, _playback_trace_last, _playback_trace_active
    if _playback_trace_disabled():
        return
    with _playback_trace_lock:
        _playback_trace_start = _playback_trace_last = time.perf_counter()
        _playback_trace_active = True
    _playback_trace_write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} playback start: {source} ===")
    _start_main_loop_watch()

def playback_trace(event, detail=""):
    global _playback_trace_last
    with _playback_trace_lock:
        if not _playback_trace_active:
            return
        now = time.perf_counter()
        total = now - _playback_trace_start
        step = now - _playback_trace_last
        _playback_trace_last = now
    line = f"+{total:7.3f}s (step {step:6.3f}s) {event}"
    if detail:
        line += f" :: {detail}"
    _playback_trace_write(line)

def playback_trace_end(event, detail=""):
    global _playback_trace_active
    playback_trace(event, detail)
    with _playback_trace_lock:
        _playback_trace_active = False

def playback_trace_step(event, detail="", begin_source=None):
    """Log a playback step, starting a trace when no click-driven trace is running."""
    if begin_source and not playback_trace_active():
        playback_trace_begin(begin_source)
    playback_trace(event, detail)

gtk = ctypes.CDLL("libgtk-4.so.1")
display = Gdk.Display.get_default()

try:
    join = os.path.join

    XDG_PICTURES = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
    SCREENSHOT_DIR = join(XDG_PICTURES, "PopcornBox Screenshots") if XDG_PICTURES else ""

    BASE_CONFIG = GLib.get_user_config_dir()

    CONFIG_DIR = join(BASE_CONFIG, "popcorn-box")
    INPUT_CONF = join(CONFIG_DIR, "input.conf")
    MPV_CONF = join(CONFIG_DIR, "mpv.conf")
    WATCH_HISTORY_JSONL = join(CONFIG_DIR, "watch_history.jsonl")

    os.makedirs(CONFIG_DIR, exist_ok=True)

    for file in [
        INPUT_CONF,
        MPV_CONF,
        WATCH_HISTORY_JSONL,
    ]:
        if not os.path.exists(file):
            with open(file, "w"):
                pass
except Exception as e:
    logger.error(f"Error creating files/folders: {e}", exc_info=True)


is_flatpak = os.environ.get("container") == "flatpak"


def get_has_host_permission():
    if not is_flatpak:
        return True

    try:
        with open("/.flatpak-info", "r") as f:
            for line in f:
                if line.startswith("filesystems="):
                    perms = line.split("=")[-1].strip().split(";")
                    return "host" in perms
    except Exception as e:
        logger.debug(f"Could not read /.flatpak-info: {e}")

    return False


has_host_permission = get_has_host_permission()


def get_mouse_bindings(bindings):
    active_mouse_bindings = {}
    try:
        for b in bindings:
            if "MBTN" in b["key"]:
                active_mouse_bindings[b["key"]] = b["cmd"]
    except Exception as e:
        logger.error(f"get_mouse_bindings error: {e}", exc_info=True)

    return active_mouse_bindings


def parse_nonrepeat_bindings(bindings):
    non_repeatable = set()
    try:
        for b in bindings:
            key = b.get("key")
            cmd = b.get("cmd", "")

            if key and "nonrepeatable" in cmd:
                if len(key) == 1 and key.isupper() and key.isalpha():
                    key = f"Shift+{key}"

                non_repeatable.add(key)
    except Exception as e:
        logger.error(f"parse_nonrepeat_bindings error: {e}", exc_info=True)

    return non_repeatable


def is_local_path(path):
    parsed = urlparse(str(path))
    if not parsed.scheme or parsed.scheme == "file" or len(parsed.scheme) == 1:
        return True
    return False


def open_uri(uri, parent=None):
    try:
        uri_str = str(uri)
        parsed = urlparse(uri_str)
        scheme = parsed.scheme.lower() if parsed.scheme else ""

        if scheme in ("http", "https"):
            try:
                app_info = Gio.AppInfo.get_default_for_uri_scheme(scheme)
                if app_info:
                    app_id = (app_info.get_id() or "").lower()
                    app_name = (app_info.get_name() or "").lower()
                    if (
                        "popcorn" not in app_id
                        and "popcorn" not in app_name
                        and "cine" not in app_id
                        and "cine" not in app_name
                    ):
                        app_info.launch_uris([uri_str], None)
                        return True
            except Exception as e:
                logger.warning(f"Failed to launch scheme handler for {scheme}: {e}")

            try:
                if webbrowser.open(uri_str):
                    return True
            except Exception as e:
                logger.warning(f"webbrowser.open failed for {uri_str}: {e}")

        elif scheme == "magnet":
            try:
                # xdg-open handles shell escaping and DE-specific quirks better than Gio for magnet links
                subprocess.Popen(["xdg-open", uri_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except Exception as e:
                logger.warning(f"xdg-open failed for magnet link, falling back to Gio: {e}")

        Gio.AppInfo.launch_default_for_uri(uri_str, None)
        return True
    except Exception as e:
        logger.error(f"Failed to open URI {uri}: {e}", exc_info=True)
        return False


def audio_outputs_without_pipewire() -> str:
    """mpv's "ao" where PipeWire cannot be reached (the Flatpak has only the
    PulseAudio socket), else "" for mpv's own order.

    mpv tries PipeWire first for every file. Without its socket that fails,
    and stopping PipeWire's thread right after starting it can wait forever:
    mpv, and with it the window, froze about once in 20 to 60 files."""
    remote = os.environ.get("PIPEWIRE_REMOTE") or "pipewire-0"
    folders = [os.environ.get(name) for name in ("PIPEWIRE_RUNTIME_DIR", "XDG_RUNTIME_DIR")]
    sockets = [remote] if remote.startswith("/") else [os.path.join(f, remote) for f in folders if f]
    return "" if any(os.path.exists(path) for path in sockets) else "pulse,alsa"


def idle_add_once(function, *args, **kwargs) -> int:
    def wrapper():
        try:
            function(*args, **kwargs)
        except Exception as e:
            if "ShutdownError" in type(e).__name__ or "libmpv core has been shutdown" in str(e):
                return GLib.SOURCE_REMOVE
            logger.error(f"Error in idle_add_once callback: {e}", exc_info=True)
        return GLib.SOURCE_REMOVE

    return GLib.idle_add(wrapper)


def timeout_add_once(interval: int, function, *args, **kwargs) -> int:
    def wrapper():
        try:
            function(*args, **kwargs)
        except Exception as e:
            if "ShutdownError" in type(e).__name__ or "libmpv core has been shutdown" in str(e):
                return GLib.SOURCE_REMOVE
            logger.error(f"Error in timeout_add_once callback: {e}", exc_info=True)
        return GLib.SOURCE_REMOVE

    return GLib.timeout_add(interval, wrapper)


def timeout_add_seconds_once(interval: int, function, *args, **kwargs) -> int:
    def wrapper():
        try:
            function(*args, **kwargs)
        except Exception as e:
            if "ShutdownError" in type(e).__name__ or "libmpv core has been shutdown" in str(e):
                return GLib.SOURCE_REMOVE
            logger.error(f"Error in timeout_add_seconds_once callback: {e}", exc_info=True)
        return GLib.SOURCE_REMOVE

    return GLib.timeout_add_seconds(interval, wrapper)


NVIDIA_PCI_VENDOR = "0x10de"


def pci_display_vendors(root="/sys/bus/pci/devices"):
    """PCI vendor ids ("0x10de") of the display controllers, read from sysfs
    (which the Flatpak sandbox can read); None when none could be read."""
    vendors = set()
    try:
        entries = os.listdir(root)
    except OSError:
        return None
    for entry in entries:
        try:
            with open(os.path.join(root, entry, "class"), encoding="ascii") as f:
                if not f.read().strip().startswith("0x03"):
                    continue
            with open(os.path.join(root, entry, "vendor"), encoding="ascii") as f:
                vendors.add(f.read().strip().lower())
        except OSError:
            continue
    return vendors or None


def gpu_is_nvidia(libgl):
    """Whether the GPU drawing the window is NVIDIA's. Without an NVIDIA
    display controller in sysfs that is a plain no, without the GL probe,
    which takes the UI thread for up to 1.5 s (it makes a GL context)."""
    vendors = pci_display_vendors()
    if vendors is not None and NVIDIA_PCI_VENDOR not in vendors:
        debug_log("GPU vendor probe skipped", ", ".join(sorted(vendors)))
        return False
    debug_log("GPU vendor probe START")
    vendor = get_gpu_vendor(libgl)
    debug_log("GPU vendor probe DONE", vendor or "unavailable")
    return bool(vendor and "nvidia" in vendor)


def get_gpu_vendor(libgl):
    dsp = display or Gdk.Display.get_default()
    if not dsp:
        return None
    try:
        if seat := dsp.get_default_seat():
            context = seat.get_display().create_gl_context()
            context.realize()
            context.make_current()
            try:
                glGetString = libgl.glGetString
                glGetString.restype = ctypes.c_char_p
                glGetString.argtypes = [ctypes.c_uint]

                # GL_VENDOR is 0x1F00
                vendor = glGetString(0x1F00)
                return vendor.decode("utf-8").lower() if vendor else None
            finally:
                try:
                    Gdk.GLContext.clear_current()
                except Exception:
                    pass
    except Exception as e:
        logger.warning(f"Could not detect the GPU vendor: {e}")
        return None


def get_display_param():
    param = {}
    dsp = display or Gdk.Display.get_default()
    if not dsp:
        return param

    # see https://gist.github.com/omnp/6ac3385e2b3f6cab987d84e6477e636a

    def get_pointer(d):
        ctypes.pythonapi.PyCapsule_GetPointer.restype = ctypes.c_void_p
        ctypes.pythonapi.PyCapsule_GetPointer.argtypes = (
            ctypes.py_object,
            ctypes.c_char_p,
        )
        return ctypes.pythonapi.PyCapsule_GetPointer(d.__gpointer__, None)

    try:
        if isinstance(dsp, GdkWayland.WaylandDisplay):
            gtk.gdk_wayland_display_get_wl_display.restype = ctypes.c_void_p
            gtk.gdk_wayland_display_get_wl_display.argtypes = [ctypes.c_void_p]
            ptr = gtk.gdk_wayland_display_get_wl_display(get_pointer(dsp))
            if ptr:
                param["wl_display"] = ptr
        elif isinstance(dsp, GdkX11.X11Display):
            gtk.gdk_x11_display_get_xdisplay.restype = ctypes.c_void_p
            gtk.gdk_x11_display_get_xdisplay.argtypes = [ctypes.c_void_p]
            ptr = gtk.gdk_x11_display_get_xdisplay(get_pointer(dsp))
            if ptr:
                param["x11_display"] = ptr
    except Exception as e:
        logger.error(f"Error getting display param: {e}", exc_info=True)

    return param


def format_time(seconds):
    if seconds is None or seconds <= 0:
        return "0:00"

    seconds = int(seconds)
    d = seconds // 86400
    h = (seconds % 86400) // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60

    if d > 0:
        return f"{d}:{h:02d}:{m:02d}:{s:02d}"
    elif h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    else:
        return f"{m}:{s:02d}"


class PrimaryClick:
    PLAY_PAUSE = 0
    FOCUS_PLAY_PAUSE = 1
    BYPASS = 2


class SecondaryClick:
    PLAY_PAUSE = 0
    CONTEXT_MENU = 1
    BYPASS = 2


MBTN_MAP: dict = {
    1: "MBTN_LEFT",
    2: "MBTN_MID",
    3: "MBTN_RIGHT",
    8: "MBTN_BACK",
    9: "MBTN_FORWARD",
}


KEY_REMAP: dict = {
    "F1": "F1",
    "F2": "F2",
    "F3": "F3",
    "F4": "F4",
    "F5": "F5",
    "F6": "F6",
    "F7": "F7",
    "F8": "F8",
    "F9": "F9",
    "F10": "F10",
    "F11": "F11",
    "F12": "F12",
    "F13": "F13",
    "F14": "F14",
    "F15": "F15",
    "F16": "F16",
    "F17": "F17",
    "F18": "F18",
    "F19": "F19",
    "F20": "F20",
    "Escape": "ESC",
    "BackSpace": "BS",
    "Page_Up": "PGUP",
    "Page_Down": "PGDWN",
    "Left": "LEFT",
    "Right": "RIGHT",
    "Up": "UP",
    "Down": "DOWN",
    "Home": "HOME",
    "End": "END",
    "Insert": "INS",
    "Delete": "DEL",
    "Pause": "PAUSE",
    "space": "SPACE",
    "KP_Add": "KP_ADD",
    "KP_Subtract": "KP_SUBTRACT",
    "KP_Divide": "KP_DIVIDE",
    "KP_Multiply": "KP_MULTIPLY",
    "KP_1": "KP1",
    "KP_2": "KP2",
    "KP_3": "KP3",
    "KP_4": "KP4",
    "KP_5": "KP5",
    "KP_6": "KP6",
    "KP_7": "KP7",
    "KP_8": "KP8",
    "KP_9": "KP9",
    "KP_End": "KP_END",
    "KP_Down": "KP_DOWN",
    "KP_Page_Down": "KP_PGDWN",
    "KP_Left": "KP_LEFT",
    "KP_Begin": "KP_BEGIN",
    "KP_Right": "KP_RIGHT",
    "KP_Home": "KP_HOME",
    "KP_Up": "KP_UP",
    "KP_Page_Up": "KP_PGUP",
    "XF86AudioRaiseVolume": "VOLUME_UP",
    "XF86AudioLowerVolume": "VOLUME_DOWN",
    "XF86AudioMute": "MUTE",
    "XF86PowerOff": "POWER",
    "XF86AudioPlay": "PLAY",
    "XF86AudioPause": "PAUSE",
    "XF86AudioStop": "STOP",
    "XF86AudioNext": "NEXT",
    "XF86AudioPrev": "PREV",
    "ZoomIn": "ZOOMIN",
    "ZoomOut": "ZOOMOUT",
}

SUB_EXTS: tuple = (
    ".aqt",
    ".ass",
    ".dfxp",
    ".idx",
    ".jss",
    ".lrc",
    ".mks",
    ".mpl",
    ".pgs",
    ".rt",
    ".sbv",
    ".scc",
    ".smi",
    ".srt",
    ".ssa",
    ".sub",
    ".sup",
    ".ttml",
    ".txt",
    ".vtt",
)


def playing_duration(win):
    """Length of what the player window plays, in seconds: the whole film's
    for a download still being written, whose file is shorter than that."""
    duration = float(getattr(win.mpv, "duration", 0) or 0)
    full = getattr(win, "_unfinished_length", 0)
    return max(duration, float(full)) if isinstance(full, (int, float)) else duration
