'use strict';

/* ================= helpers ================= */
const $ = (sel) => document.querySelector(sel);
const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') n.className = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) n.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined) n.append(kid);
  return n;
};
const money = (n) => `$${Number(n).toFixed(2)}`;
const time = (iso) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
const dateTime = (iso) => new Date(iso).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
const titleCase = (s) => s.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());

class ApiError extends Error {
  constructor(status, detail) {
    super(typeof detail === 'string' ? detail : (detail && detail.message) || `HTTP ${status}`);
    this.status = status; this.detail = detail;
  }
}
async function api(path, { method = 'GET', body } = {}) {
  const res = await fetch(path, {
    method,
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let detail = data.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg).join('; ');
    // Session expired or logged out elsewhere: back to the login screen.
    if (res.status === 401 && !path.startsWith('/api/auth/')) showAuth();
    throw new ApiError(res.status, detail);
  }
  return data;
}

let toastTimer;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg; t.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add('hidden'), 3500);
}

/* ================= session ================= */
let me = null;
let timers = [];
const isSupport = () => me && me.role === 'support';
const activeKey = () => `support-desk-active:${me.id}`;

function showAuth() {
  me = null;
  timers.forEach(clearInterval); timers = [];
  if (approvalPoll) { clearInterval(approvalPoll); approvalPoll = null; }
  document.body.classList.remove('booting');
  $('#app-shell').classList.add('hidden');
  $('#view-auth').classList.remove('hidden');
  $('#login-form [name=email]').focus();
}

function setAuthTab(name) {
  document.querySelectorAll('[data-auth]').forEach((b) => b.classList.toggle('active', b.dataset.auth === name));
  $('#login-form').classList.toggle('hidden', name !== 'login');
  $('#signup-form').classList.toggle('hidden', name !== 'signup');
  document.querySelectorAll('.form-error').forEach((e) => e.classList.add('hidden'));
  $(`#${name}-form input`).focus();
}

async function submitAuth(form, path) {
  const err = form.querySelector('.form-error');
  const btn = form.querySelector('button[type=submit]');
  err.classList.add('hidden');
  btn.disabled = true;
  try {
    const body = Object.fromEntries(new FormData(form).entries());
    me = await api(path, { method: 'POST', body });
    form.reset();
    startApp();
  } catch (e) {
    err.textContent = e.message; err.classList.remove('hidden');
  } finally {
    btn.disabled = false;
  }
}

async function logout() {
  try { await api('/api/auth/logout', { method: 'POST' }); } catch { /* already logged out */ }
  showAuth();
  setAuthTab('login');
}

function startApp() {
  document.body.classList.remove('booting');
  $('#view-auth').classList.add('hidden');
  $('#app-shell').classList.remove('hidden');
  $('#user-name').textContent = me.name;
  $('#user-role').textContent = isSupport() ? 'Support agent' : 'Customer';
  $('#console-tab').classList.toggle('hidden', !isSupport());
  $('#my-orders-panel').classList.toggle('hidden', isSupport());
  threads = [];
  activeId = localStorage.getItem(activeKey());
  showView('chat');
  loadThreadList().then(() => {
    if (activeId && threads.find((t) => t.id === activeId)) openThread(activeId);
    else if (threads.length) openThread(threads[0].id);
    else newThread();
  });
  loadMyOrders();
  loadHealth();
  if (isSupport()) refreshPendingCount();
  timers.push(setInterval(() => {
    loadHealth();
    if (isSupport()) {
      refreshPendingCount();
      if (!$('#view-console').classList.contains('hidden')) loadRefunds();
    }
  }, 8000));
}

/* ================= conversations (stored on the server, per user) ================= */
const newId = () => 'web-' + (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2) + Date.now().toString(36));

let threads = [];          // [{id, title, local?}]; local = created here, no message sent yet
let activeId = null;
let viewOnly = false;      // support viewing a customer's conversation from the console
let busy = false;
let approvalPoll = null;

