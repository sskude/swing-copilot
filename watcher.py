import json, os, sys
from datetime import datetime
import pytz, requests, yfinance as yf

PLAYBOOK_FILE = "playbook.json"
CPH_TZ = pytz.timezone("Europe/Copenhagen")
NTFY_HOST = "ntfy" + ".sh"
TD_HOST = "api" + ".twelvedata.com"
TD_KEY = os.environ.get("TWELVEDATA_API_KEY", "").strip()


def load_playbook():
    with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_playbook(data):
    with open(PLAYBOOK_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def send_ntfy(topic, title, message, priority="high", tags="chart_with_upwards_trend"):
    if not topic or "YOUR_SECRET" in topic:
        return
    requests.post(
        f"https://{NTFY_HOST}/{topic}",
        data=message.encode("utf-8"),
        headers={"Title": title, "Priority": priority, "Tags": tags},
        timeout=10,
    )


def calc_fractional_order(tranche_budget, price, account):
    if tranche_budget <= 0 or price <= 0:
        return 0.0, 0.0, 0.0
    cap_dkk = float(account.get("monthly_free_cap_dkk", 20000.0))
    used_dkk = float(account.get("monthly_volume_dkk", 0.0))
    fx = float(account.get("usd_dkk_rate", 6.95))
    order_dkk = tranche_budget * fx
    if used_dkk + order_dkk <= cap_dkk:
        est_fee = 0.0
    else:
        taxable_dkk = max(0.0, (used_dkk + order_dkk) - max(cap_dkk, used_dkk))
        est_fee = round((taxable_dkk * float(account.get("over_cap_fee_pct", 0.0003))) / fx, 2)
    usable_usd = max(0.0, tranche_budget - est_fee)
    return round(usable_usd, 2), round(usable_usd / price, 4), est_fee


def get_bar_twelvedata(ticker):
    if not TD_KEY:
        return None
    try:
        r = requests.get(
            f"https://{TD_HOST}/time_series",
            params={"symbol": ticker, "interval": "15min", "outputsize": 3, "apikey": TD_KEY},
            timeout=10,
        )
        data = r.json()
        vals = data.get("values")
        if not vals or len(vals) < 2:
            return None
        # vals[0] is current forming bar; vals[1] is last completed 15m bar
        bar = vals[1]
        return {
            "time": bar["datetime"],
            "low": float(bar["low"]),
            "close": float(bar["close"]),
            "source": "TwelveData",
        }
    except Exception:
        return None


def get_bar_yfinance(ticker):
    try:
        df = yf.download(ticker, period="2d", interval="15m", progress=False)
        if df.empty or len(df) < 2:
            return None
        bar = df.iloc[-2]
        return {
            "time": str(df.index[-2]),
            "low": float(bar["Low"].iloc[0]) if hasattr(bar["Low"], "iloc") else float(bar["Low"]),
            "close": float(bar["Close"].iloc[0]) if hasattr(bar["Close"], "iloc") else float(bar["Close"]),
            "source": "yfinance",
        }
    except Exception:
        return None


def get_last_completed_15m_bar(ticker):
    return get_bar_twelvedata(ticker) or get_bar_yfinance(ticker)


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

    close_p, low_p, src = bar["close"], bar["low"], bar["source"]
    tranche_budget = float(pos.get("tranche_budget") or account.get("tranche_budget_usd", 672.50))
    mode = pos["mode"]
    topic = ntfy_cfg.get("topic", "")
    title, body, priority, tags = None, None, "high", "bell"

    if mode == "NO_TRADE_EVENT_HOLD":
        for wz in pos.get("watch_zones", []):
            if abs(close_p - wz) / wz <= 0.005:
                title = f"{ticker} Info Ping (${close_p:.2f})"
                body = f"[{src}] Near watch zone ${wz:.2f}.\nStatus: NO TRADE ({pos['reason']})"
                priority, tags = "default", "eyes"
                break

    elif mode == "ACTIVE_WATCH":
        if minutes < 960:
            return False
        dip_min, dip_max = pos.get("dip_zone_min"), pos.get("dip_zone_max")
        dip_confirm = pos.get("dip_confirm_15m_close_above")
        bo_confirm = pos.get("breakout_15m_close_above")

        if dip_min and dip_max and dip_confirm:
            if dip_min <= low_p <= dip_max and close_p >= dip_confirm:
                usd_amt, shares, fee = calc_fractional_order(tranche_budget, close_p, account)
                active_stop = pos.get("stop_15m_below")
                title = f"BUY {ticker} Tranche 1 (Dip Hold)"
                body = (
                    f"[{src}] 15m bar dipped to ${low_p:.2f} and closed at ${close_p:.2f} (>= ${dip_confirm:.2f}).\n"
                    f"Pluto Order: Buy ${usd_amt:.2f} (~{shares:.4f} shares, fee ${fee:.2f}).\n"
                    f"AI Stop: 15m close <= ${active_stop:.2f}"
                )
                tags = "white_check_mark"

        if not title and bo_confirm and close_p >= bo_confirm:
            usd_amt, shares, fee = calc_fractional_order(tranche_budget, close_p, account)
            bo_stop = pos.get("breakout_stop_15m_below") or pos.get("stop_15m_below")
            if bo_stop:
                pos["stop_15m_below"] = bo_stop
            title = f"BUY {ticker} Tranche 1 (Breakout)"
            body = (
                f"[{src}] 15m bar closed at ${close_p:.2f} (>= ${bo_confirm:.2f}).\n"
                f"Pluto Order: Buy ${usd_amt:.2f} (~{shares:.4f} shares, fee ${fee:.2f}).\n"
                f"AI Breakout Stop: 15m close <= ${bo_stop:.2f}"
            )
            tags = "rocket"

    elif mode == "HOLD_PROTECT" and float(pos["shares_held"]) > 0:
        stop_p, target_p = pos.get("stop_15m_below"), pos.get("profit_target")
        bo_confirm = pos.get("breakout_15m_close_above")
        held = float(pos["shares_held"])

        if stop_p and close_p <= stop_p:
            title = f"SELL ALL {ticker} (Stop Triggered)"
            body = (
                f"[{src}] 15m bar closed at ${close_p:.2f} (<= ${stop_p:.2f}).\n"
                f"Pluto Order: Sell 100% ({held:.4f} shares, GAV: ${pos['blended_gav']:.2f})."
            )
            priority, tags = "urgent", "rotating_light"
        elif target_p and close_p >= target_p:
            trim_shares = round(held * 0.5, 4)
            trim_usd = round(trim_shares * close_p, 2)
            title = f"Profit Target Hit: {ticker} (${close_p:.2f})"
            body = (
                f"[{src}] 15m bar closed >= ${target_p:.2f}.\n"
                f"Pluto Option: Trim 50% (~${trim_usd:.2f} / {trim_shares:.4f} shares) above ${pos['blended_gav']:.2f} GAV."
            )
            tags = "moneybag"
        elif int(pos["tranches_filled"]) == 1 and bo_confirm and close_p >= bo_confirm:
            usd_amt, shares, fee = calc_fractional_order(tranche_budget, close_p, account)
            bo_stop = pos.get("breakout_stop_15m_below")
            if bo_stop and (not stop_p or float(bo_stop) > float(stop_p)):
                pos["stop_15m_below"] = bo_stop
            title = f"Deploy {ticker} Tranche 2"
            body = (
                f"[{src}] 15m bar closed at ${close_p:.2f} (>= ${bo_confirm:.2f}).\n"
                f"Pluto Order: Buy ${usd_amt:.2f} (~{shares:.4f} shares, fee ${fee:.2f}).\n"
                f"Updated AI Stop: 15m close <= ${pos.get('stop_15m_below'):.2f}"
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
        sample = get_last_completed_15m_bar("NVDA")
        src_info = f"{sample['source']} (${sample['close']:.2f})" if sample else "No feed"
        send_ntfy(
            pb["ntfy"]["topic"],
            "Pluto Co-Pilot Feed Verified!",
            f"Active 15m data feed: {src_info} (with yfinance fallback).",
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
