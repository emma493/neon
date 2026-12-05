'use strict';
/* Side panel: a thin remote control + viewer. All real work happens in background.js,
   so closing this panel never stops a run. State is read from chrome.storage.local. */

const $ = (id) => document.getElementById(id);
const SEPS = { newline: '\n', comma: ',', space: ' ' };
const MAX_ROWS = 150;
const STEP_ORDER = ['REGISTER', 'LOGIN', 'GET_ID', 'ADD_PTP', 'LOGOUT'];
const FIELDS = {
  password: 'text', emailTemplate: 'text', infoTemplate: 'text', ptpUrl: 'text',
  geoText: 'text', deviceText: 'text', geoValue: 'text', deviceValue: 'text', captchaChars: 'text',
  speed: 'text', stepTimeout: 'num', maxRegisterAttempts: 'num', betweenDelay: 'num',
  onEmailTaken: 'text', sep: 'text', notify: 'check'
};
const TEMPLATE_DEFAULT = 'gerbonscott{n}@gmail.com';
const PILL = { idle: 'Idle', running: 'Running', paused: 'Paused', done: 'Done', stopped: 'Stopped', error: 'Needs attention' };

const state = { job: { status: 'idle' }, settings: {}, accounts: [], logs: [], nextId: 12, filter: '' };

/* ---------------- messaging ---------------- */

function send(msg) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendMessage(msg, (r) => {
        if (chrome.runtime.lastError) return resolve({ ok: false, error: chrome.runtime.lastError.message });
        resolve(r || { ok: false, error: 'No response from the background worker.' });
      });
    } catch (e) { resolve({ ok: false, error: e.message }); }
  });
}

let toastTimer;
function toast(text, bad) {
  const t = $('toast');
  t.textContent = text;
  t.className = 'toast show' + (bad ? ' bad' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = 'toast'; }, bad ? 4500 : 2000);
}

async function act(msg, okText) {
  const r = await send(msg);
  if (!r.ok) toast(r.error || 'Something went wrong.', true);
  else if (okText) toast(okText);
  return r;
}

/* ---------------- helpers ---------------- */

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v);
  }
  for (const kid of kids) if (kid) el.append(kid);
  return el;
}

function fmtTime(ts) {
  if (!ts) return '';
  return new Date(ts).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}
function fmtClock(ts) {
  return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function emailFor(n) {
  const tpl = state.settings.emailTemplate || TEMPLATE_DEFAULT;
  return tpl.replace(/\{n\}/g, n);
}

async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); } catch (_) {
    const ta = h('textarea', { style: 'position:fixed;opacity:0' });
    ta.value = text; document.body.append(ta); ta.select(); document.execCommand('copy'); ta.remove();
  }
  if (btn) {
    const old = btn.textContent;
    btn.textContent = 'Copied'; btn.classList.add('ok');
    setTimeout(() => { btn.textContent = old; btn.classList.remove('ok'); }, 1100);
  }
}

