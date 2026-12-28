import { state, g, say, getStore, setStore, getCreds, syncFlatBudgets } from './state.js';
import { fetchFx, fetchQuotes, loadPlaybook, commitPlaybook, triggerScreener, triggerStrategist } from './api.js';
import { render, previewCash, updTradeHint, refreshLiveQuoteBox } from './render.js';

const callbacks = { onRender: render, onQuoteUpdate: refreshLiveQuoteBox };

const _origFetch = window.fetch;
window.fetch = (resource, init = {}) => _origFetch(resource, { ...init, cache: 'no-store' });

function setTab(t) {
  state.curTab = t;
  ['play', 'trade', 'acc', 'hist'].forEach(x => {
    g('v_' + x).style.display = x === t ? 'block' : 'none';
    g('tb_' + x).classList.toggle('on', x === t);
  });
  if (t === 'trade') {
    g('tk').value = state.selTk;
    updTradeHint();
  }
}

function setAct(a) {
  state.curAct = a;
  g('b_buy').className = a === 'BUY' ? 'buy' : '';
  g('b_sell').className = a === 'SELL' ? 'sell' : '';
  updTradeHint();
}

async function handleFill() {
  const pb = state.pb;
  const k = g('tk').value, act = state.curAct, sh = +g('sh').value, pr = +g('pr').value, rsn = g('rsn').value || act;
  if (!sh || !pr) return say('Enter shares & price first.', true);
  const a = pb.account, p = pb.positions[k], usd = sh * pr, dt = new Date().toISOString().slice(0, 10), fx = a.usd_dkk_rate || 6.903;
  if (a.cash_usd_bal == null) a.cash_usd_bal = a.cash_usd || 0;
  if (a.cash_dkk_bal == null) a.cash_dkk_bal = 0;
  a.monthly_volume_dkk = +(a.monthly_volume_dkk + usd * fx).toFixed(2);
  let closedTicker = false;

  if (act === 'BUY') {
    const wasFlat = (+p.shares_held || 0) === 0;
    const tot = p.shares_held * p.blended_gav + usd;
    p.shares_held = +(p.shares_held + sh).toFixed(4);
    p.blended_gav = +(tot / p.shares_held).toFixed(4);
    p.tranches_filled = (p.tranches_filled || 0) + 1;
    p.mode = 'HOLD_PROTECT';
    p.dip_zone_touched = false;
    if (wasFlat) {
      p.entry_date = dt;
      p.stop_breach_count = 0;
      p.dead_money_warned = false;
      p.high_water_price = pr;
      p.high_water_date = dt;
    }
    a.cash_usd_bal = +(a.cash_usd_bal - usd).toFixed(2);
    pb.trade_history.push({ date: dt, ticker: k, action: 'BUY', shares: sh, price: pr, gav: p.blended_gav, reason: rsn });
  } else {
    const gav = p.blended_gav, pnl = +((pr - gav) * sh).toFixed(2), pct = +(((pr - gav) / gav) * 100).toFixed(2);
    p.shares_held = Math.max(0, +(p.shares_held - sh).toFixed(4));
    a.cash_usd_bal = +(a.cash_usd_bal + usd).toFixed(2);
    if (p.shares_held === 0) {
      p.mode = 'ACTIVE_WATCH'; p.blended_gav = 0; p.tranches_filled = 0; p.stop_15m_below = null; delete p.profit_target;
      p.dip_zone_touched = false; p.entry_date = null; p.stop_breach_count = 0; p.dead_money_warned = false;
      p.high_water_price = null; p.high_water_date = null;
      p.reason = 'Position closed. Scanning for best replacement...';
      closedTicker = true;
    }
    pb.trade_history.push({ date: dt, ticker: k, action: 'SELL', shares: sh, price: pr, gav, pnl_usd: pnl, pnl_pct: pct, reason: rsn });
  }

  a.cash_usd = +(a.cash_usd_bal + (a.cash_dkk_bal / fx)).toFixed(2);
  state.selTk = k;
  g('sh').value = ''; g('pr').value = ''; g('rsn').value = '';
  syncFlatBudgets();
  setTab('play');
  await commitPlaybook(`Admin: ${act} ${sh} ${k}`, render);
  if (closedTicker) {
    await triggerScreener(callbacks);
  }
}

