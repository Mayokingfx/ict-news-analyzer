import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import requests
import yfinance as yf
from datetime import datetime
import pytz
import os
import cloudscraper
from bs4 import BeautifulSoup

# ---------------------------------------------------------
# CONFIG & CONSTANTS
# ---------------------------------------------------------
st.set_page_config(
    page_title="DXY, Gold, NAS100 & US10Y ICT News Analyzer",
    page_icon="📊",
    layout="wide",
)

WAT = pytz.timezone("Africa/Lagos")
FF_JSON_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
LOG_FILE = "news_signal_log.csv"

# Indicators where HIGHER Actual = BEARISH USD / BULLISH GOLD (inverted)
INVERTED_KEYWORDS = [
    "unemployment rate",
    "unemployment claims",
    "initial jobless",
    "continuing claims",
    "jobless claims",
]

# Yahoo Finance Tickers for Live Confirmation
TICKERS = {
    "DXY": "DX-Y.NYB",
    "Gold (GC=F)": "GC=F",
    "NAS100 (NQ=F)": "NQ=F",
    "US10Y (^TNX)": "^TNX",
}

# ---------------------------------------------------------
# HELPER FUNCTIONS
# ---------------------------------------------------------
def parse_number(val_str: str):
    """Extract float from strings like '2.8%', '195K', '-0.2%', '1.2M'."""
    if not val_str or str(val_str).strip() in ["", "nan", "None", "-"]:
        return None
    s = str(val_str).strip().upper().replace(",", "").replace("$", "")
    multiplier = 1.0
    if s.endswith("%"):
        s = s[:-1]
    elif s.endswith("K"):
        multiplier = 1_000.0
        s = s[:-1]
    elif s.endswith("M"):
        multiplier = 1_000_000.0
        s = s[:-1]
    elif s.endswith("B"):
        multiplier = 1_000_000_000.0
        s = s[:-1]
    try:
        return float(s) * multiplier
    except ValueError:
        return None


def is_inverted_indicator(title: str) -> bool:
    t = title.lower()
    return any(kw in t for kw in INVERTED_KEYWORDS)


@st.cache_data(ttl=600)
def fetch_ff_calendar():
    """Fetch weekly Forex Factory JSON feed and filter for USD High/Medium events."""
    try:
        r = requests.get(FF_JSON_URL, timeout=10)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        return pd.DataFrame(), str(e)

    rows = []
    for item in data:
        if item.get("country") != "USD":
            continue
        if item.get("impact") not in ["High", "Medium"]:
            continue
        raw_date = item.get("date")
        try:
            dt = datetime.fromisoformat(raw_date)
            dt_wat = dt.astimezone(WAT)
            time_str = dt_wat.strftime("%a %b %d • %H:%M WAT")
            sort_key = dt_wat.isoformat()
        except Exception:
            time_str = raw_date
            sort_key = raw_date

        rows.append({
            "Time (WAT)": time_str,
            "Impact": item.get("impact", ""),
            "Event": item.get("title", ""),
            "Forecast": item.get("forecast", "") or "",
            "Previous": item.get("previous", "") or "",
            "sort_key": sort_key,
        })

    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values("sort_key").drop(columns=["sort_key"]).reset_index(drop=True)
    return df, None

    @st.cache_data(ttl=60)
    def fetch_ff_actuals():
    """Scrape live Actual values from Forex Factory's web calendar table."""
    actuals = {}
    try:
        scraper = cloudscraper.create_scraper()
        r = scraper.get("https://www.forexfactory.com/calendar", timeout=12)
        if r.status_code != 200:
            return actuals, f"HTTP {r.status_code} (blocked or rate-limited)"
        soup = BeautifulSoup(r.text, "html.parser")
        rows = soup.select("tr.calendar__row")
        for tr in rows:
            curr_el = tr.select_one("td.calendar__currency")
            event_el = tr.select_one("span.calendar__event-title")
            actual_el = tr.select_one("td.calendar__actual")
            if not curr_el or not event_el or not actual_el:
                continue
            if curr_el.get_text(strip=True) != "USD":
                continue
            ev_title = event_el.get_text(strip=True)
            act_text = actual_el.get_text(strip=True)
            if ev_title and act_text:
                actuals[ev_title] = act_text
        return actuals, None
    except Exception as e:
        return actuals, str(e)


