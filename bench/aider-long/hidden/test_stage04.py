import unittest
from datetime import datetime

import logq


def rec(ts, host="h1", prog="sshd", msg="m"):
    return logq.Record(ts=ts, host=host, prog=prog, pid=None, msg=msg)


RECORDS = [
    rec(datetime(2026, 1, 1, 10, 0, 0), "h1", "sshd", "Accepted password for bob"),
    rec(datetime(2026, 1, 1, 11, 0, 0), "h2", "sshd", "Failed password for root"),
    rec(datetime(2026, 1, 1, 12, 0, 0), "h1", "cron", "sshd restarted"),
    rec(datetime(2026, 1, 1, 13, 0, 0), "h2", "kernel", "Failed: oom"),
]


class Stage04Filter(unittest.TestCase):
    def test_no_filters_copy(self):
        out = logq.filter_records(RECORDS)
        self.assertEqual(out, RECORDS)
        self.assertIsNot(out, RECORDS)

    def test_prog_host(self):
        self.assertEqual(logq.filter_records(RECORDS, prog="sshd", host="h2"), [RECORDS[1]])

    def test_since_inclusive_until_exclusive(self):
        out = logq.filter_records(RECORDS, since=datetime(2026, 1, 1, 11), until=datetime(2026, 1, 1, 13))
        self.assertEqual(out, RECORDS[1:3])

    def test_grep_msg_only_regex(self):
        self.assertEqual(logq.filter_records(RECORDS, grep="^Failed"), [RECORDS[1], RECORDS[3]])
        self.assertEqual(logq.filter_records(RECORDS, grep="sshd"), [RECORDS[2]])

    def test_combined_empty(self):
        self.assertEqual(logq.filter_records(RECORDS, prog="cron", host="h2"), [])

    def test_input_untouched(self):
        before = list(RECORDS)
        logq.filter_records(RECORDS, prog="sshd")
        self.assertEqual(RECORDS, before)
