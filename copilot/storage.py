import json
from copilot.config import PLAYBOOK_FILE


def load_playbook():
    with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_playbook(data):
    with open(PLAYBOOK_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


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
