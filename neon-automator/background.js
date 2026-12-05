'use strict';
/* =====================================================================
   Neon Automator - background service worker

   The worker owns the whole job: batch counter, current step, retries,
   the saved accounts and the activity log. The content script only does
   page work (fill / click / read) and reports events back. The side panel
   is a remote control + viewer, so closing it never interrupts a run.

   MV3 survival rules:
   - all state lives in chrome.storage.local and is reloaded on wake-up
   - a 30s alarm + a 5s timer run a watchdog that recovers stuck steps
   ===================================================================== */

const BASE = 'https://neon.today';
const URLS = {
  REGISTER: BASE + '/welcome/register',
  LOGIN: BASE + '/welcome/login',
  GET_ID: BASE + '/dash/andrusha',
  ADD_PTP: BASE + '/dash/add_ptp',
  LOGOUT: BASE + '/advertise/ptp',
  PRELOGOUT: BASE + '/welcome/register'
};

const DEFAULTS = Object.freeze({
  password: 'emma7233',
  emailTemplate: 'gerbonscott{n}@gmail.com',   // {n} = account number
  infoTemplate: 'gerbon{n}, {id}',             // {n} = number, {id} = neon user id
  ptpUrl: 'https://gerbinn.netlify.app/',
  geoText: 'USA (1.2 Credits per visit)',
  geoValue: 'US',
  deviceText: 'only on desktop',
  deviceValue: '2',
  captchaChars: '123ABab',
  batchCount: 1,
  speed: 'normal',            // fast | normal | slow
  stepTimeout: 45,            // seconds without progress before a step is retried
  maxRegisterAttempts: 6,
  betweenDelay: 2,            // seconds between accounts in a batch
  onEmailTaken: 'next',       // next | stop
  notify: true,
  sep: 'newline'
});

const ALARM = 'neon-keepalive';
const MAX_LOG = 400;
const MAX_STEP_RETRIES = 3;

let settings = { ...DEFAULTS };
let accounts = [];
let logs = [];
let nextId = 12;
let job = emptyJob();
let saveTimer = null;
let watchTimer = null;

function emptyJob() {
  return {
    status: 'idle',          // idle | running | paused | done | stopped | error
    step: 'IDLE',            // IDLE | REGISTER | PRELOGOUT | LOGIN | GET_ID | ADD_PTP | LOGOUT | DONE
    tabId: null,
    currentN: null,
    currentEmail: '',
    userId: '',
    batchTotal: 0,
    batchDone: 0,
    batchEmails: [],         // accounts saved during this run (for the bulk results card)
    failed: 0,
    attempt: 0,              // registration submits for this account
    triedCaptcha: [],
    regSubmitted: false,
    loginAttempt: 0,
    loginSubmitted: false,
    ptpAttempt: 0,
    ptpSubmitted: false,
    logoutClicks: 0,
    retries: 0,              // watchdog retries for the current step
    message: 'Ready.',
    startedAt: 0,
    finishedAt: 0,
    progressAt: 0
  };
}

/* ------------------------------------------------------------------ */
/* Helpers                                                              */
/* ------------------------------------------------------------------ */

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function fmt(tpl, vars) {
  return String(tpl).replace(/\{(n|id|email)\}/g, (_, k) => (vars[k] === undefined ? '' : vars[k]));
}
function emailFor(n) { return fmt(settings.emailTemplate, { n }); }
function infoFor(n, id) { return fmt(settings.infoTemplate, { n, id }); }

function sanitizeSettings(s) {
  const o = { ...DEFAULTS, ...s };
  const str = (v, d) => (typeof v === 'string' && v.trim() ? v.trim() : d);
  const num = (v, d, lo, hi) => { v = Number(v); return Number.isFinite(v) ? Math.min(hi, Math.max(lo, Math.round(v))) : d; };
  o.password = typeof o.password === 'string' && o.password ? o.password : DEFAULTS.password;
  o.emailTemplate = str(o.emailTemplate, DEFAULTS.emailTemplate);
  o.infoTemplate = str(o.infoTemplate, DEFAULTS.infoTemplate);
  o.ptpUrl = str(o.ptpUrl, DEFAULTS.ptpUrl);
  o.geoText = str(o.geoText, DEFAULTS.geoText);
  o.geoValue = str(o.geoValue, DEFAULTS.geoValue);
  o.deviceText = str(o.deviceText, DEFAULTS.deviceText);
  o.deviceValue = str(o.deviceValue, DEFAULTS.deviceValue);
  o.captchaChars = typeof o.captchaChars === 'string' && o.captchaChars.replace(/\s/g, '') ? o.captchaChars.replace(/\s/g, '') : DEFAULTS.captchaChars;
  o.batchCount = num(o.batchCount, 1, 1, 500);
  o.speed = ['fast', 'normal', 'slow'].includes(o.speed) ? o.speed : 'normal';
  o.stepTimeout = num(o.stepTimeout, 45, 15, 300);
  o.maxRegisterAttempts = num(o.maxRegisterAttempts, 6, 1, 30);
  o.betweenDelay = num(o.betweenDelay, 2, 0, 120);
  o.onEmailTaken = o.onEmailTaken === 'stop' ? 'stop' : 'next';
  o.notify = !!o.notify;
  o.sep = ['newline', 'comma', 'space'].includes(o.sep) ? o.sep : 'newline';
  return o;
}

