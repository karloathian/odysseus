import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..');

async function readRepoFile(relPath) {
  return fs.readFile(path.join(repoRoot, relPath), 'utf8');
}

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add(...names) { names.forEach((n) => set.add(n)); },
    remove(...names) { names.forEach((n) => set.delete(n)); },
    contains(name) { return set.has(name); },
    toggle(name, force) {
      if (force === undefined) {
        if (set.has(name)) { set.delete(name); return false; }
        set.add(name); return true;
      }
      if (force) { set.add(name); return true; }
      set.delete(name); return false;
    },
  };
}

function makeEl(id, initialClasses = []) {
  const listeners = new Map();
  const styleProps = new Map();
  const style = {
    get display() { return styleProps.get('display') ?? ''; },
    set display(v) { styleProps.set('display', v); },
    setProperty(k, v) { styleProps.set(k, v); },
    removeProperty(k) { styleProps.delete(k); },
  };
  return {
    id,
    classList: makeClassList(initialClasses),
    style,
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    click() {
      const fns = listeners.get('click') || [];
      for (const fn of fns) fn({ preventDefault() {}, stopPropagation() {} });
    },
  };
}

function parseDocIndicatorDisplayRules(css) {
  // Strip CSS comments so comments mentioning display:none don't interfere
  const clean = css.replace(/\/\*[\s\S]*?\*\//g, '');
  const rules = [];
  const blockRe = /([^{}]+)\{([^{}]+)\}/g;

  // Walk top-level and @media (max-width: 768px) blocks
  let i = 0;
  while (i < clean.length) {
    const mediaIdx = clean.indexOf('@media', i);
    const segmentEnd = mediaIdx === -1 ? clean.length : mediaIdx;
    const topSegment = clean.slice(i, segmentEnd);
    let m;
    while ((m = blockRe.exec(topSegment)) !== null) {
      const selectors = m[1].split(',').map((s) => s.trim());
      if (selectors.some((s) => s.includes('#doc-indicator-btn'))) {
        const disp = m[2].match(/display\s*:\s*([^;!]+)(!important)?/i);
        if (disp) {
          rules.push({
            mediaMaxWidth: null,
            selectors,
            value: disp[1].trim(),
            important: Boolean(disp[2]),
          });
        }
      }
    }
    if (mediaIdx === -1) break;
    const braceStart = clean.indexOf('{', mediaIdx);
    const mediaHeader = clean.slice(mediaIdx, braceStart);
    const maxWMatch = mediaHeader.match(/max-width\s*:\s*(\d+)px/i);
    let depth = 1;
    let j = braceStart + 1;
    while (j < clean.length && depth > 0) {
      if (clean[j] === '{') depth++;
      else if (clean[j] === '}') depth--;
      j++;
    }
    const mediaBody = clean.slice(braceStart + 1, j - 1);
    const maxW = maxWMatch ? Number(maxWMatch[1]) : null;
    blockRe.lastIndex = 0;
    while ((m = blockRe.exec(mediaBody)) !== null) {
      const selectors = m[1].split(',').map((s) => s.trim());
      if (selectors.some((s) => s.includes('#doc-indicator-btn'))) {
        const disp = m[2].match(/display\s*:\s*([^;!]+)(!important)?/i);
        if (disp) {
          rules.push({
            mediaMaxWidth: maxW,
            selectors,
            value: disp[1].trim(),
            important: Boolean(disp[2]),
          });
        }
      }
    }
    i = j;
  }
  return rules;
}

function resolveDocIndicatorDisplay(rules, { width, hasVisibleClass, inlineDisplay }) {
  let winner = { value: 'flex', important: false, specificity: 0 };
  for (const r of rules) {
    if (r.mediaMaxWidth !== null && width > r.mediaMaxWidth) continue;
    for (const sel of r.selectors) {
      if (sel === '#doc-indicator-btn') {
        const cand = { value: r.value, important: r.important, specificity: 100 };
        if (cand.important && !winner.important) winner = cand;
        else if (cand.important === winner.important && cand.specificity >= winner.specificity) winner = cand;
      } else if (sel === '#doc-indicator-btn.visible' && hasVisibleClass) {
        const cand = { value: r.value, important: r.important, specificity: 110 };
        if (cand.important && !winner.important) winner = cand;
        else if (cand.important === winner.important && cand.specificity >= winner.specificity) winner = cand;
      }
    }
  }
  if (inlineDisplay && !winner.important) return inlineDisplay;
  return winner.value;
}

test('static/index.html includes #doc-indicator-btn in the chat input toolbar with accessible label and tooltip', async () => {
  const html = await readRepoFile('static/index.html');
  const toolbarMatch = html.match(/<div class="chat-input-left">([\s\S]*?)<div class="chat-input-right">/);
  assert.ok(toolbarMatch, 'expected .chat-input-left toolbar section in static/index.html');

  const toolbarHtml = toolbarMatch[1];
  const btnMatch = toolbarHtml.match(/<button\b[^>]*\bid="doc-indicator-btn"[^>]*>([\s\S]*?)<\/button>/);
  assert.ok(btnMatch, 'expected #doc-indicator-btn button inside .chat-input-left');

  const openTag = btnMatch[0].slice(0, btnMatch[0].indexOf('>') + 1);
  assert.match(openTag, /\btype="button"/);
  assert.match(openTag, /\bclass="[^"]*\binput-icon-btn\b[^"]*"/);
  assert.match(openTag, /\btitle="[^"]*document[^"]*"/i);
  assert.match(openTag, /\baria-label="[^"]*document[^"]*"/i);
  assert.match(btnMatch[1], /<svg\b/);
});

test('CSS shows #doc-indicator-btn.visible on both desktop and mobile and lets inline privilege gate win', async () => {
  const css = await readRepoFile('static/css/01-agent-chat.css');
  const rules = parseDocIndicatorDisplayRules(css);

  assert.ok(rules.some((r) => r.selectors.includes('#doc-indicator-btn') && r.value === 'none'));
  assert.ok(rules.some((r) => r.selectors.includes('#doc-indicator-btn.visible') && r.value === 'inline-flex'));

  // Must NOT use !important on #doc-indicator-btn.visible so can_use_documents=false inline display:none works
  const visibleRule = rules.find((r) => r.mediaMaxWidth === null && r.selectors.includes('#doc-indicator-btn.visible'));
  assert.equal(visibleRule.important, false, '#doc-indicator-btn.visible must not use !important');

  // Desktop without docs -> hidden
  assert.equal(resolveDocIndicatorDisplay(rules, { width: 1280, hasVisibleClass: false, inlineDisplay: '' }), 'none');
  // Desktop with docs -> visible
  assert.equal(resolveDocIndicatorDisplay(rules, { width: 1280, hasVisibleClass: true, inlineDisplay: '' }), 'inline-flex');
  // Mobile (<= 768px) with docs and closed panel -> MUST remain visible (no dead-end)
  assert.equal(resolveDocIndicatorDisplay(rules, { width: 390, hasVisibleClass: true, inlineDisplay: '' }), 'inline-flex');
  // Mobile without docs -> hidden
  assert.equal(resolveDocIndicatorDisplay(rules, { width: 390, hasVisibleClass: false, inlineDisplay: '' }), 'none');
  // Privilege gate (can_use_documents === false -> inline display:none) -> hidden on desktop & mobile even with .visible
  assert.equal(resolveDocIndicatorDisplay(rules, { width: 1280, hasVisibleClass: true, inlineDisplay: 'none' }), 'none');
  assert.equal(resolveDocIndicatorDisplay(rules, { width: 390, hasVisibleClass: true, inlineDisplay: 'none' }), 'none');
});

test('_syncDocIndicator toggles #doc-indicator-btn and #overflow-doc-btn based on docs.size', async () => {
  const tabBarJs = await readRepoFile('static/js/document/ui/tabs/tabBar.js');
  const fnMatch = tabBarJs.match(/export function _syncDocIndicator\(\) \{[\s\S]*?\n  \}/);
  assert.ok(fnMatch, 'expected _syncDocIndicator in static/js/document/ui/tabs/tabBar.js');

  const overflowBtn = makeEl('overflow-doc-btn');
  const docInd = makeEl('doc-indicator-btn');
  const elements = new Map([
    ['overflow-doc-btn', overflowBtn],
    ['doc-indicator-btn', docInd],
  ]);
  const docs = new Map();
  const sessionHasDocsCalls = [];

  const sandbox = {
    docs,
    document: { getElementById: (id) => elements.get(id) || null },
    sessionModule: {
      getCurrentSessionId: () => 's1',
      setSessionHasDocs: (sid, hasDocs) => sessionHasDocsCalls.push([sid, hasDocs]),
    },
  };
  const fnSource = fnMatch[0].replace(/^export\s+/, '');
  const _syncDocIndicator = vm.runInNewContext(`(${fnSource})`, sandbox);

  // Initially no docs
  _syncDocIndicator();
  assert.equal(docInd.classList.contains('visible'), false);
  assert.equal(overflowBtn.classList.contains('has-docs'), false);
  assert.equal(overflowBtn.style.display, '');

  // Add a doc
  docs.set('d1', { id: 'd1', title: 'Notes' });
  _syncDocIndicator();
  assert.equal(docInd.classList.contains('visible'), true);
  assert.equal(overflowBtn.classList.contains('has-docs'), true);
  assert.equal(overflowBtn.style.display, 'none');

  // Remove the doc
  docs.clear();
  _syncDocIndicator();
  assert.equal(docInd.classList.contains('visible'), false);
  assert.equal(overflowBtn.classList.contains('has-docs'), false);
  assert.equal(overflowBtn.style.display, '');
  assert.deepEqual(sessionHasDocsCalls, [['s1', false], ['s1', true], ['s1', false]]);
});

test('clicking #doc-indicator-btn toggles the document panel from closed, minimized, and open states', async () => {
  const appJs = await readRepoFile('static/app.js');
  const start = appJs.indexOf("const overflowDocBtn = el('overflow-doc-btn');");
  const end = appJs.indexOf('// ── RAG toggle (overflow + indicator) ──', start);
  assert.ok(start !== -1 && end !== -1, 'expected document toggle wiring in static/app.js');
  const wiringCode = appJs.slice(start, end);

  const overflowBtn = makeEl('overflow-doc-btn');
  const docInd = makeEl('doc-indicator-btn', ['visible']);
  const elements = new Map([
    ['overflow-doc-btn', overflowBtn],
    ['doc-indicator-btn', docInd],
  ]);

  let panelOpen = false;
  const calls = [];
  const toggleState = {};

  const sandbox = {
    el: (id) => elements.get(id) || null,
    bringOpenDocumentToFrontOnMobile: () => false,
    documentModule: {
      isPanelOpen: () => panelOpen,
      closePanel: () => { panelOpen = false; calls.push('closePanel'); },
      loadSessionDocs: (sid, opts) => { panelOpen = true; calls.push(['loadSessionDocs', sid, opts]); },
      ensureDocPanel: () => { panelOpen = true; calls.push('ensureDocPanel'); },
    },
    sessionModule: {
      getCurrentSessionId: () => 'chat-1',
      hasPendingChat: () => false,
    },
    loadToggleState: () => ({ ...toggleState }),
    saveToggleState: (st) => { Object.assign(toggleState, st); },
  };

  vm.runInNewContext(wiringCode, sandbox);

  // Closed -> click opens panel
  docInd.click();
  assert.equal(panelOpen, true);
  assert.equal(overflowBtn.classList.contains('active'), true);
  assert.equal(toggleState.doc, true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), ['loadSessionDocs', 'chat-1', { forceOpen: true }]);

  // Open -> click closes panel
  docInd.click();
  assert.equal(panelOpen, false);
  assert.equal(overflowBtn.classList.contains('active'), false);
  assert.equal(toggleState.doc, false);
  assert.equal(calls.at(-1), 'closePanel');

  // Minimized (isPanelOpen() is false) -> click reopens panel
  panelOpen = false;
  docInd.click();
  assert.equal(panelOpen, true);
  assert.equal(toggleState.doc, true);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), ['loadSessionDocs', 'chat-1', { forceOpen: true }]);
});

