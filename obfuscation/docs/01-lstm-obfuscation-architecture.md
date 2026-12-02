[Português (PT)](./01-lstm-obfuscation-architecture.pt.md) | **English (EN)**

# 01 — LSTM Obfuscation Architecture

## 1. Core Concept: Teacher–Student Neural Distillation

Because `LC_model_v0_2_0.py` defines a deterministic discrete-time state-space system $\mathbf{s}_t = F_\theta(\mathbf{s}_{t-1}, \mathbf{u}_{t-1})$, its coupled ODE dynamics and `PRESETS` / `STAKEHOLDER_CONFIG_BY_GROUP` knowledge base can be distilled offline into a **FiLM-Conditioned Multi-Head LSTM** ([lstm_model.py](../model/lstm_model.py)).

```text
  [PRIVATE / OFFLINE — NEVER SHIPPED]                [SHIPPED RUNTIME — OBFUSCATED]
  ┌───────────────────────────────────┐              ┌──────────────────────────────────┐
  │ Mechanistic ODE Teacher           │              │ FastAPI + Decoupled Streamlit UI │
  │ (LC_model_v0_2_0.py + PRESETS)    │              │ (Zero formulas, zero PRESETS)    │
  └─────────────────┬─────────────────┘              └────────────────┬─────────────────┘
                    │ Domain-Randomized                               │ raw inputs + IDs
                    │ Trajectory Generator                            ▼
                    ▼                                ┌──────────────────────────────────┐
  ┌───────────────────────────────────┐              │ LifecycleEngine                  │
  │ Multi-Task PyTorch LSTM Trainer   │  ONNX opset  │  1. IPMA Imputation (standalone) │
  │ (obfuscation/teacher/train.py)    ├─────────────►│  2. Global Affine Normalizer     │
  └───────────────────────────────────┘      17      │  3. ONNX Runtime CPU (1-pass)    │
                                                     │  4. ForecastResponse Formatter   │
                                                     └──────────────────────────────────┘
```

In the shipped runtime:
- **Zero kinetic equations** (no Arrhenius, VPD, Magnus-Tetens, Hill latency, or wound ODEs).
- **Zero domain lookup tables** (no `PRESETS`, `FRUIT_GROUPS`, `STAKEHOLDER_CONFIG_BY_GROUP`, or `PACKAGING_FACTORS`).
- **Zero threshold rules in Python** (Point A and Point B are learned inside neural heads).

---

## 2. Zero-Leakage Conditioning & Input Representation

Defined in [catalog.py](../common/catalog.py), the public `catalog.json` exposes only display names, canonical integer IDs, and generic UI defaults.

### Learned Embedding Tables (Inside ONNX Weights)
| Embedding | Cardinality | Dimension | Implicitly Absorbs |
| :--- | :---: | :---: | :--- |
| `emb_fruit` | `num_fruits` (20) | `32` | All ~42 kinetic constants per fruit, `FRUIT_GROUPS`, `calibre_ref_mm`, `CI_*`, `SL_ref` |
| `emb_stakeholder` | `4` | `8` | `w_2d`, `w_4d`, `min_quality`, `mold_limit` |
| `emb_mode` | `2` | `4` | Dual-engine split (`0 = no_ethylene`, `1 = with_ethylene`) |
| `emb_pkg` | `4` | `4` | `PACKAGING_FACTORS` (`bulk`, `open_box`, `perforated_bag`, `map_sealed`) |

### Global Fruit-Agnostic Normalization
All continuous inputs use fixed global divisors (never per-fruit constants):
- **`static_cont` (`[B, 6]`)**: `[f0 / 100.0, b0 / 30.0, a0 / 3.0, caliber_mm / 100.0, caliber_provided_flag, clip(handling_damage, 0, 1)]`
- **`dyn_cont` (`[B, T, 8]`)**:
  1. `T_c / 25.0`
  2. `dT_c / 15.0` (`dT_c[0] = 0`, signals cold-to-warm condensation shocks at daily resolution)
  3. `RH_pct / 100.0`
  4. `dRH_pct / 50.0`
  5. `log1p(max(0, E_ext))`
  6. `1.0 if E_ext > 0 else 0.0`
  7. `dt_days` (`1.0`)
  8. `log1p(t_day) / 6.0`

---

## 3. `LifecycleLSTM` Neural Architecture (Unrolled Time-Step Flow)

Implemented in [lstm_model.py](../model/lstm_model.py) (`hidden_size = 256`, `latent_dim = 128`, `1,347,750` parameters):

