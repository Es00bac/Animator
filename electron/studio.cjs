'use strict';
// Finds the Animator studio (the Python server) for the desktop app, or starts one and stops it again.
// Plain Node, no Electron: tests/desktop/studio.test.cjs runs it against a real, paused studio.
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const http = require('node:http');
const https = require('node:https');
const path = require('node:path');
const { spawn } = require('node:child_process');
const net = require('node:net');
const os = require('node:os');

const DEFAULT_URL = 'http://127.0.0.1:8765';
// Billing credentials never reach the studio, which hands its environment on to every agent it starts.
const DROPPED_ENV = ['OPENAI_API_KEY', 'CODEX_API_KEY', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'];
const LOG_LIMIT = 1_000_000;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

class StudioError extends Error {}

// Where the studio is expected: ANIMATOR_URL, or the studio's own default.
function studioUrl(env = process.env) {
  return (env.ANIMATOR_URL || DEFAULT_URL).trim().replace(/\/+$/, '');
}

// The studio's data folder (as animator/config.py data_dir): ANIMATOR_HOME, else $XDG_DATA_HOME/animator.
function dataDir(env = process.env) {
  if (env.ANIMATOR_HOME) return env.ANIMATOR_HOME.replace(/^~(?=\/|$)/, os.homedir());
  return path.join(env.XDG_DATA_HOME || path.join(os.homedir(), '.local', 'share'), 'animator');
}

// The address a running studio recorded for this data (`animator serve` writes server.json), if its process is alive.
function recordedUrl(env = process.env) {
  try {
    const rec = JSON.parse(fs.readFileSync(path.join(dataDir(env), 'server.json'), 'utf8'));
    process.kill(rec.pid, 0);
    return String(rec.url).trim().replace(/\/+$/, '');
  } catch { return null; }
}

// The first port in [from, to] on this machine that nothing listens on.
async function freePort(from, to) {
  for (let port = from; port <= to; port++) {
    const free = await new Promise((resolve) => {
      const srv = net.createServer();
      srv.once('error', () => resolve(false));
      srv.listen(port, '127.0.0.1', () => srv.close(() => resolve(true)));
    });
    if (free) return port;
  }
  return null;
}

// The port to start a studio on, or null when the URL does not name this machine (that studio can only be attached to).
function localPort(base) {
  let u;
  try { u = new URL(base); } catch { return null; }
  if (u.protocol !== 'http:' || !['127.0.0.1', 'localhost'].includes(u.hostname)) return null;
  return Number(u.port || 80);
}

// The environment of the studio process: ours without the API keys, with the Python package on its path.
function childEnv(env, root) {
  const out = { ...env };
  for (const k of DROPPED_ENV) delete out[k];
  out.PYTHONPATH = [root, env.PYTHONPATH].filter(Boolean).join(path.delimiter);
  return out;
}

function get(url, timeoutMs = 2000) {
  return new Promise((resolve, reject) => {
    const lib = url.startsWith('https:') ? https : http;
    // A new connection each time (agent: false): the studio comes and goes, and a kept-alive socket to its last life would fail.
    const req = lib.get(url, { timeout: timeoutMs, agent: false }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve({ status: res.statusCode, body: Buffer.concat(chunks).toString('utf8') }));
      res.on('error', reject);
    });
    req.on('timeout', () => req.destroy(new Error(`no answer from ${url} within ${timeoutMs} ms`)));
    req.on('error', reject);
  });
}

// 'studio': an Animator studio answers. 'other': something answers that is not one. 'down': nothing does.
async function probe(base, timeoutMs = 2000) {
  let res;
  try { res = await get(`${base}/api/settings`, timeoutMs); } catch { return 'down'; }
  try {
    const settings = JSON.parse(res.body);
    if (res.status === 200 && settings && typeof settings === 'object' && ('queue_paused' in settings || 'review_policy' in settings)) return 'studio';
  } catch { /* not JSON */ }
  return 'other';
}

async function getJson(base, route, timeoutMs = 4000) {
  const res = await get(base + route, timeoutMs);
  if (res.status !== 200) throw new StudioError(`${route}: HTTP ${res.status}`);
  return JSON.parse(res.body);
}

class Studio extends EventEmitter {
  // opts: url, root (the folder holding animator/ and web/), python, logFile, env
  constructor({ url, root, python = 'python3', logFile, env = process.env }) {
    super();
    this.base = url;
    this.root = root;
    this.python = python;
    this.logFile = logFile;
    this.env = env;
    this.child = null;
    this.exit = null;       // {code, signal} once the studio we started has stopped
    this.stopping = false;
  }

  get owned() { return !!this.child && !this.exit; }

  getJson(route, timeoutMs) { return getJson(this.base, route, timeoutMs); }

