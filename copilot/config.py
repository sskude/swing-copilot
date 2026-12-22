import os
import pytz

PLAYBOOK_FILE = "playbook.json"
CPH_TZ = pytz.timezone("Europe/Copenhagen")

FH_KEY = os.environ.get("FINNHUB_API_KEY", "").strip()
NTFY_HOST = "ntfy" + ".sh"
FH_HOST = "finnhub" + ".io"
WIKI_BASE = "https://en." + "wikipedia.org/wiki/"

FALLBACK_UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AVGO", "TSLA", "AMD", "NFLX",
    "CRM", "ADBE", "NOW", "ORCL", "PLTR", "PANW", "CRWD", "SNOW", "ANET", "QCOM",
    "MU", "AMAT", "LRCX", "KLAC", "JPM", "GS", "MS", "V", "MA", "AXP",
    "GE", "CAT", "ETN", "UBER", "ABNB", "SHOP", "SPOT", "LLY", "UNH", "ISRG",
    "COST", "WMT", "HD", "NKE", "DIS",
]
