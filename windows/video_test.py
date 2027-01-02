# SPDX-License-Identifier: GPL-3.0-or-later
"""Does video work in a GTK window on Windows? A libadwaita window that plays a
video the way PopcornBox's window does (libmpv drawing into a GtkGLArea), and
tells what it found. See README.md.

    video_test [FILE OR ADDRESS] [--check REPORT.json]

--check plays for a while, looks at the picture that reached the window, writes
what it saw and ends: for a build machine, without anybody watching.
"""

import atexit
import ctypes
import faulthandler
import json
import locale
import os
import platform
import sys
import time
import traceback
from pathlib import Path

HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
LOG = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "PopcornBoxVideoTest" / "log.txt"
LOG.parent.mkdir(parents=True, exist_ok=True)
# A windowed program has no console: what goes wrong must be somewhere.
sys.stdout = sys.stderr = open(LOG, "w", encoding="utf-8", buffering=1)
faulthandler.enable(sys.stderr)
atexit.register(print, "ended the usual way")
print("started", sys.version)
os.environ["PATH"] = str(HERE) + os.pathsep + os.environ.get("PATH", "")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

import mpv  # noqa: E402

GL_FRAMEBUFFER_BINDING, GL_FRAMEBUFFER = 0x8CA6, 0x8D40
GL_RGBA, GL_UNSIGNED_BYTE = 0x1908, 0x1401
GL_RENDERER, GL_VERSION = 0x1F01, 0x1F02
CHECK_SECONDS = 8


class GL:
    """The graphics functions of whichever library GTK made its context with:
    Windows' own OpenGL (WGL), or EGL."""

    def __init__(self, context):
        self.kind = type(context).__name__
        if "EGL" in self.kind.upper():
            egl = ctypes.CDLL("libEGL.dll")
            self._find = egl.eglGetProcAddress
            self._library = None
        else:
            self._library = ctypes.WinDLL("opengl32")
            self._find = self._library.wglGetProcAddress
            kernel = ctypes.WinDLL("kernel32")
            self._export = kernel.GetProcAddress
            self._export.restype, self._export.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_char_p]
        self._find.restype, self._find.argtypes = ctypes.c_void_p, [ctypes.c_char_p]

    def address(self, name):
        found = self._find(name)
        # WGL knows only what came after OpenGL 1.1, and has five ways to say no.
        if self._library is not None and found in (None, 0, 1, 2, 3, 2 ** 64 - 1):
            found = self._export(self._library._handle, name)
        return found or 0

    def function(self, name, result, *arguments):
        found = self.address(name)
        if not found:
            raise RuntimeError(f"{name.decode()} is missing")
        return ctypes.CFUNCTYPE(result, *arguments)(found)


