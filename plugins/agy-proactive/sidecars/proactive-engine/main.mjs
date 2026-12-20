#!/usr/bin/env node
/**
 * Role: Zero-Dependency Node.js Proactive Sidecar Server (`main.mjs` v1.8.1).
 * Purpose: Monitors internal Antigravity (`agy`) session completeness audits
 *   (`${PLUGIN_DATA}/proactive/session_audits.jsonl` + `product.v1.ConversationService`)
 *   and an opt-in action-only Gmail connector (`gmailConnectorEnabled`, default `false`
 *   with zero network/OAuth calls until enabled). Gates candidates via
 *   `proactive_editorial_gate.py` (with pure-JS fallback), serves the SIDEBAR + AUX_PANE
 *   Inbox UI, streams SSE state updates, and stages reversible Gmail Drafts
 *   (`users.drafts.create`, never auto-send).
 * How It Is Used: Launched by Antigravity SidecarManager via `sidecar.json`,
 *   or verified via `node plugins/agy-proactive/sidecars/proactive-engine/main.mjs --self-test`.
 */

import crypto from 'node:crypto';
import { execFileSync, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const BIND_HOST = '127.0.0.1';
const GMAIL_CACHE_TTL_MS = 15 * 60 * 1000;
const IDLE_SLEEP_MS = 4 * 60 * 60 * 1000;
const INACTIVITY_AUTO_PAUSE_MS = 7 * 24 * 60 * 60 * 1000;
const MAX_EXPLICIT_CHARS = 4000;
const MAX_LEARNED_CHARS = 2500;

function isTruthyEnv(val) {
  return ['1', 'true', 'yes', 'on'].includes(String(val || '').trim().toLowerCase());
}

function resolveDataDir(env = process.env) {
  const rawPluginData = String(env.PLUGIN_DATA || '').trim();
  const rawExecData = String(env.ANTIGRAVITY_EXECUTABLE_DATA_DIR || '').trim();
  const base =
    rawPluginData && !rawPluginData.includes('${PLUGIN_DATA}')
      ? rawPluginData
      : rawExecData || path.join(os.homedir(), '.gemini', 'antigravity', 'data', 'agy-proactive');
  const pdir = path.join(base, 'proactive');
  fs.mkdirSync(pdir, { recursive: true });
  return pdir;
}

function resolveEditorialGatePath(env = process.env) {
  const candidates = [
    env.PLUGIN_ROOT && !env.PLUGIN_ROOT.includes('${PLUGIN_ROOT}')
      ? path.join(env.PLUGIN_ROOT, 'src', 'autonomy_engine', 'proactive_editorial_gate.py')
      : '',
    path.resolve(__dirname, '..', '..', 'src', 'autonomy_engine', 'proactive_editorial_gate.py'),
    path.resolve(__dirname, '..', '..', '..', '..', 'src', 'autonomy_engine', 'proactive_editorial_gate.py'),
  ].filter(Boolean);
  for (const cand of candidates) {
    if (fs.existsSync(cand)) return cand;
  }
  return '';
}

function resolveWorkspaceTokensPath(env = process.env) {
  const candidates = [
    env.AGY_GMAIL_TOKENS_PATH || '',
    env.PLUGIN_ROOT && !env.PLUGIN_ROOT.includes('${PLUGIN_ROOT}')
      ? path.join(env.PLUGIN_ROOT, 'src', 'mcp_google_workspace', 'tokens.json')
      : '',
    path.resolve(__dirname, '..', '..', 'src', 'mcp_google_workspace', 'tokens.json'),
    path.resolve(__dirname, '..', '..', '..', '..', 'src', 'mcp_google_workspace', 'tokens.json'),
  ].filter(Boolean);
  for (const cand of candidates) {
    if (fs.existsSync(cand)) return cand;
  }
  return '';
}

function httpRequestJson(urlStr, { method = 'GET', headers = {}, body = null, timeoutMs = 15000 } = {}) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlStr);
    const mod = u.protocol === 'https:' ? https : http;
    const reqHeaders = { ...headers };
    const bodyStr = body === null ? null : typeof body === 'string' ? body : JSON.stringify(body);
    if (bodyStr !== null) {
      reqHeaders['Content-Length'] = Buffer.byteLength(bodyStr);
    }
    const req = mod.request(
      {
        hostname: u.hostname,
        port: u.port || (u.protocol === 'https:' ? 443 : 80),
        path: u.pathname + u.search,
        method,
        headers: reqHeaders,
        timeout: timeoutMs,
      },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          const raw = Buffer.concat(chunks).toString('utf8');
          if (res.statusCode >= 400) {
            reject(new Error(`HTTP ${res.statusCode}: ${raw.slice(0, 240)}`));
            return;
          }
          try {
            resolve(raw.trim() ? JSON.parse(raw) : {});
          } catch {
            resolve({ raw });
          }
        });
      }
    );
    req.on('error', reject);
    req.on('timeout', () => req.destroy(new Error('request_timeout')));
    if (bodyStr !== null) req.write(bodyStr);
    req.end();
  });
}

function sanitizeHeaderValue(val) {
  return String(val || '').replace(/[\r\n]+/g, ' ').trim();
}

function encodeRawEmail({ to, subject, body, inReplyTo }) {
  const lines = [
    `To: ${sanitizeHeaderValue(to)}`,
    'Content-Type: text/plain; charset=utf-8',
    'MIME-Version: 1.0',
    `Subject: ${sanitizeHeaderValue(subject)}`,
  ];
  if (inReplyTo) {
    const ref = sanitizeHeaderValue(inReplyTo);
    lines.push(`In-Reply-To: ${ref}`);
    lines.push(`References: ${ref}`);
  }
  lines.push('', String(body || ''));
  return Buffer.from(lines.join('\r\n'))
    .toString('base64')
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '');
}

