import sys
from datetime import datetime, timedelta
import yfinance as yf

from copilot.config import CPH_TZ, MAX_SLOTS, NY_TZ
from copilot.indicators import score_pullback_df
from copilot.notify import send_ntfy
from copilot.storage import load_playbook, make_watch_position, save_playbook, sync_tranche_budgets
from copilot.universe import get_dynamic_universe, has_upcoming_earnings
from copilot.exchange_calendars import get_nyse_session

def scan_universe_batch(universe, exclude_syms):
    syms = [s for s in universe if s not in exclude_syms]
    if not syms:
        return []
    data = yf.download(syms, period="4mo", interval="1d", group_by="ticker", progress=False, threads=True)
    candidates = []
    for sym in syms:
        try:
            df = data[sym].dropna() if len(syms) > 1 else data.dropna()
            res = score_pullback_df(sym, df)
            if res:
                candidates.append(res)
        except Exception:
            continue
    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates

def run_screener(target_slots=MAX_SLOTS, force=False, dry_run=False):
    now_cph = datetime.now(CPH_TZ)
    now_ny = datetime.now(NY_TZ)
    is_open, _, _ = get_nyse_session(now_ny)
    if not force and not dry_run and not is_open:
        return

    pb = load_playbook()
    positions = pb.get("positions", {})
    held_syms = [s for s, p in positions.items() if float(p.get("shares_held", 0) or 0) > 0]
    empty_syms = [s for s in positions.keys() if s not in held_syms]

    if not dry_run and not empty_syms and len(positions) >= target_slots:
        print("All slots currently held; skipping screener rotation.")
        return

    universe = get_dynamic_universe()
    print(f"Scanning {len(universe)} tickers...")
    ranked = scan_universe_batch(universe, exclude_syms=held_syms)

    d0 = now_cph.strftime("%Y-%m-%d")
    d_fut = (now_cph + timedelta(days=6)).strftime("%Y-%m-%d")
    slots_to_fill = max(1 if dry_run else 0, target_slots - len(held_syms))

    chosen = []
    for c in ranked:
        if not has_upcoming_earnings(c["symbol"], d0, d_fut):
            chosen.append(c)
        if len(chosen) >= (5 if dry_run else slots_to_fill):
            break

    if dry_run:
        print("Top 5 Qualifying Pullbacks (Dry Run):")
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
    )
