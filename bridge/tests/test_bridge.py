"""Bridge checks without Copilot: prompt rendering, reply parsing, the gate,
and the HTTP paths against a fake Node API. uv run python -m unittest -v"""

import json
import os
import queue
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BRIDGE_TOKEN", "test-token")
import bridge  # noqa: E402

bridge.TOKEN = "test-token"

# Shaped like OpenCode v2.4.3's tools (names and the argument names it used).
FUNCTIONS = [
    {"name": "read", "description": "Read a file",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "edit", "description": "Replace text in a file",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "oldString": {"type": "string"},
                                                     "newString": {"type": "string"}},
                    "required": ["path", "oldString", "newString"], "additionalProperties": False}},
    {"name": "shell", "description": "Run a command",
     "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}},
]
TOOLS = [{"type": "function", "function": f} for f in FUNCTIONS]


def block(obj):
    return "```tool_call\n" + json.dumps(obj) + "\n```"


class PrepareMessages(unittest.TestCase):
    def test_format_goes_after_the_system_prompt(self):
        out = bridge.prepare_messages([{"role": "system", "content": "You are OpenCode."},
                                       {"role": "user", "content": "fix it"}], FUNCTIONS)
        self.assertTrue(out[0]["content"].startswith("You are OpenCode."))
        self.assertIn("parsed by a program", out[0]["content"])
        self.assertIn('"oldString"', out[0]["content"])
        self.assertEqual(out[1], {"role": "user", "content": "fix it"})

    def test_no_system_message_gets_one(self):
        out = bridge.prepare_messages([{"role": "user", "content": "hi"}], FUNCTIONS)
        self.assertEqual(out[0]["role"], "system")
        self.assertIn("Tool schemas", out[0]["content"])

    def test_no_tools_leaves_the_conversation_alone(self):
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
        self.assertEqual(bridge.prepare_messages(msgs, []), msgs)

    def test_tool_round_trip_becomes_text(self):
        msgs = [
            {"role": "user", "content": "fix stats.py"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"path": "a.py"}'}},
                {"id": "c2", "type": "function", "function": {"name": "read", "arguments": '{"path": "b.py"}'}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "A"},
            {"role": "tool", "tool_call_id": "c2", "content": "B"},
        ]
        out = bridge.prepare_messages(msgs, FUNCTIONS)[1:]
        self.assertEqual(len(out), 3, "two results should share one user message")
        self.assertEqual(out[1]["role"], "assistant")
        self.assertEqual(out[1]["content"].count("```tool_call"), 2)
        self.assertEqual(out[2]["role"], "user")
        self.assertEqual(out[2]["content"], "```tool_result read\nA\n```\n\n```tool_result read\nB\n```\n\n"
                         + bridge.RESULT_REMINDER)

    def test_reminder_only_after_the_newest_results(self):
        msgs = [{"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "read", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "A"},
                {"role": "assistant", "content": "Done."},
                {"role": "user", "content": "thanks"}]
        out = bridge.prepare_messages(msgs, FUNCTIONS)
        self.assertNotIn(bridge.RESULT_REMINDER, json.dumps(out))

    def test_markdown_result_gets_a_longer_fence(self):
        msgs = [{"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "function": {"name": "read", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "# x\n```py\nprint(1)\n```"}]
        out = bridge.prepare_messages(msgs, FUNCTIONS)
        self.assertTrue(out[-1]["content"].startswith("````tool_result read\n"))
        self.assertTrue(out[-1]["content"].endswith("\n````\n\n" + bridge.RESULT_REMINDER))

    def test_broken_history_arguments_are_refused(self):
        msgs = [{"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "read", "arguments": "{oops"}}]}]
        with self.assertRaises(ValueError):
            bridge.prepare_messages(msgs, FUNCTIONS)


class ParseReply(unittest.TestCase):
    def test_the_reply_gpt6_wrote_on_2026_11_30(self):
        reply = ('```tool_call\n{"name":"edit","arguments":{"path":"stats.py","oldString":"    return ordered[middle]",'
                 '"newString":"    if len(ordered) % 2 == 0:\\n        return (ordered[middle - 1] + ordered[middle]) / 2\\n'
                 '    return ordered[middle]"}}\n```\n\n```tool_call\n{"name":"shell","arguments":'
                 '{"command":"python -m pytest test_stats.py -q"}}\n```')
        prose, calls, problems = bridge.parse_reply(reply, FUNCTIONS)
        self.assertEqual(problems, [])
        self.assertEqual([c["name"] for c in calls], ["edit", "shell"])
        self.assertEqual(prose, "")

    def test_prose_around_calls_is_kept_apart(self):
        prose, calls, problems = bridge.parse_reply("Reading it.\n\n" + block({"name": "read", "arguments": {"path": "x"}}),
                                                    FUNCTIONS)
        self.assertEqual(prose, "Reading it.")
        self.assertEqual(len(calls), 1)

    def test_backticks_inside_a_string_do_not_end_the_block(self):
        args = {"path": "README.md", "oldString": "a", "newString": "```sh\nls\n```"}
        prose, calls, problems = bridge.parse_reply(block({"name": "edit", "arguments": args}) + "\nDone.", FUNCTIONS)
        self.assertEqual(problems, [])
        self.assertEqual(calls[0]["arguments"]["newString"], "```sh\nls\n```")
        self.assertEqual(prose, "Done.")

    def test_unknown_tool(self):
        _, calls, problems = bridge.parse_reply(block({"name": "bash", "arguments": {"command": "ls"}}), FUNCTIONS)
        self.assertEqual(calls, [])
        self.assertIn("no tool named 'bash'", problems[0])

    def test_missing_required_argument(self):
        _, calls, problems = bridge.parse_reply(block({"name": "edit", "arguments": {"path": "x", "oldString": "a"}}),
                                                FUNCTIONS)
        self.assertEqual(calls, [])
        self.assertIn("newString", problems[0])

    def test_unknown_argument_when_the_schema_forbids_it(self):
        _, _, problems = bridge.parse_reply(block({"name": "edit", "arguments": {
            "path": "x", "oldString": "a", "newString": "b", "file": "x"}}), FUNCTIONS)
        self.assertEqual(len(problems), 1)

    def test_bad_json_and_a_good_call_after_it(self):
        reply = "```tool_call\n{\"name\": \"read\", \"arguments\": {\"path\": }\n```\n\n" + block(
            {"name": "shell", "arguments": {"command": "ls"}})
        _, calls, problems = bridge.parse_reply(reply, FUNCTIONS)
        self.assertIn("not valid JSON", problems[0])
        self.assertEqual([c["name"] for c in calls], ["shell"])

    def test_parameters_instead_of_arguments_is_a_problem(self):
        _, calls, problems = bridge.parse_reply(block({"name": "read", "parameters": {"path": "x"}}), FUNCTIONS)
        self.assertEqual(calls, [])
        self.assertEqual(len(problems), 1)


class Gate(unittest.TestCase):
    def test_any_chunking_releases_only_the_text_before_the_opener(self):
        reply = "I will read it first.\n\n" + block({"name": "read", "arguments": {"path": "x"}})
        rng = random.Random(7)
        for _ in range(200):
            gate = bridge.ToolCallGate()
            out = []
            i = 0
            while i < len(reply):
                n = rng.randint(1, 15)
                out.append(gate.feed(reply[i:i + n]))
                i += n
            self.assertEqual("".join(out), "I will read it first.\n\n")
            self.assertTrue(gate.held.startswith("```tool_call"))

    def test_an_ordinary_code_fence_is_released(self):
        gate = bridge.ToolCallGate()
        out = gate.feed("```py\nx = 1\n") + gate.feed("```\n")
        self.assertEqual(out + gate.held, "```py\nx = 1\n```\n")
        self.assertFalse(gate.holding)


def fake_upstream(*replies):
    """Replace start_upstream: each call plays the next reply.

    A reply is a string (200, streamed in pieces) or (status, error_body).
    """
    calls = []
    script = list(replies)

    def start(payload):
        calls.append(payload)
        events = queue.Queue()
        reply = script.pop(0)
        if isinstance(reply, tuple):
            events.put(("status", reply[0], reply[1]))
            return events
        events.put(("status", 200, None))
        events.put(("reasoning", "Making it happen…\n"))
        for i in range(0, len(reply), 7):
            events.put(("text", reply[i:i + 7]))
        events.put(("done",))
        return events

    bridge.start_upstream = start
    return calls


def sse_events(text):
    """The chunks that carry choices; the usage chunk (choices: []) is left out."""
    chunks = [json.loads(e[len("data: "):]) for e in text.split("\n\n") if e.startswith("data: {")]
    return [c for c in chunks if c.get("choices")]


def usage_chunks(text):
    chunks = [json.loads(e[len("data: "):]) for e in text.split("\n\n") if e.startswith("data: {")]
    return [c["usage"] for c in chunks if "usage" in c]


class Http(unittest.TestCase):
    def setUp(self):
        self.original = bridge.start_upstream
        self.client = bridge.app.test_client()
        self.auth = {"Authorization": "Bearer test-token"}

    def tearDown(self):
        bridge.start_upstream = self.original

    def post(self, stream, tools=TOOLS, headers=None, acted=False):
        """acted: the history already holds a tool round trip, so this is not the first turn."""
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "fix it"}]
        if acted:
            messages += [
                {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"path": "a.py"}'}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "A"},
            ]
        body = {"model": "Gpt_6_Sol_Chat", "stream": stream, "tools": tools, "messages": messages}
        return self.client.post("/v1/chat/completions", json=body, headers=self.auth if headers is None else headers)

    def test_first_turn_advice_is_sent_back_and_comes_back_as_calls(self):
        advice = "Run these commands:\n\n```bash\ngit reflog\n```"
        sent = fake_upstream(advice, block({"name": "shell", "arguments": {"command": "git reflog"}}))
        text = self.post(True).get_data(as_text=True)
        self.assertEqual(len(sent), 2)
        self.assertIn("no tool_call block", sent[1]["messages"][-1]["content"])
        self.assertNotIn("git reflog\\n```", text.split('"tool_calls"')[0], "advice leaked before the repair")
        events = sse_events(text)
        self.assertEqual(events[-1]["choices"][0]["finish_reason"], "tool_calls")

    def test_first_turn_still_no_call_after_repairs_passes_the_text(self):
        sent = fake_upstream("Only an answer.", "Only an answer.", "Only an answer, really.")
        events = sse_events(self.post(True).get_data(as_text=True))
        self.assertEqual(len(sent), 3)
        self.assertEqual("".join(e["choices"][0]["delta"].get("content") or "" for e in events), "Only an answer, really.")
        self.assertEqual(events[-1]["choices"][0]["finish_reason"], "stop")

    def test_later_turn_handing_out_a_shell_block_is_repaired(self):
        advice = "Found it in c499730.\n\nMerge it:\n\n```bash\ngit merge c499730\n```"
        sent = fake_upstream(advice, block({"name": "shell", "arguments": {"command": "git merge c499730"}}))
        choice = self.post(False, acted=True).get_json()["choices"][0]
        self.assertEqual(len(sent), 2)
        self.assertEqual(choice["finish_reason"], "tool_calls")

    def test_streamed_later_turn_with_a_shell_block_is_held_and_repaired(self):
        advice = "Found it.\n\nMerge it:\n\n```bash\ngit cherry-pick c499730\n```"
        sent = fake_upstream(advice, block({"name": "shell", "arguments": {"command": "git cherry-pick c499730"}}))
        text = self.post(True, acted=True).get_data(as_text=True)
        self.assertEqual(len(sent), 2)
        self.assertNotIn("Merge it", text, "advice leaked before the check")
        self.assertEqual(sse_events(text)[-1]["choices"][0]["finish_reason"], "tool_calls")

    def test_final_answer_with_a_python_block_is_not_repaired(self):
        sent = fake_upstream("Fixed:\n\n```python\nreturn x\n```")
        self.post(False, acted=True)
        self.assertEqual(len(sent), 1)

    def test_later_turns_take_a_plain_answer_as_done(self):
        sent = fake_upstream("Done.")
        choice = self.post(False, acted=True).get_json()["choices"][0]
        self.assertEqual(len(sent), 1)
        self.assertEqual(choice["message"]["content"], "Done.")

    def test_no_token_is_401(self):
        fake_upstream("x")
        self.assertEqual(self.post(False, headers={}).status_code, 401)
        self.assertEqual(self.post(False, headers={"Authorization": "Bearer wrong"}).status_code, 401)

    def test_streamed_tool_call(self):
        sent = fake_upstream("Reading.\n" + block({"name": "read", "arguments": {"path": "stats.py"}}))
        resp = self.post(True)
        self.assertEqual(resp.status_code, 200)
        events = sse_events(resp.get_data(as_text=True))
        content = "".join(e["choices"][0]["delta"].get("content") or "" for e in events)
        self.assertEqual(content, "Reading.")
        calls = [e["choices"][0]["delta"]["tool_calls"] for e in events if "tool_calls" in e["choices"][0]["delta"]]
        self.assertEqual(calls[0][0]["function"]["name"], "read")
        self.assertEqual(json.loads(calls[0][0]["function"]["arguments"]), {"path": "stats.py"})
        self.assertEqual(events[-1]["choices"][0]["finish_reason"], "tool_calls")
        self.assertIn("Tool schemas", sent[0]["messages"][0]["content"])
        self.assertTrue(resp.get_data(as_text=True).strip().endswith("data: [DONE]"))

    def test_streamed_plain_answer(self):
        fake_upstream("The fix is in.")
        events = sse_events(self.post(True, acted=True).get_data(as_text=True))
        self.assertEqual("".join(e["choices"][0]["delta"].get("content") or "" for e in events), "The fix is in.")
        self.assertEqual(events[-1]["choices"][0]["finish_reason"], "stop")

    def test_usage_is_estimated_so_opencode_can_compact(self):
        sent = fake_upstream("x" * 400)
        text = self.post(True, acted=True).get_data(as_text=True)
        usage = usage_chunks(text)
        self.assertEqual(len(usage), 1)
        prompt_chars = sum(len(bridge.content_text(m["content"])) for m in sent[0]["messages"])
        self.assertEqual(usage[0]["prompt_tokens"], prompt_chars // 4)
        self.assertEqual(usage[0]["completion_tokens"], 100)
        self.assertLess(text.index('"usage"'), text.index("[DONE]"))
        fake_upstream(block({"name": "shell", "arguments": {"command": "ls"}}))
        self.assertGreater(self.post(False).get_json()["usage"]["prompt_tokens"], 0)

    def test_quota_429_passes_through_with_its_status(self):
        fake_upstream((429, {"error": {"type": "insufficient_quota", "message": "used up"}}))
        resp = self.post(True)
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.get_json()["error"]["type"], "insufficient_quota")

    def test_invalid_call_is_repaired_before_anything_is_sent(self):
        sent = fake_upstream(block({"name": "edit", "arguments": {"path": "x"}}),
                             block({"name": "edit", "arguments": {"path": "x", "oldString": "a", "newString": "b"}}))
        resp = self.post(False)
        self.assertEqual(resp.status_code, 200)
        message = resp.get_json()["choices"][0]["message"]
        self.assertEqual(message["tool_calls"][0]["function"]["name"], "edit")
        self.assertEqual(len(sent), 2)
        self.assertIn("could not run your last reply", sent[1]["messages"][-1]["content"])
        self.assertEqual(sent[1]["messages"][-2]["role"], "assistant")

    def test_still_invalid_after_repairs_fails_loud(self):
        bad = block({"name": "nope", "arguments": {}})
        sent = fake_upstream(bad, bad, bad)
        events = self.post(True).get_data(as_text=True)
        self.assertEqual(len(sent), 3)
        self.assertIn('"error"', events)
        self.assertNotIn("[DONE]", events)
        self.assertNotIn("tool_calls", events)

    def test_non_streamed_tool_call_shape(self):
        fake_upstream(block({"name": "shell", "arguments": {"command": "ls"}}))
        choice = self.post(False).get_json()["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertIsNone(choice["message"]["content"])
        self.assertTrue(choice["message"]["tool_calls"][0]["id"].startswith("call_"))

    def test_tool_choice_none_sends_no_tools(self):
        sent = fake_upstream("plain")
        body = {"model": "m", "tool_choice": "none", "tools": TOOLS, "messages": [{"role": "user", "content": "hi"}]}
        self.client.post("/v1/chat/completions", json=body, headers=self.auth)
        self.assertEqual(sent[0]["messages"], [{"role": "user", "content": "hi"}])


if __name__ == "__main__":
    unittest.main()
