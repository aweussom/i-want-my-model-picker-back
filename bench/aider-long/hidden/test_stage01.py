import unittest
from datetime import datetime

import logq


class Stage01ParseLine(unittest.TestCase):
    def test_with_pid(self):
        r = logq.parse_line("2026-11-27T03:14:15 host01 sshd[1234]: Accepted publickey for root\n")
        self.assertEqual(r.ts, datetime(2026, 11, 27, 3, 14, 15))
        self.assertEqual((r.host, r.prog, r.pid, r.msg), ("host01", "sshd", 1234, "Accepted publickey for root"))

    def test_without_pid(self):
        r = logq.parse_line("2026-11-27T03:14:16 host02 kernel: Out of memory: Killed process 99")
        self.assertIsNone(r.pid)
        self.assertEqual(r.prog, "kernel")
        self.assertEqual(r.msg, "Out of memory: Killed process 99")

    def test_crlf_and_brackets_in_msg(self):
        r = logq.parse_line("2026-01-02T00:00:00 h cron[7]: run [job] a:b\r\n")
        self.assertEqual(r.msg, "run [job] a:b")
        self.assertEqual(r.pid, 7)

    def test_empty_msg(self):
        r = logq.parse_line("2026-01-02T00:00:00 h cron: ")
        self.assertEqual(r.msg, "")

    def test_malformed_raises_with_line(self):
        for bad in ["garbage", "2026-11-27 03:14:15 h p: x", "2026-11-27T03:14:15 h p x",
                    "2026-13-45T03:14:15 h p: x", "2026-11-27T03:14:15 h p[abc]: x"]:
            with self.assertRaises(ValueError) as ctx:
                logq.parse_line(bad)
            self.assertIn(bad, str(ctx.exception))

    def test_record_is_dataclass(self):
        import dataclasses
        self.assertTrue(dataclasses.is_dataclass(logq.Record))
        names = [f.name for f in dataclasses.fields(logq.Record)]
        self.assertEqual(names, ["ts", "host", "prog", "pid", "msg"])