def fetch_live_snapshot(lookback_bars: int = 3):
    """Fetch latest price/yield and short-term change for DXY, Gold, NAS100, and US10Y."""
    snapshot = {}
    for label, symbol in TICKERS.items():
        try:
            t = yf.Ticker(symbol)
            hist = t.history(period="1d", interval="1m")
            if hist.empty or len(hist) < 2:
                hist = t.history(period="5d", interval="5m")
            if hist.empty or len(hist) < 2:
                snapshot[label] = {"ok": False, "error": "No recent intraday data"}
                continue

            closes = hist["Close"].dropna()
            latest = float(closes.iloc[-1])
            ref_idx = max(0, len(closes) - 1 - lookback_bars)
            prev = float(closes.iloc[ref_idx])
            abs_chg = latest - prev
            pct_chg = (abs_chg / prev) * 100.0 if prev != 0 else 0.0

            snapshot[label] = {
                "ok": True,
                "price": latest,
                "abs_chg": abs_chg,
                "pct_chg": pct_chg,
                "direction": "UP" if abs_chg > 0 else ("DOWN" if abs_chg < 0 else "FLAT"),
                "bars": min(lookback_bars, len(closes) - 1),
            }
        except Exception as e:
            snapshot[label] = {"ok": False, "error": str(e)}
    return snapshot


def evaluate_confirmation(usd_dir: int, snapshot: dict):
    """Compare fundamental USD bias (+1 bullish, -1 bearish, 0 neutral) vs DXY, Gold, NAS100 & US10Y."""
    if usd_dir == 0:
        return "NO BIAS", "Neutral news release — no directional confirmation needed.", 0

    expected = {
        "DXY": "UP" if usd_dir > 0 else "DOWN",
        "US10Y (^TNX)": "UP" if usd_dir > 0 else "DOWN",
        "Gold (GC=F)": "DOWN" if usd_dir > 0 else "UP",
        "NAS100 (NQ=F)": "DOWN" if usd_dir > 0 else "UP",
    }

    matches = 0
    total = 0
    details = []
    for asset, exp_dir in expected.items():
        info = snapshot.get(asset, {})
        if not info.get("ok"):
            details.append(f"{asset}: unavailable")
            continue
        total += 1
        actual_dir = info["direction"]
        if actual_dir == exp_dir:
            matches += 1
            details.append(f"✅ {asset} moving {actual_dir} (matches expected {exp_dir})")
        else:
            details.append(f"⚠️ {asset} moving {actual_dir} (expected {exp_dir})")

    if total == 0:
        return "UNAVAILABLE", "Live market data unavailable; rely on your TradingView chart.", 0
    if matches == total:
        return f"FULL CONFIRMATION ({matches}/{total})", " | ".join(details), matches
    elif matches >= max(2, total - 1):
        return f"PARTIAL CONFIRMATION ({matches}/{total})", " | ".join(details), matches
    else:
        return f"DIVERGENCE / FADE RISK ({matches}/{total})", " | ".join(details), matches


