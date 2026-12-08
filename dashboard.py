import base64, json, pytz, requests, streamlit as st, yfinance as yf
from datetime import datetime
st.set_page_config(page_title="Pluto Swing Co-Pilot", layout="centered")
GH_TOKEN, GH_REPO, FILE_PATH = st.secrets["GITHUB_TOKEN"], st.secrets["GITHUB_REPO"], "playbook.json"
CPH_TZ = pytz.timezone("Europe/Copenhagen")
GH_HOST = "api" + ".github.com"
API_URL = f"https://{GH_HOST}/repos/{GH_REPO}/contents/{FILE_PATH}"
HEADERS = {"Authorization": f"token {GH_TOKEN}", "Accept": "application/vnd.github.v3+json"}
def load_pb():
    p = requests.get(API_URL, headers=HEADERS, timeout=10).json()
    return json.loads(base64.b64decode(p["content"]).decode("utf-8")), p["sha"]
def save_pb(data, sha, msg="Update playbook"):
    enc = base64.b64encode(json.dumps(data, indent=2).encode("utf-8")).decode("utf-8")
    requests.put(API_URL, headers=HEADERS, json={"message": msg, "content": enc, "sha": sha}, timeout=10).raise_for_status()
@st.cache_data(ttl=60)
def get_live_px(sym):
    try:
        h = yf.Ticker(sym).history(period="1d", interval="5m", prepost=True)
        if not h.empty: return round(float(h["Close"].iloc[-1]), 2)
    except Exception: pass
    return None
def est_fee(order_usd, acct):
    cap, used, fx = float(acct.get("monthly_free_cap_dkk", 20000.0)), float(acct.get("monthly_volume_dkk", 0.0)), float(acct.get("usd_dkk_rate", 6.95))
    odkk = order_usd * fx
    if used + odkk <= cap: return 0.0
    return round((max(0.0, (used + odkk) - max(cap, used)) * float(acct.get("over_cap_fee_pct", 0.0003))) / fx, 4)
def sync_budgets(pb):
    acct = pb["account"]; pb.setdefault("trade_history", [])
    cm = datetime.now(CPH_TZ).strftime("%Y-%m")
    if acct.get("volume_month") != cm: acct["volume_month"], acct["monthly_volume_dkk"] = cm, 0.0
    acct.setdefault("monthly_free_cap_dkk", 20000.0); acct.setdefault("over_cap_fee_pct", 0.0003); acct.setdefault("usd_dkk_rate", 6.95); acct["whole_shares_only"] = False
    inv = sum(float(p["shares_held"]) * float(p["blended_gav"]) for p in pb["positions"].values())
    if "cash_usd" not in acct: acct["cash_usd"] = round(float(acct["total_budget_usd"]) - inv, 2)
    cash = float(acct["cash_usd"]); eq = round(cash + inv, 2); acct["total_budget_usd"] = eq
    slots = sum(max(0, 2 - int(p.get("tranches_filled", 0))) for p in pb["positions"].values())
    tr = round(max(0.0, cash) / slots, 2) if slots > 0 else 0.0
    acct["per_stock_budget_usd"], acct["tranche_budget_usd"] = round(eq / max(1, len(pb["positions"])), 2), tr
    for p in pb["positions"].values(): p["tranche_budget"] = tr if (2 - int(p.get("tranches_filled", 0))) > 0 else 0.0
