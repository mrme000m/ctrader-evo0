/* ═══════════════════════════════════════════════════════════════════════
   cTrader Account Monitor — Real-time Data Engine
   ═══════════════════════════════════════════════════════════════════════ */

/* ── State ─────────────────────────────────────────────────────────────── */

const AcctState = {
  accountId: null,
  isLive: false,
  accountMeta: null,
  snapshot: null,
  spots: {},
  events: [],
  maxEvents: 200,
  ws: null,
  wsReconnectTimer: null,
  refreshTimer: null,
  prevBalance: null,
  prevEquity: null,
  prevPnl: null,
  filter: '',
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

/* ── Clock ─────────────────────────────────────────────────────────────── */

function tickClock() {
  document.getElementById('hdr-clock').textContent =
    new Date().toLocaleTimeString('en-US', { hour12: false });
}

/* ── Utilities ─────────────────────────────────────────────────────────── */

const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

function fmt(n, digits) {
  if (n == null || isNaN(n)) return '--';
  return Number(n).toFixed(digits || 2);
}

function flashGauge(id, direction) {
  const el = $(id);
  if (!el) return;
  el.classList.remove('flash-up', 'flash-down');
  void el.offsetWidth;
  el.classList.add(direction === 'up' ? 'flash-up' : 'flash-down');
  setTimeout(() => el.classList.remove('flash-up', 'flash-down'), 800);
}

function flashTile(id, direction) {
  const el = $(id);
  if (!el) return;
  el.classList.remove('flash-green', 'flash-red');
  void el.offsetWidth;
  el.classList.add(direction === 'up' ? 'flash-green' : 'flash-red');
  setTimeout(() => el.classList.remove('flash-green', 'flash-red'), 600);
}

/* ── Account Init ──────────────────────────────────────────────────────── */

async function loadAccountMeta() {
  try {
    const res = await api('/api/accounts-saved');
    const accounts = res.accounts || [];
    const match = accounts.find(a => String(a.accountId) === String(AcctState.accountId));
    AcctState.accountMeta = match || null;

    if (match) {
      $('hdr-acct-id').textContent = '#' + match.accountId + (match.accountNumber ? ' · ' + match.accountNumber : '');
      $('hdr-acct-broker').textContent = match.brokerName || match.brokerTitle || '--';
      const badge = $('hdr-acct-env');
      badge.textContent = match.live ? 'LIVE' : 'DEMO';
      badge.className = 'badge ' + (match.live ? 'badge-live' : 'badge-demo');
    }

    document.title = `cTrader — #${AcctState.accountId}${match ? ' ' + (match.brokerName || '') : ''} ${AcctState.isLive ? 'LIVE' : 'DEMO'}`;
  } catch (e) {
    $('hdr-acct-broker').textContent = 'Failed to load';
  }
}

/* ── Data Fetch ──────────────────────────────────────────────────────────── */

async function fetchSnapshot() {
  try {
    const res = await api('/api/data', 'POST', {
      account_id: AcctState.accountId,
      is_live: AcctState.isLive,
    });
    const d = res.tcp;
    if (!d) throw new Error('No tcp data');
    AcctState.snapshot = d;
    renderSnapshot(d);
    $('dot-api').className = 'diag-dot ok';
    $('last-updated').textContent = new Date().toLocaleTimeString();
  } catch (e) {
    $('dot-api').className = 'diag-dot err';
    if (e.message.includes('INVALID_TOKEN')) {
      toast('Token expired — re-authenticate.', 'error');
    }
  }
}

function renderSnapshot(d) {
  const md = d.money_digits || 2;

  // Balance
  const bal = d.balance;
  $('inst-balance-val').textContent = fmt(bal, md);
  $('gv-balance').textContent = fmt(bal, md);
  $('inst-currency').textContent = d.currency || '--';

  if (AcctState.prevBalance != null && bal != null) {
    const dir = bal > AcctState.prevBalance ? 'up' : bal < AcctState.prevBalance ? 'down' : null;
    if (dir) { flashGauge('gv-balance', dir); flashTile('inst-balance', dir); }
  }

  // Equity
  const eq = d.equity;
  $('inst-equity-val').textContent = fmt(eq, md);
  $('gv-equity').textContent = fmt(eq, md);

  // Unrealized PnL
  const pnl = (eq || 0) - (bal || 0);
  const pnlEl = $('inst-pnl-val');
  pnlEl.textContent = (pnl >= 0 ? '+' : '') + fmt(pnl, md);
  pnlEl.className = 'inst-value mono ' + (pnl >= 0 ? 'positive' : 'negative');
  $('gv-pnl').textContent = (pnl >= 0 ? '+' : '') + fmt(pnl, md);
  $('gv-pnl').className = 'gauge-value ' + (pnl >= 0 ? 'flash-up' : 'flash-down');

  if (AcctState.prevPnl != null && pnl !== AcctState.prevPnl) {
    const dir = pnl > AcctState.prevPnl ? 'up' : 'down';
    flashTile('inst-pnl', dir);
  }

  // Margin / Leverage / Broker
  const totalMargin = (d.positions || []).reduce((s, p) => s + (p.used_margin || 0), 0);
  $('inst-margin-used').textContent = 'Margin: ' + fmt(totalMargin, md);
  $('inst-pnl-count').textContent = (d.positions || []).length + ' positions';
  $('inst-lev-val').textContent = d.leverage ? d.leverage + ':1' : '--';
  $('inst-broker-name').textContent = d.broker_name || '--';

  AcctState.prevBalance = bal;
  AcctState.prevEquity = eq;
  AcctState.prevPnl = pnl;

  // Positions (top 5)
  const positions = (d.positions || []).slice(0, 5);
  $('pos-count').textContent = (d.positions || []).length;
  renderPositions(positions, md);

  // Pending Orders (top 5)
  const pending = (d.pending_orders || []).slice(0, 5);
  $('pend-count').textContent = (d.pending_orders || []).length;
  renderPendingOrders(pending, md);

  // Deals (top 5 most recent)
  const deals = (d.deals_24h || []).slice(0, 5);
  $('deals-count').textContent = (d.deals_24h || []).length;
  renderDeals(deals, md);
}

function renderPositions(positions, md) {
  const tbody = $('tbody-positions');
  if (!positions.length) {
    tbody.innerHTML = '<tr class="empty-row"><td colspan="8" class="empty-cell">No open positions</td></tr>';
    return;
  }
  tbody.innerHTML = positions.map(p => {
    const side = p.side || '?';
    const sideClass = side === 'BUY' ? 'col-positive' : 'col-negative';
    return `<tr>
      <td class="col-symbol">${esc(p.symbol)}</td>
      <td class="${sideClass}">${esc(side)}</td>
      <td>${p.volume_lots}</td>
      <td>${fmt(p.open_price, md)}</td>
      <td>${p.stop_loss ? fmt(p.stop_loss, md) : '--'}</td>
      <td>${p.take_profit ? fmt(p.take_profit, md) : '--'}</td>
      <td>${fmt(p.swap, md)}</td>
      <td>${fmt(p.used_margin, md)}</td>
    </tr>`;
  }).join('');
}

function renderPendingOrders(orders, md) {
  const tbody = $('tbody-pending');
  if (!orders.length) {
    tbody.innerHTML = '<tr class="empty-row"><td colspan="8" class="empty-cell">No pending orders</td></tr>';
    return;
  }
  tbody.innerHTML = orders.map(o => {
    const side = o.side || '?';
    const sideClass = side === 'BUY' ? 'col-positive' : 'col-negative';
    return `<tr>
      <td class="col-symbol">${esc(o.symbol)}</td>
      <td class="${sideClass}">${esc(side)}</td>
      <td>${esc(o.order_type || '')}</td>
      <td>${o.volume_lots}</td>
      <td>${o.limit_price ? fmt(o.limit_price, md) : '--'}</td>
      <td>${o.stop_price ? fmt(o.stop_price, md) : '--'}</td>
      <td>${o.stop_loss ? fmt(o.stop_loss, md) : '--'}</td>
      <td>${o.take_profit ? fmt(o.take_profit, md) : '--'}</td>
    </tr>`;
  }).join('');
}

function renderDeals(deals, md) {
  const tbody = $('tbody-deals');
  if (!deals.length) {
    tbody.innerHTML = '<tr class="empty-row"><td colspan="6" class="empty-cell">No recent deals</td></tr>';
    return;
  }
  tbody.innerHTML = deals.map(d => {
    const side = d.side || '?';
    const sideClass = side === 'BUY' ? 'col-positive' : 'col-negative';
    return `<tr class="row-new">
      <td class="col-symbol">${esc(d.symbol)}</td>
      <td class="${sideClass}">${esc(side)}</td>
      <td>${d.volume || d.filled_volume || '--'}</td>
      <td>${fmt(d.price, md)}</td>
      <td>${fmt(d.commission, md)}</td>
      <td>${esc(d.status || '')}</td>
    </tr>`;
  }).join('');
}

/* ── WebSocket ─────────────────────────────────────────────────────────── */

function connectWebSocket() {
  if (AcctState.ws && AcctState.ws.readyState === WebSocket.OPEN) return;
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  AcctState.ws = new WebSocket(protocol + '//' + location.host + '/ws/events');

  AcctState.ws.onopen = () => {
    $('dot-ws').className = 'diag-dot ok';
    clearTimeout(AcctState.wsReconnectTimer);
  };

  AcctState.ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'CONNECTED' || msg.type === 'PONG' || msg.type === 'SUBSCRIBED') return;
      handleWsEvent(msg);
    } catch (_) {}
  };

  AcctState.ws.onerror = () => { $('dot-ws').className = 'diag-dot err'; };

  AcctState.ws.onclose = () => {
    $('dot-ws').className = 'diag-dot err';
    AcctState.ws = null;
    AcctState.wsReconnectTimer = setTimeout(connectWebSocket, 3000);
  };
}

