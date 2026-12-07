import copy
import json
import os
import sys
from datetime import datetime
import pytz
import requests
import yfinance as yf

PLAYBOOK_FILE = "playbook.json"
CPH_TZ = pytz.timezone("Europe/Copenhagen")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = "gemini-3.5-flash-lite"
NTFY_HOST = "ntfy" + ".sh"
GEMINI_HOST = "generativelanguage" + ".googleapis.com"


def load_playbook():
    with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_playbook(data):
    with open(PLAYBOOK_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def send_ntfy(topic, title, message, priority="default", tags="newspaper"):
    if not topic:
        return
    url = f"https://{NTFY_HOST}/{topic}"
    requests.post(
        url,
        data=message.encode("utf-8"),
        headers={"Title": title, "Priority": priority, "Tags": tags},
        timeout=10,
    )


def gather_market_context(tickers):
    context = {}
    for sym in tickers:
        tk = yf.Ticker(sym)
        hist = tk.history(period="10d", interval="1d", prepost=True)
        intra = tk.history(period="2d", interval="15m", prepost=True)

        recent_days = []
        for idx, row in hist.tail(5).iterrows():
            recent_days.append({
                "date": str(idx.date()),
                "open": round(float(row["Open"]), 2),
                "high": round(float(row["High"]), 2),
                "low": round(float(row["Low"]), 2),
                "close": round(float(row["Close"]), 2),
                "volume": int(row["Volume"]),
            })

        latest_price = round(float(intra["Close"].iloc[-1]), 2) if not intra.empty else (
            recent_days[-1]["close"] if recent_days else None
        )
        premarket_high = round(float(intra.tail(24)["High"].max()), 2) if not intra.empty else None
        premarket_low = round(float(intra.tail(24)["Low"].min()), 2) if not intra.empty else None

        headlines = []
        for item in (tk.news or [])[:5]:
            content = item.get("content", item)
            title = content.get("title") or item.get("title")
            if title:
                headlines.append(title)

        context[sym] = {
            "latest_price_incl_premarket": latest_price,
            "recent_24bar_high": premarket_high,
            "recent_24bar_low": premarket_low,
            "last_5_daily_bars": recent_days,
            "recent_headlines": headlines,
        }
    return context


def build_response_schema(tickers):
    pos_properties = {}
    for sym in tickers:
        pos_properties[sym] = {
            "type": "OBJECT",
            "properties": {
                "mode": {
                    "type": "STRING",
                    "enum": ["NO_TRADE_EVENT_HOLD", "ACTIVE_WATCH", "HOLD_PROTECT"],
                },
                "reason": {"type": "STRING"},
                "watch_zones": {"type": "ARRAY", "items": {"type": "NUMBER"}},
                "dip_zone_min": {"type": "NUMBER", "nullable": True},
                "dip_zone_max": {"type": "NUMBER", "nullable": True},
                "dip_confirm_15m_close_above": {"type": "NUMBER", "nullable": True},
                "breakout_15m_close_above": {"type": "NUMBER", "nullable": True},
                "stop_15m_below": {"type": "NUMBER", "nullable": True},
                "breakout_stop_15m_below": {"type": "NUMBER", "nullable": True},
                "profit_target": {"type": "NUMBER", "nullable": True},
            },
            "required": [
                "mode",
                "reason",
                "watch_zones",
                "dip_zone_min",
                "dip_zone_max",
                "dip_confirm_15m_close_above",
                "breakout_15m_close_above",
                "stop_15m_below",
                "breakout_stop_15m_below",
                "profit_target",
            ],
        }

    return {
        "type": "OBJECT",
        "properties": {
            "daily_brief": {"type": "STRING"},
            "positions": {
                "type": "OBJECT",
                "properties": pos_properties,
                "required": tickers,
            },
        },
        "required": ["daily_brief", "positions"],
    }


def call_gemini_strategist(pb, market_data, now_cph):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY environment variable is missing.")

    tickers = list(pb["positions"].keys())
    acct = pb["account"]
    system_rules = f"""
You are an autonomous swing-trading strategist for a retail trader in Copenhagen (CET/CEST) using Pluto.markets.
Current Copenhagen time: {now_cph.strftime('%Y-%m-%d %H:%M %Z')}.

HARD ACCOUNT CONSTRAINTS:
- Broker: Pluto.markets (fractional USD shares supported; orders placed by exact USD dollar amount).
- Commission: $0.00 USD on the first {acct.get('monthly_free_cap_dkk', 20000)} DKK monthly volume (currently {acct.get('monthly_volume_dkk', 0)} DKK used), then 0.03% with no minimum.
- Current equity: ${acct['total_budget_usd']:.2f} USD | Available cash: ${acct.get('cash_usd', acct['total_budget_usd']):.2f} USD | Next tranche budget: ${acct['tranche_budget_usd']:.2f} USD (2 tranches max per stock).
- Regular US market hours are 15:30-22:00 CET. Ignore thin overnight 23/5 noise unless a major news catalyst or gap invalidates existing levels.

STRATEGY RULES:
1. Review each ticker's current state in `current_playbook` alongside `market_data`.
2. Stop-loss ownership: You fully set and manage both `stop_15m_below` (dip invalidation stop) and `breakout_stop_15m_below` (tighter stop placed ~1.5-2.5% below `breakout_15m_close_above` so breakout entries never risk dropping all the way back to the dip stop).
3. If `shares_held > 0`, mode MUST remain `HOLD_PROTECT`. You may raise `stop_15m_below` to lock in profits, NEVER lower an existing stop on an open position.
4. If `mode == "NO_TRADE_EVENT_HOLD"`, keep it in `NO_TRADE_EVENT_HOLD` until the scheduled catalyst or funding hold in `reason` is resolved.
5. Keep `daily_brief` concise (under 600 characters, mobile push notification friendly) summarizing overnight/pre-market moves, active triggers, and AI stops.
"""

    prompt_payload = {
        "current_playbook": pb,
        "market_data": market_data,
    }

    body = {
        "systemInstruction": {"parts": [{"text": system_rules}]},
        "contents": [{"parts": [{"text": json.dumps(prompt_payload)}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": build_response_schema(tickers),
        },
    }

    resp = None
    for model_name in [GEMINI_MODEL, "gemini-3.5-flash", "gemini-2.5-flash-lite"]:
        url = f"https://{GEMINI_HOST}/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        r = requests.post(url, json=body, timeout=30)
        if r.status_code == 200:
            resp = r
            break
        resp = r
    resp.raise_for_status()
    raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(raw_text)


def merge_with_guardrails(pb, ai_output):
    updated = copy.deepcopy(pb)
    for sym, ai_pos in ai_output["positions"].items():
        if sym not in updated["positions"]:
            continue
        cur = updated["positions"][sym]

        if float(cur["shares_held"]) > 0:
            cur["mode"] = "HOLD_PROTECT"
            old_stop = cur.get("stop_15m_below")
            new_stop = ai_pos.get("stop_15m_below")
            if old_stop and new_stop and new_stop >= old_stop:
                cur["stop_15m_below"] = round(float(new_stop), 2)
        else:
            cur["mode"] = ai_pos["mode"]
            cur["stop_15m_below"] = (
                round(float(ai_pos["stop_15m_below"]), 2)
                if ai_pos.get("stop_15m_below") is not None
                else None
            )

        cur["reason"] = ai_pos["reason"]
        cur["watch_zones"] = [round(float(x), 2) for x in ai_pos.get("watch_zones", [])]
        for field in [
            "dip_zone_min",
            "dip_zone_max",
            "dip_confirm_15m_close_above",
            "breakout_15m_close_above",
            "breakout_stop_15m_below",
            "profit_target",
        ]:
            val = ai_pos.get(field)
            cur[field] = round(float(val), 2) if val is not None else None

        cur["last_alert_bar"] = ""

    return updated


if __name__ == "__main__":
    now_cph = datetime.now(CPH_TZ)
    force_run = "--force" in sys.argv

    if now_cph.weekday() >= 5 and not force_run:
        sys.exit(0)

    if not force_run and not (now_cph.hour == 15 and 0 <= now_cph.minute <= 25):
        sys.exit(0)

    pb = load_playbook()
    tickers = list(pb["positions"].keys())
    market_data = gather_market_context(tickers)
    ai_result = call_gemini_strategist(pb, market_data, now_cph)
    new_pb = merge_with_guardrails(pb, ai_result)

    save_playbook(new_pb)
    send_ntfy(
        pb["ntfy"]["topic"],
        f"Pluto Playbook Synced ({now_cph.strftime('%a %d %b')})",
        ai_result["daily_brief"],
        priority="default",
        tags="chart_with_upwards_trend",
    )
