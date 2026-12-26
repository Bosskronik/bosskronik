(function () {
  'use strict';
  var API = 'https://countapi.mileshilliard.com/api/v1/';
  var PREFIX = 'bosskronik-site-2026-';
  var TOTAL = PREFIX + 'visits-total';
  var OWNER = 'bk_owner_stats';
  var SESSION = 'bk_visit_counted';
  var owner = false, counted = false, timer = null, sequence = 0;
  var pill = null, label = null, refreshButton = null;
  var known = Object.create(null);

  function get(type, key) {
    try { return window[type].getItem(key); } catch (e) { return null; }
  }
  function set(type, key, value) {
    try {
      if (value === null) window[type].removeItem(key);
      else window[type].setItem(key, value);
    } catch (e) {}
  }
  function today() {
    var parts = new Intl.DateTimeFormat('en-US', {
      timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit'
    }).formatToParts(new Date());
    var p = {};
    parts.forEach(function (part) { p[part.type] = part.value; });
    return p.year + '-' + p.month + '-' + p.day;
  }
  function dailyKey(day) { return PREFIX + 'visits-' + day; }

  async function request(path, text) {
    var controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timeout = controller ? setTimeout(function () { controller.abort(); }, 10000) : null;
    try {
      var options = { credentials: 'omit', referrerPolicy: 'no-referrer', cache: 'no-store' };
      if (controller) options.signal = controller.signal;
      if (path.indexOf('hit/') === 0) options.keepalive = true;
      var response = await fetch(API + path, options);
      if (!response.ok) throw new Error('Counter unavailable');
      return text ? await response.text() : await response.json();
    } finally {
      if (timeout) clearTimeout(timeout);
    }
  }
  function integer(value) {
    if (value === null || value === undefined || !/^\d+$/.test(String(value).trim())) {
      throw new Error('Invalid counter value');
    }
    var n = Number(value);
    if (!Number.isSafeInteger(n)) throw new Error('Invalid counter value');
    return n;
  }
  async function read(key) {
    if (!known[key]) {
      // The read-only badge returns zero for a day with no visits, without a 404.
      var svg = await request('get/' + key + '/shield?t=' + Date.now(), true);
      var doc = new DOMParser().parseFromString(svg, 'image/svg+xml');
      var nodes = doc.querySelectorAll('text');
      if (!nodes.length) throw new Error('Invalid counter response');
      var badge = integer(nodes[nodes.length - 1].textContent);
      if (badge === 0) return 0;
    }
    var data = await request('get/' + key + '?t=' + Date.now(), false);
    var value = integer(data.value);
    known[key] = true;
    return value;
  }

  function markSession() {
    counted = true;
    set('sessionStorage', SESSION, '1');
  }
  function countVisit() {
    if (owner || counted || get('sessionStorage', SESSION) === '1') return;
    markSession();
    var day = today();
    [TOTAL, dailyKey(day)].forEach(function (key) {
      request('hit/' + key, false).catch(function () {});
    });
  }

  function build() {
    if (pill) return;
    var style = document.createElement('style');
    style.textContent =
      '#bk-owner-counter{position:fixed;right:12px;bottom:calc(12px + env(safe-area-inset-bottom,0px));z-index:2147483000;' +
      'display:flex;align-items:center;gap:6px;max-width:calc(100vw - 24px);padding:5px 7px 5px 12px;' +
      'background:rgba(14,17,32,.94);border:1px solid rgba(255,255,255,.16);border-radius:999px;' +
      'box-shadow:0 4px 18px rgba(0,0,0,.35);color:#f5f7fc;font:600 12px/1.4 Rajdhani,sans-serif;' +
      'letter-spacing:.2px;direction:ltr;backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px)}' +
      '#bk-owner-counter[hidden]{display:none!important}' +
      '#bk-owner-counter b{color:#ff8a2a;font-weight:700}' +
      '#bk-owner-counter button{display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;' +
      'width:22px;height:22px;padding:0;border:0;border-radius:50%;background:transparent;color:#b6bdce;' +
      'font:600 16px/1 Rajdhani,sans-serif;cursor:pointer}' +
      '#bk-owner-counter button:hover{color:#ff8a2a;background:rgba(255,255,255,.1)}' +
      '#bk-owner-counter button:focus-visible{outline:2px solid #ff8a2a;outline-offset:1px}' +
      '@media print{#bk-owner-counter{display:none!important}}';
    document.head.appendChild(style);
    pill = document.createElement('div');
    pill.id = 'bk-owner-counter';
    pill.hidden = true;
    pill.setAttribute('role', 'region');
    pill.setAttribute('aria-label', 'Private visitor statistics');
    pill.title = 'Visitor sessions. Today uses Eastern Time.';
    label = document.createElement('span');
    refreshButton = document.createElement('button');
    refreshButton.type = 'button';
    refreshButton.textContent = '↻';
    refreshButton.title = 'Refresh visitor count';
    refreshButton.setAttribute('aria-label', 'Refresh visitor count');
    var hide = document.createElement('button');
    hide.type = 'button';
    hide.textContent = '×';
    hide.title = 'Hide visitor count';
    hide.setAttribute('aria-label', 'Hide visitor count');
    refreshButton.addEventListener('click', refresh);
    hide.addEventListener('click', function () { changeOwner(false); });
    pill.appendChild(label);
    pill.appendChild(refreshButton);
    pill.appendChild(hide);
    document.body.appendChild(pill);
  }

  function show(total, day) {
    label.textContent = '';
    function add(text, value) {
      label.appendChild(document.createTextNode(text));
      var b = document.createElement('b');
      b.textContent = value === null ? '—' : value.toLocaleString('en-US');
      label.appendChild(b);
    }
    add('Visitors: ', total);
    add(' · Today: ', day);
  }

  async function refresh() {
    if (!owner || !pill) return;
    var current = ++sequence;
    var day = today();
    refreshButton.disabled = true;
    try {
      var results = await Promise.all([TOTAL, dailyKey(day)].map(function (key) {
        return read(key).then(function (v) { return v; }, function () { return null; });
      }));
      if (!owner || current !== sequence) return;
      show(results[0], results[1]);
      pill.title = results[0] === null || results[1] === null
        ? 'Some visitor statistics are temporarily unavailable.'
        : 'Visitor sessions. Today uses Eastern Time (' + day + ').';
    } finally {
      if (current === sequence) refreshButton.disabled = false;
    }
  }

  function render() {
    if (timer) { clearInterval(timer); timer = null; }
    sequence++;
    if (owner) {
      markSession();
      build();
      pill.hidden = false;
      refreshButton.disabled = false;
      show(null, null);
      refresh();
      timer = setInterval(refresh, 60000);
    } else if (pill) {
      pill.hidden = true;
      label.textContent = '';
    }
  }
  function changeOwner(value) {
    owner = value;
    set('localStorage', OWNER, value ? '1' : null);
    // Switching owner mode on or off should not count the owner as a visitor.
    markSession();
    render();
  }

  owner = get('localStorage', OWNER) === '1';
  try {
    var url = new URL(window.location.href);
    if (url.searchParams.has('owner')) {
      var mode = url.searchParams.get('owner');
      if (mode === 'bk' || mode === 'off') {
        owner = mode === 'bk';
        set('localStorage', OWNER, owner ? '1' : null);
        markSession();
        url.searchParams.delete('owner');
        window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
      }
    }
  } catch (e) {}

  function init() {
    render();
    if (!owner) countVisit();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();

  document.addEventListener('keydown', function (e) {
    if (e.altKey && e.shiftKey && !e.ctrlKey && !e.metaKey &&
        (e.code === 'KeyV' || (!e.code && String(e.key).toLowerCase() === 'v'))) {
      e.preventDefault();
      if (!e.repeat) changeOwner(!owner);
    }
  });
  window.addEventListener('storage', function (e) {
    if (e.key === OWNER || e.key === null) {
      var next = get('localStorage', OWNER) === '1';
      if (next !== owner) {
        owner = next;
        markSession();
        render();
      }
    }
  });
  window.addEventListener('pageshow', function (e) {
    if (!e.persisted) return;
    try {
      var next = window.localStorage.getItem(OWNER) === '1';
      if (next !== owner) {
        owner = next;
        markSession();
        render();
        return;
      }
    } catch (err) {}
    if (owner) refresh();
  });
})();
