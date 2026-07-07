/* ═══════════════════════════════════════════════════════════════════════
   cTrader Debug Console — Test Orchestration Engine
   ═══════════════════════════════════════════════════════════════════════ */

/* ── State ─────────────────────────────────────────────────────────────── */

const STORAGE_KEYS = { ACCOUNT_ID: 'selected_account_id', IS_LIVE: 'selected_is_live' };

const State = {
  accounts: [],
  selectedAccountId: null,
  selectedIsLive: false,
  events: [],
  maxEvents: 500,
  ws: null,
  wsReconnectTimer: null,
  healthTimer: null,
  healthData: null,
  spots: {},
  filters: { type: '', env: '', acct: '' },
  startTime: Date.now(),
  testResults: {},
  runningTests: false,
};

/* ── API Layer ────────────────────────────────────────────────────────── */

async function api(path, method = 'GET', body = null, timeout = 15000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  const opts = { method, headers: {}, signal: ctrl.signal };
  if (body) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  clearTimeout(timer);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || data.detail || ('HTTP ' + res.status));
  return data;
}

/* ── Toast ─────────────────────────────────────────────────────────────── */

function toast(message, type = 'success') {
  const container = document.getElementById('toast-container');
  const el = document.createElement('div');
  el.className = 'toast toast-' + type;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => { el.classList.add('exiting'); setTimeout(() => el.remove(), 150); }, 2500);
}

/* ── Clock / Uptime ───────────────────────────────────────────────────── */

function tickClock() {
  const now = new Date();
  document.getElementById('hdr-clock').textContent = now.toLocaleTimeString('en-US', { hour12: false });
  const elapsed = ((Date.now() - State.startTime) / 1000).toFixed(1);
  document.getElementById('hdr-uptime').textContent = elapsed + 's';
}

/* ── Health Polling ─────────────────────────────────────────────────────── */

async function fetchHealth() {
  try {
    const data = await api('/health');
    State.healthData = data;
    renderHealth(data);
  } catch (_) {
    State.healthData = null;
    renderHealth(null);
  }
}

function renderHealth(data) {
  const healthDot = document.getElementById('dot-health');
  if (!data) { healthDot.className = 'diag-dot err'; return; }

  const demo = data.connections?.demo;
  const live = data.connections?.live;

  healthDot.className = 'diag-dot ok';
  document.getElementById('dot-demo').className = 'diag-dot ' + (demo?.connected ? 'ok' : 'err');
  document.getElementById('dot-live').className = 'diag-dot ' + (live?.connected ? 'ok' : 'err');
}

/* ── WebSocket ─────────────────────────────────────────────────────────── */

function connectWebSocket() {
  if (State.ws && State.ws.readyState === WebSocket.OPEN) return;
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  State.ws = new WebSocket(protocol + '//' + location.host + '/ws/events');

  State.ws.onopen = () => {
    document.getElementById('dot-ws').className = 'diag-dot ok';
    clearTimeout(State.wsReconnectTimer);
  };

  State.ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'CONNECTED' || msg.type === 'PONG' || msg.type === 'SUBSCRIBED') return;
      handleEvent(msg);
    } catch (_) {}
  };

  State.ws.onerror = () => { document.getElementById('dot-ws').className = 'diag-dot err'; };

  State.ws.onclose = () => {
    document.getElementById('dot-ws').className = 'diag-dot err';
    State.ws = null;
    State.wsReconnectTimer = setTimeout(connectWebSocket, 3000);
  };
}

function handleEvent(msg) {
  State.events.unshift(msg);
  if (State.events.length > State.maxEvents) State.events.length = State.maxEvents;
  if (msg.type === 'SPOT') updateSpotTicker(msg);
  renderEventEntry(msg);
}

/* ── Accounts ─────────────────────────────────────────────────────────────── */

async function loadAccounts() {
  const div = document.getElementById('accounts-list');
  try {
    const res = await api('/api/accounts-saved');
    State.accounts = res.accounts || [];
    renderAccounts();
  } catch (e) {
    div.innerHTML = '<div class="error-box">Failed: ' + e.message + '</div>';
  }
}

