[Português (PT)](./02-pipeline-and-operations.pt.md) | **English (EN)**

# 02 — Pipeline, Training, ONNX Export & Evaluation Guide

## 1. Installation

### Full Offline Training + Runtime Environment
Installs PyTorch, ONNX, ONNX Runtime, FastAPI, and Streamlit:
```bash
pip install -r requirements.txt
# or for the obfuscation training subset only:
pip install -r obfuscation/requirements-train.txt
```

### Lean Production Runtime Environment (No PyTorch)
```bash
pip install -r obfuscation/requirements-runtime.txt
```

---

## 2. Unified CLI (`obfuscation/pipeline.py`)

[pipeline.py](../pipeline.py) orchestrates dataset generation, training, ONNX export, 3-tier evaluation, and static IP auditing.

### Presets
| Preset | `n_train` | `n_val` | `horizon_days` | `epochs` | `batch_size` | `workers` | Purpose |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `--preset quick` | `400` | `80` | `180` | `10` | `32` | `4` | Fast end-to-end verification |
| `--preset full` | `40000` | `8000` | `365` | `20` | `64` | `8` | Production distillation |

### Subcommands
```bash
# Run full pipeline (generate -> train -> export -> evaluate + audit)
python -m obfuscation.pipeline all --preset quick

# Individual stages
python -m obfuscation.pipeline generate --preset full --workers 8
python -m obfuscation.pipeline train --preset full --lr 0.002 --hidden-size 256 --latent-dim 128
python -m obfuscation.pipeline export
python -m obfuscation.pipeline evaluate
python -m obfuscation.pipeline audit
```

Any preset parameter can be overridden via `--n-train`, `--n-val`, `--horizon-days`, `--epochs`, `--batch-size`, `--workers`, `--hidden-size`, `--latent-dim`, `--lr`, `--data-dir`, and `--artifacts-dir`.

---

## 3. Stage-by-Stage Details

### Stage 1: Synthetic Dataset Generation (`dataset_generator.py`)
- Uses [ode_teacher.py](../teacher/ode_teacher.py) to run `LC_model_v0_2_0.py` at `dt = 0.05` and sample daily `[0..horizon_days]` arrays.
- Balances across all `20` fruits × `4` stakeholders × `2` modes (`no_ethylene` / `with_ethylene`).
- Uses a **75% operational / 25% wide-outlier mixture**:
  - **75% operational**: `T ∈ [-0.5, 28] °C`, `RH ∈ [40, 100]%`, log-uniform `E ∈ [0.01, 5] ppm`, and realistic initial metrics perturbed around `PRESETS` (`caliber_mm` and `handling_damage` enabled on `50%` of runs).
  - **25% wide-outlier stress**: `T ∈ [-20, 45] °C`, `RH ∈ [0, 100]%`, `E ∈ [0, 20] ppm`, and out-of-range initial parameters (`firmness ∈ [0, 150] N`, `brix ∈ [0, 40] °Bx`, `acidity ∈ [0, 10]%`).
- Samples **3 environmental regimes**: `25%` constant storage, `45%` inference-matched cold chains (variable `H ∈ [1, 180]` history days followed by a constant projection tail to `horizon_days`), and `30%` full-horizon multi-segment chains (`2–8` segments).
- Outputs `obfuscation/data/train.npz`, `obfuscation/data/val.npz`, and [catalog.json](../artifacts/catalog.json).

### Stage 2: Multi-Task Training (`train.py`)
- Auto-selects `cuda` → `mps` → `cpu`.
- Uses `AdamW` (`weight_decay = 1e-4`), `CosineAnnealingLR`, and gradient norm clipping (`1.0`).
- Aborts immediately if a non-finite loss occurs and saves the best validation checkpoint to `obfuscation/artifacts/best_model.pt` alongside `train_metrics.json`.

### Stage 3: ONNX Export (`export_onnx.py`)
- Exports `LifecycleLSTM` to `obfuscation/artifacts/lifecycle_lstm.onnx` with **ONNX opset 17** and dynamic `batch` and `seq_len` axes (forcing `dynamo=False` when supported by PyTorch 2.x for reliable dynamic-length LSTM graphs).
- Validates graph integrity with `onnx.checker.check_model`.
- Runs numerical parity checks against `onnxruntime.InferenceSession` at `seq_len = 30` and `seq_len = 200`, failing if `max_abs_diff >= 1e-3`.
- Writes export metadata (`onnx_path`, `catalog_path`, `opset_version`, `max_abs_diff`) to `obfuscation/artifacts/export_manifest.json`.

### Stage 4: Three-Tier Evaluation & Audit (`evaluate.py`)
- **Tier 1 (`val.npz`)**: Reports MAE on `quality (%)`, `firmness (N)`, `brix`, `mold (%)`, `point_a (days)`, and `point_b (days)`.
- **Tier 2 (`cenarios_excel/`)**: Runs both the ODE Teacher and the ONNX Student across all 92 Excel files in `cenarios_excel/`, saving per-scenario comparisons to `obfuscation/artifacts/scenario_comparison.csv`.
- **Tier 3 (`cenarios_reais/`)**: Optional real-world validation dataset directory; automatically detected if present, skipped gracefully otherwise.
- **Static IP-Leakage Audit**: Scans `obfuscation/common/` and `obfuscation/runtime/` ASTs plus `catalog.json` (invoked via `python -m obfuscation.pipeline audit`).

---

## 4. Recalibration Workflow

Whenever new fruits, kinetic constants, or stakeholder thresholds are updated in `LC_model_v0_2_0.py`:
1. Re-run `python -m obfuscation.pipeline all --preset full`.
2. Inspect `obfuscation/artifacts/eval_report.json` and `scenario_comparison.csv` to verify accuracy gates.
3. Deploy only the updated `lifecycle_lstm.onnx` (and `catalog.json` if fruits changed).
