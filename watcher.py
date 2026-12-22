import json, os, re, requests, sys, yfinance as yf
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

PLAYBOOK_FILE, CPH_TZ, NY_TZ = "playbook.json", ZoneInfo("Europe/Copenhagen"), ZoneInfo("America/New_York")
NTFY_HOST, TD_HOST, TD_KEY = "ntfy.sh", "api" + ".twelvedata.com", os.environ.get("TWELVEDATA_API_KEY", "").strip()

def load_playbook():
    with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f: return json.load(f)

def save_playbook(data):
    with open(PLAYBOOK_FILE, "w", encoding="utf-8") as f: json.dump(data, f, indent=2)

def send_ntfy(topic, title, message, priority="high", tags="chart_with_upwards_trend"):
    if topic and "YOUR_SECRET" not in topic:
        requests.post(f"https://{NTFY_HOST}/{topic}", data=message.encode("utf-8"), headers={"Title": title, "Priority": priority, "Tags": tags}, timeout=10)

def fmt_usd_dkk(usd_val, fx, signed=True):
    dkk_val = usd_val * fx
    if signed:
        return f"{usd_val:+.2f} USD ({dkk_val:+.0f} DKK)"
    return f"${usd_val:.2f} ({dkk_val:,.0f} DKK)"

def calc_fractional_order(tranche_budget, price, account):
    if tranche_budget <= 0 or price <= 0: return 0.0, 0.0, 0.0
    cap, used, fx = float(account.get("monthly_free_cap_dkk", 20000.0)), float(account.get("monthly_volume_dkk", 0.0)), float(account.get("usd_dkk_rate", 6.95))
    odkk = tranche_budget * fx
    est_fee = 0.0 if (used + odkk <= cap) else round((max(0.0, (used + odkk) - max(cap, used)) * float(account.get("over_cap_fee_pct", 0.0003))) / fx, 2)
    usable = max(0.0, tranche_budget - est_fee)
    return round(usable, 2), round(usable / price, 4), est_fee

def count_trading_days(entry_date_str, now_ny):
    if not entry_date_str: return 0
    try:
        start_d, end_d = datetime.strptime(entry_date_str, "%Y-%m-%d").date(), now_ny.date()
        if end_d <= start_d: return 0
        days, cur = 0, start_d + timedelta(days=1)
        while cur <= end_d:
            if cur.weekday() < 5: days += 1
            cur += timedelta(days=1)
        return days
    except Exception: return 0

def compute_session_vwap(bars):
    cum_pv, cum_vol = 0.0, 0.0
    for b in bars:
        vol = float(b.get("volume", 0))
        if vol > 0:
            cum_pv += ((float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0) * vol
            cum_vol += vol
    return round(cum_pv / cum_vol, 2) if cum_vol > 0 else 0.0

def is_closed_rth_bar(bar_dt_ny, now_ny):
    return bar_dt_ny.date() == now_ny.date() and time(9, 30) <= bar_dt_ny.time() <= time(15, 45) and (bar_dt_ny + timedelta(minutes=15)) <= now_ny

def get_bar_td(ticker):
    if not TD_KEY: return None
    try:
        now_ny = datetime.now(NY_TZ)
        resp = requests.get(f"https://{TD_HOST}/time_series", params={"symbol": ticker, "interval": "15min", "timezone": "America/New_York", "outputsize": 160, "apikey": TD_KEY}, timeout=10).json()
        vals = resp.get("values", [])
        if not vals: return None
        live_px = float(vals[0]["close"])
        rth_closed, rth_vols = [], []
        for v in vals:
            dt_ny = datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=NY_TZ)
            vol = float(v.get("volume", 0))
            if time(9, 30) <= dt_ny.time() <= time(15, 45) and (dt_ny + timedelta(minutes=15)) <= now_ny and vol > 0:
                rth_vols.append((dt_ny.time(), vol))
            if is_closed_rth_bar(dt_ny, now_ny):
                rth_closed.append({"time": v["datetime"], "bar_t": dt_ny.time(), "open": float(v["open"]), "high": float(v["high"]), "low": float(v["low"]), "close": float(v["close"]), "volume": vol})
        if not rth_closed: return None
        latest = rth_closed[0]
        tod_vols = [vol for t, vol in rth_vols[1:] if t == latest["bar_t"]][:5]
        hist_vols = tod_vols if len(tod_vols) >= 2 else [vol for _, vol in rth_vols[1:21]]
        vol_sma = (sum(hist_vols) / len(hist_vols)) if hist_vols else 0.0
        chrono_today = list(reversed(rth_closed))
        return {"time": latest["time"], "open": latest["open"], "high": latest["high"], "low": latest["low"], "close": latest["close"], "volume": latest["volume"], "vol_sma": vol_sma, "live": live_px, "session_vwap": compute_session_vwap(chrono_today), "today_lows": [b["low"] for b in chrono_today], "source": "TwelveData"}
    except Exception: return None

