import copy, json, os, pytz, re, requests, sys, time, yfinance as yf
from datetime import datetime, timedelta
import re

PLAYBOOK_FILE, CPH_TZ = "playbook.json", pytz.timezone("Europe/Copenhagen")
GEMINI_API_KEY, GEMINI_MODEL = os.environ.get("GEMINI_API_KEY", ""), "gemini-3.8-flash"
TD_KEY, FH_KEY = os.environ.get("TWELVEDATA_API_KEY", "").strip(), os.environ.get("FINNHUB_API_KEY", "").strip()
NTFY_HOST, TD_HOST, FH_HOST, GEMINI_HOST = "ntfy" + ".sh", "api" + ".twelvedata.com", "finnhub" + ".io", "generativelanguage" + ".googleapis.com"
_TD_CALL_TIMESTAMPS = []

def load_playbook():
    with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f: return json.load(f)

def save_playbook(data):
    with open(PLAYBOOK_FILE, "w", encoding="utf-8") as f: json.dump(data, f, indent=2)

def sync_tranche_budgets(pb):
    acc, positions = pb["account"], pb["positions"]
    total_shares = sum(float(p.get("shares_held", 0) or 0) for p in positions.values())
    if total_shares == 0:
        n_tickers, max_tr, cash = (len(positions) or 3), acc.get("max_tranches", 1), float(acc["cash_usd"])
        acc["total_budget_usd"] = round(cash, 2)
        acc["per_stock_budget_usd"] = round(cash / n_tickers, 2)
        acc["tranche_budget_usd"] = round(cash / (n_tickers * max_tr), 2)
        for p in positions.values(): p["tranche_budget"] = acc["tranche_budget_usd"]
    return acc["tranche_budget_usd"]

def send_ntfy(topic, title, message, priority="default", tags="newspaper"):
    if topic and "YOUR_SECRET" not in topic:
        requests.post(f"https://{NTFY_HOST}/{topic}", data=message.encode("utf-8"), headers={"Title": title, "Priority": priority, "Tags": tags}, timeout=10)

def td_get(path, params):
    if not TD_KEY: return None
    now = time.time()
    _TD_CALL_TIMESTAMPS[:] = [t for t in _TD_CALL_TIMESTAMPS if now - t < 62.0]
    if len(_TD_CALL_TIMESTAMPS) >= 7:
        time.sleep(max(1.0, 62.0 - (now - _TD_CALL_TIMESTAMPS[0])))
    try:
        _TD_CALL_TIMESTAMPS.append(time.time())
        r = requests.get(f"https://{TD_HOST}/{path}", params={**params, "apikey": TD_KEY}, timeout=10).json()
        return r if r.get("status") != "error" else None
    except Exception: return None

def fetch_usd_dkk(fallback=6.95):
    q = td_get("price", {"symbol": "USD/DKK"})
    if q and q.get("price"): return round(float(q["price"]), 4)
    try:
        h = yf.Ticker("DKK=X").history(period="2d")
        if not h.empty: return round(float(h["Close"].iloc[-1]), 4)
    except Exception: pass
    return fallback

def get_market_regime():
    reg = {}
    for m_sym, yf_sym in [("SPY", "SPY"), ("QQQ", "QQQ"), ("VIX", "^VIX")]:
        try:
            h = yf.Ticker(yf_sym).history(period="5d")
            if len(h) >= 2:
                c0, c1 = float(h["Close"].iloc[0]), float(h["Close"].iloc[-1])
                reg[m_sym] = {"last": round(c1, 2), "5d_chg_pct": round(((c1 - c0) / c0) * 100, 2)}
        except Exception: pass
    return reg

