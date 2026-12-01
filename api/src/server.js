'use strict';
/**
 * OpenAI-compatible endpoint and static UI, on Node's built-in http.
 *
 * No Express: three routes and a static directory do not justify a dependency.
 *
 * The test UI at / is the repo root's static/ and templates/, inherited from
 * the archived Python version. It talks fetch + SSE to /v1/chat/completions
 * like any other client.
 *
 * The `model` parameter maps onto `tone`. Microsoft's official Copilot Chat API
 * has no model parameter at all.
 */

const http = require('node:http');
const fsp = require('node:fs/promises');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { TONES, DEFAULT_TONE } = require('./driver.js');

// Reported by /health so a bug report from another machine can name its build.
const VERSION = (() => {
  try { return require('../package.json').version; } catch { return 'unknown'; }
})();

// The repo root, two levels up from api/src.
const WEB_ROOT = path.join(__dirname, '..', '..');

// Every chat a full-history request creates, one JSON line each, so
// `node src/cleanup-tests.js --api-chats` can delete them by id. Titles cannot be
// matched: Copilot writes its own ("Implement Duration String Parsing"), and they
// sit between the account owner's real chats [OBSERVED 2026-11-25].
const API_CHATS_LEDGER = path.join(__dirname, '..', '.api-chats.jsonl');

let lastRecordedChatId = null;
function recordApiChat(driver, tone) {
  const id = driver.currentConversationId();
  if (!id) {
    console.log('[server] WARNING: no conversation id after the answer; this chat is not in the ledger and cleanup will miss it');
    return;
  }
  if (id === lastRecordedChatId) {
    // A fresh turn that failed before Copilot made a chat leaves the driver on
    // the previous one (seen 2026-11-27 after the browser died): nothing new to record.
    console.log(`[server] conversation id ${id} is the one already recorded; this turn made no new chat`);
    return;
  }
  lastRecordedChatId = id;
  const line = JSON.stringify({ id, tone, at: new Date().toISOString() });
  try {
    fs.appendFileSync(API_CHATS_LEDGER, line + '\n');
    console.log(`[server] recorded chat ${id} in ${path.basename(API_CHATS_LEDGER)} for cleanup`);
  } catch (e) {
    console.log(`[server] ERROR: could not record chat ${id} in ${API_CHATS_LEDGER}: ${e.message}`);
  }
}

const INDEX_HTML = path.join(WEB_ROOT, 'templates', 'index.html');
const STATIC_DIR = path.join(WEB_ROOT, 'static');

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
};

/**
 * Map an OpenAI `model` value onto a tone.
 *
 * `fallback` is the driver's default (newest GPT in TONES), used only when the
 * request names no model. An unknown name returns null and the handler answers
 * 400: falling back silently once gave aider GPT-5.6 answers while it reported
 * Gpt_62_Sol_Reasoning, because the server predated that tone [OBSERVED 2026-11-25].
 *
 * `menu` is the tenant's live model menu (driver.menu: [{id, title, gated, ...}]),
 * or null when the userscript could not read it. When it is known it alone
 * decides: a TONES entry that left the menu is refused, a menu id TONES has never
 * heard of is accepted, and the menu title works as an alias. Whether a gated
 * item may be sent is the handler's call, not this function's.
 */
function resolveTone(requested, fallback = DEFAULT_TONE, menu = null) {
  if (!requested) return fallback;
  // Accept the menu label too, and ignore any "@suffix" the UI appends.
  const bare = String(requested).split('@')[0].trim().toLowerCase();

  if (menu) {
    for (const item of menu) {
      if (bare === item.id.toLowerCase()) return item.id;
      if (item.title && bare === item.title.toLowerCase()) return item.id;
    }
  }

  let tone = null;
  for (const [id, meta] of Object.entries(TONES)) {
    if (bare === id.toLowerCase()) { tone = id; break; }
    if ((meta.labels || []).some((l) => bare === l.toLowerCase())) { tone = id; break; }
  }
  if (!tone) return null;

  if (menu && !menu.some((item) => item.id === tone)) return null;
  return tone;
}

/**
 * The model names a 400 should offer: the menu when known, else TONES.
 * `menuFrom` is driver.menuFrom, "page <iso>" or "cache <iso>"; the iso is when
 * the menu was read, so a cache value can be days old. Passed on as-is.
 */
function knownModels(menu, menuFrom = null) {
  if (menu) return { names: menu.map((item) => item.id), from: `the menu (${menuFrom || 'source not reported'})` };
  return { names: Object.keys(TONES), from: 'TONES in driver.js (menu not read)' };
}

