/* ═══════════════════════════════════════════════════════════════════════
   cTrader Dashboard — Application Logic
   ═══════════════════════════════════════════════════════════════════════ */

/* ── State ─────────────────────────────────────────────────────────────── */

const STORAGE_KEYS = { ACCOUNT_ID: 'selected_account_id', IS_LIVE: 'selected_is_live' };

const State = {
  accounts: [],
  selectedAccountId: null,
  selectedIsLive: false,
  tcpData: null,
  events: [],
  maxEvents: 500,
  ws: null,
  wsReconnectTimer: null,
  healthTimer: null,
  healthData: null,
  spots: {},
  filters: { type: '', env: '', acct: '' },
  subscribers: [],
  _notify(key, data) { this.subscribers.forEach(fn => fn(key, data)); },
  subscribe(fn) { this.subscribers.push(fn); },
};

/* ── API Layer ────────────────────────────────────────────────────────── */

async function api(path, method = 'GET', body = null) {
  const opts = { method, headers: {} };
  if (body) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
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
  setTimeout(() => { el.classList.add('exiting'); setTimeout(() => el.remove(), 200); }, 3000);
}

/* ── Health Polling ─────────────────────────────────────────────────────── */

async function fetchHealth() {
  try {
    const data = await api('/health');
    State.healthData = data;
    State._notify('health', data);
    renderHealth(data);
  } catch (_) {
    State.healthData = null;
    renderHealth(null);
  }
}

function renderHealth(data) {
  const dot = document.getElementById('server-dot');
  const label = document.getElementById('server-status-label');
  if (!data) {
    dot.className = 'status-dot error';
    label.textContent = 'offline';
    return;
  }
  const demo = data.connections.demo;
  const live = data.connections.live;
  const dConn = demo.connected;
  const lConn = live.connected;
  if (dConn && lConn) { dot.className = 'status-dot connected'; label.textContent = 'connected'; }
  else if (dConn || lConn) { dot.className = 'status-dot partial'; label.textContent = 'partial'; }
  else { dot.className = 'status-dot error'; label.textContent = 'offline'; }
}

/* ── WebSocket ─────────────────────────────────────────────────────────── */

function connectWebSocket() {
  if (State.ws && State.ws.readyState === WebSocket.OPEN) return;
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  State.ws = new WebSocket(protocol + '//' + location.host + '/ws/events');

  State.ws.onopen = () => {
    const dot = document.getElementById('ws-dot');
    const label = document.getElementById('ws-status-label');
    dot.className = 'status-dot connected';
    label.textContent = 'live';
    clearTimeout(State.wsReconnectTimer);
  };

  State.ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'CONNECTED' || msg.type === 'PONG' || msg.type === 'SUBSCRIBED') return;
      handleEvent(msg);
    } catch (_) {}
  };

  State.ws.onerror = () => {
    const dot = document.getElementById('ws-dot');
    const label = document.getElementById('ws-status-label');
    dot.className = 'status-dot error';
    label.textContent = 'error';
  };

  State.ws.onclose = () => {
    const dot = document.getElementById('ws-dot');
    const label = document.getElementById('ws-status-label');
    dot.className = 'status-dot error';
    label.textContent = 'disconnected';
    State.ws = null;
    State.wsReconnectTimer = setTimeout(connectWebSocket, 3000);
  };
}

function handleEvent(msg) {
  State.events.unshift(msg);
  if (State.events.length > State.maxEvents) State.events.length = State.maxEvents;

  if (msg.type === 'SPOT') updateSpotTicker(msg);
  if (msg.type === 'TRADER_UPDATE' && String(msg.accountId) === String(State.selectedAccountId)) {
    updateLiveStats(msg.data);
  }

  renderEventEntry(msg);
  State._notify('event', msg);
}

/* ── Spot Ticker ──────────────────────────────────────────────────────── */

function updateSpotTicker(msg) {
  const d = msg.data || {};
  const name = d.symbolName || ('#' + d.symbolId);
  State.spots[name] = { bid: d.bid, ask: d.ask, ts: msg.timestamp };
  renderSpotTicker();
}

