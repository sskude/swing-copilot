import { state, g, getStore, getEffectiveStop } from './state.js';
import { buildStatusHtml } from './status_bar.js';

export function previewCash() {
  const fx = state.pb?.account?.usd_dkk_rate || 6.903;
  const usd = +g('cash_usd').value || 0, dkk = +g('cash_dkk').value || 0;
  g('cash_tot').textContent = `Collective Cash: $${(usd + dkk / fx).toFixed(2)} (${Math.round(dkk + usd * fx)} DKK) @ ${fx} FX`;
}

export function updTradeHint() {
  const p = state.pb?.positions?.[g('tk').value];
  const held = p ? (+p.shares_held || 0) : 0;
  const btn = g('btn_max');
  if (state.curAct === 'SELL' && held > 0) {
    btn.style.display = 'inline-block';
    btn.textContent = `Max (${held})`;
  } else {
    btn.style.display = 'none';
  }
}

export function updateTopStats() {
  const pb = state.pb;
  if (!pb?.account) return;
  const a = pb.account, fx = a.usd_dkk_rate || 6.903;
  const usdBal = a.cash_usd_bal != null ? a.cash_usd_bal : (a.cash_usd || 0);
  const dkkBal = a.cash_dkk_bal != null ? a.cash_dkk_bal : 0;

  const cashUsd = +(usdBal + dkkBal / fx).toFixed(2);
  const cashDkk = Math.round(dkkBal + usdBal * fx);
  const trancheUsd = +(a.tranche_budget_usd || 0);
  const trancheDkk = Math.round(trancheUsd * fx);

  const posUsd = Object.entries(pb.positions || {}).reduce((sum, [sym, p]) => {
    const held = +p.shares_held || 0;
    if (held <= 0) return sum;
    const livePx = state.quotes[sym]?.px || +p.last_price || +p.blended_gav || 0;
    return sum + (held * livePx);
  }, 0);

  const portUsd = +(cashUsd + posUsd).toFixed(2);
  const portDkk = Math.round(portUsd * fx);

  g('stats').innerHTML =
    `Portfolio: <b>$${portUsd.toFixed(2)}</b> (${portDkk} DKK)<br>` +
    `Cash: <b>$${cashUsd.toFixed(2)}</b> (${cashDkk} DKK)<br>` +
    `Tranche: <b>$${trancheUsd.toFixed(2)}</b> (${trancheDkk} DKK)`;
}

export function refreshLiveQuoteBox() {
  const qw = g('qbox_wrap');
  if (qw && state.selTk && state.pb?.positions?.[state.selTk]) {
    qw.innerHTML = buildStatusHtml(state.selTk, state.pb.positions[state.selTk]);
  }
  updateTopStats();
}