function lastUserMessage(body) {
  const messages = body.messages || [];
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role !== 'user') continue;
    if (typeof m.content === 'string') return m.content;
    if (Array.isArray(m.content)) {
      return m.content.filter((p) => p && p.type === 'text').map((p) => p.text || '')
        .filter(Boolean).join('\n');
    }
  }
  return '';
}

// The composer greys out Send above 128,000 characters [OBSERVED 2026-11-25,
// probe-limits.js, work tenant]. A 119,980-character prompt came back with
// all three needles (start, middle, end), so the model reads all of it.
const COMPOSER_MAX_CHARS = 128000;

function messageText(m) {
  if (typeof m.content === 'string') return m.content;
  if (Array.isArray(m.content)) {
    return m.content.filter((p) => p && p.type === 'text').map((p) => p.text || '')
      .filter(Boolean).join('\n');
  }
  return '';
}

/**
 * The whole conversation as one prompt, for COPILOT_HISTORY=full.
 *
 * Copilot keeps history server-side and only takes one message at a time; an
 * agent like aider resends system prompt, files and history on every request
 * and expects them all to count. So each request becomes a new chat holding a
 * transcript, and the model is told to write only the next assistant turn.
 */
function flattenMessages(body) {
  const messages = body.messages || [];
  const parts = [
    'You are serving as the model behind an API. The transcript below is the whole ' +
    'conversation so far. Follow the SYSTEM instructions exactly and write only the ' +
    'next ASSISTANT message: no preamble, no citations, no web search, no commentary ' +
    'about this format.',
    // Copilot HTML-escapes tag-like text in the prompt: "(?P<hours>" reached the
    // model as "(?P&lt;hours&gt;" while its own output kept real brackets
    // [OBSERVED 2026-11-25, escape probe]. aider's SEARCH blocks then copied the
    // escaped form and failed to match. The escaping cannot be turned off from
    // here, so the model is told how to read it.
    'Transport note: this transcript passed through a filter that HTML-escapes ' +
    'tag-like text. Wherever you see &lt; or &gt; in the transcript, the original ' +
    'file has < or >. When you quote or edit existing code, write the real < and > ' +
    'characters, never &lt; or &gt;.',
  ];
  for (const m of messages) {
    const text = messageText(m);
    if (!text) continue;
    parts.push(`===== ${String(m.role || 'user').toUpperCase()} =====\n${text}`);
  }
  parts.push('===== ASSISTANT =====');
  return parts.join('\n\n');
}

function extractImages(body) {
  const messages = body.messages || [];
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role !== 'user') continue;
    if (!Array.isArray(m.content)) return { uris: [], skippedRemote: 0 };
    const uris = [];
    let skippedRemote = 0;
    for (const part of m.content) {
      if (!part || part.type !== 'image_url') continue;
      const url = (part.image_url || {}).url || '';
      // Remote URLs are skipped, not fetched: the proxy makes no outbound
      // requests on a caller's behalf.
      if (url.startsWith('data:')) uris.push(url);
      else if (url) skippedRemote++;
    }
    return { uris, skippedRemote };
  }
  return { uris: [], skippedRemote: 0 };
}

function sseChunk(delta, model, { done = false, reasoning = false } = {}) {
  const d = done ? {} : reasoning ? { reasoning_content: delta } : { content: delta };
  const chunk = {
    id: `chatcmpl-${crypto.randomBytes(6).toString('hex')}`,
    object: 'chat.completion.chunk',
    created: Math.floor(Date.now() / 1000),
    model,
    choices: [{ index: 0, delta: d, finish_reason: done ? 'stop' : null }],
  };
  return `data: ${JSON.stringify(chunk)}\n\n` + (done ? 'data: [DONE]\n\n' : '');
}

// Mid-stream failure, after the 200 has gone out. No [DONE] follows. aider's
// litellm raises APIConnectionError with the message on it; a failure before
// any output (the 502) raises BadGatewayError [OBSERVED 2026-11-29, fake
// driver, litellm from aider 0.86.2].
function sseError(message) {
  return `data: ${JSON.stringify({ error: { message, type: 'upstream_error' } })}\n\n`;
}

const json = (res, code, obj) => {
  const body = JSON.stringify(obj);
  res.writeHead(code, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) });
  res.end(body);
};

const readBody = (req) => new Promise((resolve, reject) => {
  const parts = [];
  req.on('data', (c) => parts.push(c));
  req.on('end', () => {
    try { resolve(JSON.parse(Buffer.concat(parts).toString('utf8') || '{}')); }
    catch (e) { reject(e); }
  });
  req.on('error', reject);
});

