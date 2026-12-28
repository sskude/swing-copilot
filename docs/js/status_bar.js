import { state, getEffectiveStop, countTradingDays } from './state.js';

export function buildStatusHtml(k, p) {
  const q = state.quotes[k] || (p.last_price ? {
    px: +p.last_price,
    pc: +(p.prev_close || p.last_price),
    dp: p.prev_close ? +(((p.last_price - p.prev_close) / p.prev_close) * 100).toFixed(2) : 0,
    src: p.price_updated_at || 'Cached',
  } : null);

  if (!q || !q.px) {
    return '<div class="qbox"><small>No live price cached yet (add Finnhub key in Account or wait for 15m watcher).</small></div>';
  }

  const fx = state.pb?.account?.usd_dkk_rate || 6.95;
  const px = q.px, pct = t => (((t - px) / px) * 100).toFixed(2);
  const held = +p.shares_held || 0, gav = +p.blended_gav || 0;
  const upct = (held > 0 && gav > 0) ? ((px - gav) / gav) * 100 : 0;
  const effStop = getEffectiveStop(p);
  const beTargetStop = gav > 0 ? +(gav * 1.0015).toFixed(2) : 0;
  const beLocked = held > 0 && gav > 0 && (upct >= 1.5 || (effStop !== null && effStop >= beTargetStop));

  let nextGoalPx = null, nextGoalLbl = '';
  if (held > 0 && gav > 0) {
    if (!beLocked) { nextGoalPx = +(gav * 1.015).toFixed(2); nextGoalLbl = '+1.5% BE $' + nextGoalPx; }
    else if (upct < 3.0) { nextGoalPx = +(gav * 1.030).toFixed(2); nextGoalLbl = '+3% Trail $' + nextGoalPx; }
    else if (upct < 6.0) { nextGoalPx = +(gav * 1.060).toFixed(2); nextGoalLbl = '+6% Tight $' + nextGoalPx; }
  }

  const pts = [px];
  if (effStop) pts.push(effStop);
  if (held > 0) {
    if (nextGoalPx) pts.push(nextGoalPx);
  } else {
    if (p.dip_zone_min) pts.push(+p.dip_zone_min);
    if (p.dip_confirm_15m_close_above) pts.push(+p.dip_confirm_15m_close_above);
  }

  const rawLo = Math.min(...pts), rawHi = Math.max(...pts);
  const pad = Math.max(0.5, (rawHi - rawLo) * 0.08);
  const lo = +(rawLo - pad).toFixed(2), hi = +(rawHi + pad).toFixed(2);
  const span = Math.max(0.01, hi - lo);
  const clamp = v => Math.max(1, Math.min(99, ((v - lo) / span) * 100));

  const pinPct = clamp(px);
  const dipBar = (held === 0 && p.dip_zone_min && p.dip_zone_max)
    ? `<div class="bar-dip" style="left:${clamp(p.dip_zone_min)}%;width:${Math.max(3, clamp(p.dip_zone_max) - clamp(p.dip_zone_min))}%"></div>` : '';
  const stopTick = effStop ? `<div class="bar-tick" style="left:${clamp(effStop)}%;background:#ef4444" title="Stop"></div>` : '';
  const rightTick = held > 0
    ? (nextGoalPx ? `<div class="bar-tick" style="left:${clamp(nextGoalPx)}%;background:#22c55e" title="Next Trail Tier"></div>` : '')
    : (p.dip_confirm_15m_close_above ? `<div class="bar-tick" style="left:${clamp(+p.dip_confirm_15m_close_above)}%;background:#38bdf8" title="Dip Confirm"></div>` : '');

  const now = new Date();
  const cphStr = now.toLocaleTimeString('en-GB', { timeZone: 'Europe/Copenhagen', hour: '2-digit', minute: '2-digit' });
  const [hh, mm] = cphStr.split(':').map(Number);
  const mins = hh * 60 + mm, wd = now.getDay();
  const inHours = wd >= 1 && wd <= 5 && mins >= 945 && mins <= 1330;

  const rows = [];
  if (p.mode === 'NO_TRADE_EVENT_HOLD') {
    rows.push(['🚫 Entry Gate', 'Blocked (Event Hold)']);
  } else if (held > 0) {
    const upnl = (px - gav) * held, upnlDkk = Math.round(upnl * fx);
    const col = upnl >= 0 ? '#22c55e' : '#ef4444';
    rows.push(['💰 Open P&L', `<b style="color:${col}">${upnl >= 0 ? '+' : ''}$${upnl.toFixed(2)} (${upnlDkk >= 0 ? '+' : ''}${upnlDkk} DKK · ${upct.toFixed(2)}%)</b>`]);
    if (effStop) {
      const breaches = +p.stop_breach_count || 0;
      const riskUsd = Math.max(0, (px - effStop) * held);
      const riskDkk = Math.round(riskUsd * fx);
      let stopLbl = px > effStop ? `🛡️ Risk To Stop ($${effStop})` : '🚨 Stop Breached';
      if (breaches === 1) stopLbl = '⚠️ Stop Breach (1/2 Confirming)';
      else if (breaches >= 2) stopLbl = '🚨 Stop Confirmed (2/2 Exit)';
      rows.push([stopLbl, `-$${riskUsd.toFixed(2)} (-${riskDkk} DKK · ${pct(effStop)}%)`]);
    }
    const lockedStop = Math.max(effStop || 0, beTargetStop).toFixed(2);
    const trail3 = Math.max(effStop || 0, px * 0.982).toFixed(2);
    const trail6 = Math.max(effStop || 0, px * 0.988).toFixed(2);
    if (upct >= 6.0) {
      rows.push(['🔥 +6.0% Tight Trail', `Trailing -1.2% ($${trail6})`]);
    } else if (upct >= 3.0) {
      rows.push(['🚀 +3.0% Trail Active', `Trail $${trail3} · +6% @ $${(gav * 1.06).toFixed(2)}`]);
    } else if (beLocked) {
      rows.push(['✅ +1.5% BE Lock', `Stop $${lockedStop} · +3% @ $${(gav * 1.03).toFixed(2)}`]);
    } else {
      rows.push(['⏳ +1.5% BE Lock', `Needs +${(1.5 - upct).toFixed(2)}% ($${(gav * 1.015).toFixed(2)})`]);
    }
    if (p.entry_date) {
      const daysHeld = countTradingDays(p.entry_date);
      const daysSincePeak = p.high_water_date ? countTradingDays(p.high_water_date) : 0;
      const showFailedLaunch = Boolean(p.dead_money_warned) && upct < 1.5;
      const showMomentumStall = upct >= 1.5 && daysHeld >= 4 && daysSincePeak >= 3 && px <= (+p.high_water_price || Infinity);
      let dmTxt = daysHeld > 3 && p.high_water_price
        ? `Day ${daysHeld} (Peak $${(+p.high_water_price).toFixed(2)})`
        : `Day ${daysHeld}/3 (${p.entry_date})`;
      if (showFailedLaunch) {
        dmTxt = `<b style="color:#f59e0b">Day ${daysHeld}/3 · Dead-Money Flagged</b>`;
      } else if (showMomentumStall) {
        dmTxt = `<b style="color:#f59e0b">Day ${daysHeld} (Peak ${daysSincePeak}d ago) · Momentum Stall</b>`;
      }
      rows.push([(showFailedLaunch || showMomentumStall) ? '⚠️ Hold Timer' : '📅 Hold Timer', dmTxt]);
    }
  } else {
    rows.push([inHours ? '✅ Session Window' : '⏳ Session Window', inHours ? 'Active (15:45–22:10 CET)' : 'Opens 15:45 CET']);
    if (p.dip_zone_min && p.dip_zone_max) {
      const inDipNow = inHours && px >= p.dip_zone_min && px <= p.dip_zone_max;
      const s1 = Boolean(p.dip_zone_touched);
      rows.push([
        `${s1 ? '✅' : '⏳'} 1. Dip Zone ($${p.dip_zone_min}–${p.dip_zone_max})`,
        s1 ? 'Confirmed by 15m bar' : (inDipNow ? 'In zone — awaiting 15m bar' : `${pct(p.dip_zone_max)}% away`),
      ]);
      if (p.dip_confirm_15m_close_above) {
        const s2 = s1 && px >= p.dip_confirm_15m_close_above;
        rows.push([
          `${s2 ? '✅' : '⏳'} 2. Dip Confirm (>$${p.dip_confirm_15m_close_above})`,
          s2 ? 'Holding above confirm!' : (s1 ? `+${pct(p.dip_confirm_15m_close_above)}% needed` : 'Waiting for Step 1'),
        ]);
      }
    }
    if (p.vol_ok !== undefined && p.vol_ok !== null) {
      rows.push([p.vol_ok ? '✅ 15m Volume' : '⏳ 15m Volume', p.vol_ok ? 'In range (≥ 1.15x)' : 'Low (< 1.15x)']);
    }
    if (effStop) rows.push([px > effStop ? '✅ Stop Floor' : '❌ Below Stop Floor', `${pct(effStop)}% ($${effStop})`]);
  }

  const lblL = effStop ? `Stop $${effStop}` : `$${lo.toFixed(1)}`;
  const lblR = held > 0 ? (nextGoalLbl || 'Trail Active') : (p.dip_confirm_15m_close_above ? `Confirm $${p.dip_confirm_15m_close_above}` : `$${hi.toFixed(1)}`);

  return `<div class="qbox"><div class="qtop"><div><span class="qpx">$${px.toFixed(2)}</span> <b style="color:${q.dp >= 0 ? '#22c55e' : '#ef4444'}">${q.dp >= 0 ? '+' : ''}${q.dp}%</b></div><small>${q.src}</small></div>` +
    `<div class="bar">${dipBar}${stopTick}${rightTick}<div class="bar-pin" style="left:${pinPct}%"></div></div>` +
    `<div class="bar-lbl"><span>${lblL}</span><span></span><span>${lblR}</span></div>` +
    `<div class="chk">${rows.map(r => `<div class="chk-r"><span>${r[0]}</span><small>${r[1]}</small></div>`).join('')}</div></div>`;
}
