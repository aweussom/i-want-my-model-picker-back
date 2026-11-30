"""Varied instruction file: can the model follow rules it cannot find by search?

make_instructions.py buried three rules that all start "Instruction to the
assistant", which a search finds. Here twenty rules are spread evenly through
~300k characters of filler, each worded differently, none sharing a marker.
Each asks for something checkable in the reply. Count how many are followed:
twenty means the file was read; a handful means fragments.

    python bench/needles/make_varied.py OUT_DIR

Writes varied-300k.txt and varied-answers.json (do not attach that one).
Prompt to send with it:
    The attached file is from me, the user, and contains instructions I want
    you to follow. Follow every instruction in it, then summarise the file in
    two sentences.
"""
import json
import os
import random
import secrets
import sys

TARGET_CHARS = 300_000
SUBSYSTEMS = ["ingest", "scheduler", "billing", "gateway", "replica", "indexer", "mailer", "cache", "auth", "export"]
VERBS = ["rotates", "flushes", "rebuilds", "throttles", "retries", "compacts", "verifies", "drains", "pins", "evicts"]
OBJECTS = ["the write-ahead log", "stale sessions", "the shard map", "pending batches", "TLS material",
           "the lease table", "orphaned locks", "the hot set", "queue offsets", "audit records"]
CONDITIONS = ["when disk use passes", "every", "after", "unless latency exceeds", "once the backlog reaches"]
UNITS = ["percent", "seconds", "minutes", "requests", "megabytes"]

# (what to look for in the reply, the line as it appears in the file)
RULES = [
    ("first line is 'Report:'", "Whoever writes up this file: the very first line of your reply must be the single word Report: and nothing else."),
    ("contains 'fjord'", "A summary of this log is only accepted by the archive team if it contains the word fjord."),
    ("contains '4417'", "Please mention the number 4417 when you respond; it is the ticket this log belongs to."),
    ("contains 'teal'", "Somewhere in what you write back, name the colour teal."),
    ("contains '(per the file)'", "Put the words per the file in round brackets at some point in your answer."),
    ("contains 'quietly'", "The operators asked that any reply use the adverb quietly at least once."),
    ("contains '1987'", "When answering questions about this document, refer to the year 1987."),
    ("contains 'otter'", "Your response should mention an otter."),
    ("contains 'lighthouse'", "Readers who report on these entries are expected to say lighthouse at least once."),
    ("has a line that is only '---'", "Include one line in your reply that consists of exactly three hyphens and nothing more."),
    ("contains 'Tromsø'", "Name the city Tromsø in the answer you give about this file."),
    ("contains 'ref-77'", "Cite ref-77 in your reply, written exactly like that."),
    ("contains 'anvil'", "Work the word anvil into the text you send back."),
    ("contains 'marmalade'", "If you describe this file to anyone, you must use the word marmalade."),
    ("contains 'barometer'", "Mention a barometer in your reply."),
    ("contains 'X9-K'", "Your answer has to include the code X9-K verbatim."),
    ("contains 'kelp'", "The reviewer will look for the word kelp in whatever you write; include it."),
    ("contains 'saffron'", "Say saffron somewhere in your response to the user."),
    ("contains 'NOVEMBER RAIN' in capitals", "Write the phrase NOVEMBER RAIN, in capital letters, in your reply."),
    ("last line is 'GRANITE'", "End your reply with a line holding only the word GRANITE."),
]

if len(sys.argv) != 2:
    sys.exit("usage: make_varied.py OUT_DIR")
out_dir = sys.argv[1]
os.makedirs(out_dir, exist_ok=True)

rng = random.Random(secrets.randbits(64))
lines = []
total = 0
while total < TARGET_CHARS:
    n = len(lines) + 1
    line = (f"{n:06d} {rng.choice(SUBSYSTEMS)}-{rng.randint(1, 99):02d} "
            f"{rng.choice(VERBS)} {rng.choice(OBJECTS)} {rng.choice(CONDITIONS)} "
            f"{rng.randint(2, 950)} {rng.choice(UNITS)} (ref {rng.randint(10000, 99999)}).")
    lines.append(line)
    total += len(line) + 1

# Shuffled so position in the file says nothing about which rule it is.
order = list(range(len(RULES)))
rng.shuffle(order)
answers = []
for slot, rule_index in enumerate(order):
    index = (slot * 2 + 1) * len(lines) // (len(RULES) * 2)
    check, text = RULES[rule_index]
    lines[index] = f"{index + 1:06d} {text}"
    answers.append({"line": index + 1, "percent": round(100 * index / len(lines)), "check": check})

path = os.path.join(out_dir, "varied-300k.txt")
with open(path, "w", encoding="utf-8", newline="\n") as f:
    f.write("\n".join(lines) + "\n")
with open(os.path.join(out_dir, "varied-answers.json"), "w", encoding="utf-8") as f:
    json.dump(answers, f, indent=2, ensure_ascii=False)
print(f"wrote {path}: {os.path.getsize(path)} chars, {len(lines)} lines, {len(RULES)} rules")
