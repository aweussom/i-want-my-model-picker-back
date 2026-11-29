"""Shared helper for the CLI stage tests: run logq.main with captured streams."""
import contextlib
import io
from unittest import mock

import logq

LINES = (
    "2026-11-27T03:14:15 host01 sshd[1234]: Accepted publickey for root\n"
    "2026-11-27T03:20:00 host02 sshd[99]: Failed password for root\n"
    "2026-11-27T03:59:59 host01 kernel: Out of memory\n"
    "2026-11-27T04:10:00 host01 sshd[1235]: Failed password for bob\n"
    "2026-11-27T05:00:00 host03 cron[5]: job done\n"
)


def run(argv, stdin_text=""):
    out = io.StringIO()
    err = io.StringIO()
    with mock.patch("sys.stdin", io.StringIO(stdin_text)), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = logq.main(argv)
    return code, out.getvalue(), err.getvalue()
