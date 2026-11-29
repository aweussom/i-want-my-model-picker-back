import contextlib
import gzip
import io
import os
import tempfile
import unittest

from _cli import LINES, run


class Stage06Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, text, gz=False):
        path = os.path.join(self.tmp.name, name)
        if gz:
            with gzip.open(path, "wt", encoding="utf-8") as f:
                f.write(text)
        else:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        return path

    def test_stdin_count_by_host(self):
        code, out, err = run(["count", "--by", "host"], LINES)
        self.assertEqual(code, 0)
        self.assertEqual(out, "3\thost01\n1\thost02\n1\thost03\n")
        self.assertEqual(err, "")

    def test_dash_is_stdin(self):
        code, out, _ = run(["count", "--by", "prog", "-"], LINES)
        self.assertEqual(code, 0)
        self.assertEqual(out, "3\tsshd\n1\tcron\n1\tkernel\n")

    def test_files_and_gzip(self):
        plain = self.write("a.log", LINES)
        packed = self.write("b.log.gz", LINES, gz=True)
        code, out, _ = run(["count", "--by", "host", plain, packed])
        self.assertEqual(code, 0)
        self.assertEqual(out, "6\thost01\n2\thost02\n2\thost03\n")

    def test_filters(self):
        code, out, _ = run(["count", "--by", "host", "--prog", "sshd", "--grep", "^Failed"], LINES)
        self.assertEqual((code, out), (0, "1\thost01\n1\thost02\n"))
        code, out, _ = run(["count", "--by", "prog", "--host", "host01"], LINES)
        self.assertEqual((code, out), (0, "2\tsshd\n1\tkernel\n"))

    def test_since_with_now(self):
        # now - 50m = 04:10:00 exactly, the timestamp of a record: inclusive edge.
        code, out, _ = run(["count", "--by", "hour", "--since", "50m", "--now", "2026-11-27T05:00:00"], LINES)
        self.assertEqual((code, out), (0, "1\t2026-11-27T04\n1\t2026-11-27T05\n"))

    def test_bad_duration(self):
        code, out, err = run(["count", "--by", "host", "--since", "5w"], LINES)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("logq: "), err)

    def test_skipped_report(self):
        code, out, err = run(["count", "--by", "host"], LINES + "junk\nmore junk\n")
        self.assertEqual(code, 0)
        self.assertEqual(out, "3\thost01\n1\thost02\n1\thost03\n")
        self.assertIn("logq: skipped 2 malformed lines", err)

    def test_strict_names_file_and_line(self):
        good = self.write("good.log", LINES)
        bad = self.write("bad.log", LINES.splitlines(True)[0] + "\n" + "junk\n")
        code, out, err = run(["count", "--by", "host", "--strict", good, bad])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn(f"logq: {bad}:3: malformed line", err)

    def test_strict_stdin_name(self):
        code, out, err = run(["count", "--by", "host", "--strict"], "junk\n")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("logq: -:1: malformed line", err)

    def test_usage_errors_exit_2(self):
        for argv in (["count"], ["count", "--by", "pid"], ["bogus"]):
            with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
                run(argv, LINES)
            self.assertEqual(ctx.exception.code, 2, argv)