def get_news_and_earnings(sym, tk):
    d0 = datetime.now(CPH_TZ).strftime("%Y-%m-%d")
    d_past = (datetime.now(CPH_TZ) - timedelta(days=3)).strftime("%Y-%m-%d")
    d_fut = (datetime.now(CPH_TZ) + timedelta(days=7)).strftime("%Y-%m-%d")
    news, n_src, next_earn = [], "yfinance", None
    if FH_KEY:
        try:
            items = requests.get(f"https://{FH_HOST}/api/v1/company-news", params={"symbol": sym, "from": d_past, "to": d0, "token": FH_KEY}, timeout=10).json()
            if isinstance(items, list) and items: news, n_src = [x["headline"] for x in items[:6] if x.get("headline")], "Finnhub"
            ec = requests.get(f"https://{FH_HOST}/api/v1/calendar/earnings", params={"symbol": sym, "from": d0, "to": d_fut, "token": FH_KEY}, timeout=10).json()
            if isinstance(ec, dict) and ec.get("earningsCalendar"): next_earn = ec["earningsCalendar"][0].get("date")
        except Exception: pass
    if not news:
        for item in (tk.news or [])[:5]:
            c = item.get("content", item)
            t = c.get("title") or item.get("title")
            if t: news.append(t)
    return news, n_src, next_earn

def calc_indicators(daily_bars, intra_bars):
    if len(daily_bars) < 5: return {}
    closes, highs, lows = [b["close"] for b in daily_bars], [b["high"] for b in daily_bars], [b["low"] for b in daily_bars]
    def ema(vals, period):
        k, e = 2 / (period + 1), vals[0]
        for v in vals[1:]: e = v * k + e * (1 - k)
        return round(e, 2)
    trs = [highs[0] - lows[0]] + [max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])) for i in range(1, len(daily_bars))]
    atr_14 = round(sum(trs[-14:]) / min(14, len(trs)), 2)
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))][-14:]
    avg_g = sum(d for d in deltas if d > 0) / 14 if deltas else 0
    avg_l = sum(-d for d in deltas if d < 0) / 14 if deltas else 0
    rsi_14 = round(100 - (100 / (1 + (avg_g / avg_l))), 1) if avg_l > 0 else 100.0
    atr_15m, ema_15m_20 = None, None
    if len(intra_bars) >= 5:
        ic, ih, il = [b["close"] for b in intra_bars], [b["high"] for b in intra_bars], [b["low"] for b in intra_bars]
        itrs = [ih[0] - il[0]] + [max(ih[i] - il[i], abs(ih[i] - ic[i - 1]), abs(il[i] - ic[i - 1])) for i in range(1, len(intra_bars))]
        atr_15m, ema_15m_20 = round(sum(itrs[-14:]) / min(14, len(itrs)), 2), ema(ic[-25:], 20)
    return {
        "daily_atr_14": atr_14,
        "daily_atr_pct": round((atr_14 / closes[-1]) * 100, 2) if closes[-1] else 0,
        "daily_ema_20": ema(closes[-30:], 20),
        "daily_sma_50": round(sum(closes[-50:]) / len(closes[-50:]), 2),
        "daily_rsi_14": rsi_14,
        "swing_10d_high": round(max(highs[-10:]), 2),
        "swing_10d_low": round(min(lows[-10:]), 2),
        "intra_15m_atr_14": atr_15m,
        "intra_15m_ema_20": ema_15m_20,
    }

