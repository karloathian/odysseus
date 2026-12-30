import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { runInNewContext } from 'node:vm';
import test from 'node:test';

function createFakeElement(id) {
  const classes = new Set();
  const listeners = new Map();
  return {
    id,
    style: { display: '' },
    title: '',
    textContent: '',
    innerHTML: '',
    value: '',
    disabled: false,
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        if (force === undefined) {
          if (classes.has(c)) { classes.delete(c); return false; }
          classes.add(c); return true;
        }
        if (force) classes.add(c);
        else classes.delete(c);
        return !!force;
      },
    },
    addEventListener: (type, fn) => {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent: (event) => {
      for (const fn of listeners.get(event.type) || []) fn(event);
    },
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}

function setupBrowserEnv({ sessions = [], currentSessionId = null, storageData = {} } = {}) {
  const eventTarget = new Map();
  const elements = {
    'workspace-indicator-btn': createFakeElement('workspace-indicator-btn'),
    'workspace-indicator-name': createFakeElement('workspace-indicator-name'),
    'overflow-workspace-btn': createFakeElement('overflow-workspace-btn'),
    'mode-chat-btn': createFakeElement('mode-chat-btn'),
  };
  const fetchCalls = [];
  const toasts = [];
  const storage = new Map(Object.entries(storageData));
  const state = { currentSessionId, sessions };

  const localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  };

  const windowObj = {
    location: { origin: 'http://localhost:8000' },
    sessionModule: {
      getCurrentSessionId: () => state.currentSessionId,
      getSessions: () => state.sessions,
    },
    addEventListener: (type, fn) => {
      if (!eventTarget.has(type)) eventTarget.set(type, []);
      eventTarget.get(type).push(fn);
    },
    dispatchEvent: (event) => {
      for (const fn of eventTarget.get(event.type) || []) fn(event);
    },
  };

  const documentObj = {
    body: { appendChild: () => {} },
    getElementById: (id) => elements[id] || null,
    createElement: (tag) => createFakeElement(tag),
    querySelectorAll: () => [],
    addEventListener: () => {},
    dispatchEvent: () => {},
  };

  globalThis.window = windowObj;
  globalThis.document = documentObj;
  globalThis.localStorage = localStorage;
  globalThis.CustomEvent = class CustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  };
  globalThis.fetch = async (url, opts = {}) => {
    const entry = { url: String(url), method: opts.method || 'GET', body: opts.body || null };
    fetchCalls.push(entry);
    if (entry.url.includes('/api/workspace/vet')) {
      const u = new URL(entry.url);
      const p = u.searchParams.get('path') || '';
      return { ok: true, json: async () => ({ ok: !!p, path: p || null }) };
    }
    if (entry.url.includes('/api/workspace/default')) {
      return { ok: true, json: async () => ({ ok: true, path: '/default/from/env' }) };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };
  globalThis.__testToasts = toasts;

  const switchSession = (id, extra = {}) => {
    state.currentSessionId = id;
    windowObj.dispatchEvent(new globalThis.CustomEvent('odysseus:session-changed', {
      detail: { sessionId: id, ...extra },
    }));
  };

  return { elements, fetchCalls, storage, state, windowObj, switchSession, toasts };
}

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith('./ui.js')) {
      return {
        url: 'data:text/javascript,' + encodeURIComponent(`
          export default {
            esc: (s) => String(s),
            showToast: (msg) => { globalThis.__testToasts?.push(msg); },
            showError: (msg) => { globalThis.__testToasts?.push('ERROR:' + msg); },
          };
        `),
        shortCircuit: true,
      };
    }
    if (specifier === './windowDrag.js') {
      return {
        url: 'data:text/javascript,' + encodeURIComponent('export function makeWindowDraggable() {}'),
        shortCircuit: true,
      };
    }
    return nextResolve(specifier, context);
  },
});

