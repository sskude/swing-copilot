import io, json, os, pandas as pd, pytz, requests, sys, yfinance as yf
from datetime import datetime, timedelta

PLAYBOOK_FILE, CPH_TZ = "playbook.json", pytz.timezone("Europe/Copenhagen")
FH_KEY = os.environ.get("FINNHUB_API_KEY", "").strip()
NTFY_HOST, FH_HOST = "ntfy" + ".sh", "finnhub" + ".io"

FALLBACK_UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AVGO", "TSLA", "AMD", "NFLX",
    "CRM", "ADBE", "NOW", "ORCL", "PLTR", "PANW", "CRWD", "SNOW", "ANET", "QCOM",
    "MU", "AMAT", "LRCX", "KLAC", "JPM", "GS", "MS", "V", "MA", "AXP",
    "GE", "CAT", "ETN", "UBER", "ABNB", "SHOP", "SPOT", "LLY", "UNH", "ISRG",
    "COST", "WMT", "HD", "NKE", "DIS"
]

def load_playbook():
    with open(PLAYBOOK_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_playbook(data):
    with open(PLAYBOOK_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

def send_ntfy(topic, title, message, priority="default", tags="mag"):
    if topic and "YOUR_SECRET" not in topic:
        requests.post(
            f"https://{NTFY_HOST}/{topic}",
            data=message.encode("utf-8"),
            headers={"Title": title, "Priority": priority, "Tags": tags},
            timeout=10,
        )

def get_dynamic_universe():
    tickers = set()
    base = "https://en." + "wikipedia.org/wiki/"
    sources = [
        (base + "List_of_S%26P_500_companies", "Symbol"),
        (base + "Nasdaq-100", "Ticker"),
    ]
    headers = {"User-Agent": "Mozilla/5.0"}
    for url, col in sources:
        try:
            html = requests.get(url, headers=headers, timeout=10).text
            for tbl in pd.read_html(io.StringIO(html)):
                if col in tbl.columns:
                    for raw in tbl[col].dropna():
                        sym = str(raw).strip().replace(".", "-")
                        if sym and all(ch.isalnum() or ch == "-" for ch in sym):
                            tickers.add(sym)
                    break
        except Exception:
            pass
    return sorted(tickers) if len(tickers) >= 100 else FALLBACK_UNIVERSE

def has_upcoming_earnings(sym, d0, d_fut):
    if not FH_KEY:
        return False
    try:
        r = requests.get(
            f"https://{FH_HOST}/api/v1/calendar/earnings",
            params={"symbol": sym, "from": d0, "to": d_fut, "token": FH_KEY},
            timeout=8,
        ).json()
        return bool(isinstance(r, dict) and r.get("earningsCalendar"))
    except Exception:
        return False

def scan_universe_batch(universe, exclude_syms):
    syms = [s for s in universe if s not in exclude_syms]
    if not syms:
        return []
    data = yf.download(syms, period="4mo", interval="1d", group_by="ticker", progress=False, threads=True)
    candidates = []
    for sym in syms:
        try:
            df = data[sym].dropna() if len(syms) > 1 else data.dropna()
            if len(df) < 55:
                continue
            closes = [float(x) for x in df["Close"]]
            highs = [float(x) for x in df["High"]]
            lows = [float(x) for x in df["Low"]]
            vols = [float(x) for x in df["Volume"]]

            px = closes[-1]
            sma50 = sum(closes[-50:]) / 50.0
            k, ema20 = 2.0 / 21.0, closes[-30]
            for v in closes[-29:]:
                ema20 = v * k + ema20 * (1.0 - k)

            avg_dollar_vol = (sum(vols[-20:]) / 20.0) * px
            if px <= sma50 or avg_dollar_vol < 250_000_000:
                continue

            trs = [max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])) for i in range(1, len(closes))]
            atr14 = sum(trs[-14:]) / 14.0
            atr_pct = (atr14 / px) * 100.0
            if not (1.5 <= atr_pct <= 5.5):
                continue

            deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))][-14:]
            avg_g = sum(d for d in deltas if d > 0) / 14.0
            avg_l = sum(-d for d in deltas if d < 0) / 14.0
            rsi14 = 100.0 - (100.0 / (1.0 + (avg_g / avg_l))) if avg_l > 0 else 100.0

            dist_ema20_pct = ((px - ema20) / ema20) * 100.0
            if not (35.0 <= rsi14 <= 60.0 and -3.0 <= dist_ema20_pct <= 3.0):
                continue

            rsi_score = 30.0 - abs(rsi14 - 46.0)
            ema_score = 25.0 - abs(dist_ema20_pct) * 6.0
            atr_score = 15.0 - abs(atr_pct - 3.0) * 3.0
            candidates.append({
                "symbol": sym,
                "score": round(rsi_score + ema_score + atr_score, 2),
                "price": round(px, 2),
                "rsi14": round(rsi14, 1),
                "atr_pct": round(atr_pct, 2),
                "dist_ema20_pct": round(dist_ema20_pct, 2),
            })
        except Exception:
            continue
    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates

