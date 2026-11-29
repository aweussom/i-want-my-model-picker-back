import unittest
from datetime import datetime

import logq


def rec(ts, host, prog):
    return logq.Record(ts=ts, host=host, prog=prog, pid=None, msg="")


RECORDS = [
    rec(datetime(2026, 1, 1, 3, 5), "b", "sshd"),
    rec(datetime(2026, 1, 1, 3, 59), "a", "sshd"),
    rec(datetime(2026, 1, 1, 4, 0), "b", "cron"),
    rec(datetime(2026, 1, 2, 3, 0), "c", "kernel"),
]


class Stage05CountBy(unittest.TestCase):
    def test_host_ties_by_value(self):
        self.assertEqual(logq.count_by(RECORDS, "host"), [("b", 2), ("a", 1), ("c", 1)])

    def test_prog(self):
        self.assertEqual(logq.count_by(RECORDS, "prog"), [("sshd", 2), ("cron", 1), ("kernel", 1)])

    def test_hour(self):
        self.assertEqual(logq.count_by(RECORDS, "hour"),
                         [("2026-01-01T03", 2), ("2026-01-01T04", 1), ("2026-01-02T03", 1)])

    def test_empty_and_bad_key(self):
        self.assertEqual(logq.count_by([], "host"), [])
        with self.assertRaises(ValueError):
            logq.count_by(RECORDS, "pid")