function parsePreferencesMarkdown(rawMd) {
  const lines = String(rawMd || '').split(/\r?\n/);
  const exp = [];
  const lrn = [];
  let section = '';
  for (const line of lines) {
    const s = line.trim().toLowerCase();
    if (s === '## explicit rules') {
      section = 'explicit';
      continue;
    }
    if (s === '## learned preferences') {
      section = 'learned';
      continue;
    }
    if (s.startsWith('## ')) {
      section = '';
      continue;
    }
    if (section === 'explicit') exp.push(line);
    if (section === 'learned') lrn.push(line);
  }
  const explicit_rules = exp.join('\n').trim().slice(0, MAX_EXPLICIT_CHARS);
  const learned_preferences = lrn.join('\n').trim().slice(0, MAX_LEARNED_CHARS);
  const skip_terms = [];
  const focus_terms = [];
  for (const [blk, allowFocus] of [
    [explicit_rules, true],
    [learned_preferences, false],
  ]) {
    for (const line of blk.split(/\r?\n/)) {
      const cleaned = line.trim().toLowerCase().replace(/^[-*•]\s*/, '');
      const mSkip = cleaned.match(/^(?:skip|ignore|mute|hide|avoid)\s*:?\s*(.+)$/);
      if (mSkip && mSkip[1].trim().length >= 3) {
        skip_terms.push(mSkip[1].trim().replace(/^["']|["']$/g, ''));
        continue;
      }
      if (allowFocus) {
        const mFocus = cleaned.match(/^(?:focus|prioritize|watch|highlight)\s*:?\s*(.+)$/);
        if (mFocus && mFocus[1].trim().length >= 3) {
          focus_terms.push(mFocus[1].trim().replace(/^["']|["']$/g, ''));
        }
      }
    }
  }
  return {
    explicit_rules,
    learned_preferences,
    skip_terms: [...new Set(skip_terms)].sort(),
    focus_terms: [...new Set(focus_terms)].sort(),
  };
}

function renderPreferencesMarkdown(explicitRules, learnedPrefs) {
  const exp = String(explicitRules || '').trim().slice(0, MAX_EXPLICIT_CHARS);
  const lrn = String(learnedPrefs || '').trim().slice(0, MAX_LEARNED_CHARS);
  return (
    '# Proactive Preferences (Sessions + Opt-In Gmail)\n\n' +
    '## Explicit Rules\n' +
    (exp || '- Focus: incomplete coding sessions and action-required emails') +
    '\n\n## Learned Preferences\n' +
    (lrn || '- (No learned suppressions yet)') +
    '\n'
  );
}

function reduceLatestAudits(audits) {
  const byCid = new Map();
  (audits || []).forEach((raw, idx) => {
    if (!raw || typeof raw !== 'object') return;
    const cid = String(raw.conversationId || raw.conversation_id || '').trim();
    if (!cid) return;
    const ts = Number(raw.timestampMs || raw.timestamp_ms || 0) || 0;
    const prev = byCid.get(cid);
    if (!prev || ts > prev.ts || (ts === prev.ts && idx >= prev.idx)) {
      byCid.set(cid, { ts, idx, record: raw });
    }
  });
  return [...byCid.values()].map((v) => v.record);
}

function computeSignalFingerprint(
  sessions,
  gmailUnread,
  gmailSent,
  sessionAudits = [],
  gmailConnectorEnabled = false
) {
  const latestAudits = reduceLatestAudits(sessionAudits);
  const payload = {
    gmail_connector_enabled: Boolean(gmailConnectorEnabled),
    sessions: (sessions || [])
      .map((s) => ({
        id: String(s?.id || ''),
        runState: String(s?.state?.runState || s?.runState || ''),
        updateTime: String(s?.state?.updateTime || s?.updateTime || ''),
        archived: Boolean(s?.annotations?.archived || s?.archived || false),
      }))
      .sort((a, b) => a.id.localeCompare(b.id)),
    session_audits: latestAudits
      .map((a) => ({
        conversationId: String(a.conversationId || ''),
        complete: Boolean(a.complete),
        timestampMs: Number(a.timestampMs || 0) || 0,
        gaps: Array.isArray(a.gaps) ? a.gaps.map(String) : [],
      }))
      .sort((a, b) => a.conversationId.localeCompare(b.conversationId)),
    gmail_unread: gmailConnectorEnabled
      ? (gmailUnread || [])
          .map((m) => ({ id: String(m?.id || ''), threadId: String(m?.threadId || ''), date: String(m?.date || '') }))
          .sort((a, b) => (a.threadId + a.id).localeCompare(b.threadId + b.id))
      : [],
    gmail_sent: gmailConnectorEnabled
      ? (gmailSent || [])
          .map((m) => ({ id: String(m?.id || ''), threadId: String(m?.threadId || '') }))
          .sort((a, b) => (a.threadId + a.id).localeCompare(b.threadId + b.id))
      : [],
  };
  return crypto.createHash('sha256').update(JSON.stringify(payload)).digest('hex');
}

function jsClassifyGmail(sender, subject, snippet, skipTerms) {
  const combined = `${sender} ${subject} ${snippet}`.toLowerCase();
  const body = `${subject}. ${snippet}`;
  if (/no-?reply@|donotreply@|do-not-reply@|newsletter@|mailer-daemon@|notifications@|digest@|receipts@|calendar-notification@/.test(combined)) {
    return null;
  }
  if (skipTerms.some((t) => combined.includes(t))) return null;
  if (/\bno\s+action\s+(?:needed|required|necessary)\b/i.test(body)) return null;
  if (/^\s*(?:thanks|thank\s+you|got\s+it|sounds\s+good|noted|cheers)[!.,\s]*$/i.test(snippet) && !subject.includes('?')) {
    return null;
  }

  const patterns = [
    ['approve', /\b(?:approve|approval|sign[- ]?off|authorize)\b/i],
    ['decide', /\b(?:decide|decision|choose|pick\s+an?\s+option|final\s+call)\b/i],
    ['schedule', /\b(?:schedule|reschedule|availability|time\s+slot|book\s+a\s+(?:call|meeting))\b/i],
    ['review', /\b(?:review|ptal|take\s+a\s+look|feedback|comment\s+on)\b/i],
    ['task', /\b(?:action\s+required|please\s+(?:send|share|update|complete|submit|provide|fix)|need(?:s)?\s+you\s+to)\b/i],
    ['reply', /\b(?:confirm|let\s+me\s+know|please\s+reply|rsvp|can\s+you|could\s+you|would\s+you)\b/i],
  ];
  let actionType = '';
  for (const [k, re] of patterns) {
    if (re.test(body)) {
      actionType = k;
      break;
    }
  }
  if (!actionType && (subject.includes('?') || snippet.includes('?'))) {
    actionType = 'reply';
  }
  if (!actionType) return null;

  const deadlineMatch = body.match(/\b((?:by|before|due)\s+(?:eod|cob|today|tomorrow|monday|tuesday|wednesday|thursday|friday|\d{1,2}(?::\d{2})?\s*(?:am|pm))|asap)\b/i);
  const deadlineHint = deadlineMatch ? deadlineMatch[1].trim() : '';
  const verbMap = { approve: 'Approve', reply: 'Reply', review: 'Review', decide: 'Decide', schedule: 'Schedule', task: 'Complete' };
  const cleanSubj = subject.replace(/^(?:(?:re|fwd|fw)\s*:\s*)+/i, '').trim();
  const actionSummary = `${verbMap[actionType] || 'Handle'} (${cleanSubj || 'email'}): ${snippet.slice(0, 100)}`.slice(0, 150);
  return { actionType, actionSummary, deadlineHint };
}

function jsFallbackEvaluate(
  sessions,
  gmailUnread,
  gmailSent,
  prefsMd,
  allowGmailDrafts,
  maxItems,
  { gmailConnectorEnabled = false, sessionAudits = [] } = {}
) {
  const prefs = parsePreferencesMarkdown(prefsMd);
  const sentThreads = new Set(
    gmailConnectorEnabled ? (gmailSent || []).map((m) => String(m?.threadId || '')).filter(Boolean) : []
  );
  const ready = [];
  const autoRetiredThreads = [];
  const archivedSessionIds = [];
  const autoRetiredSessions = [];
  const seenThreads = new Set();

  if (gmailConnectorEnabled) {
    for (const m of gmailUnread || []) {
      const tid = String(m?.threadId || m?.id || '');
      if (!tid || seenThreads.has(tid)) continue;
      seenThreads.add(tid);
      if (sentThreads.has(tid)) {
        autoRetiredThreads.push(tid);
        continue;
      }
      const sender = String(m?.from || '');
      const subject = String(m?.subject || '(No subject)');
      const snippet = String(m?.snippet || '');
      const cls = jsClassifyGmail(sender, subject, snippet, prefs.skip_terms);
      if (!cls) continue;
      const reSubj = subject.toLowerCase().startsWith('re:') ? subject : `Re: ${subject}`;
      ready.push({
        id: `gmail:${tid}`,
        source: 'gmail',
        kind: 'action_required',
        classification: 'action_required',
        actionType: cls.actionType,
        actionSummary: cls.actionSummary,
        deadlineHint: cls.deadlineHint,
        title: subject.slice(0, 110),
        subtitle: sender ? `From ${sender}: ${snippet.slice(0, 140)}` : snippet.slice(0, 160),
        from: sender,
        gmailMessageId: String(m?.id || ''),
        gmailThreadId: tid,
        relatedConversationId: '',
        relatedConversationTitle: '',
        priority: 80,
        confidence: 84,
        actionKind: allowGmailDrafts ? 'create_draft' : 'copy_reply',
        actionLabel: allowGmailDrafts ? 'Create Gmail Draft' : 'Draft Reply in Session',
        actionPrompt: `Action required (${cls.actionType}): ${cls.actionSummary}. Review Gmail thread ${tid} (${subject}) from ${sender} and prepare a concise reply.`,
        draftPayload: {
          to: sender,
          subject: reSubj,
          body: `Hi,\n\nThanks for your note on "${subject}". I am handling this (${cls.actionType}) and will follow up shortly.\n`,
          threadId: tid,
          inReplyTo: String(m?.messageId || ''),
        },
        status: 'ready',
        editorial_source: 'js_fallback',
      });
    }
  }

  const sessMap = new Map();
  for (const s of sessions || []) {
    const sid = String(s?.id || '');
    const tags = [...(s?.metadata?.tags || []), ...(s?.annotations?.tags || []), ...(s?.tags || [])].map((t) =>
      String(t).toLowerCase()
    );
    if (!sid) continue;
    if (tags.includes('proactive_bg') || tags.includes('proactive_internal_scan') || tags.includes('proactive_chat')) continue;
    if (s?.annotations?.archived || s?.archived) {
      archivedSessionIds.push(sid);
      autoRetiredSessions.push(sid);
      continue;
    }
    sessMap.set(sid, s);
  }
  const archivedSet = new Set(archivedSessionIds);
  const seenSids = new Set();

  for (const audit of reduceLatestAudits(sessionAudits)) {
    const cid = String(audit.conversationId || '');
    if (!cid || archivedSet.has(cid)) continue;
    seenSids.add(cid);
    if (audit.complete) {
      autoRetiredSessions.push(cid);
      continue;
    }
    const gaps = Array.isArray(audit.gaps) ? audit.gaps.map(String).filter(Boolean) : [];
    if (!gaps.length) {
      autoRetiredSessions.push(cid);
      continue;
    }
    const s = sessMap.get(cid);
    const title = String(s?.annotations?.title || s?.state?.summary || audit.title || `Session ${cid.slice(0, 8)}`);
    if (prefs.skip_terms.some((t) => title.toLowerCase().includes(t))) continue;
    ready.push({
      id: `session:${cid}`,
      source: 'session',
      kind: 'incomplete_task',
      title: title.slice(0, 110),
      subtitle: `Task incomplete · ${gaps.length} gap${gaps.length === 1 ? '' : 's'} detected`,
      gaps,
      gapKinds: Array.isArray(audit.gapKinds) ? audit.gapKinds : [],
      editedFiles: Array.isArray(audit.editedFiles) ? audit.editedFiles : [],
      auditTimestampMs: Number(audit.timestampMs || 0) || 0,
      from: '',
      gmailMessageId: '',
      gmailThreadId: '',
      relatedConversationId: cid,
      relatedConversationTitle: title,
      priority: Math.min(100, 84 + Math.min(12, 4 * gaps.length)),
      confidence: 94,
      actionKind: 'resume_incomplete',
      actionLabel: 'Prompt Session to Finish',
      actionPrompt: String(audit.suggestedPrompt || `Resume "${title}" and finish these remaining gaps: ${gaps.join('; ')}`),
      draftPayload: null,
      status: 'ready',
      editorial_source: 'js_fallback',
    });
  }

  for (const [sid, s] of sessMap.entries()) {
    if (seenSids.has(sid)) continue;
    const tags = [...(s?.metadata?.tags || []), ...(s?.annotations?.tags || []), ...(s?.tags || [])].map((t) =>
      String(t).toLowerCase()
    );
    if (!tags.includes('needs_review') && !tags.includes('waiting')) continue;
    const title = String(s?.annotations?.title || s?.state?.summary || s?.title || `Session ${sid.slice(0, 8)}`);
    if (prefs.skip_terms.some((t) => title.toLowerCase().includes(t))) continue;
    ready.push({
      id: `session:${sid}`,
      source: 'session',
      kind: 'followup',
      title: title.slice(0, 110),
      subtitle: `${s?.state?.runState || s?.runState || 'RUN_STATE_IDLE'} · Updated ${s?.state?.updateTime || s?.updateTime || 'recently'}`,
      gaps: [],
      editedFiles: [],
      from: '',
      gmailMessageId: '',
      gmailThreadId: '',
      relatedConversationId: sid,
      relatedConversationTitle: title,
      priority: 74,
      confidence: 80,
      actionKind: 'open_session',
      actionLabel: 'Continue Session',
      actionPrompt: `Summarize current progress and next action for session "${title}".`,
      draftPayload: null,
      status: 'ready',
      editorial_source: 'js_fallback',
    });
  }

  return {
    gate_mode: 'js_fallback',
    gmail_connector_enabled: Boolean(gmailConnectorEnabled),
    fingerprint: computeSignalFingerprint(sessions, gmailUnread, gmailSent, sessionAudits, gmailConnectorEnabled),
    ready: ready.slice(0, maxItems),
    held: ready.slice(maxItems),
    dropped_count: 0,
    auto_retired_threads: autoRetiredThreads,
    auto_retired_sessions: [...new Set(autoRetiredSessions)],
    archived_session_ids: archivedSessionIds,
  };
}

export class ProactiveSidecarEngine {
  constructor(env = process.env) {
    this.env = { ...env };
    this.dataDir = resolveDataDir(this.env);
    this.statePath = path.join(this.dataDir, 'state.json');
    this.prefsPath = path.join(this.dataDir, 'preferences.md');
    this.auditsPath = path.join(this.dataDir, 'session_audits.jsonl');
    this.editorialGatePy = resolveEditorialGatePath(this.env);
    this.gmailCache = { ts: 0, unread: [], sent: [] };
    this.sseClients = new Set();
    this.state = this._loadState();
  }

  _defaultState() {
    const envGmail = isTruthyEnv(this.env.AGY_PROACTIVE_GMAIL_CONNECTOR);
    return {
      schemaVersion: 2,
      scope: envGmail ? ['sessions', 'gmail'] : ['sessions'],
      paused: false,
      gmailConnectorEnabled: envGmail,
      allowGmailDrafts: true,
      maxVisibleItems: 3,
      maxPreparedItems: 10,
      scanIntervalMinutes: 15,
      lastHumanActivityMs: Date.now(),
      lastScanIso: null,
      lastFingerprint: '',
      lastGateMode: 'idle',
      degradedSources: [],
      items: [],
      resolved: [],
    };
  }

  _loadState() {
    if (!fs.existsSync(this.statePath)) return this._defaultState();
    try {
      const parsed = JSON.parse(fs.readFileSync(this.statePath, 'utf8'));
      const merged = { ...this._defaultState(), ...parsed };
      if (!('gmailConnectorEnabled' in parsed)) {
        merged.gmailConnectorEnabled = isTruthyEnv(this.env.AGY_PROACTIVE_GMAIL_CONNECTOR);
      } else {
        merged.gmailConnectorEnabled = Boolean(parsed.gmailConnectorEnabled);
      }
      merged.scope = merged.gmailConnectorEnabled ? ['sessions', 'gmail'] : ['sessions'];
      return merged;
    } catch {
      return this._defaultState();
    }
  }

  _saveState() {
    this.state.scope = this.state.gmailConnectorEnabled ? ['sessions', 'gmail'] : ['sessions'];
    const tmp = path.join(this.dataDir, `.state.${process.pid}.${Date.now()}.tmp`);
    fs.writeFileSync(tmp, JSON.stringify(this.state, null, 2) + '\n', 'utf8');
    fs.renameSync(tmp, this.statePath);
    this._broadcastState();
  }

  loadPrefsText() {
    if (fs.existsSync(this.prefsPath)) {
      return fs.readFileSync(this.prefsPath, 'utf8');
    }
    return renderPreferencesMarkdown('', '');
  }

  savePrefsText(text) {
    const tmp = path.join(this.dataDir, `.prefs.${process.pid}.${Date.now()}.tmp`);
    fs.writeFileSync(tmp, text, 'utf8');
    fs.renameSync(tmp, this.prefsPath);
    this._broadcastState();
  }

  loadSessionAudits() {
    if (!fs.existsSync(this.auditsPath)) return [];
    try {
      const raw = fs.readFileSync(this.auditsPath, 'utf8');
      const records = [];
      for (const line of raw.split(/\r?\n/)) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        try {
          const parsed = JSON.parse(trimmed);
          if (parsed && typeof parsed === 'object') records.push(parsed);
        } catch {
          // ignore partial/malformed JSONL line
        }
      }
      return reduceLatestAudits(records);
    } catch {
      return [];
    }
  }

  _wakeExpiredSnoozes(nowMs = Date.now()) {
    let changed = false;
    for (const item of this.state.items) {
      if (item.status === 'snoozed' && item.snoozedUntilMs && item.snoozedUntilMs <= nowMs) {
        item.status = 'ready';
        delete item.snoozedUntilMs;
        changed = true;
      }
    }
    return changed;
  }

  evaluatePresence(nowMs = Date.now()) {
    const idleMs = Math.max(0, nowMs - Number(this.state.lastHumanActivityMs || nowMs));
    if (idleMs >= INACTIVITY_AUTO_PAUSE_MS) {
      return { state: 'auto_paused_7d', idleMs, shouldScan: false };
    }
    if (idleMs >= IDLE_SLEEP_MS) {
      return { state: 'idle_sleep', idleMs, shouldScan: false };
    }
    return { state: 'active', idleMs, shouldScan: true };
  }

  getSnapshot() {
    this._wakeExpiredSnoozes();
    const ready = this.state.items.filter((i) => i.status === 'ready').length;
    const incompleteSessions = this.state.items.filter((i) => i.status === 'ready' && i.kind === 'incomplete_task').length;
    const snoozed = this.state.items.filter((i) => i.status === 'snoozed').length;
    const resolved = this.state.resolved.length;
    const gmailOn = Boolean(this.state.gmailConnectorEnabled);
    return {
      schemaVersion: this.state.schemaVersion,
      scope: gmailOn ? ['sessions', 'gmail'] : ['sessions'],
      paused: Boolean(this.state.paused),
      gmailConnectorEnabled: gmailOn,
      allowGmailDrafts: Boolean(this.state.allowGmailDrafts),
      maxVisibleItems: this.state.maxVisibleItems,
      maxPreparedItems: this.state.maxPreparedItems,
      scanIntervalMinutes: this.state.scanIntervalMinutes,
      lastScanIso: this.state.lastScanIso,
      lastGateMode: this.state.lastGateMode,
      degradedSources: this.state.degradedSources,
      presence: this.evaluatePresence(),
      counts: { ready, incompleteSessions, snoozed, resolved },
      items: this.state.items,
      resolved: this.state.resolved,
      preferences: parsePreferencesMarkdown(this.loadPrefsText()),
    };
  }

  _broadcastState() {
    if (!this.sseClients.size) return;
    const payload = `event: state\ndata: ${JSON.stringify(this.getSnapshot())}\n\n`;
    for (const res of [...this.sseClients]) {
      try {
        res.write(payload);
      } catch {
        this.sseClients.delete(res);
      }
    }
  }

  async resolveGmailAccessToken() {
    if (this.env.AGY_GMAIL_ACCESS_TOKEN) {
      return String(this.env.AGY_GMAIL_ACCESS_TOKEN).trim();
    }
    const tokenUrl = this.env.AGY_OAUTH_TOKEN_URL || 'https://oauth2.googleapis.com/token';
    const tokPath = resolveWorkspaceTokensPath(this.env);
    if (tokPath) {
      const tokens = JSON.parse(fs.readFileSync(tokPath, 'utf8'));
      if (tokens.access_token && (!tokens.expiry_date || tokens.expiry_date > Date.now() + 60000)) {
        return tokens.access_token;
      }
      if (tokens.refresh_token) {
        const form = new URLSearchParams({
          client_id: this.env.GOOGLE_WORKSPACE_CLIENT_ID || tokens.client_id || '',
          client_secret: this.env.GOOGLE_WORKSPACE_CLIENT_SECRET || tokens.client_secret || '',
          refresh_token: tokens.refresh_token,
          grant_type: 'refresh_token',
        }).toString();
        const refreshed = await httpRequestJson(tokenUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: form,
        });
        if (refreshed.access_token) return refreshed.access_token;
      }
    }
    const adcPath = path.join(os.homedir(), '.config', 'gcloud', 'application_default_credentials.json');
    if (fs.existsSync(adcPath)) {
      const adc = JSON.parse(fs.readFileSync(adcPath, 'utf8'));
      if (adc.refresh_token && adc.client_id && adc.client_secret) {
        const form = new URLSearchParams({
          client_id: adc.client_id,
          client_secret: adc.client_secret,
          refresh_token: adc.refresh_token,
          grant_type: 'refresh_token',
        }).toString();
        const refreshed = await httpRequestJson(tokenUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: form,
        });
        if (refreshed.access_token) return refreshed.access_token;
      }
    }
    return '';
  }

  async fetchSessions() {
    const lsAddr = String(this.env.ANTIGRAVITY_LS_ADDRESS || '').trim();
    const csrf = String(this.env.ANTIGRAVITY_CSRF_TOKEN || '').trim();
    if (!lsAddr || !csrf) return { ok: true, sessions: [], skipped: 'no_ls_env' };
    const service = String(this.env.ANTIGRAVITY_CONV_SERVICE || 'product.v1.ConversationService').trim();
    const csrfHeader = String(this.env.ANTIGRAVITY_CSRF_HEADER || 'x-antigravity-csrf-token').trim();
    try {
      const data = await httpRequestJson(`http://${lsAddr}/${service}/ListConversations`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Connect-Protocol-Version': '1',
          [csrfHeader]: csrf,
        },
        body: { pageSize: 30, includeArchived: true },
        timeoutMs: 10000,
      });
      return { ok: true, sessions: Array.isArray(data?.conversations) ? data.conversations : [] };
    } catch (err) {
      return { ok: false, sessions: [], error: err.message };
    }
  }

  async fetchGmailSignals({ bypassCooldown = false } = {}) {
    if (!this.state.gmailConnectorEnabled) {
      return { ok: true, unread: [], sent: [], skipped: 'gmail_connector_disabled' };
    }
    const now = Date.now();
    if (!bypassCooldown && this.gmailCache.ts > 0 && now - this.gmailCache.ts < GMAIL_CACHE_TTL_MS) {
      return { ok: true, unread: this.gmailCache.unread, sent: this.gmailCache.sent, cached: true };
    }
    let token = '';
    try {
      token = await this.resolveGmailAccessToken();
    } catch (err) {
      return { ok: false, unread: [], sent: [], error: err.message };
    }
    if (!token) return { ok: true, unread: [], sent: [], skipped: 'no_gmail_credentials' };

    const apiBase = String(this.env.AGY_GMAIL_API_BASE || 'https://gmail.googleapis.com').replace(/\/+$/, '');
    const authHeaders = { Authorization: `Bearer ${token}` };
    try {
      const unreadList = await httpRequestJson(
        `${apiBase}/gmail/v1/users/me/messages?maxResults=15&q=${encodeURIComponent('is:unread newer_than:2d')}`,
        { headers: authHeaders }
      );
      const sentList = await httpRequestJson(
        `${apiBase}/gmail/v1/users/me/messages?maxResults=25&q=${encodeURIComponent('in:sent newer_than:3d')}`,
        { headers: authHeaders }
      );
      const unread = [];
      for (const m of unreadList?.messages || []) {
        const meta = await httpRequestJson(
          `${apiBase}/gmail/v1/users/me/messages/${encodeURIComponent(m.id)}?format=metadata&metadataHeaders=Subject&metadataHeaders=From&metadataHeaders=Date&metadataHeaders=Message-Id`,
          { headers: authHeaders }
        );
        const hmap = {};
        for (const h of meta?.payload?.headers || []) {
          if (h?.name) hmap[String(h.name).toLowerCase()] = String(h.value || '');
        }
        unread.push({
          id: m.id,
          threadId: meta?.threadId || m.threadId || m.id,
          from: hmap.from || '',
          subject: hmap.subject || '(No subject)',
          date: hmap.date || '',
          messageId: hmap['message-id'] || '',
          snippet: meta?.snippet || '',
        });
      }
      const sent = (sentList?.messages || []).map((m) => ({
        id: m.id,
        threadId: m.threadId || '',
      }));
      this.gmailCache = { ts: now, unread, sent };
      return { ok: true, unread, sent, cached: false };
    } catch (err) {
      return { ok: false, unread: [], sent: [], error: err.message };
    }
  }

  async createGmailDraftForItem(itemId) {
    if (!this.state.gmailConnectorEnabled) {
      return { ok: false, error: 'gmail_connector_disabled' };
    }
    if (!this.state.allowGmailDrafts) {
      return { ok: false, error: 'gmail_drafts_disabled' };
    }
    const item = this.state.items.find((x) => x.id === itemId);
    if (!item || item.source !== 'gmail' || !item.draftPayload) {
      return { ok: false, error: 'gmail_item_not_found' };
    }
    const token = await this.resolveGmailAccessToken();
    if (!token) return { ok: false, error: 'gmail_credentials_missing' };

    const apiBase = String(this.env.AGY_GMAIL_API_BASE || 'https://gmail.googleapis.com').replace(/\/+$/, '');
    const raw = encodeRawEmail(item.draftPayload);
    const msg = { raw };
    if (item.draftPayload.threadId) msg.threadId = item.draftPayload.threadId;
    const created = await httpRequestJson(`${apiBase}/gmail/v1/users/me/drafts`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        'Content-Type': 'application/json',
      },
      body: { message: msg },
    });
    item.draftId = created?.id || '';
    this.state.lastHumanActivityMs = Date.now();
    this._saveState();
    return { ok: true, draftId: item.draftId, threadId: item.gmailThreadId };
  }

  _scoreCandidates(sessions, gmailUnread, gmailSent, sessionAudits) {
    const prefsMd = this.loadPrefsText();
    const gmailEnabled = Boolean(this.state.gmailConnectorEnabled);
    if (this.editorialGatePy) {
      const proc = spawnSync('python3', ['-B', this.editorialGatePy, '--evaluate-stdin'], {
        input: JSON.stringify({
          sessions,
          gmail_unread: gmailUnread,
          gmail_sent: gmailSent,
          session_audits: sessionAudits,
          gmail_connector_enabled: gmailEnabled,
          preferences_md: prefsMd,
          allow_gmail_drafts: Boolean(this.state.allowGmailDrafts),
          max_items: this.state.maxPreparedItems,
          now_ms: Date.now(),
        }),
        encoding: 'utf8',
        timeout: 15000,
        env: { ...this.env, PYTHONDONTWRITEBYTECODE: '1' },
      });
      if (proc.status === 0 && proc.stdout && proc.stdout.trim()) {
        try {
          return JSON.parse(proc.stdout);
        } catch {
          // fall through to pure-JS fallback
        }
      }
    }
    return jsFallbackEvaluate(
      sessions,
      gmailUnread,
      gmailSent,
      prefsMd,
      Boolean(this.state.allowGmailDrafts),
      this.state.maxPreparedItems,
      { gmailConnectorEnabled: gmailEnabled, sessionAudits }
    );
  }

  async runScan({ bypassCooldown = false, force = false } = {}) {
    if (this.state.paused && !force) {
      return { ok: true, skipped: 'paused', state: this.getSnapshot() };
    }
    const presence = this.evaluatePresence();
    if (!force && !presence.shouldScan) {
      return { ok: true, skipped: presence.state, state: this.getSnapshot() };
    }

    const sessionAudits = this.loadSessionAudits();
    const [sessRes, gmailRes] = await Promise.all([
      this.fetchSessions(),
      this.fetchGmailSignals({ bypassCooldown }),
    ]);

    const degraded = [];
    if (!sessRes.ok) degraded.push(`sessions:${sessRes.error}`);
    if (!gmailRes.ok) degraded.push(`gmail:${gmailRes.error}`);
    this.state.degradedSources = degraded;

    const gmailOn = Boolean(this.state.gmailConnectorEnabled);
    const fp = computeSignalFingerprint(sessRes.sessions, gmailRes.unread, gmailRes.sent, sessionAudits, gmailOn);
    if (!force && fp === this.state.lastFingerprint) {
      this.state.lastScanIso = new Date().toISOString();
      this._saveState();
      return { ok: true, unchanged: true, fingerprint: fp, state: this.getSnapshot() };
    }

    const scored = this._scoreCandidates(sessRes.sessions, gmailRes.unread, gmailRes.sent, sessionAudits);
    const existingById = new Map(this.state.items.map((x) => [x.id, x]));
    const resolvedById = new Map(this.state.resolved.map((x) => [x.id, x]));
    const retiredThreads = new Set(scored.auto_retired_threads || []);
    const archivedSessions = new Set(scored.archived_session_ids || []);
    const autoRetiredSessions = new Set(scored.auto_retired_sessions || []);

    const merged = [];
    for (const cand of scored.ready || []) {
      const prevRes = resolvedById.get(cand.id);
      if (prevRes) {
        const hasNewerAudit =
          cand.source === 'session' &&
          Number(cand.auditTimestampMs || 0) > Number(prevRes.resolvedAtMs || 0);
        if (!hasNewerAudit) continue;
      }
      const prev = existingById.get(cand.id);
      if (prev && prev.status === 'snoozed') {
        merged.push({ ...cand, status: 'snoozed', snoozedUntilMs: prev.snoozedUntilMs });
      } else {
        merged.push(cand);
      }
    }

    // Auto-retire existing ready items only when backing source was healthy
    const healthyGmail = gmailRes.ok;
    const healthySessions = sessRes.ok;
    for (const prev of this.state.items) {
      if (merged.some((x) => x.id === prev.id)) continue;
      if (prev.source === 'gmail' && !gmailOn) {
        continue;
      }
      if (prev.source === 'gmail' && healthyGmail && retiredThreads.has(prev.gmailThreadId)) {
        this.state.resolved.unshift({ ...prev, status: 'resolved', retiredBy: 'auto', resolvedAtMs: Date.now() });
      } else if (
        prev.source === 'session' &&
        (autoRetiredSessions.has(prev.relatedConversationId) ||
          (healthySessions && archivedSessions.has(prev.relatedConversationId)))
      ) {
        this.state.resolved.unshift({ ...prev, status: 'resolved', retiredBy: 'auto', resolvedAtMs: Date.now() });
      } else if ((prev.source === 'gmail' && !healthyGmail) || (prev.source === 'session' && !healthySessions)) {
        merged.push(prev);
      }
    }

    this.state.items = merged.slice(0, this.state.maxPreparedItems);
    this.state.resolved = this.state.resolved.slice(0, 20);
    this.state.lastFingerprint = fp;
    this.state.lastGateMode = scored.gate_mode || 'deterministic';
    this.state.lastScanIso = new Date().toISOString();
    this._saveState();
    return { ok: true, unchanged: false, fingerprint: fp, state: this.getSnapshot() };
  }

  triage({ itemId, action, note = '', snoozeMinutes = 60 }) {
    this.state.lastHumanActivityMs = Date.now();
    const act = String(action || '').trim().toLowerCase();
    if (act === 'reopen') {
      const idx = this.state.resolved.findIndex((x) => x.id === itemId);
      if (idx < 0) return { ok: false, error: 'resolved_item_not_found' };
      const [item] = this.state.resolved.splice(idx, 1);
      item.status = 'ready';
      delete item.resolvedAtMs;
      this.state.items.unshift(item);
      this._saveState();
      return { ok: true, state: this.getSnapshot() };
    }

    const idx = this.state.items.findIndex((x) => x.id === itemId);
    if (idx < 0) return { ok: false, error: 'item_not_found' };
    const item = this.state.items[idx];

    if (act === 'snooze') {
      const mins = Math.max(5, Math.min(7 * 24 * 60, Number(snoozeMinutes || 60)));
      item.status = 'snoozed';
      item.snoozedUntilMs = Date.now() + mins * 60 * 1000;
    } else if (act === 'resolve' || act === 'acted') {
      this.state.items.splice(idx, 1);
      this.state.resolved.unshift({
        ...item,
        status: act === 'acted' ? 'acted' : 'resolved',
        retiredBy: act === 'acted' ? 'acted' : 'user_resolved',
        resolvedAtMs: Date.now(),
      });
      this.state.resolved = this.state.resolved.slice(0, 20);
    } else if (act === 'dismiss') {
      this.state.items.splice(idx, 1);
    } else if (act === 'not_useful') {
      this.state.items.splice(idx, 1);
      const cleaned = String(note || '').trim();
      if (cleaned) {
        const parsed = parsePreferencesMarkdown(this.loadPrefsText());
        const bullet = `- Skip: ${cleaned.slice(0, 140)}`;
        const prev = parsed.learned_preferences;
        const nextLrn = prev && !prev.includes('(No learned') ? `${prev}\n${bullet}` : bullet;
        this.savePrefsText(renderPreferencesMarkdown(parsed.explicit_rules, nextLrn));
      }
    } else {
      return { ok: false, error: `unsupported_action:${act}` };
    }
    this._saveState();
    return { ok: true, state: this.getSnapshot() };
  }

  updateSettings(body = {}) {
    this.state.lastHumanActivityMs = Date.now();
    if ('paused' in body) this.state.paused = Boolean(body.paused);
    if ('gmailConnectorEnabled' in body) {
      const nextGmail = Boolean(body.gmailConnectorEnabled);
      if (Boolean(this.state.gmailConnectorEnabled) !== nextGmail) {
        this.state.gmailConnectorEnabled = nextGmail;
        this.state.lastFingerprint = '';
        if (!nextGmail) {
          this.gmailCache = { ts: 0, unread: [], sent: [] };
          this.state.items = this.state.items.filter((i) => i.source !== 'gmail');
        }
      }
    }
    if ('allowGmailDrafts' in body) this.state.allowGmailDrafts = Boolean(body.allowGmailDrafts);
    if ('maxVisibleItems' in body) {
      this.state.maxVisibleItems = Math.max(1, Math.min(6, Number(body.maxVisibleItems) || 3));
    }
    if ('maxPreparedItems' in body) {
      this.state.maxPreparedItems = Math.max(3, Math.min(20, Number(body.maxPreparedItems) || 10));
    }
    if ('scanIntervalMinutes' in body) {
      this.state.scanIntervalMinutes = Math.max(15, Math.min(1440, Number(body.scanIntervalMinutes) || 15));
    }
    this._saveState();
    return { ok: true, state: this.getSnapshot() };
  }

  updatePreferences({ explicitRules, clearLearned = false } = {}) {
    this.state.lastHumanActivityMs = Date.now();
    const parsed = parsePreferencesMarkdown(this.loadPrefsText());
    const nextExp = explicitRules !== undefined ? String(explicitRules) : parsed.explicit_rules;
    const nextLrn = clearLearned ? '' : parsed.learned_preferences;
    this.savePrefsText(renderPreferencesMarkdown(nextExp, nextLrn));
    return { ok: true, preferences: parsePreferencesMarkdown(this.loadPrefsText()), state: this.getSnapshot() };
  }

  execAgentApi(args) {
    const exe = this.env.ANTIGRAVITY_AGENTAPI_EXE;
    const file = exe || 'agentapi';
    const execArgs = exe ? ['agentapi', ...args] : args;
    const out = execFileSync(file, execArgs, { encoding: 'utf8', env: this.env });
    return out.trim() ? JSON.parse(out) : {};
  }
}