function renderAccounts() {
  const div = document.getElementById('accounts-list');
  if (!State.accounts.length) {
    div.innerHTML = '<div class="empty-state">No accounts. <strong>+ Add</strong> to connect.</div>';
    return;
  }
  const byCtId = {};
  for (const a of State.accounts) {
    const uid = a.userId || 'unknown';
    if (!byCtId[uid]) byCtId[uid] = [];
    byCtId[uid].push(a);
  }
  let html = '';
  for (const [uid, accs] of Object.entries(byCtId)) {
    html += `<div class="ctid-group"><div class="ctid-label">cTID ${uid}</div>`;
    for (const a of accs) {
      const sel = String(State.selectedAccountId) === String(a.accountId);
      const typeBadge = a.live === true ? '<span class="badge badge-live">LIVE</span>' :
                        a.live === false ? '<span class="badge badge-demo">DEMO</span>' : '';
      const broker = a.brokerName || a.brokerTitle || '--';
      const cur = a.depositCurrency || '';
      const lev = a.leverage ? '1:' + a.leverage : '';
      html += `<div class="account-row ${sel ? 'selected' : ''}" data-id="${a.accountId}" data-live="${a.live === true ? 1 : 0}">
        <div class="account-primary">
          <div class="account-name">#${a.accountId} <span class="muted" style="font-size:0.62rem;">${a.accountNumber || ''}</span></div>
          <div class="account-broker">${broker}${cur ? ' · ' + cur : ''}${lev ? ' · ' + lev : ''}</div>
        </div>
        <div style="display:flex;align-items:center;gap:3px;">${typeBadge}
          <a href="/account/${a.accountId}${a.live ? '?live=1' : ''}" class="btn btn-xs btn-accent btn-view" title="Live Monitor" onclick="event.stopPropagation()">◉</a>
          <button class="btn btn-danger btn-xs btn-remove" data-id="${a.accountId}" title="Remove">✕</button>
        </div>
      </div>`;
    }
    html += '</div>';
  }
  div.innerHTML = html;
  bindAccountRows();
}

function bindAccountRows() {
  document.querySelectorAll('.account-row').forEach(row => {
    row.addEventListener('click', (e) => {
      if (e.target.closest('.btn-remove')) return;
      selectAccount(row.dataset.id, row.dataset.live === '1');
    });
  });
  document.querySelectorAll('.btn-remove').forEach(btn => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      try {
        const res = await api('/api/accounts/' + btn.dataset.id, 'DELETE');
        if (res.removed) {
          toast('Account #' + btn.dataset.id + ' removed.');
          if (String(State.selectedAccountId) === String(btn.dataset.id)) {
            State.selectedAccountId = null;
            localStorage.removeItem(STORAGE_KEYS.ACCOUNT_ID);
            localStorage.removeItem(STORAGE_KEYS.IS_LIVE);
          }
          await loadAccounts();
        }
      } catch (e) { toast('Remove failed: ' + e.message, 'error'); }
    });
  });
}

function selectAccount(id, isLive) {
  State.selectedAccountId = id;
  State.selectedIsLive = isLive;
  localStorage.setItem(STORAGE_KEYS.ACCOUNT_ID, id);
  localStorage.setItem(STORAGE_KEYS.IS_LIVE, isLive ? '1' : '0');
  renderAccounts();
  const badge = document.getElementById('trade-env-badge');
  badge.style.display = '';
  badge.textContent = isLive ? 'LIVE' : 'DEMO';
  badge.className = 'badge ' + (isLive ? 'badge-live' : 'badge-demo');
}

/* ═══════════════════════════════════════════════════════════════════════════
   TEST SUITE
   ═══════════════════════════════════════════════════════════════════════════ */

function getTestConfig() {
  return {
    accountId: State.selectedAccountId ? parseInt(State.selectedAccountId) : null,
    isLive: State.selectedIsLive,
    symbolId: parseInt(document.getElementById('cfg-symbol').value) || 1,
    volume: parseFloat(document.getElementById('cfg-volume').value) || 0.01,
    period: document.getElementById('cfg-period').value,
    dryRun: document.getElementById('cfg-dry-run').checked,
  };
}

