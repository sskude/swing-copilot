import sys
from datetime import datetime

from copilot.config import CPH_TZ, NY_TZ
from copilot.market_data import get_last_completed_15m_bar
from copilot.notify import send_ntfy
from copilot.recap import maybe_send_eod_recap
from copilot.signals import evaluate_ticker
from copilot.storage import load_playbook, save_playbook, sync_stated_stops
from copilot.exchange_calendars import get_nyse_session

def main():
    pb = load_playbook()
    now_ny, now_cph = datetime.now(NY_TZ), datetime.now(CPH_TZ)

    if "--test" in sys.argv:
        s = get_last_completed_15m_bar("NVDA")
        msg = (
            f"Active 15m RTH feed: {s['source']} (${s['close']}, VWAP ${s['session_vwap']}) + 2-bar stop + 3d dead-money check."
            if s
            else "No closed RTH bar yet today."
        )
        send_ntfy(pb["ntfy"]["topic"], "Pluto Co-Pilot Feed Verified!", msg, priority="high", tags="white_check_mark")
        sys.exit(0)

    if "--recap" in sys.argv:
        if maybe_send_eod_recap(pb, now_ny, now_cph, force=True):
            save_playbook(pb)
        sys.exit(0)

    is_open, _, _ = get_nyse_session(now_ny)
    if not is_open:
        sys.exit(0)

    sync_stated_stops(pb)

    ny_mins = now_ny.hour * 60 + now_ny.minute
    in_rth = 570 <= ny_mins < 955  # 09:30–15:55 ET (15:30–21:55 CET) — stops 22:00 close-bell alerts

    updated = False
    if in_rth:
        updated = any([
            evaluate_ticker(sym, pos_data, pb["account"], pb["ntfy"])
            for sym, pos_data in pb["positions"].items()
        ])

    if maybe_send_eod_recap(pb, now_ny, now_cph):
        updated = True

    if updated:
        save_playbook(pb)

if __name__ == "__main__":
    main()
