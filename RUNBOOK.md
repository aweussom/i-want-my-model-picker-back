# Runbook: aider and OpenCode on Copilot

How I run aider against a Copilot work account through the API in `api/`. The API drives a signed-in browser and passes each request to Copilot as a new chat. Aider sees an OpenAI-compatible endpoint and does not know the difference.

Measured 2026-11-25 on the work tenant, one run each:

- Small multi-turn task with a hidden test file: 16 of 16 checks in 2 turns, 50 s on `Gpt_5_6_Reasoning`, 55 s on `Gpt_62_Sol_Reasoning`.
- A real fix in another repo, 64k character prompt: 1 turn, 70 s, its checks passed.

I measured this on 2026-11-27 with the bench below, one run on `Gpt_62_Sol_Reasoning`: 7 of 7 stages, 38 of 38 checks, 5 minutes, 7 requests, 15 Copilot chats, no failed SEARCH blocks, no retries. The prompt grew from 12k to 35k characters over the 7 turns. Before the driver read the raw stream, the same bench broke at stage 4. See `[word]:` in [docs/FINDINGS.md](docs/FINDINGS.md).

## The bench

`bench/aider-long/` is a 7-turn aider session with hidden tests. The task is a small log query tool, `logq.py`, one step per turn: from parsing a line to a CLI with gzip input and JSON output. Each turn is one aider call with `--message-file` and `--restore-chat-history`, so the history grows like a real session. `--auto-test` runs the hidden tests for the steps so far and feeds failures back. The model sees the test output, never the test files. The reference solution in `reference/` passes all 38 checks.

With the API running:

```powershell
python bench/aider-long/run.py --model Gpt_6_Sol_Chat
```

It checks `/health` and `/v1/models` first and refuses a model without an entry in `api/aider.model.metadata.json`. Each run gets a fresh git repo under `%TEMP%\aider-long\`. Per stage it writes time, main-model requests, Copilot chats, SEARCH blocks that did not match, whether aider hit its 3-retry cap, and the test result to `bench/aider-long/results.jsonl`, which is gitignored. Chats minus requests is one commit message per commit, plus any history summaries. Prompt sizes per request are in the server log.

A run uses at least 14 Copilot chats.

Measured 2026-11-30, 6 runs, alternating models:

| model | runs | stages green | tests | time per run |
|---|---|---|---|---|
| `Gpt_62_Sol_Reasoning` | 3 | 7, 7, 6 | 38, 38, 33 of 38 | 317, 283, 237 s |
| `Gpt_6_Sol_Chat` | 3 | 7, 7, 7 | 38 of 38 each | 312, 238, 246 s |

No failed SEARCH blocks in any run. The one failure was not the model: stage 7 of the third GPT-6.2 run got Copilot's daily quota notice back as the answer (FINDINGS.md, "Model quotas").

GPT-6.2 allows about 40 chats a day and 75 a week, which is under three bench runs. Use GPT-6 for bench runs; it has no meter.

## Start

Sign in once per profile (`npm run signin`, see [api/README.md](api/README.md)). Then, from `api/`:

```powershell
$env:COPILOT_HISTORY = 'full'
npm run serve
```

`COPILOT_HISTORY=full` is required for aider. Without it the API sends only the last user message, and aider's system prompt and file contents never reach the model. With it, every request is flattened into one prompt and sent as a new, empty chat.

Check it is up and which menu it read:

```powershell
curl.exe -s http://127.0.0.1:8791/health
curl.exe -s http://127.0.0.1:8791/v1/models
```

`menuFrom` in `/health` says `page <time>` when the model menu was read from the page on this start, `cache <time>` when it fell back to an earlier read.

In the repo you want to work in:

```powershell
$env:OPENAI_API_KEY = 'unused-local'
aider --model openai/Gpt_6_Sol_Chat --weak-model openai/Gpt_6_Sol_Chat `
  --openai-api-base http://127.0.0.1:8791/v1 `
  --model-metadata-file <path to this repo>\api\aider.model.metadata.json `
  --max-chat-history-tokens 8192 `
  --edit-format diff --commit-language english
