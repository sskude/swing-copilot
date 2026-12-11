import copy, json, os, pytz, requests, sys, yfinance as yf
from datetime import datetime, timedelta
PLAYBOOK_FILE, CPH_TZ = "playbook.json", pytz.timezone("Europe/Copenhagen")
GEMINI_API_KEY, GEMINI_MODEL = os.environ.get("GEMINI_API_KEY", ""), "gemini-3.5-flash-lite"
TD_KEY, FH_KEY = os.environ.get("TWELVEDATA_API_KEY", "").strip(), os.environ.get("FINNHUB_API_KEY", "").strip()
NTFY_HOST, TD_HOST, FH_HOST, GEMINI_HOST = "ntfy" + ".sh", "api" + ".twelvedata.com", "finnhub" + ".io", "generativelanguage" + ".googleapis.com"
def load_playbook():
    with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f: return json.load(f)
def sync_tranche_budgets(pb):
    acc = pb["account"]
    positions = pb["positions"]
    total_shares = sum(p.get("shares_held", 0) for p in positions.values())

    if total_shares == 0:
        n_tickers = len(positions) or 3
        max_tr = acc.get("max_tranches", 2)
        cash = acc["cash_usd"]
        acc["total_budget_usd"] = round(cash, 2)
        acc["per_stock_budget_usd"] = round(cash / n_tickers, 2)
        acc["tranche_budget_usd"] = round(cash / (n_tickers * max_tr), 2)
        for p in positions.values():
            p["tranche_budget"] = acc["tranche_budget_usd"]

    return acc["tranche_budget_usd"]
def save_playbook(data):
    with open(PLAYBOOK_FILE, "w", encoding="utf-8") as f: json.dump(data, f, indent=2)
def send_ntfy(topic, title, message, priority="default", tags="newspaper"):
    if topic: requests.post(f"https://{NTFY_HOST}/{topic}", data=message.encode("utf-8"), headers={"Title": title, "Priority": priority, "Tags": tags}, timeout=10)
def td_get(path, params):
    if not TD_KEY: return None
    try:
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
def gather_market_context(tickers):
    context = {"_macro_regime": get_market_regime()}
    for sym in tickers:
        tk = yf.Ticker(sym)
        td_d = td_get("time_series", {"symbol": sym, "interval": "1day", "outputsize": 10})
        td_i = td_get("time_series", {"symbol": sym, "interval": "15min", "outputsize": 24, "prepost": "true"})
        td_q = td_get("quote", {"symbol": sym, "prepost": "true"})
        recent_days, p_src = [], "TwelveData"
        if td_d and td_d.get("values"):
            for v in reversed(td_d["values"][:5]):
                recent_days.append({"date": v["datetime"], "open": round(float(v["open"]), 2), "high": round(float(v["high"]), 2), "low": round(float(v["low"]), 2), "close": round(float(v["close"]), 2), "volume": int(float(v.get("volume") or 0))})
        else:
            p_src = "yfinance"
            for idx, row in tk.history(period="10d", interval="1d", prepost=True).tail(5).iterrows():
                recent_days.append({"date": str(idx.date()), "open": round(float(row["Open"]), 2), "high": round(float(row["High"]), 2), "low": round(float(row["Low"]), 2), "close": round(float(row["Close"]), 2), "volume": int(row["Volume"])})
        if td_i and td_i.get("values"):
            vals = td_i["values"]
            latest_px = round(float(td_q["close"]), 2) if (td_q and td_q.get("close")) else round(float(vals[0]["close"]), 2)
            pm_high, pm_low = round(max(float(v["high"]) for v in vals), 2), round(min(float(v["low"]) for v in vals), 2)
        else:
            intra = tk.history(period="2d", interval="15m", prepost=True)
            latest_px = round(float(intra["Close"].iloc[-1]), 2) if not intra.empty else (recent_days[-1]["close"] if recent_days else None)
            pm_high = round(float(intra.tail(24)["High"].max()), 2) if not intra.empty else None
            pm_low = round(float(intra.tail(24)["Low"].min()), 2) if not intra.empty else None
        headlines, n_src, next_earn = get_news_and_earnings(sym, tk)
        context[sym] = {"price_source": p_src, "news_source": n_src, "next_earnings_within_7d": next_earn, "latest_price_incl_premarket": latest_px, "recent_24bar_high": pm_high, "recent_24bar_low": pm_low, "last_5_daily_bars": recent_days, "recent_headlines": headlines}
    return context
