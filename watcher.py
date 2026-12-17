import json, os, requests, sys, yfinance as yf
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

PLAYBOOK_FILE = "playbook.json"
CPH_TZ = ZoneInfo("Europe/Copenhagen")
NY_TZ = ZoneInfo("America/New_York")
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
    if topic and "YOUR_SECRET" not in topic:
        requests.post(
            f"https://{NTFY_HOST}/{topic}",
            data=message.encode("utf-8"),
            headers={"Title": title, "Priority": priority, "Tags": tags},
            timeout=10,
        )

def calc_fractional_order(tranche_budget, price, account):
    if tranche_budget <= 0 or price <= 0:
        return 0.0, 0.0, 0.0
    cap = float(account.get("monthly_free_cap_dkk", 20000.0))
    used = float(account.get("monthly_volume_dkk", 0.0))
    fx = float(account.get("usd_dkk_rate", 6.95))
    odkk = tranche_budget * fx
    est_fee = (
        0.0
        if (used + odkk <= cap)
        else round((max(0.0, (used + odkk) - max(cap, used)) * float(account.get("over_cap_fee_pct", 0.0003))) / fx, 2)
    )
    usable = max(0.0, tranche_budget - est_fee)
    return round(usable, 2), round(usable / price, 4), est_fee

def is_closed_rth_bar(bar_dt_ny, now_ny):
    if bar_dt_ny.date() != now_ny.date():
        return False
    if not (time(9, 30) <= bar_dt_ny.time() <= time(15, 45)):
        return False
    return (bar_dt_ny + timedelta(minutes=15)) <= now_ny

def get_bar_td(ticker):
    if not TD_KEY:
        return None
    try:
        now_ny = datetime.now(NY_TZ)
        resp = requests.get(
            f"https://{TD_HOST}/time_series",
            params={
                "symbol": ticker,
                "interval": "15min",
                "timezone": "America/New_York",
                "outputsize": 160,
                "apikey": TD_KEY,
            },
            timeout=10,
        ).json()
        vals = resp.get("values", [])
        if not vals:
            return None

        live_px = float(vals[0]["close"])
        rth_closed, rth_vols = [], []
        for v in vals:
            dt_ny = datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=NY_TZ)
            vol = float(v.get("volume", 0))
            if time(9, 30) <= dt_ny.time() <= time(15, 45) and (dt_ny + timedelta(minutes=15)) <= now_ny and vol > 0:
                rth_vols.append((dt_ny.time(), vol))
            if is_closed_rth_bar(dt_ny, now_ny):
                rth_closed.append({
                    "time": v["datetime"],
                    "bar_t": dt_ny.time(),
                    "open": float(v["open"]),
                    "high": float(v["high"]),
                    "low": float(v["low"]),
                    "close": float(v["close"]),
                    "volume": vol,
                })

        if not rth_closed:
            return None

        latest = rth_closed[0]
        tod_vols = [vol for t, vol in rth_vols[1:] if t == latest["bar_t"]][:5]
        hist_vols = tod_vols if len(tod_vols) >= 2 else [vol for _, vol in rth_vols[1:21]]
        vol_sma = (sum(hist_vols) / len(hist_vols)) if hist_vols else 0.0
        return {
            "time": latest["time"],
            "open": latest["open"],
            "high": latest["high"],
            "low": latest["low"],
            "close": latest["close"],
            "volume": latest["volume"],
            "vol_sma": vol_sma,
            "live": live_px,
            "today_lows": [b["low"] for b in rth_closed if b["bar_t"] >= time(9, 30)],
            "source": "TwelveData",
        }
    except Exception:
        return None

