import json
import unittest

from _cli import LINES, run


class Stage07FormatTop(unittest.TestCase):
    def test_json(self):
        code, out, _ = run(["count", "--by", "host", "--format", "json"], LINES)
        self.assertEqual(code, 0)
        self.assertEqual(out.count("\n"), 1)
        self.assertEqual(json.loads(out), [
            {"key": "host01", "count": 3}, {"key": "host02", "count": 1}, {"key": "host03", "count": 1}])

    def test_json_empty(self):
        code, out, _ = run(["count", "--by", "host", "--format", "json", "--prog", "nope"], LINES)
        self.assertEqual((code, out.strip()), (0, "[]"))

    def test_top_text(self):
        code, out, _ = run(["count", "--by", "host", "--top", "2"], LINES)
        self.assertEqual((code, out), (0, "3\thost01\n1\thost02\n"))

    def test_top_json(self):
        code, out, _ = run(["count", "--by", "prog", "--top", "1", "--format", "json"], LINES)
        self.assertEqual(json.loads(out), [{"key": "sshd", "count": 3}])

    def test_text_still_default(self):
        code, out, _ = run(["count", "--by", "host", "--format", "text"], LINES)
        self.assertEqual(out, "3\thost01\n1\thost02\n1\thost03\n")
