import base64
import json
import requests
import streamlit as st

st.set_page_config(page_title="Nordnet Swing Co-Pilot", layout="centered")

GH_TOKEN = st.secrets["GITHUB_TOKEN"]
GH_REPO = st.secrets["GITHUB_REPO"]
FILE_PATH = "playbook.json"

API_URL = f"https://api.github.com/repos/{GH_REPO}/contents/{FILE_PATH}"
HEADERS = {
    "Authorization": f"token {GH_TOKEN}",
    "Accept": "application/vnd.github.v3+json",
}


def load_pb():
    r = requests.get(API_URL, headers=HEADERS, timeout=10)
    r.raise_for_status()
    payload = r.json()
    content = base64.b64decode(payload["content"]).decode("utf-8")
    return json.loads(content), payload["sha"]


def save_pb(data, sha, commit_msg="Update playbook via mobile dashboard"):
    encoded = base64.b64encode(json.dumps(data, indent=2).encode("utf-8")).decode("utf-8")
    body = {"message": commit_msg, "content": encoded, "sha": sha}
    r = requests.put(API_URL, headers=HEADERS, json=body, timeout=10)
    r.raise_for_status()


def sync_budgets(pb):
    acct = pb["account"]
    if "cash_usd" not in acct:
        invested = sum(p["shares_held"] * p["blended_gav"] for p in pb["positions"].values())
        acct["cash_usd"] = round(acct["total_budget_usd"] - invested, 2)

    cash = float(acct["cash_usd"])
    invested_cost = sum(p["shares_held"] * p["blended_gav"] for p in pb["positions"].values())
    total_equity = round(cash + invested_cost, 2)
    acct["total_budget_usd"] = total_equity

    open_slots = 0
    for p in pb["positions"].values():
        slots_left = max(0, 2 - int(p.get("tranches_filled", 0)))
        open_slots += slots_left

    if open_slots > 0:
        dynamic_tranche = round(max(0.0, cash) / open_slots, 2)
    else:
        dynamic_tranche = 0.0

    count = max(1, len(pb["positions"]))
    acct["per_stock_budget_usd"] = round(total_equity / count, 2)
    acct["tranche_budget_usd"] = dynamic_tranche

    for p in pb["positions"].values():
        slots_left = max(0, 2 - int(p.get("tranches_filled", 0)))
        p["tranche_budget"] = dynamic_tranche if slots_left > 0 else 0.0


st.title("Nordnet Swing Co-Pilot")

try:
    pb, file_sha = load_pb()
except Exception as e:
    st.error(f"Could not load playbook.json from GitHub: {e}")
    st.stop()

sync_budgets(pb)
fee = pb["account"]["fee_per_trade_usd"]
cash_bal = pb["account"]["cash_usd"]
total_eq = pb["account"]["total_budget_usd"]
tranche_cap = pb["account"]["tranche_budget_usd"]

st.caption(
    f"Equity: ${total_eq:.2f} | Cash: ${cash_bal:.2f} | "
    f"Next Tranche: ${tranche_cap:.2f} | Fee: ${fee:.0f}"
)