function validateSettings(s) {
  if (!s.emailTemplate.includes('{n}')) throw new Error('Email template must contain {n}, e.g. gerbonscott{n}@gmail.com');
  if (!/^\S+@\S+$/.test(fmt(s.emailTemplate, { n: 1 }))) throw new Error('Email template does not produce a valid email address.');
  try { new URL(s.ptpUrl); } catch (_) { throw new Error('PTP URL is not a valid URL.'); }
}

function log(text, level) {
  logs.push({ t: Date.now(), level: level || 'info', text: String(text).slice(0, 300) });
  if (logs.length > MAX_LOG) logs.splice(0, logs.length - MAX_LOG);
  saveSoon();
}

/* ------------------------------------------------------------------ */
/* Persistence                                                          */
/* ------------------------------------------------------------------ */

function saveSoon() {
  if (saveTimer) return;
  saveTimer = setTimeout(() => { saveTimer = null; save(); }, 250);
}
async function save() {
  if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
  try { await chrome.storage.local.set({ settings, accounts, logs, nextId, job }); }
  catch (e) { console.error('save failed', e); }
}

function setJob(patch) {
  Object.assign(job, patch);
  job.progressAt = Date.now();
  updateBadge();
  saveSoon();
}

function setStep(step, message, extra) {
  setJob({ step, message: message || job.message, retries: 0, ...(extra || {}) });
}

/* ------------------------------------------------------------------ */
/* Startup / recovery                                                   */
/* ------------------------------------------------------------------ */

const ready = (async function init() {
  const d = await chrome.storage.local.get(null);
  settings = sanitizeSettings(d.settings || {});
  accounts = Array.isArray(d.accounts) ? d.accounts.map(migrateAccount).filter(Boolean) : [];
  logs = Array.isArray(d.logs) ? d.logs : [];
  nextId = Number.isFinite(d.nextId) && d.nextId > 0 ? d.nextId : 12;
  job = Object.assign(emptyJob(), d.job || {});

  // v1 stored its state in loose keys; drop them
  const legacy = ['isRunning', 'step', 'currentId', 'currentEmail', 'extractedUserId', 'status'].filter((k) => k in d);
  if (legacy.length) await chrome.storage.local.remove(legacy);

  if (job.status === 'running') startWatchdog();
  updateBadge();
  await save();
})().catch((e) => console.error('init failed', e));

function migrateAccount(a) {
  if (!a || !a.email) return null;
  const n = Number.isFinite(a.n) ? a.n : Number.isFinite(a.id) ? a.id : parseInt(String(a.info || '').replace(/\D+/g, ' ').trim(), 10) || 0;
  return {
    n,
    email: a.email,
    userId: a.userId || '',
    info: a.info || infoFor(n, a.userId || ''),
    status: a.status || 'complete',
    createdAt: a.createdAt || 0,
    completedAt: a.completedAt || 0,
    note: a.note || ''
  };
}

/* ------------------------------------------------------------------ */
/* Messaging                                                            */
/* ------------------------------------------------------------------ */

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || typeof msg.cmd !== 'string') return false;
  ready.then(() => handle(msg, sender))
    .then((r) => sendResponse({ ok: true, ...(r || {}) }))
    .catch((e) => sendResponse({ ok: false, error: (e && e.message) || String(e) }));
  return true;
});

