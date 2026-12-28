from datetime import datetime, time, timedelta
from copilot.config import CPH_TZ, MAX_SLOTS, NY_TZ
from copilot.market_data import get_last_completed_15m_bar
from copilot.notify import send_ntfy
from copilot.exchange_calendars import count_nyse_sessions, get_nyse_session

def fmt_usd_dkk(usd_val, fx, signed=True):
    dkk_val = usd_val * fx
    if signed:
        return f"{usd_val:+.2f} USD ({dkk_val:+.0f} DKK)"
    return f"${usd_val:.2f} ({dkk_val:,.0f} DKK)"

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

def count_trading_days(entry_date_str, now_ny):
    if not entry_date_str:
        return 0
    try:
        return count_nyse_sessions(entry_date_str, now_ny.strftime("%Y-%m-%d"))
    except Exception:
        return 0

def evaluate_ticker(ticker, pos, account, ntfy_cfg):
    now_ny, now_cph = datetime.now(NY_TZ), datetime.now(CPH_TZ)
    is_open, open_dt, close_dt = get_nyse_session(now_ny)
    if not is_open:
        return False
    start_t = (open_dt + timedelta(minutes=15)).time()
    end_t = (close_dt + timedelta(minutes=10)).time()
    if not (start_t <= now_ny.time() <= end_t):
        return False

    bar = get_last_completed_15m_bar(ticker)
    if not bar:
        return False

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

    if bar["time"] == pos.get("last_alert_bar"):
        return changed

    fx = float(account.get("usd_dkk_rate", 6.95))
    bullish_close = close_p > open_p
    above_vwap = (vwap <= 0) or (close_p >= vwap)
    is_friday_cutoff = (now_ny.weekday() == 4) and (now_ny.time() >= (close_dt - timedelta(minutes=90)).time())
    tranche = min(
        float(pos.get("tranche_budget") or account.get("tranche_budget_usd") or round(float(account.get("cash_usd", 0)) / MAX_SLOTS, 2)),
        round(max(0.0, float(account.get("cash_usd", 0)) - 1.0), 2),
    )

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
            floor_p = float(stop_p) if stop_p else (float(d_min) * 0.9785)
            if any(floor_p < l <= float(d_max) for l in bar.get("today_lows", [])) and not pos.get("dip_zone_touched"):
                pos["dip_zone_touched"] = True
                changed = True

        if is_friday_cutoff or now_ny.time() < (open_dt + timedelta(minutes=30)).time():
            return changed

        above_stop = (not stop_p) or (low_p > float(stop_p))
        if d_min and d_max and d_conf and above_stop and pos.get("dip_zone_touched") and close_p >= float(d_conf) and bullish_close and vol_ok:
            usd_amt, shares, fee = calc_fractional_order(tranche, close_p, account)
            vwap_note = f"Above VWAP ${vwap:.2f}" if (vwap > 0 and above_vwap) else (f"Below VWAP ${vwap:.2f}" if vwap > 0 else "VWAP n/a")
            stop_risk_usd = max(0.0, (close_p - float(stop_p)) * shares) if stop_p else 0.0
            stop_line = f"Stop: 15m close ≤ ${float(stop_p):.2f} (-{fmt_usd_dkk(stop_risk_usd, fx, signed=False)} risk)" if stop_p else "Stop: None set"
            title = f"BUY {ticker} - ${close_p:.2f} (Vol {vol_ratio}x)"
            body = (
                f"Dip ${float(d_min):.2f}–${float(d_max):.2f} held → 15m closed > ${float(d_conf):.2f} ({vwap_note}) [{src}]\n"
                f"Order: ${usd_amt:.2f} (~{shares:.4f} sh · Fee ${fee:.2f})\n"
                f"{stop_line}"
            )
            priority, tags = "high", "white_check_mark"
            pos["dip_zone_touched"] = False

    elif mode == "HOLD_PROTECT" and float(pos.get("shares_held", 0)) > 0:
        held = float(pos["shares_held"])
        gav = float(pos["blended_gav"])
        days_held = count_trading_days(pos.get("entry_date"), now_ny)
        open_usd = (close_p - gav) * held
        open_pct = ((close_p - gav) / gav) * 100 if gav > 0 else 0.0
        be_stop = round(gav * 1.0015, 2)
        mid_trail = round(close_p * 0.982, 2)
        tight_trail = round(close_p * 0.988, 2)
        old_stop_str = f"${float(stop_p):.2f} → " if stop_p else ""

        prev_hw = float(pos.get("high_water_price") or 0.0)
        if prev_hw <= 0 or close_p > prev_hw:
            pos["high_water_price"] = round(max(gav, close_p), 2)
            pos["high_water_date"] = today_ny_s
            changed = True
        days_since_peak = count_trading_days(pos.get("high_water_date"), now_ny)

        if stop_p and close_p <= float(stop_p):
            breaches = int(pos.get("stop_breach_count", 0)) + 1
            pos["stop_breach_count"] = breaches
            changed = True
            is_profit_stop = gav > 0 and float(stop_p) > gav
            required_breaches = 1 if is_profit_stop else 2
            disaster_breach = close_p <= round(float(stop_p) * 0.9925, 2)
            if breaches >= required_breaches or disaster_breach:
                reason_lbl = (
                    "Disaster Breach (>0.75%)"
                    if disaster_breach
                    else ("Profit Stop (1/1)" if is_profit_stop else "Stop Confirmed (2/2)")
                )
                title = f"SELL ALL {ticker} - {reason_lbl}"
                body = (
                    f"15m close ${close_p:.2f} ≤ ${float(stop_p):.2f} stop [{src}]\n"
                    f"Order: Sell 100% ({held:.4f} sh · GAV ${gav:.2f})\n"
                    f"Est P&L: {fmt_usd_dkk(open_usd, fx)} ({open_pct:+.1f}%)"
                )
                priority, tags = "high", "rotating_light"
            else:
                title = f"WARN {ticker} (1/2) - Close ${close_p:.2f} <= ${float(stop_p):.2f}"
                body = (
                    f"1st 15m close below ${float(stop_p):.2f} stop · Open: {fmt_usd_dkk(open_usd, fx)} [{src}]\n"
                    f"Action: HOLD — exits only if next 15m bar also closes ≤ ${float(stop_p):.2f}."
                )
                priority, tags = "high", "warning"
        elif int(pos.get("stop_breach_count", 0)) > 0:
            pos["stop_breach_count"] = 0
            changed = True

        past_first_hour = now_ny.time() >= (open_dt + timedelta(minutes=60)).time()

        if gav > 0 and close_p >= round(gav * 1.060, 2) and (not stop_p or tight_trail > float(stop_p)):
            pos["stop_15m_below"] = tight_trail
            locked_usd = (tight_trail - gav) * held
            title = f"TRAIL +6% {ticker} - Stop ${tight_trail:.2f}"
            body = (
                f"{ticker} hit ${close_p:.2f} (+6.0%+ vs ${gav:.2f} GAV) [{src}]\n"
                f"Stop raised: {old_stop_str}${tight_trail:.2f} (-1.2% tight trail)\n"
                f"Locked Profit: {fmt_usd_dkk(locked_usd, fx)}"
            )
            priority, tags = "low", "shield"
        elif gav > 0 and close_p >= round(gav * 1.030, 2) and (not stop_p or mid_trail > float(stop_p)):
            pos["stop_15m_below"] = mid_trail
            locked_usd = (mid_trail - gav) * held
            title = f"TRAIL +3% {ticker} - Stop ${mid_trail:.2f}"
            body = (
                f"{ticker} hit ${close_p:.2f} (+3.0%+ vs ${gav:.2f} GAV) [{src}]\n"
                f"Stop raised: {old_stop_str}${mid_trail:.2f} (-1.8% trail)\n"
                f"Locked Profit: {fmt_usd_dkk(locked_usd, fx)}"
            )
            priority, tags = "low", "shield"
        elif gav > 0 and close_p >= round(gav * 1.015, 2) and (not stop_p or float(stop_p) < be_stop):
            pos["stop_15m_below"] = be_stop
            locked_usd = (be_stop - gav) * held
            title = f"BREAKEVEN {ticker} - Stop ${be_stop:.2f}"
            body = (
                f"{ticker} hit ${close_p:.2f} (+1.5%+ vs ${gav:.2f} GAV) [{src}]\n"
                f"Stop raised: {old_stop_str}${be_stop:.2f} (Breakeven + fee buffer)\n"
                f"Locked Floor: {fmt_usd_dkk(locked_usd, fx)}"
            )
            priority, tags = "low", "shield"
        elif gav > 0 and days_held >= 3 and close_p < round(gav * 1.015, 2) and not pos.get("dead_money_warned") and past_first_hour:
            new_dead_stop = round(min(bar.get("today_lows", [low_p])) * 0.9985, 2)
            pos["dead_money_warned"] = True
            changed = True
            if not stop_p or new_dead_stop > float(stop_p):
                pos["stop_15m_below"] = new_dead_stop
                floor_usd = (new_dead_stop - gav) * held
                title = f"DEAD-MONEY {ticker} (Day {days_held}) - Stop ${new_dead_stop:.2f}"
                body = (
                    f"{ticker} stalled below +1.5% after {days_held}d (Close ${close_p:.2f} vs GAV ${gav:.2f}) [{src}]\n"
                    f"Stop tightened: {old_stop_str}${new_dead_stop:.2f} (Floor {fmt_usd_dkk(floor_usd, fx)})"
                )
                priority, tags = "default", "hourglass_flowing_sand"
        elif gav > 0 and days_held >= 4 and close_p >= round(gav * 1.015, 2) and days_since_peak >= 3 and not pos.get("dead_money_warned") and past_first_hour:
            stall_stop = round(max(min(bar.get("today_lows", [low_p])) * 0.9985, close_p * 0.991), 2)
            pos["dead_money_warned"] = True
            changed = True
            if not stop_p or stall_stop > float(stop_p):
                pos["stop_15m_below"] = stall_stop
                floor_usd = (stall_stop - gav) * held
                title = f"MOMENTUM STALL {ticker} (Peak {days_since_peak}d ago) - Stop ${stall_stop:.2f}"
                body = (
                    f"{ticker} made no new high in {days_since_peak}d (Close ${close_p:.2f} vs Peak ${pos['high_water_price']:.2f}) [{src}]\n"
                    f"Stop tightened: {old_stop_str}${stall_stop:.2f} (Locked {fmt_usd_dkk(floor_usd, fx)})"
                )
                priority, tags = "default", "hourglass_flowing_sand"

    if title and body:
        if send_ntfy(topic, title, body, priority=priority, tags=tags):
            pos["last_alert_bar"] = bar["time"]
        return True
    return changed
