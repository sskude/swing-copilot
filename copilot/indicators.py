def calc_ema(values, period):
    k = 2.0 / (period + 1)
    ema = values[0]
    for v in values[1:]:
        ema = v * k + ema * (1.0 - k)
    return ema

def calc_atr(highs, lows, closes, period=14):
    trs = [
        max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        for i in range(1, len(closes))
    ]
    return sum(trs[-period:]) / float(period)

def calc_rsi(closes, period=14):
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))][-period:]
    avg_g = sum(d for d in deltas if d > 0) / float(period)
    avg_l = sum(-d for d in deltas if d < 0) / float(period)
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
