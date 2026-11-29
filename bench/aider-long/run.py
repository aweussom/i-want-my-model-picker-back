"""aider-long: a 7-turn aider session against the Copilot API, with hidden tests.

Each stage is one aider invocation with --message-file and --restore-chat-history,
so the chat history grows the way it does in a real session. --auto-test runs the
hidden tests for stages 1..N after every edit and feeds failures back (aider allows
3 reflections per message). The model never sees the test files, only their output.

Usage, with the API already running (COPILOT_HISTORY=full, see RUNBOOK.md):

    python bench/aider-long/run.py --model Gpt_62_Sol_Reasoning

Results go to bench/aider-long/results.jsonl (gitignored), one line per stage and
one summary line per run. The work repo stays under %TEMP%/aider-long/ for reading.
"""
import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime

logging.basicConfig(format="%(asctime)s %(levelname)s %(filename)s:%(lineno)d %(funcName)s — %(message)s", level=logging.INFO)
log = logging.getLogger("aider-long")

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
STAGES_DIR = os.path.join(HERE, "stages")
RUN_STAGES = os.path.join(HERE, "hidden", "run_stages.py")
METADATA_FILE = os.path.join(REPO_ROOT, "api", "aider.model.metadata.json")
API_CHATS_LEDGER = os.path.join(REPO_ROOT, "api", ".api-chats.jsonl")
RESULTS_FILE = os.path.join(HERE, "results.jsonl")
STAGE_COUNT = 7
STAGE_TIMEOUT_S = 20 * 60
HEARTBEAT_S = 60


