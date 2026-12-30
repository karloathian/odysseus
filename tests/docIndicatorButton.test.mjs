import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..');

async function readRepoFile(relPath) {
  return fs.readFile(path.join(repoRoot, relPath), 'utf8');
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

test('selectSession restores overflow-doc-btn visibility when switching to a chat without documents', async () => {
  const sessionsJs = await readRepoFile('static/js/sessions.js');
  const docBlockMatch = sessionsJs.match(
    /if \(window\.documentModule\) \{[\s\S]*?const docInd = document\.getElementById\('doc-indicator-btn'\);[\s\S]*?\}/
  );
  assert.ok(docBlockMatch, 'expected document panel sync block in selectSession');
  const docBlock = docBlockMatch[0];
  assert.match(docBlock, /docInd\.classList\.toggle\('visible',\s*hasDocs\)/);
  assert.match(docBlock, /docBtn\.style\.display\s*=\s*hasDocs\s*\?\s*'none'\s*:\s*''/);
});

test('app.js wires #doc-indicator-btn click to toggle document panel via #overflow-doc-btn', async () => {
  const appJs = await readRepoFile('static/app.js');
  assert.match(
    appJs,
    /const docIndicatorBtn = el\('doc-indicator-btn'\);[\s\S]{0,200}docIndicatorBtn\.addEventListener\('click',\s*\(\) => \{[\s\S]{0,120}el\('overflow-doc-btn'\)[\s\S]{0,60}\.click\(\);/
  );
});

test('CSS keeps #doc-indicator-btn hidden by default, inline-flex when .visible on desktop, and hidden on mobile', async () => {
  const css = await readRepoFile('static/css/01-agent-chat.css');
  assert.match(css, /#doc-indicator-btn\s*\{\s*display:\s*none\s*!important;\s*\}/);
  assert.match(css, /#doc-indicator-btn\.visible\s*\{\s*display:\s*inline-flex\s*!important;\s*\}/);
  assert.match(css, /@media\s*\(max-width:\s*768px\)\s*\{[\s\S]*?#doc-indicator-btn,\s*#doc-indicator-btn\.visible\s*\{\s*display:\s*none\s*!important;\s*\}/);
});