```

GPT-6 because it has no quota meter; GPT-6.2 runs out after about 40 chats a day, and the weak model's commit messages count. Ask for `Gpt_62_Sol_Reasoning` by name when a task needs it.

Add `--test-cmd "<your tests>" --auto-test` and aider feeds failures back to the model until they pass.

## Why the flags

- `--model-metadata-file`: aider does not know the tone names. Without a context size it sets its history limit to 1024 tokens, and after nearly every turn it asks the weak model for a summary. With `--message` the process has exited by the time the answer arrives (aider issue #3700), so each one is a Copilot chat thrown away. The file says 30000 input tokens, from the 128k character composer limit at about 4 characters per token. The 16000 output tokens is a guess.
- `--max-chat-history-tokens 8192`: keeps the flattened prompt well under that limit.
- `--edit-format diff`: SEARCH/REPLACE blocks. Worked on every run.
- `--commit-language english`: without it the commit messages came back in Norwegian.

## Models

The model name aider sends must be in the menu Copilot shows this account, as listed by `/v1/models`. Anything else gets a 400 with the list. It no longer falls back to the default. A model marked `gated` (Claude on the work tenant) needs a tenant policy the script cannot check, and it is refused with `model_gated`.

When the menu changes, use the new name from `/v1/models` in `--model` and add an entry for it to `api/aider.model.metadata.json`.

## Limits and known trouble

- The composer takes at most 128,000 characters. Larger prompts get a 400 `context_length_exceeded`. Drop files from the aider chat.
- Copilot HTML-escapes tag-like text on the way in (`<b>` arrives as `&lt;b&gt;`). The API's preamble tells the model to write real brackets. That fixed it in four of four quote checks, a small sample.
- Every request leaves a chat in the account's Copilot history. The server logs each one's id to `api/.api-chats.jsonl`. To delete them, stop the server and run `node src/cleanup-tests.js --api-chats --dry-run` from `api/`, then again without `--dry-run`. Copilot titles these chats itself, so the tool goes by id, not title.
- Aider shows 0 tokens sent and received. The API reports no usage.
- After a crash or `taskkill /T`, a headless Chrome can keep holding the profile and the next start fails with "No usable browser". Find it and stop it:

  ```powershell
  Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" |
    Where-Object { $_.CommandLine -match 'i-want-my-model-picker-back' } |
    ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate }
  ```

- A running server keeps the code it started with. After pulling, restart it. A server started before 6.2 support answered with GPT-5.6 while aider asked for 6.2. It would now refuse the name, but restart anyway.

## OpenCode through the bridge

M365 Copilot has no tool calling. `bridge/bridge.py` sits in front of the API and fakes it: the tools from the request go into the prompt as a reply format, the model answers with fenced `tool_call` blocks of JSON, and the bridge hands them to OpenCode as ordinary `tool_calls`. Each call is checked against the tool's JSON schema. A reply with a broken call goes back to the model with the errors listed, at most twice. Then the request fails with an error. It does not run half a reply.

I measured this 2026-12-01, one run, OpenCode v2.4.3 on `Gpt_6_Sol_Chat`. The task: a one-function bug with its unittest. OpenCode read the file, found the test, read it, edited the function, ran the tests (2 of 2 passed) and wrote a short summary. 5 turns, 3 minutes. One small task. Not a measure of anything bigger.

Start the API as above, with `COPILOT_HISTORY=full`. The bridge checks `/health` and refuses to start in any other mode. Then, from `bridge/`:

```powershell
$env:BRIDGE_TOKEN = '<some random string>'
uv run bridge.py
```

It listens on `127.0.0.1:8792`, loopback only, and answers 401 without the token. The token matters here, not for aider: the bridge hands out shell commands that OpenCode runs on this machine.

`opencode.jsonc` in the project:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "providers": {
    "m365": {
      "name": "M365 Copilot via bridge",
      "env": ["BRIDGE_TOKEN"],
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": { "baseURL": "http://127.0.0.1:8792/v1" },
      "models": { "Gpt_6_Sol_Chat": { "name": "GPT-6 (M365 Copilot)" } }
    }
  }
}
```

Then, in the same shell, so OpenCode sees `BRIDGE_TOKEN`:

```powershell
opencode run -m m365/Gpt_6_Sol_Chat "<task>"
```

Things to know:

- Every request is a new Copilot chat with the whole history in it, same as for aider. A task with many tool round trips grows the prompt every turn. OpenCode's system prompt and tool schemas alone are about 45k of the 128k characters. Resuming the Copilot chat instead is in TODO.md.
- Told it had tools, GPT-6 answered that it could not access the workspace. Told its reply is parsed by a program, it wrote the calls. The bridge uses the second wording. After tool results it still slid back to "the repository is not accessible" in 3 of 4 tries. A line after the results saying to continue in the reply format fixed it in 3 of 3. Small samples.
- Fenced JSON, not XML tags: Copilot HTML-escapes tags on the way in.
- `BRIDGE_DUMP=<dir>` writes every prompt and reply the bridge sends and gets. The prompts contain OpenCode's system prompt, including your global `CLAUDE.md` and skill list if you have them. Keep that directory out of any repo.
- Tests: `uv run python -m unittest discover -s tests` from `bridge/`. They use a fake API, no browser.
