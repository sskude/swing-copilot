import base64
import json
from datetime import datetime
import pytz
import requests
import streamlit as st

st.set_page_config(page_title="Pluto Swing Co-Pilot", layout="centered")

GH_TOKEN = st.secrets["GITHUB_TOKEN"]
GH_REPO = st.secrets["GITHUB_REPO"]
FILE_PATH = "playbook.json"
CPH_TZ = pytz.timezone("Europe/Copenhagen")

GH_HOST = "api" + ".github.com"
API_URL = f"https://{GH_HOST}/repos/{GH_REPO}/contents/{FILE_PATH}"
HEADERS = {
    "Authorization": f"token {GH_TOKEN}",
    "Accept": "application/vnd.github.v3+json",
}


def load_pb():
    r = requests.get(API_URL, headers=HEADERS, timeout=10)
    r.raise_for_status()
    p = r.json()
    return json.loads(base64.b64decode(p["content"]).decode("utf-8")), p["sha"]


def save_pb(data, sha, msg="Update playbook"):
    enc = base64.b64encode(json.dumps(data, indent=2).encode("utf-8")).decode("utf-8")
    requests.put(
        API_URL,
        headers=HEADERS,
        json={"message": msg, "content": enc, "sha": sha},
        timeout=10,
    ).raise_for_status()


def estimate_fee_usd(order_usd, acct):
    cap_dkk = float(acct.get("monthly_free_cap_dkk", 20000.0))
    used_dkk = float(acct.get("monthly_volume_dkk", 0.0))
    fx = float(acct.get("usd_dkk_rate", 6.95))
    order_dkk = order_usd * fx
    if used_dkk + order_dkk <= cap_dkk:
        return 0.0
    taxable_dkk = max(0.0, (used_dkk + order_dkk) - max(cap_dkk, used_dkk))
    fee_dkk = taxable_dkk * float(acct.get("over_cap_fee_pct", 0.0003))
    return round(fee_dkk / fx, 4)


def sync_budgets(pb):
    acct = pb["account"]
    cur_month = datetime.now(CPH_TZ).strftime("%Y-%m")
    if acct.get("volume_month") != cur_month:
        acct["volume_month"] = cur_month
        acct["monthly_volume_dkk"] = 0.0
    acct.setdefault("monthly_free_cap_dkk", 20000.0)
    acct.setdefault("over_cap_fee_pct", 0.0003)
    acct.setdefault("usd_dkk_rate", 6.95)
    acct["whole_shares_only"] = False

    inv = sum(float(p["shares_held"]) * float(p["blended_gav"]) for p in pb["positions"].values())
    if "cash_usd" not in acct:
        acct["cash_usd"] = round(float(acct["total_budget_usd"]) - inv, 2)

    cash = float(acct["cash_usd"])
    eq = round(cash + inv, 2)
    acct["total_budget_usd"] = eq

    slots = sum(max(0, 2 - int(p.get("tranches_filled", 0))) for p in pb["positions"].values())
    tr = round(max(0.0, cash) / slots, 2) if slots > 0 else 0.0
    acct["per_stock_budget_usd"] = round(eq / max(1, len(pb["positions"])), 2)
    acct["tranche_budget_usd"] = tr
    for p in pb["positions"].values():
        p["tranche_budget"] = tr if (2 - int(p.get("tranches_filled", 0))) > 0 else 0.0


st.title("Pluto.markets Swing Co-Pilot")
try:
    pb, file_sha = load_pb()
except Exception as e:
    st.error(f"Load error: {e}")
    st.stop()

sync_budgets(pb)
acct = pb["account"]
cash_bal = acct["cash_usd"]
total_eq = acct["total_budget_usd"]
tr_cap = acct["tranche_budget_usd"]
vol_dkk = acct["monthly_volume_dkk"]
cap_dkk = acct["monthly_free_cap_dkk"]
fx_rate = acct["usd_dkk_rate"]

st.caption(
    f"Equity: ${total_eq:.2f} | Cash: ${cash_bal:.2f} | Next Tranche: ${tr_cap:.2f} | "
    f"Free Vol: {vol_dkk:,.0f}/{cap_dkk:,.0f} DKK"
)

