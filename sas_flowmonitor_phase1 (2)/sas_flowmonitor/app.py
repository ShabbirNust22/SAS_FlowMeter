"""S.A.S. Engineering - Flowmeter Monitor

Tabs: Live monitor | Client view (flow rate vs time) | Analysis (shifts, daily) | Tools
Run:  streamlit run app.py     (or double-click run_dashboard.bat)
"""
import base64
import struct
import time
from collections import deque
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import database
import modbus_reader as mr

# --------------------------------------------------------------------------
# Configuration (everything has a default so an older config.json still works)
# --------------------------------------------------------------------------
BASE = Path(__file__).parent
LOGO = BASE / "logo" / "company_logo.png"
cfg = mr.load_config()
M, S = cfg["meter"], cfg["serial"]
B = {"company": "S.A.S. Engineering", "tagline": "50+ years of service excellence",
     "primary": "#0f7c8a", "navy": "#12263a", "accent": "#294c98"}
B.update(cfg.get("branding", {}))
SHIFTS = cfg.get("shifts") or [{"name": "Office hours", "start": 8, "end": 17},
                               {"name": "Evening shift", "start": 18, "end": 23}]
DIAM_MM = float(cfg.get("pipe_diameter_mm", 80))
AREA_M2 = float(np.pi * (DIAM_MM / 2000.0) ** 2)
QMIN, QMAX = float(M["q_min_m3h"]), float(M["q_max_m3h"])
SIM, MODBUS = "Simulator", "Modbus RTU (RS-485)"
GMT_OFFSET = time.localtime().tm_gmtoff
FONT = "Segoe UI, Helvetica Neue, Arial, sans-serif"

st.set_page_config(page_title=f"{B['company']} Flowmeter Monitor", page_icon="💧", layout="wide")

CSS = """
<style>
.block-container{padding-top:1rem;max-width:1380px}
html,body,[class*="css"]{font-family:'Segoe UI','Helvetica Neue',Arial,sans-serif}
.hdr{display:flex;align-items:center;gap:22px;border:1px solid #d9e2e8;border-radius:10px;
     padding:16px 22px 14px;margin-bottom:14px;
     background:linear-gradient(90deg,%PRIMARY%,%ACCENT%) top/100% 5px no-repeat,#fff}
.hdr img{height:96px;mix-blend-mode:multiply}
.hdr .t{font-size:2.3rem;font-weight:700;color:%NAVY%;line-height:1.1}
.hdr .s{color:#5a7282;font-size:1.05rem;margin-top:4px}
.hdr .chips{margin-left:auto;display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.hdr .chips span{background:#e6edf1;color:%NAVY%;border-radius:14px;padding:4px 12px;font-size:.9rem;font-weight:600}
button[data-baseweb="tab"]{font-size:1.05rem;font-weight:600}
.kpi{background:#fff;border:1px solid #d9e2e8;border-radius:8px;padding:14px 18px;height:100%}
.kpi .l{color:#5a7282;font-size:1rem}
.kpi .n{font-size:2.1rem;font-weight:600;font-variant-numeric:tabular-nums;color:%NAVY%;line-height:1.25}
.kpi.hero .n{font-size:3.8rem;line-height:1.1}
.kpi .u{font-size:1.1rem;color:#5a7282;margin-left:6px;font-weight:400}
.kpi.sm .n{font-size:1.6rem}
.kpi.ok{border-left:6px solid #1f8a5b}.kpi.high{border-left:6px solid #c0392b}
.kpi.low{border-left:6px solid #d98e04}.kpi.off{border-left:6px solid #8a9aa6}
.kpi.plain{border-left:6px solid %PRIMARY%}
.diag{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;background:#fff;border:1px solid #d9e2e8;
      border-radius:8px;padding:10px 16px;margin-bottom:12px}
.diag .k{color:#5a7282;font-size:.78rem}.diag .v{font-weight:600;color:%NAVY%;font-size:1.05rem}
.pill{display:inline-block;padding:2px 10px;border-radius:10px;font-size:.85rem;font-weight:700}
.pill.g{background:#dff3e8;color:#14683f}.pill.r{background:#fbe1de;color:#9b2a1e}
.pill.y{background:#fff1d1;color:#7a5600}
.ins{background:#fff;border:1px solid #d9e2e8;border-radius:8px;padding:10px 18px}
.ins div{padding:5px 0;color:%NAVY%;font-size:1rem}
.ins .dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:10px}
.dot.ok{background:#1f8a5b}.dot.warn{background:#d98e04}.dot.bad{background:#c0392b}.dot.info{background:%PRIMARY%}
.sec{font-size:1.15rem;font-weight:700;color:%NAVY%;margin:6px 0 8px}
.foot{color:#7b8d99;font-size:.8rem;text-align:center;margin-top:18px}
</style>
"""
st.markdown(CSS.replace("%PRIMARY%", B["primary"]).replace("%NAVY%", B["navy"])
            .replace("%ACCENT%", B["accent"]), unsafe_allow_html=True)

