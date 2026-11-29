"""Reference solution for the aider-long benchmark. Never copied into the
aider work directory; it exists so the hidden tests are known to pass."""
import argparse
import gzip
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

LINE_RE = re.compile(r"^(\S+) (\S+) ([^\s\[:]+)(?:\[(\d+)\])?: (.*)$")
DURATION_RE = re.compile(r"^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")


@dataclass
class Record:
    ts: datetime
    host: str
    prog: str
    pid: Optional[int]
    msg: str


def parse_line(line):
    stripped = line.rstrip("\r\n")
    match = LINE_RE.match(stripped)
    if match is None:
        raise ValueError(f"malformed line: {stripped!r}")
    ts_text, host, prog, pid_text, msg = match.groups()
    try:
        ts = datetime.strptime(ts_text, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise ValueError(f"malformed line: {stripped!r}")
    pid = int(pid_text) if pid_text is not None else None
    return Record(ts=ts, host=host, prog=prog, pid=pid, msg=msg)


def read_records(lines, strict=False):
    records = []
    skipped = 0
    for lineno, line in enumerate(lines, start=1):
        if line.strip() == "":
            continue
        try:
            records.append(parse_line(line))
        except ValueError as exc:
            if strict:
                raise ValueError(f"line {lineno}: {exc}")
            skipped += 1
    return records, skipped


def parse_duration(text):
    if text == "":
        raise ValueError("empty duration")
    match = DURATION_RE.match(text)
    if match is None:
        raise ValueError(f"bad duration: {text!r}")
    days, hours, minutes, seconds = (int(g) if g is not None else 0 for g in match.groups())
    return timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)


def filter_records(records, prog=None, host=None, since=None, until=None, grep=None):
    pattern = re.compile(grep) if grep is not None else None
    kept = []
    for record in records:
        if prog is not None and record.prog != prog:
            continue
        if host is not None and record.host != host:
            continue
        if since is not None and record.ts < since:
            continue
        if until is not None and record.ts >= until:
            continue
        if pattern is not None and pattern.search(record.msg) is None:
            continue
        kept.append(record)
    return kept


def count_by(records, key):
    if key not in ("host", "prog", "hour"):
        raise ValueError(f"unknown key: {key!r}")
    counts = {}
    for record in records:
        if key == "hour":
            value = record.ts.strftime("%Y-%m-%dT%H")
        else:
            value = getattr(record, key)
        counts[value] = counts.get(value, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def open_input(name):
    if name == "-":
        return sys.stdin
    if name.endswith(".gz"):
        return gzip.open(name, "rt", encoding="utf-8")
    return open(name, encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="logq")
    sub = parser.add_subparsers(dest="command", required=True)
    count = sub.add_parser("count")
    count.add_argument("--by", required=True, choices=["host", "prog", "hour"])
    count.add_argument("--prog")
    count.add_argument("--host")
    count.add_argument("--grep")
    count.add_argument("--since")
    count.add_argument("--now")
    count.add_argument("--strict", action="store_true")
    count.add_argument("--format", choices=["text", "json"], default="text")
    count.add_argument("--top", type=int)
    count.add_argument("files", nargs="*")
    args = parser.parse_args(argv)

    since = None
    if args.since is not None:
        try:
            delta = parse_duration(args.since)
        except ValueError as exc:
            print(f"logq: {exc}", file=sys.stderr)
            return 2
        now = datetime.strptime(args.now, "%Y-%m-%dT%H:%M:%S") if args.now else datetime.now()
        since = now - delta

    names = args.files if args.files else ["-"]
    records = []
    skipped = 0
    for name in names:
        stream = open_input(name)
        try:
            for lineno, line in enumerate(stream, start=1):
                if line.strip() == "":
                    continue
                try:
                    records.append(parse_line(line))
                except ValueError:
                    if args.strict:
                        print(f"logq: {name}:{lineno}: malformed line", file=sys.stderr)
                        return 1
                    skipped += 1
        finally:
            if stream is not sys.stdin:
                stream.close()

    if skipped > 0:
        print(f"logq: skipped {skipped} malformed lines", file=sys.stderr)

    kept = filter_records(records, prog=args.prog, host=args.host, since=since, grep=args.grep)
    counts = count_by(kept, args.by)
    if args.top is not None:
        counts = counts[: args.top]

    if args.format == "json":
        print(json.dumps([{"key": k, "count": c} for k, c in counts]))
    else:
        for k, c in counts:
            print(f"{c}\t{k}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
