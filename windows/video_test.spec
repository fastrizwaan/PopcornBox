# PyInstaller: a folder with the test and everything it needs. Run in MSYS2's UCRT64 shell.
import os

libraries = os.path.join(os.environ["MINGW_PREFIX"], "bin")
a = Analysis(
    ["video_test.py"],
    binaries=[(os.path.join(libraries, "libmpv-2.dll"), ".")],
    datas=[("sample.mp4", ".")],
    hooksconfig={"gi": {"module-versions": {"Gtk": "4.0"}, "icons": ["Adwaita"], "themes": [], "languages": []}},
)
# The computer's own graphics driver must be used, never MSYS2's software one.
SOFTWARE_GL = ("opengl32.dll", "libgallium", "dxil.dll", "vulkan_")
a.binaries = [b for b in a.binaries if not os.path.basename(b[0]).lower().startswith(SOFTWARE_GL)]
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="PopcornBox video test", console=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="PopcornBox-video-test", upx=False)