async function handle(msg, sender) {
  switch (msg.cmd) {
    case 'hello': return hello(sender);
    case 'event': return onEvent(msg, sender);
    case 'saveSettings': {
      const s = sanitizeSettings({ ...settings, ...(msg.settings || {}) });
      validateSettings(s);
      settings = s;
      await save();
      return { settings };
    }
    case 'setNextId': {
      const n = Math.floor(Number(msg.value));
      if (!(n > 0)) throw new Error('Next ID must be a positive number.');
      nextId = n;
      await save();
      return {};
    }
    case 'start': return startJob(msg);
    case 'pause': return pauseJob();
    case 'resume': return resumeJob(false);
    case 'retry': return resumeJob(true);
    case 'skip': return skipAccount();
    case 'stop': return stopJob();
    case 'deleteAccount': {
      accounts = accounts.filter((a) => a.email !== msg.email);
      await save();
      return {};
    }
    case 'clearAccounts': accounts = []; await save(); return {};
    case 'clearLog': logs = []; await save(); return {};
    case 'importAccounts': return importAccounts(msg.items);
    case 'resetSettings': settings = { ...DEFAULTS }; await save(); return { settings };
    case 'ping': return {};
    default: throw new Error('Unknown command: ' + msg.cmd);
  }
}

function hello(sender) {
  const tabId = sender && sender.tab && sender.tab.id;
  const act = job.status === 'running' && tabId !== undefined && tabId === job.tabId;
  if (act) { job.progressAt = Date.now(); saveSoon(); }
  return { act, job, settings };
}

/* ------------------------------------------------------------------ */
/* Job control                                                          */
/* ------------------------------------------------------------------ */

async function findTab() {
  const match = { url: BASE + '/*' };
  const active = await chrome.tabs.query({ ...match, active: true, lastFocusedWindow: true });
  if (active[0]) return active[0];
  const any = await chrome.tabs.query(match);
  return any[0] || null;
}

async function tabExists(id) {
  if (id === null || id === undefined) return false;
  try { await chrome.tabs.get(id); return true; } catch (_) { return false; }
}

async function navigate(url) {
  try { await chrome.tabs.update(job.tabId, { url }); return true; }
  catch (e) { await failJob('Could not control the neon.today tab (was it closed?).'); return false; }
}

async function startJob(msg) {
  if (job.status === 'running' || job.status === 'paused' || job.status === 'error') {
    throw new Error('A run is already ' + job.status + '. Stop it first.');
  }
  const count = Math.max(1, Math.min(500, Math.floor(Number(msg.count) || 1)));
  const startId = Math.floor(Number(msg.startId));
  if (startId > 0) nextId = startId;
  settings.batchCount = count;
  validateSettings(settings);

  let tab = await findTab();
  if (tab) await chrome.tabs.update(tab.id, { url: URLS.REGISTER, active: true });
  else tab = await chrome.tabs.create({ url: URLS.REGISTER, active: true });

  job = Object.assign(emptyJob(), {
    status: 'running',
    step: 'REGISTER',
    tabId: tab.id,
    currentN: nextId,
    currentEmail: emailFor(nextId),
    batchTotal: count,
    startedAt: Date.now(),
    progressAt: Date.now(),
    message: 'Starting ' + emailFor(nextId) + '...'
  });
  log('Started batch of ' + count + ' account' + (count > 1 ? 's' : '') + ' from #' + nextId + '.');
  updateBadge();
  startWatchdog();
  await save();
  return {};
}

function stepUrl(step) { return URLS[step] || URLS.REGISTER; }

async function pauseJob() {
  if (job.status !== 'running') return {};
  setJob({ status: 'paused', message: 'Paused at step ' + job.step + '.' });
  stopWatchdog();
  log('Paused.');
  await save();
  return {};
}

async function resumeJob(reset) {
  if (job.status !== 'paused' && job.status !== 'error') return {};
  if (!(await tabExists(job.tabId))) {
    const tab = await chrome.tabs.create({ url: stepUrl(job.step), active: true });
    job.tabId = tab.id;
  } else {
    await chrome.tabs.update(job.tabId, { url: stepUrl(job.step), active: true }).catch(() => {});
  }
  const patch = { status: 'running', retries: 0, message: (reset ? 'Retrying ' : 'Resumed at ') + 'step ' + job.step + '...' };
  if (reset) Object.assign(patch, { attempt: 0, triedCaptcha: [], regSubmitted: false, loginAttempt: 0, loginSubmitted: false, ptpAttempt: 0, ptpSubmitted: false, logoutClicks: 0 });
  setJob(patch);
  log(reset ? 'Retrying step ' + job.step + '.' : 'Resumed.');
  startWatchdog();
  await save();
  return {};
}