ss = st.session_state
ss.setdefault("reader", None)
ss.setdefault("hist", deque(maxlen=20000))
ss.setdefault("detect_msg", "")
ss.setdefault("log_to_db", True)
ss.setdefault("calc_vol", 0.0)
ss.setdefault("last_t", None)


# --------------------------------------------------------------------------
# Sidebar
# --------------------------------------------------------------------------
ports = mr.available_ports()
port_names = [p["port"] for p in ports]
with st.sidebar:
    if LOGO.exists():
        st.image(str(LOGO), width=190)
    st.header("Flowmeter Connection")
    mode = st.radio("Data source", [SIM, MODBUS],
                    help="Use the simulator to test the dashboard without hardware.")
    port = baud = parity = slave = None
    if mode == MODBUS:
        if not ports:
            st.warning("No serial ports found. Plug in the RS-485 to USB converter.")
        port = st.selectbox("COM port", port_names or ["(none)"],
                            format_func=lambda p: next((f"{x['port']}  {x['description']}"
                                                        for x in ports if x["port"] == p), p))
        bauds = [2400, 4800, 9600, 19200, 38400, 115200]
        baud = st.selectbox("Baud rate", bauds, index=bauds.index(S["baudrate"]))
        parity = st.selectbox("Parity", ["N", "E", "O"], index=["N", "E", "O"].index(S["parity"]))
        slave = st.number_input("Slave ID", 1, 247, S["slave_id"])
        if st.button("Auto-detect settings", width="stretch", disabled=not ports):
            box = st.empty()
            found = mr.autodetect(cfg, progress=lambda t: box.caption(f"Trying {t}"))
            box.empty()
            ss.detect_msg = (f"Found: {found['port']}, {found['baud']} baud, parity {found['parity']}, "
                             f"slave {found['slave']}. Select these values above." if found else
                             "No response. Check wiring (A/B), power, and the register map in config.json.")
        if ss.detect_msg:
            st.info(ss.detect_msg)
    interval = st.slider("Polling interval (s)", 0.5, 10.0, float(S["poll_interval_s"]), 0.5)
    alarm_hi = st.number_input("High-flow alarm (m³/h)", 1.0, 500.0, float(M["high_alarm_m3h"]), 1.0)
    site = st.text_input("Site / client name (shown on charts)", value="")
    ss.log_to_db = st.toggle("Log to SQLite + CSV", ss.log_to_db)

    c1, c2 = st.columns(2)
    if c1.button("Connect", type="primary", width="stretch"):
        if ss.reader:
            ss.reader.close()
        if mode == SIM:
            ss.reader = mr.SimulatedReader(cfg, interval)
        else:
            rd = mr.ModbusReader(cfg, port, baud, parity, int(slave), interval)
            rd.connect()
            ss.reader = rd
        ss.hist.clear()
        ss.calc_vol, ss.last_t = 0.0, None
    if c2.button("Disconnect", width="stretch") and ss.reader:
        ss.reader.close()
        ss.reader = None


# --------------------------------------------------------------------------
# Header
# --------------------------------------------------------------------------
logo64 = base64.b64encode(LOGO.read_bytes()).decode() if LOGO.exists() else ""
chips = "".join(f"<span>{c}</span>" for c in (M["tag"], M["model"], f"Range {QMIN:g}–{QMAX:g} m³/h"))
st.markdown(
    '<div class="hdr">' + (f'<img src="data:image/png;base64,{logo64}"/>' if logo64 else "")
    + f'<div><div class="t">Flowmeter Monitor</div>'
      f'<div class="s">{site or "Electromagnetic flowmeter · live monitoring"}</div></div>'
    + f'<div class="chips">{chips}</div></div>', unsafe_allow_html=True)


