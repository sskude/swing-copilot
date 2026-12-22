import re
from datetime import datetime
from copilot.config import CPH_TZ, WEEKEND_GAP_TICKERS

def _get_friday_allowed(ai_positions, pb_positions, market_data):
    scored = []
    for s in ai_positions.keys():
        if s in WEEKEND_GAP_TICKERS or float(pb_positions.get(s, {}).get("shares_held", 0) or 0) > 0:
            continue
        s_ind = (market_data or {}).get(s, {}).get("technical_indicators", {})
        s_atr = float(s_ind.get("daily_atr_pct") or 5.0)
        s_px = float((market_data or {}).get(s, {}).get("latest_price_incl_premarket") or 0)
        s_ema20 = float(s_ind.get("daily_ema_20") or 0)
        scored.append(((10.0 - s_atr) + (1.5 if (s_px > s_ema20 > 0) else 0.0), s))
    scored.sort(reverse=True)
    return {s for _, s in scored[:2]}

def merge_with_guardrails(pb, ai_res, market_data=None, now_cph=None, target_ticker=None):
    if not ai_res or "positions" not in ai_res:
        return pb
    today_s = now_cph.strftime("%Y-%m-%d") if now_cph else datetime.now(CPH_TZ).strftime("%Y-%m-%d")
    is_friday = bool(now_cph and now_cph.weekday() == 4)
    friday_allowed = _get_friday_allowed(ai_res["positions"], pb.get("positions", {}), market_data) if is_friday else set()

    for sym, new_p in ai_res["positions"].items():
        if (target_ticker and sym != target_ticker) or sym not in pb.get("positions", {}):
            continue
        cur = pb["positions"][sym]
        held = float(cur.get("shares_held", 0) or 0)
        gav = float(cur.get("blended_gav", 0) or 0)
        ind = (market_data or {}).get(sym, {}).get("technical_indicators", {})
        latest_px = float((market_data or {}).get(sym, {}).get("latest_price_incl_premarket") or cur.get("last_price") or 0)
        d_atr = float(ind.get("daily_atr_14") or 0)
        m_atr = float(ind.get("intra_15m_atr_14") or (d_atr * 0.25))

        cur["reason"] = new_p.get("reason", cur.get("reason", ""))
        cur["watch_zones"] = new_p.get("watch_zones", cur.get("watch_zones", []))

        dmin = new_p.get("dip_zone_min")
        dmax = new_p.get("dip_zone_max")
        dconf = new_p.get("dip_confirm_15m_close_above")
        new_stop = new_p.get("stop_15m_below")

        for legacy_k in ("profit_target", "breakout_15m_close_above", "breakout_stop_15m_below"):
            cur.pop(legacy_k, None)

        if held > 0:
            cur["mode"] = "HOLD_PROTECT"
            if not cur.get("entry_date"):
                cur["entry_date"] = today_s
            old_stop = cur.get("stop_15m_below")
            floor_candidates = [float(old_stop)] if old_stop is not None else []
            if new_stop is not None:
                floor_candidates.append(round(float(new_stop), 2))
            m_reason = re.search(
                r"(?:stop|trail(?:ing)?)\s+(?:ratcheted|raised|moved|set|at|to)\s+(?:to\s+)?\$?(\d+(?:\.\d+)?)",
                cur["reason"],
                re.IGNORECASE,
            )
            if m_reason:
                stated_stop = round(float(m_reason.group(1)), 2)
                if latest_px <= 0 or stated_stop < latest_px:
                    floor_candidates.append(stated_stop)
            if gav > 0 and latest_px >= gav * 1.015:
                floor_candidates.append(round(gav * 1.0015, 2))
            if floor_candidates:
                cur["stop_15m_below"] = max(floor_candidates)
        else:
            if dmin is not None and dmax is not None:
                dmin, dmax = min(float(dmin), float(dmax)), max(float(dmin), float(dmax))
                min_buf = max(0.05, round(m_atr * 0.35, 2)) if m_atr > 0 else round(dmax * 0.004, 2)
                if dconf is None or float(dconf) < dmax + min_buf:
                    dconf = round(dmax + min_buf, 2)
                else:
                    dconf = round(float(dconf), 2)

                if new_stop is not None:
                    atr_stop_dist = max(d_atr * 0.55, m_atr * 1.35) if (d_atr > 0 or m_atr > 0) else (dconf * 0.02)
                    max_stop_dist = min(max(atr_stop_dist, dconf * 0.014), dconf * 0.035)
                    pct_floor = round(dconf - max_stop_dist, 2)
                    pct_ceiling = round(min(dmin - 0.15, dconf * 0.9860), 2)
                    if pct_ceiling < pct_floor:
                        pct_ceiling = pct_floor
                    new_stop = round(max(pct_floor, min(float(new_stop), pct_ceiling)), 2)

            cur["dip_zone_min"] = dmin
            cur["dip_zone_max"] = dmax
            cur["dip_confirm_15m_close_above"] = dconf

            proposed_mode = new_p.get("mode", "ACTIVE_WATCH")
            d_atr_pct = float(ind.get("daily_atr_pct") or 0)
            if is_friday:
                if sym in friday_allowed:
                    if proposed_mode == "NO_TRADE_EVENT_HOLD" and "weekend" in cur["reason"].lower():
                        proposed_mode = "ACTIVE_WATCH"
                else:
                    proposed_mode = "NO_TRADE_EVENT_HOLD"
                    if "friday weekend-gap hold" not in cur["reason"].lower():
                        cur["reason"] = f"Friday weekend-gap hold (ATR {d_atr_pct:.1f}% / weekend exposure) — resumes Monday. " + cur["reason"]

            cur["mode"] = proposed_mode if proposed_mode in ("ACTIVE_WATCH", "NO_TRADE_EVENT_HOLD") else "ACTIVE_WATCH"
            cur["stop_15m_below"] = float(new_stop) if new_stop is not None else None
            cur["dip_zone_touched"] = False
            cur["stop_breach_count"] = 0
            cur["dead_money_warned"] = False
            cur["last_alert_bar"] = ""

    return pb