async function loadThreadList() {
  try {
    const server = await api('/api/threads');
    const local = threads.filter((t) => t.local && !server.find((s) => s.id === t.id));
    threads = [...local, ...server];
  } catch { /* 401 handled in api() */ }
  renderThreadList();
}

function renderThreadList() {
  const ul = $('#thread-list');
  ul.replaceChildren(...threads.map((t) => el('li',
    { class: t.id === activeId ? 'active' : '', title: t.title, onclick: () => openThread(t.id) },
    el('span', { class: 't-title' }, t.title),
    el('button', {
      class: 't-del', title: 'Delete conversation', 'aria-label': 'Delete conversation',
      onclick: (e) => { e.stopPropagation(); removeThread(t.id); },
    }, '×'),
  )));
}

async function removeThread(id) {
  const t = threads.find((x) => x.id === id);
  if (t && !t.local) {
    try { await api(`/api/threads/${encodeURIComponent(id)}`, { method: 'DELETE' }); }
    catch (err) { toast(`Could not delete: ${err.message}`); return; }
  }
  threads = threads.filter((x) => x.id !== id);
  if (id === activeId) {
    if (threads.length) openThread(threads[0].id); else newThread();
  } else renderThreadList();
}

function newThread() {
  const existing = threads.find((t) => t.local);
  if (existing) { openThread(existing.id); return; }
  const id = newId();
  threads.unshift({ id, title: 'New conversation', local: true });
  openThread(id);
  $('#input').focus();
}

/* ================= chat rendering ================= */
const AGENTS = ['supervisor', 'order_agent', 'policy_agent', 'approval_agent', 'answer_agent'];

function emptyState() {
  return el('div', { class: 'empty-state' },
    el('h2', {}, me ? `How can we help, ${me.name.split(' ')[0]}?` : 'How can we help?'),
    el('p', {}, 'A supervisor routes each message to order, policy, approval and answer agents. ' +
      'Refunds always wait for a human decision by a support agent.'));
}

function renderSuggestions(orderId) {
  const id = orderId || 'ORD-1002';
  const chips = [`Where is my order ${id}?`, 'What is your return window?', `I want a refund for ${id}`,
    `My name is ${me ? me.name.split(' ')[0] : 'Alex'} and I prefer email notifications`, 'What do you know about me?'];
  $('#suggestions').replaceChildren(...chips.map((c) => el('button', { class: 'chip', type: 'button' }, c)));
}

function messageNode(role, text, { meta = [], kind = '' } = {}) {
  return el('div', { class: `msg ${role} ${kind}` },
    el('div', { class: 'bubble' }, text),
    meta.length ? el('div', { class: 'meta' }, meta) : null);
}

function metaFor(res) {
  const tags = [];
  if (res.status === 'blocked') tags.push(el('span', { class: 'tag' }, 'Blocked by guardrails'));
  if (res.intent) tags.push(el('span', { class: 'tag intent' }, titleCase(res.intent)));
  if (res.order_id) tags.push(el('span', { class: 'tag' }, res.order_id));
  const path = (res.trace || []).map((e) => e.kind).filter((k) => AGENTS.includes(k));
  if (res.status === 'awaiting_approval') path.push('approval_agent (paused)');
  if (path.length) tags.push(el('span', { class: 'tag' }, path.map((p) => p.replace('_agent', '')).join(' → ')));
  return tags;
}

function appendMessage(node) {
  const box = $('#messages');
  box.querySelector('.empty-state')?.remove();
  box.append(node);
  box.scrollTop = box.scrollHeight;
}

function renderMessages(messages) {
  const box = $('#messages');
  box.replaceChildren(...(messages.length
    ? messages.map((m) => messageNode(m.role, m.content, {
      kind: m.role === 'assistant' && m.content === 'I cannot help with that request.' ? 'blocked' : '',
    }))
    : [emptyState()]));
  box.scrollTop = box.scrollHeight;
  $('#suggestions').classList.toggle('hidden', messages.length > 0 || viewOnly);
}