function validateToken(req, urlObj, expectedToken) {
  if (!expectedToken) return true;
  const provided = String(req.headers['x-sidecar-token'] || urlObj.searchParams.get('token') || '');
  const a = Buffer.from(provided, 'utf8');
  const b = Buffer.from(expectedToken, 'utf8');
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    let raw = '';
    req.on('data', (chunk) => {
      raw += chunk;
      if (raw.length > 512 * 1024) reject(new Error('payload_too_large'));
    });
    req.on('end', () => {
      if (!raw.trim()) return resolve({});
      try {
        resolve(JSON.parse(raw));
      } catch (err) {
        reject(err);
      }
    });
  });
}

export function createProactiveServer(engine, { uiToken = '' } = {}) {
  return http.createServer(async (req, res) => {
    const urlObj = new URL(req.url || '/', 'http://127.0.0.1');
    const pathname = urlObj.pathname;

    if (req.method !== 'GET' && !validateToken(req, urlObj, uiToken)) {
      res.writeHead(401, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: false, error: 'unauthorized' }));
      return;
    }

    if (req.method === 'GET' && (pathname === '/' || pathname === '/index.html')) {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(fs.readFileSync(path.join(__dirname, 'index.html')));
      return;
    }
    if (req.method === 'GET' && pathname === '/styles.css') {
      res.writeHead(200, { 'Content-Type': 'text/css; charset=utf-8' });
      res.end(fs.readFileSync(path.join(__dirname, 'styles.css')));
      return;
    }
    if (req.method === 'GET' && pathname === '/preload.js') {
      res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
      res.end(
        'window.sidecar = window.sidecar || { conversationId: null, fetch: (u, o) => fetch(u, o), agent: { sendMessage: async () => {}, startConversation: async () => {} }, ui: { toggleConversation: () => {}, toggleAuxPane: () => {} } };\n'
      );
      return;
    }
    if (req.method === 'GET' && (pathname === '/health' || pathname === '/healthz')) {
      const snap = engine.getSnapshot();
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', scope: snap.scope, gmailConnectorEnabled: snap.gmailConnectorEnabled }));
      return;
    }
    if (req.method === 'GET' && pathname === '/api/proactive/state') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(engine.getSnapshot()));
      return;
    }
    if (req.method === 'GET' && pathname === '/api/proactive/stream') {
      res.writeHead(200, {
        'Content-Type': 'text/event-stream',
        'Cache-Control': 'no-cache',
        Connection: 'keep-alive',
      });
      engine.sseClients.add(res);
      res.write(`event: state\ndata: ${JSON.stringify(engine.getSnapshot())}\n\n`);
      const keepalive = setInterval(() => {
        try {
          res.write(': keepalive\n\n');
        } catch {
          clearInterval(keepalive);
          engine.sseClients.delete(res);
        }
      }, 25000);
      keepalive.unref?.();
      req.on('close', () => {
        clearInterval(keepalive);
        engine.sseClients.delete(res);
      });
      return;
    }

    try {
      const body = req.method === 'POST' ? await readJsonBody(req) : {};
      if (req.method === 'POST' && pathname === '/api/proactive/scan') {
        const out = await engine.runScan({
          bypassCooldown: Boolean(body.bypassCooldown),
          force: true,
        });
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(out));
        return;
      }
      if (req.method === 'POST' && pathname === '/api/proactive/triage') {
        const out = engine.triage(body);
        res.writeHead(out.ok ? 200 : 400, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(out));
        return;
      }
      if (req.method === 'POST' && pathname === '/api/proactive/draft') {
        const out = await engine.createGmailDraftForItem(body.itemId);
        res.writeHead(out.ok ? 200 : 400, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(out));
        return;
      }
      if (req.method === 'POST' && pathname === '/api/proactive/settings') {
        const out = engine.updateSettings(body);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(out));
        return;
      }
      if (req.method === 'POST' && pathname === '/api/proactive/preferences') {
        const out = engine.updatePreferences(body);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(out));
        return;
      }
      if (req.method === 'POST' && pathname === '/_sidecar/send-message') {
        const out = engine.execAgentApi(['send-message', String(body.conversationId || ''), String(body.message || '')]);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(out));
        return;
      }
      if (req.method === 'POST' && pathname === '/_sidecar/new-conversation') {
        const out = engine.execAgentApi(['new-conversation', '--model', String(body.model || 'flash'), String(body.message || '')]);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(out));
        return;
      }
      if (req.method === 'POST' && pathname === '/_sidecar/get-conversation-metadata') {
        const out = engine.execAgentApi(['get-conversation-metadata', String(body.conversationId || '')]);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(out));
        return;
      }
    } catch (err) {
      res.writeHead(500, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: false, error: err.message }));
      return;
    }

    res.writeHead(404, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ ok: false, error: 'not_found' }));
  });
}

