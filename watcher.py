import json, os, pytz, requests, sys, yfinance as yf
from datetime import datetime
PLAYBOOK_FILE, CPH_TZ = "playbook.json", pytz.timezone("Europe/Copenhagen")
NTFY_HOST, TD_HOST = "ntfy" + ".sh", "api" + ".twelvedata.com"
TD_KEY = os.environ.get("TWELVEDATA_API_KEY", "").strip()

def load_playbook():
    with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f: return json.load(f)

def save_playbook(data):
    with open(PLAYBOOK_FILE, "w", encoding="utf-8") as f: json.dump(data, f, indent=2)

def send_ntfy(topic, title, message, priority="high", tags="chart_with_upwards_trend"):
    if topic and "YOUR_SECRET" not in topic:
        requests.post(f"https://{NTFY_HOST}/{topic}", data=message.encode("utf-8"), headers={"Title": title, "Priority": priority, "Tags": tags}, timeout=10)

def calc_fractional_order(tranche_budget, price, account):
    if tranche_budget <= 0 or price <= 0: return 0.0, 0.0, 0.0
    cap, used, fx = float(account.get("monthly_free_cap_dkk", 20000.0)), float(account.get("monthly_volume_dkk", 0.0)), float(account.get("usd_dkk_rate", 6.95))
    odkk = tranche_budget * fx
    est_fee = 0.0 if (used + odkk <= cap) else round((max(0.0, (used + odkk) - max(cap, used)) * float(account.get("over_cap_fee_pct", 0.0003))) / fx, 2)
    usable = max(0.0, tranche_budget - est_fee)
    return round(usable, 2), round(usable / price, 4), est_fee

def get_bar_td(ticker):
    if not TD_KEY: return None
    try:
        vals = requests.get(f"https://{TD_HOST}/time_series", params={"symbol": ticker, "interval": "15min", "outputsize": 6, "apikey": TD_KEY}, timeout=10).json().get("values")
        if vals and len(vals) >= 2:
            b = vals[1]
            recent_lows = [float(x["low"]) for x in vals[1:5]]
            return {"time": b["datetime"], "low": float(b["low"]), "close": float(b["close"]), "live": float(vals[0]["close"]), "recent_lows": recent_lows, "source": "TwelveData"}
    except Exception: pass
    return None

def get_bar_yf(ticker):
    try:
        df = yf.download(ticker, period="2d", interval="15m", progress=False)
        if not df.empty and len(df) >= 2:
            b = df.iloc[-2]
            low_col = df["Low"].iloc[:, 0] if hasattr(df["Low"], "ndim") and df["Low"].ndim > 1 else df["Low"]
            close_col = df["Close"].iloc[:, 0] if hasattr(df["Close"], "ndim") and df["Close"].ndim > 1 else df["Close"]
            recent_lows = [float(x) for x in low_col.iloc[-5:-1]]
            return {"time": str(df.index[-2]), "low": float(low_col.iloc[-2]), "close": float(close_col.iloc[-2]), "live": float(close_col.iloc[-1]), "recent_lows": recent_lows, "source": "yfinance"}
    except Exception: pass
    return None

def get_last_completed_15m_bar(ticker):
    return get_bar_td(ticker) or get_bar_yf(ticker)

