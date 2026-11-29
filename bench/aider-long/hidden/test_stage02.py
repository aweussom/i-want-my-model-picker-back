import io
import unittest

import logq

GOOD1 = "2026-11-27T03:14:15 host01 sshd[1]: a\n"
GOOD2 = "2026-11-27T03:14:16 host02 kernel: b\n"


class Stage02ReadRecords(unittest.TestCase):
    def test_list_input_order(self):
        records, skipped = logq.read_records([GOOD1, GOOD2])
        self.assertEqual([r.msg for r in records], ["a", "b"])
        self.assertEqual(skipped, 0)

    def test_file_input_and_blank_lines(self):
        records, skipped = logq.read_records(io.StringIO(GOOD1 + "\n   \n" + GOOD2))
        self.assertEqual(len(records), 2)
        self.assertEqual(skipped, 0)

    def test_skips_and_counts_malformed(self):
        records, skipped = logq.read_records([GOOD1, "junk\n", "more junk\n", GOOD2])
        self.assertEqual(len(records), 2)
        self.assertEqual(skipped, 2)

    def test_strict_line_number_counts_blanks(self):
        with self.assertRaises(ValueError) as ctx:
            logq.read_records([GOOD1, "\n", "junk\n"], strict=True)
        self.assertTrue(str(ctx.exception).startswith("line 3: "), str(ctx.exception))

    def test_returns_tuple(self):
        result = logq.read_records([])
        self.assertEqual(result, ([], 0))
