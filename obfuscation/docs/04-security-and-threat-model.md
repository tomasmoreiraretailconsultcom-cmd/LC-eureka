[Português (PT)](./04-security-and-threat-model.pt.md) | **English (EN)**

# 04 — Security Architecture, Threat Model & IP Audit

## 1. Private vs. Shipped Asset Matrix

Strict isolation between offline training and shipped runtime is the core security invariant of `obfuscation/`:

| Asset / Path | Classification | Contents | Deployed to Production? |
| :--- | :---: | :--- | :---: |
| [LC_model_v0_2_0.py](../../LC_model_v0_2_0.py) | **Private IP** | ODE equations, `PRESETS`, `STAKEHOLDER_CONFIG_BY_GROUP`, `PACKAGING_FACTORS` | **No** |
| `obfuscation/teacher/` | **Private IP** | ODE wrapper, synthetic dataset generator, trainer, exporter, evaluator | **No** |
| `obfuscation/model/` | **Private** | PyTorch `LifecycleLSTM` source definition | **No** |
| `obfuscation/data/*.npz`, `*.pt` | **Private** | Generated ODE trajectories and PyTorch checkpoints | **No** |
| `obfuscation/common/` | **Shippable** | Schemas, standalone IPMA imputation, affine normalizers | **Yes** |
| `obfuscation/runtime/` | **Shippable** | `LifecycleEngine`, FastAPI API, decoupled Streamlit UI | **Yes** |
| [catalog.json](../artifacts/catalog.json) | **Shippable** | Fruit IDs, display labels, and generic UI input defaults only | **Yes** |
| `lifecycle_lstm.onnx` | **Shippable** | Compiled ONNX computation graph and trained neural weights | **Yes** |

---

## 2. Honest Threat Model

### What LSTM Distillation + ONNX Strongly Protects
- **White-box source inspection**: Reading `obfuscation/runtime/` or `obfuscation/common/` reveals zero Arrhenius constants, zero VPD/Magnus-Tetens/Hill equations, zero `PRESETS`, and zero stakeholder commercial thresholds.
- **Weight & parameter extraction**: Kinetic parameters are distributed across ~1.3M+ entangled LSTM/MLP/embedding weights; recovering closed-form `Ea_J`, `SL_ref`, or `CI_zone_min/max` from ONNX matrices is computationally intractable, and the uniform `seq_head`/`milestone_head` MLPs expose zero physics operators (`CumSum`, `Softplus`, `Exp`) in the graph.

### What Neural Obfuscation Alone Does NOT Prevent
- **Black-box API probing**: Any authorized user or attacker with unlimited `/forecast` queries can observe input-output response curves (model extraction / stealing).
- **Local binary reuse**: Anyone given direct filesystem access to `lifecycle_lstm.onnx` can run inference locally via ONNX Runtime without understanding the underlying physics.

---

## 3. Defense-in-Depth Deployment Recommendations

1. **Prefer Server-Side Inference**:
   - Host `obfuscation/runtime/api.py` behind an authenticated API gateway and run `obfuscation/runtime/ui.py` with `LC_API_URL` pointing to the backend—end users never receive the `.onnx` file at all.
2. **Enforce Rate Limiting & Quotas**:
   - Throttle `/forecast` calls per `client_id` / API key and monitor abnormal grid-sweep query patterns to mitigate black-box model stealing.
3. **For Local / Partner Packaging**:
   - Never include `.git/`, `LC_model_v0_2_0.py`, `ui.py`, `obfuscation/teacher/`, `obfuscation/model/`, `obfuscation/data/`, or `.pt` checkpoints.
   - Optionally compile `obfuscation/common/` and `obfuscation/runtime/engine.py` with Cython or Nuitka if deploying to untrusted edge hosts.

---

## 4. Automated AST IP-Leakage Audit

[evaluate.py](../teacher/evaluate.py) implements `run_ip_leak_audit`, runnable anytime via:
```bash
python -m obfuscation.pipeline audit
```

The audit performs two deterministic checks:
1. **Python AST Import Scan**: Parses every `.py` file under `obfuscation/common/` and `obfuscation/runtime/` and fails if any `import` or `from ... import` references `LC_model_v0_2_0`, `obfuscation.teacher`, `obfuscation.model`, or `torch`.
2. **Catalog Key Scan**: Recursively inspects `catalog.json` against `FORBIDDEN_CATALOG_KEYS` (`Ea_J`, `k_firm_ref`, `SL_ref`, `CI_thr`, `CI_zone_min`, `min_quality`, `mold_limit`, `touch_sensitivity`, `PACKAGING_FACTORS`, `brix_min`, `brix_max`, `firmness_min`, etc.), failing immediately if any kinetic parameter or threshold leaks into the public catalog.