# --------------------------------------------------------------------------
# Data helpers
# --------------------------------------------------------------------------
def poll():
    """One reading from the connected source, stored in session memory and the database."""
    r = ss.reader
    if r is None:
        return
    v = r.read()
    if v is None:
        return
    now = time.time()
    v["t"] = now
    q = v.get("flow_m3h")
    if q is not None and np.isfinite(q):
        if ss.last_t:
            dt = min(now - ss.last_t, max(10.0, 5 * interval))
            if q > 0:
                ss.calc_vol += q * dt / 3600
        ss.last_t = now
    ss.hist.append(v)
    if ss.log_to_db:
        try:
            database.log_reading(M["tag"], v, "SIMULATED" if isinstance(r, mr.SimulatedReader) else "MODBUS")
        except Exception as e:  # noqa: BLE001
            st.warning(f"Logging failed: {e}")


def frame() -> pd.DataFrame:
    if not ss.hist:
        return pd.DataFrame()
    df = pd.DataFrame(list(ss.hist))
    df = df[np.isfinite(df["flow_m3h"].astype(float))].reset_index(drop=True)
    if df.empty:
        return df
    df["time"] = pd.to_datetime(df["t"], unit="s", utc=True).dt.tz_convert(None) + pd.Timedelta(seconds=GMT_OFFSET)
    return df


def last_seconds(df: pd.DataFrame, secs):
    return df if secs is None or df.empty else df[df["t"] >= df["t"].iloc[-1] - secs]


def volume_m3(t: np.ndarray, q: np.ndarray, cap: float = 60.0) -> float:
    """Integrate positive flow (m3/h) over time (s). Gaps longer than `cap` seconds count as no data."""
    if len(t) < 2:
        return 0.0
    dt = np.diff(t, prepend=t[0])
    dt = np.where(dt > cap, 0.0, dt)
    return float(np.sum(np.clip(q, 0, None) * dt) / 3600)


def status_of(q: float, names: list):
    if names:
        return " / ".join(names).upper(), "high"
    if q >= alarm_hi:
        return "HIGH FLOW", "high"
    if q < QMIN:
        return "BELOW RANGE", "low"
    return "NORMAL", "ok"


def fmt(v, spec):
    return "n/a" if v is None or v != v else format(v, spec)


def kpi(col, label, value, unit="", css="plain"):
    col.markdown(f'<div class="kpi {css}"><div class="l">{label}</div>'
                 f'<div class="n">{value}<span class="u">{unit}</span></div></div>', unsafe_allow_html=True)