def maybe_send_eod_recap(pb, now_cph):
    today_s = now_cph.strftime("%Y-%m-%d")
    if now_cph.weekday() >= 5 or not (1325 <= now_cph.hour * 60 + now_cph.minute <= 1355): return False
    if pb["account"].get("last_eod_date") == today_s: return False
    lines = []
    for sym, pos in pb["positions"].items():
        try:
            h = yf.Ticker(sym).history(period="2d")
            if len(h) >= 2:
                prev_c, last_c = float(h["Close"].iloc[-2]), float(h["Close"].iloc[-1])
                pos["last_price"], pos["prev_close"], pos["price_updated_at"] = round(last_c, 2), round(prev_c, 2), now_cph.strftime("%H:%M CET")
                chg = ((last_c - prev_c) / prev_c) * 100
                st_txt = f"held {pos['shares_held']:.4f} sh (stop ${pos.get('stop_15m_below')})" if float(pos["shares_held"]) > 0 else pos["mode"]
                lines.append(f"{sym}: ${last_c:.2f} ({chg:+.2f}%) | {st_txt}")
        except Exception: pass
    if lines:
        send_ntfy(pb["ntfy"]["topic"], f"US Closing Bell ({today_s})", "\n".join(lines), priority="low", tags="checkered_flag")
        pb["account"]["last_eod_date"] = today_s
        return True
    return False