async function stopJob() {
  if (job.status === 'idle' || job.status === 'done' || job.status === 'stopped') return {};
  stopWatchdog();
  setJob({ status: 'stopped', step: 'IDLE', message: 'Stopped by user.', finishedAt: Date.now() });
  log('Stopped by user.');
  await save();
  return {};
}

async function skipAccount() {
  if (job.status !== 'paused' && job.status !== 'error') throw new Error('Nothing to skip right now.');
  log('Skipped account #' + job.currentN + '.', 'warn');
  job.failed++;
  nextId = Math.max(nextId, job.currentN + 1);
  job.status = 'running';
  await advance();
  return {};
}

async function failJob(message) {
  stopWatchdog();
  setJob({ status: 'error', message });
  log(message, 'error');
  notify('Neon Automator needs attention', message);
  await save();
}

async function finishJob() {
  stopWatchdog();
  const ok = job.batchDone - job.failed;
  setJob({
    status: 'done',
    step: 'DONE',
    finishedAt: Date.now(),
    message: 'Finished: ' + ok + ' account' + (ok === 1 ? '' : 's') + ' created' + (job.failed ? ', ' + job.failed + ' need attention' : '') + '.'
  });
  log(job.message, 'ok');
  notify('Neon Automator finished', job.message);
  await save();
}

// Move on after an account is finished (or skipped).
async function advance() {
  job.batchDone++;
  if (job.batchDone >= job.batchTotal) return finishJob();
  const n = nextId;
  setJob({
    step: 'REGISTER',
    currentN: n,
    currentEmail: emailFor(n),
    userId: '',
    attempt: 0,
    triedCaptcha: [],
    regSubmitted: false,
    loginAttempt: 0,
    loginSubmitted: false,
    ptpAttempt: 0,
    ptpSubmitted: false,
    logoutClicks: 0,
    retries: 0,
    message: 'Next account: ' + emailFor(n)
  });
  await save();
  const delay = Math.max(0, settings.betweenDelay) * 1000;
  const runId = job.startedAt;
  setTimeout(async () => {
    if (job.status === 'running' && job.step === 'REGISTER' && job.startedAt === runId) await navigate(URLS.REGISTER);
  }, delay);
}

/* ------------------------------------------------------------------ */
/* Events from the content script                                       */
/* ------------------------------------------------------------------ */

function currentAccount() { return accounts.find((a) => a.n === job.currentN && a.email === job.currentEmail); }

function pickCaptcha() {
  const chars = Array.from(new Set(settings.captchaChars.split('')));
  let pool = chars.filter((c) => !job.triedCaptcha.includes(c));
  if (!pool.length) { job.triedCaptcha = []; pool = chars; }
  const c = pool[Math.floor(Math.random() * pool.length)];
  job.triedCaptcha.push(c);
  return c;
}

const EMAIL_TAKEN = /(already|exist|taken|in use|used|registered).*(email|e-mail|account|user)|(email|e-mail|account|user).*(already|exist|taken|in use|used)/i;