for ticker, pos in pb["positions"].items():
    st.divider()
    st.subheader(f"{ticker} — `{pos['mode']}`")
    st.caption(pos.get("reason", ""))

    c1, c2, c3 = st.columns(3)
    c1.metric("Shares", f"{float(pos['shares_held']):.4f}")
    c2.metric("Fee-Adj. GAV", f"${float(pos['blended_gav']):.2f}")
    c3.metric("Tranches", f"{pos['tranches_filled']} / 2")

    st.write(
        f"**15m Stop:** `${pos.get('stop_15m_below') or '-'}` | "
        f"**Breakout:** `${pos.get('breakout_15m_close_above') or '-'}` | "
        f"**Target:** `${pos.get('profit_target') or '-'}`"
    )

    with st.expander(f"Log Pluto Fill ({ticker})"):
        if pos["mode"] == "NO_TRADE_EVENT_HOLD" and float(pos["shares_held"]) == 0:
            st.info(f"Trading paused ({ticker} is in NO_TRADE_EVENT_HOLD).")
        else:
            col_b, col_s = st.columns(2) if float(pos["shares_held"]) > 0 else (st.container(), None)
            with col_b:
                d_stop = float(pos.get("stop_15m_below") or 0.01)
                d_px = float(
                    pos.get("dip_confirm_15m_close_above")
                    or pos.get("breakout_15m_close_above")
                    or (pos["watch_zones"][0] if pos.get("watch_zones") else 100.0)
                )
                t_bud = float(pos.get("tranche_budget") or tr_cap)
                d_sh = round(max(0.0001, t_bud / d_px), 4)

                b_sh = st.number_input("Buy Shares (Fractional)", 0.0001, value=d_sh, step=0.01, format="%.4f", key=f"bs_{ticker}")
                b_px = st.number_input("Fill Price ($)", 0.01, value=d_px, step=0.05, key=f"bp_{ticker}")
                n_st = st.number_input("New 15m Stop ($)", 0.01, value=d_stop, step=0.05, key=f"st_{ticker}")
                if st.button(f"Save BUY ({ticker})", use_container_width=True):
                    gross = b_sh * b_px
                    fee = estimate_fee_usd(gross, acct)
                    total_cost = round(gross + fee, 2)
                    if total_cost > acct["cash_usd"]:
                        st.error(f"Not enough cash (${acct['cash_usd']:.2f}) for ${total_cost:.2f}.")
                    else:
                        tot = round(float(pos["shares_held"]) + b_sh, 6)
                        old_val = float(pos["shares_held"]) * float(pos["blended_gav"])
                        pos["blended_gav"] = round((old_val + total_cost) / tot, 4)
                        pos["shares_held"] = tot
                        pos["tranches_filled"] = min(2, int(pos["tranches_filled"]) + 1)
                        pos["mode"] = "HOLD_PROTECT"
                        pos["stop_15m_below"] = n_st
                        pos["last_alert_bar"] = ""
                        acct["cash_usd"] = round(acct["cash_usd"] - total_cost, 2)
                        acct["monthly_volume_dkk"] = round(acct["monthly_volume_dkk"] + (gross * fx_rate), 2)
                        sync_budgets(pb)
                        save_pb(pb, file_sha, f"BUY {b_sh:.4f} {ticker} @ {b_px}")
                        st.rerun()

            if col_s:
                with col_s:
                    held = float(pos["shares_held"])
                    d_ex = float(pos.get("profit_target") or pos.get("blended_gav") or d_px)
                    s_sh = st.number_input("Sell Shares", 0.0001, held, held, step=0.01, format="%.4f", key=f"ss_{ticker}")
                    s_px = st.number_input("Exit Price ($)", 0.01, value=d_ex, step=0.05, key=f"sp_{ticker}")
                    if st.button(f"Save SELL ({ticker})", use_container_width=True):
                        sold = min(s_sh, held)
                        gross = sold * s_px
                        fee = estimate_fee_usd(gross, acct)
                        rem = round(held - sold, 6)
                        pos["shares_held"] = rem
                        pos["last_alert_bar"] = ""
                        if rem <= 0.0001:
                            pos["shares_held"] = 0.0
                            pos["blended_gav"] = 0.0
                            pos["tranches_filled"] = 0
                            pos["mode"] = "ACTIVE_WATCH"
                        acct["cash_usd"] = round(acct["cash_usd"] + gross - fee, 2)
                        acct["monthly_volume_dkk"] = round(acct["monthly_volume_dkk"] + (gross * fx_rate), 2)
                        sync_budgets(pb)
                        save_pb(pb, file_sha, f"SELL {sold:.4f} {ticker} @ {s_px}")
                        st.rerun()

st.divider()
st.subheader("Manage Watchlist & Cash")
c_add, c_del = st.columns(2)
with c_add:
    nt = st.text_input("Add Ticker", "").strip().upper()
    nn = st.text_input("Note", "AI sets levels at 15:10 CET")
    sh = st.checkbox("Start in NO_TRADE_EVENT_HOLD")
    if st.button("Add Ticker", use_container_width=True) and nt and nt not in pb["positions"]:
        pb["positions"][nt] = {
            "mode": "NO_TRADE_EVENT_HOLD" if sh else "ACTIVE_WATCH",
            "reason": nn,
            "tranche_budget": tr_cap,
            "shares_held": 0.0,
            "blended_gav": 0.0,
            "tranches_filled": 0,
            "watch_zones": [],
            "dip_zone_min": None,
            "dip_zone_max": None,
            "dip_confirm_15m_close_above": None,
            "breakout_15m_close_above": None,
            "stop_15m_below": None,
            "profit_target": None,
            "last_alert_bar": "",
        }
        sync_budgets(pb)
        save_pb(pb, file_sha, f"Add {nt}")
        st.rerun()

with c_del:
    rem_list = [t for t, p in pb["positions"].items() if float(p["shares_held"]) == 0]
    if rem_list:
        dt = st.selectbox("Remove Ticker", rem_list)
        if st.button("Remove Ticker", use_container_width=True):
            del pb["positions"][dt]
            sync_budgets(pb)
            save_pb(pb, file_sha, f"Remove {dt}")
            st.rerun()

with st.expander("Adjust Cash & Monthly DKK Volume"):
    nc = st.number_input("Pluto USD Cash Balance ($)", 0.0, value=float(cash_bal), step=10.0)
    nv = st.number_input("Used Monthly Volume (DKK)", 0.0, value=float(vol_dkk), step=100.0)
    if st.button("Update Account", use_container_width=True):
        acct["cash_usd"] = round(nc, 2)
        acct["monthly_volume_dkk"] = round(nv, 2)
        sync_budgets(pb)
        save_pb(pb, file_sha, "Update cash/volume")
        st.rerun()

st.divider()
st.subheader("Paste Sync Block")
stxt = st.text_area("Paste JSON:", height=120)
if st.button("Apply Sync Block", use_container_width=True):
    try:
        upd = json.loads(stxt)
        sync_budgets(upd)
        save_pb(upd, file_sha, "Sync block")
        st.rerun()
    except Exception as e:
        st.error(f"Invalid JSON: {e}")