function handleWsEvent(msg) {
  AcctState.events.unshift(msg);
  if (AcctState.events.length > AcctState.maxEvents) AcctState.events.length = AcctState.maxEvents;

  // Always show spots in event log (they're subscribed per-session)
  const showInLog = String(msg.accountId) === String(AcctState.accountId) || msg.type === 'SPOT';
  if (showInLog) renderEventEntry(msg);

  // Spot ticks always update ticker
  if (msg.type === 'SPOT') { updateTicker(msg); return; }

  // Other real-time updates only for this account
  if (String(msg.accountId) !== String(AcctState.accountId)) return;

  switch (msg.type) {
    case 'TRADER_UPDATE': {
      const d = msg.data || {};
      if (d.balance != null) {
        const md = AcctState.snapshot?.money_digits || 2;
        $('gv-balance').textContent = fmt(d.balance, md);
        $('inst-balance-val').textContent = fmt(d.balance, md);
        if (AcctState.prevBalance != null) {
          const dir = d.balance > AcctState.prevBalance ? 'up' : 'down';
          flashGauge('gv-balance', dir); flashTile('inst-balance', dir);
        }
        AcctState.prevBalance = d.balance;
      }
      if (d.equity != null) {
        const md = AcctState.snapshot?.money_digits || 2;
        $('gv-equity').textContent = fmt(d.equity, md);
        $('inst-equity-val').textContent = fmt(d.equity, md);
        const pnl = d.equity - (d.balance || d.equity);
        $('gv-pnl').textContent = (pnl >= 0 ? '+' : '') + fmt(pnl, md);
        $('gv-pnl').className = 'gauge-value ' + (pnl >= 0 ? 'flash-up' : 'flash-down');
        const pnlEl = $('inst-pnl-val');
        pnlEl.textContent = (pnl >= 0 ? '+' : '') + fmt(pnl, md);
        pnlEl.className = 'inst-value mono ' + (pnl >= 0 ? 'positive' : 'negative');
        AcctState.prevEquity = d.equity;
      }
      break;
    }
    case 'SPOT': {
      updateTicker(msg);
      break;
    }
    case 'ORDER_ERROR': {
      toast('Order error: ' + (msg.data?.errorCode || ''), 'error');
      break;
    }
  }
}