def insights(w: pd.DataFrame):
    """Plain-language, statistical read-out of the selected window. Returns [(level, text)]."""
    if len(w) < 8:
        return [("info", "Collecting data: insights appear after a few readings.")]
    out = []
    t = w["t"].to_numpy(float)
    y = w["flow_m3h"].to_numpy(float)
    bad = float(np.mean((y < -0.02 * QMAX) | (y > 1.15 * QMAX)))
    if bad > 0.02:
        out.append(("bad", f"{bad * 100:.0f}% of readings are negative or above the meter range. This usually means "
                           "the register type, word order or scale in config.json is wrong, not that the flow is "
                           "unusual. Verify with the Decoder finder (Tools tab) before showing this to a client."))
    if "velocity_ms" in w:
        v = w["velocity_ms"].to_numpy(float)
        expected = float(np.nanmedian(v[-30:])) * AREA_M2 * 3600
        q_med = float(np.nanmedian(y[-30:]))
        if np.isfinite(expected) and expected > 1 and q_med > 1:
            ratio = q_med / expected
            if 0.9 <= ratio <= 1.1:
                out.append(("ok", f"Flow and velocity agree (within 10%) for a DN{DIAM_MM:g} pipe, "
                                  "so the decoding looks consistent."))
            else:
                out.append(("warn", f"Flow reads {ratio:.2f}x what the velocity reading implies for a DN{DIAM_MM:g} "
                                    "pipe. One of the two registers is probably decoded with the wrong scale or type."))
    mean = float(np.mean(y))
    recent = w.tail(min(len(w), 150))
    tr, yr = recent["t"].to_numpy(float), recent["flow_m3h"].to_numpy(float)
    if tr[-1] - tr[0] > 30:
        slope = float(np.polyfit(tr - tr[0], yr, 1)[0]) * 60
        if abs(slope) < max(0.01 * abs(np.mean(yr)), 0.2):
            out.append(("info", f"Flow is steady around {np.mean(yr):.1f} m³/h."))
        else:
            out.append(("info", f"Flow is {'rising' if slope > 0 else 'falling'} by about {abs(slope):.1f} m³/h per minute."))
    cv = float(np.std(y) / abs(mean)) if abs(mean) > 1e-6 else 0.0
    if abs(mean) > 1:
        out.append(("info", "Flow is very stable." if cv < 0.03 else "Flow is stable." if cv < 0.10
                    else "Flow fluctuates strongly in this window."))
    med = float(np.median(y))
    mad = float(np.median(np.abs(y - med)))
    spikes = int(np.sum(np.abs(y - med) > max(6 * 1.4826 * mad, 0.05 * QMAX)))
    if spikes:
        out.append(("warn", f"{spikes} sudden spike(s) detected in this window."))
    inr = float(np.mean((y >= QMIN) & (y < QMAX)))
    out.append(("ok" if inr > 0.9 else "info", f"{inr * 100:.0f}% of readings are inside the meter range "
                                               f"({QMIN:g}–{QMAX:g} m³/h)."))
    return out


def render_insights(items):
    html = "".join(f'<div><span class="dot {lvl}"></span>{txt}</div>' for lvl, txt in items)
    st.markdown(f'<div class="ins">{html}</div>', unsafe_allow_html=True)


def flow_fig(w: pd.DataFrame, smooth: int = 1, height: int = 400, title: str = ""):
    x, y = w["time"], w["flow_m3h"]
    fig = go.Figure()
    fig.add_hrect(y0=QMIN, y1=QMAX, fillcolor="rgba(31,138,91,.06)", line_width=0, layer="below")
    if smooth > 1:
        ys = y.rolling(smooth, min_periods=1).mean()
        fig.add_trace(go.Scatter(x=x, y=y, mode="lines", name="Reading",
                                 line=dict(color="rgba(15,124,138,.35)", width=1.2),
                                 hovertemplate="%{x|%H:%M:%S}  %{y:.2f} m³/h<extra>Reading</extra>"))
        fig.add_trace(go.Scatter(x=x, y=ys, mode="lines", name=f"Trend ({smooth}-point average)",
                                 line=dict(color=B["primary"], width=3), fill="tozeroy",
                                 fillcolor="rgba(15,124,138,.10)",
                                 hovertemplate="%{x|%H:%M:%S}  %{y:.2f} m³/h<extra>Trend</extra>"))
    else:
        fig.add_trace(go.Scatter(x=x, y=y, mode="lines", name="Flow rate",
                                 line=dict(color=B["primary"], width=3), fill="tozeroy",
                                 fillcolor="rgba(15,124,138,.10)",
                                 hovertemplate="%{x|%H:%M:%S}  %{y:.2f} m³/h<extra></extra>"))
    fig.add_trace(go.Scatter(x=[x.iloc[-1]], y=[y.iloc[-1]], mode="markers", showlegend=False, hoverinfo="skip",
                             marker=dict(color=B["primary"], size=10, line=dict(color="#fff", width=2))))
    fig.add_hline(y=alarm_hi, line=dict(color="#c0392b", dash="dash", width=1.5),
                  annotation_text=f"High alarm {alarm_hi:g}", annotation_position="top left")
    fig.add_hline(y=QMIN, line=dict(color="#d98e04", dash="dot", width=1.5),
                  annotation_text=f"Range min {QMIN:g}", annotation_position="bottom left")
    if y.max() > 0:
        i = int(y.values.argmax())
        fig.add_annotation(x=x.iloc[i], y=y.iloc[i], text=f"Peak {y.iloc[i]:.1f}", showarrow=True, arrowhead=2,
                           ax=0, ay=-34, font=dict(color=B["navy"], size=12), bgcolor="#fff",
                           bordercolor="#d9e2e8")
    ymax = max(1.2 * QMAX, min(float(y.max()) * 1.05, 3 * QMAX))
    ymin = min(0.0, max(float(y.min()) * 1.1, -0.5 * QMAX))
    span = (x.iloc[-1] - x.iloc[0]).total_seconds()
    fig.update_layout(
        template="plotly_white", height=height, margin=dict(l=10, r=10, t=46 if title else 10, b=10),
        title=dict(text=title, font=dict(size=18, color=B["navy"]), x=0.01) if title else None,
        font=dict(family=FONT, color=B["navy"]), hovermode="x unified",
        yaxis=dict(title="Flow rate (m³/h)", range=[ymin, ymax], gridcolor="#e6edf1"),
        xaxis=dict(title="Time", gridcolor="#eef2f5", tickformat="%H:%M:%S" if span < 7200 else "%d %b %H:%M"),
        legend=dict(orientation="h", y=1.08, x=1, xanchor="right"),
        showlegend=smooth > 1)
    return fig


