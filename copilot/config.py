import os
import pytz
from zoneinfo import ZoneInfo

PLAYBOOK_FILE = "playbook.json"
MAX_SLOTS = 4
CPH_TZ = pytz.timezone("Europe/Copenhagen")
NY_TZ = ZoneInfo("America/New_York")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = "gemini-3.8-flash"
TD_KEY = os.environ.get("TWELVEDATA_API_KEY", "").strip()
FH_KEY = os.environ.get("FINNHUB_API_KEY", "").strip()

NTFY_HOST = "ntfy" + ".sh"
TD_HOST = "api" + ".twelvedata.com"
FH_HOST = "finnhub" + ".io"
GEMINI_HOST = "generativelanguage" + ".googleapis.com"
WIKI_BASE = "https://en." + "wikipedia.org/wiki/"

WEEKEND_GAP_TICKERS = {"COIN", "HOOD", "MSTR", "MARA", "RIOT", "CLSK", "IBIT", "ETHA", "BITO"}

FALLBACK_UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AVGO", "TSLA", "AMD", "NFLX",
    "CRM", "ADBE", "NOW", "ORCL", "PLTR", "PANW", "CRWD", "SNOW", "ANET", "QCOM",
    "MU", "AMAT", "LRCX", "KLAC", "JPM", "GS", "MS", "V", "MA", "AXP",
    "GE", "CAT", "ETN", "UBER", "ABNB", "SHOP", "SPOT", "LLY", "UNH", "ISRG",
    "COST", "WMT", "HD", "NKE", "DIS",
]