class Window(Adw.ApplicationWindow):
    def __init__(self, app, source, report):
        super().__init__(application=app, title="PopcornBox video test", default_width=960, default_height=640)
        self.source, self.report = source, report
        self.context = None
        self.frames = 0
        self.seen = []
        self.problem = ""
        self.gl = None
        # GTK took the system's number format; mpv does not start with a decimal comma.
        locale.setlocale(locale.LC_NUMERIC, "C")
        print("starting mpv", mpv.backend)
        self.player = mpv.MPV(vo="libmpv", hwdec=os.environ.get("VIDEO_TEST_HWDEC", "auto-safe"), keep_open="yes", loop_file="inf", osc=False, ytdl=False,
                              log_handler=lambda level, part, text: print(f"[mpv {part}] {level}: {text.strip()}"), loglevel="info")
        print("mpv runs")

        self.area = Gtk.GLArea(hexpand=True, vexpand=True, auto_render=False)
        self.area.connect("realize", self.on_realize)
        self.area.connect("render", self.on_render)
        self.area.connect("unrealize", self.on_unrealize)
        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("drop", lambda _t, file, _x, _y: self.play(file.get_path() or file.get_uri()) or True)
        self.area.add_controller(drop)

        open_button = Gtk.Button(label="Open a video…")
        open_button.connect("clicked", self.on_open)
        pause = Gtk.Button(icon_name="media-playback-pause-symbolic", tooltip_text="Pause or play")
        pause.connect("clicked", lambda _b: setattr(self.player, "pause", not self.player.pause))
        full = Gtk.Button(icon_name="view-fullscreen-symbolic", tooltip_text="Full screen")
        full.connect("clicked", lambda _b: self.unfullscreen() if self.is_fullscreen() else self.fullscreen())
        copy = Gtk.Button(label="Copy the report")
        copy.connect("clicked", lambda _b: self.get_clipboard().set(self.text()))
        header = Adw.HeaderBar()
        for button in (open_button, pause):
            header.pack_start(button)
        for button in (copy, full):
            header.pack_end(button)
        self.status = Gtk.Label(xalign=0, wrap=True, selectable=True, margin_top=10, margin_bottom=10, margin_start=14, margin_end=14)
        view = Adw.ToolbarView(content=self.area)
        view.add_top_bar(header)
        view.add_bottom_bar(self.status)
        self.set_content(view)
        self.connect("close-request", self.on_close)
        GLib.timeout_add(500, self.tick)
        self.started = time.monotonic()

    # --- the picture ---------------------------------------------------------

    def on_realize(self, area):
        try:
            if error := area.get_error():
                raise RuntimeError(error.message)
            area.make_current()
            print("context", area.get_context())
            self.gl = GL(area.get_context())
            self.get_integer = self.gl.function(b"glGetIntegerv", None, ctypes.c_uint, ctypes.POINTER(ctypes.c_int))
            self.read_pixels = self.gl.function(b"glReadPixels", None, *[ctypes.c_int] * 4, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p)
            self.bind = self.gl.function(b"glBindFramebuffer", None, ctypes.c_uint, ctypes.c_uint)
            text = self.gl.function(b"glGetString", ctypes.c_char_p, ctypes.c_uint)
            self.graphics = f"{self.gl.kind}, {(text(GL_RENDERER) or b'?').decode()}, {(text(GL_VERSION) or b'?').decode()}"
            self.find = mpv.MpvGlGetProcAddressFn(lambda _context, name: self.gl.address(name))
            self.context = mpv.MpvRenderContext(self.player, "opengl", opengl_init_params={"get_proc_address": self.find})
            print("drawing with", self.graphics)
            self.context.update_cb = lambda: GLib.idle_add(self.area.queue_render)
            self.play(self.source)
        except Exception as e:
            self.problem = f"{type(e).__name__}: {e}"
            traceback.print_exc()
            area.set_error(None)

    def on_render(self, area, _context):
        if self.context is None:
            return True
        scale = area.get_scale_factor()
        width, height = area.get_width() * scale, area.get_height() * scale
        target = ctypes.c_int()
        self.get_integer(GL_FRAMEBUFFER_BINDING, ctypes.byref(target))
        if self.context.update():
            self.frames += 1
            if self.frames < 4:
                print("drawing picture", self.frames, width, height, target.value)
        self.context.render(flip_y=True, opengl_fbo={"w": width, "h": height, "fbo": target.value})
        if self.frames < 4:
            print("drawn")
        if self.report and self.frames % 15 == 1:
            self.bind(GL_FRAMEBUFFER, target.value)  # mpv leaves another one bound
            self.look(width, height)
        return True

    def look(self, width, height):
        """A coarse copy of what is now in the window."""
        pixel = (ctypes.c_ubyte * 4)()
        points = []
        for y in range(1, 8):
            for x in range(1, 8):
                self.read_pixels(width * x // 8, height * y // 8, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, pixel)
                points.append(tuple(pixel[:3]))
        self.seen.append(points)

    def on_unrealize(self, area):
        if self.context is not None:
            area.make_current()
            self.context.free()
            self.context = None

    # --- the rest ------------------------------------------------------------

    def play(self, source):
        if source:
            print("playing", source)
            self.player.play(str(source))

    def on_open(self, _button):
        def opened(dialog, result):
            try:
                self.play(dialog.open_finish(result).get_path())
            except GLib.Error:
                pass  # closed without choosing
        Gtk.FileDialog().open(self, None, opened)

    def get(self, name):
        try:
            return getattr(self.player, name.replace("-", "_"))
        except Exception:
            return None

    def facts(self):
        params = self.get("video-out-params") or {}
        return {
            "Windows": platform.platform(),
            "GTK": f"{Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}, drawn by {type(self.get_renderer()).__name__}",
            "Graphics": getattr(self, "graphics", "none"),
            "mpv": self.get("mpv-version"),
            "Video": f"{self.get('video-codec')}, {params.get('w')}x{params.get('h')}, decoded by {self.get('hwdec-current') or 'the processor'}",
            "Sound": f"{self.get('audio-codec-name')} through {self.get('current-ao')}",
            "Played": f"{self.get('time-pos') or 0:.1f} s, {self.frames} pictures drawn, {self.get('frame-drop-count')} left out",
            "Problem": self.problem or "none",
        }

    def text(self):
        return "\n".join(f"{name}: {value}" for name, value in self.facts().items())

    def tick(self):
        self.status.set_text(self.text())
        if self.report and time.monotonic() - self.started > CHECK_SECONDS:
            colors = {point for points in self.seen for point in points}
            changed = len({tuple(points) for points in self.seen})
            good = not self.problem and self.frames > 20 and len(colors) > 10 and changed > 2
            Path(self.report).write_text(json.dumps({"good": good, "colors": len(colors), "different pictures": changed, **self.facts()}, indent=2), encoding="utf-8")
            self.report = None
            # Time for a picture of the whole screen.
            GLib.timeout_add_seconds(6, self.close)
        return True

    def on_close(self, _window):
        print(self.text())
        self.player.pause = True
        return False


def main():
    arguments = sys.argv[1:]
    report = None
    if "--check" in arguments:
        at = arguments.index("--check")
        report = arguments[at + 1]
        del arguments[at:at + 2]
    source = arguments[0] if arguments else HERE / "sample.mp4"
    app = Adw.Application(application_id="io.github.fastrizwaan.PopcornBox.VideoTest", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", lambda a: Window(a, source, report).present())
    return app.run([])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        raise