export function render() {
  const pb = state.pb;
  g('cfg').style.display = 'none';
  g('app').style.display = 'block';
  const a = pb.account, keys = Object.keys(pb.positions);
  if (!state.selTk || !pb.positions[state.selTk]) state.selTk = keys[0] || '';

  g('fh_key').value = getStore('fh', '');
  g('td_key').value = getStore('td', '');
  const usdBal = a.cash_usd_bal != null ? a.cash_usd_bal : (a.cash_usd || 0);
  const dkkBal = a.cash_dkk_bal != null ? a.cash_dkk_bal : 0;

  updateTopStats();

  g('cash_usd').value = usdBal;
  g('cash_dkk').value = dkkBal;
  g('vol').value = a.monthly_volume_dkk;
  previewCash();
  g('tk').innerHTML = keys.map(k => `<option${k === state.selTk ? ' selected' : ''}>${k}</option>`).join('');

  updTradeHint();

  const allFlat = keys.length > 0 && keys.every(k => !pb.positions[k].shares_held || +pb.positions[k].shares_held === 0);
  const hasEmptySlot = keys.some(k => !pb.positions[k].shares_held || +pb.positions[k].shares_held === 0);
  if (g('fresh_wrap')) {
    let extra = '';
    if (hasEmptySlot) extra += '<div class="card"><h3>Auto Screener</h3><small>Scan 503 S&P 500 + Nasdaq-100 stocks and rotate empty watchlist slots.</small><button type="button" class="btn-fresh" id="btn_screener">Scan & Rotate Empty Slots</button></div>';
    if (allFlat) extra += '<div class="card"><h3>Portfolio Reset</h3><small>Recalculate equal tranche budgets and run AI Strategist across all flat tickers.</small><button type="button" class="btn-fresh" id="btn_fresh">Fresh Start: Run Strategist</button></div>';
    g('fresh_wrap').innerHTML = extra;
  }

  g('pills').innerHTML = keys.map(k => {
    const held = +pb.positions[k].shares_held > 0;
    return `<button type="button" class="pill${k === state.selTk ? ' on' : ''}" data-pill="${k}">${held ? '<span class="dot"></span>' : ''}${k}</button>`;
  }).join('');

  if (state.selTk && pb.positions[state.selTk]) {
    const k = state.selTk, p = pb.positions[k], val = v => v != null ? v : '';
    const held = +p.shares_held || 0;
    const modeLbl = { ACTIVE_WATCH: '🔍 Monitoring', HOLD_PROTECT: '🛡️ Trailing', NO_TRADE_EVENT_HOLD: '⏸️ Paused' };
    const modes = ['ACTIVE_WATCH', 'HOLD_PROTECT', 'NO_TRADE_EVENT_HOLD'];
    const allModes = modes.includes(p.mode) ? modes : [p.mode, ...modes];
    const opts = allModes.map(m => `<option value="${m}"${p.mode === m ? ' selected' : ''}>${modeLbl[m] || m}</option>`).join('');

    const hdrTitle = held > 0 ? `${k} · ${held} sh @ $${(p.blended_gav || 0).toFixed(2)}` : `${k} · Watching`;
    const hdrSub = held > 0 ? 'Holding' : `${p.tranches_filled || 0}/1 tranche`;
    const entryBlock = held === 0 ? (
      `<div class="sec">ENTRY TRIGGERS</div>` +
      `<div class="row3">` +
        `<div class="fld"><label for="dmin_${k}">Dip Min ($)</label><input id="dmin_${k}" type="number" step="0.01" value="${val(p.dip_zone_min)}" placeholder="None"></div>` +
        `<div class="fld"><label for="dmax_${k}">Dip Max ($)</label><input id="dmax_${k}" type="number" step="0.01" value="${val(p.dip_zone_max)}" placeholder="None"></div>` +
        `<div class="fld"><label for="dc_${k}">Dip Confirm ($)</label><input id="dc_${k}" type="number" step="0.01" value="${val(p.dip_confirm_15m_close_above)}" placeholder="None"></div>` +
      `</div>`
    ) : '';

    g('pos_card').innerHTML = `<div class="card"><h3><span>${hdrTitle}</span><small>${hdrSub}</small></h3>` +
      `<div id="qbox_wrap">${buildStatusHtml(k, p)}</div>` +
      `<div class="rsn">${p.reason || 'No strategist note yet.'}</div>` +
      `<div class="row">` +
        `<div class="fld"><label for="m_${k}">Mode</label><select id="m_${k}">${opts}</select></div>` +
        `<div class="fld"><label for="s_${k}">Main Stop ($)</label><input id="s_${k}" type="number" step="0.01" value="${val(getEffectiveStop(p))}" placeholder="None"></div>` +
      `</div>` +
      entryBlock +
      `<button type="button" id="btn_save_pos" data-sym="${k}">Save ${k} Levels</button></div>`;
  } else {
    g('pos_card').innerHTML = '';
  }

  g('wlist').innerHTML = keys.map(k => {
    const held = +pb.positions[k].shares_held || 0;
    const act = held === 0 ? `<button type="button" class="btn-del" data-del="${k}">Remove</button>` : `<small>${held} shares held</small>`;
    return `<div class="wrow"><b>${k}</b>${act}</div>`;
  }).join('');

  renderHistory(pb.trade_history || []);
}

function renderHistory(rawHist) {
  const openMap = {};
  const annotated = rawHist.map(x => {
    const tk = x.ticker;
    openMap[tk] = openMap[tk] || 0;
    if (x.action === 'BUY') {
      openMap[tk] = +(openMap[tk] + (+x.shares || 0)).toFixed(4);
      return { ...x, _stillOpen: true };
    } else {
      openMap[tk] = Math.max(0, +(openMap[tk] - (+x.shares || 0)).toFixed(4));
      return { ...x, _stillOpen: false };
    }
  });

  const rem = { ...openMap };
  for (let i = annotated.length - 1; i >= 0; i--) {
    if (annotated[i].action === 'BUY') {
      if (rem[annotated[i].ticker] > 0) {
        annotated[i]._stillOpen = true;
        rem[annotated[i].ticker] = Math.max(0, +(rem[annotated[i].ticker] - (+annotated[i].shares || 0)).toFixed(4));
      } else {
        annotated[i]._stillOpen = false;
      }
    }
  }

  const hist = annotated.slice().reverse();
  const netPnl = hist.reduce((s, x) => s + (+x.pnl_usd || 0), 0);
  g('pnl_tot').textContent = `Net: ${netPnl >= 0 ? '+' : ''}$${netPnl.toFixed(2)}`;
  g('hist').innerHTML = hist.length ? hist.map(x => {
    let pTxt;
    if (x.pnl_usd != null) {
      pTxt = `<b style="color:${x.pnl_usd >= 0 ? '#22c55e' : '#ef4444'}">${x.pnl_usd >= 0 ? '+' : ''}$${x.pnl_usd}</b>`;
    } else {
      pTxt = x._stillOpen ? '<small style="color:#38bdf8">OPEN</small>' : '<small>CLOSED</small>';
    }
    return `<div class="hrow"><div><b>${x.ticker}</b> <small>${x.action} ${x.shares} @ $${x.price}</small><br><small>${x.date}${x.reason ? ' · ' + x.reason : ''}</small></div><div>${pTxt}</div></div>`;
  }).join('') : '<small>No trades logged yet.</small>';
}
