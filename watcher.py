import json
import math
import sys
from datetime import datetime
import pytz
import requests
import yfinance as yf

PLAYBOOK_FILE = "playbook.json"
CPH_TZ = pytz.timezone("Europe/Copenhagen")


def load_playbook():
    with open(PLAYBOOK_FILE, "r") as f:
        return json.load(f)


def save_playbook(data):
    with open(PLAYBOOK_FILE, "w") as f:
        json.dump(data, f, indent=2)


def send_ntfy(topic, title, message, priority="high", tags="chart_with_upwards_trend"):
    if not topic or "YOUR_SECRET" in topic:
        return
    requests.post(
        f"https://ntfy.sh/{topic}",
        data=message.encode("utf-8"),
        headers={"Title": title, "Priority": priority, "Tags": tags},
        timeout=10,
    )


def calc_whole_shares(tranche_budget, price, fee):
    usable = tranche_budget - fee
    if usable <= 0 or price <= 0:
        return 0, 0.0
    shares = math.floor(usable / price)
    total_cost = (shares * price) + fee
    return shares, round(total_cost, 2)


def get_last_completed_15m_bar(ticker):
    df = yf.download(ticker, period="2d", interval="15m", progress=False)
    if df.empty or len(df) < 2:
        return None
    bar = df.iloc[-2]
    bar_time = str(df.index[-2])
    return {
        "time": bar_time,
        "low": float(bar["Low"].iloc[0]) if hasattr(bar["Low"], "iloc") else float(bar["Low"]),
        "close": float(bar["Close"].iloc[0]) if hasattr(bar["Close"], "iloc") else float(bar["Close"]),
    }


def evaluate_ticker(ticker, pos, account, ntfy_cfg):
    now_cph = datetime.now(CPH_TZ)
    if now_cph.weekday() >= 5:
        return False
    minutes = now_cph.hour * 60 + now_cph.minute
    if not (930 <= minutes <= 1330):
        return False

    bar = get_last_completed_15m_bar(ticker)
    if not bar or bar["time"] == pos.get("last_alert_bar"):
        return False

    close_p = bar["close"]
    low_p = bar["low"]
    fee = account["fee_per_trade_usd"]
    tranche_budget = pos["tranche_budget"]
    mode = pos["mode"]
    topic = ntfy_cfg.get("topic", "")

    title, body, priority, tags = None, None, "high", "bell"

    if mode == "NO_TRADE_EVENT_HOLD":
        for wz in pos.get("watch_zones", []):
            if abs(close_p - wz) / wz <= 0.005:
                title = f"{ticker} Info Ping (${close_p:.2f})"
                body = f"Near watch zone ${wz:.2f}.\nStatus: NO TRADE ({pos['reason']})"
                priority = "default"
                tags = "eyes"
                break

    elif mode == "ACTIVE_WATCH":
        if minutes < 960:
            return False

        dip_min = pos.get("dip_zone_min")
        dip_max = pos.get("dip_zone_max")
        dip_confirm = pos.get("dip_confirm_15m_close_above")
        bo_confirm = pos.get("breakout_15m_close_above")

        if dip_min and dip_max and dip_confirm:
            if dip_min <= low_p <= dip_max and close_p >= dip_confirm:
                shares, cost = calc_whole_shares(tranche_budget, close_p, fee)
                title = f"BUY {ticker} Tranche 1 (Dip Hold)"
                body = (
                    f"15m bar dipped to ${low_p:.2f} and closed at ${close_p:.2f} (>= ${dip_confirm:.2f}).\n"
                    f"Nordnet Order: Buy {shares} whole shares (~${cost:.2f} incl. ${fee:.0f} fee).\n"
                    f"Mental Stop: 15m close <= ${pos['stop_15m_below']:.2f}"
                )
                tags = "white_check_mark"

        if not title and bo_confirm and close_p >= bo_confirm:
            shares, cost = calc_whole_shares(tranche_budget, close_p, fee)
            title = f"BUY {ticker} Tranche 1 (Breakout)"
            body = (
                f"15m bar closed at ${close_p:.2f} (>= ${bo_confirm:.2f}).\n"
                f"Nordnet Order: Buy {shares} whole shares (~${cost:.2f} incl. ${fee:.0f} fee).\n"
                f"Mental Stop: 15m close <= ${pos['stop_15m_below']:.2f}"
            )
            tags = "rocket"

    elif mode == "HOLD_PROTECT" and pos["shares_held"] > 0:
        stop_p = pos.get("stop_15m_below")
        target_p = pos.get("profit_target")
        bo_confirm = pos.get("breakout_15m_close_above")

        if stop_p and close_p <= stop_p:
            title = f"SELL ALL {ticker} (Stop Triggered)"
            body = (
                f"15m bar closed at ${close_p:.2f} (<= ${stop_p:.2f}).\n"
                f"Nordnet Order: Sell all {pos['shares_held']} shares (GAV: ${pos['blended_gav']:.2f})."
            )
            priority = "urgent"
            tags = "rotating_light"
        elif target_p and close_p >= target_p:
            trim_shares = max(1, pos["shares_held"] // 2)
            title = f"Profit Target Hit: {ticker} (${close_p:.2f})"
            body = (
                f"15m bar closed >= ${target_p:.2f}.\n"
                f"Nordnet Option: Trim {trim_shares} shares to lock gains above ${pos['blended_gav']:.2f} GAV."
            )
            tags = "moneybag"
        elif pos["tranches_filled"] == 1 and bo_confirm and close_p >= bo_confirm:
            shares, cost = calc_whole_shares(tranche_budget, close_p, fee)
            title = f"Deploy {ticker} Tranche 2"
            body = (
                f"15m bar closed at ${close_p:.2f} (>= ${bo_confirm:.2f}).\n"
                f"Nordnet Order: Buy {shares} whole shares (~${cost:.2f} incl. ${fee:.0f} fee)."
            )
            tags = "chart_with_upwards_trend"

    if title and body:
        send_ntfy(topic, title, body, priority=priority, tags=tags)
        pos["last_alert_bar"] = bar["time"]
        return True
    return False


if __name__ == "__main__":
    pb = load_playbook()
    if "--test" in sys.argv:
        send_ntfy(
            pb["ntfy"]["topic"],
            "Swing Co-Pilot Cloud Connected!",
            "GitHub Actions -> ntfy pipeline is live and ready for Monday 15:30 CET.",
            priority="high",
            tags="white_check_mark",
        )
        sys.exit(0)

    changed = False
    for sym, pos_data in pb["positions"].items():
        if evaluate_ticker(sym, pos_data, pb["account"], pb["ntfy"]):
            changed = True
    if changed:
        save_playbook(pb)