def get_bar_yf(ticker):
    try:
        now_ny = datetime.now(NY_TZ)
        df = yf.download(ticker, period="7d", interval="15m", prepost=False, progress=False)
        if df.empty: return None
        if getattr(df.columns, "nlevels", 1) > 1: df.columns = df.columns.get_level_values(0)
        df.index = df.index.tz_localize("UTC").tz_convert(NY_TZ) if df.index.tz is None else df.index.tz_convert(NY_TZ)
        df = df.between_time("09:30", "15:45")
        if df.empty: return None
        live_px = float(df["Close"].iloc[-1])
        closed_df = df[df.index + timedelta(minutes=15) <= now_ny]
        today_df = closed_df[closed_df.index.date == now_ny.date()]
        if today_df.empty: return None
        latest = today_df.iloc[-1]
        prior_df = closed_df.iloc[:-1]
        tod_vols = prior_df[prior_df.index.time == latest.name.time()]["Volume"]
        tod_vols = tod_vols[tod_vols > 0].iloc[-5:]
        if len(tod_vols) >= 2: vol_sma = float(tod_vols.mean())
        else:
            hist_vols = prior_df["Volume"].iloc[-20:][prior_df["Volume"].iloc[-20:] > 0]
            vol_sma = float(hist_vols.mean()) if not hist_vols.empty else 0.0
        chrono_today = [{"high": float(row["High"]), "low": float(row["Low"]), "close": float(row["Close"]), "volume": float(row["Volume"])} for _, row in today_df.iterrows()]
        return {"time": latest.name.strftime("%Y-%m-%d %H:%M:%S"), "open": float(latest["Open"]), "high": float(latest["High"]), "low": float(latest["Low"]), "close": float(latest["Close"]), "volume": float(latest["Volume"]), "vol_sma": vol_sma, "live": live_px, "session_vwap": compute_session_vwap(chrono_today), "today_lows": [float(x) for x in today_df["Low"]], "source": "yfinance"}
    except Exception: return None

def get_last_completed_15m_bar(ticker):
    return get_bar_td(ticker) or get_bar_yf(ticker)

def maybe_send_eod_recap(pb, now_ny, now_cph):
    today_s = now_ny.strftime("%Y-%m-%d")
    if now_ny.weekday() >= 5 or not (time(16, 5) <= now_ny.time() <= time(16, 35)) or pb["account"].get("last_eod_date") == today_s:
        return False
    acc = pb["account"]
    fx, cap, used = float(acc.get("usd_dkk_rate", 6.95)), float(acc.get("monthly_free_cap_dkk", 20000.0)), float(acc.get("monthly_volume_dkk", 0.0))
    rem_dkk = max(0.0, cap - used)
    lines, tot_unrl_usd, tot_risk_usd = [], 0.0, 0.0
    for sym, pos in pb["positions"].items():
        try:
            h = yf.Ticker(sym).history(period="2d")
            if len(h) >= 2:
                prev_c, last_c = float(h["Close"].iloc[-2]), float(h["Close"].iloc[-1])
                pos.update({"last_price": round(last_c, 2), "prev_close": round(prev_c, 2), "price_updated_at": now_cph.strftime("%H:%M CET")})
                chg = ((last_c - prev_c) / prev_c) * 100
                held = float(pos.get("shares_held", 0) or 0)
                gav = float(pos.get("blended_gav", 0) or 0)
                stop_p = pos.get("stop_15m_below")
                if held > 0 and gav > 0:
                    unrl_usd = (last_c - gav) * held
                    unrl_pct = ((last_c - gav) / gav) * 100
                    tot_unrl_usd += unrl_usd
                    days_held = count_trading_days(pos.get("entry_date"), now_ny)
                    day_tag = f" · Day {days_held}" if days_held > 0 else ""
                    stop_tag = ""
                    if stop_p:
                        risk_usd = max(0.0, (last_c - float(stop_p)) * held)
                        tot_risk_usd += risk_usd
                        stop_tag = f" · Stop ${float(stop_p):.2f}"
                    lines.append(f"🛡️ {sym}: ${last_c:.2f} ({chg:+.2f}%) · Open {unrl_usd:+.2f} USD ({unrl_usd * fx:+.0f} DKK, {unrl_pct:+.1f}%){day_tag}{stop_tag}")
                elif pos.get("mode") == "ACTIVE_WATCH":
                    d_min, d_max, d_conf = pos.get("dip_zone_min"), pos.get("dip_zone_max"), pos.get("dip_confirm_15m_close_above")
                    setup = f" · Watch ${float(d_min):.2f}–${float(d_max):.2f} → >${float(d_conf):.2f}" if (d_min and d_max and d_conf) else ""
                    lines.append(f"🔍 {sym}: ${last_c:.2f} ({chg:+.2f}%){setup}")
                else:
                    lines.append(f"⏸️ {sym}: ${last_c:.2f} ({chg:+.2f}%) · Event Hold")
        except Exception: pass
    if lines:
        date_lbl = now_ny.strftime("%a %d %b")
        title = f"US Close ({date_lbl}) · Open {fmt_usd_dkk(tot_unrl_usd, fx)}"
        footer = f"\n────────────────────\nStop Risk: -{fmt_usd_dkk(tot_risk_usd, fx, signed=False)} · Free Cap: {rem_dkk:,.0f} DKK"
        send_ntfy(pb["ntfy"]["topic"], title, "\n".join(lines) + footer, priority="low", tags="checkered_flag")
        acc["last_eod_date"] = today_s
        return True
    return False