async function runSelfTest() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'agy-proactive-selftest-'));
  const draftsPosted = [];
  let gmailApiCalls = 0;

  const mockUpstream = http.createServer((req, res) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
      if (req.url.endsWith('/product.v1.ConversationService/ListConversations')) {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            conversations: [
              {
                id: 'sess-alpha-1',
                annotations: { title: 'Billing Migration Followup', archived: false },
                state: { runState: 'RUN_STATE_IDLE', updateTime: '2025-12-06T00:00:00Z' },
                metadata: { tags: [] },
              },
            ],
          })
        );
        return;
      }
      if (req.url.includes('/gmail/v1/users/me/messages?')) {
        gmailApiCalls += 1;
        const isSent = req.url.includes('in%3Asent');
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            messages: isSent
              ? []
              : [
                  { id: 'gm-info', threadId: 'th-info' },
                  { id: 'gm-act', threadId: 'th-act' },
                ],
          })
        );
        return;
      }
      if (req.url.includes('/gmail/v1/users/me/messages/gm-info')) {
        gmailApiCalls += 1;
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            id: 'gm-info',
            threadId: 'th-info',
            snippet: 'Just sharing the weekly engineering status digest, no action required.',
            payload: {
              headers: [
                { name: 'From', value: 'teammate@example.com' },
                { name: 'Subject', value: 'FYI: Weekly Engineering Digest' },
                { name: 'Message-Id', value: '<info1@example.com>' },
              ],
            },
          })
        );
        return;
      }
      if (req.url.includes('/gmail/v1/users/me/messages/gm-act')) {
        gmailApiCalls += 1;
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            id: 'gm-act',
            threadId: 'th-act',
            snippet: 'Please approve the Q4 Billing Migration budget by Friday.',
            payload: {
              headers: [
                { name: 'From', value: 'partner@example.com' },
                { name: 'Subject', value: 'Billing Migration Followup approval needed' },
                { name: 'Message-Id', value: '<act1@example.com>' },
              ],
            },
          })
        );
        return;
      }
      if (req.method === 'POST' && req.url.endsWith('/gmail/v1/users/me/drafts')) {
        gmailApiCalls += 1;
        draftsPosted.push(JSON.parse(body));
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ id: 'draft-42', message: { id: 'm-42', threadId: 'th-act' } }));
        return;
      }
      res.writeHead(404);
      res.end('{}');
    });
  });

  await new Promise((r) => mockUpstream.listen(0, BIND_HOST, r));
  const upPort = mockUpstream.address().port;

  // Seed incomplete session audit before starting engine
  const proactiveDir = path.join(tmpDir, 'proactive');
  fs.mkdirSync(proactiveDir, { recursive: true });
  const auditsFile = path.join(proactiveDir, 'session_audits.jsonl');
  fs.writeFileSync(
    auditsFile,
    JSON.stringify({
      conversationId: 'sess-alpha-1',
      title: 'Billing Migration Followup',
      complete: false,
      gaps: [
        'Unresolved failing command `pytest tests/test_billing.py` (exit=1) with no subsequent passing run.',
        'Unresolved stubs introduced in edited files: billing.py (TODO).',
      ],
      gapKinds: ['failing_command', 'unresolved_stubs'],
      editedFiles: ['src/billing.py'],
      suggestedPrompt: 'Fix the failing pytest in tests/test_billing.py and resolve TODO in src/billing.py.',
      timestampMs: 1000,
    }) + '\n',
    'utf8'
  );

  const engine = new ProactiveSidecarEngine({
    PLUGIN_DATA: tmpDir,
    ANTIGRAVITY_LS_ADDRESS: `${BIND_HOST}:${upPort}`,
    ANTIGRAVITY_CSRF_TOKEN: 'test-csrf',
    AGY_GMAIL_API_BASE: `http://${BIND_HOST}:${upPort}`,
    AGY_GMAIL_ACCESS_TOKEN: 'test-oauth-token',
    AGY_DECISION_MODE: 'off',
  });
  const srv = createProactiveServer(engine, { uiToken: 'tok-123' });
  await new Promise((r) => srv.listen(0, BIND_HOST, r));
  const srvPort = srv.address().port;
  const authHeaders = { 'Content-Type': 'application/json', 'X-Sidecar-Token': 'tok-123' };

  try {
    // 1. Default state: gmailConnectorEnabled=false -> ZERO Gmail calls, incomplete session surfaced
    const scanOff = await httpRequestJson(`http://${BIND_HOST}:${srvPort}/api/proactive/scan`, {
      method: 'POST',
      headers: authHeaders,
      body: { bypassCooldown: true },
    });
    const gmailCallsWhenOff = gmailApiCalls;
    const sessCard = (scanOff.state.items || []).find((i) => i.id === 'session:sess-alpha-1');

    // 2. Opt-in enable Gmail connector -> informational dropped, action-required summarized, draft staged
    await httpRequestJson(`http://${BIND_HOST}:${srvPort}/api/proactive/settings`, {
      method: 'POST',
      headers: authHeaders,
      body: { gmailConnectorEnabled: true },
    });
    const scanOn = await httpRequestJson(`http://${BIND_HOST}:${srvPort}/api/proactive/scan`, {
      method: 'POST',
      headers: authHeaders,
      body: { bypassCooldown: true },
    });
    const gmailActCard = (scanOn.state.items || []).find((i) => i.id === 'gmail:th-act');
    const gmailInfoCard = (scanOn.state.items || []).find((i) => i.id === 'gmail:th-info');
    const draft = await httpRequestJson(`http://${BIND_HOST}:${srvPort}/api/proactive/draft`, {
      method: 'POST',
      headers: authHeaders,
      body: { itemId: 'gmail:th-act' },
    });

    // 3. Complete audit record appended -> session:sess-alpha-1 auto-retires into resolved
    fs.appendFileSync(
      auditsFile,
      JSON.stringify({
        conversationId: 'sess-alpha-1',
        title: 'Billing Migration Followup',
        complete: true,
        gaps: [],
        gapKinds: [],
        editedFiles: ['src/billing.py'],
        suggestedPrompt: '',
        timestampMs: 2000,
      }) + '\n',
      'utf8'
    );
    const scanDone = await httpRequestJson(`http://${BIND_HOST}:${srvPort}/api/proactive/scan`, {
      method: 'POST',
      headers: authHeaders,
      body: { bypassCooldown: false },
    });
    const sessionAutoRetired =
      !(scanDone.state.items || []).some((i) => i.id === 'session:sess-alpha-1') &&
      (scanDone.state.resolved || []).some((i) => i.id === 'session:sess-alpha-1' && i.retiredBy === 'auto');

    const ok =
      scanOff.ok &&
      scanOff.state.gmailConnectorEnabled === false &&
      gmailCallsWhenOff === 0 &&
      scanOff.state.counts.ready === 1 &&
      Boolean(sessCard) &&
      sessCard.kind === 'incomplete_task' &&
      Array.isArray(sessCard.gaps) &&
      sessCard.gaps.length === 2 &&
      sessCard.actionLabel === 'Prompt Session to Finish' &&
      scanOn.ok &&
      scanOn.state.gmailConnectorEnabled === true &&
      gmailApiCalls > 0 &&
      Boolean(gmailActCard) &&
      !gmailInfoCard &&
      gmailActCard.actionType === 'approve' &&
      Boolean(gmailActCard.actionSummary) &&
      draft.ok &&
      draft.draftId === 'draft-42' &&
      draftsPosted.length === 1 &&
      sessionAutoRetired;

    process.stdout.write(
      JSON.stringify(
        {
          status: ok ? 'ok' : 'fail',
          gmail_calls_when_disabled: gmailCallsWhenOff,
          gmail_calls_after_opt_in: gmailApiCalls,
          incomplete_session_gaps: sessCard ? sessCard.gaps.length : 0,
          gmail_action_type: gmailActCard ? gmailActCard.actionType : '',
          gmail_info_dropped: !gmailInfoCard,
          draft_id: draft.draftId,
          session_auto_retired: sessionAutoRetired,
          scope_when_off: scanOff.state.scope,
          scope_when_on: scanOn.state.scope,
        },
        null,
        2
      ) + '\n'
    );
    process.exitCode = ok ? 0 : 1;
  } finally {
    await new Promise((r) => srv.close(r));
    await new Promise((r) => mockUpstream.close(r));
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

if (process.argv.includes('--self-test')) {
  runSelfTest();
} else if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  const port = parseInt(process.env.ANTIGRAVITY_SIDECAR_WEB_PORT || process.env.PORT || '0', 10);
  const uiToken = process.env.ANTIGRAVITY_SIDECAR_UI_TOKEN || '';
  const engine = new ProactiveSidecarEngine(process.env);
  const server = createProactiveServer(engine, { uiToken });

  server.listen(port, BIND_HOST, () => {
    const addr = server.address();
    const bound = typeof addr === 'object' && addr ? addr.port : port;
    process.stderr.write(
      `[proactive-engine] Listening on http://${BIND_HOST}:${bound} (scope: ${engine.state.scope.join('+')})\n`
    );
    const intervalMs = Math.max(15, Number(engine.state.scanIntervalMinutes || 15)) * 60 * 1000;
    const timer = setInterval(() => {
      engine.runScan().catch((err) => {
        process.stderr.write(`[proactive-engine] Background scan error: ${err.message}\n`);
      });
    }, intervalMs);
    timer.unref?.();
  });
}