async function onEvent(msg, sender) {
  const tabId = sender && sender.tab && sender.tab.id;
  if (job.status !== 'running' || tabId !== job.tabId) return { ignored: true };
  job.progressAt = Date.now();

  switch (msg.type) {
    case 'log':
      log(msg.text, msg.level);
      return {};

    case 'prelogout':
      setStep('PRELOGOUT', 'Already signed in - signing out first...', { logoutClicks: 0 });
      log('An old session was open; signing out before registering.');
      return {};

    case 'regSubmitting': {
      const captcha = pickCaptcha();
      setJob({ regSubmitted: true, attempt: job.attempt + 1, message: 'Registering ' + job.currentEmail + ' (try ' + (job.attempt + 1) + ')...' });
      return { captcha, password: settings.password };
    }

    case 'regFailed': {
      const err = String(msg.error || '').trim();
      if (err && EMAIL_TAKEN.test(err) && !/captcha/i.test(err)) {
        if (settings.onEmailTaken === 'stop') { await failJob(job.currentEmail + ' is already registered: ' + err); return { action: 'abort' }; }
        const n = job.currentN + 1;
        nextId = n;
        log(job.currentEmail + ' looks taken (' + err + '). Trying #' + n + '.', 'warn');
        setJob({ currentN: n, currentEmail: emailFor(n), attempt: 0, triedCaptcha: [], regSubmitted: false, message: 'Email taken - trying ' + emailFor(n) });
        return { action: 'retry', email: job.currentEmail };
      }
      if (job.attempt >= settings.maxRegisterAttempts) {
        await failJob('Registration failed after ' + job.attempt + ' tries' + (err ? ': ' + err : '.'));
        return { action: 'abort' };
      }
      log('Registration try ' + job.attempt + ' was rejected' + (err ? ' (' + err + ')' : '') + '. Retrying with a new captcha.', 'warn');
      setJob({ regSubmitted: false });
      return { action: 'retry', email: job.currentEmail };
    }

    case 'registered':
      setStep('LOGIN', 'Registered ' + job.currentEmail + '. Signing in...', { regSubmitted: false });
      log('Registered ' + job.currentEmail + ' (try ' + job.attempt + ').', 'ok');
      return {};

    case 'step':
      setStep(msg.step, msg.message);
      return {};

    case 'loginSubmitting':
      setStep('GET_ID', 'Signing in as ' + job.currentEmail + '...', { loginSubmitted: true, loginAttempt: job.loginAttempt + 1 });
      return { password: settings.password };

    case 'loginFailed': {
      if (job.loginAttempt >= 3) { await failJob('Could not sign in as ' + job.currentEmail + (msg.error ? ': ' + msg.error : '.')); return { action: 'abort' }; }
      log('Sign-in attempt ' + job.loginAttempt + ' did not go through' + (msg.error ? ' (' + msg.error + ')' : '') + '. Retrying.', 'warn');
      setJob({ loginSubmitted: false });
      return { action: 'retry' };
    }

    case 'idExtracted': {
      const userId = String(msg.userId || '').trim();
      if (!userId) return {};
      const now = Date.now();
      const existing = currentAccount();
      if (existing) Object.assign(existing, { userId, info: infoFor(job.currentN, userId) });
      else accounts.push({ n: job.currentN, email: job.currentEmail, userId, info: infoFor(job.currentN, userId), status: 'partial', createdAt: now, completedAt: 0, note: 'PTP pending' });
      nextId = Math.max(nextId, job.currentN + 1);
      if (!Array.isArray(job.batchEmails)) job.batchEmails = [];
      if (!job.batchEmails.includes(job.currentEmail)) job.batchEmails.push(job.currentEmail);
      setStep('ADD_PTP', 'Got ID ' + userId + '. Adding PTP campaign...', { userId, loginSubmitted: false });
      log('Saved ' + infoFor(job.currentN, userId) + '.', 'ok');
      await save();
      return {};
    }

    case 'ptpSubmitting':
      setJob({ ptpSubmitted: true, ptpAttempt: job.ptpAttempt + 1, message: 'Submitting PTP campaign (try ' + (job.ptpAttempt + 1) + ')...' });
      return { url: settings.ptpUrl };

    case 'ptpFailed': {
      if (job.ptpAttempt >= 3) {
        const a = currentAccount();
        if (a) a.note = 'PTP not added';
        log('PTP could not be added for #' + job.currentN + ' (' + (msg.error || 'no message') + '). Account kept; signing out.', 'error');
        job.failed++;
        setStep('LOGOUT', 'PTP failed for #' + job.currentN + '. Signing out...', { ptpSubmitted: false, logoutClicks: 0 });
        await save();
        return { action: 'logout' };
      }
      log('PTP attempt ' + job.ptpAttempt + ' did not go through' + (msg.error ? ' (' + msg.error + ')' : '') + '. Retrying.', 'warn');
      setJob({ ptpSubmitted: false });
      return { action: 'retry' };
    }

    case 'ptpAdded': {
      const a = currentAccount();
      if (a && a.status !== 'complete') Object.assign(a, { status: 'complete', completedAt: Date.now(), note: '' });
      setStep('LOGOUT', 'PTP added for #' + job.currentN + '. Signing out...', { ptpSubmitted: false, logoutClicks: 0 });
      log('PTP campaign added for #' + job.currentN + '.', 'ok');
      await save();
      return {};
    }

    case 'logoutClicking': {
      if (job.logoutClicks >= 4) { await failJob('Sign-out did not work after 4 clicks. Please sign out manually and press Retry.'); return { action: 'abort' }; }
      setJob({ logoutClicks: job.logoutClicks + 1 });
      return {};
    }

    case 'loggedOut': {
      if (job.step === 'PRELOGOUT') {
        setStep('REGISTER', 'Signed out. Registering ' + job.currentEmail + '...');
        return { next: 'register' };
      }
      if (job.step !== 'LOGOUT') return { ignored: true };
      log('Signed out. Account #' + job.currentN + ' done.', 'ok');
      await advance();
      return { next: job.status === 'running' ? 'wait' : 'done' };
    }

    case 'fail':
      await failJob(msg.message || 'Unknown error.');
      return { action: 'abort' };

    default:
      return {};
  }
}