/* ================= inspector ================= */
function renderFacts(facts) {
  const dl = $('#facts');
  const entries = Object.entries(facts || {});
  if (!entries.length) {
    dl.replaceChildren(el('dd', { class: 'muted', style: 'grid-column: span 2' },
      'Nothing remembered yet. Facts you state explicitly (your name, order number, preferences) appear here and carry over to your other conversations.'));
    return;
  }
  dl.replaceChildren(...entries.flatMap(([k, v]) => [el('dt', {}, titleCase(k)), el('dd', {}, v)]));
}

function statusPill(text) {
  const s = String(text).toLowerCase();
  const cls = /refund|delivered|approved/.test(s) ? 'ok' : /delay|lost|cancel|review|pending/.test(s) ? 'warn' : /reject|fail/.test(s) ? 'bad' : '';
  return el('span', { class: `pill ${cls}` }, text);
}

function renderOrder(order) {
  const box = $('#order-card');
  if (!order) { box.replaceChildren(el('p', { class: 'muted' }, 'Mention one of your order numbers to see it here.')); return; }
  box.replaceChildren(el('div', { class: 'order-card' },
    el('div', { class: 'row' }, el('strong', {}, order.id), statusPill(order.status)),
    el('div', { class: 'row' }, el('span', { class: 'muted' }, 'Customer'), el('span', {}, order.customer)),
    el('div', { class: 'row' }, el('span', { class: 'muted' }, 'Amount'), el('span', {}, money(order.amount))),
    el('div', { class: 'row' }, el('span', { class: 'muted' }, 'Delivered'), el('span', {}, order.delivered ? 'Yes' : 'No')),
    el('div', { class: 'row' }, el('span', { class: 'muted' }, 'Refunded'), el('span', {}, order.refunded ? 'Yes' : 'No')),
  ));
}

async function loadMyOrders() {
  if (isSupport()) { renderSuggestions(null); return; }
  const ul = $('#my-orders');
  try {
    const rows = await api('/api/orders');
    renderSuggestions(rows[0]?.id);
    if (!rows.length) { ul.replaceChildren(el('li', { class: 'muted' }, 'No orders on this account.')); return; }
    ul.replaceChildren(...rows.map((o) => el('li', {},
      el('button', { class: 'link', type: 'button', title: 'Ask about this order',
        onclick: () => { if (!viewOnly) { $('#input').value = `Where is my order ${o.id}?`; $('#input').focus(); } } }, o.id),
      statusPill(o.status), el('span', { class: 'num' }, money(o.amount)))));
  } catch {
    renderSuggestions(null);
  }
}

function describe(kind, d = {}) {
  switch (kind) {
    case 'supervisor': return `intent: ${d.intent}${d.order_id ? ` · ${d.order_id}` : ''} · ${d.memories_found ?? 0} memories recalled`;
    case 'order_agent': return d.order_id ? `${d.order_id} ${d.found ? 'found' : 'not found'}` : 'no order number';
    case 'policy_agent': return `${d.matches} policy passages from ${d.source}`;
    case 'answer_agent': return d.answer_preview || '';
    case 'approval_decision': return `human decision: ${d.decision}${d.order_id ? ` · ${d.order_id}` : ''}`;
    case 'memory_write': return `stored: ${(d.keys || []).map(titleCase).join(', ')}`;
    case 'guardrail_block': return `message blocked (${d.reason})`;
    case 'error': return d.type || 'workflow error';
    default: return JSON.stringify(d);
  }
}
const STARTS_TURN = new Set(['memory_write', 'guardrail_block', 'approval_decision']);