```mermaid
flowchart LR
    subgraph CTX["1. Static Lot Context (Fruit X + Initial Params I)"]
        XI["Fruit X + Initial Params I (emb_fruit 32, emb_stk 8, emb_mode 4, I dim 6)"]
        Z["InitEncoder -> z_static (128)"]
        H0["Initial Memory Day 0: h0_1/c0_1 & h0_2/c0_2 (256)"]
        FG["FiLM Generators 1 & 2: gamma1, beta1 & gamma2, beta2 (256)"]
        XI --> Z
        Z --> H0
        Z --> FG
    end

    subgraph DAY_T["2a. Day t"]
        XT["Temporal Data t: T_t, dT_t, HR_t, E_t, pkg_t + static_step (44 -> 128)"]
        L1T["LSTM 1 (t)"]
        F1T["FiLM 1: gamma1 * out1_t + beta1 (out1_film_t)"]
        L2T["LSTM 2 (t)"]
        F2T["FiLM 2 + Residual Skip: gamma2 * out2_t + beta2 + out1_film_t (h_seq_t)"]
        SQT["seq_head MLP -> y_hat_t (11 channels)"]
        XT --> L1T --> F1T --> L2T --> F2T --> SQT
        F1T -.->|"skip (+ out1_film_t)"| F2T
    end

    subgraph DAY_T1["2b. Day t+1"]
        XT1["Temporal Data t+1: T_t+1, dT_t+1, HR_t+1, E_t+1, pkg_t+1 + static_step (44 -> 128)"]
        L1T1["LSTM 1 (t+1)"]
        F1T1["FiLM 1: gamma1 * out1_t+1 + beta1 (out1_film_t+1)"]
        L2T1["LSTM 2 (t+1)"]
        F2T1["FiLM 2 + Residual Skip: gamma2 * out2_t+1 + beta2 + out1_film_t+1 (h_seq_t+1)"]
        SQT1["seq_head MLP -> y_hat_t+1 (11 channels)"]
        XT1 --> L1T1 --> F1T1 --> L2T1 --> F2T1 --> SQT1
        F1T1 -.->|"skip (+ out1_film_t+1)"| F2T1
    end

    subgraph GBL["3. Global Sequence Aggregation (t = 0..T)"]
        POOL["Attention Pool (softmax) + milestone_head MLP ([pool, h_T, z_static] dim 640 -> 2)"]
        MS["milestone_out: [Point A, Point B] (days)"]
        POOL --> MS
    end

    Z -.->|"static_step (32)"| XT
    Z -.->|"static_step (32)"| XT1
    H0 -.->|"Day 0 init"| L1T
    H0 -.->|"Day 0 init"| L2T
    FG -->|"gamma1, beta1"| F1T
    FG -->|"gamma1, beta1"| F1T1
    FG -->|"gamma2, beta2"| F2T
    FG -->|"gamma2, beta2"| F2T1
    L1T -->|"h_t^1, c_t^1"| L1T1
    L2T -->|"h_t^2, c_t^2"| L2T1
    F2T -.->|"h_seq(t)"| POOL
    F2T1 -->|"h_seq(t+1..T)"| POOL
    Z -.->|"z_static (128)"| POOL
```

### Layer-by-Layer Dimensions
1. **`InitEncoder` & State Projection**:
   - Concatenates `[emb_fruit(32), emb_stakeholder(8), emb_mode(4), static_cont(6)]` (dim `50`) → `Linear(50, 192) → SiLU → Linear(192, 128) → SiLU` → `z_static [B, 128]`.
   - Projects `z_static` via `tanh(Linear)` into initial hidden and cell states `(h0_1, c0_1)` and `(h0_2, c0_2)` (`hidden_size = 256`).
2. **FiLM Generators (`film_gamma_1/2`, `film_beta_1/2`)**:
   - For each LSTM layer $l \in \{1, 2\}$:
     $$\boldsymbol{\gamma}_l = 1 + 0.5 \tanh(W_{\gamma,l} \mathbf{z}_{\text{static}}), \qquad \boldsymbol{\beta}_l = W_{\beta,l} \mathbf{z}_{\text{static}}$$
3. **2-Layer Causal Unidirectional LSTM Backbone**:
   - `step_in = concat([dyn_cont(8), emb_pkg(4), Linear(128→32)(z_static)])` (dim `44`) → `Linear(44, 128) → SiLU`.
   - Layer 1: `out1, _ = lstm1(step_feat, (h0_1, c0_1))` → `out1_film = gamma_1 * out1 + beta_1`.
   - Layer 2: `out2, _ = lstm2(out1_film, (h0_2, c0_2))` → `h_seq = gamma_2 * out2 + beta_2 + out1_film` (depth-wise residual skip).