  // Make sure a studio answers at this.base: attach to one that does, else start one and wait for it (onStarting runs
  // first, so the caller can show that it is waiting). Resolves {attached: boolean}; rejects with a StudioError whose
  // message says what to tell the person.
  async ensure({ timeoutMs = 30000, onStarting } = {}) {
    // Only the default address goes looking: an address given (ANIMATOR_URL, or by the caller) is taken at its word.
    const explicit = !!(this.env.ANIMATOR_URL || '').trim() || this.base !== DEFAULT_URL;
    if (!explicit) {  // a studio already serving this data, on whatever port it chose, comes first
      const rec = recordedUrl(this.env);
      if (rec && (await probe(rec)) === 'studio') { this.base = rec; return { attached: true }; }
    }
    const first = await probe(this.base);
    if (first === 'studio') return { attached: true };
    if (first === 'other') {
      if (explicit) throw new StudioError(`${this.base} is answered by something that is not an Animator studio. Set ANIMATOR_URL to another port, or stop that program.`);
      const free = await freePort((localPort(this.base) || 8765) + 1, 8799);  // another program has the default port
      if (free === null) throw new StudioError('No free port between 8766 and 8799 to start the studio on.');
      this.base = `http://127.0.0.1:${free}`;
    }
    const port = localPort(this.base);
    if (port === null) throw new StudioError(`No studio answers at ${this.base}. That is not an address on this machine, so the app cannot start one there.`);
    if (onStarting) onStarting({ port });
    this.start(port);
    const deadline = Date.now() + timeoutMs;
    try {
      while (Date.now() < deadline) {
        if (this.spawnError) throw new StudioError(`Could not run ${this.python}: ${this.spawnError.message}`);
        if (this.exit) throw new StudioError(`The studio stopped while starting (${describeExit(this.exit)}).`);
        if ((await probe(this.base, 1000)) === 'studio') return { attached: false };
        await sleep(250);
      }
      throw new StudioError(`The studio did not answer at ${this.base} within ${Math.round(timeoutMs / 1000)} s.`);
    } catch (e) {
      await this.stop();
      throw e;
    }
  }

  start(port) {
    fs.mkdirSync(path.dirname(this.logFile), { recursive: true });
    try { if (fs.statSync(this.logFile).size > LOG_LIMIT) fs.renameSync(this.logFile, `${this.logFile}.1`); } catch { /* no log yet */ }
    fs.appendFileSync(this.logFile, `\n--- ${new Date().toISOString()} Animator desktop: ${this.python} -m animator serve --port ${port} (in ${this.root})\n`);
    const fd = fs.openSync(this.logFile, 'a');
    this.exit = null;
    this.spawnError = null;
    this.stopping = false;
    // Its own process group, so a studio that ignores SIGTERM can be stopped together with the agents it started.
    const child = spawn(this.python, ['-m', 'animator', 'serve', '--port', String(port)], {
      cwd: this.root, env: childEnv(this.env, this.root), stdio: ['ignore', fd, fd], detached: true,
    });
    fs.closeSync(fd);
    this.child = child;
    child.on('error', (e) => { this.spawnError = e; this.exit = { code: null, signal: null }; });
    child.on('exit', (code, signal) => {
      if (this.child !== child) return;
      this.exit = { code, signal };
      if (!this.stopping) this.emit('exit', this.exit);
    });
  }

  // Stop the studio this object started (and only that one): SIGTERM, then SIGKILL for the whole group after graceMs.
  async stop(graceMs = 5000) {
    const child = this.child;
    if (!child || this.exit) return;
    this.stopping = true;
    const gone = new Promise((resolve) => child.once('exit', resolve));
    const kill = (signal, group) => { try { process.kill(group ? -child.pid : child.pid, signal); } catch { /* already gone */ } };
    kill('SIGTERM', false);
    const timer = setTimeout(() => kill('SIGKILL', true), graceMs);
    await gone;
    clearTimeout(timer);
  }

  // The last lines of the studio's log, for an error message.
  logTail(lines = 20, maxBytes = 16384) {
    try {
      const fd = fs.openSync(this.logFile, 'r');
      try {
        const size = fs.fstatSync(fd).size;
        const len = Math.min(size, maxBytes);
        const buf = Buffer.alloc(len);
        fs.readSync(fd, buf, 0, len, size - len);
        return buf.toString('utf8').split('\n').filter((l) => l.trim()).slice(-lines).map((l) => l.slice(0, 240)).join('\n');
      } finally { fs.closeSync(fd); }
    } catch { return ''; }
  }
}

function describeExit({ code, signal }) {
  return signal ? `killed by ${signal}` : `exit code ${code}`;
}

module.exports = { dataDir, recordedUrl, freePort, DEFAULT_URL, DROPPED_ENV, Studio, StudioError, studioUrl, localPort, childEnv, probe, getJson, describeExit };
