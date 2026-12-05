import base64
import json
import requests
import streamlit as st

st.set_page_config(page_title="Nordnet Swing Co-Pilot", layout="centered")

# Pull credentials from Streamlit Secrets
GH_TOKEN = st.secrets["GITHUB_TOKEN"]
GH_REPO = st.secrets["GITHUB_REPO"]  # e.g. "sskude/swing-copilot"
FILE_PATH = "playbook.json"
API_URL = "https://" + "api." + "github.com" + "/repos/" + GH_REPO + "/contents/" + FILE_PATH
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


st.title("Nordnet Swing Co-Pilot")

try:
    pb, file_sha = load_pb()
except Exception as e:
    st.error(f"Could not load playbook.json from GitHub: {e}")
    st.stop()

fee = pb["account"]["fee_per_trade_usd"]
st.caption(f"Budget: ${pb['account']['total_budget_usd']:.0f} | Fee: ${fee:.0f}/trade | Whole Shares Only")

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
        col_b, col_s = st.columns(2)
        with col_b:
            default_stop = float(pos.get("stop_15m_below") or 0.01)
            default_price = float(pos.get("dip_confirm_15m_close_above") or pos.get("breakout_15m_close_above") or 100.00)
            default_shares = max(1, int((pos["tranche_budget"] - fee) // default_price))
            buy_shares = st.number_input("Buy Shares", min_value=1, value=default_shares, key=f"bs_{ticker}")
            buy_price = st.number_input("Fill Price ($)", min_value=0.01, value=default_price, step=0.05, key=f"bp_{ticker}")
            new_stop = st.number_input("New 15m Stop ($)", min_value=0.01, value=default_stop, step=0.05, key=f"st_{ticker}")
            if st.button(f"Save BUY ({ticker})", use_container_width=True):
                old_cost = pos["shares_held"] * pos["blended_gav"]
                added_cost = (buy_shares * buy_price) + fee
                total_shares = pos["shares_held"] + buy_shares
                pos["shares_held"] = total_shares
                pos["blended_gav"] = round((old_cost + added_cost) / total_shares, 4)
                pos["tranches_filled"] = min(2, pos["tranches_filled"] + 1)
                pos["mode"] = "HOLD_PROTECT"
                pos["stop_15m_below"] = new_stop
                pos["last_alert_bar"] = ""
                save_pb(pb, file_sha, f"Log BUY {buy_shares} {ticker} @ {buy_price}")
                st.success("Saved to GitHub!")
                st.rerun()

        with col_s:
            sell_shares = st.number_input("Sell Shares", min_value=1, value=max(1, pos["shares_held"]), key=f"ss_{ticker}")
            sell_price = st.number_input("Exit Price ($)", min_value=0.01, value=73.50, step=0.05, key=f"sp_{ticker}")
            if st.button(f"Save SELL ({ticker})", use_container_width=True):
                remaining = max(0, pos["shares_held"] - sell_shares)
                pos["shares_held"] = remaining
                if remaining == 0:
                    pos["blended_gav"] = 0.0
                    pos["tranches_filled"] = 0
                    pos["mode"] = "ACTIVE_WATCH"
                pos["last_alert_bar"] = ""
                save_pb(pb, file_sha, f"Log SELL {sell_shares} {ticker} @ {sell_price}")
                st.warning("Updated on GitHub!")
                st.rerun()

st.divider()
st.subheader("Paste Sync Block From Chat")
sync_text = st.text_area("Paste full playbook JSON here:", height=150)
if st.button("Apply Sync Block", use_container_width=True):
    try:
        updated = json.loads(sync_text)
        save_pb(updated, file_sha, "Apply chat strategy sync block")
        st.success("Playbook synced to GitHub!")
        st.rerun()
    except Exception as e:
        st.error(f"Invalid JSON: {e}")
