// frontend/src/features/documents/application/documentSession.js
/**
 * Document session persistence and tab adoption.
 * Handles per-session localStorage keys, visibility state, and tab registration.
 */

import { docs, _closingDocs, registerDocument, releaseClosingDraft } from './documentState.js';

export const _docOpenKey = (sessionId) => 'odysseus-doc-open-' + sessionId;
export const _docMinimizedKey = (sessionId) => 'odysseus-doc-minimized-' + sessionId;
export const _docActiveKey = (sessionId) => 'odysseus-doc-active-' + sessionId;

export function _getSessionActiveDocId(sessionId, sessionModule = null) {
  if (!sessionId) return null;
  const sessions = sessionModule?.getSessions?.();
  if (!Array.isArray(sessions)) return null;
  return sessions.find(s => s.id === sessionId)?.active_document_id || null;
}

export function _syncLocalSessionActiveDoc(sessionId, docId, sessionModule = null) {
  if (!sessionId) return;
  const sessions = sessionModule?.getSessions?.();
  if (!Array.isArray(sessions)) return;
  const session = sessions.find(s => s.id === sessionId);
  if (session) session.active_document_id = docId || null;
}

export function _persistActiveDocToSession(sessionId, docId, { apiBase = '', sessionModule = null, fetchFn = globalThis.fetch } = {}) {
  if (!sessionId) return null;
  const normalized = docId || null;
  _syncLocalSessionActiveDoc(sessionId, normalized, sessionModule);
  if (typeof fetchFn !== 'function') return null;
  const body = new FormData();
  body.append('active_document_id', normalized ?? '');
  return Promise.resolve(fetchFn(`${apiBase}/api/session/${encodeURIComponent(sessionId)}`, {
    method: 'PATCH',
    credentials: 'same-origin',
    body,
  })).catch(() => {});
}

export function _resolveActiveDocTarget(activeDocs, sessionId, { apiBase = '', sessionModule = null, fetchFn = globalThis.fetch } = {}) {
  const rememberedDocId = localStorage.getItem(_docActiveKey(sessionId));
  const backendDocId = _getSessionActiveDocId(sessionId, sessionModule);
  if (!Array.isArray(activeDocs) || activeDocs.length === 0) {
    if (rememberedDocId) localStorage.removeItem(_docActiveKey(sessionId));
    if (backendDocId) _persistActiveDocToSession(sessionId, null, { apiBase, sessionModule, fetchFn });
    return null;
  }
  const target = (backendDocId && activeDocs.find(doc => doc.id === backendDocId))
    || activeDocs.find(doc => doc.id === rememberedDocId) || activeDocs[0];
  if (rememberedDocId && target.id !== rememberedDocId) {
    localStorage.removeItem(_docActiveKey(sessionId));
  }
  if (backendDocId && target.id !== backendDocId) {
    _persistActiveDocToSession(sessionId, target.id, { apiBase, sessionModule, fetchFn });
  }
  if (sessionId && target.id) {
    localStorage.setItem(_docActiveKey(sessionId), target.id);
  }
  return target;
}

export function _forgetActiveDoc(sessionId, docId, opts = {}) {
  if (!sessionId) return;
  const localMatches = localStorage.getItem(_docActiveKey(sessionId)) === docId;
  if (localMatches) localStorage.removeItem(_docActiveKey(sessionId));
  const backendMatches = _getSessionActiveDocId(sessionId, opts.sessionModule) === docId;
  if (opts.sessionModule && backendMatches) {
    _persistActiveDocToSession(sessionId, null, opts);
  }
}

export function _markDocVisibleState(sessionId, state) {
  if (!sessionId) return;
  if (state === 'open') {
    localStorage.setItem(_docOpenKey(sessionId), '1');
    localStorage.removeItem(_docMinimizedKey(sessionId));
  } else if (state === 'minimized') {
    localStorage.removeItem(_docOpenKey(sessionId));
    localStorage.setItem(_docMinimizedKey(sessionId), '1');
  } else {
    localStorage.removeItem(_docOpenKey(sessionId));
    localStorage.removeItem(_docMinimizedKey(sessionId));
  }
}

export function addDocToTabs(doc, sessionId) {
  const existing = docs.get(doc.id) || _closingDocs.get(doc.id);
  if (existing && (existing._visualSyncBlocked || ['dirty', 'saving', 'error'].includes(existing._saveState))) {
    registerDocument(existing);
    releaseClosingDraft(doc.id);
    return;
  }
  const adopted = Object.assign(existing || {}, {
    id: doc.id,
    title: doc.title || '',
    language: doc.language || '',
    content: doc.current_content ?? doc.content ?? '',
    _persistedContent: doc.current_content ?? doc.content ?? '',
    version: doc.version_count || 1,
    sessionId: sessionId || doc.session_id,
    userSetLanguage: !!doc.language,
    _composeAtts: existing?._composeAtts,
    _skipLocalDraftOnce: !!doc._skipLocalDraftOnce,
    sourceEmailUid: doc.source_email_uid || null,
    sourceEmailFolder: doc.source_email_folder || null,
    sourceEmailAccountId: doc.source_email_account_id || null,
    sourceEmailMessageId: doc.source_email_message_id || null
  });
  recoverMarkdownDraft(adopted);
  registerDocument(adopted);
}