const TESTS = {
  infra: [
    { id: 'health', name: 'Server Health', method: 'GET', endpoint: '/health', group: 'grid-infra', needsAccount: false,
      run: async () => { return await api('/health'); },
      validate: (d) => d && typeof d === 'object', },
    { id: 'metrics', name: 'Server Metrics', method: 'GET', endpoint: '/metrics', group: 'grid-infra', needsAccount: false,
      run: async () => { return await api('/metrics'); },
      validate: (d) => d && typeof d === 'object', },
    { id: 'accounts-saved', name: 'Account Store', method: 'GET', endpoint: '/api/accounts-saved', group: 'grid-infra', needsAccount: false,
      run: async () => { return await api('/api/accounts-saved'); },
      validate: (d) => Array.isArray(d.accounts), },
    { id: 'ws-connect', name: 'WebSocket', method: 'WS', endpoint: '/ws/events', group: 'grid-infra', needsAccount: false,
      run: async () => {
        return new Promise((resolve, reject) => {
          const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
          const ws = new WebSocket(proto + '//' + location.host + '/ws/events');
          const timer = setTimeout(() => { ws.close(); reject(new Error('timeout')); }, 5000);
          ws.onopen = () => { clearTimeout(timer); ws.close(); resolve({ connected: true }); };
          ws.onerror = () => { clearTimeout(timer); reject(new Error('connection failed')); };
        });
      },
      validate: (d) => d && d.connected === true, },
  ],
  connection: [
    { id: 'connect-all', name: 'Connect All', method: 'POST', endpoint: '/api/connect-all', group: 'grid-connection', needsAccount: false,
      run: async () => { return await api('/api/connect-all', 'POST', {}); },
      validate: (d) => d && (typeof d.demo_connected === 'boolean'), },
    { id: 'account-snapshot', name: 'Account Snapshot', method: 'POST', endpoint: '/api/data', group: 'grid-connection', needsAccount: true,
      run: async (cfg) => { return await api('/api/data', 'POST', { account_id: cfg.accountId, is_live: cfg.isLive }); },
      validate: (d) => d && d.tcp, },
  ],
  market: [
    { id: 'historical-bars', name: 'Historical Bars', method: 'POST', endpoint: '/api/historical-bars', group: 'grid-market', needsAccount: true,
      run: async (cfg) => {
        const to = Math.floor(Date.now() / 1000);
        const from = to - 86400;
        return await api('/api/historical-bars', 'POST', {
          account_id: cfg.accountId, symbol_id: cfg.symbolId,
          period: cfg.period, from_timestamp: from, to_timestamp: to, count: 10, is_live: cfg.isLive
        });
      },
      validate: (d) => d && Array.isArray(d.bars), },
    { id: 'historical-ticks', name: 'Historical Ticks', method: 'POST', endpoint: '/api/historical-ticks', group: 'grid-market', needsAccount: true,
      run: async (cfg) => {
        const to = Math.floor(Date.now() / 1000);
        const from = to - 3600;
        return await api('/api/historical-ticks', 'POST', {
          account_id: cfg.accountId, symbol_id: cfg.symbolId,
          from_timestamp: from, to_timestamp: to, quote_type: 1, is_live: cfg.isLive
        });
      },
      validate: (d) => d && Array.isArray(d.ticks), },
    { id: 'subscribe-spots', name: 'Subscribe Spots', method: 'POST', endpoint: '/api/subscribe-spots', group: 'grid-market', needsAccount: true,
      run: async (cfg) => { return await api('/api/subscribe-spots', 'POST', { account_id: cfg.accountId, symbol_ids: [cfg.symbolId], is_live: cfg.isLive }); },
      validate: (d) => d && d.subscribed === true, },
    { id: 'symbol-categories', name: 'Symbol Categories', method: 'POST', endpoint: '/api/symbol-categories', group: 'grid-market', needsAccount: true,
      run: async (cfg) => { return await api('/api/symbol-categories', 'POST', { account_id: cfg.accountId, is_live: cfg.isLive }); },
      validate: (d) => d && Array.isArray(d.categories), },
    { id: 'assets', name: 'Asset List', method: 'POST', endpoint: '/api/assets', group: 'grid-market', needsAccount: true,
      run: async (cfg) => { return await api('/api/assets', 'POST', { account_id: cfg.accountId, is_live: cfg.isLive }); },
      validate: (d) => d && Array.isArray(d.assets), },
  ],
  risk: [
    { id: 'expected-margin', name: 'Expected Margin', method: 'POST', endpoint: '/api/expected-margin', group: 'grid-risk', needsAccount: true,
      run: async (cfg) => { return await api('/api/expected-margin', 'POST', { account_id: cfg.accountId, symbol_id: cfg.symbolId, volume_lots: cfg.volume, is_live: cfg.isLive }); },
      validate: (d) => d && Array.isArray(d.margin), },
    { id: 'unrealized-pnl', name: 'Unrealized PnL', method: 'POST', endpoint: '/api/unrealized-pnl', group: 'grid-risk', needsAccount: true,
      run: async (cfg) => { return await api('/api/unrealized-pnl', 'POST', { account_id: cfg.accountId, is_live: cfg.isLive }); },
      validate: (d) => d && Array.isArray(d.positionUnrealizedPnL), },
    { id: 'margin-calls', name: 'Margin Calls', method: 'POST', endpoint: '/api/margin-calls', group: 'grid-risk', needsAccount: true,
      run: async (cfg) => { return await api('/api/margin-calls', 'POST', { account_id: cfg.accountId, is_live: cfg.isLive }); },
      validate: (d) => d && Array.isArray(d.margin_calls), },
    { id: 'cash-flow', name: 'Cash Flow', method: 'POST', endpoint: '/api/cash-flow', group: 'grid-risk', needsAccount: true,
      run: async (cfg) => {
        const to = Math.floor(Date.now() / 1000);
        const from = to - 30 * 86400;
        return await api('/api/cash-flow', 'POST', { account_id: cfg.accountId, from_timestamp: from, to_timestamp: to, is_live: cfg.isLive });
      },
      validate: (d) => d && Array.isArray(d.deposit_withdraw), },
  ],
  orders: [
    { id: 'deal-list', name: 'Deal List', method: 'POST', endpoint: '/api/deal-list', group: 'grid-orders', needsAccount: true,
      run: async (cfg) => { return await api('/api/deal-list', 'POST', { account_id: cfg.accountId, position_id: 0, is_live: cfg.isLive }); },
      validate: (d) => d && Array.isArray(d.deals), },
    { id: 'order-list', name: 'Order List', method: 'POST', endpoint: '/api/order-list', group: 'grid-orders', needsAccount: true,
      run: async (cfg) => { return await api('/api/order-list', 'POST', { account_id: cfg.accountId, position_id: 0, is_live: cfg.isLive }); },
      validate: (d) => d && Array.isArray(d.orders), },
  ],
  trading: [
    { id: 'market-buy', name: 'Market Buy', method: 'POST', endpoint: '/api/trade', group: 'grid-trading', needsAccount: true, destructive: true,
      run: async (cfg) => {
        if (cfg.dryRun) throw new Error('DRY RUN — skipped');
        return await api('/api/trade', 'POST', {
          account_ids: [cfg.accountId], symbol_id: cfg.symbolId,
          order_type: 'MARKET', trade_side: 'BUY', volume_lots: cfg.volume, label: 'debug-console'
        });
      },
      validate: (d) => d && Array.isArray(d.results), },
    { id: 'market-sell', name: 'Market Sell', method: 'POST', endpoint: '/api/trade', group: 'grid-trading', needsAccount: true, destructive: true,
      run: async (cfg) => {
        if (cfg.dryRun) throw new Error('DRY RUN — skipped');
        return await api('/api/trade', 'POST', {
          account_ids: [cfg.accountId], symbol_id: cfg.symbolId,
          order_type: 'MARKET', trade_side: 'SELL', volume_lots: cfg.volume, label: 'debug-console'
        });
      },
      validate: (d) => d && Array.isArray(d.results), },
  ],
};

