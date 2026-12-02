# Lifecycle Core — LSTM Obfuscation Module (`obfuscation/`)

Standalone Teacher–Student LSTM distillation and ONNX Runtime serving package.

## Private vs. Shipped Boundary

- **Private (never shipped to untrusted environments)**:
  - Root `LC_model_v0_2_0.py` (mechanistic ODE equations, `PRESETS`, `STAKEHOLDER_CONFIG_BY_GROUP`)
  - `obfuscation/teacher/` (synthetic dataset generator, PyTorch trainer, ONNX exporter, 3-tier evaluator)
  - `obfuscation/model/` (PyTorch `LifecycleLSTM` architecture)
- **Shipped (zero equations, zero `PRESETS`, zero PyTorch)**:
  - `obfuscation/common/` (`catalog.json` schema, global affine normalizers, IPMA imputation, Pydantic schemas)
  - `obfuscation/runtime/` (`LifecycleEngine`, standalone FastAPI `/forecast`, decoupled `ui.py`)
  - `obfuscation/artifacts/catalog.json` + `lifecycle_lstm.onnx`

## Setup

Install all dependencies (including `torch`, `onnx`, `onnxscript`, `onnxruntime`):

```bash
pip install -r requirements.txt
```

For lean production/runtime-only containers (without PyTorch):

```bash
pip install -r obfuscation/requirements-runtime.txt
```

## Offline Distillation Pipeline

```bash
# Fast smoke run (400 train / 80 val, 10 epochs)
python -m obfuscation.pipeline all --preset quick

# Production distillation (40k train / 8k val, 365-day horizon, 20 epochs)
python -m obfuscation.pipeline all --preset full

# Run static IP-leakage audit only (checks runtime/common imports & catalog.json)
python -m obfuscation.pipeline audit
```

## Running the Obfuscated Runtime

### 1. FastAPI Microservice
```bash
set LC_ONNX_PATH=obfuscation/artifacts/lifecycle_lstm.onnx
uvicorn obfuscation.runtime.api:app --host 127.0.0.1 --port 8182
```

### 2. Decoupled Streamlit UI
```bash
# Local ONNX inference:
streamlit run obfuscation/runtime/ui.py

# Or remote FastAPI mode:
set LC_API_URL=http://127.0.0.1:8182
streamlit run obfuscation/runtime/ui.py
```

## Documentation

Full bilingual documentation is available in `obfuscation/docs/`:
- [Documentation Index (EN)](./docs/README.md)
- [Índice de Documentação (PT)](./docs/README.pt.md)

