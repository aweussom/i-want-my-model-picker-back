"""OpenAI-shaped tool calling in front of the M365 Copilot API (../api).

M365 Copilot has no tool calling. This bridge takes an OpenAI chat request with
`tools` (OpenCode's, for a start), describes the tools in the prompt as a reply
format, sends the whole history to the Node API, and turns fenced `tool_call`
blocks in the reply back into structured `tool_calls`.

Why a reply format and not "you have tools": told it had tools, GPT-6 on M365
answered "I can't access the OpenCode workspace from this session" twice; told
its reply is parsed by a program, like an edit format, it wrote schema-valid
calls [OBSERVED 2026-11-30, docs/FINDINGS.md "OpenCode's prompt, sent as text"].

Why fenced JSON and not XML: Copilot HTML-escapes tag-like text in the prompt,
so `<tool_call>` history would reach the model as `&lt;tool_call&gt;`.

Run: uv run bridge.py   (needs BRIDGE_TOKEN, and the Node API on 8791 started
with COPILOT_HISTORY=full)
"""

import argparse
import hmac
import json
import logging
import os
import queue
import threading
import time
import uuid

import jsonschema
import requests
from flask import Flask, Response, jsonify, request

logging.basicConfig(format="%(asctime)s %(levelname)s %(filename)s:%(lineno)d %(funcName)s — %(message)s",
                    level=logging.INFO)
log = logging.getLogger("bridge")

app = Flask(__name__)
TOKEN = os.environ.get("BRIDGE_TOKEN", "")
UPSTREAM = "http://127.0.0.1:8791"

# OpenCode resends a request after minutes of silence and the retry queues
# behind the dead one (NoLlama #51). An empty delta every few seconds keeps it.
HEARTBEAT_SECS = 10
# The Node API only commits its status line when the first answer text
# arrives, so a 429 or 400 can be passed through as such. Past this, the
# bridge commits 200 itself to start heartbeats, and a later failure becomes
# an SSE error event instead.
HEADER_WAIT_SECS = 60
# A reply with an unparseable or schema-invalid call goes back to the model
# with the problems listed, at most this many times, then the request fails.
MAX_REPAIRS = 2
# BRIDGE_DUMP=<dir>: every upstream payload and reply as files, to see what
# Copilot was actually shown. Holds the harness's system prompt, which for
# OpenCode includes ~/.claude/CLAUDE.md: keep the directory out of the repo.
DUMP_DIR = os.environ.get("BRIDGE_DUMP", "")
_dump_lock = threading.Lock()
_dump_count = [0]

OPENER = "```tool_call"

FORMAT_PROMPT = """# Reply format for this harness

Your reply is parsed by a program, like an edit format. Each action you want taken is written as a fenced tool_call block with JSON, using the tool names and argument names from the schemas below. The program performs the actions and puts the output in the next USER message as tool_result blocks. Write as many tool_call blocks as you need, then stop. When the task is finished, write a short final answer with no tool_call block.

```tool_call
{"name": "<tool>", "arguments": {...}}
```

## Tool schemas

"""

NO_CALL_PROBLEM = ("the reply has no tool_call block, so nothing was done in the workspace and none of the "
                   "commands you listed were run. Write the actions as tool_call blocks, for example the first "
                   "command you listed as a call to the shell tool; the program runs them and sends back the output")

RESULT_REMINDER = ("That is the program's output. Continue in the reply format: tool_call blocks for "
                   "the next actions, or a short final answer if the task is done.")


# ---------------------------------------------------------------- prompt side

def tool_functions(body):
    """The request's tools as a list of {name, description, parameters}.

    tool_choice "none" means the caller wants plain text this turn: no tools
    in the prompt, no parsing of the reply.
    """
    if body.get("tool_choice") == "none":
        return []
    functions = []
    for tool in body.get("tools") or []:
        fn = tool.get("function", tool) if isinstance(tool, dict) else None
        if not fn or not fn.get("name"):
            raise ValueError(f"tool without a function name: {json.dumps(tool)[:200]}")
        functions.append(fn)
    return functions


