def calc_ema(values, period):
    k = 2.0 / (period + 1)
    ema = values[0]
    for v in values[1:]:
        ema = v * k + ema * (1.0 - k)
    return ema

def calc_atr(highs, lows, closes, period=14):
    trs = [highs[0] - lows[0]] + [
        max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        for i in range(1, len(closes))
    ]
    return sum(trs[-period:]) / float(min(period, len(trs)))

def calc_rsi(closes, period=14):
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))][-period:]
    avg_g = sum(d for d in deltas if d > 0) / float(period) if deltas else 0.0
    avg_l = sum(-d for d in deltas if d < 0) / float(period) if deltas else 0.0
    return 100.0 - (100.0 / (1.0 + (avg_g / avg_l))) if avg_l > 0 else 100.0

def score_pullback_df(sym, df):
    if len(df) < 55:
        return None

    closes = [float(x) for x in df["Close"]]
    highs = [float(x) for x in df["High"]]
    lows = [float(x) for x in df["Low"]]
    vols = [float(x) for x in df["Volume"]]

    px = closes[-1]
    sma50 = sum(closes[-50:]) / 50.0
    ema20 = calc_ema(closes[-30:], 20)

    avg_dollar_vol = (sum(vols[-20:]) / 20.0) * px
    if px <= sma50 or avg_dollar_vol < 250_000_000:
        return None

    atr14 = calc_atr(highs, lows, closes, 14)
    atr_pct = (atr14 / px) * 100.0
    if not (1.5 <= atr_pct <= 5.5):
        return None

    rsi14 = calc_rsi(closes, 14)
    dist_ema20_pct = ((px - ema20) / ema20) * 100.0
    if not (35.0 <= rsi14 <= 60.0 and -3.0 <= dist_ema20_pct <= 3.0):
        return None

    rsi_score = 30.0 - abs(rsi14 - 46.0)
    ema_score = 25.0 - abs(dist_ema20_pct) * 6.0
    atr_score = 15.0 - abs(atr_pct - 3.0) * 3.0

    return {
        "symbol": sym,
        "score": round(rsi_score + ema_score + atr_score, 2),
        "price": round(px, 2),
        "rsi14": round(rsi14, 1),
        "atr_pct": round(atr_pct, 2),
        "dist_ema20_pct": round(dist_ema20_pct, 2),
    }

def calc_strategist_indicators(daily_bars, intra_bars):
    if len(daily_bars) < 5:
        return {}
    closes = [b["close"] for b in daily_bars]
    highs = [b["high"] for b in daily_bars]
    lows = [b["low"] for b in daily_bars]

    atr_14 = round(calc_atr(highs, lows, closes, 14), 2)
    rsi_14 = round(calc_rsi(closes, 14), 1)
    atr_15m, ema_15m_20 = None, None
    if len(intra_bars) >= 5:
        ic = [b["close"] for b in intra_bars]
        ih = [b["high"] for b in intra_bars]
        il = [b["low"] for b in intra_bars]
        atr_15m = round(calc_atr(ih, il, ic, 14), 2)
        ema_15m_20 = round(calc_ema(ic[-25:], 20), 2)

    return {
        "daily_atr_14": atr_14,
        "daily_atr_pct": round((atr_14 / closes[-1]) * 100, 2) if closes[-1] else 0,
        "daily_ema_20": round(calc_ema(closes[-30:], 20), 2),
        "daily_sma_50": round(sum(closes[-50:]) / len(closes[-50:]), 2),
        "daily_rsi_14": rsi_14,
        "swing_10d_high": round(max(highs[-10:]), 2),
        "swing_10d_low": round(min(lows[-10:]), 2),
        "intra_15m_atr_14": atr_15m,
        "intra_15m_ema_20": ema_15m_20,
    }

def compute_session_vwap(bars):
    cum_pv, cum_vol = 0.0, 0.0
    for b in bars:
        vol = float(b.get("volume", 0))
        if vol > 0:
            cum_pv += ((float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0) * vol
            cum_vol += vol
    return round(cum_pv / cum_vol, 2) if cum_vol > 0 else 0.0