function download(name, text, mime) {
  const url = URL.createObjectURL(new Blob([text], { type: mime }));
  const a = h('a', { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

/* ---------------- rendering: job ---------------- */

function renderJob() {
  const job = state.job || { status: 'idle' };
  const st = job.status;
  const active = st === 'running' || st === 'paused' || st === 'error';

  const pill = $('pill');
  pill.textContent = PILL[st] || st;
  pill.className = 'pill ' + st;

  $('count').textContent = state.accounts.length;
  $('pauseBtn').hidden = st !== 'running';
  $('resumeBtn').hidden = st !== 'paused';
  $('stopBtn').hidden = !active;
  $('errActions').hidden = st !== 'error';

  $('barWrap').hidden = !(active || st === 'done');
  const pct = job.batchTotal ? Math.round((job.batchDone / job.batchTotal) * 100) : 0;
  $('bar').style.width = (st === 'done' ? 100 : pct) + '%';

  const steps = $('steps');
  steps.hidden = !active;
  steps.className = 'steps' + (st === 'error' ? ' err' : st === 'paused' ? ' paused' : '');
  const cur = STEP_ORDER.indexOf(job.step === 'PRELOGOUT' ? 'REGISTER' : job.step);
  steps.querySelectorAll('li').forEach((li) => {
    const i = STEP_ORDER.indexOf(li.dataset.step);
    li.classList.toggle('done', cur > i);
    li.classList.toggle('now', cur === i);
  });

  const msg = $('message');
  msg.textContent = st === 'idle' ? '' : job.message || '';
  msg.classList.toggle('err', st === 'error');

  $('subtitle').textContent = active
    ? 'Account ' + Math.min(job.batchDone + 1, job.batchTotal) + ' of ' + job.batchTotal + ' - ' + (job.currentEmail || '')
    : st === 'done' ? 'Batch finished' : 'Ready';

  renderRunPane();
  renderBatch();
}

function batchTexts() {
  const set = new Set((state.job && state.job.batchEmails) || []);
  const list = state.accounts.filter((a) => set.has(a.email)).sort((a, b) => a.n - b.n);
  return { list, emails: list.map((a) => a.email + ',').join('\n'), infos: list.map((a) => a.info).join('\n') };
}

function renderBatch() {
  const st = (state.job || {}).status;
  const { list, emails, infos } = batchTexts();
  const show = list.length > 0 && (st === 'done' || st === 'stopped' || st === 'error');
  $('batchCard').hidden = !show;
  if (!show) return;
  $('batchTitle').textContent = st === 'done' ? 'Bulk results' : 'Results so far';
  $('batchSub').textContent = list.length + ' account' + (list.length === 1 ? '' : 's');
  $('batchEmails').value = emails;
  $('batchInfos').value = infos;
  $('batchEmails').rows = $('batchInfos').rows = Math.min(8, Math.max(2, list.length));
}

function renderRunPane() {
  const st = (state.job || {}).status;
  const locked = st === 'running' || st === 'paused' || st === 'error';
  const idEl = $('nextId');
  const cntEl = $('batchCount');
  idEl.disabled = locked;
  cntEl.disabled = locked;
  if (document.activeElement !== idEl) idEl.value = state.nextId;
  if (document.activeElement !== cntEl) cntEl.value = state.settings.batchCount || 1;
  const n = Number(idEl.value) || state.nextId;
  $('emailPreview').textContent = emailFor(n);
  const c = Math.max(1, Number(cntEl.value) || 1);
  $('startLabel').textContent = locked ? 'Run in progress...' : 'Create ' + c + ' account' + (c === 1 ? '' : 's');
  $('startBtn').disabled = locked;
}

/* ---------------- rendering: accounts ---------------- */

function matches(a, q) {
  return !q || [a.info, a.email, a.userId, String(a.n), a.note].some((x) => String(x || '').toLowerCase().includes(q));
}

function row(key, value) {
  const btn = h('button', { text: 'Copy', type: 'button', onclick: () => copyText(value, btn) });
  return h('div', { class: 'dr' }, h('span', { class: 'k', text: key }), h('span', { class: 'v', title: value, text: value }), btn);
}

function renderAccounts() {
  const q = state.filter.trim().toLowerCase();
  const all = state.accounts;
  const shown = all.filter((a) => matches(a, q)).reverse();
  const list = $('list');
  list.replaceChildren();

  $('empty').hidden = all.length > 0;
  $('empty').querySelector('p').innerHTML = q && !shown.length && all.length
    ? 'No accounts match your search.'
    : 'No accounts yet.<br>Press <b>Create accounts</b> on the Run tab.';
  $('empty').hidden = shown.length > 0;
  $('shown').textContent = all.length ? (q ? shown.length + ' of ' + all.length : all.length + ' total') : '';
  $('copyBtn').disabled = !all.length;
  document.querySelectorAll('[data-export]').forEach((b) => { b.disabled = !all.length; });
  $('clearBtn').disabled = !all.length;

  for (const a of shown.slice(0, MAX_ROWS)) {
    const head = h('div', { class: 'acct-head' },
      h('b', { text: '#' + a.n }),
      h('span', { class: 'chip' + (a.status === 'partial' ? ' partial' : ''), text: a.status === 'partial' ? 'No PTP' : 'Complete' }),
      h('span', { class: 'when', text: fmtTime(a.createdAt) }),
      h('button', { class: 'del', type: 'button', title: 'Delete this account', text: '\u00d7',
        onclick: async () => { await act({ cmd: 'deleteAccount', email: a.email }); } })
    );
    const card = h('li', { class: 'acct' }, head, row('Info', a.info), row('Email', a.email), row('ID', a.userId));
    if (a.note) card.append(h('span', { class: 'note', text: a.note }));
    list.append(card);
  }
  if (shown.length > MAX_ROWS) list.append(h('li', { class: 'more', text: '+ ' + (shown.length - MAX_ROWS) + ' more (use search or export)' }));
}

/* ---------------- rendering: log ---------------- */

function renderLog() {
  const list = $('logList');
  list.replaceChildren();
  $('logEmpty').hidden = state.logs.length > 0;
  $('clearLogBtn').disabled = !state.logs.length;
  const frag = document.createDocumentFragment();
  for (const l of state.logs.slice(-200).reverse()) {
    frag.append(h('li', { class: l.level || 'info' }, h('span', { class: 't', text: fmtClock(l.t) }), h('span', { class: 'x', text: l.text })));
  }
  list.append(frag);
}

/* ---------------- settings ---------------- */

function writeSettings() {
  for (const [k, type] of Object.entries(FIELDS)) {
    const el = $('s-' + k);
    if (!el || document.activeElement === el || state.settings[k] === undefined) continue;
    if (type === 'check') el.checked = !!state.settings[k]; else el.value = state.settings[k];
  }
}

function readSettings() {
  const s = {};
  for (const [k, type] of Object.entries(FIELDS)) {
    const el = $('s-' + k);
    s[k] = type === 'check' ? el.checked : type === 'num' ? Number(el.value) : el.value;
  }
  return s;
}

let saveTimer;
function saveSettingsSoon(extra) {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    const r = await send({ cmd: 'saveSettings', settings: { ...readSettings(), ...(extra || {}) } });
    const err = $('settingsErr');
    if (!r.ok) { err.textContent = r.error; err.hidden = false; return; }
    err.hidden = true;
    $('savedNote').textContent = 'Saved';
    setTimeout(() => { $('savedNote').textContent = ''; }, 1200);
  }, 450);
}

/* ---------------- storage sync ---------------- */

let raf = 0;
function schedule() {
  if (raf) return;
  raf = requestAnimationFrame(() => { raf = 0; renderAll(); });
}

function renderAll() {
  renderJob();
  renderAccounts();
  renderLog();
  renderBatch();
  writeSettings();
}

async function load() {
  const d = await chrome.storage.local.get(['job', 'settings', 'accounts', 'logs', 'nextId']);
  if (d.job) state.job = d.job;
  if (d.settings) state.settings = d.settings;
  state.accounts = d.accounts || [];
  state.logs = d.logs || [];
  if (d.nextId) state.nextId = d.nextId;
  renderAll();
}

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== 'local') return;
  if (changes.job) state.job = changes.job.newValue || { status: 'idle' };
  if (changes.settings) state.settings = changes.settings.newValue || {};
  if (changes.accounts) state.accounts = changes.accounts.newValue || [];
  if (changes.logs) state.logs = changes.logs.newValue || [];
  if (changes.nextId) state.nextId = changes.nextId.newValue || state.nextId;
  schedule();
});

