"""Every module in src/ must be installed (src/meson.build).

A module missing from the list works in tests and from the source tree but
fails in the installed Flatpak with "cannot import name ... from
'popcornbox'" (this happened with hero_details.py).
"""
import re
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


class TestMesonSources(unittest.TestCase):
    def test_every_python_module_is_installed(self):
        listed = set(re.findall(r"'([^']+\.py)'", (SRC / "meson.build").read_text()))
        modules = {p.name for p in SRC.glob("*.py")}
        self.assertEqual(sorted(modules - listed), [], "add these to src/meson.build")


if __name__ == "__main__":
    unittest.main()