def evaluate_ticker(ticker, pos, account, ntfy_cfg):
    now_ny, now_cph = datetime.now(NY_TZ), datetime.now(CPH_TZ)
    if now_ny.weekday() >= 5 or not (time(9, 45) <= now_ny.time() <= time(16, 10)): return False
    bar = get_last_completed_15m_bar(ticker)
    if not bar: return False
    changed = False
    today_ny_s = now_ny.strftime("%Y-%m-%d")
    if pos.get("session_date") != today_ny_s:
        pos.update({"session_date": today_ny_s, "dip_zone_touched": False, "stop_breach_count": 0, "dead_money_warned": False})
        changed = True
    new_px = round(bar.get("live") or bar["close"], 2)
    if pos.get("last_price") != new_px:
        pos.update({"last_price": new_px, "price_updated_at": now_cph.strftime("%H:%M CET")})
        changed = True
    vwap = bar.get("session_vwap", 0.0)
    if vwap > 0 and pos.get("session_vwap") != vwap:
        pos["session_vwap"] = vwap
        changed = True
    close_p, low_p, open_p, src = bar["close"], bar["low"], bar["open"], bar["source"]
    vol_ok = (bar["vol_sma"] <= 0) or (bar["volume"] < bar["vol_sma"] * 0.20) or (bar["volume"] >= bar["vol_sma"] * 1.15)
    vol_ratio = round(bar["volume"] / bar["vol_sma"], 2) if bar["vol_sma"] > 0 else 1.0
    if pos.get("vol_ok") != bool(vol_ok) or pos.get("vol_ratio") != vol_ratio:
        pos.update({"vol_ok": bool(vol_ok), "vol_ratio": vol_ratio})
        changed = True
    if bar["time"] == pos.get("last_alert_bar"): return changed

    fx = float(account.get("usd_dkk_rate", 6.95))
    bullish_close, above_vwap = close_p > open_p, (vwap <= 0) or (close_p >= vwap)
    is_friday_cutoff = (now_ny.weekday() == 4) and (now_ny.time() >= time(14, 30))
    tranche = min(float(pos.get("tranche_budget") or account.get("tranche_budget_usd") or round(float(account.get("cash_usd", 0)) / 3, 2)), round(max(0.0, float(account.get("cash_usd", 0)) - 1.0), 2))
    mode, topic = pos["mode"], ntfy_cfg.get("topic", "")
    title, body, priority, tags = None, None, "high", "bell"
    d_min, d_max, d_conf, stop_p = pos.get("dip_zone_min"), pos.get("dip_zone_max"), pos.get("dip_confirm_15m_close_above"), pos.get("stop_15m_below")

    if mode == "HOLD_PROTECT" and float(pos.get("shares_held", 0) or 0) > 0 and pos.get("reason"):
        m_rsn = re.search(r"(?:stop|trail(?:ing)?)\s+(?:ratcheted|raised|moved|set|at|to)\s+(?:to\s+)?\$?(\d+(?:\.\d+)?)", pos["reason"], re.IGNORECASE)
        if m_rsn:
            stated = round(float(m_rsn.group(1)), 2)
            if stated > float(stop_p or 0) and stated < close_p:
                stop_p = stated
                pos["stop_15m_below"] = stated
                changed = True

    if mode == "NO_TRADE_EVENT_HOLD": return changed
    elif mode == "ACTIVE_WATCH":
        if stop_p and close_p <= float(stop_p):
            if pos.get("dip_zone_touched"): pos["dip_zone_touched"] = False; changed = True
            return changed
        if d_min and d_max:
            floor_p = float(stop_p) if stop_p else (float(d_min) * 0.9785)
            if any(floor_p < l <= float(d_max) for l in bar.get("today_lows", [])) and not pos.get("dip_zone_touched"):
                pos["dip_zone_touched"] = True; changed = True
        if is_friday_cutoff or now_ny.time() < time(10, 0): return changed
        above_stop = (not stop_p) or (low_p > float(stop_p))
        if d_min and d_max and d_conf and above_stop and pos.get("dip_zone_touched") and close_p >= float(d_conf) and bullish_close and vol_ok:
            usd_amt, shares, fee = calc_fractional_order(tranche, close_p, account)
            vwap_note = f"Above VWAP ${vwap:.2f}" if (vwap > 0 and above_vwap) else (f"Below VWAP ${vwap:.2f}" if vwap > 0 else "VWAP n/a")
            stop_risk_usd = max(0.0, (close_p - float(stop_p)) * shares) if stop_p else 0.0
            stop_line = f"Stop: 15m close ≤ ${float(stop_p):.2f} (-{fmt_usd_dkk(stop_risk_usd, fx, signed=False)} risk)" if stop_p else "Stop: None set"
            title = f"BUY {ticker} · ${close_p:.2f} (Vol {vol_ratio}x)"
            body = (
                f"Dip ${float(d_min):.2f}–${float(d_max):.2f} held → 15m closed > ${float(d_conf):.2f} ({vwap_note}) [{src}]\n"
                f"Order: ${usd_amt:.2f} (~{shares:.4f} sh · Fee ${fee:.2f})\n"
                f"{stop_line}"
            )
            tags = "white_check_mark"
            pos["dip_zone_touched"] = False
    elif mode == "HOLD_PROTECT" and float(pos.get("shares_held", 0)) > 0:
        held, gav, days_held = float(pos["shares_held"]), float(pos["blended_gav"]), count_trading_days(pos.get("entry_date"), now_ny)
        open_usd = (close_p - gav) * held
        open_pct = ((close_p - gav) / gav) * 100 if gav > 0 else 0.0
        be_stop, mid_trail, tight_trail = round(gav * 1.0015, 2), round(close_p * 0.982, 2), round(close_p * 0.988, 2)
        old_stop_str = f"${float(stop_p):.2f} → " if stop_p else ""

        if stop_p and close_p <= float(stop_p):
            breaches = int(pos.get("stop_breach_count", 0)) + 1
            pos["stop_breach_count"] = breaches; changed = True
            disaster_breach = close_p <= round(float(stop_p) * 0.9925, 2)
            if breaches >= 2 or disaster_breach:
                reason_lbl = "Disaster Breach (>0.75%)" if disaster_breach else "Stop Confirmed (2/2)"
                title = f"SELL ALL {ticker} · {reason_lbl}"
                body = (
                    f"15m close ${close_p:.2f} ≤ ${float(stop_p):.2f} stop [{src}]\n"
                    f"Order: Sell 100% ({held:.4f} sh · GAV ${gav:.2f})\n"
                    f"Est P&L: {fmt_usd_dkk(open_usd, fx)} ({open_pct:+.1f}%)"
                )
                priority, tags = "urgent", "rotating_light"
            else:
                title = f"WARN {ticker} (1/2) · Close ${close_p:.2f} ≤ ${float(stop_p):.2f}"
                body = (
                    f"1st 15m close below ${float(stop_p):.2f} stop · Open: {fmt_usd_dkk(open_usd, fx)} [{src}]\n"
                    f"Action: HOLD — exits only if next 15m bar also closes ≤ ${float(stop_p):.2f}."
                )
                priority, tags = "high", "warning"
        elif int(pos.get("stop_breach_count", 0)) > 0:
            pos["stop_breach_count"] = 0; changed = True

        if gav > 0 and close_p >= round(gav * 1.060, 2) and (not stop_p or tight_trail > float(stop_p)):
            pos["stop_15m_below"] = tight_trail
            locked_usd = (tight_trail - gav) * held
            title = f"TRAIL +6% {ticker} · Stop ${tight_trail:.2f}"
            body = (
                f"{ticker} hit ${close_p:.2f} (+6.0%+ vs ${gav:.2f} GAV) [{src}]\n"
                f"Stop raised: {old_stop_str}${tight_trail:.2f} (-1.2% tight trail)\n"
                f"Locked Profit: {fmt_usd_dkk(locked_usd, fx)}"
            )
            priority, tags = "default", "shield"
        elif gav > 0 and close_p >= round(gav * 1.030, 2) and (not stop_p or mid_trail > float(stop_p)):
            pos["stop_15m_below"] = mid_trail
            locked_usd = (mid_trail - gav) * held
            title = f"TRAIL +3% {ticker} · Stop ${mid_trail:.2f}"
            body = (
                f"{ticker} hit ${close_p:.2f} (+3.0%+ vs ${gav:.2f} GAV) [{src}]\n"
                f"Stop raised: {old_stop_str}${mid_trail:.2f} (-1.8% trail)\n"
                f"Locked Profit: {fmt_usd_dkk(locked_usd, fx)}"
            )
            priority, tags = "default", "shield"
        elif gav > 0 and close_p >= round(gav * 1.015, 2) and (not stop_p or float(stop_p) < be_stop):
            pos["stop_15m_below"] = be_stop
            locked_usd = (be_stop - gav) * held
            title = f"BREAKEVEN {ticker} · Stop ${be_stop:.2f}"
            body = (
                f"{ticker} hit ${close_p:.2f} (+1.5%+ vs ${gav:.2f} GAV) [{src}]\n"
                f"Stop raised: {old_stop_str}${be_stop:.2f} (Breakeven + fee buffer)\n"
                f"Locked Floor: {fmt_usd_dkk(locked_usd, fx)}"
            )
            priority, tags = "default", "shield"
        elif gav > 0 and days_held >= 3 and close_p < round(gav * 1.015, 2) and not pos.get("dead_money_warned") and now_ny.time() >= time(10, 30):
            new_dead_stop = round(min(bar.get("today_lows", [low_p])) * 0.9985, 2)
            pos["dead_money_warned"] = True; changed = True
            if not stop_p or new_dead_stop > float(stop_p):
                pos["stop_15m_below"] = new_dead_stop
                floor_usd = (new_dead_stop - gav) * held
                title = f"DEAD-MONEY {ticker} (Day {days_held}) · Stop ${new_dead_stop:.2f}"
                body = (
                    f"{ticker} stalled below +1.5% after {days_held}d (Close ${close_p:.2f} vs GAV ${gav:.2f}) [{src}]\n"
                    f"Stop tightened: {old_stop_str}${new_dead_stop:.2f} (Floor {fmt_usd_dkk(floor_usd, fx)})"
                )
                priority, tags = "default", "hourglass_flowing_sand"

    if title and body:
        send_ntfy(topic, title, body, priority=priority, tags=tags)
        pos["last_alert_bar"] = bar["time"]
        return True
    return changed

if __name__ == "__main__":
    pb = load_playbook()
    now_ny, now_cph = datetime.now(NY_TZ), datetime.now(CPH_TZ)
    if "--test" in sys.argv:
        s = get_last_completed_15m_bar("NVDA")
        msg = f"Active 15m RTH feed: {s['source']} (${s['close']}, VWAP ${s['session_vwap']}) + 2-bar stop + 3d dead-money check." if s else "No closed RTH bar yet today."
        send_ntfy(pb["ntfy"]["topic"], "Pluto Co-Pilot Feed Verified!", msg, priority="high", tags="white_check_mark")
        sys.exit(0)
    if any([evaluate_ticker(sym, pos_data, pb["account"], pb["ntfy"]) for sym, pos_data in pb["positions"].items()]) or maybe_send_eod_recap(pb, now_ny, now_cph):
        save_playbook(pb)