/* ---------------- events ---------------- */

// tabs
document.querySelectorAll('.seg button').forEach((b) => {
  b.addEventListener('click', () => {
    document.querySelectorAll('.seg button').forEach((x) => x.classList.toggle('on', x === b));
    for (const p of ['run', 'accounts', 'settings', 'log']) $('pane-' + p).hidden = p !== b.dataset.pane;
  });
});

// run
let idTimer;
$('nextId').addEventListener('input', () => {
  renderRunPane();
  clearTimeout(idTimer);
  idTimer = setTimeout(() => {
    const v = Math.floor(Number($('nextId').value));
    if (v > 0) send({ cmd: 'setNextId', value: v });
  }, 350);
});
$('batchCount').addEventListener('input', () => {
  renderRunPane();
  const v = Math.floor(Number($('batchCount').value));
  if (v >= 1 && v <= 500) saveSettingsSoon({ batchCount: v });
});
$('startBtn').addEventListener('click', async () => {
  const count = Math.floor(Number($('batchCount').value));
  const startId = Math.floor(Number($('nextId').value));
  if (!(count >= 1 && count <= 500)) return toast('Enter a count from 1 to 500.', true);
  if (!(startId > 0)) return toast('Enter a valid account number.', true);
  await act({ cmd: 'start', count, startId });
});
$('pauseBtn').addEventListener('click', () => act({ cmd: 'pause' }));
$('resumeBtn').addEventListener('click', () => act({ cmd: 'resume' }));
$('stopBtn').addEventListener('click', () => act({ cmd: 'stop' }));
$('retryBtn').addEventListener('click', () => act({ cmd: 'retry' }));
$('skipBtn').addEventListener('click', () => act({ cmd: 'skip' }));