/* ── Debounced Refresh ─────────────────────────────────────────────────── */

let _refreshDebounce = null;
function debounceRefresh() {
  if (_refreshDebounce) clearTimeout(_refreshDebounce);
  _refreshDebounce = setTimeout(() => fetchSnapshot(), 1500);
}

/* ── Spot Ticker ──────────────────────────────────────────────────────── */

function updateTicker(msg) {
  const d = msg.data || {};
  const name = d.symbolName || ('#' + d.symbolId);
  AcctState.spots[name] = { bid: d.bid, ask: d.ask, ts: msg.timestamp };
  renderTicker();
}

function renderTicker() {
  const el = $('ticker-feed');
  const entries = Object.entries(AcctState.spots);
  if (!entries.length) { el.innerHTML = '<span class="ticker-empty">Waiting for spot data...</span>'; return; }
  el.innerHTML = entries.map(([name, tick]) => {
    const spread = tick.bid != null && tick.ask != null ? ((tick.ask - tick.bid) * 1e5).toFixed(1) : '';
    return `<span class="ticker-item">
      <span class="ticker-sym">${esc(name)}</span>
      <span class="ticker-bid">${tick.bid}</span>/<span class="ticker-ask">${tick.ask}</span>
      ${spread ? '<span class="ticker-spread">' + spread + 'p</span>' : ''}
    </span>`;
  }).join('');
}