def render_tools_prompt(functions):
    if not functions:
        return ""
    return FORMAT_PROMPT + json.dumps(functions, indent=1, ensure_ascii=False)


def fence_for(text):
    """A backtick fence longer than any backtick run inside the text.

    A tool result that is a Markdown file carries its own ``` fences; a
    three-backtick wrapper would end at the first of them.
    """
    longest = 0
    run = 0
    for ch in text:
        if ch == "`":
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    return "`" * max(3, longest + 1)


def render_call(name, arguments):
    return OPENER + "\n" + json.dumps({"name": name, "arguments": arguments}, ensure_ascii=False) + "\n```"


def content_text(content):
    """Message content as text: a string as is, text parts joined, None as ''."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return "\n".join(t for t in texts if t)
    raise ValueError(f"message content is neither string nor list: {type(content).__name__}")


def prepare_messages(messages, functions):
    """OpenAI messages with tool traffic rewritten as plain text for Copilot.

    The format and schemas go at the end of the first system message, where
    the 2026-11-30 run had them. Assistant tool_calls become tool_call blocks,
    tool results become tool_result blocks in a user message; consecutive
    results share one user message, in the order the harness sent them, each
    labelled with the tool name.
    """
    tool_prompt = render_tools_prompt(functions)
    names_by_call_id = {}
    out = []
    injected = False
    previous_was_tool = False
    for msg in messages:
        role = msg.get("role", "user")

        if role == "system":
            text = content_text(msg.get("content"))
            if tool_prompt and not injected:
                text = (text + "\n\n" + tool_prompt).strip()
                injected = True
            out.append({"role": "system", "content": text})
            previous_was_tool = False
            continue

        if role == "assistant" and msg.get("tool_calls"):
            blocks = []
            prose = content_text(msg.get("content")).strip()
            if prose:
                blocks.append(prose)
            for call in msg["tool_calls"]:
                fn = call.get("function", {})
                names_by_call_id[call.get("id")] = fn.get("name", "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    arguments = json.loads(raw_args)
                except ValueError as e:
                    raise ValueError(f"assistant tool call {call.get('id')} has arguments that are not JSON: {e}")
                blocks.append(render_call(fn.get("name", ""), arguments))
            out.append({"role": "assistant", "content": "\n\n".join(blocks)})
            previous_was_tool = False
            continue

        if role == "tool":
            result = content_text(msg.get("content"))
            name = msg.get("name") or names_by_call_id.get(msg.get("tool_call_id"), "")
            fence = fence_for(result)
            block = f"{fence}tool_result {name}".rstrip() + f"\n{result}\n{fence}"
            if previous_was_tool:
                out[-1]["content"] += "\n\n" + block
            else:
                out.append({"role": "user", "content": block})
            previous_was_tool = True
            continue

        content = msg.get("content")
        if role == "user" and isinstance(content, list):
            # Keep parts: the Node API reads images out of the newest user turn.
            out.append({"role": "user", "content": content})
        else:
            out.append({"role": role, "content": content_text(content)})
        previous_was_tool = False

    if tool_prompt and not injected:
        out.insert(0, {"role": "system", "content": tool_prompt})
    # The format sits at the end of a ~45k system prompt. After tool results
    # GPT-6 often slid back to "the repository is not accessible" and prose:
    # 2 live runs and 1 of 2 replays of the same payload, against 2 of 2
    # replays with this line after the results [OBSERVED 2026-12-01].
    if tool_prompt and previous_was_tool:
        out[-1]["content"] += "\n\n" + RESULT_REMINDER
    return out


# ---------------------------------------------------------------- reply side

def parse_reply(text, functions):
    """Find tool_call blocks in a reply and check each against its schema.

    Out: (prose, calls, problems). prose is the text outside the blocks;
    calls are {name, arguments} dicts that passed; problems are one line per
    block that did not, worded for the model, since they go back to it.
    A reply with any problem is not executed in part: the caller repairs
    the whole reply or fails it.
    """
    schemas = {fn["name"]: fn.get("parameters") or {"type": "object"} for fn in functions}
    decoder = json.JSONDecoder()
    prose_parts = []
    calls = []
    problems = []
    pos = 0
    number = 0
    while True:
        start = text.find(OPENER, pos)
        if start < 0:
            prose_parts.append(text[pos:])
            break
        prose_parts.append(text[pos:start])
        number += 1
        line_end = text.find("\n", start)
        if line_end < 0:
            problems.append(f"tool_call block {number}: the block is cut off after its opening line")
            break
        body_start = line_end + 1
        while body_start < len(text) and text[body_start] in " \t\r\n":
            body_start += 1
        close = text.find("\n```", body_start)
        if close < 0:
            close = len(text)
        try:
            obj, json_end = decoder.raw_decode(text, body_start)
        except ValueError as e:
            problems.append(f"tool_call block {number}: not valid JSON ({e})")
            pos = close + 4
            continue
        # The closing fence is the first one after the JSON, not before: a
        # newString can contain ``` on a line of its own only inside a JSON
        # string, and those newlines are escaped.
        close = text.find("```", json_end)
        pos = len(text) if close < 0 else close + 3

        if not isinstance(obj, dict) or not isinstance(obj.get("name"), str):
            problems.append(f"tool_call block {number}: expected an object with \"name\" and \"arguments\"")
            continue
        name = obj["name"]
        arguments = obj.get("arguments")
        if name not in schemas:
            problems.append(f"tool_call block {number}: no tool named {name!r}; the tools are {', '.join(sorted(schemas))}")
            continue
        if not isinstance(arguments, dict):
            problems.append(f"tool_call block {number} ({name}): \"arguments\" must be a JSON object")
            continue
        validator_class = jsonschema.validators.validator_for(schemas[name])
        error = jsonschema.exceptions.best_match(validator_class(schemas[name]).iter_errors(arguments))
        if error is not None:
            where = "/".join(str(p) for p in error.absolute_path) or "arguments"
            problems.append(f"tool_call block {number} ({name}): {where}: {error.message}")
            continue
        calls.append({"name": name, "arguments": arguments})
    prose = "".join(prose_parts).strip()
    return prose, calls, problems


def repair_message(problems):
    lines = "\n".join(f"- {p}" for p in problems)
    return ("```tool_result error\n"
            "The program could not run your last reply, so none of it was run:\n"
            f"{lines}\n"
            "```\n\n"
            "Write the reply again with every tool_call block fixed. Each block is "
            "```tool_call, one JSON object {\"name\": ..., \"arguments\": {...}} that "
            "matches the tool's schema, then ```.")


def openai_tool_calls(calls):
    return [{"index": i, "id": "call_" + uuid.uuid4().hex[:24], "type": "function",
             "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
            for i, c in enumerate(calls)]


class ToolCallGate:
    """Pass answer text through until a tool_call opener, then hold the rest.

    From NoLlama's _ToolCallGate, cut down to the one opener this format has.
    A tail that could be the start of the opener is held until the next
    chunk decides it.
    """

    def __init__(self, hold_all=False):
        # hold_all: the first turn of a task, where a reply without a call is
        # sent back for repair, so none of it may reach the client yet.
        self.held = ""
        self.holding = hold_all

    def feed(self, text):
        self.held += text
        if self.holding:
            return ""
        at = self.held.find(OPENER)
        if at >= 0:
            out = self.held[:at]
            self.held = self.held[at:]
            self.holding = True
            return out
        keep = 0
        for length in range(min(len(self.held), len(OPENER) - 1), 0, -1):
            if OPENER.startswith(self.held[-length:]):
                keep = length
                break
        if keep:
            out = self.held[:-keep]
            self.held = self.held[-keep:]
        else:
            out = self.held
            self.held = ""
        return out


# ---------------------------------------------------------------- upstream

def dump(kind, content):
    """Write one payload or reply to DUMP_DIR, numbered in order. No-op when unset."""
    if not DUMP_DIR:
        return
    with _dump_lock:
        _dump_count[0] += 1
        number = _dump_count[0]
    os.makedirs(DUMP_DIR, exist_ok=True)
    name = os.path.join(DUMP_DIR, f"{number:04d}-{kind}")
    if isinstance(content, str):
        with open(name + ".txt", "w", encoding="utf-8") as f:
            f.write(content)
    else:
        with open(name + ".json", "w", encoding="utf-8") as f:
            json.dump(content, f, indent=1, ensure_ascii=False)


def start_upstream(payload):
    """POST to the Node API on a thread; events arrive on the returned queue.

    Events: ("status", code, error_body_or_None), then ("reasoning", text) /
    ("text", text) for a 200, then ("error", message) or ("done",).
    A thread, so the caller can send heartbeats while Copilot thinks.
    """
    events = queue.Queue()
    dump("payload", payload)

    def run():
        try:
            resp = requests.post(UPSTREAM + "/v1/chat/completions", json=payload, stream=True,
                                 timeout=(10, 900))
        except requests.RequestException as e:
            log.error("Node API unreachable at %s: %s", UPSTREAM, e)
            events.put(("status", 502, {"error": {"message": f"Node API unreachable: {e}"}}))
            return
        if resp.status_code != 200:
            try:
                error_body = resp.json()
            except ValueError:
                error_body = {"error": {"message": resp.text[:500]}}
            events.put(("status", resp.status_code, error_body))
            return
        events.put(("status", 200, None))
        try:
            for raw in resp.iter_lines(decode_unicode=True):
                if not raw or not raw.startswith("data: "):
                    continue
                data = raw[len("data: "):]
                if data == "[DONE]":
                    events.put(("done",))
                    return
                chunk = json.loads(data)
                if "error" in chunk:
                    events.put(("error", chunk["error"].get("message", "upstream error")))
                    return
                delta = chunk["choices"][0].get("delta", {})
                if delta.get("reasoning_content"):
                    events.put(("reasoning", delta["reasoning_content"]))
                if delta.get("content"):
                    events.put(("text", delta["content"]))
            events.put(("error", "Node API stream ended without [DONE]"))
        except (requests.RequestException, ValueError, KeyError, IndexError) as e:
            events.put(("error", f"reading the Node API stream failed: {e}"))

    threading.Thread(target=run, daemon=True, name="upstream").start()
    return events


def collect_turn(payload):
    """One upstream turn, blocking. Out: (status, text, error_body)."""
    events = start_upstream(payload)
    first = events.get()
    if first[1] != 200:
        return first[1], "", first[2]
    parts = []
    while True:
        ev = events.get()
        if ev[0] == "text":
            parts.append(ev[1])
        elif ev[0] == "error":
            return 502, "".join(parts), {"error": {"message": ev[1]}}
        elif ev[0] == "done":
            dump("reply", "".join(parts))
            return 200, "".join(parts), None


# ---------------------------------------------------------------- HTTP

@app.before_request
def require_token():
    """OpenCode sends the provider key as a Bearer token; it must equal BRIDGE_TOKEN."""
    sent = request.headers.get("Authorization", "")
    if sent.startswith("Bearer "):
        sent = sent[len("Bearer "):]
    else:
        sent = request.headers.get("x-api-key", "")
    if sent and hmac.compare_digest(sent, TOKEN):
        return None
    log.warning("refused %s %s from %s: missing or wrong token", request.method, request.path, request.remote_addr)
    return jsonify({"error": {"type": "authentication_error", "message": "missing or wrong bridge token"}}), 401


@app.get("/v1/models")
def models():
    resp = requests.get(UPSTREAM + "/v1/models", timeout=10)
    return Response(resp.content, status=resp.status_code, content_type="application/json")


@app.post("/v1/chat/completions")
def chat_completions():
    body = request.get_json(force=True)
    try:
        functions = tool_functions(body)
        messages = prepare_messages(body.get("messages") or [], functions)
    except ValueError as e:
        log.warning("refusing request: %s", e)
        return jsonify({"error": {"type": "invalid_request_error", "message": str(e)}}), 400
    payload = {"model": body.get("model"), "messages": messages, "stream": True}
    require_call = bool(functions) and not agent_has_acted(body.get("messages") or [])
    log.info("request: model=%s, %d messages, %d tools, stream=%s, first turn=%s; sending to the Node API, expecting text with tool_call blocks",
             body.get("model"), len(messages), len(functions), bool(body.get("stream")), require_call)
    if body.get("stream"):
        return stream_response(payload, functions, body.get("model"), require_call)
    return json_response(payload, functions, body.get("model"), require_call)


def agent_has_acted(messages):
    """True once the history holds a tool call or a tool result."""
    for m in messages:
        if m.get("role") == "tool":
            return True
        if m.get("role") == "assistant" and m.get("tool_calls"):
            return True
    return False


SHELL_FENCES = ("```bash", "```sh", "```shell", "```console", "```powershell", "```pwsh", "```cmd")


def hands_commands_to_user(prose):
    """True when a reply without calls carries a shell block: commands for someone else to run.

    Why: after finding the lost commit in fix-git, GPT-6 wrote "Merge them into
    master:" and a ```bash block with git merge, instead of the call, and the
    task ended there [OBSERVED 2026-12-02, smoke 2]. A real final answer from
    an agent rarely carries a shell block; when one does, it costs a repair turn.
    """
    lowered = prose.lower()
    for fence in SHELL_FENCES:
        if fence + "\n" in lowered or fence + "\r\n" in lowered:
            return True
    return False


def resolve_calls(payload, functions, reply, require_call=False):
    """Parse a finished reply, repairing it up to MAX_REPAIRS times.

    require_call: the first turn of a task. GPT-6 answered how-to tasks
    ("please help me find them") with commands for the user to run, in 4 of
    4 tries with Terminal-Bench's fix-git, whatever the reminder wording;
    sent back once as "no tool_call block", it wrote the calls in 2 of 3
    [OBSERVED 2026-12-02]. So on the first turn a reply with no call is a
    problem to repair. After the repairs it is passed on as the answer, with
    a warning: the request may really have been a question.

    Out: (prose, calls, error_body). error_body is set when the model still
    wrote broken calls after the repairs, or a repair turn itself failed.
    """
    prose, calls, problems = parse_reply(reply, functions)
    if not calls and not problems and (require_call or hands_commands_to_user(prose)):
        problems = [NO_CALL_PROBLEM]
    attempt = 0
    while problems:
        attempt += 1
        if attempt > MAX_REPAIRS and problems == [NO_CALL_PROBLEM]:
            log.warning("first turn: still no tool call after %d repairs; passing the text on as the answer", MAX_REPAIRS)
            return prose, [], None
        if attempt > MAX_REPAIRS:
            log.error("giving up after %d repairs; last problems: %s", MAX_REPAIRS, problems)
            return prose, [], {"error": {"type": "tool_call_parse_error",
                                         "message": f"model wrote invalid tool calls {MAX_REPAIRS + 1} times: " + "; ".join(problems)}}
        log.warning("repair %d of %d: sending %d problem(s) back to the model: %s", attempt, MAX_REPAIRS, len(problems), problems)
        repair_payload = dict(payload)
        repair_payload["messages"] = payload["messages"] + [
            {"role": "assistant", "content": reply},
            {"role": "user", "content": repair_message(problems)},
        ]
        status, reply, error_body = collect_turn(repair_payload)
        if status != 200:
            log.error("repair turn failed upstream: %s %s", status, error_body)
            return prose, [], error_body
        prose, calls, problems = parse_reply(reply, functions)
        if not calls and not problems and (require_call or hands_commands_to_user(prose)):
            problems = [NO_CALL_PROBLEM]
    return prose, calls, None


def estimate_usage(payload, reply):
    """Token counts guessed from characters, about 4 per token.

    Why guess: Copilot reports no usage, and OpenCode decides when to compact
    its history from the usage of the last response. With zeros it never
    compacts, and the prompt grows until the composer's 128,000-character
    limit refuses it. The guess only has to be in the right range for the
    context limit set in the OpenCode provider config to bite in time.
    """
    prompt_chars = 0
    for m in payload["messages"]:
        prompt_chars += len(content_text(m.get("content")))
    prompt_tokens = prompt_chars // 4
    completion_tokens = len(reply) // 4
    return {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens}


def json_response(payload, functions, model, require_call=False):
    status, reply, error_body = collect_turn(payload)
    if status != 200:
        log.warning("Node API answered %s: %s", status, error_body)
        return jsonify(error_body), status
    prose, calls = reply, []
    if functions:
        prose, calls, error_body = resolve_calls(payload, functions, reply, require_call)
        if error_body:
            return jsonify(error_body), 502
    message = {"role": "assistant", "content": prose or None}
    finish = "stop"
    if calls:
        message["tool_calls"] = openai_tool_calls(calls)
        for c in message["tool_calls"]:
            del c["index"]
        finish = "tool_calls"
    elif not prose:
        message["content"] = ""
    log.info("answered: %d tool call(s) %s, %d characters of text", len(calls), [c["name"] for c in calls], len(prose))
    return jsonify({"id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion", "created": int(time.time()),
                    "model": model, "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": estimate_usage(payload, reply)})


def stream_response(payload, functions, model, require_call=False):
    completion_id = "chatcmpl-" + uuid.uuid4().hex
    created = int(time.time())
    events = start_upstream(payload)
    try:
        first = events.get(timeout=HEADER_WAIT_SECS)
    except queue.Empty:
        first = None
        log.info("no answer from the Node API in %d s; committing 200 to send heartbeats", HEADER_WAIT_SECS)
    if first is not None and first[1] != 200:
        log.warning("Node API answered %s: %s", first[1], first[2])
        return jsonify(first[2]), first[1]

    def frame(delta, finish=None):
        return "data: " + json.dumps({"id": completion_id, "object": "chat.completion.chunk", "created": created,
                                      "model": model,
                                      "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"

    def usage_frame(reply):
        # OpenAI's shape for stream_options.include_usage: a last chunk with
        # no choices. Sent always; a client that did not ask ignores it.
        return "data: " + json.dumps({"id": completion_id, "object": "chat.completion.chunk", "created": created,
                                      "model": model, "choices": [],
                                      "usage": estimate_usage(payload, reply)}) + "\n\n"

    def error_event(message):
        return "data: " + json.dumps({"error": {"message": message, "type": "upstream_error"}}) + "\n\n"

    def wait_for_repairs(reply):
        """Run resolve_calls on a thread and send heartbeats until it returns."""
        holder = {}
        worker = threading.Thread(target=lambda: holder.update(result=resolve_calls(payload, functions, reply, require_call)),
                                  daemon=True, name="repair")
        worker.start()
        while worker.is_alive():
            worker.join(HEARTBEAT_SECS)
            if worker.is_alive():
                yield frame({"content": ""})
        return holder["result"]

    def generate():
        yield frame({"role": "assistant", "content": ""})
        if first is None:
            while True:
                try:
                    status_event = events.get(timeout=HEARTBEAT_SECS)
                    break
                except queue.Empty:
                    yield frame({"content": ""})
            if status_event[1] != 200:
                message = (status_event[2] or {}).get("error", {}).get("message", f"Node API answered {status_event[1]}")
                log.warning("Node API answered %s after the 200 was sent: %s", status_event[1], message)
                yield error_event(message)
                return
        # Tool turns are held whole: whether a reply needs repair (no call on
        # a first turn, a shell block for the user) is only known at its end.
        # Streaming the text live let smoke 3's "git cherry-pick" advice out
        # before the check could stop it [OBSERVED 2026-12-02].
        gate = ToolCallGate(hold_all=True) if functions else None
        reply_parts = []
        last_out = time.monotonic()
        while True:
            try:
                ev = events.get(timeout=HEARTBEAT_SECS)
            except queue.Empty:
                yield frame({"content": ""})
                last_out = time.monotonic()
                continue
            if ev[0] == "reasoning":
                yield frame({"reasoning_content": ev[1]})
                last_out = time.monotonic()
                continue
            if ev[0] == "error":
                log.warning("Node API failed mid-stream: %s", ev[1])
                yield error_event(ev[1])
                return
            if ev[0] == "done":
                dump("reply", "".join(reply_parts))
                break
            reply_parts.append(ev[1])
            out = gate.feed(ev[1]) if gate else ev[1]
            if out:
                yield frame({"content": out})
                last_out = time.monotonic()
            elif time.monotonic() - last_out >= HEARTBEAT_SECS:
                # Tokens are arriving into the gate (a long write call) but
                # nothing goes out; without this the client sees silence.
                yield frame({"content": ""})
                last_out = time.monotonic()

        if gate is None:
            log.info("answered: text only, %d characters", len("".join(reply_parts)))
            yield frame({}, "stop")
            yield usage_frame("".join(reply_parts))
            yield "data: [DONE]\n\n"
            return

        reply = "".join(reply_parts)
        prose, calls, error_body = yield from wait_for_repairs(reply)
        if error_body:
            yield error_event(error_body["error"]["message"])
            return
        if not calls:
            # Held text only, nothing of it was sent yet.
            log.info("answered: text only, %d characters", len(prose))
            yield frame({"content": prose})
            yield frame({}, "stop")
            yield usage_frame(reply)
            yield "data: [DONE]\n\n"
            return
        log.info("answered: %d tool call(s) %s", len(calls), [c["name"] for c in calls])
        if prose:
            # The gate held everything, prose before the calls too.
            yield frame({"content": prose})
        yield frame({"tool_calls": openai_tool_calls(calls)})
        yield frame({}, "tool_calls")
        yield usage_frame(reply)
        yield "data: [DONE]\n\n"

    return Response(generate(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})


def main():
    global UPSTREAM
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8792)
    ap.add_argument("--host", default="127.0.0.1", help="loopback only: 127.0.0.1, ::1 or localhost")
    ap.add_argument("--upstream", default=UPSTREAM, help="the Node API (../api)")
    args = ap.parse_args()
    # This endpoint hands out tool calls that the harness executes on this
    # machine. The token keeps out local callers that do not have it; the LAN
    # stays out because it never gets a socket.
    if args.host not in ("127.0.0.1", "::1", "localhost"):
        raise SystemExit(f"--host {args.host!r} refused: the bridge binds loopback only (127.0.0.1, ::1 or localhost)")
    if not TOKEN:
        raise SystemExit("BRIDGE_TOKEN is not set. The bridge refuses to run without a token: set BRIDGE_TOKEN=<random> "
                         "here and give the harness the same value as its API key")
    UPSTREAM = args.upstream.rstrip("/")
    log.info("checking the Node API at %s, expecting status ready and history full", UPSTREAM)
    try:
        health = requests.get(UPSTREAM + "/health", timeout=10).json()
    except (requests.RequestException, ValueError) as e:
        raise SystemExit(f"Node API at {UPSTREAM} not reachable: {e}. Start it: cd api; $env:COPILOT_HISTORY='full'; npm run serve")
    if health.get("history") != "full":
        raise SystemExit(f"Node API history mode is {health.get('history')!r}, need 'full': the bridge sends the whole "
                         f"conversation every request. Restart it with COPILOT_HISTORY=full")
    if health.get("status") != "ready":
        log.warning("Node API status is %r, not ready; requests will wait or fail until it is", health.get("status"))
    log.info("bridge on http://%s:%d -> %s, default model %s", args.host, args.port, UPSTREAM, health.get("defaultTone"))
    app.run(host=args.host, port=args.port, threaded=True)


if __name__ == "__main__":
    main()