// Tab-scoped recovery follows the existing server-authorized document/session
// identity. Email composition retains its own, separate local draft contract.
const markdownDraftPrefix = 'odysseus.document.markdownDraft.v1:';
const markdownDraftSessionKey = 'odysseus.document.draft-session';
const markdownDraftKey = doc => doc?.id && doc?.sessionId
  ? `${markdownDraftPrefix}${encodeURIComponent(doc.sessionId)}:${encodeURIComponent(doc.id)}` : '';

export function initMarkdownDraftSession(logoutMarker) {
  try {
    if (sessionStorage.getItem(markdownDraftSessionKey) === logoutMarker) return;
    // A tab may have inherited its opener's storage without loading the app
    // when logout happened. Purge that recovery before any document is adopted.
    for (let index = sessionStorage.length - 1; index >= 0; index--) {
      const key = sessionStorage.key(index);
      if (key?.startsWith(markdownDraftPrefix)) sessionStorage.removeItem(key);
    }
    if (logoutMarker === null) sessionStorage.removeItem(markdownDraftSessionKey);
    else sessionStorage.setItem(markdownDraftSessionKey, logoutMarker);
  } catch (_) {}
}

export function clearMarkdownDraft(doc) {
  const key = markdownDraftKey(doc);
  if (!key) return;
  try { sessionStorage.removeItem(key); } catch (_) {}
}

// Acknowledged logout permanently closes draft recovery in this page. Pending
// and failed requests keep the ordinary write and unload behavior.
let draftSessionEnded = false;

export function endMarkdownDraftPersistence() {
  draftSessionEnded = true;
}

export function persistMarkdownDraft(doc) {
  if (doc?.language !== 'markdown') return true;
  if (draftSessionEnded) return false;
  const key = markdownDraftKey(doc);
  if (!key) return false;
  try {
    if (!doc._visualSyncBlocked && doc.content === doc._persistedContent) {
      sessionStorage.removeItem(key);
    } else {
      sessionStorage.setItem(key, JSON.stringify({
        id: doc.id, sessionId: doc.sessionId, content: doc.content,
        baseContent: doc._persistedContent ?? doc._visualBaselineMarkdown ?? '',
        visualBase: doc._visualBaselineMarkdown ?? doc.content,
        visualHtml: doc._visualSyncBlocked ? doc._visualDraftHtml : null,
        reasons: doc._visualCompatReasons,
      }));
    }
    doc._markdownRecoveryStored = true;
    return true;
  } catch (_) {
    doc._markdownRecoveryStored = false;
    return false;
  }
}

function recoverMarkdownDraft(doc) {
  if (doc.language !== 'markdown' || draftSessionEnded) return;
  const key = markdownDraftKey(doc);
  if (!key) return;
  try {
    const draft = JSON.parse(sessionStorage.getItem(key) || 'null');
    if (!draft || draft.id !== doc.id || draft.sessionId !== doc.sessionId
        || typeof draft.content !== 'string' || typeof draft.baseContent !== 'string') return;
    if (draft.visualHtml == null && draft.content === doc.content) {
      clearMarkdownDraft(doc);
      return;
    }
    const conflict = doc.content !== draft.baseContent && doc.content !== draft.content;
    if (!conflict) doc.content = draft.content;
    doc._saveState = 'dirty';
    doc._editRevision = (doc._editRevision || 0) + 1;
    doc._markdownRecoveryStored = true;
    if (typeof draft.visualHtml === 'string' || conflict) {
      doc._saveState = 'blocked';
      doc._visualSyncBlocked = true;
      doc._visualDraftHtml = typeof draft.visualHtml === 'string' ? draft.visualHtml : null;
      doc._visualBaselineMarkdown = typeof draft.visualBase === 'string' ? draft.visualBase : draft.content;
      doc._visualRecoveryMarkdown = draft.content;
      doc._visualCompatReasons = conflict
        ? ['the server changed while this local draft was pending; copy your draft before discarding it']
        : Array.isArray(draft.reasons) ? draft.reasons.filter(reason => typeof reason === 'string') : ['recovered visual formatting cannot be saved'];
    }
  } catch (_) {
    // Unreadable recovery never replaces a server-authorized document.
  }
}

export function guardMarkdownDraftUnload(event) {
  // An explicit logout navigates away on purpose and discards local state.
  if (draftSessionEnded) return;
  let hasUnsavedChanges = false;
  for (const doc of [...docs.values(), ..._closingDocs.values()]) {
    if (doc.language !== 'markdown' || (!doc._visualSyncBlocked && !['dirty', 'saving', 'error'].includes(doc._saveState))) continue;
    persistMarkdownDraft(doc);
    // Tab storage survives reload but is removed when the browser tab closes.
    // beforeunload cannot distinguish those operations, so retain the warning
    // until the current content and formatting have actually been saved.
    if (doc._visualSyncBlocked || doc.content !== doc._persistedContent) hasUnsavedChanges = true;
  }
  if (hasUnsavedChanges) {
    event.preventDefault();
    event.returnValue = true;
  }
}