/* ── Event Rendering ───────────────────────────────────────────────────── */

function renderEventEntry(msg) {
  const log = $('event-log');
  const empty = log.querySelector('.event-empty');
  if (empty) empty.remove();

  if (AcctState.filter && msg.type !== AcctState.filter) return;

  const flashClass = msg.type === 'EXECUTION' ? 'flash-exec' :
                    msg.type === 'ORDER_ERROR' ? 'flash-error' : '';

  const line = document.createElement('div');
  line.className = 'event-entry type-' + msg.type + ' ' + flashClass;
  line.dataset.type = msg.type;

  const time = new Date((msg.timestamp || Date.now() / 1000) * 1000).toLocaleTimeString();

  line.innerHTML = `
    <div class="event-meta">
      <span class="badge badge-neutral">${esc(msg.type)}</span>
      <span class="event-time">${time}</span>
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
    default: return '';
  }
}

function updateEventCount() {
  const total = AcctState.events.length;
  $('evt-count').textContent = total;
}

function reRenderFilteredEvents() {
  document.querySelectorAll('#event-log .event-entry').forEach(el => {
    const type = el.dataset.type;
    el.style.display = (!AcctState.filter || type === AcctState.filter) ? '' : 'none';
  });
}

/* ── UI Bindings ────────────────────────────────────────────────────────── */

function bindUI() {
  $('btn-refresh').addEventListener('click', fetchSnapshot);

  $('evt-filter').addEventListener('change', (e) => {
    AcctState.filter = e.target.value;
    reRenderFilteredEvents();
  });

  $('btn-clear-events').addEventListener('click', () => {
    AcctState.events = [];
    $('event-log').innerHTML = '<div class="event-empty">Cleared.</div>';
    updateEventCount();
  });

  $('event-log').addEventListener('click', (e) => {
    if (e.target.classList.contains('event-raw-toggle')) {
      const pre = e.target.nextElementSibling;
      const open = pre.classList.toggle('open');
      e.target.textContent = open ? 'hide' : 'raw';
    }
  });
}

/* ── Init ───────────────────────────────────────────────────────────────── */

async function init() {
  // Parse account ID from URL: /account/{id}
  const pathParts = window.location.pathname.split('/');
  const accountIdStr = pathParts[pathParts.length - 1];

  // Try to extract is_live from query param
  const params = new URLSearchParams(location.search);
  AcctState.accountId = parseInt(accountIdStr);
  AcctState.isLive = params.get('live') === '1';

  if (!AcctState.accountId || isNaN(AcctState.accountId)) {
    document.querySelector('.acct-main').innerHTML =
      '<div class="empty-state" style="padding:4rem;"><h2 style="color:var(--red);margin-bottom:1rem;">Invalid account ID</h2><a href="/" style="color:var(--cyan);">← Back to Debug Console</a></div>';
    return;
  }

  tickClock();
  setInterval(tickClock, 1000);

  bindUI();
  await loadAccountMeta();

  // Subscribe to spots via REST API to activate TCP-level subscription
  try {
    await api('/api/subscribe-spots', 'POST', {
      account_id: AcctState.accountId,
      symbol_ids: [1, 22], // EURUSD, GBPUSD
      is_live: AcctState.isLive,
    });
  } catch (e) {
    console.warn('Spot subscription failed:', e.message);
  }

  await fetchSnapshot();
  connectWebSocket();

  // Auto-refresh every 30 seconds
  AcctState.refreshTimer = setInterval(fetchSnapshot, 30000);

  // Subscribe to spots via WS as well (backup, ensures event flow)
  const wsSubscribe = () => {
    if (AcctState.ws && AcctState.ws.readyState === WebSocket.OPEN) {
      AcctState.ws.send(JSON.stringify({
        action: 'subscribe_spots',
        account_id: AcctState.accountId,
        symbol_ids: [1, 22, 30], // EURUSD, GBPUSD, USDJPY
        is_live: AcctState.isLive,
      }));
    }
  };
  // Send after a short delay to ensure WS handshake is complete
  setTimeout(wsSubscribe, 1000);
}

document.addEventListener('DOMContentLoaded', init);
