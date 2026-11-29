import unittest
from datetime import timedelta

import logq


class Stage03ParseDuration(unittest.TestCase):
    def test_valid(self):
        cases = {
            "90s": timedelta(seconds=90),
            "5m": timedelta(minutes=5),
            "1h30m": timedelta(hours=1, minutes=30),
            "2d": timedelta(days=2),
            "1d2h3m4s": timedelta(days=1, hours=2, minutes=3, seconds=4),
            "0s": timedelta(0),
            "1d4s": timedelta(days=1, seconds=4),
        }
        for text, expected in cases.items():
            self.assertEqual(logq.parse_duration(text), expected, text)

    def test_invalid(self):
        for bad in ["", "5w", "30m1h", "1h1h", "15", "h", "1h 30m", " 5m", "-5m", "1.5h", "+5m", "5M"]:
            with self.assertRaises(ValueError, msg=repr(bad)):
                logq.parse_duration(bad)