function bindEvents() {
  g('btn_connect').addEventListener('click', () => {
    const o = g('o').value.trim() || 'sskude';
    const r = g('r').value.trim() || 'swing-copilot';
    const t = g('t').value.trim();
    if (!o || !r || !t) return say('Please paste your GitHub token first.', true);
    setStore('o', o); setStore('r', r); setStore('t', t);
    loadPlaybook(false, callbacks);
  });

  g('btn_refresh').addEventListener('click', () => loadPlaybook(false, callbacks));
  document.querySelectorAll('.tab').forEach(btn => btn.addEventListener('click', () => setTab(btn.dataset.tab)));

  g('tk').addEventListener('change', updTradeHint);
  g('b_buy').addEventListener('click', () => setAct('BUY'));
  g('b_sell').addEventListener('click', () => setAct('SELL'));
  g('btn_max').addEventListener('click', () => {
    const p = state.pb?.positions?.[g('tk').value];
    if (p && +p.shares_held > 0) g('sh').value = +p.shares_held;
  });
  g('btn_commit_trade').addEventListener('click', handleFill);

  g('cash_usd').addEventListener('input', previewCash);
  g('cash_dkk').addEventListener('input', previewCash);
  g('btn_save_acc').addEventListener('click', () => {
    const a = state.pb.account, fx = a.usd_dkk_rate || 6.903;
    a.cash_usd_bal = +(+g('cash_usd').value || 0).toFixed(2);
    a.cash_dkk_bal = +(+g('cash_dkk').value || 0).toFixed(2);
    a.cash_usd = +(a.cash_usd_bal + (a.cash_dkk_bal / fx)).toFixed(2);
    a.monthly_volume_dkk = +(+g('vol').value || 0).toFixed(2);
    syncFlatBudgets();
    commitPlaybook('Admin: account', render);
  });

  g('btn_save_fh').addEventListener('click', () => {
    setStore('fh', g('fh_key').value.trim());
    setStore('td', g('td_key').value.trim());
    say('Live feed keys saved locally!', false);
    fetchQuotes(refreshLiveQuoteBox);
    fetchFx(render);
  });

  g('btn_add_tk').addEventListener('click', async () => {
    const sym = g('new_tk').value.trim().toUpperCase().replace(/[^A-Z0-9.\-]/g, '');
    if (!sym) return say('Enter a valid ticker symbol.', true);
    if (state.pb.positions[sym]) return say(`${sym} is already in your watchlist.`, true);
    state.pb.positions[sym] = {
      mode: 'ACTIVE_WATCH', reason: 'Added manually. Running AI strategist now...',
      tranche_budget: state.pb.account.tranche_budget_usd || 0, shares_held: 0, blended_gav: 0, tranches_filled: 0,
      watch_zones: [], dip_zone_min: null, dip_zone_max: null, dip_confirm_15m_close_above: null,
      stop_15m_below: null, last_alert_bar: '', dip_zone_touched: false,
    };
    state.selTk = sym;
    syncFlatBudgets();
    g('new_tk').value = '';
    setTab('play');
    await commitPlaybook(`Admin: add ${sym}`, render);
    await triggerStrategist(sym, callbacks);
  });

  document.addEventListener('click', async e => {
    const pill = e.target.closest('[data-pill]');
    if (pill) { state.selTk = pill.dataset.pill; render(); return; }

    const savePosBtn = e.target.closest('#btn_save_pos');
    if (savePosBtn) {
      const k = savePosBtn.dataset.sym, p = state.pb.positions[k];
      const v = (id, cur) => {
        const el = g(id);
        if (!el) return cur;
        return el.value === '' ? null : +el.value;
      };
      p.mode = g('m_' + k).value;
      p.stop_15m_below = v('s_' + k, p.stop_15m_below);
      delete p.profit_target;
      p.dip_zone_min = v('dmin_' + k, p.dip_zone_min);
      p.dip_zone_max = v('dmax_' + k, p.dip_zone_max);
      p.dip_confirm_15m_close_above = v('dc_' + k, p.dip_confirm_15m_close_above);
      commitPlaybook(`Admin: ${k}`, render);
      return;
    }

    const delBtn = e.target.closest('[data-del]');
    if (delBtn) {
      const k = delBtn.dataset.del;
      if (state.pb.positions[k].shares_held > 0) return say(`Sell shares before removing ${k}`, true);
      if (!confirm(`Remove ${k} from watchlist?`)) return;
      delete state.pb.positions[k];
      if (state.selTk === k) state.selTk = Object.keys(state.pb.positions)[0] || '';
      syncFlatBudgets();
      await commitPlaybook(`Admin: remove ${k}`, render);
      return;
    }

    if (e.target.closest('#btn_screener')) {
      await triggerScreener(callbacks);
      return;
    }

    if (e.target.closest('#btn_fresh')) {
      const allFlat = Object.values(state.pb.positions).every(p => !p.shares_held || +p.shares_held === 0);
      if (!allFlat) return say('Fresh Start is only available when 0 shares are held across all tickers.', true);
      if (!confirm('Run AI Strategist across ALL tickers and reset tranche budgets?')) return;
      syncFlatBudgets();
      Object.values(state.pb.positions).forEach(p => {
        p.reason = 'Fresh Start requested. Running AI strategist...';
        p.dip_zone_touched = false;
      });
      await commitPlaybook('Admin: fresh start reset', render);
      await triggerStrategist('', callbacks);
    }
  });
}

window.addEventListener('DOMContentLoaded', () => {
  bindEvents();
  if (getCreds().t) {
    g('t').value = getCreds().t;
    loadPlaybook(false, callbacks);
  }
});

setInterval(() => {
  if (document.hidden || !state.pb || !getStore('fh', '')) return;
  const tag = document.activeElement?.tagName;
  if (tag === 'INPUT' || tag === 'SELECT') return;
  const now = new Date();
  const [h, m] = now.toLocaleTimeString('en-GB', { timeZone: 'Europe/Copenhagen', hour: '2-digit', minute: '2-digit' }).split(':').map(Number);
  const mins = h * 60 + m;
  if (now.getDay() >= 1 && now.getDay() <= 5 && mins >= 930 && mins <= 1330) {
    fetchQuotes(refreshLiveQuoteBox);
  }
}, 20000);