def gather_market_context(tickers):
    context = {"_macro_regime": get_market_regime()}
    for sym in tickers:
        tk = yf.Ticker(sym)
        td_d = td_get("time_series", {"symbol": sym, "interval": "1day", "outputsize": 60})
        td_i = td_get("time_series", {"symbol": sym, "interval": "15min", "outputsize": 40, "prepost": "true"})
        all_days, intra_bars, p_src = [], [], "TwelveData"
        if td_d and td_d.get("values"):
            for v in reversed(td_d["values"]):
                all_days.append({"date": v["datetime"], "open": round(float(v["open"]), 2), "high": round(float(v["high"]), 2), "low": round(float(v["low"]), 2), "close": round(float(v["close"]), 2), "volume": int(float(v.get("volume") or 0))})
        else:
            p_src = "yfinance"
            for idx, row in tk.history(period="3mo", interval="1d", prepost=True).iterrows():
                all_days.append({"date": str(idx.date()), "open": round(float(row["Open"]), 2), "high": round(float(row["High"]), 2), "low": round(float(row["Low"]), 2), "close": round(float(row["Close"]), 2), "volume": int(row["Volume"])})
        if td_i and td_i.get("values"):
            for v in reversed(td_i["values"]):
                intra_bars.append({"open": round(float(v["open"]), 2), "high": round(float(v["high"]), 2), "low": round(float(v["low"]), 2), "close": round(float(v["close"]), 2)})
            latest_px = intra_bars[-1]["close"] if intra_bars else (all_days[-1]["close"] if all_days else None)
        else:
            intra = tk.history(period="3d", interval="15m", prepost=True)
            for _, row in intra.tail(40).iterrows():
                intra_bars.append({"open": round(float(row["Open"]), 2), "high": round(float(row["High"]), 2), "low": round(float(row["Low"]), 2), "close": round(float(row["Close"]), 2)})
            latest_px = intra_bars[-1]["close"] if intra_bars else (all_days[-1]["close"] if all_days else None)

        pm_high = round(max(b["high"] for b in intra_bars[-24:]), 2) if intra_bars else None
        pm_low = round(min(b["low"] for b in intra_bars[-24:]), 2) if intra_bars else None
        headlines, n_src, next_earn = get_news_and_earnings(sym, tk)
        context[sym] = {
            "price_source": p_src,
            "news_source": n_src,
            "next_earnings_within_7d": next_earn,
            "latest_price_incl_premarket": latest_px,
            "recent_24bar_high": pm_high,
            "recent_24bar_low": pm_low,
            "technical_indicators": calc_indicators(all_days, intra_bars),
            "last_5_daily_bars": all_days[-5:],
            "recent_headlines": headlines,
        }
    return context

def build_response_schema(tickers):
    props = {}
    for sym in tickers:
        props[sym] = {
            "type": "OBJECT",
            "properties": {
                "mode": {"type": "STRING", "enum": ["NO_TRADE_EVENT_HOLD", "ACTIVE_WATCH", "HOLD_PROTECT"]},
                "reason": {"type": "STRING"},
                "watch_zones": {"type": "ARRAY", "items": {"type": "NUMBER"}},
                "dip_zone_min": {"type": "NUMBER", "nullable": True},
                "dip_zone_max": {"type": "NUMBER", "nullable": True},
                "dip_confirm_15m_close_above": {"type": "NUMBER", "nullable": True},
                "stop_15m_below": {"type": "NUMBER", "nullable": True},
            },
            "required": ["mode", "reason", "watch_zones", "dip_zone_min", "dip_zone_max", "dip_confirm_15m_close_above", "stop_15m_below"],
        }
    return {
        "type": "OBJECT",
        "properties": {
            "daily_brief": {"type": "STRING"},
            "positions": {"type": "OBJECT", "properties": props, "required": tickers},
        },
        "required": ["daily_brief", "positions"],
    }

WEEKEND_GAP_TICKERS = {"COIN", "HOOD", "MSTR", "MARA", "RIOT", "CLSK", "IBIT", "ETHA", "BITO"}

