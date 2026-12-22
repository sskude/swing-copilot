import io
import pandas as pd
import requests
from copilot.config import FALLBACK_UNIVERSE, FH_HOST, FH_KEY, WIKI_BASE

def get_dynamic_universe():
    tickers = set()
    sources = [
        (WIKI_BASE + "List_of_S%26P_500_companies", "Symbol"),
        (WIKI_BASE + "Nasdaq-100", "Ticker"),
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