def get_bar_yf(ticker):
    try:
        now_ny = datetime.now(NY_TZ)
        df = yf.download(ticker, period="7d", interval="15m", prepost=False, progress=False)
        if df.empty:
            return None
        if getattr(df.columns, "nlevels", 1) > 1:
            df.columns = df.columns.get_level_values(0)
        df.index = df.index.tz_localize("UTC").tz_convert(NY_TZ) if df.index.tz is None else df.index.tz_convert(NY_TZ)
        df = df.between_time("09:30", "15:45")
        if df.empty:
            return None

        live_px = float(df["Close"].iloc[-1])
        closed_df = df[df.index + timedelta(minutes=15) <= now_ny]
        today_df = closed_df[closed_df.index.date == now_ny.date()]
        if today_df.empty:
            return None

        latest = today_df.iloc[-1]
        prior_df = closed_df.iloc[:-1]
        tod_vols = prior_df[prior_df.index.time == latest.name.time()]["Volume"]
        tod_vols = tod_vols[tod_vols > 0].iloc[-5:]
        if len(tod_vols) >= 2:
            vol_sma = float(tod_vols.mean())
        else:
            hist_vols = prior_df["Volume"].iloc[-20:]
            hist_vols = hist_vols[hist_vols > 0]
            vol_sma = float(hist_vols.mean()) if not hist_vols.empty else 0.0

        return {
            "time": latest.name.strftime("%Y-%m-%d %H:%M:%S"),
            "open": float(latest["Open"]),
            "high": float(latest["High"]),
            "low": float(latest["Low"]),
            "close": float(latest["Close"]),
            "volume": float(latest["Volume"]),
            "vol_sma": vol_sma,
            "live": live_px,
            "today_lows": [float(x) for x in today_df.between_time("09:30", "15:45")["Low"]],
            "source": "yfinance",
        }
    except Exception:
        return None

def get_last_completed_15m_bar(ticker):
    return get_bar_td(ticker) or get_bar_yf(ticker)

def maybe_send_eod_recap(pb, now_ny, now_cph):
    today_s = now_ny.strftime("%Y-%m-%d")
    if now_ny.weekday() >= 5 or not (time(16, 5) <= now_ny.time() <= time(16, 35)):
        return False
    if pb["account"].get("last_eod_date") == today_s:
        return False

    acc = pb["account"]
    fx = float(acc.get("usd_dkk_rate", 6.95))
    cap = float(acc.get("monthly_free_cap_dkk", 20000.0))
    used = float(acc.get("monthly_volume_dkk", 0.0))
    rem_dkk = max(0.0, cap - used)

    lines = []
    tot_unrl_usd, tot_risk_usd = 0.0, 0.0

    for sym, pos in pb["positions"].items():
        try:
            h = yf.Ticker(sym).history(period="2d")
            if len(h) >= 2:
                prev_c, last_c = float(h["Close"].iloc[-2]), float(h["Close"].iloc[-1])
                pos["last_price"] = round(last_c, 2)
                pos["prev_close"] = round(prev_c, 2)
                pos["price_updated_at"] = now_cph.strftime("%H:%M CET")
                chg = ((last_c - prev_c) / prev_c) * 100
                held = float(pos.get("shares_held", 0) or 0)
                gav = float(pos.get("blended_gav", 0) or 0)
                stop_p = pos.get("stop_15m_below")

                if held > 0 and gav > 0:
                    unrl_usd = (last_c - gav) * held
                    unrl_pct = ((last_c - gav) / gav) * 100
                    tot_unrl_usd += unrl_usd
                    risk_str = ""
                    if stop_p:
                        risk_usd = max(0.0, (last_c - float(stop_p)) * held)
                        tot_risk_usd += risk_usd
                        risk_str = f" | Stop ${float(stop_p):.2f} (-${risk_usd:.2f})"
                    lines.append(
                        f"{sym}: ${last_c:.2f} ({chg:+.2f}%) | Open {unrl_usd:+.2f} USD ({unrl_usd * fx:+.0f} DKK, {unrl_pct:+.1f}%){risk_str}"
                    )
                else:
                    lines.append(f"{sym}: ${last_c:.2f} ({chg:+.2f}%) | {pos['mode']}")
        except Exception:
            pass

    if lines:
        summary = (
            f"\nOpen P&L: {tot_unrl_usd:+.2f} USD ({tot_unrl_usd * fx:+.0f} DKK) | "
            f"Stop Risk: -${tot_risk_usd:.2f} | Free Cap Left: {rem_dkk:,.0f} DKK"
        )
        send_ntfy(
            pb["ntfy"]["topic"],
            f"US Closing Bell ({today_s})",
            "\n".join(lines) + summary,
            priority="low",
            tags="checkered_flag",
        )
        acc["last_eod_date"] = today_s
        return True
    return False