for ticker, pos in pb["positions"].items():
    st.divider()
    st.subheader(f"{ticker} — `{pos['mode']}`")
    st.caption(pos.get("reason", ""))

    c1, c2, c3 = st.columns(3)
    c1.metric("Shares", pos["shares_held"])
    c2.metric("Fee-Adj. GAV", f"${pos['blended_gav']:.2f}")
    c3.metric("Tranches", f"{pos['tranches_filled']} / 2")

    st.write(
        f"**15m Stop:** `${pos.get('stop_15m_below') or '-'}` | "
        f"**Breakout:** `${pos.get('breakout_15m_close_above') or '-'}` | "
        f"**Target:** `${pos.get('profit_target') or '-'}`"
    )

    with st.expander(f"Log Nordnet Fill ({ticker})"):
        if pos["mode"] == "NO_TRADE_EVENT_HOLD" and pos["shares_held"] == 0:
            st.info(f"Trading paused ({ticker} is in NO_TRADE_EVENT_HOLD). Unlock by switching mode to ACTIVE_WATCH.")
        else:
            has_shares = pos["shares_held"] > 0
            if has_shares:
                col_b, col_s = st.columns(2)
            else:
                col_b = st.container()
                col_s = None

            with col_b:
                default_stop = float(pos.get("stop_15m_below") or 0.01)
                default_price = float(
                    pos.get("dip_confirm_15m_close_above")
                    or pos.get("breakout_15m_close_above")
                    or (pos["watch_zones"][0] if pos.get("watch_zones") else 100.00)
                )
                t_budget = float(pos.get("tranche_budget") or tranche_cap)
                default_shares = max(1, int(max(0.0, t_budget - fee) // default_price))

                buy_shares = st.number_input("Buy Shares", min_value=1, value=default_shares, key=f"bs_{ticker}")
                buy_price = st.number_input("Fill Price ($)", min_value=0.01, value=default_price, step=0.05, key=f"bp_{ticker}")
                new_stop = st.number_input("New 15m Stop ($)", min_value=0.01, value=default_stop, step=0.05, key=f"st_{ticker}")
                if st.button(f"Save BUY ({ticker})", use_container_width=True):
                    added_cost = (buy_shares * buy_price) + fee
                    if added_cost > pb["account"]["cash_usd"]:
                        st.error(f"Not enough cash (${pb['account']['cash_usd']:.2f}) for ${added_cost:.2f} order.")
                    else:
                        old_cost = pos["shares_held"] * pos["blended_gav"]
                        total_shares = pos["shares_held"] + buy_shares
                        pos["shares_held"] = total_shares
                        pos["blended_gav"] = round((old_cost + added_cost) / total_shares, 4)
                        pos["tranches_filled"] = min(2, pos["tranches_filled"] + 1)
                        pos["mode"] = "HOLD_PROTECT"
                        pos["stop_15m_below"] = new_stop
                        pos["last_alert_bar"] = ""
                        pb["account"]["cash_usd"] = round(pb["account"]["cash_usd"] - added_cost, 2)
                        sync_budgets(pb)
                        save_pb(pb, file_sha, f"Log BUY {buy_shares} {ticker} @ {buy_price}")
                        st.success("Saved to GitHub!")
                        st.rerun()

            if col_s is not None:
                with col_s:
                    default_exit = float(pos.get("profit_target") or pos.get("blended_gav") or default_price)
                    sell_shares = st.number_input("Sell Shares", min_value=1, max_value=pos["shares_held"], value=pos["shares_held"], key=f"ss_{ticker}")
                    sell_price = st.number_input("Exit Price ($)", min_value=0.01, value=default_exit, step=0.05, key=f"sp_{ticker}")
                    if st.button(f"Save SELL ({ticker})", use_container_width=True):
                        actual_sold = min(sell_shares, pos["shares_held"])
                        net_proceeds = (actual_sold * sell_price) - fee
                        remaining = pos["shares_held"] - actual_sold
                        pos["shares_held"] = remaining
                        if remaining == 0:
                            pos["blended_gav"] = 0.0
                            pos["tranches_filled"] = 0
                            pos["mode"] = "ACTIVE_WATCH"
                        pos["last_alert_bar"] = ""
                        pb["account"]["cash_usd"] = round(pb["account"]["cash_usd"] + net_proceeds, 2)
                        sync_budgets(pb)
                        save_pb(pb, file_sha, f"Log SELL {actual_sold} {ticker} @ {sell_price}")
                        st.warning("Updated on GitHub!")
                        st.rerun()

st.divider()
st.subheader("Manage Watchlist & Cash")
col_add, col_del = st.columns(2)

with col_add:
    new_ticker = st.text_input("Add Ticker (e.g. AAPL, AMD)", "").strip().upper()
    new_note = st.text_input("Event / Note", "New candidate — AI Strategist sets levels at 15:10 CET")
    start_hold = st.checkbox("Start in NO_TRADE_EVENT_HOLD", value=False)
    if st.button("Add Ticker", use_container_width=True):
        if not new_ticker:
            st.error("Enter a valid ticker symbol.")
        elif new_ticker in pb["positions"]:
            st.warning(f"{new_ticker} is already on the watchlist.")
        else:
            pb["positions"][new_ticker] = {
                "mode": "NO_TRADE_EVENT_HOLD" if start_hold else "ACTIVE_WATCH",
                "reason": new_note,
                "tranche_budget": tranche_cap,
                "shares_held": 0,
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
            save_pb(pb, file_sha, f"Add ticker {new_ticker}")
            st.success(f"{new_ticker} added! Next tranche: ${pb['account']['tranche_budget_usd']:.2f}.")
            st.rerun()

with col_del:
    removable = [t for t, p in pb["positions"].items() if p["shares_held"] == 0]
    if removable:
        del_ticker = st.selectbox("Remove Ticker (0 shares only)", removable)
        if st.button("Remove Ticker", use_container_width=True):
            del pb["positions"][del_ticker]
            sync_budgets(pb)
            save_pb(pb, file_sha, f"Remove ticker {del_ticker}")
            st.warning(f"{del_ticker} removed! Next tranche: ${pb['account']['tranche_budget_usd']:.2f}.")
            st.rerun()
    else:
        st.caption("No tickers with 0 shares available to remove.")

with st.expander("Adjust Cash Balance ($ USD)"):
    new_cash = st.number_input("Nordnet USD Cash Balance", min_value=0.0, value=float(cash_bal), step=10.0)
    if st.button("Update Cash Balance", use_container_width=True):
        pb["account"]["cash_usd"] = round(new_cash, 2)
        sync_budgets(pb)
        save_pb(pb, file_sha, f"Adjust cash balance to ${new_cash:.2f}")
        st.success("Cash & tranche budgets updated!")
        st.rerun()

st.divider()
st.subheader("Paste Sync Block From Chat")
sync_text = st.text_area("Paste full playbook JSON here:", height=150)
if st.button("Apply Sync Block", use_container_width=True):
    try:
        updated = json.loads(sync_text)
        sync_budgets(updated)
        save_pb(updated, file_sha, "Apply chat strategy sync block")
        st.success("Playbook synced to GitHub!")
        st.rerun()
    except Exception as e:
        st.error(f"Invalid JSON: {e}")
