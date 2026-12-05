import base64, json, requests, streamlit as st
st.set_page_config(page_title="Nordnet Swing Co-Pilot", layout="centered")
GH_TOKEN, GH_REPO, FILE_PATH = st.secrets["GITHUB_TOKEN"], st.secrets["GITHUB_REPO"], "playbook.json"
API_URL = "https://" + "api" + "about:sanitized" + GH_REPO + "/contents/" + FILE_PATH
HEADERS = {"Authorization": f"token {GH_TOKEN}", "Accept": "application/vnd.github.v3+json"}
def load_pb():
    p = requests.get(API_URL, headers=HEADERS, timeout=10).json()
    return json.loads(base64.b64decode(p["content"]).decode("utf-8")), p["sha"]
def save_pb(data, sha, msg="Update playbook"):
    enc = base64.b64encode(json.dumps(data, indent=2).encode("utf-8")).decode("utf-8")
    requests.put(API_URL, headers=HEADERS, json={"message": msg, "content": enc, "sha": sha}, timeout=10).raise_for_status()
def sync_budgets(pb):
    acct = pb["account"]
    inv = sum(p["shares_held"] * p["blended_gav"] for p in pb["positions"].values())
    if "cash_usd" not in acct:
        acct["cash_usd"] = round(acct["total_budget_usd"] - inv, 2)
    cash = float(acct["cash_usd"])
    eq = round(cash + inv, 2)
    acct["total_budget_usd"] = eq
    slots = sum(max(0, 2 - int(p.get("tranches_filled", 0))) for p in pb["positions"].values())
    tr = round(max(0.0, cash) / slots, 2) if slots > 0 else 0.0
    acct["per_stock_budget_usd"] = round(eq / max(1, len(pb["positions"])), 2)
    acct["tranche_budget_usd"] = tr
    for p in pb["positions"].values():
        p["tranche_budget"] = tr if (2 - int(p.get("tranches_filled", 0))) > 0 else 0.0
st.title("Nordnet Swing Co-Pilot")
try:
    pb, file_sha = load_pb()
except Exception as e:
    st.error(f"Load error: {e}"); st.stop()
