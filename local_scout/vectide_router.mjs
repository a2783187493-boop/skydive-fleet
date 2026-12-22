#!/usr/bin/env node
// vectide_router.mjs — realtime failover router between Vectide (primary) and Alibaba token-plan (fallback).
// Adapted from the DSH claude-desktop-vectide-proxy server.mjs (single-upstream model-alias proxy).
// Listens on 127.0.0.1:18128 (Anthropic /v1/messages). Per request:
//   - if Vectide healthy (usage 200 & 5h remaining >= MIN_REM): try Vectide first; on 401/403/404/408/429/5xx/network error
//     retry the SAME request on token-plan (model name mapped) and mark Vectide down;
//   - if Vectide down: go to token-plan first, try Vectide second.
// A probe every 20s flips state back to Vectide as soon as usage shows remaining >= MIN_REM.
// State file: ~/.cache/vectide_health  (line starts with "up" or "down"; read by the dashboard brain)
// Log:        ./vectide_router.log (jsonl)

import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { once } from 'node:events';

const DIR = path.dirname(fileURLToPath(import.meta.url));
const HOST = '127.0.0.1';
const PORT = Number(process.env.VEC_ROUTER_PORT || 18128);
const VECTIDE_URL = 'https://vectide.cn/v1/messages';
const VECTIDE_USAGE = 'https://vectide.cn/v1/usage';
const ALI_URL = 'https://token-plan.cn-beijing.maas.aliyuncs.com/apps/anthropic/v1/messages';
const VECTIDE_KEYFILE = path.join(os.homedir(), '.dsh', 'secrets', 'vectide_ds_api_key.txt');
const ALI_KEYFILE = path.join(os.homedir(), '.dsh', 'secrets', 'alibaba_token_plan_api_key.txt');
const STATE_FILE = path.join(os.homedir(), '.cache', 'vectide_health');
const LOG = path.join(DIR, 'vectide_router.log');
const MIN_REM = Number(process.env.VEC_MIN_REM || 600);
const PROBE_MS = Number(process.env.VEC_PROBE_MS || 20000);
const FALLBACK_STATUS = new Set([401, 403, 404, 408, 409, 429, 500, 502, 503, 504, 529]);

const state = { up: false, rem: null, lastProbe: 0, lastWhy: 'init', forced: null, nReq: 0, nVectide: 0, nTokenplan: 0, nFallback: 0, lastErr: '' };

