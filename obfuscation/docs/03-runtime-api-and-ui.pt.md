**Português (PT)** | [English (EN)](./03-runtime-api-and-ui.md)

# 03 — Motor Runtime Ofuscado, FastAPI e Interface Streamlit

## 1. `LifecycleEngine` ([engine.py](../runtime/engine.py))

O motor de inferência em produção executa sem PyTorch, sem equações ODE e sem `PRESETS`:

1. **Carregamento do Modelo ONNX**:
   - Carrega `lifecycle_lstm.onnx` diretamente no `onnxruntime.InferenceSession(..., providers=["CPUExecutionProvider"])`.
2. **Pré-Processamento e Imputação**:
   - Concatena `sensor_history_by_warehouse`, preenche leituras ausentes com simulação IPMA autónoma (`fill_nulls_with_warehouse_sim`) ou modo `FIXED`, e determina `mode_id` (`with_ethylene` se algum `ethylene_ppm > 0`).
   - Estende o horizonte em `365` dias repetindo a última leitura ambiental, mantendo compatibilidade total com `LC_model_v0_2_0.py`.
3. **Inferência ONNX Única e Interpolação**:
   - Avalia a sequência diária numa única chamada ao ONNX Runtime.
   - Interpola suavemente as trajetórias para `output_dt = 0.25` dias até `min(total_seq_len - 1, max(point_b_day, days) + 10)` para os gráficos Plotly.
   - Emite `cold_injury_alert = bool(max(cold_injury) > 0.05)` e omite `min_quality_threshold` e `mold_limit_threshold` de `continuous_data`.

---

## 2. Microsserviço FastAPI ([api.py](../runtime/api.py))

### Variáveis de Ambiente
| Variável | Valor por Omissão | Descrição |
| :--- | :--- | :--- |
| `LC_ONNX_PATH` | `obfuscation/artifacts/lifecycle_lstm.onnx` | Caminho para o artefacto ONNX |
| `LC_CATALOG_PATH` | `obfuscation/artifacts/catalog.json` | Caminho para o catálogo público sem fugas |

### Iniciar o Servidor
```bash
uvicorn obfuscation.runtime.api:app --host 127.0.0.1 --port 8182
```

### Endpoints
- **`GET /health`**: Devolve `{"status": "ok", "service": "lifecycle-inference"}`.
- **`GET /presets`**: Devolve `{"fruits": [...]}` compatível com o `/presets` de `LC_model_v0_2_0.py`.
- **`GET /catalog`**: Devolve `catalog.json` completo (`fruits`, `stakeholders`, `packaging_types`).
- **`POST /forecast`**: Recebe `LifecycleDataRequest` e devolve `ForecastResponse`:

```json
{
  "lot_identification": {
    "lot_id": 101,
    "batch_id": "BATCH-APPLE_GALA",
    "culture_name": "apple_gala",
    "fruit_type": "apple_gala",
    "producer": "Produtor Certificado",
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
      "warehouse_location": "Câmara Fria 1",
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

## 3. Interface Streamlit Desacoplada ([ui.py](../runtime/ui.py))

### Execução Local vs. Modo API Remota
```bash
# Modo local (carrega motor ONNX)
streamlit run obfuscation/runtime/ui.py

# Modo API remota (a UI não contém sequer os pesos do modelo)
set LC_API_URL=http://127.0.0.1:8182
streamlit run obfuscation/runtime/ui.py
```

### Fugas de PI Corrigidas face à `ui.py` Original da Raiz
| Fuga na `ui.py` Original da Raiz | Correção em `obfuscation/runtime/ui.py` |
| :--- | :--- |
| Importava `PRESETS` e `get_touch_calibre_defaults` | Lê apenas `catalog.json` (`default_firmness`, `default_brix`, `default_acidity`, `default_caliber_mm`) |
| Exibia `CI_thr` / `CI_zone_min..max` exatos em legendas e alertas | Removidas legendas de limiares; alerta guiado apenas pelo booleano `cold_injury_alert` |
| Importava `STAKEHOLDER_CONFIG_BY_GROUP` (`min_quality`, `mold_limit`) | Usa apenas nomes canónicos de `STAKEHOLDERS`; sem limiares na UI ou resposta |
| Desenhava linha horizontal `qual_firmness_threshold` na Firmeza | Linha de limiar removida do gráfico de Firmeza |
| Indexava `Ponto A` com `int(round(pt_a / 0.05))` | Localiza dinamicamente via `np.argmin(np.abs(np.asarray(t_arr) - pt_a))` |