function getAllTests() {
  return Object.values(TESTS).flat();
}

function renderTestCards() {
  for (const [cat, tests] of Object.entries(TESTS)) {
    const grid = document.getElementById(tests[0].group);
    if (!grid || grid.children.length > 0) continue; // already rendered

    let html = '';
    for (const t of tests) {
      const result = State.testResults[t.id];
      const status = result ? result.status : 'pending';
      const badgeClass = status === 'pass' ? 'badge-pass' : status === 'fail' ? 'badge-fail' : status === 'skip' ? 'badge-skip' : status === 'running' ? 'badge-run' : 'badge-idle';
      const statusLabel = status === 'pass' ? 'PASS' : status === 'fail' ? 'FAIL' : status === 'skip' ? 'SKIP' : status === 'running' ? 'RUN' : 'IDLE';
      const timeStr = result ? result.time + 'ms' : '--';

      html += `<div class="test-card status-${status}" data-test="${t.id}" title="Click for detail">
        <div class="tc-top">
          <span class="tc-name">${t.name}</span>
          <span class="tc-badge badge ${badgeClass}">${statusLabel}</span>
        </div>
        <div class="tc-endpoint">${t.method} ${t.endpoint}${t.destructive ? ' ⚠' : ''}</div>
        <div class="tc-bottom">
          <span class="tc-time">${timeStr}</span>
          <span class="tc-status s-${status}">${result?.message || ''}</span>
        </div>
      </div>`;
    }
    grid.innerHTML = html;
  }
  bindTestCards();
}