CHART_CFG = {"displaylogo": False,
             "toImageButtonOptions": {"format": "png", "filename": "flow_rate_vs_time", "scale": 2}}


# --------------------------------------------------------------------------
# Tabs
# --------------------------------------------------------------------------
tab_live, tab_client, tab_an, tab_tools = st.tabs(
    ["Live monitor", "Client view: flow vs time", "Analysis & shifts", "Tools"])

# ------------------------------------------------------------ Live monitor --
with tab_live:
    live_window = st.radio("Chart window", ["2 min", "10 min", "1 hour", "All"], index=1, horizontal=True)
    LIVE_SECS = {"2 min": 120, "10 min": 600, "1 hour": 3600, "All": None}[live_window]


    def live():
        poll()
        r = ss.reader
        d = r.diag if r else None
        link_ok = bool(r and d.connected and d.polls_ok and not d.last_error)
        pill = ('<span class="pill g">CONNECTED</span>' if link_ok else
                '<span class="pill r">NO LINK</span>' if r else '<span class="pill y">IDLE</span>')
        cells = [("Link", pill), ("Port", d.port if d and d.port else "-"),
                 ("Baud / parity", f"{d.baudrate} {d.parity}" if d else "-"),
                 ("Slave ID", d.slave_id if d else "-"),
                 ("Poll interval", f"{d.poll_interval_s:g} s" if d else "-"),
                 ("OK / failed polls", f"{d.polls_ok} / {d.polls_failed}" if d else "-")]
        st.markdown('<div class="diag">' + "".join(
            f'<div><div class="k">{k}</div><div class="v">{v}</div></div>' for k, v in cells) + "</div>",
            unsafe_allow_html=True)
        if d and d.last_error:
            st.error(f"Last error: {d.last_error}")

        df = frame()
        if df.empty:
            if r is None:
                st.info("Press **Connect** in the sidebar. Start with the Simulator to preview the dashboard.")
            else:
                st.warning("Port is open but no valid reading yet. See the last error above; the register map in "
                           "config.json probably does not match the meter. Use the Decoder finder in the Tools tab.")
            return
        last = df.iloc[-1]
        q = float(last["flow_m3h"])
        sw = last.get("status_word", 0)
        sw = 0 if sw is None or pd.isna(sw) else int(sw)
        label, css = status_of(q, mr.decode_status(sw, cfg["status_bits"]))
        w = last_seconds(df, LIVE_SECS)

        k = st.columns([2.4, 1.2, 1.2, 1.4])
        kpi(k[0], "Flow rate", f"{q:,.2f}", "m³/h", f"hero {css}")
        kpi(k[1], "Flow rate", f"{q / 3.6:,.3f}", "L/s", css)
        kpi(k[2], "Velocity", fmt(last.get("velocity_ms"), ".2f"), "m/s", "plain")
        kpi(k[3], "Status", label, "", css)
        st.write("")
        k2 = st.columns(4)
        kpi(k2[0], "Totalizer (meter)", fmt(last.get("totalizer_m3"), ",.2f"), "m³", "plain sm")
        kpi(k2[1], "Volume since connect (calculated)", f"{ss.calc_vol:,.3f}", "m³", "plain sm")
        kpi(k2[2], "Current output", fmt(last.get("current_mA"), ".2f"), "mA", "plain sm")
        kpi(k2[3], "Average (window)", f"{w['flow_m3h'].mean():.2f}", "m³/h", "plain sm")
        st.plotly_chart(flow_fig(w, smooth=1, height=360), width="stretch", config=CHART_CFG)

        s = st.columns(4)
        s[0].metric("Min", f"{w['flow_m3h'].min():.2f} m³/h")
        s[1].metric("Average", f"{w['flow_m3h'].mean():.2f} m³/h")
        s[2].metric("Max", f"{w['flow_m3h'].max():.2f} m³/h")
        s[3].metric("Samples", f"{len(w):,}")


    st.fragment(run_every=interval if ss.reader else None)(live)()