def run_screener(target_slots=4, force=False, dry_run=False):
    now_cph = datetime.now(CPH_TZ)
    if not force and not dry_run and now_cph.weekday() >= 5:
        return
    pb = load_playbook()
    positions = pb.get("positions", {})
    held_syms = [s for s, p in positions.items() if float(p.get("shares_held", 0) or 0) > 0]
    empty_syms = [s for s in positions.keys() if s not in held_syms]

    if not dry_run and not empty_syms and len(positions) >= target_slots:
        print("All slots currently held; skipping screener rotation.")
        return

    universe = get_dynamic_universe()
    print(f"Scanning {len(universe)} tickers...")
    ranked = scan_universe_batch(universe, exclude_syms=held_syms)

    d0 = now_cph.strftime("%Y-%m-%d")
    d_fut = (now_cph + timedelta(days=6)).strftime("%Y-%m-%d")
    slots_to_fill = max(1 if dry_run else 0, target_slots - len(held_syms))

    chosen = []
    for c in ranked:
        if not has_upcoming_earnings(c["symbol"], d0, d_fut):
            chosen.append(c)
        if len(chosen) >= (5 if dry_run else slots_to_fill):
            break

    if dry_run:
        print("Top 5 Qualifying Pullbacks (Dry Run):")
        for c in chosen:
            print(" ", c)
        return

    if not chosen:
        print("No qualifying pullback candidates found today.")
        return

    new_empty_syms = [c["symbol"] for c in chosen]
    if set(new_empty_syms) == set(empty_syms):
        print("Watchlist already holds top candidates:", new_empty_syms)
        return

    dropped_syms = [s for s in empty_syms if s not in new_empty_syms]
    for old_s in dropped_syms:
        positions.pop(old_s, None)

    acc = pb["account"]
    tranche_usd = float(acc.get("tranche_budget_usd", 900.0))
    fx = float(acc.get("usd_dkk_rate", 6.95))

    for c in chosen:
        sym = c["symbol"]
        if sym not in positions:
            positions[sym] = {
                "mode": "ACTIVE_WATCH",
                "shares_held": 0,
                "blended_gav": 0,
                "tranche_budget": tranche_usd,
                "reason": f"Quant pullback candidate (Score {c['score']} · RSI {c['rsi14']} · {c['dist_ema20_pct']:+.1f}% vs 20 EMA · ATR {c['atr_pct']}%). Awaiting AI dip-zone levels.",
                "watch_zones": [],
                "dip_zone_min": None,
                "dip_zone_max": None,
                "dip_confirm_15m_close_above": None,
                "stop_15m_below": None,
                "dip_zone_touched": False,
                "stop_breach_count": 0,
                "dead_money_warned": False,
                "last_alert_bar": "",
            }

    save_playbook(pb)
    lines = [
        f"🔍 {c['symbol']} (${c['price']:.2f}) · Score {c['score']} · RSI {c['rsi14']} · {c['dist_ema20_pct']:+.1f}% vs 20EMA · ATR {c['atr_pct']}%"
        for c in chosen
    ]
    dropped_line = f"\nDropped: {', '.join(dropped_syms)}" if dropped_syms else ""
    footer = f"\n────────────────────\nTarget Allocation: ${tranche_usd:.2f} ({tranche_usd * fx:,.0f} DKK)/slot{dropped_line}"
    print("Rotated empty watchlist slots to:", new_empty_syms)
    send_ntfy(
        pb["ntfy"]["topic"],
        f"Watchlist Rotation ({now_cph.strftime('%a %d %b')}) · {len(chosen)} New",
        "\n".join(lines) + footer,
    )

if __name__ == "__main__":
    run_screener(
        target_slots=4,
        force="--force" in sys.argv,
        dry_run="--dry-run" in sys.argv,
    )
