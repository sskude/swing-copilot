import copy
import sys
from datetime import datetime

from copilot.config import CPH_TZ, NY_TZ
from copilot.gemini_client import call_gemini_strategist
from copilot.guardrails import merge_with_guardrails
from copilot.market_data import fetch_usd_dkk, gather_market_context
from copilot.notify import send_ntfy
from copilot.storage import load_playbook, save_playbook, sync_stated_stops, sync_tranche_budgets
from copilot.exchange_calendars import get_nyse_session

def parse_args(argv):
    force = "--force" in argv
    ignore_holiday = "--ignore-holiday" in argv
    only_tk = None
    if "--ticker" in argv and argv.index("--ticker") + 1 < len(argv):
        only_tk = argv[argv.index("--ticker") + 1].strip().upper()
        force = True
    return force, ignore_holiday, only_tk

def main():
    now_cph = datetime.now(CPH_TZ)
    now_ny = datetime.now(NY_TZ)
    force, ignore_holiday, only_tk = parse_args(sys.argv)
    today_s = now_cph.strftime("%Y-%m-%d")

    is_open, _, _ = get_nyse_session(now_ny)
    if not is_open and not ignore_holiday:
        print(f"NYSE closed on {now_ny.strftime('%Y-%m-%d')}; skipping strategist.")
        sys.exit(0)
    if not force and now_cph.hour != 15:
        sys.exit(0)

    pb = load_playbook()
    cur_ym = now_cph.strftime("%Y-%m")
    if pb["account"].get("volume_month") != cur_ym:
        pb["account"].update({"volume_month": cur_ym, "monthly_volume_dkk": 0.0})
    if not force and pb["account"].get("last_brief_date") == today_s:
        sys.exit(0)

    fx = fetch_usd_dkk(pb["account"].get("usd_dkk_rate", 6.95))
    pb["account"]["usd_dkk_rate"] = fx
    if pb["account"].get("cash_dkk_bal") is not None:
        pb["account"]["cash_usd"] = round(
            pb["account"].get("cash_usd_bal", 0) + (pb["account"].get("cash_dkk_bal", 0) / fx),
            2,
        )
    sync_tranche_budgets(pb)

    if only_tk:
        target_list = [t.strip() for t in only_tk.split(",") if t.strip() in pb["positions"]]
        if not target_list:
            sys.exit(0)
        sub_pb = copy.deepcopy(pb)
        sub_pb["positions"] = {t: pb["positions"][t] for t in target_list}
        mdata = gather_market_context(target_list)
        ai_res = call_gemini_strategist(sub_pb, mdata, now_cph)
        for t in target_list:
            pb = merge_with_guardrails(pb, ai_res, mdata, now_cph, target_ticker=t)
        pb = sync_stated_stops(pb)
        save_playbook(pb)
        lbl = ", ".join(target_list)
        summary = " | ".join(f"{t}: {ai_res['positions'][t]['reason']}" for t in target_list)
        send_ntfy(pb["ntfy"]["topic"], f"New Ticker Ready: {lbl}", summary[:1000], priority="default", tags="sparkles")
    else:
        mdata = gather_market_context(list(pb["positions"].keys()))
        ai_res = call_gemini_strategist(pb, mdata, now_cph)
        upd = merge_with_guardrails(pb, ai_res, mdata, now_cph)
        upd["account"]["last_brief_date"] = today_s
        upd = sync_stated_stops(upd)
        save_playbook(upd)
        srcs = "/".join(sorted({f"{v['price_source']}+{v['news_source']}" for k, v in mdata.items() if not k.startswith("_")}))
        send_ntfy(
            pb["ntfy"]["topic"],
            f"Pluto Sync ({now_cph.strftime('%a %d %b')} | FX {upd['account']['usd_dkk_rate']} | {srcs})",
            ai_res["daily_brief"],
            priority="default",
            tags="chart_with_upwards_trend",
        )

if __name__ == "__main__":
    main()