def analyze_release(event_name: str, forecast_str: str, previous_str: str, actual_str: str, revised_prev_str: str = ""):
    """Core T+3min surprise & directional engine for DXY, Gold, NAS100 & US10Y."""
    fc = parse_number(forecast_str)
    prev = parse_number(previous_str)
    act = parse_number(actual_str)
    rev_prev = parse_number(revised_prev_str) if revised_prev_str.strip() else prev

    if act is None or fc is None:
        return {
            "status": "ERROR",
            "message": "Enter valid numeric values for both Forecast and Actual (e.g., 3.1%, 215K, 0.4%)."
        }

    inverted = is_inverted_indicator(event_name)
    diff = act - fc
    denom = abs(fc) if abs(fc) > 1e-6 else (abs(prev) if prev and abs(prev) > 1e-6 else 1.0)
    pct_surprise = (diff / denom) * 100.0

    revision_diff = (rev_prev - prev) if (rev_prev is not None and prev is not None) else 0.0
    has_revision = abs(revision_diff) > 1e-6

    revision_conflicts = False
    if has_revision:
        if (diff > 0 and revision_diff < 0) or (diff < 0 and revision_diff > 0):
            if abs(revision_diff) >= abs(diff) * 0.5:
                revision_conflicts = True

    if abs(diff) < 1e-6 or abs(pct_surprise) < 2.0:
        usd_dir = 0
        conviction = "LOW / NO TRADE"
        dxy_bias = "NEUTRAL (Inline)"
        us10y_bias = "NEUTRAL (Inline)"
        gold_bias = "NEUTRAL (Inline)"
        nas_bias = "NEUTRAL (Inline)"
        action = "STAND ASIDE — Release is too close to consensus. Expect spread chop."
    else:
        raw_dir = 1 if diff > 0 else -1
        usd_dir = -raw_dir if inverted else raw_dir

        if revision_conflicts:
            conviction = "LOW (CONFLICT / WHIPSAW)"
            action = "STAND ASIDE — Headline conflicts with a major prior-month revision. High whipsaw risk."
        elif abs(pct_surprise) >= 10.0:
            conviction = "HIGH (A+ Setup)"
            action = "Wait for T+3m liquidity sweep (Turtle Soup) + 3m/5m CISD & FVG alignment before entering."
        else:
            conviction = "MODERATE (B Setup)"
            action = "Only enter if DXY, US10Y, Gold & NAS100 confirm the bias + clean CISD on 3m/5m close."

        if usd_dir > 0:
            dxy_bias = "BULLISH (↑)"
            us10y_bias = "HIGHER (↑)"
            gold_bias = "BEARISH (↓)"
            nas_bias = "BEARISH (↓)"
        else:
            dxy_bias = "BEARISH (↓)"
            us10y_bias = "LOWER (↓)"
            gold_bias = "BULLISH (↑)"
            nas_bias = "BULLISH (↑)"

    return {
        "status": "OK",
        "event": event_name,
        "inverted": inverted,
        "usd_dir": usd_dir,
        "diff": diff,
        "pct_surprise": pct_surprise,
        "has_revision": has_revision,
        "revision_diff": revision_diff,
        "revision_conflicts": revision_conflicts,
        "dxy_bias": dxy_bias,
        "us10y_bias": us10y_bias,
        "gold_bias": gold_bias,
        "nas_bias": nas_bias,
        "conviction": conviction,
        "action": action,
    }


# --- PURE ICT ENGINE (NO EMA / NO VWAP / NO ATR) ---
def analyze_ict_structure(symbol: str, interval: str = "15m", period: str = "5d"):
    """Pure ICT detector: External Liquidity (BSL/SSL, PDH/PDL), FVGs (IRL + 50% CE), Turtle Soup Sweep, and CISD."""
    df = yf.Ticker(symbol).history(period=period, interval=interval)
    if df.empty or len(df) < 30:
        return None

    daily = yf.Ticker(symbol).history(period="5d", interval="1d")
    if len(daily) >= 2:
        pdh = float(daily["High"].iloc[-2])
        pdl = float(daily["Low"].iloc[-2])
    else:
        pdh = float(df["High"].max())
        pdl = float(df["Low"].min())

    current_price = float(df["Close"].iloc[-1])

    # Swing External Liquidity (BSL / SSL) excluding the last 2 bars
    lookback = df.iloc[:-2].tail(30)
    bsl = float(lookback["High"].max())
    ssl = float(lookback["Low"].min())

    # Turtle Soup / Liquidity Sweep check on latest 2 bars
    recent_high = float(df["High"].iloc[-2:].max())
    recent_low = float(df["Low"].iloc[-2:].min())
    latest_close = float(df["Close"].iloc[-1])

    sweep_status = "No Active Sweep"
    if recent_high > bsl and latest_close < bsl:
        sweep_status = f"BSL SWEPT (Turtle Soup Bearish below {bsl:.2f})"
    elif recent_low < ssl and latest_close > ssl:
        sweep_status = f"SSL SWEPT (Turtle Soup Bullish above {ssl:.2f})"
    elif recent_high > pdh and latest_close < pdh:
        sweep_status = f"PDH SWEPT (External Liquidity Taken at {pdh:.2f})"
    elif recent_low < pdl and latest_close > pdl:
        sweep_status = f"PDL SWEPT (External Liquidity Taken at {pdl:.2f})"

    # Fair Value Gaps (FVG) — Internal Range Liquidity
    bull_fvg = None
    bear_fvg = None
    for i in range(len(df) - 1, 2, -1):
        c1_high, c1_low = float(df["High"].iloc[i - 2]), float(df["Low"].iloc[i - 2])
        c3_high, c3_low = float(df["High"].iloc[i]), float(df["Low"].iloc[i])

        if bull_fvg is None and c3_low > c1_high:
            mid = (c1_high + c3_low) / 2.0
            bull_fvg = (c1_high, c3_low, mid)
        if bear_fvg is None and c3_high < c1_low:
            mid = (c3_high + c1_low) / 2.0
            bear_fvg = (c3_high, c1_low, mid)
        if bull_fvg and bear_fvg:
            break

    # CISD (Change in State of Delivery)
    cisd_status = "None Detected"
    closes = df["Close"].values
    opens = df["Open"].values
    n = len(df) - 1
    if n >= 3:
        if closes[n - 1] < opens[n - 1]:
            leg_open = opens[n - 1]
            k = n - 2
            while k >= 0 and closes[k] < opens[k]:
                leg_open = opens[k]
                k -= 1
            if closes[n] > leg_open:
                cisd_status = f"BULLISH CISD (Closed above {leg_open:.2f})"
        elif closes[n - 1] > opens[n - 1]:
            leg_open = opens[n - 1]
            k = n - 2
            while k >= 0 and closes[k] > opens[k]:
                leg_open = opens[k]
                k -= 1
            if closes[n] < leg_open:
                cisd_status = f"BEARISH CISD (Closed below {leg_open:.2f})"

    return {
        "price": current_price,
        "pdh": pdh,
        "pdl": pdl,
        "bsl": bsl,
        "ssl": ssl,
        "sweep_status": sweep_status,
        "bull_fvg": bull_fvg,
        "bear_fvg": bear_fvg,
        "cisd_status": cisd_status,
    }