def evaluate_ticker(ticker, pos, account, ntfy_cfg):
    now_cph = datetime.now(CPH_TZ)
    if now_cph.weekday() >= 5 or not (930 <= now_cph.hour * 60 + now_cph.minute <= 1330): return False
    bar = get_last_completed_15m_bar(ticker)
    if not bar: return False
    changed = False
    new_px = round(bar.get("live") or bar["close"], 2)
    if pos.get("last_price") != new_px:
        pos["last_price"] = new_px
        pos["price_updated_at"] = now_cph.strftime("%H:%M CET")
        changed = True
    if bar["time"] == pos.get("last_alert_bar"): return changed

    close_p, low_p, src = bar["close"], bar["low"], bar["source"]
    tranche = float(pos.get("tranche_budget") or account.get("tranche_budget_usd") or round(float(account.get("cash_usd", 0)) / 6, 2))
    avail_cash = max(0.0, float(account.get("cash_usd", 0)) - 1.0)
    tranche = min(tranche, round(avail_cash, 2))
    mode, topic = pos["mode"], ntfy_cfg.get("topic", "")
    title, body, priority, tags = None, None, "high", "bell"

    if mode == "NO_TRADE_EVENT_HOLD":
        return changed
    elif mode == "ACTIVE_WATCH":
        d_min, d_max, d_conf, bo_conf, stop_p = pos.get("dip_zone_min"), pos.get("dip_zone_max"), pos.get("dip_confirm_15m_close_above"), pos.get("breakout_15m_close_above"), pos.get("stop_15m_below")
        if stop_p and close_p <= float(stop_p):
            if pos.get("dip_zone_touched"):
                pos["dip_zone_touched"] = False
                changed = True
            return changed
        if d_min and d_max:
            touched_now = any(float(d_min) <= l <= float(d_max) for l in bar.get("recent_lows", [low_p]))
            if touched_now and not pos.get("dip_zone_touched"):
                pos["dip_zone_touched"] = True
                changed = True
        if now_cph.hour * 60 + now_cph.minute < 960: return changed
        if d_min and d_max and d_conf and low_p >= (float(d_min) * 0.975):
            if (pos.get("dip_zone_touched") or (float(d_min) <= low_p <= float(d_max))) and close_p >= float(d_conf):
                usd_amt, shares, fee = calc_fractional_order(tranche, close_p, account)
                title = f"BUY {ticker} Tranche 1 (Dip Hold)"
                body = f"[{src}] Dip zone held & 15m close ${close_p:.2f} (>= ${float(d_conf):.2f}).\nPluto Order: Buy ${usd_amt:.2f} (~{shares:.4f} sh, fee ${fee:.2f}).\nAI Stop: 15m close <= ${pos.get('stop_15m_below'):.2f}"
                tags = "white_check_mark"
                pos["dip_zone_touched"] = False
        if not title and bo_conf and close_p >= float(bo_conf):
            usd_amt, shares, fee = calc_fractional_order(tranche, close_p, account)
            bo_stop = pos.get("breakout_stop_15m_below") or pos.get("stop_15m_below")
            if bo_stop: pos["stop_15m_below"] = bo_stop
            title = f"BUY {ticker} Tranche 1 (Breakout)"
            body = f"[{src}] 15m close ${close_p:.2f} (>= ${float(bo_conf):.2f}).\nPluto Order: Buy ${usd_amt:.2f} (~{shares:.4f} sh, fee ${fee:.2f}).\nAI Breakout Stop: 15m close <= ${bo_stop:.2f}"
            tags = "rocket"
            pos["dip_zone_touched"] = False
    elif mode == "HOLD_PROTECT" and float(pos["shares_held"]) > 0:
        stop_p, target_p, bo_conf, held, gav = pos.get("stop_15m_below"), pos.get("profit_target"), pos.get("breakout_15m_close_above"), float(pos["shares_held"]), float(pos["blended_gav"])
        be_stop = round(gav * 1.001, 2)
        if stop_p and close_p <= float(stop_p):
            title, body, priority, tags = f"SELL ALL {ticker} (Stop Triggered)", f"[{src}] 15m close ${close_p:.2f} (<= ${float(stop_p):.2f}).\nPluto Order: Sell 100% ({held:.4f} sh, GAV: ${gav:.2f}).", "urgent", "rotating_light"
        elif target_p and close_p >= float(target_p):
            t_sh = round(held * 0.5, 4)
            title, body, tags = f"Profit Target Hit: {ticker} (${close_p:.2f})", f"[{src}] 15m close >= ${float(target_p):.2f}.\nPluto Option: Trim 50% (~${round(t_sh * close_p, 2):.2f} / {t_sh:.4f} sh) above ${gav:.2f} GAV.", "moneybag"
        elif gav > 0 and close_p >= round(gav * 1.03, 2) and (not stop_p or float(stop_p) < be_stop):
            pos["stop_15m_below"] = be_stop
            title, body, priority, tags = f"Breakeven Stop Locked: {ticker}", f"[{src}] {ticker} reached ${close_p:.2f} (+3% above ${gav:.2f} GAV).\nAuto-raised 15m Stop to breakeven: ${be_stop:.2f}.", "default", "shield"
        elif int(pos["tranches_filled"]) == 1 and bo_conf and close_p >= float(bo_conf) and (gav <= 0 or close_p >= round(gav * 1.015, 2)):
            usd_amt, shares, fee = calc_fractional_order(tranche, close_p, account)
            bo_stop = pos.get("breakout_stop_15m_below")
            if bo_stop and (not stop_p or float(bo_stop) > float(stop_p)): pos["stop_15m_below"] = bo_stop
            title = f"Deploy {ticker} Tranche 2"
            body = f"[{src}] 15m close ${close_p:.2f} (>= ${float(bo_conf):.2f} & +1.5% above GAV).\nPluto Order: Buy ${usd_amt:.2f} (~{shares:.4f} sh, fee ${fee:.2f}).\nUpdated AI Stop: 15m close <= ${pos.get('stop_15m_below'):.2f}"
            tags = "chart_with_upwards_trend"

    if title and body:
        send_ntfy(topic, title, body, priority=priority, tags=tags)
        pos["last_alert_bar"] = bar["time"]
        return True
    return changed

if __name__ == "__main__":
    pb, now_cph = load_playbook(), datetime.now(CPH_TZ)
    if "--test" in sys.argv:
        s = get_last_completed_15m_bar("NVDA")
        send_ntfy(pb["ntfy"]["topic"], "Pluto Co-Pilot Feed Verified!", f"Active 15m feed: {s['source'] + ' ($' + str(s['close']) + ')' if s else 'No feed'} + +3% breakeven lock + 22:15 recap.", priority="high", tags="white_check_mark")
        sys.exit(0)
    c1 = any([evaluate_ticker(sym, pos_data, pb["account"], pb["ntfy"]) for sym, pos_data in pb["positions"].items()])
    c2 = maybe_send_eod_recap(pb, now_cph)
    if c1 or c2: save_playbook(pb)
