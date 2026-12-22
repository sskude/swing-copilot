import time
from datetime import datetime, timedelta
import requests
import yfinance as yf

from copilot.config import CPH_TZ, FH_HOST, FH_KEY, TD_HOST, TD_KEY
from copilot.indicators import calc_strategist_indicators

_TD_CALL_TIMESTAMPS = []

def td_get(path, params):
    if not TD_KEY:
        return None
    now = time.time()
    _TD_CALL_TIMESTAMPS[:] = [t for t in _TD_CALL_TIMESTAMPS if now - t < 62.0]
    if len(_TD_CALL_TIMESTAMPS) >= 7:
        time.sleep(max(1.0, 62.0 - (now - _TD_CALL_TIMESTAMPS[0])))
    try:
        _TD_CALL_TIMESTAMPS.append(time.time())
        r = requests.get(f"https://{TD_HOST}/{path}", params={**params, "apikey": TD_KEY}, timeout=10).json()
        return r if r.get("status") != "error" else None
    except Exception:
        return None

def fetch_usd_dkk(fallback=6.95):
    q = td_get("price", {"symbol": "USD/DKK"})
    if q and q.get("price"):
        return round(float(q["price"]), 4)
    try:
        h = yf.Ticker("DKK=X").history(period="2d")
        if not h.empty:
            return round(float(h["Close"].iloc[-1]), 4)
    except Exception:
        pass
    return fallback

def get_market_regime():
    reg = {}
    for m_sym, yf_sym in [("SPY", "SPY"), ("QQQ", "QQQ"), ("VIX", "^VIX")]:
        try:
            h = yf.Ticker(yf_sym).history(period="5d")
            if len(h) >= 2:
                c0, c1 = float(h["Close"].iloc[0]), float(h["Close"].iloc[-1])
                reg[m_sym] = {"last": round(c1, 2), "5d_chg_pct": round(((c1 - c0) / c0) * 100, 2)}
        except Exception:
            pass
    return reg

def get_news_and_earnings(sym, tk):
    now_cph = datetime.now(CPH_TZ)
    d0 = now_cph.strftime("%Y-%m-%d")
    d_past = (now_cph - timedelta(days=3)).strftime("%Y-%m-%d")
    d_fut = (now_cph + timedelta(days=7)).strftime("%Y-%m-%d")
    news, n_src, next_earn = [], "yfinance", None
    if FH_KEY:
        try:
            items = requests.get(
                f"https://{FH_HOST}/api/v1/company-news",
                params={"symbol": sym, "from": d_past, "to": d0, "token": FH_KEY},
                timeout=10,
            ).json()
            if isinstance(items, list) and items:
                news = [x["headline"] for x in items[:6] if x.get("headline")]
                n_src = "Finnhub"
            ec = requests.get(
                f"https://{FH_HOST}/api/v1/calendar/earnings",
                params={"symbol": sym, "from": d0, "to": d_fut, "token": FH_KEY},
                timeout=10,
            ).json()
            if isinstance(ec, dict) and ec.get("earningsCalendar"):
                next_earn = ec["earningsCalendar"][0].get("date")
        except Exception:
            pass
    if not news:
        for item in (tk.news or [])[:5]:
            c = item.get("content", item)
            t = c.get("title") or item.get("title")
            if t:
                news.append(t)
    return news, n_src, next_earn

def gather_market_context(tickers):
    context = {"_macro_regime": get_market_regime()}
    for sym in tickers:
        tk = yf.Ticker(sym)
        td_d = td_get("time_series", {"symbol": sym, "interval": "1day", "outputsize": 60})
        td_i = td_get("time_series", {"symbol": sym, "interval": "15min", "outputsize": 40, "prepost": "true"})
        all_days, intra_bars, p_src = [], [], "TwelveData"

        if td_d and td_d.get("values"):
            for v in reversed(td_d["values"]):
                all_days.append({
                    "date": v["datetime"],
                    "open": round(float(v["open"]), 2),
                    "high": round(float(v["high"]), 2),
                    "low": round(float(v["low"]), 2),
                    "close": round(float(v["close"]), 2),
                    "volume": int(float(v.get("volume") or 0)),
                })
        else:
            p_src = "yfinance"
            for idx, row in tk.history(period="3mo", interval="1d", prepost=True).iterrows():
                all_days.append({
                    "date": str(idx.date()),
                    "open": round(float(row["Open"]), 2),
                    "high": round(float(row["High"]), 2),
                    "low": round(float(row["Low"]), 2),
                    "close": round(float(row["Close"]), 2),
                    "volume": int(row["Volume"]),
                })

        if td_i and td_i.get("values"):
            for v in reversed(td_i["values"]):
                intra_bars.append({
                    "open": round(float(v["open"]), 2),
                    "high": round(float(v["high"]), 2),
                    "low": round(float(v["low"]), 2),
                    "close": round(float(v["close"]), 2),
                })
        else:
            intra = tk.history(period="3d", interval="15m", prepost=True)
            for _, row in intra.tail(40).iterrows():
                intra_bars.append({
                    "open": round(float(row["Open"]), 2),
                    "high": round(float(row["High"]), 2),
                    "low": round(float(row["Low"]), 2),
                    "close": round(float(row["Close"]), 2),
                })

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
            "technical_indicators": calc_strategist_indicators(all_days, intra_bars),
            "last_5_daily_bars": all_days[-5:],
            "recent_headlines": headlines,
        }
    return context
