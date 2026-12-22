import { state, g, say, getStore, getCreds, syncFlatBudgets, WORKFLOW_FILE } from './state.js';

const apiBase = () => 'https://' + ['api', 'github', 'com'].join('.') + '/repos/';
const fhBase = () => 'https://' + ['finnhub', 'io'].join('.') + '/api/v1/quote';

export async function fetchFx(onUpdate) {
  const td = getStore('td', '');
  if (td) {
    try {
      const tdFxUrl = 'https://' + ['api', 'twelvedata', 'com'].join('.') + '/price?symbol=USD/DKK&apikey=' + td;
      const r = await fetch(tdFxUrl);
      const d = await r.json();
      if (d && d.price && state.pb?.account) {
        state.pb.account.usd_dkk_rate = +parseFloat(d.price).toFixed(4);
        syncFlatBudgets();
        if (onUpdate) onUpdate();
        return;
      }
    } catch {}
  }
  try {
    const fbUrl = 'https://' + ['api', 'frankfurter', 'dev'].join('.') + '/v1/latest?base=USD&symbols=DKK';
    const r2 = await fetch(fbUrl);
    const d2 = await r2.json();
    if (d2?.rates?.DKK && state.pb?.account) {
      state.pb.account.usd_dkk_rate = +d2.rates.DKK.toFixed(4);
      syncFlatBudgets();
      if (onUpdate) onUpdate();
    }
  } catch {}
}

export async function fetchQuotes(onUpdate) {
  const fh = getStore('fh', '');
  if (!fh || !state.pb) return;
  const ts = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  await Promise.all(Object.keys(state.pb.positions).map(async sym => {
    try {
      const r = await fetch(`${fhBase()}?symbol=${sym}&token=${fh}`);
      const d = await r.json();
      if (d && d.c > 0) {
        state.quotes[sym] = { px: +d.c.toFixed(2), pc: +d.pc.toFixed(2), dp: +(d.dp || 0).toFixed(2), src: 'Live · ' + ts };
      }
    } catch {}
  }));
  if (onUpdate) onUpdate();
}

export async function loadPlaybook(quiet = false, callbacks = {}) {
  const { o, r, t } = getCreds();
  if (!t) return;
  if (!quiet) say('Syncing...', false);
  try {
    const url = `${apiBase()}${o}/${r}/contents/playbook.json?t=${Date.now()}`;
    const res = await fetch(url, { headers: { Authorization: 'Bearer ' + t, Accept: 'application/vnd.github+json' } });
    if (!res.ok) {
      if (res.status === 401) g('cfg').style.display = 'block';
      return say('Error ' + res.status, true);
    }
    const d = await res.json();
    state.sha = d.sha;
    state.pb = JSON.parse(decodeURIComponent(escape(atob(d.content.replace(/\n/g, '')))));
    const ts = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    if (!quiet) say('Synced ' + ts, false);
    await fetchFx(callbacks.onRender);
    if (callbacks.onRender) callbacks.onRender();
    fetchQuotes(callbacks.onQuoteUpdate);
  } catch {
    if (!quiet) say('Sync failed', true);
  }
}

export async function commitPlaybook(msg, onRender) {
  const { o, r, t } = getCreds();
  say('Saving to GitHub...', false);
  const content = btoa(unescape(encodeURIComponent(JSON.stringify(state.pb, null, 2) + '\n')));
  const url = `${apiBase()}${o}/${r}/contents/playbook.json`;
  const res = await fetch(url, {
    method: 'PUT',
    headers: { Authorization: 'Bearer ' + t, Accept: 'application/vnd.github+json', 'Content-Type': 'application/json' },
    body: JSON.stringify({ message: msg, content, sha: state.sha }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return say(`Save failed (${res.status}: ${err.message || 'Check R/W permission'})`, true);
  }
  state.sha = (await res.json()).content.sha;
  if (onRender) onRender();
  say('Committed to playbook.json!', false);
}

export function pollForLevels(sym, prevSha, callbacks, attempts = 0) {
  if (attempts >= 15) return say('Still running — tap ↻ soon', false);
  setTimeout(async () => {
    await loadPlaybook(true, callbacks);
    if (state.sha !== prevSha) {
      say(sym ? `${sym} ready!` : 'All tickers ready!', false);
    } else {
      pollForLevels(sym, prevSha, callbacks, attempts + 1);
    }
  }, 5000);
}

export async function triggerScreener(callbacks) {
  const { o, r, t } = getCreds(), prevSha = state.sha;
  const url = `${apiBase()}${o}/${r}/actions/workflows/screener.yml/dispatches`;
  const res = await fetch(url, {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + t, Accept: 'application/vnd.github+json', 'Content-Type': 'application/json' },
    body: JSON.stringify({ ref: 'main', inputs: { force: 'true' } }),
  });
  if (res.ok) {
    say('Running 503-stock Screener (auto-refreshing)...', false);
    pollForLevels('', prevSha, callbacks);
  } else {
    const err = await res.json().catch(() => ({}));
    say(`Screener failed (${res.status}: ${err.message || 'Check Actions R/W scope'})`, true);
  }
}

export async function triggerStrategist(sym = '', callbacks) {
  const { o, r, t } = getCreds(), prevSha = state.sha;
  const url = `${apiBase()}${o}/${r}/actions/workflows/${WORKFLOW_FILE}/dispatches`;
  const res = await fetch(url, {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + t, Accept: 'application/vnd.github+json', 'Content-Type': 'application/json' },
    body: JSON.stringify({ ref: 'main', inputs: { ticker: sym, force: 'true' } }),
  });
  if (res.ok) {
    say((sym ? `Running AI Strategist for ${sym}` : 'Running AI Strategist for all tickers') + ' (auto-refreshing)...', false);
    pollForLevels(sym, prevSha, callbacks);
  } else {
    const err = await res.json().catch(() => ({}));
    say(`Workflow failed (${res.status}: ${err.message || 'Check Actions R/W scope & WORKFLOW_FILE'})`, true);
  }
}