sync_budgets(pb)
fee, cash_bal, total_eq, tr_cap = pb["account"]["fee_per_trade_usd"], pb["account"]["cash_usd"], pb["account"]["total_budget_usd"], pb["account"]["tranche_budget_usd"]
st.caption(f"Equity: ${total_eq:.2f} | Cash: ${cash_bal:.2f} | Next Tranche: ${tr_cap:.2f} | Fee: ${fee:.0f}")
for ticker, pos in pb["positions"].items():
    st.divider(); st.subheader(f"{ticker} — `{pos['mode']}`"); st.caption(pos.get("reason", ""))
    c1, c2, c3 = st.columns(3)
    c1.metric("Shares", pos["shares_held"]); c2.metric("Fee-Adj. GAV", f"${pos['blended_gav']:.2f}"); c3.metric("Tranches", f"{pos['tranches_filled']} / 2")
    st.write(f"**15m Stop:** `${pos.get('stop_15m_below') or '-'}` | **Breakout:** `${pos.get('breakout_15m_close_above') or '-'}` | **Target:** `${pos.get('profit_target') or '-'}`")
    with st.expander(f"Log Nordnet Fill ({ticker})"):
        if pos["mode"] == "NO_TRADE_EVENT_HOLD" and pos["shares_held"] == 0:
            st.info(f"Trading paused ({ticker} is in NO_TRADE_EVENT_HOLD).")
        else:
            col_b, col_s = st.columns(2) if pos["shares_held"] > 0 else (st.container(), None)
            with col_b:
                d_stop = float(pos.get("stop_15m_below") or 0.01)
                d_px = float(pos.get("dip_confirm_15m_close_above") or pos.get("breakout_15m_close_above") or (pos["watch_zones"][0] if pos.get("watch_zones") else 100.0))
                d_sh = max(1, int(max(0.0, float(pos.get("tranche_budget") or tr_cap) - fee) // d_px))
                b_sh = st.number_input("Buy Shares", 1, value=d_sh, key=f"bs_{ticker}")
                b_px = st.number_input("Fill Price ($)", 0.01, value=d_px, step=0.05, key=f"bp_{ticker}")
                n_st = st.number_input("New 15m Stop ($)", 0.01, value=d_stop, step=0.05, key=f"st_{ticker}")
                if st.button(f"Save BUY ({ticker})", use_container_width=True):
                    cost = (b_sh * b_px) + fee
                    if cost > pb["account"]["cash_usd"]:
                        st.error("Not enough cash.")
                    else:
                        tot = pos["shares_held"] + b_sh
                        pos["blended_gav"] = round(((pos["shares_held"] * pos["blended_gav"]) + cost) / tot, 4)
                        pos["shares_held"], pos["tranches_filled"], pos["mode"], pos["stop_15m_below"], pos["last_alert_bar"] = tot, min(2, pos["tranches_filled"] + 1), "HOLD_PROTECT", n_st, ""
                        pb["account"]["cash_usd"] = round(pb["account"]["cash_usd"] - cost, 2)
                        sync_budgets(pb); save_pb(pb, file_sha, f"BUY {b_sh} {ticker}"); st.rerun()
            if col_s:
                with col_s:
                    d_ex = float(pos.get("profit_target") or pos.get("blended_gav") or d_px)
                    s_sh = st.number_input("Sell Shares", 1, pos["shares_held"], pos["shares_held"], key=f"ss_{ticker}")
                    s_px = st.number_input("Exit Price ($)", 0.01, value=d_ex, step=0.05, key=f"sp_{ticker}")
                    if st.button(f"Save SELL ({ticker})", use_container_width=True):
                        sold = min(s_sh, pos["shares_held"])
                        rem = pos["shares_held"] - sold
                        pos["shares_held"], pos["last_alert_bar"] = rem, ""
                        if rem == 0:
                            pos["blended_gav"], pos["tranches_filled"], pos["mode"] = 0.0, 0, "ACTIVE_WATCH"
                        pb["account"]["cash_usd"] = round(pb["account"]["cash_usd"] + (sold * s_px) - fee, 2)
                        sync_budgets(pb); save_pb(pb, file_sha, f"SELL {sold} {ticker}"); st.rerun()
st.divider(); st.subheader("Manage Watchlist & Cash")
c_add, c_del = st.columns(2)
with c_add:
    nt = st.text_input("Add Ticker", "").strip().upper()
    nn = st.text_input("Note", "AI sets levels at 15:10 CET")
    sh = st.checkbox("Start in NO_TRADE_EVENT_HOLD")
    if st.button("Add Ticker", use_container_width=True) and nt and nt not in pb["positions"]:
        pb["positions"][nt] = {"mode": "NO_TRADE_EVENT_HOLD" if sh else "ACTIVE_WATCH", "reason": nn, "tranche_budget": tr_cap, "shares_held": 0, "blended_gav": 0.0, "tranches_filled": 0, "watch_zones": [], "dip_zone_min": None, "dip_zone_max": None, "dip_confirm_15m_close_above": None, "breakout_15m_close_above": None, "stop_15m_below": None, "profit_target": None, "last_alert_bar": ""}
        sync_budgets(pb); save_pb(pb, file_sha, f"Add {nt}"); st.rerun()
with c_del:
    rem_list = [t for t, p in pb["positions"].items() if p["shares_held"] == 0]
    if rem_list:
        dt = st.selectbox("Remove Ticker", rem_list)
        if st.button("Remove Ticker", use_container_width=True):
            del pb["positions"][dt]; sync_budgets(pb); save_pb(pb, file_sha, f"Remove {dt}"); st.rerun()
with st.expander("Adjust Cash Balance ($ USD)"):
    nc = st.number_input("Cash Balance ($)", 0.0, value=float(cash_bal), step=10.0)
    if st.button("Update Cash", use_container_width=True):
        pb["account"]["cash_usd"] = round(nc, 2); sync_budgets(pb); save_pb(pb, file_sha, "Update cash"); st.rerun()
st.divider(); st.subheader("Paste Sync Block")
stxt = st.text_area("Paste JSON:", height=120)
if st.button("Apply Sync Block", use_container_width=True):
    try:
        upd = json.loads(stxt); sync_budgets(upd); save_pb(upd, file_sha, "Sync block"); st.rerun()
    except Exception as e:
        st.error(f"Invalid JSON: {e}")