function readKey(f) { return fs.readFileSync(f, 'utf8').trim(); }
function log(entry) {
  try {
    if (fs.existsSync(LOG) && fs.statSync(LOG).size > 4 * 1024 * 1024) fs.renameSync(LOG, LOG + '.1');
    fs.appendFileSync(LOG, JSON.stringify({ time: new Date().toISOString(), ...entry }) + '\n');
  } catch {}
}
function stamp() {
  const d = new Date(); const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function writeState(up, why) {
  try {
    fs.writeFileSync(STATE_FILE, `${stamp()} ${up ? 'up' : 'down'} (router: rem=${state.rem} ${why})\n`);
  } catch {}
  try { fs.appendFileSync(LOG, JSON.stringify({ time: new Date().toISOString(), kind: 'state', up, rem: state.rem, why }) + '\n'); } catch {}
}

async function probeVectide() {
  state.lastProbe = Date.now();
  try {
    const key = readKey(VECTIDE_KEYFILE);
    const r = await fetch(VECTIDE_USAGE, { headers: { Authorization: 'Bearer ' + key }, signal: AbortSignal.timeout(8000) });
    if (!r.ok) throw new Error('usage HTTP ' + r.status);
    const d = await r.json();
    const items = Array.isArray(d.items) ? d.items : [];
    const rem = items.length ? Math.min(...items.map((x) => Number(x.remaining ?? -1))) : -1;
    const up = rem >= MIN_REM;
    const prev = state.up;
    state.rem = rem; state.up = up; state.lastWhy = 'probe';
    if (prev !== up || !fs.existsSync(STATE_FILE)) writeState(up, 'probe');
    return up;
  } catch (e) {
    state.lastWhy = 'probe-err:' + String(e && e.message || e).slice(0, 120);
    state.up = false;
    writeState(false, state.lastWhy);
    return false;
  }
}

function tokenplanModel(model) {
  const m = String(model || '').toLowerCase();
  if (m.includes('flash-1017') || m.includes('haiku') || m.includes('small') || m.endsWith('flash')) return 'deepseek-v4.1-flash-1017';
  return 'deepseek-v4.1-flash-1214';
}
function sendJson(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'content-length': Buffer.byteLength(body) });
  res.end(body);
}
async function readBody(req, limit = 64 * 1024 * 1024) {
  const chunks = []; let total = 0;
  for await (const chunk of req) {
    total += chunk.length;
    if (total > limit) throw Object.assign(new Error('request body too large'), { statusCode: 413 });
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}
function estimateTokens(body) {
  let chars = 0;
  const walk = (v) => { if (typeof v === 'string') chars += v.length; else if (Array.isArray(v)) v.forEach(walk); else if (v && typeof v === 'object') Object.values(v).forEach(walk); };
  if (body && body.system) walk(body.system);
  if (body && body.messages) walk(body.messages);
  if (body && body.tools) walk(body.tools);
  return Math.max(1, Math.ceil(chars / 3));
}

// returns {committed:true, status} if response was written to client, or {committed:false, status, text} on non-fallback error
async function tryProvider(prov, body, req, res, t0) {
  const url = prov === 'vectide' ? VECTIDE_URL : ALI_URL;
  const key = readKey(prov === 'vectide' ? VECTIDE_KEYFILE : ALI_KEYFILE);
  const headers = {
    'content-type': 'application/json',
    'accept': req.headers.accept || 'application/json',
    'authorization': 'Bearer ' + key,
    'anthropic-version': req.headers['anthropic-version'] || '2023-06-01',
    'user-agent': 'claude-cli-router/1.0',
  };
  for (const h of ['anthropic-beta', 'x-app', 'x-stainless-retry-count']) if (req.headers[h]) headers[h] = req.headers[h];
  const ac = new AbortController();
  const hdrTimer = setTimeout(() => ac.abort(), 180000); // wait-for-headers timeout
  const onClose = () => { if (!res.writableEnded) ac.abort(); };
  res.on('close', onClose);
  let up;
  try {
    up = await fetch(url, { method: 'POST', headers, body: JSON.stringify(body), signal: ac.signal });
  } catch (e) {
    clearTimeout(hdrTimer); res.off('close', onClose);
    const clientGone = res.destroyed || res.writableEnded;
    return { committed: false, status: 0, text: 'fetch error: ' + String(e && e.message || e).slice(0, 200), network: !clientGone };
  }
  clearTimeout(hdrTimer);
  if (up.status >= 400) {
    let txt = '';
    try { txt = (await up.text()).slice(0, 2000); } catch {}
    res.off('close', onClose);
    return { committed: false, status: up.status, text: txt };
  }
  // 2xx -> commit and stream
  const out = { 'content-type': up.headers.get('content-type') || 'application/json; charset=utf-8', 'cache-control': 'no-cache' };
  for (const h of ['request-id', 'x-request-id', 'anthropic-ratelimit-requests-remaining', 'anthropic-ratelimit-tokens-remaining']) { const v = up.headers.get(h); if (v) out[h] = v; }
  res.writeHead(up.status, out);
  let bytes = 0;
  if (up.body) {
    for await (const chunk of up.body) { bytes += chunk.length; if (!res.write(chunk)) await once(res, 'drain'); }
  }
  res.end();
  res.off('close', onClose);
  return { committed: true, status: up.status, bytes };
}

const server = http.createServer(async (req, res) => {
  const t0 = Date.now();
  try {
    const url = new URL(req.url, 'http://' + HOST + ':' + PORT);
    if (req.method === 'GET' && (url.pathname === '/' || url.pathname === '/health')) {
      return sendJson(res, 200, { ok: true, service: 'vectide-router', state: state.forced || (state.up ? 'vectide' : 'tokenplan'), vectide_up: state.up, rem: state.rem, lastProbeAgeMs: Date.now() - state.lastProbe, lastWhy: state.lastWhy, forced: state.forced, min_rem: MIN_REM, nReq: state.nReq, nVectide: state.nVectide, nTokenplan: state.nTokenplan, nFallback: state.nFallback, lastErr: state.lastErr });
    }
    if (req.method === 'GET' && url.pathname === '/_force') {  // debug: ?state=down|up|auto
      const s = url.searchParams.get('state') || 'auto';
      if (s === 'down') { state.up = false; state.forced = 'tokenplan'; writeState(false, 'forced'); }
      else if (s === 'up') { state.up = true; state.forced = null; writeState(true, 'forced'); }
      else { state.forced = null; await probeVectide(); }
      return sendJson(res, 200, { ok: true, state: state.forced || (state.up ? 'vectide' : 'tokenplan'), vectide_up: state.up, rem: state.rem });
    }
    if (req.method === 'GET' && url.pathname === '/v1/models') {
      const now = new Date().toISOString();
      const ids = ['deepseek-v4.1-flash-1214', 'deepseek-v4.1-flash-1017'];  // 2026-12-22 daily-audit J-4: default model since 17:48
      return sendJson(res, 200, { data: ids.map((id) => ({ id, type: 'model', display_name: id, created_at: now })), has_more: false });
    }
    if (req.method === 'POST' && url.pathname === '/v1/messages/count_tokens') {
      const body = JSON.parse((await readBody(req)).toString('utf8') || '{}');
      return sendJson(res, 200, { input_tokens: estimateTokens(body) });
    }
    if (req.method === 'POST' && url.pathname === '/v1/messages') {
      const raw = await readBody(req);
      let body;
      try { body = JSON.parse(raw.toString('utf8')); } catch { return sendJson(res, 400, { type: 'error', error: { type: 'invalid_request_error', message: 'invalid JSON body' } }); }
      const origModel = body.model;
      const order = state.up ? ['vectide', 'tokenplan'] : ['tokenplan', 'vectide'];
      state.nReq += 1;
      let last = null; let lastProv = null; let fallback = false;
      for (let i = 0; i < order.length; i++) {
        const prov = order[i];
        const b2 = { ...body };
        if (prov === 'tokenplan') b2.model = tokenplanModel(origModel);
        const r = await tryProvider(prov, b2, req, res, t0);
        if (r.committed) {
          if (prov === 'vectide') state.nVectide += 1; else state.nTokenplan += 1;
          if (fallback) state.nFallback += 1;
          log({ kind: 'messages', provider: prov, model: origModel, usedModel: b2.model, status: r.status, bytes: r.bytes, fallback, ms: Date.now() - t0 });
          return;
        }
        last = r; lastProv = prov;
        if (prov === 'vectide' && (r.network || FALLBACK_STATUS.has(r.status))) {
          state.up = false; state.lastErr = `vectide status=${r.status} ${String(r.text || '').slice(0, 120)}`;
          writeState(false, 'req-fail-' + r.status);
        }
        const shouldFallback = r.network || FALLBACK_STATUS.has(r.status);
        if (!shouldFallback) break; // client error: no point retrying elsewhere
        if (i < order.length - 1) fallback = true;
      }
      // no provider succeeded (or non-fallback client error)
      log({ kind: 'fail', fallback, lastProv, status: last && last.status, model: origModel, ms: Date.now() - t0, err: String(last && last.text || '').slice(0, 200) });
      if (!res.headersSent) {
        let obj;
        try { obj = JSON.parse(last && last.text); } catch { obj = { type: 'error', error: { type: 'api_error', message: 'router: both providers failed: ' + String(last && last.text || '').slice(0, 300) } }; }
        res.writeHead(last && last.status ? last.status : 502, { 'content-type': 'application/json' });
        res.end(JSON.stringify(obj));
      }
      return;
    }
    return sendJson(res, 404, { type: 'error', error: { type: 'invalid_request_error', message: 'Unsupported path: ' + url.pathname } });
  } catch (err) {
    log({ kind: 'error', message: String(err && err.message || err).slice(0, 300), ms: Date.now() - t0 });
    if (!res.headersSent) sendJson(res, 502, { type: 'error', error: { type: 'api_error', message: 'router error: ' + String(err && err.message || err) } });
    else { try { res.end(); } catch {} }
  }
});
process.on('uncaughtException', (err) => { log({ kind: 'fatal', message: String(err && err.stack || err).slice(0, 1200) }); process.exit(1); });
process.on('unhandledRejection', (err) => { log({ kind: 'fatal', message: String(err && err.stack || err).slice(0, 1200) }); process.exit(1); });
server.requestTimeout = 0;
server.headersTimeout = 60000;
server.keepAliveTimeout = 65000;
server.on('error', (err) => { log({ kind: 'fatal', message: String(err) }); process.exitCode = 1; });
server.listen(PORT, HOST, async () => {
  log({ kind: 'start', pid: process.pid, listen: HOST + ':' + PORT, min_rem: MIN_REM });
  await probeVectide();
  setInterval(() => { probeVectide().catch(() => {}); }, PROBE_MS).unref?.();
  // keep process alive
  setInterval(() => {}, 1 << 30);
});
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { server.close(() => process.exit(0)); setTimeout(() => process.exit(0), 2000).unref(); });