let modCounter = 0;
async function loadFreshWorkspaceModule() {
  const url = new URL(`../static/js/workspace.js?test=${++modCounter}`, import.meta.url);
  return import(url.href);
}

test('new chat starts with no workspace and ignores global localStorage and /api/workspace/default', async () => {
  const env = setupBrowserEnv({
    currentSessionId: null,
    sessions: [],
    storageData: { 'odysseus-workspace': '/stale/global/workspace' },
  });
  const ws = await loadFreshWorkspaceModule();
  ws.initWorkspace();
  await new Promise((r) => setTimeout(r, 0));

  assert.equal(ws.getWorkspace(), '');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, 'none');
  assert.equal(env.elements['workspace-indicator-name'].textContent, '');
  assert.equal(
    env.fetchCalls.some((c) => c.url.includes('/api/workspace/default')),
    false,
    'initWorkspace must not auto-apply ODYSSEUS_WORKSPACE_DEFAULT'
  );
});

test('setting workspace in Chat A persists cwd to Chat A session and does not affect Chat B', async () => {
  const env = setupBrowserEnv({
    currentSessionId: 'chat-a',
    sessions: [
      { id: 'chat-a', name: 'Chat A', cwd: null },
      { id: 'chat-b', name: 'Chat B', cwd: null },
    ],
  });
  const ws = await loadFreshWorkspaceModule();
  ws.initWorkspace();

  ws.setWorkspace('/repo/alpha');
  assert.equal(ws.getWorkspace(), '/repo/alpha');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, '');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'alpha');

  const patchCall = env.fetchCalls.find((c) => c.method === 'PATCH' && c.url.endsWith('/api/session/chat-a'));
  assert.ok(patchCall, 'expected PATCH /api/session/chat-a');
  assert.equal(patchCall.body.get('cwd'), '/repo/alpha');
  assert.equal(env.storage.has('odysseus-workspace'), false, 'must not write global localStorage workspace');

  env.switchSession('chat-b');
  assert.equal(ws.getWorkspace(), '');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, 'none');
  assert.equal(env.elements['workspace-indicator-name'].textContent, '');
});

test('switching between chats with different workspaces updates pill and getWorkspace', async () => {
  const env = setupBrowserEnv({
    currentSessionId: 'chat-a',
    sessions: [
      { id: 'chat-a', name: 'Chat A', cwd: '/repo/alpha' },
      { id: 'chat-b', name: 'Chat B', cwd: '/repo/beta' },
      { id: 'chat-c', name: 'Chat C', cwd: null },
    ],
  });
  const ws = await loadFreshWorkspaceModule();
  ws.initWorkspace();

  assert.equal(ws.getWorkspace(), '/repo/alpha');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'alpha');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, '');

  env.switchSession('chat-b');
  assert.equal(ws.getWorkspace(), '/repo/beta');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'beta');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, '');

  env.switchSession('chat-c');
  assert.equal(ws.getWorkspace(), '');
  assert.equal(env.elements['workspace-indicator-name'].textContent, '');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, 'none');

  env.switchSession(null);
  assert.equal(ws.getWorkspace(), '');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, 'none');
});

test('reloading restores workspace from backend session cwd on odysseus:sessions-loaded', async () => {
  const env = setupBrowserEnv({
    currentSessionId: 'chat-a',
    sessions: [],
  });
  const ws = await loadFreshWorkspaceModule();
  ws.initWorkspace();

  assert.equal(ws.getWorkspace(), '');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, 'none');

  env.state.sessions = [
    { id: 'chat-a', name: 'Chat A', cwd: '/repo/reloaded' },
  ];
  env.windowObj.dispatchEvent(new globalThis.CustomEvent('odysseus:sessions-loaded'));

  assert.equal(ws.getWorkspace(), '/repo/reloaded');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'reloaded');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, '');
});

