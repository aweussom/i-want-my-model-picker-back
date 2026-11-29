"""Needle files for the attachment test: does Copilot give the model a whole
attached file, or retrieved fragments of it?

Each file is technical-looking filler (no two lines alike, so nothing dedupes)
with three codewords at 1%, 50% and 99% of the file, plus a counting probe:
the word "quokka" on a known number of lines, spread evenly. A model that saw
the whole file names all three codewords and gets the count. Retrieval tends
to find the codewords (they match the question) and miss the count, so the
count is the sharper test.

    python bench/needles/make_needles.py OUT_DIR

Writes needles-100k.txt, needles-300k.txt, needles-1000k.txt and answers.json.
Do not attach answers.json. Codewords are random on every run.
"""
import json
import os
import random
import secrets
import sys

SIZES = {"100k": 100_000, "300k": 300_000, "1000k": 1_000_000}
QUOKKA_LINES = 7

SUBSYSTEMS = ["ingest", "scheduler", "billing", "gateway", "replica", "indexer", "mailer", "cache", "auth", "export"]
VERBS = ["rotates", "flushes", "rebuilds", "throttles", "retries", "compacts", "verifies", "drains", "pins", "evicts"]
OBJECTS = ["the write-ahead log", "stale sessions", "the shard map", "pending batches", "TLS material",
           "the lease table", "orphaned locks", "the hot set", "queue offsets", "audit records"]
CONDITIONS = ["when disk use passes", "every", "after", "unless latency exceeds", "once the backlog reaches"]
UNITS = ["percent", "seconds", "minutes", "requests", "megabytes"]

if len(sys.argv) != 2:
    sys.exit("usage: make_needles.py OUT_DIR")
out_dir = sys.argv[1]
os.makedirs(out_dir, exist_ok=True)

rng = random.Random(secrets.randbits(64))
answers = {}
for label, target_chars in SIZES.items():
    lines = []
    total = 0
    line_no = 0
    while total < target_chars:
        line_no += 1
        line = (f"{line_no:06d} {rng.choice(SUBSYSTEMS)}-{rng.randint(1, 99):02d} "
                f"{rng.choice(VERBS)} {rng.choice(OBJECTS)} {rng.choice(CONDITIONS)} "
                f"{rng.randint(2, 950)} {rng.choice(UNITS)} (ref {rng.randint(10000, 99999)}).")
        lines.append(line)
        total += len(line) + 1

    codewords = {name: secrets.token_hex(4).upper() for name in ("START", "MIDDLE", "END")}
    positions = {"START": len(lines) // 100, "MIDDLE": len(lines) // 2, "END": len(lines) * 99 // 100}
    for name, index in positions.items():
        lines[index] = f"{index + 1:06d} NOTE: the {name} codeword is {codewords[name]}."

    # Evenly spaced, avoiding the codeword lines.
    quokka_indexes = []
    for k in range(QUOKKA_LINES):
        index = (k * 2 + 1) * len(lines) // (QUOKKA_LINES * 2)
        while index in positions.values():
            index += 1
        quokka_indexes.append(index)
        lines[index] = lines[index].rstrip(".") + ", logged by the quokka probe."

    path = os.path.join(out_dir, f"needles-{label}.txt")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    answers[label] = {
        "file": os.path.basename(path),
        "chars": os.path.getsize(path),
        "lines": len(lines),
        "codewords": codewords,
        "codeword_lines": {name: index + 1 for name, index in positions.items()},
        "quokka_count": QUOKKA_LINES,
        "quokka_lines": [i + 1 for i in quokka_indexes],
    }
    print(f"wrote {path}: {answers[label]['chars']} chars, {len(lines)} lines")

with open(os.path.join(out_dir, "answers.json"), "w", encoding="utf-8") as f:
    json.dump(answers, f, indent=2)
print(f"answers in {os.path.join(out_dir, 'answers.json')} - do not attach it")
