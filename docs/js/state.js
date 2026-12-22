export const WORKFLOW_FILE = 'strategist.yml';
export const g = id => document.getElementById(id);

export const state = {
  pb: null,
  sha: null,
  mem: {},
  quotes: {},
  curTab: 'play',
  selTk: '',
  curAct: 'BUY',
};

let msgTmr;
export function say(txt, err = false) {
  const m = g('msg');
  if (!m) return;
  clearTimeout(msgTmr);
  m.style.background = err ? '#ef4444' : '#22c55e';
  m.style.color = err ? '#fff' : '#052e16';
  m.textContent = txt;
  m.style.opacity = '1';
  msgTmr = setTimeout(() => { m.style.opacity = '0'; }, err ? 6000 : 2500);
}

export function getStore(k, def = '') {
  try { return localStorage.getItem(k) || state.mem[k] || def; }
  catch { return state.mem[k] || def; }
}

export function setStore(k, v) {
  state.mem[k] = v;
  try { localStorage.setItem(k, v); } catch {}
}

export const getCreds = () => ({
  o: getStore('o', '') || g('o').value.trim() || 'sskude',
  r: getStore('r', '') || g('r').value.trim() || 'swing-copilot',
  t: getStore('t', '') || g('t').value.trim(),
});

export function syncFlatBudgets() {
  const pb = state.pb;
  if (!pb) return;
  const a = pb.account, fx = a.usd_dkk_rate || 6.8853, pos = Object.values(pb.positions);
  const usdBal = a.cash_usd_bal != null ? a.cash_usd_bal : (a.cash_usd || 0);
  const dkkBal = a.cash_dkk_bal != null ? a.cash_dkk_bal : 0;
  const cash = +(usdBal + dkkBal / fx).toFixed(2);
  a.cash_usd = cash;

  const totShares = pos.reduce((s, p) => s + (+p.shares_held || 0), 0);
  if (totShares === 0 && pos.length > 0) {
    const maxTr = a.max_tranches || 1;
    a.total_budget_usd = cash;
    a.per_stock_budget_usd = +(cash / pos.length).toFixed(2);
    a.tranche_budget_usd = +(cash / (pos.length * maxTr)).toFixed(2);
    pos.forEach(p => { p.tranche_budget = a.tranche_budget_usd; });
  }
}

export function getEffectiveStop(p) {
  const saved = +p.stop_15m_below || 0;
  if ((+p.shares_held || 0) <= 0 || !p.reason) return saved || null;
  const m = p.reason.match(/(?:stop|trail(?:ing)?)(?:\s+\w+){0,2}\s+(?:ratcheted|raised|moved|set|at|to)\s+(?:to\s+)?\$?(\d+(?:\.\d+)?)/i);
  const stated = m ? +m[1] : 0;
  const best = Math.max(saved, stated);
  return best > 0 ? +best.toFixed(2) : null;
}

export function countTradingDays(entryStr) {
  if (!entryStr) return 0;
  const start = new Date(entryStr + 'T00:00:00');
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  let days = 0, cur = new Date(start);
  while (cur < today) {
    cur.setDate(cur.getDate() + 1);
    const wd = cur.getDay();
    if (wd >= 1 && wd <= 5) days++;
  }
  return days;
}