test('clearing or rejecting Chat A workspace while Chat B is active never affects Chat B', async () => {
  const env = setupBrowserEnv({
    currentSessionId: 'chat-b',
    sessions: [
      { id: 'chat-a', name: 'Chat A', cwd: '/repo/alpha' },
      { id: 'chat-b', name: 'Chat B', cwd: '/repo/beta' },
    ],
  });
  const ws = await loadFreshWorkspaceModule();
  ws.initWorkspace();

  assert.equal(ws.getWorkspace(), '/repo/beta');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'beta');

  // Simulate server workspace_rejected arriving for Chat A after user switched to Chat B
  ws.setWorkspace('', { sessionId: 'chat-a' });

  // Chat B must be completely unaffected
  assert.equal(ws.getWorkspace(), '/repo/beta');
  assert.equal(ws.getWorkspace('chat-b'), '/repo/beta');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, '');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'beta');

  // Chat A must be cleared locally and on the backend
  assert.equal(ws.getWorkspace('chat-a'), '');
  const clearPatch = env.fetchCalls.find((c) => c.method === 'PATCH' && c.url.endsWith('/api/session/chat-a'));
  assert.ok(clearPatch, 'expected PATCH /api/session/chat-a to clear cwd');
  assert.equal(clearPatch.body.get('cwd'), '');
});

test('pending workspace selected on new chat transfers only when that chat materializes', async () => {
  const env = setupBrowserEnv({
    currentSessionId: null,
    sessions: [{ id: 'chat-a', name: 'Chat A', cwd: '/repo/alpha' }],
  });
  const ws = await loadFreshWorkspaceModule();
  ws.initWorkspace();

  ws.setWorkspace('/repo/new');
  assert.equal(ws.getWorkspace(''), '/repo/new');
  assert.equal(ws.getWorkspace(), '/repo/new');
  assert.equal(env.fetchCalls.filter((c) => c.method === 'PATCH').length, 0);

  // Materialize the pending chat
  env.switchSession('chat-new', { materialized: true });
  assert.equal(ws.getWorkspace('chat-new'), '/repo/new');
  assert.equal(ws.getWorkspace(''), '');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'new');

  // Starting another brand-new chat must start empty again
  env.switchSession(null);
  assert.equal(ws.getWorkspace(''), '');
  assert.equal(ws.getWorkspace(), '');
  assert.equal(env.elements['workspace-indicator-btn'].style.display, 'none');
});

