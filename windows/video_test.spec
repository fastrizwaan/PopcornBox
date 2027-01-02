# PyInstaller: a folder with the test and everything it needs. Run in MSYS2's UCRT64 shell.
import os

libraries = os.path.join(os.environ["MINGW_PREFIX"], "bin")
a = Analysis(
    ["video_test.py"],
    binaries=[(os.path.join(libraries, "libmpv-2.dll"), ".")],
    datas=[("sample.mp4", ".")],
    hooksconfig={"gi": {"module-versions": {"Gtk": "4.0"}, "icons": ["Adwaita"], "themes": [], "languages": []}},
)
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="PopcornBox video test", console=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="PopcornBox-video-test", upx=False)