function renderSpotTicker() {
  const el = document.getElementById('spot-ticker');
  const entries = Object.entries(State.spots);
  if (!entries.length) { el.innerHTML = ''; return; }
  el.innerHTML = entries.map(([name, tick]) => {
    const spread = tick.bid != null && tick.ask != null ? ((tick.ask - tick.bid) * 1e5).toFixed(1) : '';
    return `<span class="ticker-item"><span class="symbol">${name}</span> <span class="bid">${tick.bid}</span> / <span class="ask">${tick.ask}</span> <span class="spread">${spread ? spread + 'pip' : ''}</span></span>`;
  }).join('');
}

/* ── Live Stats Update ──────────────────────────────────────────────────── */

function updateLiveStats(data) {
  if (!data) return;
  const md = State.tcpData ? State.tcpData.money_digits : 2;
  const fmt = n => typeof n === 'number' ? n.toFixed(md) : '--';

  if (data.balance != null) {
    const el = document.getElementById('stat-balance');
    el.textContent = fmt(data.balance);
    flashTile('tile-balance');
  }
  if (data.equity != null) {
    const el = document.getElementById('stat-equity');
    el.textContent = fmt(data.equity);
    flashTile('tile-equity');
  }

  if (data.balance != null && data.equity != null) {
    const pnl = data.equity - data.balance;
    const el = document.getElementById('stat-pnl');
    el.textContent = fmt(pnl);
    el.className = 'stat-value ' + (pnl >= 0 ? 'positive' : 'negative');
    flashTile('tile-pnl', pnl >= 0);
  }
}

function flashTile(id, positive) {
  const el = document.getElementById(id);
  el.classList.remove('flash-green', 'flash-red');
  void el.offsetWidth; // reflow
  el.classList.add(positive !== false ? 'flash-green' : 'flash-red');
}

/* ── Accounts ──────────────────────────────────────────────────────────── */