function renderTrace(trace) {
  const ol = $('#trace');
  if (!trace || !trace.length) { ol.replaceChildren(el('li', { class: 'turn-sep' }, 'No agent activity yet')); return; }
  const items = [];
  trace.forEach((e, i) => {
    const prev = trace[i - 1];
    const newTurn = i === 0 || STARTS_TURN.has(e.kind) || (e.kind === 'supervisor' && prev?.kind !== 'memory_write');
    if (newTurn) items.push(el('li', { class: 'turn-sep' }, time(e.at)));
    items.push(el('li', { class: `k-${e.kind}` },
      el('div', { class: 'k' }, titleCase(e.kind)),
      el('div', { class: 'd' }, describe(e.kind, e.detail))));
  });
  ol.replaceChildren(...items);
  ol.parentElement.scrollTop = ol.parentElement.scrollHeight;
}

function setComposer() {
  const waiting = !$('#approval-banner').classList.contains('hidden');
  const locked = waiting || viewOnly;
  $('#input').disabled = locked;
  $('#send').disabled = locked || busy;
  $('#input').placeholder = viewOnly ? 'Viewing a customer conversation (read-only)'
    : waiting ? 'This conversation is paused until a support agent decides on the refund…'
      : 'Ask about an order, a refund, or our policies…';
}

function renderApproval(approval) {
  const waiting = Boolean(approval);
  $('#approval-banner').classList.toggle('hidden', !waiting);
  if (waiting) {
    $('#approval-text').textContent = `Refund for ${approval.order_id} · ${money(approval.amount)}`;
    if (!approvalPoll) approvalPoll = setInterval(() => refreshThread(activeId, true), 3000);
  } else if (approvalPoll) {
    clearInterval(approvalPoll); approvalPoll = null;
  }
  setComposer();
}

/* ================= thread loading ================= */
let lastMessageCount = 0;

async function refreshThread(id, fromPoll = false) {
  try {
    const t = await api(`/api/threads/${encodeURIComponent(id)}`);
    if (id !== activeId) return;
    if (!fromPoll || t.messages.length !== lastMessageCount) renderMessages(t.messages);
    lastMessageCount = t.messages.length;
    renderFacts(t.facts); renderOrder(t.order); renderTrace(t.trace); renderApproval(t.approval);
  } catch (err) {
    if (!fromPoll && err.status !== 401) toast(`Could not load conversation: ${err.message}`);
  }
}

function openThread(id, { readOnly = false } = {}) {
  activeId = id;
  viewOnly = readOnly;
  if (!readOnly && me) localStorage.setItem(activeKey(), id);
  renderThreadList();
  if (approvalPoll) { clearInterval(approvalPoll); approvalPoll = null; }
  lastMessageCount = 0;
  $('#messages').replaceChildren(emptyState());
  renderFacts({}); renderOrder(null); renderTrace([]); renderApproval(null);
  $('#suggestions').classList.toggle('hidden', readOnly);
  refreshThread(id);
  showView('chat');
}

/* ================= sending ================= */
async function send(text) {
  text = text.trim();
  if (!text || busy || viewOnly) return;
  const id = activeId;
  busy = true; setComposer();
  $('#suggestions').classList.add('hidden');
  appendMessage(messageNode('user', text));
  const typing = el('div', { class: 'msg assistant typing' }, el('div', { class: 'bubble' }, el('i'), el('i'), el('i')));
  appendMessage(typing);
  try {
    const res = await api('/api/chat', { method: 'POST', body: { thread_id: id, message: text } });
    typing.remove();
    const t = threads.find((x) => x.id === id);
    if (t && t.local) { t.local = false; t.title = text.slice(0, 60); }
    if (id !== activeId) return;
    appendMessage(messageNode('assistant', res.answer, { meta: metaFor(res), kind: res.status === 'blocked' ? 'blocked' : '' }));
    lastMessageCount += 2;
  } catch (err) {
    typing.remove();
    if (err.status === 401) return;
    if (err.status === 409 && err.detail?.approval) {
      renderApproval(err.detail.approval);
      toast(err.message);
    } else {
      appendMessage(messageNode('assistant', `Something went wrong: ${err.message}`, { kind: 'error' }));
    }
  } finally {
    busy = false; setComposer();
    if (!me) return;
    loadThreadList();
    if (id === activeId) {
      // Refresh the inspector without redrawing the bubbles (they carry the routing tags).
      api(`/api/threads/${encodeURIComponent(id)}`).then((t) => {
        if (id !== activeId) return;
        lastMessageCount = t.messages.length;
        renderFacts(t.facts); renderOrder(t.order); renderTrace(t.trace); renderApproval(t.approval);
      }).catch(() => {});
    }
    if (isSupport()) refreshPendingCount();
  }
}

