[Português (PT)](./03-runtime-api-and-ui.pt.md) | **English (EN)**

# 03 — Obfuscated Runtime Engine, FastAPI & Streamlit UI

## 1. `LifecycleEngine` ([engine.py](../runtime/engine.py))

The runtime inference engine executes strictly without PyTorch, ODE equations, or `PRESETS`:

1. **ONNX Model Loading**:
   - Loads `lifecycle_lstm.onnx` directly into `onnxruntime.InferenceSession(..., providers=["CPUExecutionProvider"])`.
2. **Preprocessing & Imputation**:
   - Flattens `sensor_history_by_warehouse`, handles missing readings via standalone IPMA simulation (`fill_nulls_with_warehouse_sim`) or `FIXED` fallback, and determines `mode_id` (`with_ethylene` if any `ethylene_ppm > 0`).
   - Appends `365` projection days repeating the final environmental state, matching `LC_model_v0_2_0.py` semantics.
3. **Single-Pass ONNX Inference & Interpolation**:
   - Evaluates the daily sequence in one ONNX Runtime call.
   - Smoothly interpolates output curves to `output_dt = 0.25` days up to `min(total_seq_len - 1, max(point_b_day, days) + 10)` for Plotly visualization.
   - Emits `cold_injury_alert = bool(max(cold_injury) > 0.05)` and omits `min_quality_threshold` / `mold_limit_threshold` from `continuous_data`.

---

## 2. FastAPI Microservice ([api.py](../runtime/api.py))

### Environment Variables
| Variable | Default | Description |
| :--- | :--- | :--- |
| `LC_ONNX_PATH` | `obfuscation/artifacts/lifecycle_lstm.onnx` | Path to ONNX model artifact |
| `LC_CATALOG_PATH` | `obfuscation/artifacts/catalog.json` | Path to zero-leakage catalog |

### Starting the Server
```bash
uvicorn obfuscation.runtime.api:app --host 127.0.0.1 --port 8182
```

### Endpoints
- **`GET /health`**: Returns `{"status": "ok", "service": "lifecycle-inference"}`.
- **`GET /presets`**: Returns `{"fruits": [...]}` matching `LC_model_v0_2_0.py`'s `/presets`.
- **`GET /catalog`**: Returns full `catalog.json` (`fruits` labels/defaults, `stakeholders`, `packaging_types`).
- **`POST /forecast`**: Accepts `LifecycleDataRequest` and returns `ForecastResponse`:

```json
{
  "lot_identification": {
    "lot_id": 101,
    "batch_id": "BATCH-APPLE_GALA",
    "culture_name": "apple_gala",
    "fruit_type": "apple_gala",
    "producer": "Certified Producer",
    "current_owner": "Retailer",
    "current_owner_type": "Retailer",
    "harvest_date": "2026-10-01",
    "initial_quantity_kg": 1000.0,
    "current_stock_kg": 1000.0,
    "delivered_quantity_kg": 0.0,
    "initial_metrics": {
      "firmness": 60.0,
      "soluble_solids_brix": 13.0,
      "acidity": 0.4,
      "caliber_mm": 72.0,
      "handling_damage": 0.0
    }
  },
  "meteorology_and_imputation_strategy": { "json_fallback_mode": "IPMA" },
  "sensor_history_by_warehouse": [
    {
      "warehouse_id": 1,
      "warehouse_location": "Cold Room 1",
      "region": "PT-LVT",
      "meteo_source": "SENSOR",
      "total_days_recorded": 3,
      "packaging_method": "bulk",
      "daily_readings": [
        { "date": "2026-10-01", "temperature_celsius": 1.0, "humidity_percent": 92.0 },
        { "date": "2026-10-02", "temperature_celsius": 1.0, "humidity_percent": 92.0 },
        { "date": "2026-10-03", "temperature_celsius": 18.0, "humidity_percent": 75.0 }
      ]
    }
  ],
  "plot_info": true
}
```

---

## 3. Decoupled Streamlit UI ([ui.py](../runtime/ui.py))

### Running Locally vs. Remote API Mode
```bash
# Local ONNX engine mode
streamlit run obfuscation/runtime/ui.py

# Remote FastAPI mode (UI holds zero model weights)
set LC_API_URL=http://127.0.0.1:8182
streamlit run obfuscation/runtime/ui.py
```

### IP Leaks Fixed vs. Original Root `ui.py`
| Leak in Original Root `ui.py` | Fix in `obfuscation/runtime/ui.py` |
| :--- | :--- |
| Imported `PRESETS` for fruit defaults & `get_touch_calibre_defaults` | Reads only `catalog.json` (`default_firmness`, `default_brix`, `default_acidity`, `default_caliber_mm`) |
| Displayed exact `CI_thr` / `CI_zone_min..max` in captions & alerts | Removed threshold captions; cold-injury alert driven solely by boolean `cold_injury_alert` |
| Imported `STAKEHOLDER_CONFIG_BY_GROUP` for `min_quality` & `mold_limit` | Uses canonical `STAKEHOLDERS` names only; no thresholds in UI or response |
| Plotted horizontal red `qual_firmness_threshold` line | Removed threshold line from Firmness tab |
| Indexed `Point A` using hardcoded `int(round(pt_a / 0.05))` | Dynamically locates nearest index via `np.argmin(np.abs(np.asarray(t_arr) - pt_a))` |