async function serveStatic(res, filePath) {
  try {
    const data = await fsp.readFile(filePath);
    res.writeHead(200, { 'Content-Type': MIME[path.extname(filePath)] || 'application/octet-stream' });
    res.end(data);
  } catch {
    res.writeHead(404).end('not found');
  }
}

// After Copilot says a model's quota is used up, refuse that model here for a
// while instead of asking again. litellm retries a 429 with backoff, and every
// retry in full-history mode opens a new Copilot chat that gets the same answer.
// The real reset time is not known ("available again tomorrow"), so this only
// absorbs retries; after it lapses one request goes through and finds out.
const QUOTA_HOLD_MS = 10 * 60 * 1000;

function createServer(driver) {
  const quotaExhaustedAt = new Map();   // tone -> { at: ms, message }
  return http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    const route = url.pathname;

    if (route === '/' || route === '/index.html') return serveStatic(res, INDEX_HTML);

    if (route.startsWith('/static/')) {
      // Contain path traversal to the static directory.
      const target = path.join(STATIC_DIR, route.slice('/static/'.length));
      if (!path.resolve(target).startsWith(path.resolve(STATIC_DIR))) {
        return void res.writeHead(403).end('nope');
      }
      return serveStatic(res, target);
    }

    if (route === '/health') {
      // Enough to diagnose a report from a machine you cannot inspect: which
      // build is running, which browser it drove, whether the sandbox is on, and
      // what licence the account actually has. Deliberately excludes the tenant
      // id and user object id, which the Chathub URL also carries.
      const socket = driver && driver.socketUrl;
      const licence = socket && /[?&]licenseType=([^&]*)/i.exec(socket);
      const agent = socket && /[?&]agent=([^&]*)/i.exec(socket);
      return json(res, 200, {
        status: driver && driver.ready ? 'ready' : 'loading',
        version: VERSION,
        tone: driver ? driver.currentTone : null,
        defaultTone: driver ? driver.defaultTone : null,
        availableTones: driver ? driver.availableTones : null,
        menuFrom: driver ? (driver.menuFrom || null) : null,
        browser: driver ? driver.usingChannel : null,
        headless: driver ? driver.headless : null,
        conversationId: driver ? driver.currentConversationId() : null,
        sandbox: driver ? driver.sandboxEnabled : null,
        chathub: Boolean(socket),
        licenseType: licence ? decodeURIComponent(licence[1]) : null,
        agent: agent ? decodeURIComponent(agent[1]) : null,
        metering: driver ? (driver.metering || null) : null,
        lastTurn: driver ? (driver.lastTurn || null) : null,
        // The tool bridge sends the whole history on every request and refuses
        // to start unless this says "full".
        history: process.env.COPILOT_HISTORY === 'full' ? 'full' : 'last-message',
      });
    }

    if (route === '/v1/models') {
      // Default first: the UI populates its dropdown in this order and the
      // browser selects option zero, so ordering *is* the default selection.
      // Same list the 400 offers, so every id listed here is one resolveTone()
      // matches: the live menu when the userscript read it, every TONES entry when
      // it did not. Gated items are listed, flagged, and refused on use.
      const preferred = (driver && driver.defaultTone) || DEFAULT_TONE;
      const menu = (driver && driver.menu) || null;
      const ids = knownModels(menu).names
        .sort((a, b) => (a === preferred ? -1 : b === preferred ? 1 : 0));
      return json(res, 200, {
        object: 'list',
        data: ids.map((id) => {
          const menuItem = menu ? menu.find((item) => item.id === id) : null;
          return {
            id,
            object: 'model',
            owned_by: TONES[id] ? TONES[id].ownedBy : 'unknown (live menu id, not in TONES)',
            description: menuItem ? menuItem.title : TONES[id].title,
            gated: Boolean(menuItem && menuItem.gated),
          };
        }),
      });
    }

    if (route === '/v1/conversations' && req.method === 'GET') {
      try {
        return json(res, 200, { data: await driver.listConversations() });
      } catch (e) {
        return json(res, 502, { error: { message: e.message } });
      }
    }

    if (route === '/v1/conversations/open' && req.method === 'POST') {
      // Reopening restores the thread server-side, and with it the tone it was
      // using -- tone is a property of the conversation, not of the session.
      let body = {};
      try { body = await readBody(req); } catch { /* validated below */ }
      if (!body.id) return json(res, 400, { error: { message: 'id required' } });
      try {
        return json(res, 200, await driver.openConversation(body.id, { tone: body.tone }));
      } catch (e) {
        return json(res, 502, { error: { message: e.message } });
      }
    }

    if (route === '/v1/browser' && req.method === 'POST') {
      // Show or hide the Playwright browser. Relaunching is the only way to
      // change headless, so this starts a new Copilot conversation -- said out
      // loud in the response rather than left as a surprise.
      let body = {};
      try { body = await readBody(req); } catch { /* default to hide */ }
      try {
        const result = await driver.setVisible(Boolean(body.visible));
        return json(res, 200, {
          ...result,
          note: result.changed
            ? 'browser relaunched; this started a new Copilot conversation'
            : 'already in that state',
        });
      } catch (e) {
        return json(res, 502, { error: { message: e.message } });
      }
    }

    if (route === '/v1/cancel' && req.method === 'POST') {
      return json(res, 200, { cancelled: false, note: 'not wired to the browser yet' });
    }

    if (route === '/v1/chat/completions' && req.method === 'POST') {
      let body;
      try { body = await readBody(req); }
      catch { return json(res, 400, { error: { message: 'bad json' } }); }

      const fullHistory = process.env.COPILOT_HISTORY === 'full';
      const prompt = fullHistory ? flattenMessages(body) : lastUserMessage(body);
      if (!lastUserMessage(body)) return json(res, 400, { error: { message: 'no user message' } });
      if (prompt.length > COMPOSER_MAX_CHARS) {
        console.log(`[server] refusing: prompt is ${prompt.length} characters, composer takes ${COMPOSER_MAX_CHARS}`);
        return json(res, 400, { error: {
          message: `prompt is ${prompt.length} characters; the Copilot composer takes at most ${COMPOSER_MAX_CHARS}. Drop files from the chat.`,
          type: 'context_length_exceeded',
        } });
      }
      console.log(`[server] ${fullHistory ? 'full-history' : 'last-message'} prompt, ${prompt.length} characters, ${(body.messages || []).length} messages in the request`);
      const promptOptions = { fresh: fullHistory };

      const menu = (driver && driver.menu) || null;
      const tone = resolveTone(body.model, (driver && driver.defaultTone) || DEFAULT_TONE, menu);
      if (!tone) {
        const { names, from } = knownModels(menu, driver && driver.menuFrom);
        const known = names.join(', ');
        console.log(`[server] refusing: model ${JSON.stringify(body.model)} is not offered (known from ${from}: ${known})`);
        return json(res, 400, { error: {
          message: `unknown model ${JSON.stringify(body.model)}. Known from ${from}: ${known}. Omit "model" for the default.`,
          type: 'invalid_request_error',
          code: 'model_not_found',
        } });
      }
      // A gated item carries a tenant policy check the userscript cannot evaluate.
      // On the work tenant that policy disables Claude_* [OBSERVED 2026-11-25, by
      // the menu-data-tone session]; sending it anyway would fail late inside
      // Copilot, or come back from some other model.
      const menuItem = menu ? menu.find((item) => item.id === tone) : null;
      if (menuItem && menuItem.gated) {
        console.log(`[server] refusing: model ${tone} is gated by tenant policy in the menu`);
        return json(res, 400, { error: {
          message: `model ${tone} is gated by tenant policy; the userscript cannot confirm it is enabled for this account, so it is not sent.`,
          type: 'invalid_request_error',
          code: 'model_gated',
        } });
      }
      const exhausted = quotaExhaustedAt.get(tone);
      if (exhausted && Date.now() - exhausted.at < QUOTA_HOLD_MS) {
        console.log(`[server] refusing: ${tone} quota exhausted ${Math.round((Date.now() - exhausted.at) / 1000)}s ago, not asking Copilot again yet`);
        return json(res, 429, { error: {
          message: `${exhausted.message} (cached; pick another model or wait)`,
          type: 'insufficient_quota',
          code: 'model_quota_exhausted',
        } });
      }
      const { uris, skippedRemote } = extractImages(body);
      const notice = skippedRemote
        ? `[note: skipped ${skippedRemote} remote image URL(s); attach as a base64 data: URI instead]\n`
        : '';

      if (body.stream) {
        // The 200 goes out with the first event, not before. A turn that fails
        // before Copilot said anything then answers 502 like the non-streamed
        // path. Writing the error into the content, as this did until
        // 2026-11-29, handed it to aider as model output with a 200.
        const sseHeaders = {
          'Content-Type': 'text/event-stream',
          'Cache-Control': 'no-cache',
          Connection: 'keep-alive',
          'X-Device': tone,
        };
        // Reasoning lines are held back until the first answer text. Copilot
        // sends a progress line ("Making it happen…") before nearly every
        // answer, including the quota refusal, so writing it at once committed
        // the 200 before the failure was known [observed 2026-11-30].
        const heldReasoning = [];
        try {
          for await (const ev of driver.prompt(prompt, { tone, images: uris, ...promptOptions })) {
            if (!res.headersSent && ev.kind === 'reasoning') {
              heldReasoning.push(ev.value);
              continue;
            }
            if (!res.headersSent) {
              res.writeHead(200, sseHeaders);
              if (notice) res.write(sseChunk(notice, tone, { reasoning: true }));
              for (const line of heldReasoning) res.write(sseChunk(line, tone, { reasoning: true }));
            }
            res.write(sseChunk(ev.value, tone, { reasoning: ev.kind === 'reasoning' }));
          }
        } catch (e) {
          if (promptOptions.fresh) recordApiChat(driver, tone);
          if (e.code === 'ModelQuotaExhausted') quotaExhaustedAt.set(tone, { at: Date.now(), message: e.message });
          if (!res.headersSent && e.code === 'ModelQuotaExhausted') {
            console.log(`[server] ERROR: ${tone} quota exhausted, answering 429: ${e.message}`);
            return json(res, 429, { error: { message: e.message, type: 'insufficient_quota', code: 'model_quota_exhausted' } });
          }
          if (!res.headersSent) {
            console.log(`[server] ERROR: streamed turn failed before any output, answering 502: ${e.message}`);
            return json(res, 502, { error: { message: e.message, type: 'upstream_error' } });
          }
          // Too late for a status. An error event with no [DONE] after it is
          // what the OpenAI SDKs raise on, so the client sees a failure.
          console.log(`[server] ERROR: streamed turn failed after output started, ending with an error event: ${e.message}`);
          res.write(sseError(e.message));
          return void res.end();
        }
        if (!res.headersSent) {
          res.writeHead(200, sseHeaders);
          if (notice) res.write(sseChunk(notice, tone, { reasoning: true }));
          for (const line of heldReasoning) res.write(sseChunk(line, tone, { reasoning: true }));
        }
        if (promptOptions.fresh) recordApiChat(driver, tone);
        res.write(sseChunk('', tone, { done: true }));
        return void res.end();
      }

      try {
        let text = '';
        for await (const ev of driver.prompt(prompt, { tone, images: uris, ...promptOptions })) {
          if (ev.kind === 'text') text += ev.value;
        }
        if (promptOptions.fresh) recordApiChat(driver, tone);
        return json(res, 200, {
          id: `chatcmpl-${crypto.randomBytes(6).toString('hex')}`,
          object: 'chat.completion',
          created: Math.floor(Date.now() / 1000),
          model: tone,
          choices: [{ index: 0, message: { role: 'assistant', content: text }, finish_reason: 'stop' }],
        });
      } catch (e) {
        if (promptOptions.fresh) recordApiChat(driver, tone);
        if (e.code === 'ModelQuotaExhausted') {
          quotaExhaustedAt.set(tone, { at: Date.now(), message: e.message });
          console.log(`[server] ERROR: ${tone} quota exhausted, answering 429: ${e.message}`);
          return json(res, 429, { error: { message: e.message, type: 'insufficient_quota', code: 'model_quota_exhausted' } });
        }
        console.log(`[server] ERROR: turn failed, answering 502: ${e.message}`);
        return json(res, 502, { error: { message: e.message } });
      }
    }

    res.writeHead(404).end('not found');
  });
}

