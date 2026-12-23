import json
import re
from copilot.config import PLAYBOOK_FILE, MAX_SLOTS

def load_playbook():
    with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_playbook(data):
    with open(PLAYBOOK_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

def sync_tranche_budgets(pb):
    acc, positions = pb["account"], pb["positions"]
    total_shares = sum(float(p.get("shares_held", 0) or 0) for p in positions.values())
    if total_shares == 0:
        n_tickers = len(positions) or MAX_SLOTS
        max_tr = acc.get("max_tranches", 1)
        cash = float(acc["cash_usd"])
        acc["total_budget_usd"] = round(cash, 2)
        acc["per_stock_budget_usd"] = round(cash / n_tickers, 2)
        acc["tranche_budget_usd"] = round(cash / (n_tickers * max_tr), 2)
        for p in positions.values():
            p["tranche_budget"] = acc["tranche_budget_usd"]
    return acc["tranche_budget_usd"]

def sync_stated_stops(data):
    for _, pos in data.get("positions", {}).items():
        if pos.get("mode") == "HOLD_PROTECT" and float(pos.get("shares_held", 0) or 0) > 0:
            m = re.search(
                r"(?:stop|trail(?:ing)?)\s+(?:ratcheted|raised|moved|set|at|to)\s+(?:to\s+)?\$?(\d+(?:\.\d+)?)",
                pos.get("reason", ""),
                re.IGNORECASE,
            )
            if m:
                stated = round(float(m.group(1)), 2)
                cur_stop = float(pos.get("stop_15m_below") or 0)
                last_px = float(pos.get("last_price") or 0)
                if stated > cur_stop and (last_px <= 0 or stated < last_px):
                    pos["stop_15m_below"] = stated
    return data

def make_watch_position(candidate, tranche_usd):
    return {
        "mode": "ACTIVE_WATCH",
        "shares_held": 0,
        "blended_gav": 0,
        "tranche_budget": tranche_usd,
        "reason": (
            f"Quant pullback candidate (Score {candidate['score']} · "
            f"RSI {candidate['rsi14']} · {candidate['dist_ema20_pct']:+.1f}% vs 20 EMA · "
            f"ATR {candidate['atr_pct']}%). Awaiting AI dip-zone levels."
        ),
        "watch_zones": [],
        "dip_zone_min": None,
        "dip_zone_max": None,
        "dip_confirm_15m_close_above": None,
        "stop_15m_below": None,
        "dip_zone_touched": False,
        "stop_breach_count": 0,
        "dead_money_warned": False,
        "last_alert_bar": "",
    }