async function loadAccounts() {
  const div = document.getElementById('accounts-list');
  try {
    const res = await api('/api/accounts-saved');
    State.accounts = res.accounts || [];
    renderAccounts();
    populateTradeSelect();
  } catch (e) {
    div.innerHTML = '<div class="error-box">Failed to load: ' + e.message + '</div>';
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
      const currency = a.depositCurrency || '';
      const leverage = a.leverage ? '1:' + a.leverage : '';
      html += `<div class="account-row ${sel ? 'selected' : ''}" data-id="${a.accountId}" data-live="${a.live === true ? 1 : 0}">
        <div class="account-primary">
          <div class="account-name">#${a.accountId} <span class="muted" style="font-size:0.72rem;">${a.accountNumber || ''}</span></div>
          <div class="account-broker">${broker}${currency ? ' \u00B7 ' + currency : ''}${leverage ? ' \u00B7 ' + leverage : ''}</div>
        </div>
        <div style="display:flex;align-items:center;gap:4px;">${typeBadge}
          <button class="btn btn-danger btn-small btn-remove" data-id="${a.accountId}" title="Remove">\u00D7</button>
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
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      removeAccount(btn.dataset.id);
    });
  });
}

async function selectAccount(id, isLive) {
  State.selectedAccountId = id;
  State.selectedIsLive = isLive;
  localStorage.setItem(STORAGE_KEYS.ACCOUNT_ID, id);
  localStorage.setItem(STORAGE_KEYS.IS_LIVE, isLive ? '1' : '0');
  renderAccounts();
  await fetchData();
}

async function removeAccount(accountId) {
  try {
    const res = await api('/api/accounts/' + accountId, 'DELETE');
    if (res.removed) {
      toast('Account #' + accountId + ' removed.');
      if (String(State.selectedAccountId) === String(accountId)) {
        State.selectedAccountId = null;
        State.tcpData = null;
        localStorage.removeItem(STORAGE_KEYS.ACCOUNT_ID);
        localStorage.removeItem(STORAGE_KEYS.IS_LIVE);
        hideDataPanels();
      }
      await loadAccounts();
    }
  } catch (e) { toast('Remove failed: ' + e.message, 'error'); }
}

function hideDataPanels() {
  const noAcct = document.getElementById('no-account-state');
  noAcct.style.display = 'block';
  noAcct.innerHTML = 'Select an account from the sidebar to view trading data.';
  document.getElementById('summary-stats').style.display = 'none';
  document.getElementById('data-panel').style.display = 'none';
}

async function reconnectAccount() {
  location.href = '/api/connect';
}

/* ── Data Fetch ────────────────────────────────────────────────────────── */

async function fetchData() {
  const id = State.selectedAccountId;
  if (!id) return;

  document.getElementById('no-account-state').style.display = 'none';
  document.getElementById('summary-stats').style.display = '';
  document.getElementById('data-panel').style.display = '';

  // Show loading in stat tiles
  ['stat-balance', 'stat-equity', 'stat-pnl', 'stat-leverage', 'stat-currency', 'stat-broker'].forEach(s => {
    document.getElementById(s).textContent = '...';
    document.getElementById(s).className = 'stat-value';
  });

  try {
    const res = await fetch('/api/data', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        account_id: parseInt(id), is_live: State.selectedIsLive
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (res.status === 401 && (data.error === 'INVALID_TOKEN' || data.description)) {
        document.getElementById('no-account-state').style.display = 'block';
        document.getElementById('summary-stats').style.display = 'none';
        document.getElementById('data-panel').style.display = 'none';
        document.getElementById('no-account-state').innerHTML =
          '<div class="error-box" style="margin-bottom:8px;">Token expired or invalid for account #' + id + '.</div>' +
          '<button class="btn btn-primary" onclick="reconnectAccount()">Re-authenticate</button>';
        toast('Token expired — re-authenticate to continue.', 'error');
        return;
      }
      throw new Error(data.error || data.detail || ('HTTP ' + res.status));
    }
    State.tcpData = data.tcp || {};
    renderSummaryStats(State.tcpData);
    renderTabbedData(State.tcpData);
  } catch (e) {
    ['stat-balance', 'stat-equity', 'stat-pnl'].forEach(s => {
      document.getElementById(s).textContent = 'ERR';
    });
    toast('Data fetch failed: ' + e.message, 'error');
  }
}

function renderSummaryStats(d) {
  if (!d) return;
  const md = d.money_digits || 2;
  const fmt = n => typeof n === 'number' ? n.toFixed(md) : '--';
  const pnl = (d.equity || 0) - (d.balance || 0);

  setText('stat-balance', fmt(d.balance));
  setText('stat-equity', fmt(d.equity));

  const pnlEl = document.getElementById('stat-pnl');
  pnlEl.textContent = fmt(pnl);
  pnlEl.className = 'stat-value ' + (pnl >= 0 ? 'positive' : 'negative');

  setText('stat-leverage', d.leverage ? d.leverage + ':1' : '--');
  setText('stat-currency', d.currency || '--');
  setText('stat-broker', d.broker_name || '--');
}

function setText(id, text) { document.getElementById(id).textContent = text; }

/* ── Tabbed Data ───────────────────────────────────────────────────────── */

function renderTabbedData(d) {
  if (!d) return;
  const md = d.money_digits || 2;
  const fmt = n => typeof n === 'number' ? n.toFixed(md) : '--';

  // Positions
  const pos = d.positions || [];
  document.getElementById('count-positions').textContent = pos.length;
  if (pos.length) {
    let h = '<table class="data-table"><thead><tr><th>Symbol</th><th>Side</th><th>Volume</th><th>Open</th><th>SL</th><th>TP</th><th>Swap</th><th>Comm</th></tr></thead><tbody>';
    for (const p of pos) {
      h += `<tr><td class="col-symbol">${p.symbol}</td><td><span class="badge badge-${p.side.toLowerCase()}">${p.side}</span></td><td>${p.volume_lots}</td><td>${fmt(p.open_price)}</td><td>${p.stop_loss ? fmt(p.stop_loss) : '--'}</td><td>${p.take_profit ? fmt(p.take_profit) : '--'}</td><td>${fmt(p.swap)}</td><td>${fmt(p.commission)}</td></tr>`;
    }
    h += '</tbody></table>';
    document.getElementById('tab-positions').innerHTML = h;
  } else {
    document.getElementById('tab-positions').innerHTML = '<div class="empty-state">No open positions.</div>';
  }

  // Pending Orders
  const pend = d.pending_orders || [];
  document.getElementById('count-pending').textContent = pend.length;
  if (pend.length) {
    let h = '<table class="data-table"><thead><tr><th>Symbol</th><th>Side</th><th>Type</th><th>Volume</th><th>Limit</th><th>Stop</th><th>SL</th><th>TP</th></tr></thead><tbody>';
    for (const o of pend) {
      h += `<tr><td class="col-symbol">${o.symbol}</td><td><span class="badge badge-${o.side.toLowerCase()}">${o.side}</span></td><td>${o.order_type}</td><td>${o.volume_lots}</td><td>${o.limit_price ? fmt(o.limit_price) : '--'}</td><td>${o.stop_price ? fmt(o.stop_price) : '--'}</td><td>${o.stop_loss ? fmt(o.stop_loss) : '--'}</td><td>${o.take_profit ? fmt(o.take_profit) : '--'}</td></tr>`;
    }
    h += '</tbody></table>';
    document.getElementById('tab-pending').innerHTML = h;
  } else {
    document.getElementById('tab-pending').innerHTML = '<div class="empty-state">No pending orders.</div>';
  }

  // Deals
  const deals = d.deals_24h || [];
  document.getElementById('count-deals').textContent = deals.length;
  if (deals.length) {
    let h = '<table class="data-table"><thead><tr><th>Symbol</th><th>Side</th><th>Volume</th><th>Price</th><th>Comm</th><th>Status</th></tr></thead><tbody>';
    for (const dl of deals) {
      h += `<tr><td class="col-symbol">${dl.symbol}</td><td><span class="badge badge-${dl.side.toLowerCase()}">${dl.side}</span></td><td>${dl.volume}</td><td>${fmt(dl.price)}</td><td>${fmt(dl.commission)}</td><td>${dl.status}</td></tr>`;
    }
    h += '</tbody></table>';
    document.getElementById('tab-deals').innerHTML = h;
  } else {
    document.getElementById('tab-deals').innerHTML = '<div class="empty-state">No deals in last 24h.</div>';
  }

  // Order History
  const hist = d.orders_24h || [];
  document.getElementById('count-history').textContent = hist.length;
  if (hist.length) {
    let h = '<table class="data-table"><thead><tr><th>Symbol</th><th>Side</th><th>Type</th><th>Volume</th><th>Status</th></tr></thead><tbody>';
    for (const o of hist) {
      h += `<tr><td class="col-symbol">${o.symbol}</td><td><span class="badge badge-${o.side.toLowerCase()}">${o.side}</span></td><td>${o.order_type}</td><td>${o.volume_lots}</td><td>${o.status}</td></tr>`;
    }
    h += '</tbody></table>';
    document.getElementById('tab-history').innerHTML = h;
  } else {
    document.getElementById('tab-history').innerHTML = '<div class="empty-state">No orders in last 24h.</div>';
  }

  // Raw JSON
  document.getElementById('tab-raw').innerHTML = '<pre class="raw-json">' + JSON.stringify(d, null, 2) + '</pre>';
}

/* ── Event Rendering ───────────────────────────────────────────────────── */

function renderEventEntry(msg) {
  const log = document.getElementById('event-log');
  const empty = log.querySelector('.event-empty');
  if (empty) empty.remove();

  // Check filters
  if (!eventMatchesFilter(msg)) return;

  const flashClass = msg.type === 'SPOT' ? 'flash-spot' :
                    msg.type === 'EXECUTION' ? 'flash-exec' :
                    msg.type === 'ORDER_ERROR' ? 'flash-error' :
                    msg.type === 'TRADER_UPDATE' ? 'flash-update' : '';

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
    <pre class="event-raw">${JSON.stringify(msg.data, null, 2)}</pre>
  `;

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
  const filtered = getFilteredEvents().length;
  document.getElementById('event-count-label').textContent =
    filtered === total ? total + ' events' : filtered + ' / ' + total + ' events';
}

function eventMatchesFilter(msg) {
  const f = State.filters;
  if (f.type && msg.type !== f.type) return false;
  if (f.env && msg.environment !== f.env) return false;
  if (f.acct && String(msg.accountId) !== f.acct) return false;
  return true;
}

function getFilteredEvents() {
  return State.events.filter(eventMatchesFilter);
}

function reRenderFilteredEvents() {
  const log = document.getElementById('event-log');
  const entries = log.querySelectorAll('.event-entry');
  const filtered = getFilteredEvents();
  const filteredIds = new Set(filtered.map(e =>
    (e.timestamp || 0) + '_' + e.accountId + '_' + e.type
  ));

  entries.forEach(el => {
    const matches = filteredIds.has(
      (parseFloat(el.querySelector('.event-time')?.textContent) || 0) + '_' +
      (el.dataset.acct || '') + '_' + (el.dataset.type || '')
    );
    // Simpler: just show/hide based on filter match
    const fakeMsg = { type: el.dataset.type, environment: el.dataset.env, accountId: el.dataset.acct };
    el.style.display = eventMatchesFilter(fakeMsg) ? '' : 'none';
  });

  updateEventCount();
}

/* ── Trade ──────────────────────────────────────────────────────────────── */

function populateTradeSelect() {
  const sel = document.getElementById('trade-accounts');
  sel.innerHTML = '';
  for (const a of State.accounts) {
    const opt = document.createElement('option');
    opt.value = a.accountId;
    opt.textContent = `#${a.accountId} ${a.brokerName || ''} ${a.live ? '[LIVE]' : '[DEMO]'}`;
    sel.appendChild(opt);
  }
}

async function placeTrade(side) {
  const all = document.getElementById('trade-all').checked;
  const sel = document.getElementById('trade-accounts');
  const accountIds = all ? 'all' : Array.from(sel.selectedOptions).map(o => parseInt(o.value));
  const symbolId = parseInt(document.getElementById('trade-symbol').value);
  const volume = parseFloat(document.getElementById('trade-volume').value) || 0;

  if (!all && !accountIds.length) { toast('Select at least one account.', 'error'); return; }
  if (volume <= 0) { toast('Volume must be > 0.', 'error'); return; }

  // Confirm for live accounts
  if (!all) {
    const hasLive = Array.from(sel.selectedOptions).some(o => {
      const acc = State.accounts.find(a => String(a.accountId) === o.value);
      return acc && acc.live;
    });
    if (hasLive && !confirm('You are placing a ' + side + ' order on a LIVE account. Continue?')) return;
  }

  const resDiv = document.getElementById('trade-result');
  resDiv.innerHTML = '<span class="loading-spinner"></span>Submitting...';

  try {
    const res = await api('/api/trade', 'POST', {
      account_ids: accountIds,
      symbol_id: symbolId,
      order_type: 'MARKET',
      trade_side: side,
      volume_lots: volume,
      label: 'dashboard'
    });
    const ok = res.results.filter(r => r.success).length;
    const fail = res.results.filter(r => !r.success).length;
    if (fail) {
      resDiv.innerHTML = '<div class="error-box">' + ok + ' accepted, ' + fail + ' failed.</div><pre class="raw-json" style="margin-top:0.5rem;">' + JSON.stringify(res, null, 2) + '</pre>';
    } else {
      resDiv.innerHTML = '<div class="text-green" style="font-size:0.85rem;">' + ok + ' order(s) accepted.</div>';
    }
    toast(side + ' sent to ' + ok + ' account(s).', fail ? 'error' : 'success');
  } catch (e) {
    resDiv.innerHTML = '<div class="error-box">' + e.message + '</div>';
    toast('Trade failed.', 'error');
  }
}

async function connectAllAccounts() {
  try {
    const res = await api('/api/connect-all', 'POST');
    toast('Demo: ' + res.demo_accounts.length + ', Live: ' + res.live_accounts.length);
  } catch (e) { toast('Connect failed: ' + e.message, 'error'); }
}

async function subscribeSpots() {
  const id = State.selectedAccountId;
  if (!id) { toast('Select an account first.', 'error'); return; }
  try {
    await api('/api/subscribe-spots', 'POST', {
      account_id: parseInt(id), symbol_ids: [1], is_live: State.selectedIsLive
    });
    toast('Subscribed to EURUSD.');
    if (State.ws && State.ws.readyState === WebSocket.OPEN) {
      State.ws.send(JSON.stringify({
        action: 'subscribe_spots',
        account_id: parseInt(id),
        symbol_ids: [1],
        is_live: State.selectedIsLive
      }));
    }
  } catch (e) { toast('Subscribe failed: ' + e.message, 'error'); }
}

/* ── Event Bindings ────────────────────────────────────────────────────── */

function bindUI() {
  // Add account
  document.getElementById('btn-add-account').addEventListener('click', () => {
    const btn = document.getElementById('btn-add-account');
    btn.disabled = true;
    btn.textContent = '…';
    location.href = '/api/connect?redirecting=1';
  });

  // Trade buttons
  document.getElementById('btn-buy').addEventListener('click', () => placeTrade('BUY'));
  document.getElementById('btn-sell').addEventListener('click', () => placeTrade('SELL'));
  document.getElementById('btn-connect-all').addEventListener('click', connectAllAccounts);
  document.getElementById('btn-subscribe').addEventListener('click', subscribeSpots);

  // Trade all checkbox
  const tradeAll = document.getElementById('trade-all');
  const tradeWrap = document.getElementById('trade-accounts-wrap');
  const tradeSel = document.getElementById('trade-accounts');
  const countBadge = document.getElementById('trade-count');

  tradeAll.addEventListener('change', () => {
    tradeWrap.style.display = tradeAll.checked ? 'none' : '';
    updateTradeCount();
  });

  tradeSel.addEventListener('change', updateTradeCount);
  tradeAll.addEventListener('change', updateTradeCount);

  function updateTradeCount() {
    if (tradeAll.checked) {
      countBadge.style.display = '';
      countBadge.textContent = State.accounts.length;
    } else {
      const n = tradeSel.selectedOptions.length;
      countBadge.style.display = n > 0 ? '' : 'none';
      countBadge.textContent = n;
    }
  }

  // Tabs
  document.getElementById('data-tabs').addEventListener('click', (e) => {
    const tab = e.target.closest('.tab');
    if (!tab) return;
    document.querySelectorAll('#data-tabs .tab').forEach(t => t.classList.remove('active'));
    document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
    tab.classList.add('active');
    document.getElementById('tab-' + tab.dataset.tab).classList.add('active');
  });

  // Event filters
  document.getElementById('filter-type').addEventListener('change', (e) => {
    State.filters.type = e.target.value;
    reRenderFilteredEvents();
  });
  document.getElementById('filter-env').addEventListener('change', (e) => {
    State.filters.env = e.target.value;
    reRenderFilteredEvents();
  });
  document.getElementById('filter-acct').addEventListener('input', (e) => {
    State.filters.acct = e.target.value.trim();
    reRenderFilteredEvents();
  });
  document.getElementById('btn-clear-events').addEventListener('click', () => {
    State.events = [];
    document.getElementById('event-log').innerHTML = '<div class="event-empty">Event log cleared.</div>';
    updateEventCount();
  });

  // Raw toggle delegation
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
    opt.value = t;
    opt.textContent = t;
    typeSelect.appendChild(opt);
  });
}