st.title("Pluto.markets Swing Co-Pilot")
try: pb, file_sha = load_pb()
except Exception as e: st.error(f"Load error: {e}"); st.stop()
sync_budgets(pb); acct = pb["account"]
cash_bal, total_eq, tr_cap, vol_dkk, cap_dkk, fx = acct["cash_usd"], acct["total_budget_usd"], acct["tranche_budget_usd"], acct["monthly_volume_dkk"], acct["monthly_free_cap_dkk"], acct["usd_dkk_rate"]
st.caption(f"Equity: ${total_eq:.2f} ({total_eq * fx:,.0f} DKK) | Cash: ${cash_bal:.2f} ({cash_bal * fx:,.0f} DKK) | Tranche: ${tr_cap:.2f} ({tr_cap * fx:,.0f} DKK) | Vol: {vol_dkk:,.0f}/{cap_dkk:,.0f} DKK (FX {fx})")
for ticker, pos in pb["positions"].items():
    st.divider(); lpx = get_live_px(ticker); px_tag = f" (${lpx:.2f})" if lpx else ""
    st.subheader(f"{ticker}{px_tag} — `{pos['mode']}`"); st.caption(pos.get("reason", ""))
    held, gav = float(pos["shares_held"]), float(pos["blended_gav"])
    c1, c2, c3 = st.columns(3)
    c1.metric("Shares", f"{held:.4f}"); c2.metric("Fee-Adj. GAV", f"${gav:.2f}"); c3.metric("Tranches", f"{pos['tranches_filled']} / 2")
    if held > 0:
        stp, tgt = pos.get("stop_15m_below"), pos.get("profit_target")
        if lpx and gav > 0:
            upnl = round((lpx - gav) * held, 2); upct = ((lpx - gav) / gav) * 100
            s_dist = f" ({((lpx - stp) / lpx) * 100:+.1f}% buffer)" if stp else ""
            t_dist = f" ({((tgt - lpx) / lpx) * 100:+.1f}% away)" if tgt else ""
            st.write(f"**Unrealized P&L:** `${upnl:+.2f}` (`{upct:+.2f}%`) | **Stop:** `${stp or '-'}`{s_dist} | **Target:** `${tgt or '-'}`{t_dist}")
        else:
            st.write(f"**Active 15m Stop (AI):** `${stp or '-'}` | **Target:** `${tgt or '-'}`")
    else:
        st.write(f"**Dip Stop:** `${pos.get('stop_15m_below') or '-'}` | **Breakout:** `${pos.get('breakout_15m_close_above') or '-'}` (Stop `${pos.get('breakout_stop_15m_below') or pos.get('stop_15m_below') or '-'}`) | **Target:** `${pos.get('profit_target') or '-'}`")
    with st.expander(f"Log Pluto Fill ({ticker})"):
        if pos["mode"] == "NO_TRADE_EVENT_HOLD" and held == 0:
            st.info(f"Trading paused ({ticker} is in NO_TRADE_EVENT_HOLD).")
        else:
            col_b, col_s = st.columns(2) if held > 0 else (st.container(), None)
            with col_b:
                d_px = float(lpx or pos.get("dip_confirm_15m_close_above") or pos.get("breakout_15m_close_above") or (pos["watch_zones"][0] if pos.get("watch_zones") else 100.0))
                d_sh = round(max(0.0001, float(pos.get("tranche_budget") or tr_cap) / d_px), 4)
                b_sh = st.number_input("Buy Shares", 0.0001, value=d_sh, step=0.01, format="%.4f", key=f"bs_{ticker}")
                b_px = st.number_input("Fill Price ($)", 0.01, value=d_px, step=0.05, key=f"bp_{ticker}")
                if st.button(f"Save BUY ({ticker})", use_container_width=True):
                    gross = b_sh * b_px; cost = round(gross + est_fee(gross, acct), 2)
                    if cost > acct["cash_usd"]: st.error(f"Not enough cash (${acct['cash_usd']:.2f}).")
                    else:
                        tot = round(held + b_sh, 6)
                        pos["blended_gav"] = round(((held * gav) + cost) / tot, 4)
                        pos["shares_held"], pos["tranches_filled"], pos["mode"], pos["last_alert_bar"] = tot, min(2, int(pos["tranches_filled"]) + 1), "HOLD_PROTECT", ""
                        if pos.get("breakout_15m_close_above") and pos.get("breakout_stop_15m_below") and b_px >= float(pos["breakout_15m_close_above"]):
                            pos["stop_15m_below"] = max(float(pos.get("stop_15m_below") or 0.0), float(pos["breakout_stop_15m_below"]))
                        acct["cash_usd"], acct["monthly_volume_dkk"] = round(acct["cash_usd"] - cost, 2), round(acct["monthly_volume_dkk"] + (gross * fx), 2)
                        sync_budgets(pb); save_pb(pb, file_sha, f"BUY {b_sh:.4f} {ticker}"); st.rerun()
            if col_s:
                with col_s:
                    d_ex = float(lpx or pos.get("profit_target") or gav or d_px)
                    s_sh = st.number_input("Sell Shares", 0.0001, held, held, step=0.01, format="%.4f", key=f"ss_{ticker}")
                    s_px = st.number_input("Exit Price ($)", 0.01, value=d_ex, step=0.05, key=f"sp_{ticker}")
                    if st.button(f"Save SELL ({ticker})", use_container_width=True):
                        sold = min(s_sh, held); gross = sold * s_px; fee = est_fee(gross, acct); net_out = gross - fee
                        pnl_usd = round(net_out - (sold * gav), 2); pnl_dkk = round(pnl_usd * fx, 2)
                        pb["trade_history"].insert(0, {"date": datetime.now(CPH_TZ).strftime("%Y-%m-%d"), "ticker": ticker, "shares": round(sold, 4), "gav": gav, "exit": s_px, "pnl_usd": pnl_usd, "pnl_dkk": pnl_dkk})
                        rem = round(held - sold, 6); pos["shares_held"], pos["last_alert_bar"] = rem, ""
                        if rem <= 0.0001: pos["shares_held"], pos["blended_gav"], pos["tranches_filled"], pos["mode"] = 0.0, 0.0, 0, "ACTIVE_WATCH"
                        acct["cash_usd"], acct["monthly_volume_dkk"] = round(acct["cash_usd"] + net_out, 2), round(acct["monthly_volume_dkk"] + (gross * fx), 2)
                        sync_budgets(pb); save_pb(pb, file_sha, f"SELL {sold:.4f} {ticker} ({pnl_usd:+.2f})"); st.rerun()
