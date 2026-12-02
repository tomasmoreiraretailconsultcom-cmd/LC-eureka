"""Three-tier evaluation benchmark (val.npz, 92 scenarios, optional real data) & IP-leakage audit."""

import ast
import csv
import datetime
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional
import numpy as np

from obfuscation.common.catalog import (
    ONNX_INPUT_NAMES,
    ONNX_OUTPUT_NAMES,
    PublicCatalog,
    decode_model_outputs,
    resolve_fruit_key,
)
from obfuscation.common.schemas import DailyReading, LifecycleDataRequest

FORBIDDEN_RUNTIME_IMPORTS = ("LC_model_v0_2_0", "obfuscation.teacher", "obfuscation.model", "torch")

FORBIDDEN_CATALOG_KEYS = {
    "Ea_J", "Ea_SL_J", "Ea_E_J", "Ea_mold_J", "Ea_acidity_J", "Ea_lag_J",
    "k_firm_ref", "k_acidity_ref", "beta_RH", "SL_ref",
    "CI_thr", "CI_thr_min", "CI_thr_max", "CI_zone_min", "CI_zone_max", "CI_zone_peak",
    "CI_rate", "CI_sl_stress", "CI_max_penalty",
    "min_quality", "mold_limit", "w_2d", "w_4d", "PACKAGING_FACTORS",
    "touch_sensitivity", "wound_ethylene_factor",
    "brix_min", "brix_max", "brix_g", "firmness_min", "acidity_min",
    "RH_mold_thr", "mold_rate_ref", "mold_sens_RH", "mold_max_penalty",
    "qual_firmness_threshold", "qual_brix_target", "qual_acidity_target",
    "senescent_firmness_collapse", "thermal_inertia_h", "dew_drying_h",
    "mold_lag_days", "calibre_ref_mm",
    "E0_int", "Eref_prod", "E_t0", "E_g", "E_auto", "E_decay", "E_ext_shift", "alpha_E",
}

_PT_ALIASES = {
    "maca_fuji": "apple_fuji",
    "maca_gala": "apple_gala",
    "maca_golden": "apple_golden",
    "maca_red_delicious": "apple_red_delicious",
    "maca_reineta": "apple_reineta",
    "pera_rocha": "pear",
    "morango": "strawberry",
    "framboesa": "raspberry",
    "mirtilo": "blueberry",
    "cereja": "cherry",
    "pessego": "peach",
    "ameixa": "plum",
    "uva": "grape",
    "melao": "melon",
    "laranja": "orange",
    "figo": "fig",
}


