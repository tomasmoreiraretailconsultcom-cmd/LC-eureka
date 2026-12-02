"""ONNX Runtime inference engine (zero ODE equations, zero PRESETS, zero PyTorch)."""

from datetime import datetime, timedelta
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional
import numpy as np
import onnxruntime as ort

from obfuscation.common.catalog import (
    ENGINE_MODES,
    ONNX_INPUT_NAMES,
    ONNX_OUTPUT_NAMES,
    PublicCatalog,
    build_model_inputs,
    decode_model_outputs,
    resolve_fruit_key,
    resolve_stakeholder_id,
)
from obfuscation.common.ipma import fill_nulls_with_warehouse_sim
from obfuscation.common.schemas import DailyReading, ForecastResponse, LifecycleDataRequest


class LifecycleEngine:
    """Thread-safe ONNX LSTM lifecycle predictor implementing the ForecastResponse contract."""

    def __init__(
        self,
        model_path: str | Path = "obfuscation/artifacts/lifecycle_lstm.onnx",
        catalog_path: str | Path = "obfuscation/artifacts/catalog.json",
        session: Optional[Any] = None,
    ) -> None:
        self.catalog = PublicCatalog.load(catalog_path)
        self.session = session or ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        self._lock = threading.Lock()

    def forecast(
        self,
        request: LifecycleDataRequest,
        client_id: str = "streamlit-ui",
        store_id: str = "store-1",
        output_dt: float = 0.25,
    ) -> ForecastResponse:
        fruit_key = resolve_fruit_key(
            self.catalog,
            request.lot_identification.fruit_type,
            request.lot_identification.culture_name,
        )
        fruit_entry = self.catalog.get_fruit(fruit_key)
        stakeholder_id = resolve_stakeholder_id(request.lot_identification.current_owner_type)

        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Inference busy")

        try:
            T_c: List[Optional[float]] = []
            RH_pct: List[Optional[float]] = []
            E_ppm: List[Optional[float]] = []
            region_codes: List[str] = []
            packaging_methods: List[str] = []
            start_date_str: Optional[str] = None

            for wh in request.sensor_history_by_warehouse:
                readings = wh.daily_readings
                if not readings and wh.starting_date and wh.total_days_recorded > 0:
                    s_dt = datetime.strptime(wh.starting_date, "%Y-%m-%d")
                    readings = [
                        DailyReading(date=(s_dt + timedelta(days=j)).strftime("%Y-%m-%d"), source="GENERATED")
                        for j in range(wh.total_days_recorded)
                    ]
                for r in readings:
                    start_date_str = start_date_str or r.date
                    T_c.append(r.temperature_celsius)
                    RH_pct.append(r.humidity_percent)
                    E_ppm.append(r.ethylene_ppm)
                    region_codes.append(wh.region or "PT-LVT")
                    packaging_methods.append(wh.packaging_method or "bulk")

            if not T_c:
                raise ValueError("No sensor readings provided.")

            days = len(T_c)
            start_date = datetime.strptime(start_date_str, "%Y-%m-%d") if start_date_str else datetime.today()
            strat = request.meteorology_and_imputation_strategy

            if strat.get("json_fallback_mode", "IPMA") == "FIXED":
                f_t = float(strat.get("fixed_temperature_celsius", 4.0))
                f_rh = float(strat.get("fixed_humidity_percent", 90.0))
                f_eth = float(strat.get("fixed_ethylene_ppm", 0.05))
                T_filled = [f_t if v is None else float(v) for v in T_c]
                RH_filled = [f_rh if v is None else float(v) for v in RH_pct]
                E_filled = [f_eth if v is None else float(v) for v in E_ppm]
            else:
                T_filled, RH_filled = fill_nulls_with_warehouse_sim(
                    T_c, RH_pct, region_codes, alphas=[0.9] * days, start_date=start_date
                )
                E_filled = [0.0 if v is None else float(v) for v in E_ppm]

            has_eth = any(v is not None and float(v) > 0.0 for v in E_ppm)
            im = request.lot_identification.initial_metrics
            b0 = float(fruit_entry.default_brix if im.soluble_solids_brix is None else im.soluble_solids_brix)
            f0 = float(fruit_entry.default_firmness if im.firmness is None else im.firmness)
            a0 = float(fruit_entry.default_acidity if im.acidity is None else im.acidity)

            proj = 365
            total_seq_len = days + proj
            T_ext = T_filled + [T_filled[-1]] * proj
            RH_ext = RH_filled + [RH_filled[-1]] * proj
            E_ext = E_filled + [E_filled[-1]] * proj
            pkg_ext = packaging_methods + [packaging_methods[-1]] * proj

            feed = build_model_inputs(
                fruit_id=fruit_entry.id,
                stakeholder_id=stakeholder_id,
                mode_id=ENGINE_MODES["with_ethylene" if has_eth else "no_ethylene"],
                firmness_0=f0,
                brix_0=b0,
                acidity_0=a0,
                T_c=T_ext,
                RH_pct=RH_ext,
                E_ext_ppm=E_ext,
                packaging_methods=pkg_ext,
                caliber_mm=im.caliber_mm,
                handling_damage=float(im.handling_damage or 0.0),
                dt_days=1.0,
            )

            raw_outs = self.session.run(ONNX_OUTPUT_NAMES, {k: feed[k] for k in ONNX_INPUT_NAMES})
            outs = decode_model_outputs(raw_outs[0], raw_outs[1])

            quality_d, firmness_d, brix_d = outs["quality"][0], outs["firmness"][0], outs["brix"][0]
            acidity_d, ci_d = outs["acidity"][0], outs["cold_injury"][0]
            pt_a, pt_b = float(outs["point_a"][0]), float(outs["point_b"][0])
            pt_a_int, pt_b_int = int(round(pt_a)), int(round(pt_b))
            req_idx = min(days, total_seq_len - 1)

            continuous_data: Optional[Dict[str, Any]] = None
            if request.plot_info:
                plot_end = float(min(total_seq_len - 1, max(pt_b, float(days)) + 10.0))
                t_daily = np.arange(total_seq_len, dtype=np.float64)
                t_dense = np.arange(0.0, plot_end + output_dt * 0.5, output_dt, dtype=np.float64)
                curves = {
                    "quality": quality_d,
                    "firmness": firmness_d,
                    "brix": brix_d,
                    "mold": outs["mold"][0],
                    "cold_injury": ci_d,
                    "fruit_temperature": outs["fruit_temp"][0],
                    "mold_lag_progress": outs["mold_lag"][0],
                    "temperature": np.asarray(T_ext, dtype=np.float64),
                    "humidity": np.asarray(RH_ext, dtype=np.float64),
                }
                if has_eth:
                    curves["ethylene"] = outs["ethylene"][0]
                else:
                    curves["acidity"] = acidity_d
                    curves["ratio"] = brix_d / np.maximum(1e-4, acidity_d)

                continuous_data = {
                    "t": t_dense.tolist(),
                    **{k: np.interp(t_dense, t_daily, v).tolist() for k, v in curves.items()},
                    "point_a_day": pt_a,
                    "point_b_day": pt_b,
                    "point_a_day_int": pt_a_int,
                    "point_b_day_int": pt_b_int,
                }

            return ForecastResponse(
                service="inference",
                client_id=client_id,
                store_id=store_id,
                algorithm="lstm_onnx",
                product_id=fruit_key,
                quality_index=float(quality_d[req_idx]),
                commercial_lifetime_remaining=max(0, pt_a_int - days),
                biological_lifetime_remaining=max(0, pt_b_int - days),
                point_a_day=pt_a,
                point_b_day=pt_b,
                firmness=float(firmness_d[req_idx]),
                brix=float(brix_d[req_idx]),
                cold_injury_alert=bool(np.max(ci_d[: max(req_idx + 1, pt_b_int + 1)]) > 0.05),
                continuous_data=continuous_data,
            )
        finally:
            self._lock.release()