st.divider()
with st.expander("⚙️ Manage Cash, Status & Watchlist", expanded=False):
    tab_status, tab_cash, tab_wl = st.tabs(["Status", "Cash", "Watchlist"])

    with tab_status:
        t_list = list(pb["positions"].keys())
        if t_list:
            sel_t = st.selectbox("Select Ticker", t_list, key="st_sel")
            cur_m = pb["positions"][sel_t]["mode"]
            modes = ["ACTIVE_WATCH", "NO_TRADE_EVENT_HOLD", "HOLD_PROTECT"]
            new_m = st.selectbox("Mode", modes, index=modes.index(cur_m) if cur_m in modes else 0, key="st_mode")
            if st.button("Update Status", use_container_width=True):
                pb["positions"][sel_t]["mode"] = new_m
                if new_m == "ACTIVE_WATCH":
                    pb["positions"][sel_t]["reason"] = "Active watch — awaiting 15m setup (AI refreshes levels at 15:05 CET)"
                elif new_m == "NO_TRADE_EVENT_HOLD":
                    pb["positions"][sel_t]["reason"] = "Paused manually (NO_TRADE_EVENT_HOLD)"
                save_pb(pb, file_sha, f"Set {sel_t} to {new_m}")
                st.rerun()

    with tab_cash:
        pluto_usd = st.number_input("USD Cash on Pluto ($)", 0.0, value=float(cash_bal), step=50.0)
        pluto_dkk = st.number_input("DKK Cash on Pluto (kr.)", 0.0, value=0.0, step=500.0)
        tot_usd = round(pluto_usd + (pluto_dkk / fx), 2)
        st.caption(f"Combined Cash: **${tot_usd:,.2f} USD** (at FX `{fx}`)")
        if st.button("Save Cash Balance", use_container_width=True):
            acct["cash_usd"] = tot_usd
            sync_budgets(pb)
            save_pb(pb, file_sha, f"Sync cash: ${pluto_usd:.2f} + {pluto_dkk:.0f} DKK")
            st.rerun()

    with tab_wl:
        nt = st.text_input("Add Ticker", "", placeholder="e.g. AAPL").strip().upper()
        sh = st.checkbox("Start in NO_TRADE_EVENT_HOLD", value=False)
        if st.button("Add to Watchlist", use_container_width=True) and nt:
            if nt not in pb["positions"]:
                pb["positions"][nt] = {"mode": "NO_TRADE_EVENT_HOLD" if sh else "ACTIVE_WATCH", "shares_held": 0.0, "blended_gav": 0.0, "tranches_filled": 0, "reason": "AI sets levels & stops at 15:05 CET", "last_alert_bar": ""}
                sync_budgets(pb)
                save_pb(pb, file_sha, f"Add {nt}")
                st.rerun()
        if pb["positions"]:
            st.markdown("---")
            dt = st.selectbox("Remove Ticker", list(pb["positions"].keys()), key="wl_del")
            if st.button("Remove Ticker", use_container_width=True):
                del pb["positions"][dt]
                sync_budgets(pb)
                save_pb(pb, file_sha, f"Remove {dt}")
                st.rerun()