/* ================= console (support only) ================= */
let refundFilter = 'pending';

async function loadRefunds() {
  const tbody = $('#refund-rows');
  try {
    const rows = await api(`/api/refunds${refundFilter ? `?decision=${refundFilter}` : ''}`);
    if (!rows.length) {
      tbody.replaceChildren(el('tr', {}, el('td', { class: 'empty', colspan: 6 },
        refundFilter ? 'No refunds waiting for review.' : 'No refund requests yet.')));
      return;
    }
    tbody.replaceChildren(...rows.map((r) => el('tr', {},
      el('td', {}, dateTime(r.created_at)),
      el('td', {}, el('strong', {}, r.order_id)),
      el('td', {}, money(r.amount)),
      el('td', {}, el('button', { class: 'link mono', onclick: () => openThread(r.thread_id, { readOnly: true }) }, r.thread_id.slice(0, 16) + '…')),
      el('td', {}, statusPill(titleCase(r.decision))),
      el('td', {}, r.decision === 'pending' ? el('div', { class: 'actions' },
        el('button', { class: 'btn small ok', onclick: (e) => decide(r.id, true, e.target) }, 'Approve'),
        el('button', { class: 'btn small bad', onclick: (e) => decide(r.id, false, e.target) }, 'Reject'),
      ) : el('span', { class: 'muted small' }, r.decided_at ? dateTime(r.decided_at) : '')),
    )));
  } catch (err) {
    tbody.replaceChildren(el('tr', {}, el('td', { class: 'empty', colspan: 6 }, `Could not load: ${err.message}`)));
  }
}

async function decide(requestId, approved, button) {
  button.closest('.actions').querySelectorAll('button').forEach((b) => { b.disabled = true; });
  try {
    const res = await api(`/api/refunds/${requestId}/decision`, { method: 'POST', body: { approved } });
    toast(`Refund ${titleCase(res.outcome).toLowerCase()}.`);
    if (res.thread_id === activeId) refreshThread(activeId);
  } catch (err) {
    toast(`Decision failed: ${err.message}`);
  }
  loadRefunds(); loadOrders(); refreshPendingCount();
}

async function loadOrders() {
  try {
    const rows = await api('/api/orders');
    $('#order-rows').replaceChildren(...rows.map((o) => el('tr', {},
      el('td', {}, el('strong', {}, o.id)), el('td', {}, o.customer),
      el('td', {}, statusPill(o.status)), el('td', { class: 'num' }, money(o.amount)))));
  } catch (err) {
    $('#order-rows').replaceChildren(el('tr', {}, el('td', { class: 'empty', colspan: 4 }, `Could not load: ${err.message}`)));
  }
}

async function loadPolicies() {
  try {
    const docs = await api('/api/policies');
    $('#policy-list').replaceChildren(...docs.map((d) => el('details', {},
      el('summary', {}, d.title), el('p', {}, d.body))));
  } catch (err) {
    $('#policy-list').replaceChildren(el('p', { class: 'muted' }, `Could not load: ${err.message}`));
  }
}