/* ------------------------------------------------------------------ */
/* Import                                                               */
/* ------------------------------------------------------------------ */

async function importAccounts(items) {
  if (!Array.isArray(items)) throw new Error('Nothing to import.');
  let added = 0;
  for (const it of items) {
    if (!it) continue;
    const userId = String(it.userId || '').trim();
    const n = Number.isFinite(it.n) ? it.n : Number(it.n) || 0;
    const email = String(it.email || (n ? emailFor(n) : '')).trim();
    if (!email || !userId) continue;
    if (accounts.some((a) => a.email === email)) continue;
    accounts.push({
      n, email, userId,
      info: String(it.info || infoFor(n, userId)),
      status: it.status === 'partial' ? 'partial' : 'complete',
      createdAt: Number(it.createdAt) || 0,
      completedAt: Number(it.completedAt) || 0,
      note: String(it.note || '')
    });
    if (n >= nextId) nextId = n + 1;
    added++;
  }
  accounts.sort((a, b) => a.n - b.n);
  log('Imported ' + added + ' account' + (added === 1 ? '' : 's') + '.');
  await save();
  return { added };
}

/* ------------------------------------------------------------------ */
/* Watchdog                                                             */
/* ------------------------------------------------------------------ */

function startWatchdog() {
  chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
  if (!watchTimer) watchTimer = setInterval(() => { ready.then(checkStuck); }, 5000);
}
function stopWatchdog() {
  chrome.alarms.clear(ALARM);
  if (watchTimer) { clearInterval(watchTimer); watchTimer = null; }
}

async function checkStuck() {
  if (job.status !== 'running') return;
  if (!(await tabExists(job.tabId))) {
    setJob({ status: 'paused', message: 'The neon.today tab was closed. Press Resume to continue in a new tab.' });
    stopWatchdog();
    log('Tab closed - paused.', 'warn');
    await save();
    return;
  }
  if (Date.now() - job.progressAt < settings.stepTimeout * 1000) return;
  if (job.retries >= MAX_STEP_RETRIES) {
    await failJob('Stuck on step ' + job.step + ' for too long. Check the page, then press Retry.');
    return;
  }
  job.retries++;
  job.progressAt = Date.now();
  log('Step ' + job.step + ' made no progress - reloading (retry ' + job.retries + '/' + MAX_STEP_RETRIES + ').', 'warn');
  await save();
  await navigate(stepUrl(job.step));
}

chrome.alarms.onAlarm.addListener((a) => {
  if (a.name !== ALARM) return;
  ready.then(() => {
    if (job.status === 'running') { startWatchdog(); return checkStuck(); }
    chrome.alarms.clear(ALARM);
  });
});

chrome.tabs.onRemoved.addListener((id) => {
  ready.then(() => {
    if (job.status === 'running' && id === job.tabId) checkStuck();
  });
});

/* ------------------------------------------------------------------ */
/* Badge, notifications, side panel                                     */
/* ------------------------------------------------------------------ */

function updateBadge() {
  let text = '', color = '#10b981';
  if (job.status === 'running') { text = Math.min(job.batchDone + 1, job.batchTotal) + '/' + job.batchTotal; color = '#0ea5e9'; }
  else if (job.status === 'paused') { text = '||'; color = '#f59e0b'; }
  else if (job.status === 'error') { text = '!'; color = '#ef4444'; }
  else if (job.status === 'done') { text = 'OK'; color = '#10b981'; }
  try {
    chrome.action.setBadgeText({ text });
    chrome.action.setBadgeBackgroundColor({ color });
  } catch (_) { /* ignore */ }
}

function notify(title, message) {
  if (!settings.notify) return;
  try {
    chrome.notifications.create({ type: 'basic', iconUrl: 'icons/icon128.png', title, message: String(message).slice(0, 200) });
  } catch (_) { /* ignore */ }
}

function enablePanel() {
  try { chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {}); } catch (_) { /* ignore */ }
}
enablePanel();
chrome.runtime.onInstalled.addListener(enablePanel);
chrome.runtime.onStartup.addListener(enablePanel);