test('createDirectChat from empty welcome screen preserves pending workspace through materializePendingSession', async () => {
  const env = setupBrowserEnv({
    currentSessionId: null,
    sessions: [],
  });
  const ws = await loadFreshWorkspaceModule();
  env.windowObj.workspaceModule = ws;
  ws.initWorkspace();

  // Execute the real createDirectChat and materializePendingSession from sessions.js
  const sessionsSrc = readFileSync(new URL('../static/js/sessions.js', import.meta.url), 'utf8');
  const createStart = sessionsSrc.indexOf('export function createDirectChat(');
  const createEnd = sessionsSrc.indexOf('/** Actually create the session in the DB.', createStart);
  const matStart = sessionsSrc.indexOf('export async function materializePendingSession()');
  const matEnd = sessionsSrc.indexOf('export function preMaterializePendingSession()', matStart);
  assert.ok(createStart >= 0 && createEnd > createStart);
  assert.ok(matStart >= 0 && matEnd > matStart);

  const fnSource = [
    sessionsSrc.slice(createStart, createEnd).replace(/^export /, ''),
    sessionsSrc.slice(matStart, matEnd).replace(/^export /, ''),
    '({ createDirectChat, materializePendingSession, getCurrentSessionId: () => currentSessionId, setCurrentSessionId: (id) => { currentSessionId = id; } })',
  ].join('\n');

  const sandbox = {
    API_BASE: 'http://localhost:8000',
    FormData,
    CustomEvent: globalThis.CustomEvent,
    fetch: async (url, opts = {}) => {
      const entry = { url: String(url), method: opts.method || 'GET', body: opts.body || null };
      env.fetchCalls.push(entry);
      if (entry.method === 'POST' && entry.url.endsWith('/api/session')) {
        return { ok: true, json: async () => ({ id: 'sess-mat-1' }) };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    },
    window: env.windowObj,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    Storage: { remove: () => {}, set: () => {} },
    uiModule: { showError: (m) => env.toasts.push('ERROR:' + m) },
    _pendingChat: null,
    _pendingMaterializePromise: null,
    _sessionNavToken: 0,
    _skipAutoSelect: false,
    _suppressNextSessionLoading: false,
    currentSessionId: null,
    _writeChatHash: () => {},
    _markIncognito: () => {},
    updateModelPicker: () => {},
    loadSessions: () => Promise.resolve(true),
  };

  const sessionApi = runInNewContext(fnSource, sandbox);
  env.windowObj.sessionModule = {
    ...env.windowObj.sessionModule,
    getCurrentSessionId: () => {
      const sid = sessionApi.getCurrentSessionId();
      env.state.currentSessionId = sid;
      return sid;
    },
  };

  // User selects workspace on empty welcome screen (currentSessionId === null)
  ws.setWorkspace('/repo/welcome');
  assert.equal(ws.getWorkspace(), '/repo/welcome');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'welcome');

  // First send triggers createDirectChat({ source: 'default', preservePendingWorkspace: true })
  sessionApi.createDirectChat('http://localhost:11434', 'llama3', 'ep-1', {
    source: 'default',
    preservePendingWorkspace: true,
  });
  assert.equal(ws.getWorkspace(''), '/repo/welcome', 'createDirectChat from null must not clear pending workspace');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'welcome');

  // Then materializePendingSession runs and must send cwd=/repo/welcome
  const ok = await sessionApi.materializePendingSession();
  assert.equal(ok, true);
  const postCall = env.fetchCalls.find((c) => c.method === 'POST' && c.url.endsWith('/api/session'));
  assert.ok(postCall, 'expected POST /api/session');
  assert.equal(postCall.body.get('cwd'), '/repo/welcome');
  assert.equal(ws.getWorkspace('sess-mat-1'), '/repo/welcome');
  assert.equal(ws.getWorkspace(''), '');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'welcome');

  // Explicit new chat from an active session (currentSessionId !== null) clears pending workspace
  ws.setWorkspace('/repo/next-pending', { sessionId: '' });
  sessionApi.createDirectChat('http://localhost:11434', 'llama3', 'ep-1', { source: 'manual' });
  assert.equal(ws.getWorkspace(''), '', 'createDirectChat from active session must clear pending workspace');
});

test('PATCH failure (HTTP error and network error) rolls back local state and surfaces error', async () => {
  const env = setupBrowserEnv({
    currentSessionId: 'chat-a',
    sessions: [{ id: 'chat-a', name: 'Chat A', cwd: '/repo/initial' }],
  });
  const ws = await loadFreshWorkspaceModule();
  ws.initWorkspace();
  assert.equal(ws.getWorkspace(), '/repo/initial');

  // 1. Non-OK HTTP status
  globalThis.fetch = async (url, opts = {}) => {
    env.fetchCalls.push({ url: String(url), method: opts.method || 'GET', body: opts.body || null });
    return { ok: false, status: 500, json: async () => ({ detail: 'boom' }) };
  };
  const res1 = await ws.setWorkspace('/repo/bad-http');
  assert.equal(res1.ok, false);
  assert.equal(ws.getWorkspace('chat-a'), '/repo/initial');
  assert.equal(env.state.sessions[0].cwd, '/repo/initial');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'initial');
  assert.ok(env.toasts.includes('ERROR:Failed to save workspace'));

  // 2. Network rejection
  env.toasts.length = 0;
  globalThis.fetch = async () => { throw new Error('network down'); };
  const res2 = await ws.setWorkspace('/repo/bad-net');
  assert.equal(res2.ok, false);
  assert.equal(ws.getWorkspace('chat-a'), '/repo/initial');
  assert.equal(env.state.sessions[0].cwd, '/repo/initial');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'initial');
  assert.ok(env.toasts.includes('ERROR:Failed to save workspace'));

  // 3. Clearing that fails also rolls back and does not show "Workspace cleared"
  env.toasts.length = 0;
  const res3 = await ws.clearWorkspace();
  assert.equal(res3.ok, false);
  assert.equal(ws.getWorkspace('chat-a'), '/repo/initial');
  assert.equal(env.toasts.includes('Workspace cleared'), false);
  assert.ok(env.toasts.includes('ERROR:Failed to save workspace'));
});

