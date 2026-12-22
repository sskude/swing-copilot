import json
import time
import requests
from copilot.config import GEMINI_API_KEY, GEMINI_HOST, GEMINI_MODEL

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
            "required": [
                "mode",
                "reason",
                "watch_zones",
                "dip_zone_min",
                "dip_zone_max",
                "dip_confirm_15m_close_above",
                "stop_15m_below",
            ],
        }
    return {
        "type": "OBJECT",
        "properties": {
            "daily_brief": {"type": "STRING"},
            "positions": {"type": "OBJECT", "properties": props, "required": tickers},
        },
        "required": ["daily_brief", "positions"],
    }

def build_system_rules(acct, now_cph):
    max_tr = acct.get("max_tranches", 1)
    is_friday = now_cph.weekday() == 4
    friday_rule = (
        "TODAY IS FRIDAY (OVER-WEEKEND HOLD EVALUATION): Keep the top 1-2 lower-weekend-risk non-crypto tickers "
        "in ACTIVE_WATCH with clean levels for a full 1-tranche entry, while setting 24/7 crypto-exposed tickers (COIN, HOOD) "
        "to NO_TRADE_EVENT_HOLD with reason starting 'Friday weekend-gap hold:' so they resume Monday. "
    ) if is_friday else ""

    return (
        f"Quantitative dip-buying swing-trading strategist for a Copenhagen trader on Pluto.markets. "
        f"Time: {now_cph.strftime('%Y-%m-%d %H:%M %Z')}. USD/DKK={acct['usd_dkk_rate']}. "
        f"Equity ${acct['total_budget_usd']:.2f} | Cash ${acct.get('cash_usd', acct['total_budget_usd']):.2f} | "
        f"Single-Tranche Size ${acct['tranche_budget_usd']:.2f} (max {max_tr}/stock, 100% full entry on confirmation). US regular entry window 16:00-22:10 CET. "
        f"Exits are managed 100% by an automated progressive trailing stop (+1.5% breakeven+fee lock -> +3.0% 1.8% trail -> +6.0% 1.2% tight trail, plus 2-bar stop confirmation and 3-day dead-money check) with NO fixed profit target. "
        f"Anchor all levels strictly to technical_indicators (daily_ema_20, daily_sma_50, daily_atr_14, daily_rsi_14, swing_10d_high/low, intra_15m_atr_14, intra_15m_ema_20): "
        f"1) dip_zone_min..dip_zone_max: anchor to daily_ema_20, daily_sma_50, or swing_10d_low support, width ~0.4x-0.6x daily_atr_14. "
        f"2) dip_confirm_15m_close_above: MUST be strictly above dip_zone_max by at least 0.35x-0.6x intra_15m_atr_14 (aligned with intra_15m_ema_20 reclaim). "
        f"3) stop_15m_below: place ~0.55x daily_atr_14 (or 1.35x intra_15m_atr_14) below dip_confirm_15m_close_above and strictly below dip_zone_min support. "
        f"Factor _macro_regime (SPY, QQQ, VIX): if VIX > 22 or QQQ 5d_chg_pct < -2%, favor deeper dip zones near daily_sma_50/swing_10d_low. "
        f"If next_earnings_within_7d is within 2 trading days and shares_held == 0, set NO_TRADE_EVENT_HOLD. "
        f"If shares_held > 0 keep HOLD_PROTECT, enforce breakeven+fee lock (GAV * 1.0015) once price >= GAV * 1.015, and NEVER lower stop_15m_below. "
        f"Re-evaluate any existing NO_TRADE_EVENT_HOLD daily against current date ({now_cph.strftime('%Y-%m-%d')}) and recent_headlines. "
        f"WRITING STYLE FOR 'reason' (shown on mobile card, 160-240 chars): "
        f"- For HOLD_PROTECT: Do NOT write generic filler like 'Holding tranche 1 with unrealized gain' and do NOT state dollar stop numbers. State trend structure (vs 20 EMA / 10d high), key overhead resistance, and any active news/macro catalyst in 2 crisp sentences. "
        f"- For ACTIVE_WATCH: State the exact support anchor, catalyst/trend context, and trigger plan (e.g. 'Pullback to 20 EMA ($256.4) in steady uptrend; awaiting dip into $255.2-$257.8 then 15m reclaim > $259.25'). "
        f"- For NO_TRADE_EVENT_HOLD: State the exact blocker date/reason and when it clears. "
        f"WRITING STYLE FOR 'daily_brief' (ntfy push notification, max 750 chars): "
        f"Format with a 1-line macro pulse (SPY/QQQ/VIX regime) followed by one scannable line per ticker using emojis (🛡️ for HOLD_PROTECT, 🔍 for ACTIVE_WATCH, ⏸️ for NO_TRADE_EVENT_HOLD) showing key level & thesis. "
        f"{friday_rule}"
    )

def call_gemini_strategist(pb, market_data, now_cph):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY missing.")
    tickers = list(pb["positions"].keys())
    body = {
        "systemInstruction": {"parts": [{"text": build_system_rules(pb["account"], now_cph)}]},
        "contents": [{"parts": [{"text": json.dumps({"current_playbook": pb, "market_data": market_data})}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": build_response_schema(tickers),
        },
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
                r = requests.post(
                    f"https://{GEMINI_HOST}/v1beta/models/{m}:generateContent?key={GEMINI_API_KEY}",
                    json=body,
                    timeout=90,
                )
                resp = r
                if r.status_code == 200:
                    return json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                if r.status_code in (429, 500, 502, 503, 504):
                    time.sleep(4 * (attempt + 1))
                    continue
                break
            except requests.RequestException as e:
                last_err = e
                time.sleep(3)
    if resp is None:
        raise last_err
    raise RuntimeError(f"Gemini API failed ({resp.status_code}): {resp.text[:300]}")
