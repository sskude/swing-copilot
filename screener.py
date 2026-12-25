import sys
from datetime import datetime, timedelta
import pandas as pd
import yfinance as yf

from copilot.config import CPH_TZ, MAX_SLOTS, NY_TZ
from copilot.indicators import score_pullback_df
from copilot.notify import send_ntfy
from copilot.storage import load_playbook, make_watch_position, save_playbook, sync_tranche_budgets
from copilot.universe import get_dynamic_universe, has_upcoming_earnings
from copilot.exchange_calendars import get_nyse_session

CORR_LOOKBACK_DAYS = 60
STRICT_CORR_CAP = 0.65
RELAXED_CORR_CAP = 0.80

def _extract_ticker_df(data, sym):
    if isinstance(data.columns, pd.MultiIndex):
        if sym not in data.columns.get_level_values(0):
            return pd.DataFrame()
        return data[sym].dropna(how="all")
    return data.dropna(how="all")

def scan_universe_batch(universe, held_syms):
    held_set = set(held_syms)
    all_syms = list(dict.fromkeys(list(universe) + list(held_syms)))
    if not all_syms:
        return [], pd.DataFrame()
    data = yf.download(all_syms, period="4mo", interval="1d", group_by="ticker", progress=False, threads=True)
    if data is None or data.empty:
        return [], pd.DataFrame()
    candidates = []
    close_series = {}
    for sym in all_syms:
        try:
            df = _extract_ticker_df(data, sym).dropna()
            if df.empty or "Close" not in df.columns:
                continue
            close_series[sym] = df["Close"]
            if sym not in held_set:
                res = score_pullback_df(sym, df)
                if res:
                    candidates.append(res)
        except Exception:
            continue
    candidates.sort(key=lambda x: x["score"], reverse=True)
    returns_df = (
        pd.DataFrame(close_series)
        .tail(CORR_LOOKBACK_DAYS + 1)
        .pct_change(fill_method=None)
        .dropna(how="all")
    )
    return candidates, returns_df

def is_diversified(sym, existing_syms, returns_df, max_corr):
    if not existing_syms or sym not in returns_df.columns:
        return True
    s_ret = returns_df[sym]
    for other in existing_syms:
        if other not in returns_df.columns:
            continue
        corr = s_ret.corr(returns_df[other])
        if pd.notna(corr) and corr > max_corr:
            return False
    return True

def select_diversified_candidates(ranked, held_syms, returns_df, target_count, d0, d_fut):
    chosen = []
    chosen_syms = set()
    earnings_cache = {}

    def _earnings_clear(sym):
        if sym not in earnings_cache:
            earnings_cache[sym] = not has_upcoming_earnings(sym, d0, d_fut)
        return earnings_cache[sym]

    for corr_cap in (STRICT_CORR_CAP, RELAXED_CORR_CAP):
        for c in ranked:
            sym = c["symbol"]
            if sym in chosen_syms:
                continue
            active_pool = list(held_syms) + [x["symbol"] for x in chosen]
            if not is_diversified(sym, active_pool, returns_df, corr_cap):
                continue
            if not _earnings_clear(sym):
                continue
            chosen.append(c)
            chosen_syms.add(sym)
            if len(chosen) >= target_count:
                return chosen
    return chosen

def run_screener(target_slots=MAX_SLOTS, force=False, dry_run=False, ignore_holiday=False):
    now_cph = datetime.now(CPH_TZ)
    now_ny = datetime.now(NY_TZ)
    is_open, _, _ = get_nyse_session(now_ny)
    if not is_open and not dry_run and not ignore_holiday:
        print(f"NYSE closed on {now_ny.strftime('%Y-%m-%d')}; skipping screener.")
        return
    pb = load_playbook()
    positions = pb.get("positions", {})
    held_syms = [s for s, p in positions.items() if float(p.get("shares_held", 0) or 0) > 0]
    empty_syms = [s for s in positions.keys() if s not in held_syms]
    if not force and not dry_run and not empty_syms and len(positions) >= target_slots:
        print("All slots currently held; skipping screener rotation.")
        return
    universe = get_dynamic_universe()
    print(f"Scanning {len(universe)} tickers...")
    ranked, returns_df = scan_universe_batch(universe, held_syms=held_syms)
    d0 = now_cph.strftime("%Y-%m-%d")
    d_fut = (now_cph + timedelta(days=6)).strftime("%Y-%m-%d")
    slots_to_fill = max(1 if dry_run else 0, target_slots - len(held_syms))
    target_count = 5 if dry_run else slots_to_fill
    chosen = select_diversified_candidates(ranked, held_syms, returns_df, target_count, d0, d_fut)
    if dry_run:
        print("Top 5 Qualifying Diversified Pullbacks (Dry Run):")
        for c in chosen:
            print(" ", c)
        return
    if not chosen:
        print("No qualifying pullback candidates found today.")
        return
    new_empty_syms = [c["symbol"] for c in chosen]
    if set(new_empty_syms) == set(empty_syms):
        print("Watchlist already holds top candidates:", new_empty_syms)
        return
    dropped_syms = [s for s in empty_syms if s not in new_empty_syms]
    for old_s in dropped_syms:
        positions.pop(old_s, None)
    acc = pb["account"]
    tranche_usd = float(acc.get("tranche_budget_usd", 700.0))
    fx = float(acc.get("usd_dkk_rate", 6.95))
    for c in chosen:
        sym = c["symbol"]
        if sym not in positions:
            positions[sym] = make_watch_position(c, tranche_usd)
    tranche_usd = sync_tranche_budgets(pb)
    save_playbook(pb)
    lines = [
        f"🔍 {c['symbol']} (${c['price']:.2f}) · Score {c['score']} · RSI {c['rsi14']} · {c['dist_ema20_pct']:+.1f}% vs 20EMA · ATR {c['atr_pct']}%"
        for c in chosen
    ]
    dropped_line = f"\nDropped: {', '.join(dropped_syms)}" if dropped_syms else ""
    footer = f"\n────────────────────\nTarget Allocation: ${tranche_usd:.2f} ({tranche_usd * fx:,.0f} DKK)/slot{dropped_line}"
    print("Rotated empty watchlist slots to:", new_empty_syms)
    send_ntfy(
        pb["ntfy"]["topic"],
        f"Watchlist Rotation ({now_cph.strftime('%a %d %b')}) · {len(chosen)} New",
        "\n".join(lines) + footer,
    )

if __name__ == "__main__":
    run_screener(
        target_slots=MAX_SLOTS,
        force="--force" in sys.argv,
        dry_run="--dry-run" in sys.argv,
        ignore_holiday="--ignore-holiday" in sys.argv,
    )