test('selectSession updates #doc-indicator-btn and #overflow-doc-btn when switching between chats', async () => {
  const sessionsJs = await readRepoFile('static/js/sessions.js');
  const docBlockMatch = sessionsJs.match(
    /if \(window\.documentModule\) \{[\s\S]*?const docInd = document\.getElementById\('doc-indicator-btn'\);[\s\S]*?\n    \}/
  );
  assert.ok(docBlockMatch, 'expected document panel sync block in selectSession');
  const docBlock = docBlockMatch[0];

  const overflowBtn = makeEl('overflow-doc-btn');
  const docInd = makeEl('doc-indicator-btn');
  const elements = new Map([
    ['overflow-doc-btn', overflowBtn],
    ['doc-indicator-btn', docInd],
  ]);

  const events = [];
  const sessions = [
    { id: 'with-docs', has_documents: true },
    { id: 'no-docs', has_documents: false },
  ];
  const sandbox = {
    window: {
      documentModule: {
        loadSessionDocs: (sid, opts) => events.push(['load', sid, opts]),
        closePanel: () => events.push(['close']),
      },
    },
    document: { getElementById: (id) => elements.get(id) || null },
    localStorage: { getItem: () => null },
    setTimeout: (fn) => fn(),
    sessions,
    id: 'with-docs',
  };

  // Switch to chat with docs
  vm.runInNewContext(docBlock, sandbox);
  assert.equal(docInd.classList.contains('visible'), true);
  assert.equal(overflowBtn.classList.contains('has-docs'), true);
  assert.equal(overflowBtn.style.display, 'none');
  assert.deepEqual(JSON.parse(JSON.stringify(events.at(-1))), ['load', 'with-docs', { restoreMode: true }]);

  // Switch to chat without docs
  sandbox.id = 'no-docs';
  vm.runInNewContext(docBlock, sandbox);
  assert.equal(docInd.classList.contains('visible'), false);
  assert.equal(overflowBtn.classList.contains('has-docs'), false);
  assert.equal(overflowBtn.style.display, '');
  assert.deepEqual(events.at(-1), ['close']);

  // Switch back to chat with docs
  sandbox.id = 'with-docs';
  vm.runInNewContext(docBlock, sandbox);
  assert.equal(docInd.classList.contains('visible'), true);
  assert.equal(overflowBtn.style.display, 'none');
});

test('can_use_documents === false privilege gate hides #doc-indicator-btn in app.js and init.js', async () => {
  const appJs = await readRepoFile('static/app.js');
  const gateMatch = appJs.match(/if \(!p\.can_use_documents\) \{[\s\S]*?\n        \}/);
  assert.ok(gateMatch, 'expected can_use_documents privilege gate in static/app.js');

  const overflowBtn = makeEl('overflow-doc-btn');
  const docInd = makeEl('doc-indicator-btn', ['visible']);
  const elements = new Map([
    ['overflow-doc-btn', overflowBtn],
    ['doc-indicator-btn', docInd],
  ]);

  vm.runInNewContext(gateMatch[0], {
    p: { can_use_documents: false },
    document: { getElementById: (id) => elements.get(id) || null },
  });

  assert.equal(overflowBtn.style.display, 'none');
  assert.equal(docInd.style.display, 'none');

  const initJs = await readRepoFile('static/js/init.js');
  assert.match(initJs, /hideOn\([^)]*#doc-indicator-btn[^)]*privs\.can_use_documents\)/);
});
