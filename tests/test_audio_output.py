import os
import tempfile
import unittest
from unittest.mock import patch

from src.utils import audio_outputs_without_pipewire


class TestAudioOutput(unittest.TestCase):
    def test_pipewire_is_tried_only_where_its_socket_is(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": folder}):
                for name in ("PIPEWIRE_REMOTE", "PIPEWIRE_RUNTIME_DIR"):
                    os.environ.pop(name, None)
                self.assertEqual(audio_outputs_without_pipewire(), "pulse,alsa")
                open(os.path.join(folder, "pipewire-0"), "w").close()
                self.assertEqual(audio_outputs_without_pipewire(), "")
                os.environ["PIPEWIRE_REMOTE"] = "other"
                self.assertEqual(audio_outputs_without_pipewire(), "pulse,alsa")
                os.environ["PIPEWIRE_REMOTE"] = os.path.join(folder, "pipewire-0")
                self.assertEqual(audio_outputs_without_pipewire(), "")


if __name__ == "__main__":
    unittest.main()