def build_response_schema(tickers):
    props = {}
    for sym in tickers:
        props[sym] = {"type": "OBJECT", "properties": {"mode": {"type": "STRING", "enum": ["NO_TRADE_EVENT_HOLD", "ACTIVE_WATCH", "HOLD_PROTECT"]}, "reason": {"type": "STRING"}, "watch_zones": {"type": "ARRAY", "items": {"type": "NUMBER"}}, "dip_zone_min": {"type": "NUMBER", "nullable": True}, "dip_zone_max": {"type": "NUMBER", "nullable": True}, "dip_confirm_15m_close_above": {"type": "NUMBER", "nullable": True}, "breakout_15m_close_above": {"type": "NUMBER", "nullable": True}, "stop_15m_below": {"type": "NUMBER", "nullable": True}, "breakout_stop_15m_below": {"type": "NUMBER", "nullable": True}, "profit_target": {"type": "NUMBER", "nullable": True}}, "required": ["mode", "reason", "watch_zones", "dip_zone_min", "dip_zone_max", "dip_confirm_15m_close_above", "breakout_15m_close_above", "stop_15m_below", "breakout_stop_15m_below", "profit_target"]}
    return {"type": "OBJECT", "properties": {"daily_brief": {"type": "STRING"}, "positions": {"type": "OBJECT", "properties": props, "required": tickers}}, "required": ["daily_brief", "positions"]}
def call_gemini_strategist(pb, market_data, now_cph):
    if not GEMINI_API_KEY: raise RuntimeError("GEMINI_API_KEY missing.")
    tickers, acct = list(pb["positions"].keys()), pb["account"]
    sys_rules = (
        f"Autonomous swing-trading strategist for Copenhagen trader on Pluto.markets. "
        f"Time: {now_cph.strftime('%Y-%m-%d %H:%M %Z')}. USD/DKK={acct['usd_dkk_rate']}. "
        f"Fractional USD orders; $0 fee up to {acct.get('monthly_free_cap_dkk', 20000)} DKK/mo "
        f"({acct.get('monthly_volume_dkk', 0)} used), then 0.03%. "
        f"Equity ${acct['total_budget_usd']:.2f} | Cash ${acct.get('cash_usd', acct['total_budget_usd']):.2f} | "
        f"Tranche ${acct['tranche_budget_usd']:.2f} (max 2/stock). US regular hours 15:30-22:00 CET. "
        f"Factor _macro_regime (SPY, QQQ, VIX): if VIX > 22 or QQQ 5d_chg_pct < -2%, favor conservative dip zones over breakouts. "
        f"Set stop_15m_below and breakout_stop_15m_below (~1.5-2.5% below breakout). "
        f"If next_earnings_within_7d is within 2 trading days and shares_held == 0, set NO_TRADE_EVENT_HOLD. "
        f"If shares_held > 0 keep HOLD_PROTECT and NEVER lower stop_15m_below. "
        f"Re-evaluate any existing NO_TRADE_EVENT_HOLD daily against current date ({now_cph.strftime('%Y-%m-%d')}) and recent_headlines: "
        f"keep NO_TRADE_EVENT_HOLD ONLY if a binary catalyst/deadline (e.g., SEC filing deadline or congressional hearing) is still upcoming within 48h or a new delay headline appears; "
        f"once the scheduled event date has passed without a new delay headline, automatically lift the hold to ACTIVE_WATCH with fresh dip/breakout levels. "
        f"Keep daily_brief < 600 chars."
    )
    body = {"systemInstruction": {"parts": [{"text": sys_rules}]}, "contents": [{"parts": [{"text": json.dumps({"current_playbook": pb, "market_data": market_data})}]}], "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json", "responseSchema": build_response_schema(tickers)}}
    resp = None
    for m in [GEMINI_MODEL, "gemini-3.5-flash", "gemini-2.5-flash-lite"]:
        r = requests.post(f"https://{GEMINI_HOST}/v1beta/models/{m}:generateContent?key={GEMINI_API_KEY}", json=body, timeout=90)
        resp = r
        if r.status_code == 200: break
    resp.raise_for_status()
    return json.loads(resp.json()["candidates"][0]["content"]["parts"][0]["text"])