def render_tradingview_widget(tv_symbol: str, interval: str = "15", height: int = 540):
    """Embed clean live TradingView Advanced Chart (pure candlesticks, zero indicators)."""
    html = f"""
    <div class="tradingview-widget-container" style="height:{height}px;width:100%;">
      <div id="tv_chart" style="height:100%;width:100%;"></div>
      <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
      <script type="text/javascript">
      new TradingView.widget({{
        "autosize": true,
        "symbol": "{tv_symbol}",
        "interval": "{interval}",
        "timezone": "Africa/Lagos",
        "theme": "light",
        "style": "1",
        "locale": "en",
        "toolbar_bg": "#f1f3f6",
        "enable_publishing": false,
        "hide_side_toolbar": false,
        "allow_symbol_change": true,
        "container_id": "tv_chart"
      }});
      </script>
    </div>
    """
    components.html(html, height=height + 20)


def load_log():
    if os.path.exists(LOG_FILE):
        return pd.read_csv(LOG_FILE)
    return pd.DataFrame(columns=[
        "Timestamp (WAT)", "Event", "Forecast", "Previous", "Actual",
        "DXY Bias", "US10Y Bias", "Gold Bias", "NAS100 Bias", "Conviction", "Confirmation", "Outcome"
    ])


def save_log_row(row_dict):
    df = load_log()
    df = pd.concat([pd.DataFrame([row_dict]), df], ignore_index=True)
    df.to_csv(LOG_FILE, index=False)


# ---------------------------------------------------------
# UI LAYOUT
# ---------------------------------------------------------
st.title("📊 DXY, Gold, NAS100 & US10Y — Pure ICT News Analyzer")
st.caption("Pre-News Scenario Matrix → T + 3 Min Live Confirmation → Pure ICT Liquidity, FVG, Turtle Soup & CISD (WAT / Lagos Time)")

tab_pre, tab_post, tab_log, tab_chart = st.tabs([
    "1️⃣ Pre-News Calendar & Scenarios",
    "2️⃣ T + 3 Min Live Analyzer",
    "3️⃣ Signal Log & Hit-Rate Tracker",
    "4️⃣ ICT Chart & Liquidity (Pepperstone)",
])

