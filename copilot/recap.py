from datetime import time
import yfinance as yf
from copilot.notify import send_ntfy
from copilot.signals import count_trading_days, fmt_usd_dkk

def maybe_send_eod_recap(pb, now_ny, now_cph):
    today_s = now_ny.strftime("%Y-%m-%d")
    if (
        now_ny.weekday() >= 5
        or not (time(16, 5) <= now_ny.time() <= time(16, 35))
        or pb["account"].get("last_eod_date") == today_s
    ):
        return False

    acc = pb["account"]
    fx = float(acc.get("usd_dkk_rate", 6.95))
    cap = float(acc.get("monthly_free_cap_dkk", 20000.0))
    used = float(acc.get("monthly_volume_dkk", 0.0))
    rem_dkk = max(0.0, cap - used)

    lines, tot_unrl_usd, tot_risk_usd = [], 0.0, 0.0
    for sym, pos in pb["positions"].items():
        try:
            h = yf.Ticker(sym).history(period="2d")
            if len(h) >= 2:
                prev_c, last_c = float(h["Close"].iloc[-2]), float(h["Close"].iloc[-1])
                pos.update({
                    "last_price": round(last_c, 2),
                    "prev_close": round(prev_c, 2),
                    "price_updated_at": now_cph.strftime("%H:%M CET"),
                })
                chg = ((last_c - prev_c) / prev_c) * 100
                held = float(pos.get("shares_held", 0) or 0)
                gav = float(pos.get("blended_gav", 0) or 0)
                stop_p = pos.get("stop_15m_below")

                if held > 0 and gav > 0:
                    unrl_usd = (last_c - gav) * held
                    unrl_pct = ((last_c - gav) / gav) * 100
                    tot_unrl_usd += unrl_usd
                    days_held = count_trading_days(pos.get("entry_date"), now_ny)
                    day_tag = f" · Day {days_held}" if days_held > 0 else ""
                    stop_tag = ""
                    if stop_p:
                        risk_usd = max(0.0, (last_c - float(stop_p)) * held)
                        tot_risk_usd += risk_usd
                        stop_tag = f" · Stop ${float(stop_p):.2f}"
                    lines.append(
                        f"🛡️ {sym}: ${last_c:.2f} ({chg:+.2f}%) · Open {unrl_usd:+.2f} USD ({unrl_usd * fx:+.0f} DKK, {unrl_pct:+.1f}%){day_tag}{stop_tag}"
                    )
                elif pos.get("mode") == "ACTIVE_WATCH":
                    d_min, d_max, d_conf = (
                        pos.get("dip_zone_min"),
                        pos.get("dip_zone_max"),
                        pos.get("dip_confirm_15m_close_above"),
                    )
                    setup = (
                        f" · Watch ${float(d_min):.2f}–${float(d_max):.2f} → >${float(d_conf):.2f}"
                        if (d_min and d_max and d_conf)
                        else ""
                    )
                    lines.append(f"🔍 {sym}: ${last_c:.2f} ({chg:+.2f}%){setup}")
                else:
                    lines.append(f"⏸️ {sym}: ${last_c:.2f} ({chg:+.2f}%) · Event Hold")
        except Exception:
            pass

    if lines:
        date_lbl = now_ny.strftime("%a %d %b")
        title = f"US Close ({date_lbl}) · Open {fmt_usd_dkk(tot_unrl_usd, fx)}"
        footer = f"\n────────────────────\nStop Risk: -{fmt_usd_dkk(tot_risk_usd, fx, signed=False)} · Free Cap: {rem_dkk:,.0f} DKK"
        send_ntfy(pb["ntfy"]["topic"], title, "\n".join(lines) + footer, priority="low", tags="checkered_flag")
        acc["last_eod_date"] = today_s
        return True
    return False