def merge_with_guardrails(pb, ai_res, target_ticker=None):
    if not ai_res or "positions" not in ai_res:
        return pb
    for sym, new_p in ai_res["positions"].items():
        if target_ticker and sym != target_ticker:
            continue
        if sym not in pb.get("positions", {}):
            continue
        cur = pb["positions"][sym]
        held = float(cur.get("shares_held", 0) or 0)
        gav = float(cur.get("blended_gav", 0) or 0)

        cur["reason"] = new_p.get("reason", cur.get("reason", ""))
        cur["watch_zones"] = new_p.get("watch_zones", cur.get("watch_zones", []))
        cur["dip_zone_min"] = new_p.get("dip_zone_min")
        cur["dip_zone_max"] = new_p.get("dip_zone_max")
        cur["dip_confirm_15m_close_above"] = new_p.get("dip_confirm_15m_close_above")
        cur["breakout_15m_close_above"] = new_p.get("breakout_15m_close_above")
        cur["breakout_stop_15m_below"] = new_p.get("breakout_stop_15m_below")
        cur["profit_target"] = new_p.get("profit_target")

        new_stop = new_p.get("stop_15m_below")
        if held > 0:
            cur["mode"] = "HOLD_PROTECT"
            old_stop = cur.get("stop_15m_below")
            if new_stop is not None:
                if old_stop is not None and gav > 0:
                    cur["stop_15m_below"] = max(float(old_stop), float(new_stop))
                else:
                    cur["stop_15m_below"] = float(new_stop)
        else:
            proposed_mode = new_p.get("mode", "ACTIVE_WATCH")
            cur["mode"] = proposed_mode if proposed_mode in ("ACTIVE_WATCH", "NO_TRADE_EVENT_HOLD") else "ACTIVE_WATCH"
            cur["stop_15m_below"] = float(new_stop) if new_stop is not None else None

        # Reset two-step dip state & bar lock whenever fresh levels are applied
        cur["dip_zone_touched"] = False
        cur["last_alert_bar"] = ""

    return pb
if __name__ == "__main__":
    now_cph, force = datetime.now(CPH_TZ), "--force" in sys.argv
    only_tk = None
    if "--ticker" in sys.argv:
        idx = sys.argv.index("--ticker")
        if idx + 1 < len(sys.argv):
            only_tk = sys.argv[idx + 1].strip().upper()
            force = True

    today_s = now_cph.strftime("%Y-%m-%d")
    if not force and (now_cph.weekday() >= 5 or now_cph.hour != 15):
        sys.exit(0)
    pb = load_playbook()
    if not force and pb["account"].get("last_brief_date") == today_s:
        sys.exit(0)

    # 1. Refresh live USD/DKK FX rate and recalculate total USD cash
    fx = fetch_usd_dkk(pb["account"].get("usd_dkk_rate", 6.95))
    pb["account"]["usd_dkk_rate"] = fx
    if pb["account"].get("cash_dkk_bal") is not None:
        usd_bal = pb["account"].get("cash_usd_bal", 0)
        dkk_bal = pb["account"].get("cash_dkk_bal", 0)
        pb["account"]["cash_usd"] = round(usd_bal + (dkk_bal / fx), 2)

    # 2. Recalculate tranche budgets ONLY if 100% flat (0 shares held across all tickers)
    sync_tranche_budgets(pb)

    if only_tk:
        if only_tk not in pb["positions"]:
            sys.exit(0)
        sub_pb = copy.deepcopy(pb)
        sub_pb["positions"] = {only_tk: pb["positions"][only_tk]}
        mdata = gather_market_context([only_tk])
        ai_res = call_gemini_strategist(sub_pb, mdata, now_cph)
        upd = merge_with_guardrails(pb, ai_res)
        save_playbook(upd)
        src = f"{mdata[only_tk]['price_source']}+{mdata[only_tk]['news_source']}"
        send_ntfy(pb["ntfy"]["topic"], f"New Ticker Ready: {only_tk} ({src})", ai_res["positions"][only_tk]["reason"], priority="default", tags="sparkles")
    else:
        mdata = gather_market_context(list(pb["positions"].keys()))
        ai_res = call_gemini_strategist(pb, mdata, now_cph)
        upd = merge_with_guardrails(pb, ai_res)
        upd["account"]["last_brief_date"] = today_s
        save_playbook(upd)
        srcs = "/".join(sorted({f"{v['price_source']}+{v['news_source']}" for k, v in mdata.items() if not k.startswith("_")}))
        send_ntfy(pb["ntfy"]["topic"], f"Pluto Sync ({now_cph.strftime('%a %d %b')} | FX {upd['account']['usd_dkk_rate']} | {srcs})", ai_res["daily_brief"], priority="default", tags="chart_with_upwards_trend")