def count_lines(path):
    if not os.path.exists(path):
        return 0
    with open(path, encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def count_llm_requests(path):
    # aider writes "TO LLM <iso time>" before every main-model request. The
    # summarizer does not go through this path, so summaries are not counted here.
    if not os.path.exists(path):
        return 0
    pattern = re.compile(r"^TO LLM \d{4}-\d\d-\d\dT")
    with open(path, encoding="utf-8") as f:
        return sum(1 for line in f if pattern.match(line))


def count_in_file(path, needle):
    if not os.path.exists(path):
        return 0
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().count(needle)


def parse_unittest_output(text):
    # Returns (ran, failed) or (None, None) when the suite did not even load.
    ran_match = re.search(r"^Ran (\d+) tests?", text, re.MULTILINE)
    if ran_match is None:
        return None, None
    ran = int(ran_match.group(1))
    failed = 0
    for kind in ("failures", "errors"):
        m = re.search(kind + r"=(\d+)", text)
        if m is not None:
            failed += int(m.group(1))
    return ran, failed


def append_result(row):
    with open(RESULTS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--model", required=True, help="tone name as listed by /v1/models, e.g. Gpt_62_Sol_Reasoning")
parser.add_argument("--api-base", default="http://127.0.0.1:8791/v1")
parser.add_argument("--stages", type=int, default=STAGE_COUNT, help="run stages 1..N (default all 7)")
args = parser.parse_args()

if shutil.which("aider") is None:
    sys.exit("run.py: aider not on PATH")
if not os.path.exists(METADATA_FILE):
    sys.exit(f"run.py: missing {METADATA_FILE}")
with open(METADATA_FILE, encoding="utf-8") as f:
    metadata = json.load(f)
if f"openai/{args.model}" not in metadata:
    # Without an entry aider assumes a tiny context and summarises every turn,
    # which would measure the metadata file, not the API.
    sys.exit(f"run.py: openai/{args.model} has no entry in {METADATA_FILE}; add one first")

log.info("checking the API at %s before spending any Copilot chats", args.api_base)
health_url = args.api_base.rsplit("/v1", 1)[0] + "/health"
try:
    with urllib.request.urlopen(health_url, timeout=10) as resp:
        health = json.load(resp)
    with urllib.request.urlopen(args.api_base + "/models", timeout=10) as resp:
        models = json.load(resp)
except OSError as exc:
    sys.exit(f"run.py: API not reachable at {args.api_base}: {exc}. Start it with COPILOT_HISTORY=full npm run serve")
model_ids = [m.get("id") for m in models.get("data", [])]
if args.model not in model_ids:
    sys.exit(f"run.py: {args.model} not in /v1/models {model_ids}")
log.info("API up, menuFrom=%s, %s is listed", health.get("menuFrom"), args.model)

run_id = f"{args.model}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
work_dir = os.path.join(tempfile.gettempdir(), "aider-long", run_id)
os.makedirs(work_dir)
log.info("creating work repo %s with an empty logq.py", work_dir)
with open(os.path.join(work_dir, "logq.py"), "w", encoding="utf-8") as f:
    f.write('"""logq: a small log query tool."""\n')
subprocess.run(["git", "init", "-q"], cwd=work_dir, check=True)
subprocess.run(["git", "add", "logq.py"], cwd=work_dir, check=True)
subprocess.run(["git", "-c", "user.name=aider-long", "-c", "user.email=aider-long@localhost",
                "commit", "-q", "-m", "empty logq.py"], cwd=work_dir, check=True)

llm_history = os.path.join(work_dir, ".aider.llm.history")
chat_history = os.path.join(work_dir, ".aider.chat.history.md")
env = dict(os.environ)
env["OPENAI_API_KEY"] = "unused-local"

run_started = time.monotonic()
stage_rows = []
for stage in range(1, args.stages + 1):
    stage_file = os.path.join(STAGES_DIR, f"{stage:02d}.md")
    if not os.path.exists(stage_file):
        sys.exit(f"run.py: missing {stage_file}")
    test_cmd = f'"{sys.executable}" "{RUN_STAGES}" {stage}'
    cmd = [
        "aider",
        "--model", f"openai/{args.model}", "--weak-model", f"openai/{args.model}",
        "--openai-api-base", args.api_base,
        "--model-metadata-file", METADATA_FILE,
        "--max-chat-history-tokens", "8192",
        "--edit-format", "diff", "--commit-language", "english",
        "--file", "logq.py",
        "--message-file", stage_file,
        "--restore-chat-history",
        "--llm-history-file", llm_history,
        "--test-cmd", test_cmd, "--auto-test",
        "--yes-always", "--no-check-update", "--no-analytics",
        "--no-gitignore", "--no-pretty",
    ]

    chats_before = count_lines(API_CHATS_LEDGER)
    llm_before = count_llm_requests(llm_history)
    nomatch_before = count_in_file(chat_history, "SearchReplaceNoExactMatch")
    reflections_capped_before = count_in_file(chat_history, "reflections allowed, stopping")

    aider_log = os.path.join(work_dir, f"aider-stage{stage:02d}.log")
    log.info("stage %d: running aider on %s, expecting edits to logq.py and green tests for stages 1..%d; output in %s",
             stage, os.path.basename(stage_file), stage, aider_log)
    started = time.monotonic()
    timed_out = False
    with open(aider_log, "w", encoding="utf-8") as out:
        proc = subprocess.Popen(cmd, cwd=work_dir, env=env, stdout=out, stderr=subprocess.STDOUT)
        while True:
            try:
                proc.wait(timeout=HEARTBEAT_S)
                break
            except subprocess.TimeoutExpired:
                elapsed = time.monotonic() - started
                if elapsed > STAGE_TIMEOUT_S:
                    log.error("stage %d: aider still running after %ds, killing its process tree", stage, int(elapsed))
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
                    proc.wait()
                    timed_out = True
                    break
                log.info("stage %d: aider running %ds, %d main-model requests so far; next: tests for stages 1..%d",
                         stage, int(elapsed), count_llm_requests(llm_history) - llm_before, stage)
    aider_seconds = round(time.monotonic() - started, 1)
    log.info("stage %d: aider exited %s after %.1fs", stage, proc.returncode, aider_seconds)

    log.info("stage %d: running hidden tests for stages 1..%d outside aider, to score what it left behind", stage, stage)
    test = subprocess.run([sys.executable, RUN_STAGES, str(stage)], cwd=work_dir,
                          capture_output=True, text=True, timeout=120)
    ran, failed = parse_unittest_output(test.stdout + test.stderr)
    row = {
        "kind": "stage",
        "run_id": run_id,
        "model": args.model,
        "stage": stage,
        "aider_exit": proc.returncode,
        "timed_out": timed_out,
        "aider_seconds": aider_seconds,
        "main_requests": count_llm_requests(llm_history) - llm_before,
        "copilot_chats": count_lines(API_CHATS_LEDGER) - chats_before,
        "search_replace_nomatch": count_in_file(chat_history, "SearchReplaceNoExactMatch") - nomatch_before,
        "reflections_capped": count_in_file(chat_history, "reflections allowed, stopping") - reflections_capped_before,
        "tests_ran": ran,
        "tests_failed": failed,
        "tests_green": test.returncode == 0,
    }
    # copilot_chats - main_requests = weak-model calls: one commit message per
    # commit (observed 2026-11-27, 2 chats for 1 request on every clean stage),
    # plus any history summaries.
    append_result(row)
    stage_rows.append(row)
    log.info("stage %d: %s", stage, json.dumps(row))

final = subprocess.run([sys.executable, RUN_STAGES, str(args.stages)], cwd=work_dir,
                       capture_output=True, text=True, timeout=120)
final_ran, final_failed = parse_unittest_output(final.stdout + final.stderr)
summary = {
    "kind": "run",
    "run_id": run_id,
    "model": args.model,
    "stages": args.stages,
    "stages_green": sum(1 for r in stage_rows if r["tests_green"]),
    "final_tests_ran": final_ran,
    "final_tests_failed": final_failed,
    "total_seconds": round(time.monotonic() - run_started, 1),
    "aider_seconds": round(sum(r["aider_seconds"] for r in stage_rows), 1),
    "main_requests": sum(r["main_requests"] for r in stage_rows),
    "copilot_chats": sum(r["copilot_chats"] for r in stage_rows),
    "search_replace_nomatch": sum(r["search_replace_nomatch"] for r in stage_rows),
    "work_dir_name": run_id,
}
append_result(summary)
log.info("run done: %s", json.dumps(summary))
log.info("work repo kept at %s; prompt sizes per request are in the server log ('full-history prompt, N characters')", work_dir)
if final.returncode != 0:
    sys.exit(1)