/* ── Init ───────────────────────────────────────────────────────────────── */

async function init() {
  // Check for OAuth callback params
  const params = new URLSearchParams(location.search);
  if (params.get('added') === '1') {
    const count = params.get('accounts');
    const failed = params.get('failed_discovery');
    if (failed) toast('Added but discovery failed — reconnect to resolve.', 'error');
    else toast('Account' + (count > 1 ? 's' : '') + ' added (' + count + ').', 'success');
    history.replaceState({}, document.title, '/');
  } else if (params.get('redirecting') === '1') {
    toast('Redirecting to cTrader login...', 'info');
    history.replaceState({}, document.title, '/');
  }

  bindUI();
  await loadAccounts();

  // Restore selected account — validate it still exists
  const savedId = localStorage.getItem(STORAGE_KEYS.ACCOUNT_ID);
  const savedLive = localStorage.getItem(STORAGE_KEYS.IS_LIVE) === '1';
  if (savedId) {
    const exists = State.accounts.some(
      a => String(a.accountId) === String(savedId) && a.live === savedLive
    );
    if (exists) {
      State.selectedAccountId = savedId;
      State.selectedIsLive = savedLive;
    } else {
      localStorage.removeItem(STORAGE_KEYS.ACCOUNT_ID);
      localStorage.removeItem(STORAGE_KEYS.IS_LIVE);
    }
  }

  // Auto-select first account if nothing is selected
  if (!State.selectedAccountId && State.accounts.length > 0) {
    const first = State.accounts[0];
    State.selectedAccountId = first.accountId;
    State.selectedIsLive = first.live || false;
    localStorage.setItem(STORAGE_KEYS.ACCOUNT_ID, first.accountId);
    localStorage.setItem(STORAGE_KEYS.IS_LIVE, first.live ? '1' : '0');
    renderAccounts();
  }

  // If we have a selected account, fetch data
  if (State.selectedAccountId) {
    await fetchData();
  } else {
    hideDataPanels();
  }

  // Start background services
  fetchHealth();
  State.healthTimer = setInterval(fetchHealth, 15000);
  connectWebSocket();
}

// Boot
document.addEventListener('DOMContentLoaded', init);
