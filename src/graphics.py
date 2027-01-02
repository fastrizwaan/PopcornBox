# graphics.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The OpenGL functions behind a Gtk.GLArea, for mpv's render context: from EGL
on Linux, and on Windows from whichever of WGL and EGL GTK made its context with."""

import ctypes
import sys

GL_FRAMEBUFFER_BINDING = 0x8CA6

_WGL_REFUSALS = (None, 0, 1, 2, 3, 2 ** 64 - 1)


def _finder(function):
    function.restype, function.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
    return function


def _windows_finder(context):
    if "EGL" in type(context).__name__.upper():
        return _finder(ctypes.CDLL("libEGL.dll").eglGetProcAddress)
    opengl = ctypes.WinDLL("opengl32")
    extension = _finder(opengl.wglGetProcAddress)
    exported = ctypes.WinDLL("kernel32").GetProcAddress
    exported.restype, exported.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_char_p]

    def find(name):
        # WGL knows only what came after OpenGL 1.1, and has several ways to say no.
        found = extension(name)
        return exported(opengl._handle, name) if found in _WGL_REFUSALS else found

    return find


if sys.platform == "win32":
    def proc_address_finder(context):
        """name (bytes) -> address, for the current GL context of a Gtk.GLArea."""
        return _windows_finder(context)
else:
    _egl_find = _finder(ctypes.CDLL("libEGL.so.1").eglGetProcAddress)
    _libgl = ctypes.CDLL("libGL.so.1")

    def proc_address_finder(_context):
        """name (bytes) -> address, for the current GL context of a Gtk.GLArea."""
        return _egl_find


def integer_getter(find):
    """glGetIntegerv(name, pointer) of the context find belongs to."""
    if sys.platform != "win32":
        function = _libgl.glGetIntegerv
        function.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)]
        return function
    return ctypes.CFUNCTYPE(None, ctypes.c_uint, ctypes.POINTER(ctypes.c_int))(find(b"glGetIntegerv"))


def string_getter(find):
    """glGetString(name) of the context find belongs to."""
    function = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_uint)(find(b"glGetString")) if sys.platform == "win32" else _libgl.glGetString
    if sys.platform != "win32":
        function.restype, function.argtypes = ctypes.c_char_p, [ctypes.c_uint]
    return function