// bulk results copy icons
function bindCopyIcon(btnId, getText) {
  const btn = $(btnId);
  btn.addEventListener('click', async () => {
    const text = getText();
    if (!text) return;
    await copyText(text);
    btn.classList.add('ok');
    btn.querySelector('.i-copy').hidden = true;
    btn.querySelector('.i-ok').hidden = false;
    setTimeout(() => { btn.classList.remove('ok'); btn.querySelector('.i-copy').hidden = false; btn.querySelector('.i-ok').hidden = true; }, 1200);
  });
}
bindCopyIcon('copyEmails', () => batchTexts().emails);
bindCopyIcon('copyInfos', () => batchTexts().infos);

// accounts
$('search').addEventListener('input', (e) => { state.filter = e.target.value; renderAccounts(); });
$('copyBtn').addEventListener('click', () => {
  const sep = SEPS[state.settings.sep] || '\n';
  copyText(state.accounts.map((a) => a.info).join(sep), $('copyLabel'));
});

function csvCell(v) { const s = String(v === undefined || v === null ? '' : v); return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; }

document.querySelectorAll('[data-export]').forEach((b) => {
  b.addEventListener('click', () => {
    const a = state.accounts;
    if (!a.length) return;
    const stamp = new Date().toISOString().slice(0, 10);
    const kind = b.dataset.export;
    if (kind === 'txt') download('neon-accounts-' + stamp + '.txt', a.map((x) => x.info).join('\n') + '\n', 'text/plain');
    else if (kind === 'csv') {
      const head = 'number,email,user_id,info,status,created';
      const lines = a.map((x) => [x.n, x.email, x.userId, x.info, x.status, x.createdAt ? new Date(x.createdAt).toISOString() : ''].map(csvCell).join(','));
      download('neon-accounts-' + stamp + '.csv', [head, ...lines].join('\n') + '\n', 'text/csv');
    } else download('neon-accounts-' + stamp + '.json', JSON.stringify(a, null, 2), 'application/json');
  });
});

$('importBtn').addEventListener('click', () => $('importFile').click());
$('importFile').addEventListener('change', async (e) => {
  const file = e.target.files[0];
  e.target.value = '';
  if (!file) return;
  const text = await file.text();
  let items = null;
  try {
    const j = JSON.parse(text);
    items = Array.isArray(j) ? j : Array.isArray(j.accounts) ? j.accounts : null;
  } catch (_) { /* not JSON */ }
  if (!items) {
    items = [];
    for (const line of text.split(/\r?\n/)) {
      const m = line.match(/(\d+)[^,\d]*,\s*([0-9a-zA-Z]{8,})/);
      if (m) items.push({ n: Number(m[1]), userId: m[2] });
    }
  }
  if (!items.length) return toast('Nothing importable found in that file.', true);
  const r = await act({ cmd: 'importAccounts', items });
  if (r.ok) toast('Imported ' + r.added + ' account' + (r.added === 1 ? '' : 's') + '.');
});

let clearArm = 0;
$('clearBtn').addEventListener('click', async () => {
  const btn = $('clearBtn');
  if (!clearArm) {
    btn.textContent = 'Sure?'; btn.classList.add('confirm');
    clearArm = setTimeout(() => { clearArm = 0; btn.textContent = 'Clear'; btn.classList.remove('confirm'); }, 3000);
    return;
  }
  clearTimeout(clearArm); clearArm = 0;
  btn.textContent = 'Clear'; btn.classList.remove('confirm');
  await act({ cmd: 'clearAccounts' }, 'Accounts cleared.');
});

// settings
for (const k of Object.keys(FIELDS)) {
  const el = $('s-' + k);
  el.addEventListener(el.type === 'checkbox' || el.tagName === 'SELECT' ? 'change' : 'input', () => { saveSettingsSoon(); renderRunPane(); });
}
$('pwToggle').addEventListener('click', () => {
  const pw = $('s-password');
  const show = pw.type === 'password';
  pw.type = show ? 'text' : 'password';
  $('pwToggle').textContent = show ? 'Hide' : 'Show';
});
$('resetSettings').addEventListener('click', async () => {
  const r = await act({ cmd: 'resetSettings' }, 'Settings reset.');
  if (r.ok) { state.settings = r.settings; writeSettings(); renderRunPane(); }
});

// log
$('clearLogBtn').addEventListener('click', () => act({ cmd: 'clearLog' }));

load();
