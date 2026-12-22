import time
from datetime import datetime, time as dt_time, timedelta
import requests
import yfinance as yf

from copilot.config import CPH_TZ, FH_HOST, FH_KEY, NY_TZ, TD_HOST, TD_KEY
from copilot.indicators import calc_strategist_indicators, compute_session_vwap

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
        if r.get("status") == "error":
            print(f"[TwelveData] API error on {path} ({params.get('symbol')}): {r.get('message')}")
            return None
        return r
    except Exception as e:
        print(f"[TwelveData] Request failed on {path} ({params.get('symbol')}): {e}")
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

def is_closed_rth_bar(bar_dt_ny, now_ny):
    return (
        bar_dt_ny.date() == now_ny.date()
        and dt_time(9, 30) <= bar_dt_ny.time() <= dt_time(15, 45)
        and (bar_dt_ny + timedelta(minutes=15)) <= now_ny
    )

def get_bar_td(ticker):
    if not TD_KEY:
        return None
    try:
        now_ny = datetime.now(NY_TZ)
        resp = td_get(
            "time_series",
            {
                "symbol": ticker,
                "interval": "15min",
                "timezone": "America/New_York",
                "outputsize": 160,
            },
        )
        if not resp:
            return None
        vals = resp.get("values", [])
        if not vals:
            return None
        live_px = float(vals[0]["close"])
        rth_closed, rth_vols = [], []
        for v in vals:
            dt_ny = datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=NY_TZ)
            vol = float(v.get("volume", 0))
            if dt_time(9, 30) <= dt_ny.time() <= dt_time(15, 45) and (dt_ny + timedelta(minutes=15)) <= now_ny and vol > 0:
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
        chrono_today = list(reversed(rth_closed))
        return {
            "time": latest["time"],
            "open": latest["open"],
            "high": latest["high"],
            "low": latest["low"],
            "close": latest["close"],
            "volume": latest["volume"],
            "vol_sma": vol_sma,
            "live": live_px,
            "session_vwap": compute_session_vwap(chrono_today),
            "today_lows": [b["low"] for b in chrono_today],
            "source": "TwelveData",
        }
    except Exception as e:
        print(f"[market_data] get_bar_td({ticker}) error: {e}")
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
            hist_vols = prior_df["Volume"].iloc[-20:][prior_df["Volume"].iloc[-20:] > 0]
            vol_sma = float(hist_vols.mean()) if not hist_vols.empty else 0.0
        chrono_today = [
            {"high": float(row["High"]), "low": float(row["Low"]), "close": float(row["Close"]), "volume": float(row["Volume"])}
            for _, row in today_df.iterrows()
        ]
        return {
            "time": latest.name.strftime("%Y-%m-%d %H:%M:%S"),
            "open": float(latest["Open"]),
            "high": float(latest["High"]),
            "low": float(latest["Low"]),
            "close": float(latest["Close"]),
            "volume": float(latest["Volume"]),
            "vol_sma": vol_sma,
            "live": live_px,
            "session_vwap": compute_session_vwap(chrono_today),
            "today_lows": [float(x) for x in today_df["Low"]],
            "source": "yfinance",
        }
    except Exception as e:
        print(f"[market_data] get_bar_yf({ticker}) error: {e}")
        return None

def get_last_completed_15m_bar(ticker):
    return get_bar_td(ticker) or get_bar_yf(ticker)