function bindTestCards() {
  document.querySelectorAll('.test-card').forEach(card => {
    card.addEventListener('click', () => {
      const testId = card.dataset.test;
      showTestDetail(testId);
    });
  });
}

function updateTestCard(testId, result) {
  const card = document.querySelector(`.test-card[data-test="${testId}"]`);
  if (!card) return;

  const status = result.status;
  const badgeClass = status === 'pass' ? 'badge-pass' : status === 'fail' ? 'badge-fail' : status === 'skip' ? 'badge-skip' : status === 'running' ? 'badge-run' : 'badge-idle';
  const statusLabel = status === 'pass' ? 'PASS' : status === 'fail' ? 'FAIL' : status === 'skip' ? 'SKIP' : status === 'running' ? 'RUN' : 'IDLE';

  card.className = 'test-card status-' + status;
  card.querySelector('.tc-badge').className = 'tc-badge badge ' + badgeClass;
  card.querySelector('.tc-badge').textContent = statusLabel;
  card.querySelector('.tc-time').textContent = result.time + 'ms';
  card.querySelector('.tc-status').className = 'tc-status s-' + status;
  card.querySelector('.tc-status').textContent = result.message || '';
}

function updateSummary() {
  const results = Object.values(State.testResults);
  const total = getAllTests().length;
  const pass = results.filter(r => r.status === 'pass').length;
  const fail = results.filter(r => r.status === 'fail').length;
  const skip = results.filter(r => r.status === 'skip').length;
  const totalTime = results.reduce((s, r) => s + r.time, 0);

  document.getElementById('sum-total').textContent = total;
  document.getElementById('sum-pass').textContent = pass;
  document.getElementById('sum-fail').textContent = fail;
  document.getElementById('sum-skip').textContent = skip;
  document.getElementById('sum-time').textContent = totalTime + 'ms';

  const done = pass + fail + skip;
  const pct = total > 0 ? (done / total * 100) : 0;
  document.getElementById('sum-bar').style.width = pct + '%';
  document.getElementById('sum-bar').style.background = fail > 0 ? 'var(--red)' : skip > 0 ? 'var(--amber)' : 'var(--green)';
}

async function runSingleTest(testDef) {
  const cfg = getTestConfig();
  const result = { status: 'running', time: 0, data: null, error: null, message: '' };
  State.testResults[testDef.id] = result;
  updateTestCard(testDef.id, result);

  if (testDef.needsAccount && !cfg.accountId) {
    result.status = 'skip';
    result.message = 'No account';
    result.time = 0;
    State.testResults[testDef.id] = result;
    updateTestCard(testDef.id, result);
    return result;
  }

  const start = performance.now();
  try {
    const data = await testDef.run(cfg);
    const elapsed = Math.round(performance.now() - start);
    const valid = testDef.validate(data);
    result.status = valid ? 'pass' : 'fail';
    result.time = elapsed;
    result.data = data;
    result.message = valid ? 'OK' : 'Validation failed';
  } catch (err) {
    const elapsed = Math.round(performance.now() - start);
    const msg = err.message || 'Unknown error';
    if (msg.includes('DRY RUN')) {
      result.status = 'skip';
      result.message = 'Dry run';
    } else {
      result.status = 'fail';
      result.error = msg;
      result.message = msg.length > 40 ? msg.slice(0, 37) + '...' : msg;
    }
    result.time = elapsed;
  }
  State.testResults[testDef.id] = result;
  updateTestCard(testDef.id, result);
  updateSummary();
  return result;
}

