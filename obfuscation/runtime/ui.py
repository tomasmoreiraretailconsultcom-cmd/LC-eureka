"""Decoupled Streamlit UI backed by the ONNX LSTM engine or FastAPI service."""

import base64
import datetime
import json
import os
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import requests
import streamlit as st

_PKG_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_PKG_ROOT), str(_PKG_ROOT.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from common.catalog import FruitEntry, PublicCatalog, STAKEHOLDERS
from common.schemas import LifecycleDataRequest
from runtime.engine import LifecycleEngine

st.set_page_config(
    page_title="Lifecycle Post-Harvest Intelligence",
    page_icon="🍏",
    layout="wide",
    initial_sidebar_state="collapsed",
)


@st.cache_resource
def _load_catalog_and_engine():
    api_url = os.environ.get("LC_API_URL", "").strip().rstrip("/")
    catalog_path = os.environ.get("LC_CATALOG_PATH", str(_PKG_ROOT / "artifacts" / "catalog.json"))
    if api_url:
        resp = requests.get(f"{api_url}/catalog", timeout=10)
        resp.raise_for_status()
        data = resp.json()
        cat = PublicCatalog(
            fruits=[FruitEntry(**f) for f in data["fruits"]],
            stakeholders=data.get("stakeholders", STAKEHOLDERS),
            packaging_types=data.get("packaging_types"),
        )
        return cat, None, api_url

    model_path = os.environ.get("LC_ONNX_PATH", str(_PKG_ROOT / "artifacts" / "lifecycle_lstm.onnx"))
    engine = LifecycleEngine(model_path=model_path, catalog_path=catalog_path)
    return engine.catalog, engine, ""


def _get_base64_img(img_path: str) -> str:
    for candidate in (Path(img_path), _PKG_ROOT.parent / img_path):
        if candidate.exists():
            return base64.b64encode(candidate.read_bytes()).decode("utf-8")
    return ""


def _parse_uploaded_file(uploaded_file) -> pd.DataFrame | None:
    if not uploaded_file.name.endswith(".json"):
        return pd.read_excel(uploaded_file)
    j_data = json.load(uploaded_file)
    if isinstance(j_data, list):
        return pd.DataFrame(j_data)
    if isinstance(j_data, dict) and "sensor_history_by_warehouse" in j_data:
        rows = []
        for wh in j_data["sensor_history_by_warehouse"]:
            for dr in wh.get("daily_readings", []):
                row = {
                    "Segment_ID": wh.get("warehouse_id", 1),
                    "Date": dr.get("date"),
                    "Temperature_C": dr.get("temperature_celsius"),
                    "Humidity_Percent": dr.get("humidity_percent"),
                    "Region": wh.get("region", "PT-LVT"),
                    "Packaging": wh.get("packaging_method", "bulk"),
                }
                if dr.get("ethylene_ppm") is not None:
                    row["Ethylene_ppm"] = float(dr["ethylene_ppm"])
                rows.append(row)
        return pd.DataFrame(rows)
    return None


def _build_payload(
    df_input: pd.DataFrame,
    selected_fruit: str,
    selected_stakeholder: str,
    fallback_mode: str,
    fixed_temp: float,
    fixed_rh: float,
    fixed_eth: float,
    f0_val: float,
    b0_val: float,
    a0_val: float,
    cal_val: float,
    dmg_val: float,
) -> tuple[dict, int]:
    df = df_input.copy()
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"])
        df = df.sort_values("Date")
    df["block"] = (df["Segment_ID"] != df["Segment_ID"].shift(1)).cumsum()

    def _iso(val) -> str:
        return pd.to_datetime(val).date().isoformat() if pd.notnull(val) else datetime.date.today().isoformat()

    sensor_history = []
    for (seg_id, _), grp in df.groupby(["Segment_ID", "block"]):
        readings = []
        for _, row in grp.iterrows():
            r = {"date": _iso(row.get("Date")), "source": "SIMULATION_INPUT"}
            if pd.notnull(row.get("Temperature_C")):
                r["temperature_celsius"] = float(row["Temperature_C"])
            if pd.notnull(row.get("Humidity_Percent")):
                r["humidity_percent"] = float(row["Humidity_Percent"])
            if "Ethylene_ppm" in row and pd.notnull(row.get("Ethylene_ppm")):
                r["ethylene_ppm"] = float(row["Ethylene_ppm"])
            readings.append(r)
        first = grp.iloc[0]
        sensor_history.append(
            {
                "warehouse_id": int(seg_id),
                "warehouse_location": f"Armazém {int(seg_id)}",
                "meteo_source": "SIMULATION",
                "region": str(first.get("Region", "PT-LVT")),
                "total_days_recorded": len(grp),
                "packaging_method": str(first.get("Packaging", "bulk")),
                "starting_date": _iso(first.get("Date")),
                "daily_readings": readings,
            }
        )

    total_days = sum(sh["total_days_recorded"] for sh in sensor_history)
    payload = {
        "version": "1.0",
        "lot_identification": {
            "lot_id": 101,
            "batch_id": f"BATCH-{selected_fruit.upper()}",
            "culture_name": selected_fruit,
            "fruit_type": selected_fruit,
            "producer": "Produtor",
            "current_owner": "Detentor",
            "current_owner_type": selected_stakeholder,
            "harvest_date": (datetime.date.today() - datetime.timedelta(days=total_days)).isoformat(),
            "initial_quantity_kg": 1000.0,
            "current_stock_kg": 1000.0,
            "delivered_quantity_kg": 0.0,
            "initial_metrics": {
                "soluble_solids_brix": float(b0_val),
                "firmness": float(f0_val),
                "acidity": float(a0_val),
                "caliber_mm": float(cal_val),
                "handling_damage": float(dmg_val),
            },
        },
        "meteorology_and_imputation_strategy": {
            "json_fallback_mode": fallback_mode,
            "fixed_temperature_celsius": float(fixed_temp),
            "fixed_humidity_percent": float(fixed_rh),
            "fixed_ethylene_ppm": float(fixed_eth),
        },
        "sensor_history_by_warehouse": sensor_history,
        "plot_info": True,
    }
    return payload, total_days


def _plot_dual(t_arr, traces: list[tuple[list, str, bool]]) -> None:
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    for y_vals, name, is_sec in traces:
        fig.add_trace(go.Scatter(x=t_arr, y=y_vals, mode="lines", name=name), secondary_y=is_sec)
    fig.update_layout(height=280, plot_bgcolor="#FFFFFF")
    st.plotly_chart(fig, use_container_width=True)


st.markdown(
    """
<style>
    .stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"] { background-color: #F1F5F9 !important; }
    .top-brand-bar {
        display: flex; align-items: center; justify-content: space-between;
        background: linear-gradient(135deg, #0F172A 0%, #1E293B 100%);
        padding: 1.1rem 2rem; border-radius: 16px; margin-bottom: 1.5rem; color: white;
    }
    .brand-title { font-size: 1.5rem; font-weight: 800; }
    .live-badge {
        background: rgba(16, 185, 129, 0.15); color: #10B981;
        border: 1px solid rgba(16, 185, 129, 0.3); padding: 0.35rem 0.85rem;
        border-radius: 9999px; font-size: 0.8rem; font-weight: 700;
    }
    .kpi-container {
        display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
        gap: 1rem; margin-bottom: 1.25rem;
    }
    .kpi-tile { background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 14px; padding: 1rem 1.2rem; }
    .kpi-tile-header { font-size: 0.75rem; font-weight: 700; text-transform: uppercase; color: #64748B; }
    .kpi-tile-number { font-size: 1.75rem; font-weight: 800; line-height: 1.1; }
</style>
""",
    unsafe_allow_html=True,
)

logo_b64 = _get_base64_img("img/retaill.png")
logo_html = (
    f'<img src="data:image/png;base64,{logo_b64}" style="height: 38px; border-radius: 6px; margin-right: 0.75rem;" />'
    if logo_b64
    else "🍏 "
)
st.markdown(
    f"""
<div class="top-brand-bar">
    <div style="display:flex; align-items:center;">{logo_html}<div class="brand-title">LIFECYCLE CORE™</div></div>
    <div class="live-badge">LIVE ENGINE ACTIVE</div>
</div>
""",
    unsafe_allow_html=True,
)

try:
    catalog, local_engine, remote_api_url = _load_catalog_and_engine()
except Exception as exc:
    st.error(f"Não foi possível carregar o motor ou catálogo: {exc}")
    st.stop()

fruit_keys = catalog.fruit_keys
c_cfg1, c_cfg2, c_cfg3 = st.columns([1.6, 1.6, 1.0])
with c_cfg1:
    selected_fruit = st.selectbox(
        "🍎 **Fruto / Cultura**",
        fruit_keys,
        index=fruit_keys.index("apple_gala") if "apple_gala" in fruit_keys else 0,
        format_func=lambda k: catalog.get_fruit(k).label,
    )
    fruit_meta = catalog.get_fruit(selected_fruit)

with c_cfg2:
    selected_stakeholder = st.selectbox(
        "🏢 **Comprador / Stakeholder**",
        catalog.stakeholders,
        index=catalog.stakeholders.index("Retailer") if "Retailer" in catalog.stakeholders else 0,
    )

with c_cfg3:
    st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
    tpl_path = _PKG_ROOT.parent / "templates" / "template_lifecycle.xlsx"
    if tpl_path.exists():
        st.download_button(
            "📥 Descarregar Template",
            tpl_path.read_bytes(),
            file_name="template_lifecycle.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )

col_left, col_right = st.columns([1, 2.2], gap="large")
with col_left:
    uploaded_file = st.file_uploader("Carregar ficheiro (.xlsx, .json)", type=["xlsx", "json"])
    if uploaded_file is not None:
        st.session_state["df_loaded"] = _parse_uploaded_file(uploaded_file)
    df_input = st.session_state.get("df_loaded")

    fallback_mode, fixed_temp, fixed_rh, fixed_eth = "IPMA", 4.0, 90.0, 0.05
    if df_input is not None:
        with st.expander("🌦️ **Imputação de Clima**", expanded=False):
            fallback_mode = st.selectbox("Estratégia", ["IPMA", "FIXED"])
            if fallback_mode == "FIXED":
                c1, c2, c3 = st.columns(3)
                fixed_temp = c1.number_input("Temp (°C)", value=4.0, step=0.5)
                fixed_rh = c2.number_input("HR (%)", value=90.0, step=1.0, min_value=10.0, max_value=100.0)
                fixed_eth = c3.number_input("Etileno (ppm)", value=0.05, step=0.01, min_value=0.0)

    c_in1, c_in2, c_in3 = st.columns(3)
    f0_val = c_in1.number_input("Firmeza (N)", value=float(fruit_meta.default_firmness), step=1.0)
    b0_val = c_in2.number_input("Brix (°Bx)", value=float(fruit_meta.default_brix), step=0.5)
    a0_val = c_in3.number_input("Acidez (%)", value=float(fruit_meta.default_acidity), step=0.1)

    c_tc1, c_tc2 = st.columns(2)
    cal_val = c_tc1.number_input("Calibre (mm)", value=float(fruit_meta.default_caliber_mm), min_value=10.0, max_value=200.0)
    dmg_val = c_tc2.slider("Dano Manuseamento", min_value=0.0, max_value=1.0, value=0.0, step=0.05)

    if st.button("⚡ Executar Análise Preditiva", type="primary", use_container_width=True):
        if df_input is None:
            st.warning("Carregue primeiro um ficheiro Excel ou JSON.")
        else:
            payload, total_days = _build_payload(
                df_input, selected_fruit, selected_stakeholder, fallback_mode,
                fixed_temp, fixed_rh, fixed_eth, f0_val, b0_val, a0_val, cal_val, dmg_val,
            )
            if remote_api_url:
                resp = requests.post(f"{remote_api_url}/forecast", json=payload, timeout=30)
                resp.raise_for_status()
                res_dict = resp.json()
            else:
                res_dict = local_engine.forecast(LifecycleDataRequest(**payload)).model_dump()
            st.session_state["simulation_result"] = res_dict
            st.session_state["total_days"] = total_days

with col_right:
    res = st.session_state.get("simulation_result")
    if res is None:
        st.info("Carregue um ficheiro e clique em **Executar Análise Preditiva**.")
    else:
        total_days = st.session_state.get("total_days", 0)
        if res.get("cold_injury_alert"):
            st.warning("⚠️ **Alerta Fisiológico (Cold Injury Ativo):** Dano por frio acumulado detetado na trajetória.")

        pt_a, pt_b = float(res["point_a_day"]), float(res["point_b_day"])
        is_mkt = pt_a > 0 and total_days <= pt_a

        st.markdown(
            f"""
        <div class="kpi-container">
            <div class="kpi-tile"><div class="kpi-tile-header">Histórico</div><div class="kpi-tile-number">{int(round(total_days))} dias</div></div>
            <div class="kpi-tile"><div class="kpi-tile-header">Qualidade Atual</div><div class="kpi-tile-number">{res['quality_index']:.1f}%</div><div>{'Aprovado' if is_mkt else 'Fora de Padrão'}</div></div>
            <div class="kpi-tile"><div class="kpi-tile-header">Vida Comercial</div><div class="kpi-tile-number">+{int(round(res['commercial_lifetime_remaining']))} dias</div><div>Ponto A: Dia {int(round(pt_a))}</div></div>
            <div class="kpi-tile"><div class="kpi-tile-header">Vida Biológica</div><div class="kpi-tile-number">+{int(round(res['biological_lifetime_remaining']))} dias</div><div>Ponto B: Dia {int(round(pt_b))}</div></div>
            <div class="kpi-tile"><div class="kpi-tile-header">Firmeza</div><div class="kpi-tile-number">{res['firmness']:.1f} N</div></div>
            <div class="kpi-tile"><div class="kpi-tile-header">Brix</div><div class="kpi-tile-number">{res['brix']:.1f} °Bx</div></div>
        </div>
        """,
            unsafe_allow_html=True,
        )

        cdata = res.get("continuous_data") or {}
        if "t" in cdata and "quality" in cdata:
            t_arr, q_arr = cdata["t"], cdata["quality"]
            fig_q = go.Figure()
            fig_q.add_trace(go.Scatter(x=t_arr, y=q_arr, mode="lines", name="Qualidade (%)", line=dict(color="#2563EB", width=3)))
            fig_q.add_vline(x=total_days, line_dash="dot", line_color="#64748B")
            if pt_a <= t_arr[-1]:
                idx_a = int(np.argmin(np.abs(np.asarray(t_arr) - pt_a)))
                fig_q.add_trace(go.Scatter(
                    x=[pt_a], y=[q_arr[idx_a]], mode="markers+text",
                    name=f"Ponto A (Dia {int(round(pt_a))})", text=[f"Ponto A (Dia {int(round(pt_a))})"],
                    textposition="top center", marker=dict(color="#059669", size=12),
                ))
            if pt_b <= t_arr[-1]:
                fig_q.add_trace(go.Scatter(
                    x=[pt_b], y=[0.0], mode="markers+text",
                    name=f"Ponto B (Dia {int(round(pt_b))})", text=[f"Ponto B (Dia {int(round(pt_b))})"],
                    textposition="bottom center", marker=dict(color="#DC2626", size=12, symbol="diamond"),
                ))
            fig_q.update_layout(height=420, yaxis=dict(range=[-2, 105]), plot_bgcolor="#FFFFFF", hovermode="x unified")
            st.plotly_chart(fig_q, use_container_width=True)

            t1, t2, t3, t4 = st.tabs(["📉 Firmeza", "🍬 Brix & Acidez", "🌡️ Termodinâmica", "💨 Etileno & Bolor"])
            with t1:
                fig_f = go.Figure(go.Scatter(x=t_arr, y=cdata["firmness"], mode="lines", name="Firmeza (N)"))
                fig_f.update_layout(height=280, plot_bgcolor="#FFFFFF", yaxis=dict(rangemode="tozero"))
                st.plotly_chart(fig_f, use_container_width=True)
            with t2:
                traces = [(cdata["brix"], "Brix (°Bx)", False)]
                if "acidity" in cdata:
                    traces.append((cdata["acidity"], "Acidez (%)", True))
                _plot_dual(t_arr, traces)
            with t3:
                traces = [(cdata["temperature"], "Temp. Ar (°C)", False)]
                if "fruit_temperature" in cdata:
                    traces.append((cdata["fruit_temperature"], "Temp. Fruto (°C)", False))
                traces.append((cdata["humidity"], "HR (%)", True))
                _plot_dual(t_arr, traces)
            with t4:
                traces = [([m * 100 for m in cdata["mold"]], "Bolor (%)", False)]
                if "ethylene" in cdata:
                    traces.append((cdata["ethylene"], "Etileno (ppm)", True))
                _plot_dual(t_arr, traces)