def run_ip_leak_audit(
    obfuscation_dir: str | Path = "obfuscation",
    catalog_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Verify runtime/common modules have zero forbidden imports and catalog.json leaks no IP."""
    root = Path(obfuscation_dir)
    violations: List[str] = []
    scanned: List[str] = []

    for sub in ("common", "runtime"):
        sub_dir = root / sub
        if not sub_dir.exists():
            continue
        for py_file in sorted(sub_dir.rglob("*.py")):
            scanned.append(str(py_file))
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    imported = [node.module or ""]
                else:
                    continue

                for mod in imported:
                    if any(mod == f or mod.startswith(f"{f}.") for f in FORBIDDEN_RUNTIME_IMPORTS):
                        violations.append(f"{py_file}: forbidden import '{mod}'")

    if catalog_path and Path(catalog_path).exists():
        def _scan(obj: Any, prefix: str = "") -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k in FORBIDDEN_CATALOG_KEYS:
                        violations.append(f"{catalog_path}: forbidden key '{prefix}{k}'")
                    _scan(v, f"{prefix}{k}.")
            elif isinstance(obj, list):
                for idx, item in enumerate(obj):
                    _scan(item, f"{prefix}[{idx}].")

        _scan(json.loads(Path(catalog_path).read_text(encoding="utf-8")))

    return {"passed": not violations, "scanned_files": scanned, "violations": violations}


def _evaluate_val_npz(onnx_path: str | Path, val_npz: str | Path) -> Dict[str, float]:
    import onnxruntime as ort

    data = np.load(val_npz)
    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    raw_outs = sess.run(ONNX_OUTPUT_NAMES, {k: data[k] for k in ONNX_INPUT_NAMES})
    outs = decode_model_outputs(raw_outs[0], raw_outs[1])
    return {
        "mae_quality_pct": float(np.mean(np.abs(outs["quality"] - data["quality"]))),
        "mae_firmness_n": float(np.mean(np.abs(outs["firmness"] - data["firmness"]))),
        "mae_brix": float(np.mean(np.abs(outs["brix"] - data["brix"]))),
        "mae_mold_pct": float(np.mean(np.abs(outs["mold"] - data["mold"])) * 100.0),
        "mae_point_a_days": float(np.mean(np.abs(outs["point_a"] - data["point_a_day"]))),
        "mae_point_b_days": float(np.mean(np.abs(outs["point_b"] - data["point_b_day"]))),
    }


def _infer_fruit_key_from_filename(filename: str, catalog: PublicCatalog) -> str:
    stem = re.sub(r"^\d+_", "", Path(filename).stem).lower()
    for key in sorted(catalog.fruit_keys, key=len, reverse=True):
        if stem.startswith(key) or key in stem:
            return key
    for alias, target in _PT_ALIASES.items():
        if alias in stem and target in catalog.fruit_keys:
            return target
    return resolve_fruit_key(catalog, stem, stem)


def _evaluate_92_scenarios(
    onnx_path: str | Path,
    catalog_path: str | Path,
    scenarios_dir: str | Path,
    csv_out: str | Path,
) -> Dict[str, Any]:
    import pandas as pd
    import LC_model_v0_2_0 as lc_model
    from obfuscation.runtime.engine import LifecycleEngine

    excel_files = sorted(Path(scenarios_dir).glob("*.xlsx"))
    if not excel_files:
        return {"count": 0, "note": f"No Excel scenarios found in {scenarios_dir}"}

    catalog = PublicCatalog.load(catalog_path)
    engine = LifecycleEngine(model_path=onnx_path, catalog_path=catalog_path)
    rows: List[Dict[str, Any]] = []

    for fpath in excel_files:
        df = pd.read_excel(fpath)
        fruit_key = _infer_fruit_key_from_filename(fpath.name, catalog)
        readings: List[DailyReading] = []
        for _, r in df.iterrows():
            eth_val = r.get("Ethylene_ppm")
            has_eth = "Ethylene_ppm" in df.columns and pd.notnull(eth_val)
            readings.append(
                DailyReading(
                    date=str(r.get("Date", datetime.date.today().isoformat()))[:10],
                    temperature_celsius=float(r["Temperature_C"]) if pd.notnull(r.get("Temperature_C")) else None,
                    humidity_percent=float(r["Humidity_Percent"]) if pd.notnull(r.get("Humidity_Percent")) else None,
                    ethylene_ppm=float(eth_val) if has_eth else None,
                )
            )

        req_payload = {
            "lot_identification": {
                "lot_id": 1,
                "batch_id": fpath.stem,
                "culture_name": fruit_key,
                "fruit_type": fruit_key,
                "producer": "Bench",
                "current_owner": "Retailer",
                "current_owner_type": "Retailer",
                "harvest_date": readings[0].date,
                "initial_quantity_kg": 100.0,
                "current_stock_kg": 100.0,
                "delivered_quantity_kg": 0.0,
                "initial_metrics": {},
            },
            "sensor_history_by_warehouse": [
                {
                    "warehouse_id": 1,
                    "warehouse_location": "Sim",
                    "region": str(df["Region"].iloc[0]) if "Region" in df.columns else "PT-LVT",
                    "meteo_source": "SIM",
                    "total_days_recorded": len(readings),
                    "packaging_method": str(df["Packaging"].iloc[0]) if "Packaging" in df.columns else "bulk",
                    "starting_date": readings[0].date,
                    "daily_readings": [r.model_dump() for r in readings],
                }
            ],
            "plot_info": False,
        }
        t_res = lc_model.forecast(lc_model.LifecycleDataRequest(**req_payload))
        s_res = engine.forecast(LifecycleDataRequest(**req_payload))
        rows.append(
            {
                "scenario": fpath.name,
                "fruit_key": fruit_key,
                "teacher_q": round(float(t_res.quality_index), 3),
                "student_q": round(float(s_res.quality_index), 3),
                "abs_err_q": round(abs(float(t_res.quality_index) - float(s_res.quality_index)), 3),
                "teacher_pt_a": round(float(t_res.point_a_day), 2),
                "student_pt_a": round(float(s_res.point_a_day), 2),
                "abs_err_pt_a": round(abs(float(t_res.point_a_day) - float(s_res.point_a_day)), 2),
                "teacher_pt_b": round(float(t_res.point_b_day), 2),
                "student_pt_b": round(float(s_res.point_b_day), 2),
                "abs_err_pt_b": round(abs(float(t_res.point_b_day) - float(s_res.point_b_day)), 2),
            }
        )

    out_csv = Path(csv_out)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    return {
        "count": len(rows),
        "csv_path": str(out_csv),
        "mae_quality_pct": float(np.mean([r["abs_err_q"] for r in rows])),
        "mae_point_a_days": float(np.mean([r["abs_err_pt_a"] for r in rows])),
        "mae_point_b_days": float(np.mean([r["abs_err_pt_b"] for r in rows])),
    }


def evaluate_all(
    onnx_path: str | Path = "obfuscation/artifacts/lifecycle_lstm.onnx",
    val_npz: str | Path = "obfuscation/data/val.npz",
    catalog_path: str | Path = "obfuscation/artifacts/catalog.json",
    scenarios_dir: str | Path = "cenarios_excel",
    real_data_dir: str | Path = "cenarios_reais",
    report_path: str | Path = "obfuscation/artifacts/eval_report.json",
    csv_out: str | Path = "obfuscation/artifacts/scenario_comparison.csv",
    audit_only: bool = False,
) -> Dict[str, Any]:
    """Run IP-leakage audit and (when not audit_only) 3-tier ODE-vs-LSTM evaluation."""
    audit_res = run_ip_leak_audit("obfuscation", catalog_path)
    report: Dict[str, Any] = {"ip_leak_audit": audit_res}

    if not audit_only:
        report["tier1_val_npz"] = _evaluate_val_npz(onnx_path, val_npz)
        report["tier2_92_scenarios"] = _evaluate_92_scenarios(onnx_path, catalog_path, scenarios_dir, csv_out)
        real_path = Path(real_data_dir)
        if real_path.exists():
            report["tier3_real_data"] = {
                "available": True,
                "path": str(real_path),
                "note": "Real validation dataset directory detected.",
            }
        else:
            report["tier3_real_data"] = {
                "available": False,
                "note": f"{real_data_dir} not present; skipped cleanly.",
            }

    out_rep = Path(report_path)
    out_rep.parent.mkdir(parents=True, exist_ok=True)
    out_rep.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if not audit_res["passed"]:
        raise RuntimeError(f"IP leakage audit failed: {audit_res['violations']}")
    print(f"[evaluate] Audit passed ({len(audit_res['scanned_files'])} files scanned). Report: {out_rep}")
    return report