async function runTestSuite(categories) {
  if (State.runningTests) { toast('Tests already running', 'error'); return; }
  State.runningTests = true;

  const allTests = categories.flatMap(cat => TESTS[cat] || []);
  document.getElementById('btn-run-all').disabled = true;
  document.getElementById('btn-run-infra').disabled = true;

  // Reset results
  for (const t of allTests) {
    State.testResults[t.id] = { status: 'pending', time: 0, data: null, error: null, message: '' };
    updateTestCard(t.id, State.testResults[t.id]);
  }
  updateSummary();

  const suiteStart = performance.now();
  let passCount = 0, failCount = 0, skipCount = 0;

  for (const testDef of allTests) {
    const result = await runSingleTest(testDef);
    if (result.status === 'pass') passCount++;
    else if (result.status === 'fail') failCount++;
    else skipCount++;
  }

  const suiteTime = Math.round(performance.now() - suiteStart);
  toast(`Suite done: ${passCount} pass, ${failCount} fail, ${skipCount} skip (${suiteTime}ms)`, failCount > 0 ? 'error' : 'success');

  State.runningTests = false;
  document.getElementById('btn-run-all').disabled = false;
  document.getElementById('btn-run-infra').disabled = false;
}

function showTestDetail(testId) {
  const testDef = getAllTests().find(t => t.id === testId);
  const result = State.testResults[testId];
  if (!testDef) return;

  const panel = document.getElementById('detail-panel');
  const title = document.getElementById('detail-title');
  const body = document.getElementById('detail-body');

  title.textContent = `${testDef.method} ${testDef.endpoint} — ${testDef.name}`;
  panel.style.display = '';

  let html = '';
  if (!result || result.status === 'pending') {
    html = '<span class="d-null">Not yet executed. Click "Run All Tests" or wait for auto-run.</span>';
  } else {
    html += `<div><span class="d-key">Status:</span> <span class="d-${result.status === 'pass' ? 'bool-true' : result.status === 'fail' ? 'bool-false' : 'null'}">${result.status.toUpperCase()}</span></div>`;
    html += `<div><span class="d-key">Time:</span> <span class="d-num">${result.time}ms</span></div>`;
    if (result.error) {
      html += `<div><span class="d-key">Error:</span> <span class="d-bool-false">${escHtml(result.error)}</span></div>`;
    }
    html += `<div style="margin-top:var(--sp-md);"><span class="d-key">Response:</span></div>`;
    html += `<div>${syntaxHighlight(result.data)}</div>`;
  }
  body.innerHTML = html;
  panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function escHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function syntaxHighlight(obj, depth = 0) {
  if (obj === null) return '<span class="d-null">null</span>';
  if (obj === undefined) return '<span class="d-null">undefined</span>';
  if (typeof obj === 'boolean') return `<span class="d-bool-${obj}">${obj}</span>`;
  if (typeof obj === 'number') return `<span class="d-num">${obj}</span>`;
  if (typeof obj === 'string') return `<span class="d-str">"${escHtml(obj.length > 200 ? obj.slice(0, 200) + '...' : obj)}"</span>`;

  if (Array.isArray(obj)) {
    if (obj.length === 0) return '<span class="d-null">[]</span>';
    const preview = obj.slice(0, 5).map(item => '  '.repeat(depth + 1) + syntaxHighlight(item, depth + 1)).join(',\n');
    const suffix = obj.length > 5 ? `\n${'  '.repeat(depth + 1)}<span class="d-null">... ${obj.length - 5} more items</span>` : '';
    return `[\n${preview}${obj.length > 1 ? ',' : ''}${suffix}\n${'  '.repeat(depth)}]`;
  }
  if (typeof obj === 'object') {
    const keys = Object.keys(obj);
    if (keys.length === 0) return '<span class="d-null">{}</span>';
    const lines = keys.slice(0, 20).map(k => `${'  '.repeat(depth + 1)}<span class="d-key">${escHtml(k)}</span>: ${syntaxHighlight(obj[k], depth + 1)}`).join(',\n');
    const suffix = keys.length > 20 ? `\n${'  '.repeat(depth + 1)}<span class="d-null">... ${keys.length - 20} more keys</span>` : '';
    return `{\n${lines}${keys.length > 1 ? ',' : ''}${suffix}\n${'  '.repeat(depth)}}`;
  }
  return escHtml(String(obj));
}

/* ── Event Rendering ───────────────────────────────────────────────────── */

function renderEventEntry(msg) {
  const log = document.getElementById('event-log');
  const empty = log.querySelector('.event-empty');
  if (empty) empty.remove();
  if (!eventMatchesFilter(msg)) return;

  const flashClass = msg.type === 'SPOT' ? 'flash-spot' :
                    msg.type === 'EXECUTION' ? 'flash-exec' :
                    msg.type === 'ORDER_ERROR' ? 'flash-error' : '';

  const line = document.createElement('div');
  line.className = 'event-entry type-' + msg.type + ' ' + flashClass;
  line.dataset.type = msg.type;
  line.dataset.env = msg.environment || '';
  line.dataset.acct = String(msg.accountId);

  const time = new Date((msg.timestamp || Date.now() / 1000) * 1000).toLocaleTimeString();
  const envBadge = msg.environment === 'live' ? 'badge-live' : msg.environment === 'demo' ? 'badge-demo' : 'badge-neutral';

  line.innerHTML = `
    <div class="event-meta">
      <span class="badge ${envBadge}">${msg.environment || '--'}</span>
      <span class="badge badge-neutral">${msg.type}</span>
      <span class="event-time">${time}</span>
      <span class="event-account">#${msg.accountId}</span>
    </div>
    <div class="event-summary">${formatSummary(msg)}</div>
    <div class="event-raw-toggle" data-raw="false">raw</div>
    <pre class="event-raw">${JSON.stringify(msg.data, null, 2)}</pre>`;

  log.prepend(line);
  updateEventCount();
}

function formatSummary(msg) {
  const d = msg.data || {};
  switch (msg.type) {
    case 'EXECUTION': return `${d.executionType || ''} ${d.side || ''} ${d.volumeLots != null ? d.volumeLots + ' lots' : ''} ${d.symbolName || ''}${d.price != null ? ' @ ' + d.price : ''}`;
    case 'SPOT': return `${d.symbolName || d.symbolId || '?'} B:${d.bid} A:${d.ask}`;
    case 'TRADER_UPDATE': return `bal=${d.balance != null ? Number(d.balance).toFixed(2) : '--'} eq=${d.equity != null ? Number(d.equity).toFixed(2) : '--'}`;
    case 'MARGIN': return `pos=${d.positionId} margin=${d.usedMargin}`;
    case 'ORDER_ERROR': return `${d.errorCode}: ${d.description || ''}`;
    case 'ACCOUNT_AUTH': return d.status || '';
    case 'ACCOUNT_DISCONNECT': return d.reason || '';
    case 'TOKEN_INVALIDATED': return d.reason || '';
    default: return '';
  }
}

function updateEventCount() {
  const total = State.events.length;
  const filtered = State.events.filter(eventMatchesFilter).length;
  document.getElementById('event-count').textContent =
    filtered === total ? total : filtered + '/' + total;
}

function eventMatchesFilter(msg) {
  const f = State.filters;
  if (f.type && msg.type !== f.type) return false;
  if (f.env && msg.environment !== f.env) return false;
  if (f.acct && String(msg.accountId) !== f.acct) return false;
  return true;
}

/* ── Trade ──────────────────────────────────────────────────────────────── */

async function placeTrade(side) {
  const all = document.getElementById('trade-all').checked;
  const id = State.selectedAccountId;
  if (!id) { toast('Select an account first.', 'error'); return; }

  const volume = parseFloat(document.getElementById('cfg-volume').value) || 0.01;
  const symbolId = parseInt(document.getElementById('cfg-symbol').value) || 1;
  const accountIds = all ? 'all' : [parseInt(id)];

  if (State.selectedIsLive) {
    const ok = confirm(`LIVE ${side} order on #${id} for ${volume} lots of #${symbolId}. Continue?`);
    if (!ok) return;
  }

  const resDiv = document.getElementById('trade-result');
  resDiv.innerHTML = '<span class="spinner"></span> Submitting...';

  try {
    const res = await api('/api/trade', 'POST', {
      account_ids: accountIds, symbol_id: symbolId,
      order_type: 'MARKET', trade_side: side, volume_lots: volume, label: 'debug-console'
    });
    const ok = res.results.filter(r => r.success).length;
    const fail = res.results.filter(r => !r.success).length;
    resDiv.innerHTML = fail
      ? `<div class="error-box">${ok} ok, ${fail} fail</div>`
      : `<div class="text-green">${ok} accepted</div>`;
    toast(`${side} → ${ok} account(s)`, fail ? 'error' : 'success');
  } catch (e) {
    resDiv.innerHTML = `<div class="error-box">${e.message}</div>`;
    toast('Trade failed.', 'error');
  }
}

/* ── UI Bindings ────────────────────────────────────────────────────────── */

function bindUI() {
  document.getElementById('btn-add-account').addEventListener('click', () => {
    const btn = document.getElementById('btn-add-account');
    btn.disabled = true; btn.textContent = '…';
    location.href = '/api/connect?redirecting=1';
  });

  document.getElementById('btn-run-all').addEventListener('click', () => runTestSuite(Object.keys(TESTS)));
  document.getElementById('btn-run-infra').addEventListener('click', () => runTestSuite(['infra']));
  document.getElementById('btn-close-detail').addEventListener('click', () => {
    document.getElementById('detail-panel').style.display = 'none';
  });

  document.getElementById('btn-buy').addEventListener('click', () => placeTrade('BUY'));
  document.getElementById('btn-sell').addEventListener('click', () => placeTrade('SELL'));

  // Event filters
  document.getElementById('filter-type').addEventListener('change', (e) => {
    State.filters.type = e.target.value; reRenderFilteredEvents();
  });
  document.getElementById('filter-env').addEventListener('change', (e) => {
    State.filters.env = e.target.value; reRenderFilteredEvents();
  });
  document.getElementById('filter-acct').addEventListener('input', (e) => {
    State.filters.acct = e.target.value.trim(); reRenderFilteredEvents();
  });
  document.getElementById('btn-clear-events').addEventListener('click', () => {
    State.events = [];
    document.getElementById('event-log').innerHTML = '<div class="event-empty">Cleared.</div>';
    updateEventCount();
  });

  // Raw toggle
  document.getElementById('event-log').addEventListener('click', (e) => {
    if (e.target.classList.contains('event-raw-toggle')) {
      const pre = e.target.nextElementSibling;
      const open = pre.classList.toggle('open');
      e.target.textContent = open ? 'hide' : 'raw';
    }
  });

  // Populate event type filter
  const typeSelect = document.getElementById('filter-type');
  ['SPOT', 'EXECUTION', 'TRADER_UPDATE', 'MARGIN', 'ORDER_ERROR', 'ACCOUNT_AUTH', 'ACCOUNT_DISCONNECT', 'TOKEN_INVALIDATED'].forEach(t => {
    const opt = document.createElement('option');
    opt.value = t; opt.textContent = t;
    typeSelect.appendChild(opt);
  });
}

function reRenderFilteredEvents() {
  document.querySelectorAll('.event-entry').forEach(el => {
    const fakeMsg = { type: el.dataset.type, environment: el.dataset.env, accountId: el.dataset.acct };
    el.style.display = eventMatchesFilter(fakeMsg) ? '' : 'none';
  });
  updateEventCount();
}

/* ── Init ───────────────────────────────────────────────────────────────── */

async function init() {
  // Check for OAuth callback params
  const params = new URLSearchParams(location.search);
  if (params.get('added') === '1') {
    const count = params.get('accounts');
    const failed = params.get('failed_discovery');
    if (failed) toast('Added but discovery failed.', 'error');
    else toast('Account' + (count > 1 ? 's' : '') + ' added (' + count + ').', 'success');
    history.replaceState({}, document.title, '/');
  }

  // Clock
  tickClock();
  setInterval(tickClock, 1000);

  bindUI();
  renderTestCards();
  updateSummary();

  await loadAccounts();

  // Restore selected account
  const savedId = localStorage.getItem(STORAGE_KEYS.ACCOUNT_ID);
  const savedLive = localStorage.getItem(STORAGE_KEYS.IS_LIVE) === '1';
  if (savedId && State.accounts.some(a => String(a.accountId) === String(savedId) && a.live === savedLive)) {
    selectAccount(savedId, savedLive);
  } else if (!savedId && State.accounts.length > 0) {
    const first = State.accounts[0];
    selectAccount(first.accountId, first.live || false);
    localStorage.setItem(STORAGE_KEYS.ACCOUNT_ID, first.accountId);
    localStorage.setItem(STORAGE_KEYS.IS_LIVE, first.live ? '1' : '0');
  }

  // Background services
  fetchHealth();
  State.healthTimer = setInterval(fetchHealth, 15000);
  connectWebSocket();
}

document.addEventListener('DOMContentLoaded', init);