def evaluate_ticker(ticker, pos, account, ntfy_cfg):
    now_ny = datetime.now(NY_TZ)
    now_cph = datetime.now(CPH_TZ)
    if now_ny.weekday() >= 5 or not (time(9, 45) <= now_ny.time() <= time(16, 10)):
        return False

    bar = get_last_completed_15m_bar(ticker)
    if not bar:
        return False

    changed = False
    today_ny_s = now_ny.strftime("%Y-%m-%d")
    if pos.get("session_date") != today_ny_s:
        pos["session_date"] = today_ny_s
        pos["dip_zone_touched"] = False
        changed = True

    new_px = round(bar.get("live") or bar["close"], 2)
    if pos.get("last_price") != new_px:
        pos["last_price"] = new_px
        pos["price_updated_at"] = now_cph.strftime("%H:%M CET")
        changed = True

    close_p, low_p, open_p, src = bar["close"], bar["low"], bar["open"], bar["source"]
    vol_ok = (bar["vol_sma"] <= 0) or (bar["volume"] < bar["vol_sma"] * 0.20) or (bar["volume"] >= bar["vol_sma"] * 1.15)
    vol_ratio = round(bar["volume"] / bar["vol_sma"], 2) if bar["vol_sma"] > 0 else 1.0
    if pos.get("vol_ok") != bool(vol_ok) or pos.get("vol_ratio") != vol_ratio:
        pos["vol_ok"] = bool(vol_ok)
        pos["vol_ratio"] = vol_ratio
        changed = True

    if bar["time"] == pos.get("last_alert_bar"):
        return changed

    bullish_close = close_p > open_p
    is_friday_cutoff = (now_ny.weekday() == 4) and (now_ny.time() >= time(14, 30))

    tranche = float(
        pos.get("tranche_budget")
        or account.get("tranche_budget_usd")
        or round(float(account.get("cash_usd", 0)) / 8, 2)
    )
    avail_cash = max(0.0, float(account.get("cash_usd", 0)) - 1.0)
    tranche = min(tranche, round(avail_cash, 2))
    mode, topic = pos["mode"], ntfy_cfg.get("topic", "")
    title, body, priority, tags = None, None, "high", "bell"

    d_min = pos.get("dip_zone_min")
    d_max = pos.get("dip_zone_max")
    d_conf = pos.get("dip_confirm_15m_close_above")
    stop_p = pos.get("stop_15m_below")

    if mode == "NO_TRADE_EVENT_HOLD":
        return changed
    elif mode == "ACTIVE_WATCH":
        if stop_p and close_p <= float(stop_p):
            if pos.get("dip_zone_touched"):
                pos["dip_zone_touched"] = False
                changed = True
            return changed

        if d_min and d_max:
            floor_p = float(stop_p) if stop_p else (float(d_min) * 0.975)
            touched_now = any(floor_p < l <= float(d_max) for l in bar.get("today_lows", []))
            if touched_now and not pos.get("dip_zone_touched"):
                pos["dip_zone_touched"] = True
                changed = True

        if is_friday_cutoff or now_ny.time() < time(10, 0):
            return changed

        above_stop = (not stop_p) or (low_p > float(stop_p))
        if d_min and d_max and d_conf and above_stop:
            if pos.get("dip_zone_touched") and close_p >= float(d_conf) and bullish_close and vol_ok:
                usd_amt, shares, fee = calc_fractional_order(tranche, close_p, account)
                title = f"BUY {ticker} Tranche 1 (Dip Hold)"
                body = (
                    f"[{src}] Dip zone held & 15m close ${close_p:.2f} (>= ${float(d_conf):.2f}, vol confirmed).\n"
                    f"Pluto Order: Buy ${usd_amt:.2f} (~{shares:.4f} sh, fee ${fee:.2f}).\n"
                    f"AI Stop: 15m close <= ${float(stop_p):.2f}"
                )
                tags = "white_check_mark"
                pos["dip_zone_touched"] = False

    elif mode == "HOLD_PROTECT" and float(pos["shares_held"]) > 0:
        held = float(pos["shares_held"])
        gav = float(pos["blended_gav"])
        be_stop = round(gav * 1.002, 2)
        std_trail = round(close_p * 0.965, 2)   # 3.5% trail at +6%
        tight_trail = round(close_p * 0.980, 2) # 2.0% trail at +10%

        if d_min and d_max:
            floor_p = float(d_min) * 0.975
            touched_now = any(floor_p <= l <= float(d_max) for l in bar.get("today_lows", []))
            if touched_now and not pos.get("dip_zone_touched"):
                pos["dip_zone_touched"] = True
                changed = True

        if stop_p and close_p <= float(stop_p):
            title = f"SELL ALL {ticker} (Stop Triggered)"
            body = f"[{src}] 15m close ${close_p:.2f} (<= ${float(stop_p):.2f}).\nPluto Order: Sell 100% ({held:.4f} sh, GAV: ${gav:.2f})."
            priority, tags = "urgent", "rotating_light"
        elif gav > 0 and close_p >= round(gav * 1.10, 2) and (not stop_p or tight_trail > float(stop_p)):
            pos["stop_15m_below"] = tight_trail
            title = f"Tight Trailing Stop Raised: {ticker}"
            body = f"[{src}] {ticker} reached ${close_p:.2f} (+10%+ above ${gav:.2f} GAV).\nAuto-trailed 15m Stop up to ${tight_trail:.2f} (-2.0% below close)."
            priority, tags = "default", "shield"
        elif gav > 0 and close_p >= round(gav * 1.06, 2) and (not stop_p or std_trail > float(stop_p)):
            pos["stop_15m_below"] = std_trail
            title = f"Trailing Stop Raised: {ticker}"
            body = f"[{src}] {ticker} reached ${close_p:.2f} (+6%+ above ${gav:.2f} GAV).\nAuto-trailed 15m Stop up to ${std_trail:.2f} (-3.5% below close)."
            priority, tags = "default", "shield"
        elif gav > 0 and close_p >= round(gav * 1.03, 2) and (not stop_p or float(stop_p) < be_stop):
            pos["stop_15m_below"] = be_stop
            title = f"Breakeven Stop Locked: {ticker}"
            body = f"[{src}] {ticker} reached ${close_p:.2f} (+3% above ${gav:.2f} GAV).\nAuto-raised 15m Stop to breakeven: ${be_stop:.2f}."
            priority, tags = "default", "shield"
        elif (
            not is_friday_cutoff
            and now_ny.time() >= time(10, 0)
            and int(pos["tranches_filled"]) == 1
            and d_min and d_max and d_conf
            and ((not stop_p) or (low_p > float(stop_p)))
            and pos.get("dip_zone_touched")
            and close_p >= float(d_conf)
            and bullish_close
            and vol_ok
            and (gav <= 0 or close_p <= round(gav * 0.985, 2))
        ):
            usd_amt, shares, fee = calc_fractional_order(tranche, close_p, account)
            title = f"Deploy {ticker} Tranche 2 (Secondary Dip)"
            body = (
                f"[{src}] Secondary dip held & 15m close ${close_p:.2f} (>= ${float(d_conf):.2f}, vol confirmed).\n"
                f"Pluto Order: Buy ${usd_amt:.2f} (~{shares:.4f} sh, fee ${fee:.2f}).\n"
                f"Current Stop: 15m close <= ${float(stop_p):.2f}"
            )
            tags = "chart_with_upwards_trend"
            pos["dip_zone_touched"] = False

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
        msg = f"Active 15m RTH feed: {s['source']} (${s['close']}) + +3% BE lock + Fri 20:30 CET cutoff." if s else "No closed RTH bar yet today."
        send_ntfy(pb["ntfy"]["topic"], "Pluto Co-Pilot Feed Verified!", msg, priority="high", tags="white_check_mark")
        sys.exit(0)
    c1 = any([evaluate_ticker(sym, pos_data, pb["account"], pb["ntfy"]) for sym, pos_data in pb["positions"].items()])
    c2 = maybe_send_eod_recap(pb, now_ny, now_cph)
    if c1 or c2:
        save_playbook(pb)