# ------------------------------------------------------------ Client view ---
with tab_client:
    cc = st.columns([3, 2, 2])
    cwin = cc[0].radio("Time window", ["5 min", "15 min", "1 hour", "6 hours", "Whole session"], index=1,
                       horizontal=True)
    smooth_on = cc[1].toggle("Show smoothed trend", value=True,
                             help="Adds a moving-average line over the raw readings.")
    smooth_n = cc[2].slider("Smoothing (readings)", 3, 30, 8, disabled=not smooth_on)
    CSECS = {"5 min": 300, "15 min": 900, "1 hour": 3600, "6 hours": 21600, "Whole session": None}[cwin]


    def client():
        df = frame()
        if df.empty:
            st.info("Connect the meter (or the Simulator) to see the flow rate vs time chart.")
            return
        w = last_seconds(df, CSECS)
        y = w["flow_m3h"].to_numpy(float)
        items = insights(w)
        if any(lvl == "bad" for lvl, _ in items):
            st.error("Data quality check failed: the readings are not yet reliable enough to present to a client.")
        title = f"{site + ' · ' if site else ''}Flow rate vs time"
        st.plotly_chart(flow_fig(w, smooth=smooth_n if smooth_on else 1, height=470, title=title),
                        width="stretch", config=CHART_CFG)
        k = st.columns(4)
        kpi(k[0], "Current flow", f"{y[-1]:,.1f}", "m³/h", "plain")
        kpi(k[1], f"Average ({cwin})", f"{np.mean(y):,.1f}", "m³/h", "plain")
        kpi(k[2], "Peak", f"{np.max(y):,.1f}", "m³/h", "plain")
        kpi(k[3], "Volume in window (calc.)", f"{volume_m3(w['t'].to_numpy(float), y):,.2f}", "m³", "plain")
        st.markdown('<div class="sec">Automated insights</div>', unsafe_allow_html=True)
        render_insights(items)
        st.caption("Insights are statistical checks on the readings above (trend, stability, spikes, "
                   "range, flow vs velocity). The camera icon on the chart saves a PNG for reports.")
        st.download_button("Download this window (CSV)", w[["time", "flow_m3h"]].rename(
            columns={"time": "timestamp", "flow_m3h": "flow_m3h"}).to_csv(index=False).encode("utf-8-sig"),
            file_name=f"{M['tag']}_flow_vs_time.csv", mime="text/csv")


    st.fragment(run_every=interval if ss.reader else None)(client)()