# --- TAB 1: PRE-NEWS ---
with tab_pre:
    col_a, col_b = st.columns([3, 1])
    with col_a:
        st.subheader("This Week's USD High & Medium Impact Events")
    with col_b:
        if st.button("🔄 Refresh Calendar"):
            fetch_ff_calendar.clear()

    df_cal, err = fetch_ff_calendar()
    if err:
        st.warning(f"Could not fetch live Forex Factory feed ({err}). You can still use Tab 2 manually.")
    elif df_cal.empty:
        st.info("No USD High/Medium impact events found in this week's feed.")
    else:
        impact_filter = st.multiselect(
            "Filter Impact",
            ["High", "Medium"],
            default=["High", "Medium"],
        )
        filtered = df_cal[df_cal["Impact"].isin(impact_filter)].copy()
        actuals_map, act_err = fetch_ff_actuals()
        filtered["Actual"] = filtered["Event"].map(actuals_map).fillna("")
        st.dataframe(filtered, width="stretch", hide_index=True)
        if act_err:
            st.caption(f"Note: Live Forex Factory Actual fetch unavailable ({act_err}). You can enter Actual manually below.")

        st.markdown("### Pre-News If / Then Scenario Playbook")
        selected_ev = st.selectbox("Select an event to map out scenarios:", filtered["Event"].unique())
        row = filtered[filtered["Event"] == selected_ev].iloc[0]
        inv = is_inverted_indicator(selected_ev)

        st.markdown("#### Quick Post-Release Check")
        qc1, qc2 = st.columns([2, 1])
        with qc1:
            quick_actual = st.text_input(
                quick_actual = st.text_input(
                f"Enter Actual value for {selected_ev} (leave blank before release):",
                value=row.get("Actual", ""),
                key=f"quick_act_{selected_ev}",
                placeholder=f"e.g. {row['Forecast'] or '92.2'}",
            )
        with qc2:
            st.caption(f"**Forecast:** {row['Forecast'] or 'N/A'}\n\n**Previous:** {row['Previous'] or 'N/A'}")

        if quick_actual.strip():
            quick_res = analyze_release(
                selected_ev,
                row["Forecast"] or "0",
                row["Previous"] or "0",
                quick_actual,
                "",
            )
            if quick_res["status"] == "ERROR":
                st.warning(quick_res["message"])
            else:
                qm1, qm2, qm3, qm4, qm5 = st.columns(5)
                qm1.metric("DXY Bias", quick_res["dxy_bias"])
                qm2.metric("US10Y Bias", quick_res["us10y_bias"])
                qm3.metric("Gold Bias", quick_res["gold_bias"])
                qm4.metric("NAS100 Bias", quick_res["nas_bias"])
                qm5.metric("Surprise (%)", f"{quick_res['pct_surprise']:+.1f}%")

        c1, c2 = st.columns(2)
        with c1:
            st.success(
                f"**If Actual > {row['Forecast'] or 'Forecast'} (Hot Beat)**\n\n"
                + ("• **DXY:** Bearish (↓)\n• **US10Y:** Lower (↓)\n• **Gold & NAS100:** Bullish (↑)\n• *Reason: Inverted indicator (higher = weaker USD labor market).*"
                   if inv else
                   "• **DXY:** Bullish (↑)\n• **US10Y:** Higher (↑)\n• **Gold & NAS100:** Bearish (↓)\n• *Reason: Stronger growth/inflation → Fed stays hawkish.*")
            )
        with c2:
            st.error(
                f"**If Actual < {row['Forecast'] or 'Forecast'} (Cool Miss)**\n\n"
                + ("• **DXY:** Bullish (↑)\n• **US10Y:** Higher (↑)\n• **Gold & NAS100:** Bearish (↓)\n• *Reason: Inverted indicator (lower = tighter USD labor market).*"
                   if inv else
                   "• **DXY:** Bearish (↓)\n• **US10Y:** Lower (↓)\n• **Gold & NAS100:** Bullish (↑)\n• *Reason: Cooling growth/inflation → boosts rate-cut odds.*")
            )

# --- TAB 2: T + 3 MIN ANALYZER ---
with tab_post:
    st.subheader("T + 3 Minutes Post-News Analysis + Live DXY / Gold / NAS100 / US10Y Check")
    st.write("Wait **3 minutes** after the release so initial algorithmic whipsaws/Turtle Soup sweeps settle, enter the numbers below, and check live market alignment:")

    col1, col2 = st.columns(2)
    with col1:
        ev_name = st.text_input("Event Name", value="Core CPI m/m")
        fc_val = st.text_input("Forecast", value="0.3%")
        prev_val = st.text_input("Previous (Original)", value="0.3%")
    with col2:
        act_val = st.text_input("Actual (Just Released)", value="0.5%")
        rev_val = st.text_input("Revised Previous (Optional)", value="")
        lookback = st.slider("Live confirmation lookback (minutes/bars)", 1, 15, 3)

    if st.button("⚡ Analyze T + 3m Impact & Fetch Live Data", type="primary"):
        res = analyze_release(ev_name, fc_val, prev_val, act_val, rev_val)
        if res["status"] == "ERROR":
            st.error(res["message"])
        else:
            st.divider()
            m1, m2, m3, m4, m5 = st.columns(5)
            m1.metric("DXY Bias", res["dxy_bias"])
            m2.metric("US10Y Bias", res["us10y_bias"])
            m3.metric("Gold Bias", res["gold_bias"])
            m4.metric("NAS100 Bias", res["nas_bias"])
            m5.metric("Surprise (%)", f"{res['pct_surprise']:+.1f}%")

            if "HIGH" in res["conviction"]:
                st.success(f"**Conviction: {res['conviction']}** — {res['action']}")
            elif "MODERATE" in res["conviction"]:
                st.warning(f"**Conviction: {res['conviction']}** — {res['action']}")
            else:
                st.info(f"**Conviction: {res['conviction']}** — {res['action']}")

            if res["has_revision"]:
                st.caption(
                    f"Revision detected: Prior figure changed by {res['revision_diff']:+.4g}. "
                    + ("⚠️ **Conflicts with headline!**" if res["revision_conflicts"] else "Supports/aligns with headline.")
                )

            st.markdown("#### Live Market Confirmation (Yahoo Finance)")
            with st.spinner("Fetching live DXY, Gold, NAS100 & US10Y candles..."):
                snap = fetch_live_snapshot(lookback_bars=lookback)
                conf_label, conf_details, _ = evaluate_confirmation(res["usd_dir"], snap)

            lc1, lc2, lc3, lc4 = st.columns(4)
            for col_obj, (asset, info) in zip([lc1, lc2, lc3, lc4], snap.items()):
                if info.get("ok"):
                    delta_str = f"{info['abs_chg']:+.3f} ({info['pct_chg']:+.2f}%) over {info['bars']} bar(s)"
                    col_obj.metric(asset, f"{info['price']:.3f}", delta=delta_str)
                else:
                    col_obj.metric(asset, "N/A", delta=info.get("error", "Unavailable"), delta_color="off")

            if "FULL CONFIRMATION" in conf_label:
                st.success(f"**Confirmation Status: {conf_label}** — {conf_details}")
            elif "PARTIAL" in conf_label:
                st.warning(f"**Confirmation Status: {conf_label}** — {conf_details}")
            elif "DIVERGENCE" in conf_label:
                st.error(f"**Confirmation Status: {conf_label}** — {conf_details}")
            else:
                st.info(f"**Confirmation Status: {conf_label}** — {conf_details}")

            st.session_state["last_result"] = {
                "Timestamp (WAT)": datetime.now(WAT).strftime("%Y-%m-%d %H:%M"),
                "Event": ev_name,
                "Forecast": fc_val,
                "Previous": prev_val,
                "Actual": act_val,
                "DXY Bias": res["dxy_bias"],
                "US10Y Bias": res["us10y_bias"],
                "Gold Bias": res["gold_bias"],
                "NAS100 Bias": res["nas_bias"],
                "Conviction": res["conviction"],
                "Confirmation": conf_label,
            }

    if "last_result" in st.session_state:
        st.markdown("#### Log Result to Track Your Real Hit Rate")
        outcome = st.selectbox("Did price follow the bias after T + 3m?", ["Pending", "Win", "Loss", "No Trade"])
        if st.button("💾 Save to Hit-Rate Log"):
            row_to_save = dict(st.session_state["last_result"])
            row_to_save["Outcome"] = outcome
            save_log_row(row_to_save)
            st.success("Saved! Check Tab 3 to see your updated win rate.")

# --- TAB 3: HIT-RATE TRACKER ---
with tab_log:
    st.subheader("Verified Hit-Rate Tracker")
    log_df = load_log()
    if log_df.empty:
        st.info("No signals logged yet. Analyze an event in Tab 2 and save it to start tracking your win rate.")
    else:
        closed = log_df[log_df["Outcome"].isin(["Win", "Loss"])]
        wins = (closed["Outcome"] == "Win").sum()
        total = len(closed)
        win_rate = (wins / total * 100.0) if total > 0 else 0.0

        c1, c2, c3 = st.columns(3)
        c1.metric("Closed Signals", total)
        c2.metric("Wins", wins)
        c3.metric("Actual Win Rate", f"{win_rate:.1f}%", delta="Target: 70%")

        st.dataframe(log_df, width="stretch", hide_index=True)

# --- TAB 4: PURE ICT CHART & LIQUIDITY (PEPPERSTONE) ---
with tab_chart:
    st.subheader("📈 Pure ICT Liquidity, FVG & CISD Analyzer (Pepperstone)")

    cc1, cc2 = st.columns([2, 1])
    with cc1:
        asset_choice = st.selectbox(
            "Select Market",
            [
                "Gold - Pepperstone (XAUUSD)",
                "NAS100 - Pepperstone (NAS100)",
                "DXY (US Dollar Index)",
                "US10Y (10-Year Yield)",
            ],
        )
    with cc2:
        tf_choice = st.selectbox("Timeframe (Alignment)", ["1d", "1h", "15m", "5m"], index=2)

    asset_map = {
        "Gold - Pepperstone (XAUUSD)": ("PEPPERSTONE:XAUUSD", "GC=F"),
        "NAS100 - Pepperstone (NAS100)": ("PEPPERSTONE:NAS100", "NQ=F"),
        "DXY (US Dollar Index)": ("TVC:DXY", "DX-Y.NYB"),
        "US10Y (10-Year Yield)": ("TVC:US10Y", "^TNX"),
    }
    tv_sym, yf_sym = asset_map[asset_choice]
    tv_interval = {"1d": "D", "1h": "60", "15m": "15", "5m": "5"}[tf_choice]
    yf_period = {"1d": "3mo", "1h": "1mo", "15m": "5d", "5m": "5d"}[tf_choice]

    with st.spinner(f"Scanning {tf_choice} ICT Liquidity, FVGs & CISD..."):
        ict = analyze_ict_structure(yf_sym, interval=tf_choice, period=yf_period)

    if ict:
        z1, z2, z3, z4 = st.columns(4)
        z1.metric("Current Price (Proxy)", f"{ict['price']:.2f}")
        z2.metric("External High (PDH / BSL)", f"{ict['pdh']:.2f} / {ict['bsl']:.2f}")
        z3.metric("External Low (PDL / SSL)", f"{ict['pdl']:.2f} / {ict['ssl']:.2f}")
        z4.metric("CISD Status", ict["cisd_status"].split("(")[0].strip())

        st.markdown("#### Internal Liquidity (FVGs & 50% Consequent Encroachment)")
        f1, f2 = st.columns(2)
        with f1:
            if ict["bull_fvg"]:
                lo, hi, ce = ict["bull_fvg"]
                st.success(f"**Bullish FVG (Buy POI):** `{lo:.2f}` – `{hi:.2f}` | **50% CE:** `{ce:.2f}`")
            else:
                st.info("**Bullish FVG:** None detected in recent structure.")
        with f2:
            if ict["bear_fvg"]:
                lo, hi, ce = ict["bear_fvg"]
                st.error(f"**Bearish FVG (Sell POI):** `{lo:.2f}` – `{hi:.2f}` | **50% CE:** `{ce:.2f}`")
            else:
                st.info("**Bearish FVG:** None detected in recent structure.")

        if "SWEPT" in ict["sweep_status"]:
            st.warning(f"🐢 **Turtle Soup / Sweep Alert:** {ict['sweep_status']}")
        else:
            st.caption(f"**Liquidity Sweep Status:** {ict['sweep_status']}")

        if "BULLISH CISD" in ict["cisd_status"]:
            st.success(f"⚡ **{ict['cisd_status']}** — Stop Loss idea: below the swept SSL / displacement low.")
        elif "BEARISH CISD" in ict["cisd_status"]:
            st.error(f"⚡ **{ict['cisd_status']}** — Stop Loss idea: above the swept BSL / displacement high.")
    else:
        st.warning("Could not fetch enough candles for ICT structure analysis right now.")

    st.markdown(f"#### Live Pepperstone TradingView Chart — `{tv_sym}` ({tf_choice} • WAT)")
    render_tradingview_widget(tv_sym, interval=tv_interval, height=540)