test('stale PATCH failure does not roll back a newer workspace write', async () => {
  const env = setupBrowserEnv({
    currentSessionId: 'chat-a',
    sessions: [{ id: 'chat-a', name: 'Chat A', cwd: '/repo/initial' }],
  });
  const ws = await loadFreshWorkspaceModule();
  ws.initWorkspace();

  let resolveFirst;
  let callCount = 0;
  globalThis.fetch = (url, opts = {}) => {
    callCount++;
    if (callCount === 1) {
      return new Promise((resolve) => { resolveFirst = resolve; });
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true }) });
  };

  const p1 = ws.setWorkspace('/repo/first');
  const p2 = ws.setWorkspace('/repo/second');
  const r2 = await p2;
  assert.equal(r2.ok, true);
  assert.equal(ws.getWorkspace('chat-a'), '/repo/second');

  // Now the older write fails — must NOT revert /repo/second
  resolveFirst({ ok: false, status: 500 });
  const r1 = await p1;
  assert.equal(r1.ok, false);
  assert.equal(ws.getWorkspace('chat-a'), '/repo/second');
  assert.equal(env.state.sessions[0].cwd, '/repo/second');
  assert.equal(env.elements['workspace-indicator-name'].textContent, 'second');
  assert.equal(env.toasts.length, 0);
});

test('vetAndSetWorkspace awaits persistence before returning ok', async () => {
  const env = setupBrowserEnv({
    currentSessionId: 'chat-a',
    sessions: [{ id: 'chat-a', name: 'Chat A', cwd: '/repo/initial' }],
  });
  const ws = await loadFreshWorkspaceModule();
  ws.initWorkspace();

  globalThis.fetch = async (url, opts = {}) => {
    const u = String(url);
    if (u.includes('/api/workspace/vet')) {
      return { ok: true, json: async () => ({ ok: true, path: '/repo/vetted' }) };
    }
    if (opts.method === 'PATCH') {
      return { ok: false, status: 503, json: async () => ({}) };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };

  const res = await ws.vetAndSetWorkspace('/repo/vetted');
  assert.equal(res.ok, false);
  assert.equal(res.persistFailed, true);
  assert.equal(ws.getWorkspace('chat-a'), '/repo/initial');
  assert.equal(env.state.sessions[0].cwd, '/repo/initial');
  assert.ok(env.toasts.includes('ERROR:Failed to save workspace'));
});

test('chat.js, sessions.js, and app.js use per-chat workspace scoping', () => {
  const chatJs = readFileSync(new URL('../static/js/chat.js', import.meta.url), 'utf8');
  const sessionsJs = readFileSync(new URL('../static/js/sessions.js', import.meta.url), 'utf8');
  const appJs = readFileSync(new URL('../static/app.js', import.meta.url), 'utf8');

  assert.equal(
    chatJs.includes('Storage.get(Storage.KEYS.WORKSPACE'),
    false,
    'chat.js must not read global localStorage workspace'
  );
  assert.match(chatJs, /getWorkspace\(streamSessionId\)/);
  assert.match(chatJs, /setWorkspace\('',\s*\{\s*sessionId:\s*streamSessionId\s*\}\)/);
  assert.match(sessionsJs, /window\.workspaceModule\?\.getWorkspace\?\.\(''\)/);
  assert.match(appJs, /window\.workspaceModule\s*=\s*workspaceModule/);
});