def call_gemini_strategist(pb, market_data, now_cph):
    if not GEMINI_API_KEY: raise RuntimeError("GEMINI_API_KEY missing.")
    tickers, acct = list(pb["positions"].keys()), pb["account"]
    max_tr, is_friday = acct.get("max_tranches", 1), (now_cph.weekday() == 4)
    friday_rule = (
        "TODAY IS FRIDAY (OVER-WEEKEND HOLD EVALUATION): Keep the top 1-2 lower-weekend-risk non-crypto tickers "
        "in ACTIVE_WATCH with clean levels for a full 1-tranche entry, while setting 24/7 crypto-exposed tickers (COIN, HOOD) "
        "to NO_TRADE_EVENT_HOLD with reason starting 'Friday weekend-gap hold:' so they resume Monday. "
    ) if is_friday else ""
    sys_rules = (
        f"Quantitative dip-buying swing-trading strategist for Copenhagen trader on Pluto.markets. "
        f"Time: {now_cph.strftime('%Y-%m-%d %H:%M %Z')}. USD/DKK={acct['usd_dkk_rate']}. "
        f"Equity ${acct['total_budget_usd']:.2f} | Cash ${acct.get('cash_usd', acct['total_budget_usd']):.2f} | "
        f"Single-Tranche Size ${acct['tranche_budget_usd']:.2f} (max {max_tr}/stock, 100% full entry on confirmation). US regular entry window 16:00-22:10 CET. "
        f"Exits are managed 100% by an automated progressive trailing stop (+1.5% breakeven+fee ratchet -> +3.0% 1.8% trail -> +6.0% 1.2% tight trail, plus 2-bar stop confirmation and 3-day dead-money check) with NO fixed profit target; "
        f"focus strictly on clean dip entries with strong upside runway and volatility-calibrated invalidation. "
        f"Anchor all levels strictly to technical_indicators (daily_ema_20, daily_sma_50, daily_atr_14, daily_rsi_14, swing_10d_high/low, intra_15m_atr_14, intra_15m_ema_20): "
        f"1) dip_zone_min..dip_zone_max: anchor to daily_ema_20, daily_sma_50, or swing_10d_low support, width ~0.4x-0.6x daily_atr_14. "
        f"2) dip_confirm_15m_close_above: MUST be strictly above dip_zone_max by at least 0.35x-0.6x intra_15m_atr_14 (aligned with intra_15m_ema_20 reclaim). "
        f"3) stop_15m_below: place ~0.55x daily_atr_14 (or 1.35x intra_15m_atr_14) below dip_confirm_15m_close_above and strictly below dip_zone_min support. "
        f"Factor _macro_regime (SPY, QQQ, VIX): if VIX > 22 or QQQ 5d_chg_pct < -2%, favor deeper dip zones near daily_sma_50/swing_10d_low. "
        f"If next_earnings_within_7d is within 2 trading days and shares_held == 0, set NO_TRADE_EVENT_HOLD. "
        f"If shares_held > 0 keep HOLD_PROTECT, enforce breakeven+fee lock (GAV * 1.0015) once price >= GAV * 1.015, and NEVER lower stop_15m_below. "
        f"Re-evaluate any existing NO_TRADE_EVENT_HOLD daily against current date ({now_cph.strftime('%Y-%m-%d')}) and recent_headlines: "
        f"keep NO_TRADE_EVENT_HOLD ONLY if a binary catalyst/deadline is still upcoming within 48h or a new delay headline appears; "
        f"once passed without delay, lift hold to ACTIVE_WATCH with fresh levels. "
        f"{friday_rule}Keep daily_brief < 600 chars."
    )
    body = {
        "systemInstruction": {"parts": [{"text": sys_rules}]},
        "contents": [{"parts": [{"text": json.dumps({"current_playbook": pb, "market_data": market_data})}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseSchema": build_response_schema(tickers)},
    }
    resp, last_err = None, None
    models_to_try = list(dict.fromkeys([
        GEMINI_MODEL,
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
    ]))
    for m in models_to_try:
        for attempt in range(3):
            try:
                r = requests.post(f"https://{GEMINI_HOST}/v1beta/models/{m}:generateContent?key={GEMINI_API_KEY}", json=body, timeout=90)
                resp = r
                if r.status_code == 200: return json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                if r.status_code in (429, 500, 502, 503, 504): time.sleep(4 * (attempt + 1)); continue
                break
            except requests.RequestException as e: last_err = e; time.sleep(3)
    if resp is None: raise last_err
    raise RuntimeError(f"Gemini API failed ({resp.status_code}): {resp.text[:300]}")

def merge_with_guardrails(pb, ai_res, market_data=None, now_cph=None, target_ticker=None):
    if not ai_res or "positions" not in ai_res:
        return pb
    today_s = now_cph.strftime("%Y-%m-%d") if now_cph else datetime.now(CPH_TZ).strftime("%Y-%m-%d")

    friday_allowed = set()
    if now_cph and now_cph.weekday() == 4:
        scored = []
        for s in ai_res["positions"].keys():
            if s in WEEKEND_GAP_TICKERS or float(pb["positions"].get(s, {}).get("shares_held", 0) or 0) > 0:
                continue
            s_ind = (market_data or {}).get(s, {}).get("technical_indicators", {})
            s_atr = float(s_ind.get("daily_atr_pct") or 5.0)
            s_px = float((market_data or {}).get(s, {}).get("latest_price_incl_premarket") or 0)
            s_ema20 = float(s_ind.get("daily_ema_20") or 0)
            scored.append(((10.0 - s_atr) + (1.5 if (s_px > s_ema20 > 0) else 0.0), s))
        scored.sort(reverse=True)
        friday_allowed = {s for _, s in scored[:2]}

    for sym, new_p in ai_res["positions"].items():
        if (target_ticker and sym != target_ticker) or sym not in pb.get("positions", {}):
            continue
        cur = pb["positions"][sym]
        held = float(cur.get("shares_held", 0) or 0)
        gav = float(cur.get("blended_gav", 0) or 0)
        ind = (market_data or {}).get(sym, {}).get("technical_indicators", {})
        latest_px = float((market_data or {}).get(sym, {}).get("latest_price_incl_premarket") or cur.get("last_price") or 0)
        d_atr = float(ind.get("daily_atr_14") or 0)
        m_atr = float(ind.get("intra_15m_atr_14") or (d_atr * 0.25))

        cur["reason"] = new_p.get("reason", cur.get("reason", ""))
        cur["watch_zones"] = new_p.get("watch_zones", cur.get("watch_zones", []))

        dmin = new_p.get("dip_zone_min")
        dmax = new_p.get("dip_zone_max")
        dconf = new_p.get("dip_confirm_15m_close_above")
        new_stop = new_p.get("stop_15m_below")

        for legacy_k in ("profit_target", "breakout_15m_close_above", "breakout_stop_15m_below"):
            cur.pop(legacy_k, None)

        if held > 0:
            cur["mode"] = "HOLD_PROTECT"
            if not cur.get("entry_date"):
                cur["entry_date"] = today_s
            old_stop = cur.get("stop_15m_below")
            floor_candidates = [float(old_stop)] if old_stop is not None else []
            if new_stop is not None:
                floor_candidates.append(round(float(new_stop), 2))
            m_reason = re.search(
                r"(?:stop|trail(?:ing)?)\s+(?:ratcheted|raised|moved|set|at|to)\s+(?:to\s+)?\$?(\d+(?:\.\d+)?)",
                cur["reason"],
                re.IGNORECASE,
            )
            if m_reason:
                stated_stop = round(float(m_reason.group(1)), 2)
                if latest_px <= 0 or stated_stop < latest_px:
                    floor_candidates.append(stated_stop)
            if gav > 0 and latest_px >= gav * 1.015:
                floor_candidates.append(round(gav * 1.0015, 2))
            if floor_candidates:
                cur["stop_15m_below"] = max(floor_candidates)
        else:
            if dmin is not None and dmax is not None:
                dmin, dmax = min(float(dmin), float(dmax)), max(float(dmin), float(dmax))
                min_buf = max(0.05, round(m_atr * 0.35, 2)) if m_atr > 0 else round(dmax * 0.004, 2)
                if dconf is None or float(dconf) < dmax + min_buf:
                    dconf = round(dmax + min_buf, 2)
                else:
                    dconf = round(float(dconf), 2)

                if new_stop is not None:
                    atr_stop_dist = max(d_atr * 0.55, m_atr * 1.35) if (d_atr > 0 or m_atr > 0) else (dconf * 0.02)
                    max_stop_dist = min(max(atr_stop_dist, dconf * 0.014), dconf * 0.035)
                    pct_floor = round(dconf - max_stop_dist, 2)
                    pct_ceiling = round(min(dmin - 0.15, dconf * 0.9860), 2)
                    if pct_ceiling < pct_floor:
                        pct_ceiling = pct_floor
                    new_stop = round(max(pct_floor, min(float(new_stop), pct_ceiling)), 2)

            cur["dip_zone_min"] = dmin
            cur["dip_zone_max"] = dmax
            cur["dip_confirm_15m_close_above"] = dconf

            proposed_mode = new_p.get("mode", "ACTIVE_WATCH")
            d_atr_pct = float(ind.get("daily_atr_pct") or 0)
            if now_cph and now_cph.weekday() == 4:
                if sym in friday_allowed:
                    if proposed_mode == "NO_TRADE_EVENT_HOLD" and "weekend" in cur["reason"].lower():
                        proposed_mode = "ACTIVE_WATCH"
                else:
                    proposed_mode = "NO_TRADE_EVENT_HOLD"
                    if "friday weekend-gap hold" not in cur["reason"].lower():
                        cur["reason"] = f"Friday weekend-gap hold (ATR {d_atr_pct:.1f}% / weekend exposure) — resumes Monday. " + cur["reason"]
            cur["mode"] = proposed_mode if proposed_mode in ("ACTIVE_WATCH", "NO_TRADE_EVENT_HOLD") else "ACTIVE_WATCH"
            cur["stop_15m_below"] = float(new_stop) if new_stop is not None else None
            cur["dip_zone_touched"] = False
            cur["stop_breach_count"] = 0
            cur["dead_money_warned"] = False
            cur["last_alert_bar"] = ""

    return pb

if __name__ == "__main__":
    now_cph, force = datetime.now(CPH_TZ), "--force" in sys.argv
    only_tk = sys.argv[sys.argv.index("--ticker") + 1].strip().upper() if ("--ticker" in sys.argv and sys.argv.index("--ticker") + 1 < len(sys.argv)) else None
    if only_tk: force = True
    today_s = now_cph.strftime("%Y-%m-%d")
    if not force and (now_cph.weekday() >= 5 or now_cph.hour != 15): sys.exit(0)
    pb = load_playbook()
    cur_ym = now_cph.strftime("%Y-%m")
    if pb["account"].get("volume_month") != cur_ym:
        pb["account"].update({"volume_month": cur_ym, "monthly_volume_dkk": 0.0})
    if not force and pb["account"].get("last_brief_date") == today_s: sys.exit(0)

    fx = fetch_usd_dkk(pb["account"].get("usd_dkk_rate", 6.95))
    pb["account"]["usd_dkk_rate"] = fx
    if pb["account"].get("cash_dkk_bal") is not None:
        pb["account"]["cash_usd"] = round(pb["account"].get("cash_usd_bal", 0) + (pb["account"].get("cash_dkk_bal", 0) / fx), 2)
    sync_tranche_budgets(pb)

    if only_tk:
        target_list = [t.strip() for t in only_tk.split(",") if t.strip() in pb["positions"]]
        if not target_list: sys.exit(0)
        sub_pb = copy.deepcopy(pb); sub_pb["positions"] = {t: pb["positions"][t] for t in target_list}
        mdata = gather_market_context(target_list)
        ai_res = call_gemini_strategist(sub_pb, mdata, now_cph)
        for t in target_list:
            pb = merge_with_guardrails(pb, ai_res, mdata, now_cph, target_ticker=t)
            
        for sym, pos in pb.get("positions", {}).items():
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

        save_playbook(pb)
        lbl = ", ".join(target_list)
        summary = " | ".join(f"{t}: {ai_res['positions'][t]['reason']}" for t in target_list)
        send_ntfy(pb["ntfy"]["topic"], f"New Ticker Ready: {lbl}", summary[:1000], priority="default", tags="sparkles")
    else:
        mdata = gather_market_context(list(pb["positions"].keys()))
        ai_res = call_gemini_strategist(pb, mdata, now_cph)
        upd = merge_with_guardrails(pb, ai_res, mdata, now_cph)
        upd["account"]["last_brief_date"] = today_s

        for sym, pos in pb.get("positions", {}).items():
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
        
        save_playbook(upd)
        srcs = "/".join(sorted({f"{v['price_source']}+{v['news_source']}" for k, v in mdata.items() if not k.startswith("_")}))
        send_ntfy(pb["ntfy"]["topic"], f"Pluto Sync ({now_cph.strftime('%a %d %b')} | FX {upd['account']['usd_dkk_rate']} | {srcs})", ai_res["daily_brief"], priority="default", tags="chart_with_upwards_trend")