# --------------------------------------------------------------- Analysis ---
with tab_an:
    st.markdown('<div class="sec">Consumption by shift and by day (from the stored log)</div>',
                unsafe_allow_html=True)
    a1, a2 = st.columns([2, 3])
    period = a1.selectbox("Period", ["Today", "Last 24 hours", "Last 7 days", "All stored", "Custom"])
    real_only = a2.toggle("Real meter readings only (ignore simulator)", value=True)
    start = end = None
    if period == "Custom":
        d1, d2 = st.columns(2)
        dr = d1.date_input("Date range", value=(date.today(), date.today()))
        dr = dr if isinstance(dr, tuple) else (dr,)
        t1 = d2.time_input("From", dtime(0, 0))
        t2 = d2.time_input("To", dtime(23, 59))
        start = datetime.combine(dr[0], t1)
        end = datetime.combine(dr[-1], t2)
    try:
        raw = database.read_history(200000)
    except Exception as e:  # noqa: BLE001
        raw = pd.DataFrame()
        st.caption(f"No stored history yet ({e})")
    if not raw.empty:
        raw["time"] = pd.to_datetime(raw["ts"].str[:19])
        raw["flow_m3h"] = pd.to_numeric(raw["flow_m3h"], errors="coerce")
        raw = raw[np.isfinite(raw["flow_m3h"])]
        if real_only:
            raw = raw[raw["source"] == "MODBUS"]
        now = datetime.now()
        if period == "Today":
            raw = raw[raw["time"] >= datetime.combine(date.today(), dtime(0, 0))]
        elif period == "Last 24 hours":
            raw = raw[raw["time"] >= now - timedelta(hours=24)]
        elif period == "Last 7 days":
            raw = raw[raw["time"] >= now - timedelta(days=7)]
        elif period == "Custom":
            raw = raw[(raw["time"] >= start) & (raw["time"] <= end)]
    if raw.empty:
        st.info("No stored readings for this selection yet. Let the dashboard run connected to the meter "
                "with logging on, then come back here.")
    else:
        raw = raw.sort_values("time").reset_index(drop=True)
        tt = raw["time"].astype("int64").to_numpy() / 1e9
        dt = np.where(np.diff(tt, prepend=tt[0]) > 60, 0.0, np.diff(tt, prepend=tt[0]))
        raw["dt"] = dt
        raw["vol"] = np.clip(raw["flow_m3h"], 0, None) * raw["dt"] / 3600
        raw["hour"] = raw["time"].dt.hour + raw["time"].dt.minute / 60

        def summary(name, mask):
            g = raw[mask]
            if g.empty:
                return {"Period": name, "Readings": 0, "Average m³/h": None, "Peak m³/h": None,
                        "Volume m³ (calc.)": 0.0, "In range %": None}
            return {"Period": name, "Readings": len(g), "Average m³/h": round(g["flow_m3h"].mean(), 2),
                    "Peak m³/h": round(g["flow_m3h"].max(), 2), "Volume m³ (calc.)": round(g["vol"].sum(), 3),
                    "In range %": round(100 * ((g["flow_m3h"] >= QMIN) & (g["flow_m3h"] < QMAX)).mean(), 1)}

        rows, used = [], pd.Series(False, index=raw.index)
        for sh in SHIFTS:
            m = (raw["hour"] >= sh["start"]) & (raw["hour"] < sh["end"])
            used |= m
            rows.append(summary(f"{sh['name']} ({int(sh['start']):02d}:00–{int(sh['end']):02d}:00)", m))
        rows.append(summary("Other hours", ~used))
        rows.append(summary("Total", pd.Series(True, index=raw.index)))
        tbl = pd.DataFrame(rows)
        st.dataframe(tbl, width="stretch", hide_index=True)
        st.download_button("Download shift summary (CSV)", tbl.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{M['tag']}_shift_summary.csv", mime="text/csv")

        hv = raw.set_index("time")["vol"].resample("1h").sum().reset_index()
        figb = go.Figure(go.Bar(x=hv["time"], y=hv["vol"], marker_color=B["accent"],
                                hovertemplate="%{x|%d %b %H:00}<br>%{y:.2f} m³<extra></extra>"))
        figb.update_layout(template="plotly_white", height=300, margin=dict(l=10, r=10, t=36, b=10),
                           title=dict(text="Volume per hour (m³, calculated)", font=dict(size=15, color=B["navy"])),
                           font=dict(family=FONT, color=B["navy"]), yaxis=dict(title="m³"))
        st.plotly_chart(figb, width="stretch", config={"displaylogo": False})

        raw["Date"] = raw["time"].dt.date
        day = raw.groupby("Date").agg(**{"Average m³/h": ("flow_m3h", "mean"), "Peak m³/h": ("flow_m3h", "max"),
                                         "Volume m³ (calc.)": ("vol", "sum"), "Readings": ("flow_m3h", "size")}
                                      ).round(2).reset_index()
        st.markdown('<div class="sec">Daily summary</div>', unsafe_allow_html=True)
        st.dataframe(day, width="stretch", hide_index=True)
        st.caption("Volumes are calculated by integrating the logged flow rate over time.")

# ------------------------------------------------------------------ Tools ---
with tab_tools:
    st.markdown('<div class="sec">Decoder finder (fix wrong values)</div>', unsafe_allow_html=True)
    st.caption("1) Make sure water is flowing steadily. 2) Type the flow the meter display or ModWeb shows right now. "
               "3) Press Read now: the app lists every type, word order and scale that gives that value.")
    pc = st.columns(5)
    p_addr = pc[0].number_input("Start address", 0, 65000, 4113)
    p_cnt = pc[1].number_input("Count", 1, 40, 4)
    p_fn = pc[2].selectbox("Function", [3, 4], format_func=lambda f: f"{f:02d} " + ("holding" if f == 3 else "input"))
    p_exp = pc[3].number_input("Value shown on meter now (m³/h)", 0.0, 100000.0, 0.0, format="%.3f",
                               help="0 = just show the raw values.")
    pc[4].write("")
    if pc[4].button("Read now", disabled=mode != MODBUS):
        if ss.reader is not None and hasattr(ss.reader, "client"):
            ss.reader.close()
            ss.reader = None
            st.caption("Live reading was paused to free the port. Press Connect again afterwards.")
        c = mr._client(port, baud, parity, S["stopbits"], S["bytesize"], 3.0)
        if not c.connect():
            st.error(f"Cannot open {port}")
        else:
            rows, matches = [], []
            scales = getattr(mr, "SCALES", [1.0, 3.6, 1 / 3.6, 0.06, 60.0, 0.001, 0.01, 0.1, 10.0, 100.0, 1000.0])
            try:
                for a_ in range(int(p_addr), int(p_addr) + int(p_cnt)):
                    rr = mr._read(c, int(p_fn), a_, 2, int(slave))
                    regs = list(getattr(rr, "registers", []) or [])
                    if rr.isError() or len(regs) < 2:
                        rows.append({"address": a_, "uint16": None, "float32 AB CD": None,
                                     "float32 CD AB": None, "note": str(rr)[:60]})
                        continue
                    f1 = struct.unpack(">f", struct.pack(">HH", regs[0], regs[1]))[0]
                    f2 = struct.unpack(">f", struct.pack(">HH", regs[1], regs[0]))[0]
                    rows.append({"address": a_, "uint16": regs[0], "float32 AB CD": f1,
                                 "float32 CD AB": f2, "note": ""})
                    if p_exp > 0:
                        combos = [("uint16", "big", regs[:1]), ("int16", "big", regs[:1])] + [
                            (t_, o_, regs[:2]) for t_ in ("float32", "uint32", "int32") for o_ in ("big", "little")]
                        for t_, o_, rg in combos:
                            base = mr.decode(rg, t_, o_)
                            if base != base:
                                continue
                            for sc in scales:
                                if abs(base * sc - p_exp) <= 0.03 * p_exp:
                                    matches.append({"address": a_, "type": t_, "word_order": o_,
                                                    "scale": round(sc, 6), "value": round(base * sc, 4)})
            finally:
                c.close()
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
            if p_exp > 0:
                if matches:
                    st.success("These readings match the value you typed. Put the one that makes sense into "
                               "config.json (address, type, word_order, scale):")
                    st.dataframe(pd.DataFrame(matches), width="stretch", hide_index=True)
                else:
                    st.warning("Nothing matched. Check that the value you typed is what the meter shows at this "
                               "very moment (same unit), or try another start address / function 04.")
    if mode != MODBUS:
        st.caption("Select Modbus RTU in the sidebar to use the decoder finder.")

    st.markdown('<div class="sec">Stored history</div>', unsafe_allow_html=True)
    try:
        hist = database.read_history(500)
        st.dataframe(hist.iloc[::-1], width="stretch", hide_index=True, height=260)
        st.download_button("Download CSV", hist.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{M['tag']}_history.csv", mime="text/csv")
    except Exception as e:  # noqa: BLE001
        st.caption(f"No history yet ({e})")

st.markdown(f'<div class="foot">{B["company"]} · {B["tagline"]}</div>', unsafe_allow_html=True)
