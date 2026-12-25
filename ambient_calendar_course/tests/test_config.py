import os
import unittest
from unittest.mock import patch

from ambient_calendar.config import Config


class AudioDeviceConfigTests(unittest.TestCase):
    def load_device(self, value):
        environment = {} if value is None else {"AUDIO_DEVICE": value}
        with patch.dict(os.environ, environment, clear=True), patch("dotenv.load_dotenv"):
            return Config.from_env().audio["device"]

    def test_empty_device_uses_default(self):
        for value in (None, "", "  "):
            with self.subTest(value=value):
                self.assertIsNone(self.load_device(value))

    def test_zero_selects_first_device(self):
        device = self.load_device("0")
        self.assertIs(type(device), int)
        self.assertEqual(device, 0)

    def test_device_name_is_preserved(self):
        self.assertEqual(self.load_device("reSpeaker XVF3800"), "reSpeaker XVF3800")


if __name__ == "__main__":
    unittest.main()
