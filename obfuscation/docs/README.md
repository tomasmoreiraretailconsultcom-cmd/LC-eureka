[Português (PT)](./README.pt.md) | **English (EN)**

# LSTM Obfuscation — Technical Documentation

Technical documentation for the standalone **Teacher–Student LSTM Obfuscation** module (`obfuscation/`), covering model distillation, ONNX export, zero-leakage runtime serving, and IP protection boundaries.

---

## Documentation Index

| Document | English | Português | Scope |
| :--- | :--- | :--- | :--- |
| **01** | [LSTM Obfuscation Architecture](./01-lstm-obfuscation-architecture.md) | [Arquitetura de Ofuscação LSTM](./01-lstm-obfuscation-architecture.pt.md) | Teacher–Student distillation, embeddings, FiLM-LSTM backbone, generic black-box MLP heads, and private multi-task loss |
| **02** | [Pipeline & Operations](./02-pipeline-and-operations.md) | [Pipeline & Operações](./02-pipeline-and-operations.pt.md) | Installation, `pipeline.py` CLI, dataset generation, training, ONNX opset 17 export, and 3-tier evaluation |
| **03** | [Runtime API & UI](./03-runtime-api-and-ui.md) | [Runtime API & Interface](./03-runtime-api-and-ui.pt.md) | `LifecycleEngine`, FastAPI endpoints, JSON schemas, and decoupled Streamlit UI |
| **04** | [Security & Threat Model](./04-security-and-threat-model.md) | [Segurança & Modelo de Ameaças](./04-security-and-threat-model.pt.md) | Private vs. shipped boundary, threat model, defense-in-depth deployment, and AST IP-leakage audit |

---

## Quickstart

```bash
# Install training + runtime dependencies
pip install -r obfuscation/requirements-train.txt

# Generate synthetic trajectories, train FiLM-LSTM, export ONNX, and evaluate
python -m obfuscation.pipeline all --preset quick

# Run static IP-leakage audit on shipped runtime & common modules
python -m obfuscation.pipeline audit

# Start the FastAPI inference microservice
uvicorn obfuscation.runtime.api:app --host 127.0.0.1 --port 8182

# Launch the decoupled Streamlit UI
streamlit run obfuscation/runtime/ui.py
```

---

## Module Structure Overview

```text
obfuscation/
├── README.md                  # Module quickstart & boundaries
├── requirements-train.txt     # Offline training & ONNX export dependencies
├── requirements-runtime.txt   # Lean production runtime dependencies (no PyTorch)
├── pipeline.py                # Unified CLI orchestrator (generate/train/export/evaluate/audit)
├── common/                    # Zero-leakage schemas, standalone IPMA, catalog & normalizers
├── model/                     # Private PyTorch FiLM-Conditioned Multi-Head LSTM architecture
├── teacher/                   # Private ODE teacher wrapper, generator, trainer, exporter, evaluator
├── runtime/                   # Shipped ONNX Runtime engine, FastAPI microservice, decoupled UI
└── docs/                      # Bilingual technical documentation (EN + PT)
```
