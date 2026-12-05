'use strict';
/* =====================================================================
   Neon Automator - content script (runs on https://neon.today/*)

   Thin page driver. On every page load it asks the background worker
   whether this tab is the one being automated and what step is active,
   does that step's DOM work, and reports events back. All decisions
   (retries, counters, saving accounts, next account) live in the worker.
   ===================================================================== */
(function () {
  if (window.__neonAutomatorLoaded) return;
  window.__neonAutomatorLoaded = true;

  const BASE = 'https://neon.today';
  const URLS = {
    REGISTER: BASE + '/welcome/register',
    LOGIN: BASE + '/welcome/login',
    GET_ID: BASE + '/dash/andrusha',
    ADD_PTP: BASE + '/dash/add_ptp'
  };
  const SPEED = { fast: 0.5, normal: 1, slow: 2 };
  const CANCEL = { cancelled: true };

  let settings = {};
  let job = {};
  let cancelled = false;

  /* ---------------- messaging ---------------- */

  function send(msg) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(msg, (r) => {
          if (chrome.runtime.lastError) return resolve(null);
          resolve(r || null);
        });
      } catch (_) { resolve(null); }
    });
  }
  const ev = (type, extra) => send({ cmd: 'event', type, ...(extra || {}) });
  const say = (text, level) => ev('log', { text, level });

  /* ---------------- timing helpers ---------------- */

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  async function wait(ms) {
    const k = SPEED[settings.speed] || 1;
    await sleep(ms * k * (0.85 + Math.random() * 0.3));
    if (cancelled) throw CANCEL;
  }

  // Poll until fn() returns something truthy (or timeout). Resolves null on timeout.
  async function waitFor(fn, timeout, interval) {
    const end = Date.now() + (timeout || 10000);
    while (Date.now() < end) {
      let v = null;
      try { v = fn(); } catch (_) { /* keep waiting */ }
      if (v) return v;
      await sleep(interval || 150);
      if (cancelled) throw CANCEL;
    }
    return null;
  }

  /* ---------------- DOM helpers ---------------- */

  const $ = (sel) => document.querySelector(sel);
  const bodyText = () => (document.body && document.body.innerText) || '';
  const nav = (url) => { if (location.href !== url) location.href = url; else location.reload(); };

  function setValue(el, value) {
    if (!el) return;
    el.focus();
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) desc.set.call(el, value); else el.value = value;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    el.dispatchEvent(new Event('blur', { bubbles: true }));
  }

  function readError() {
    const sels = ['.materialize-red-text', '.red-text', '.card-panel.red', '.card-panel.red.lighten-2', '.helper-text.invalid', '.invalid', '.error', '.alert', '.alert-danger', '[class*="error"]', '.toast'];
    for (const s of sels) {
      for (const el of document.querySelectorAll(s)) {
        const t = (el.innerText || el.textContent || '').trim();
        if (t && t.length < 400) return t.replace(/\s+/g, ' ').slice(0, 160);
      }
    }
    return '';
  }

  // Materialize <select>: drive the fancy dropdown like a person would, then make sure the real <select> agrees.
  async function chooseOption(selector, text, fallbackValue) {
    const selectEl = $(selector);
    if (!selectEl) return false;
    const opt = Array.from(selectEl.options || []).find((o) => o.textContent.trim().includes(text));
    const value = opt ? opt.value : fallbackValue;

    try {
      const wrapper = selectEl.closest('.select-wrapper');
      const trigger = wrapper && wrapper.querySelector('input.select-dropdown');
      if (trigger) {
        trigger.click();
        await wait(300);
        const ulId = trigger.getAttribute('data-target');
        const ul = (ulId && document.getElementById(ulId)) || wrapper.querySelector('ul.dropdown-content');
        if (ul) {
          const li = Array.from(ul.querySelectorAll('li')).find((x) => x.textContent.trim().includes(text));
          if (li) { li.click(); await wait(250); }
        }
      }
    } catch (e) { if (e === CANCEL) throw e; }

    selectEl.value = value;
    selectEl.dispatchEvent(new Event('change', { bubbles: true }));
    return selectEl.value === value;
  }

  /* ---------------- on-page badge ---------------- */

  let badge = null;
  function mountBadge() {
    if (badge) return;
    const host = document.createElement('div');
    host.style.cssText = 'all:initial;position:fixed;right:14px;bottom:14px;z-index:2147483647;';
    const root = host.attachShadow({ mode: 'open' });
    root.innerHTML = `
      <style>
        .b{font:12px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#eafff6;background:rgba(10,18,32,.92);
           border:1px solid rgba(16,185,129,.55);border-radius:12px;padding:9px 12px;box-shadow:0 8px 24px rgba(0,0,0,.35);
           display:flex;align-items:center;gap:10px;max-width:320px}
        .dot{width:9px;height:9px;border-radius:50%;background:#10b981;flex:none;animation:p 1.3s infinite}
        @keyframes p{0%{box-shadow:0 0 0 0 rgba(16,185,129,.6)}100%{box-shadow:0 0 0 8px rgba(16,185,129,0)}}
        .t{display:flex;flex-direction:column;min-width:0}
        b{font-size:11px;letter-spacing:.04em;text-transform:uppercase;color:#6ee7b7}
        span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#cbd5e1}
        button{all:unset;cursor:pointer;font-weight:700;font-size:11px;color:#fca5a5;padding:4px 8px;border:1px solid rgba(248,113,113,.5);border-radius:8px}
        button:hover{background:rgba(248,113,113,.18)}
      </style>
      <div class="b"><div class="dot"></div><div class="t"><b id="s">Neon Automator</b><span id="m"></span></div><button id="x">Stop</button></div>`;
    root.getElementById('x').addEventListener('click', () => send({ cmd: 'stop' }));
    document.documentElement.appendChild(host);
    badge = { host, s: root.getElementById('s'), m: root.getElementById('m') };
  }
  function updateBadge(j) {
    if (!j || j.status !== 'running') { if (badge) { badge.host.remove(); badge = null; } return; }
    mountBadge();
    badge.s.textContent = 'Neon Automator - ' + (j.batchDone + 1) + '/' + j.batchTotal + ' - ' + j.step;
    badge.m.textContent = j.message || '';
  }

  // Stop immediately when the user pauses/stops, and keep the badge in sync.
  try {
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area !== 'local' || !changes.job) return;
      const j = changes.job.newValue;
      if (!j || j.status !== 'running') cancelled = true;
      updateBadge(j);
    });
  } catch (_) { /* extension reloaded */ }

  /* ---------------- step: REGISTER ---------------- */

  const isLoggedInPath = (p) => /^\/(dash|advertise)(\/|$)/.test(p);
  const signInLink = () => $('a[href="/welcome/login"]');

  function registerForm() {
    const email = $('#email[name="email"]');
    const pass = $('#password[name="password"]');
    const captcha = $('#captcha[name="captcha"]');
    const terms = $('input[type="checkbox"][name="read"]');
    const submit = $('input[type="submit"][value="Sign up"]');
    return email && pass && captcha && terms && submit ? { email, pass, captcha, terms, submit } : null;
  }
  const registeredNow = () => /You are registered/i.test(bodyText()) && signInLink();

  async function stepRegister(path) {
    if (isLoggedInPath(path)) {
      await ev('prelogout');
      return doLogout();
    }
    if (!path.includes('/welcome/register')) return nav(URLS.REGISTER);

    const found = await waitFor(() => registeredNow() || registerForm(), 12000);
    if (!found) return say('Register page: form not found yet.', 'warn');

    if (registeredNow()) {
      await ev('registered');
      await wait(600);
      signInLink().click();
      return;
    }

    let email = job.currentEmail;
    if (job.regSubmitted) {
      const r = await ev('regFailed', { error: readError() });
      if (!r || r.action !== 'retry') return;
      email = r.email || email;
    }

    const f = registerForm();
    await wait(400);
    const r = await ev('regSubmitting');
    if (!r || r.captcha === undefined) return;

    setValue(f.email, email);   await wait(200);
    setValue(f.pass, r.password); await wait(200);
    setValue(f.captcha, r.captcha); await wait(200);
    if (!f.terms.checked) f.terms.click();
    await wait(300);
    f.submit.click();
  }

  /* ---------------- step: LOGIN / GET_ID ---------------- */

  function loginForm() {
    const email = $('#pochta[name="pochta"]');
    const pass = $('#password[name="password"]');
    const submit = $('input[type="submit"][value="Sign in"]');
    return email && pass && submit ? { email, pass, submit } : null;
  }

  async function stepLogin(path) {
    if (isLoggedInPath(path)) {
      await ev('step', { step: 'GET_ID', message: 'Already signed in.' });
      return nav(URLS.GET_ID);
    }
    if (path.includes('/welcome/register')) {
      const link = await waitFor(signInLink, 6000);
      return link ? link.click() : nav(URLS.LOGIN);
    }
    if (!path.includes('/welcome/login')) return nav(URLS.LOGIN);

    const f = await waitFor(loginForm, 12000);
    if (!f) return say('Login page: form not found yet.', 'warn');

    if (job.loginSubmitted) {
      const r = await ev('loginFailed', { error: readError() });
      if (!r || r.action !== 'retry') return;
    }
    await wait(400);
    const r = await ev('loginSubmitting');
    if (!r || !r.password) return;
    setValue(f.email, job.currentEmail); await wait(200);
    setValue(f.pass, r.password);        await wait(300);
    f.submit.click();
  }

  function findUserId() {
    for (const p of document.querySelectorAll('p')) {
      if (p.textContent.includes('Your id:')) {
        const b = p.querySelector('b');
        if (b && b.textContent.trim()) return b.textContent.trim();
      }
    }
    return null;
  }

  async function stepGetId(path) {
    if (path.includes('/welcome/')) return stepLogin(path);
    if (!path.includes('/dash/andrusha')) return nav(URLS.GET_ID);

    const id = await waitFor(findUserId, 12000);
    if (!id) return say('Waiting for the "Your id" element on /dash/andrusha...', 'warn');
    await ev('idExtracted', { userId: id });
    await wait(500);
    nav(URLS.ADD_PTP);
  }

  /* ---------------- step: ADD_PTP ---------------- */

  const manageLink = () => $('a[href="https://neon.today/advertise/ptp"], a[href="/advertise/ptp"]');
  const ptpAddedNow = () => /Advertisement successfully added/i.test(bodyText()) && manageLink();
  const ptpForm = () => {
    const url = $('#url[name="url"]');
    const add = $('input[type="submit"][value="Add"]');
    return url && add ? { url, add } : null;
  };

  async function stepAddPtp(path) {
    if (path.includes('/advertise/ptp')) {          // already on the manage page = it worked
      await ev('ptpAdded');
      return doLogout();
    }
    if (!path.includes('/dash/add_ptp')) return nav(URLS.ADD_PTP);

    const found = await waitFor(() => ptpAddedNow() || ptpForm(), 12000);
    if (!found) return say('Add PTP page: form not found yet.', 'warn');

    if (ptpAddedNow()) {
      await ev('ptpAdded');
      await wait(600);
      manageLink().click();
      return;
    }

    if (job.ptpSubmitted) {
      const r = await ev('ptpFailed', { error: readError() });
      if (r && r.action === 'logout') return doLogout();
      if (!r || r.action !== 'retry') return;
    }

    const f = ptpForm();
    await wait(400);
    const r = await ev('ptpSubmitting');
    if (!r || !r.url) return;

    setValue(f.url, r.url); await wait(300);
    const geoOk = await chooseOption('#geosel', settings.geoText, settings.geoValue);
    await wait(300);
    const devOk = await chooseOption('#mobilesel', settings.deviceText, settings.deviceValue);
    await wait(400);
    if (!geoOk || !devOk) await say('Warning: could not confirm ' + (!geoOk ? 'country' : 'device') + ' selection; submitting anyway.', 'warn');
    f.add.click();
  }

  /* ---------------- step: LOGOUT / PRELOGOUT ---------------- */

  const exitLink = () => $('#exitm') || Array.from(document.querySelectorAll('a')).find((a) => a.textContent.includes('power_settings_new'));

  async function doLogout() {
    const link = await waitFor(exitLink, 9000);
    if (!link) return say('Sign-out link not found yet.', 'warn');
    const r = await ev('logoutClicking');
    if (r && r.action === 'abort') return;
    await wait(500);
    link.click();
    await wait(700);
    const confirmBtn = $('#exitmodal a[href*="logout"], #exitmodal a[href*="exit"], #exitmodal .btn');
    if (confirmBtn) confirmBtn.click();
  }

  async function stepLogout(path) {
    if (!isLoggedInPath(path) && !exitLink()) {
      const r = await ev('loggedOut');
      if (r && r.next === 'register') nav(URLS.REGISTER);
      return;
    }
    return doLogout();
  }

  /* ---------------- router ---------------- */

  async function route() {
    const path = location.pathname;
    switch (job.step) {
      case 'REGISTER': return stepRegister(path);
      case 'LOGIN': return stepLogin(path);
      case 'GET_ID': return stepGetId(path);
      case 'ADD_PTP': return stepAddPtp(path);
      case 'PRELOGOUT':
      case 'LOGOUT': return stepLogout(path);
      default: return undefined;
    }
  }

  async function main() {
    const hello = await send({ cmd: 'hello' });
    if (!hello || !hello.act) return;
    job = hello.job;
    settings = hello.settings || {};
    updateBadge(job);
    try {
      await route();
    } catch (e) {
      if (e === CANCEL) return;
      console.error('[Neon Automator]', e);
      say('Page error: ' + ((e && e.message) || e), 'warn');
    }
  }

  main();
})();