function healthLevel(v) {
  const s = String(v);
  if (s === 'ok' || s === 'ready' || s === 'nemo' || s === 'rius') return 'ok';
  if (s.startsWith('error')) return 'bad';
  return 'warn';
}
async function loadHealth() {
  try {
    const h = await api('/api/health');
    const summary = [['Database', h.database], ['Pinecone', h.pinecone], ['Guardrails', h.guardrails]];
    $('#health').replaceChildren(...summary.map(([k, v]) => el('span', { title: `${k}: ${v}` },
      el('i', { class: `dot ${healthLevel(v)}` }), k)));
    const rows = [
      ['Database (PostgreSQL)', h.database], ['Vector store (Pinecone)', h.pinecone],
      ['Policies indexed', h.policies_indexed], ['Input guardrails', h.guardrails === 'nemo' ? 'NeMo self-check + local screen' : 'Local screen only'],
      ['Model provider', h.provider === 'gemini' ? 'Google Gemini' : h.provider === 'bedrock' ? 'AWS Bedrock' : h.provider],
      ['Chat model', h.chat_model], ['Embedding model', h.embed_model],
      ['Tracing', h.tracing === 'rius' ? 'Rius (GlassFlow)' : 'Off'],
    ];
    $('#system').replaceChildren(...rows.map(([k, v]) => el('div', {}, el('dt', {}, k), el('dd', {}, String(v)))));
  } catch (err) {
    if (err.status !== 401) $('#health').replaceChildren(el('span', {}, el('i', { class: 'dot bad' }), 'API unreachable'));
  }
}

async function refreshPendingCount() {
  try {
    const rows = await api('/api/refunds?decision=pending');
    const b = $('#pending-badge');
    b.textContent = rows.length;
    b.classList.toggle('hidden', rows.length === 0);
  } catch { /* health indicator already shows the outage */ }
}

function loadConsole() { loadRefunds(); loadOrders(); loadPolicies(); loadHealth(); }

/* ================= views ================= */
function showView(name) {
  if (name === 'console' && !isSupport()) name = 'chat';
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.dataset.view === name));
  $('#view-chat').classList.toggle('hidden', name !== 'chat');
  $('#view-console').classList.toggle('hidden', name !== 'console');
  if (name === 'console') loadConsole();
}

/* ================= wiring ================= */
document.querySelectorAll('.tab').forEach((t) => t.addEventListener('click', () => showView(t.dataset.view)));
document.querySelectorAll('[data-auth]').forEach((b) => b.addEventListener('click', () => setAuthTab(b.dataset.auth)));
$('#login-form').addEventListener('submit', (e) => { e.preventDefault(); submitAuth(e.target, '/api/auth/login'); });
$('#signup-form').addEventListener('submit', (e) => { e.preventDefault(); submitAuth(e.target, '/api/auth/signup'); });
$('#logout').addEventListener('click', logout);
$('#new-thread').addEventListener('click', newThread);
$('#suggestions').addEventListener('click', (e) => { if (e.target.classList.contains('chip')) send(e.target.textContent); });

const input = $('#input');
const autosize = () => { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 160) + 'px'; };
input.addEventListener('input', autosize);
input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('#composer').requestSubmit(); }
});
$('#composer').addEventListener('submit', (e) => {
  e.preventDefault();
  const text = input.value;
  input.value = ''; autosize();
  send(text);
});

$('#refund-filter').addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  refundFilter = b.dataset.filter;
  $('#refund-filter').querySelectorAll('button').forEach((x) => x.classList.toggle('active', x === b));
  loadRefunds();
});
$('#reindex').addEventListener('click', async (e) => {
  e.target.disabled = true; e.target.textContent = 'Indexing…';
  try {
    const r = await api('/api/admin/reindex', { method: 'POST' });
    toast(`Pinecone: ${r.pinecone} · ${r.policies_indexed} policies indexed`);
  } catch (err) { toast(`Re-index failed: ${err.message}`); }
  e.target.disabled = false; e.target.textContent = 'Re-index policies';
  loadHealth();
});

/* boot: resume the session if the cookie is still valid */
api('/api/auth/me').then((user) => { me = user; startApp(); }).catch(() => showAuth());