module.exports = { createServer, resolveTone, lastUserMessage, flattenMessages, extractImages, sseChunk, sseError };

// Run standalone: node src/server.js
if (require.main === module) {
  const { CopilotDriver } = require('./driver.js');
  const port = Number(process.env.PORT || 8791);
  (async () => {
    if (!fs.existsSync(INDEX_HTML)) {
      console.error(`UI not found at ${INDEX_HTML}`);
      process.exit(1);
    }
    console.log('starting browser...');
    // COPILOT_PROFILE points at another signed-in profile, so a second account
    // can be tested without editing this file. Unset, the driver uses
    // api/.profile.
    const profileDir = process.env.COPILOT_PROFILE
      ? path.resolve(process.env.COPILOT_PROFILE)
      : undefined;
    if (profileDir) console.log(`profile: ${profileDir}`);
    const driver = await new CopilotDriver({
      profileDir,
      channel: process.env.COPILOT_CHANNEL || null,
    }).start();
    console.log(`composer ready; tone=${driver.currentTone}`);
    createServer(driver).listen(port, '127.0.0.1', () => {
      console.log(`chat UI      http://127.0.0.1:${port}/`);
      console.log(`OpenAI API   http://127.0.0.1:${port}/v1/chat/completions`);
    });
  })().catch((e) => { console.error(e); process.exit(1); });
}
