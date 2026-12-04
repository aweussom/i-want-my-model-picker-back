# TODO

Open work. Approaches already tried and rejected are in [TODONT.md](TODONT.md);
read that before proposing anything structural.

- **Confirm the Turnstile wall on the free consumer surface is permanent.** One
  afternoon's evidence only. If it is a rollout rather than a policy, the free
  account becomes the right place to develop against — no work tenant, no audit
  log — and the README's Security section should say so outright rather than
  hedging. Re-test with `probe_tone.py --await-human` and a human at the keyboard.

- **The picker path is gone, before the Turnstile question was settled.** On
  2026-11-04 the API (`api/src/driver.js`) switched to forcing `tone` through the
  injected userscript and stopped clicking the menu, against the earlier note here
  to wait. On the work tenant that is observed fine: two live turns, no challenge,
  the tone confirmed on the wire. On a surface that challenges every send, clicking
  was the only thing that proved a human was present, and that argument still
  stands there. Settle it on the free surface before recommending the API for it.

- **`diff_frames.py` draws a wrong conclusion on identical captures.** When two
  captures match it prints "Model selection is NOT carried in the chat
  invocation. Look for a separate settings call" — which is the right hint when
  comparing two *different* picker settings, and actively misleading when
  comparing a picker-selected turn against a force-injected one, where identical
  is the desired result. Guard the message on whether the two inputs were meant
  to differ.

- **Test multiple images.** `set_input_files` accepts a list and the upload
  waiter loops once per file, but `flux_v3_gptv_enable_upload_multi_image_in_turn_wo_ch`
  suggests the app may batch several files into one `UploadFile` call. If it
  does, the per-file wait mis-counts: it would consume one settle signal and
  then sit for 90s waiting for a second that never arrives. Verify before
  claiming multi-image support anywhere.

- Untested: whether any of this applies to the consumer product at
  `copilot.microsoft.com`. It is a different backend, so `tone` may not exist
  there at all. That is a separate investigation, and possibly a better one to
  publish from.

- **`cleanup-tests.js --api-chats` deletes only some chats.** 2026-11-27: 11 of
  36 on the first pass, 2 of 25 on the second. The others report "still listed
  after delete". Not looked into.

- **Quotas.** GPT-6.2 Sol stops after about 40 chats a day, 75 a week [OBSERVED 2026-11-30, FINDINGS.md "Model quotas"]. Don't know when the daily meter resets, or if GPT-6 really has no limit or just no meter in the frame. Log `metering` per turn for a few days and compare.

- **Determine the best model, with a loud fallback.** The API default is pinned to `Gpt_6_Sol_Chat` since 2026-11-30, because the newest GPT is rationed. Better: default to the newest model that has no meter in `throttling.metering`. Not only GPT: `highestGptTone()` looks at `Gpt_*` ids only, and a Microsoft MAI model showing up in the menu would be missed. Meter names (`GPT62SolQueryDaily`) do not map to tone ids (`Gpt_62_Sol_Reasoning`) by rule, so it needs a table in `driver.js` and a test that fails when a menu tone has no entry. When the choice cannot be made from data, before the first turn or with an unmapped tone, fall back to the pin and log a warning every time. Never fall back silently.

- **Resume the Copilot chat.** The bridge and aider both send the whole history as a new chat on every request. OpenCode's system prompt and tool schemas are about 45k characters before any history, so a task with many tool round trips runs into the 128k composer limit. Each turn also leaves another chat behind. Better: keep the chat open, match the incoming history against what was already sent, and send only the new tool results. ../cuckoos-nest does this for GitHub Copilot (`find_conversation` in bridge.py: fresh, resume, continue, and a lossy fallback when nothing matches). What it learned that applies here: matching on exact history is too strict, side requests (titles, summaries) ride on the main history and must not move it, and a conversation with a turn still running must be skipped. Unknown for M365: does a reopened chat keep the format instructions from the first message? Does the tone stick? A note in `api/src/driver.js` says a reopened thread came back on the tone of its last send, once.

- **Terminal-Bench subset through the bridge.** The same 20 tasks as ../cloud-and-local-coding-harness (`harbor-subset.txt` there): Terminal-Bench 2.1, Harbor 0.27.0, OpenCode as harness, pointed at the bridge through `host.docker.internal`. One smoke run so far: fix-git, reward 1.0 [OBSERVED 2026-12-02]. Use `--agent-timeout-multiplier 4` or more. About 5 of 6 agent turns needed one repair turn, so each turn costs two Copilot chats and twice the time. First pull of a task image took 30 minutes. Fix the chat cleanup first: each task leaves dozens of chats. Needs a runner script under `bench/harbor/`; the job file holds the bridge token and stays out of the repo.

- `api/src/driver.js` has no cancel path into the browser. `/v1/cancel` sets a flag that
  stops the generator, but Copilot keeps generating in the page. Wire it to the
  stop button.

- Conversation reset: the UI's "new chat" button clears its own history but the
  browser keeps the same Copilot thread. Either reload on an empty history or
  expose an explicit endpoint.

- **Attachments as the instruction channel for a coding harness.** Results so
  far in docs/FINDINGS.md, "Text attachments and OneDrive files" [OBSERVED
  2026-11-29, by hand]: uploads up to 1M characters are searched correctly,
  instructions in a file are followed only when the typed prompt vouches for
  it, and OneDrive is out (the sync client sat on an edit for 30+ minutes).
  Open:
  1. Twenty rules in varied wording: 19 of 20 followed, Tromsø came back as
     "Troms" [OBSERVED 2026-11-30, GPT-6]. The filler is one template, so a
     script finds the odd lines; not proof the model read the file. Find out
     where the ø goes. Not needed for OpenCode: its prompt is ~43k characters
     and fits the composer (FINDINGS.md, "OpenCode's prompt, sent as text").
  2. Text-file upload in `api/src/driver.js`. Images go through Copilot's own
     file input; a `.txt` probably goes the same way with another `scenario`.
     Build only if 1 passes.
  Keep the tool-call format in typed text whatever the result; that is what the
  bridge parses. Prefer OpenCode as the target: its prompts are config
  [INFERRED, not checked for the current version].

- Non-image file uploads. `cwc_fileupload_odb` and `add_filestore_filetype` are
  in `optionsSets`, and `UploadFile` takes a `scenario` field that was
  `UploadImage` for pictures. Something else presumably goes there.

- Testing against a real account leaves litter. `src/cleanup-tests.js` deletes it
  (`--dry-run` first). Deletion goes through the sidebar overflow menu, whose items
  are localised: "Gi nytt navn", "Legg til i notatblokk", "Slett". Prefer a
  throwaway prompt you can recognise later over "hi".

- What does the server do with a named tone the account does not have? The API
  no longer discovers per-account tones, so a free consumer account (generic
  modes only, per TODONT.md) gets asked for `Gpt_5_6_Reasoning` too. A bogus tone
  is refused with `NotFound` on the tenant (probe_tone.py, 2026-09-15), so a
  refusal is likely, but a silent downgrade would not be visible. Needs the
  Turnstile question above answered first.

- `run_probe.py` selects by menu label and has not been rerun since the
  "GPT-5.6 Sol" rename of 2026-11-04.

- The default is the bottom entry of the GPT submenu. If Microsoft adds a cheaper
  model last, it becomes the default without an error. A log line when the
  default is not in TONES would at least show it.
