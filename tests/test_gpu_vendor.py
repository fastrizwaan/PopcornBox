import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import utils


class TestGpuVendor(unittest.TestCase):
    def _sysfs(self, devices):
        root = tempfile.mkdtemp(prefix="popcornbox-pci-")
        for name, (cls, vendor) in devices.items():
            os.makedirs(os.path.join(root, name))
            with open(os.path.join(root, name, "class"), "w") as f:
                f.write(cls + "\n")
            with open(os.path.join(root, name, "vendor"), "w") as f:
                f.write(vendor + "\n")
        return root

    def test_display_vendors_from_sysfs(self):
        root = self._sysfs({"0000:00:02.0": ("0x030000", "0x8086"),
                            "0000:01:00.0": ("0x030200", "0x10DE"),
                            "0000:00:1f.3": ("0x040300", "0x8086")})
        self.assertEqual(utils.pci_display_vendors(root), {"0x8086", "0x10de"})
        self.assertIsNone(utils.pci_display_vendors(os.path.join(root, "missing")))

    def test_gl_probe_only_with_an_nvidia_card(self):
        with patch.object(utils, "pci_display_vendors", return_value={"0x8086"}), \
                patch.object(utils, "get_gpu_vendor") as probe:
            self.assertFalse(utils.gpu_is_nvidia(None))
        probe.assert_not_called()
        with patch.object(utils, "pci_display_vendors", return_value={"0x8086", "0x10de"}), \
                patch.object(utils, "get_gpu_vendor", return_value="nvidia corporation") as probe:
            self.assertTrue(utils.gpu_is_nvidia(None))
        probe.assert_called_once()
        # sysfs unreadable: the GL probe decides.
        with patch.object(utils, "pci_display_vendors", return_value=None), \
                patch.object(utils, "get_gpu_vendor", return_value="intel") as probe:
            self.assertFalse(utils.gpu_is_nvidia(None))
        probe.assert_called_once()


if __name__ == "__main__":
    unittest.main()