### Key Architectural Mechanics (Design Rationale)
- **Why two separate FiLM generators (`FiLM 1` and `FiLM 2`)?** Each LSTM layer operates in its own 256-channel latent representation space. Separate `(gamma_1, beta_1)` and `(gamma_2, beta_2)` generators allow Fruit `X` + Initial Params `I` to independently tune fast climate responses in Layer 1 and deeper multi-factor couplings in Layer 2.
- **Why two stacked LSTMs (hierarchical roles)?** `LSTM 1` ingests raw daily environmental inputs (`step_feat`: temperature, $\Delta T$, humidity, exogenous ethylene, packaging) to learn first-order responses, whereas `LSTM 2` ingests the FiLM-modulated latent stream `out1_film` to capture second-order coupled dynamics (ripening × ethylene × chilling × mold). The depth-wise residual skip (`+ out1_film`) routes gradients cleanly across 366-day sequences and lets Layer 2 focus on coupled residuals.
- **Exact `nn.LSTM` tensor contract (FiLM outside the cell):** Each `nn.LSTM` receives strictly **two** inputs: its step input sequence and its previous recurrent state `(h_{t-1}, c_{t-1})`. FiLM is applied **after** each LSTM outputs (`gamma * out + beta`), preserving PyTorch/ONNX Runtime native C++ `LSTM` kernel performance (10–20× faster than custom per-step Python loops) while still feeding `FiLM 1`-modulated features directly into the gates of `LSTM 2`.
- **How `seq_head` works (`h_seq[t] → MLP → ŷ_t`):** A single weight-shared MLP (`256 → 128 → 11`) maps each day's hidden state `h_seq[:, t, :]` independently to that day's 11 predicted channels (`seq_out [B, T, 11]`).
- **How `Attention Pool + milestone_head` works:** Because `Point A` and `Point B` are two scalar summaries (`[B, 2]`) for sequences of arbitrary length `T`, `attn_pool` (`Linear(256 → 1)` + `softmax(dim=1)`) learns which days matter most (e.g., quality inflection or fungal onset) and computes a weighted average `pooled = sum(attn * h_seq, dim=1)`. Concatenating `[pooled, h_seq[:, -1, :], z_static]` (`640` dims) through `milestone_head` (`640 → 128 → 2`) produces `[Point A, Point B]` without exposing any threshold rules.
- **Why physics constraints stay in `train.py`:** Keeping `t = 0` anchoring and monotonicity strictly inside the private training loss ensures the shipped `.onnx` graph contains **zero** `CumSum`, `Softplus`, or `Exp` structural fingerprints.

---

## 4. Generic Black-Box Readouts (Zero Physics Ops in ONNX)

To prevent exposing any structural clues inside the `.onnx` graph (`cumsum`, `softplus`, `exp`), all outputs come from two uniform MLP heads (`6` inputs → `2` outputs):

- **`seq_head` (`seq_out [B, T, 11]`)**: `Linear(256, 128) → SiLU → Linear(128, 11)` emitting normalized predictions for `quality`, `firmness`, `brix`, `acidity`, `mold`, `cold_injury`, `log1p(ethylene)`, `fruit_temp`, `mold_lag`, plus auxiliary survival logits (`ch9`, `ch10`).
- **`milestone_head` (`milestone_out [B, 2]`)**: Attention pooling (`softmax(Linear(256→1)(h_seq))`) concatenated with `h_seq[:, -1, :]` and `z_static` (`[B, 640]`) → `Linear(640, 128) → SiLU → Linear(128, 2)` emitting normalized `point_a` and `point_b` (`* 100.0` days).

---

## 5. Private Physics-Informed Training Loss

Implemented in [train.py](../teacher/train.py) (`compute_multitask_loss`) — stays strictly offline:
- **Normalized Huber trajectory loss** across all 9 curves (`acidity`, `ethylene`, `fruit_temp`, `mold_lag` masked when absent).
- **Day-0 (`t = 0`) anchoring loss** (`weight = 5.0`) aligning `t = 0` predictions to `f0`, `b0`, `a0`, `0` (mold/CI/lag), and `T0` without embedding anchoring ops in ONNX.
- **Soft monotonicity penalties** (`weight = 2.0`) penalizing upward firmness/acidity steps and downward mold/cold-injury/lag steps during training only.
- **Temporal derivative L1 loss** (`weight = 1.0`) on `quality`, `firmness`, `brix`, and `mold`.
- **Auxiliary survival BCE + milestone Huber & ordering penalty** (`weight = 2.0`) on `point_a / 100.0` and `point_b / 100.0`.
