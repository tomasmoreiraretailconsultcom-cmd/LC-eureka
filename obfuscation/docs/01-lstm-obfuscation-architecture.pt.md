**Português (PT)** | [English (EN)](./01-lstm-obfuscation-architecture.md)

# 01 — Arquitetura de Ofuscação via Rede Neuronal LSTM

## 1. Conceito Central: Destilação Neuronal Teacher–Student

Como [LC_model_v0_2_0.py](../../LC_model_v0_2_0.py) define um sistema determinístico em espaço de estados discreto $\mathbf{s}_t = F_\theta(\mathbf{s}_{t-1}, \mathbf{u}_{t-1})$, toda a sua dinâmica ODE e a base de conhecimento `PRESETS` / `STAKEHOLDER_CONFIG_BY_GROUP` podem ser destiladas offline para um modelo **FiLM-Conditioned Multi-Head LSTM** ([lstm_model.py](../model/lstm_model.py)).

```text
  [PRIVADO / OFFLINE — NUNCA DISTRIBUÍDO]            [RUNTIME DISTRIBUÍDO — OFUSCADO]
  ┌───────────────────────────────────┐              ┌──────────────────────────────────┐
  │ Professor ODE Mecanístico         │              │ FastAPI + UI Streamlit Desacopl. │
  │ (LC_model_v0_2_0.py + PRESETS)    │              │ (Zero fórmulas, zero PRESETS)    │
  └─────────────────┬─────────────────┘              └────────────────┬─────────────────┘
                    │ Gerador de Trajetórias                          │ inputs brutos + IDs
                    │ com Randomização de Domínio                     ▼
                    ▼                                ┌──────────────────────────────────┐
  ┌───────────────────────────────────┐              │ LifecycleEngine                  │
  │ Treinador PyTorch Multi-Tarefa    │  ONNX opset  │  1. Imputação IPMA (autónoma)    │
  │ (obfuscation/teacher/train.py)    ├─────────────►│  2. Normalizador Afim Global     │
  └───────────────────────────────────┘      17      │  3. ONNX Runtime CPU (1 passo)   │
                                                     │  4. Formatador ForecastResponse  │
                                                     └──────────────────────────────────┘
```

No runtime distribuído existem:
- **Zero equações cinéticas** (sem Arrhenius, VPD, Magnus-Tetens, latência de Hill ou ODEs de ferida).
- **Zero tabelas de domínio** (sem `PRESETS`, `FRUIT_GROUPS`, `STAKEHOLDER_CONFIG_BY_GROUP` ou `PACKAGING_FACTORS`).
- **Zero regras de limiar em Python** (Ponto A e Ponto B são aprendidos internamente pelas cabeças neuronais).

---

## 2. Condicionamento Sem Fugas e Representação de Entradas

Definido em [catalog.py](../common/catalog.py), o ficheiro público `catalog.json` contém apenas rótulos de apresentação, IDs inteiros canónicos e valores por omissão genéricos para a UI.

### Tabelas de Embeddings Aprendidas (Dentro dos Pesos ONNX)
| Embedding | Cardinalidade | Dimensão | Absorve Implicitamente |
| :--- | :---: | :---: | :--- |
| `emb_fruit` | `num_fruits` (20) | `32` | Todas as ~42 constantes cinéticas por fruto, `FRUIT_GROUPS`, `calibre_ref_mm`, `CI_*`, `SL_ref` |
| `emb_stakeholder` | `4` | `8` | `w_2d`, `w_4d`, `min_quality`, `mold_limit` |
| `emb_mode` | `2` | `4` | Separação entre motores (`0 = no_ethylene`, `1 = with_ethylene`) |
| `emb_pkg` | `4` | `4` | `PACKAGING_FACTORS` (`bulk`, `open_box`, `perforated_bag`, `map_sealed`) |

### Normalização Afim Global Agnóstica ao Fruto
Todas as variáveis contínuas usam divisores globais fixos (nunca constantes por fruto):
- **`static_cont` (`[B, 6]`)**: `[f0 / 100.0, b0 / 30.0, a0 / 3.0, caliber_mm / 100.0, caliber_provided_flag, clip(handling_damage, 0, 1)]`
- **`dyn_cont` (`[B, T, 8]`)**:
  1. `T_c / 25.0`
  2. `dT_c / 15.0` (`dT_c[0] = 0`, sinaliza choques frio→calor causadores de condensação à escala diária)
  3. `RH_pct / 100.0`
  4. `dRH_pct / 50.0`
  5. `log1p(max(0, E_ext))`
  6. `1.0 if E_ext > 0 else 0.0`
  7. `dt_days` (`1.0`)
  8. `log1p(t_day) / 6.0`

---

## 3. Arquitetura Neuronal `LifecycleLSTM` (Fluxo Desenrolado `t → t+1`)

Implementada em [lstm_model.py](../model/lstm_model.py) (`hidden_size = 256`, `latent_dim = 128`, `1 347 750` parâmetros):

```mermaid
flowchart LR
    subgraph CTX["1. Contexto Estático do Lote (Fruta X + Parâmetros I)"]
        XI["Fruta X + Parâmetros I (emb_fruit 32, emb_stk 8, emb_mode 4, I dim 6)"]
        Z["InitEncoder -> z_static (128)"]
        H0["Memória Inicial Dia 0: h0_1/c0_1 & h0_2/c0_2 (256)"]
        FG["Geradores FiLM 1 & 2: gamma1, beta1 & gamma2, beta2 (256)"]
        XI --> Z
        Z --> H0
        Z --> FG
    end

    subgraph DAY_T["2a. Dia t"]
        XT["Dados Temporais t: T_t, dT_t, HR_t, E_t, pkg_t + static_step (44 -> 128)"]
        L1T["LSTM 1 (t)"]
        F1T["FiLM 1: gamma1 * out1_t + beta1 (out1_film_t)"]
        L2T["LSTM 2 (t)"]
        F2T["FiLM 2 + Skip Residual: gamma2 * out2_t + beta2 + out1_film_t (h_seq_t)"]
        SQT["seq_head MLP -> y_hat_t (11 canais)"]
        XT --> L1T --> F1T --> L2T --> F2T --> SQT
        F1T -.->|"skip (+ out1_film_t)"| F2T
    end

    subgraph DAY_T1["2b. Dia t+1"]
        XT1["Dados Temporais t+1: T_t+1, dT_t+1, HR_t+1, E_t+1, pkg_t+1 + static_step (44 -> 128)"]
        L1T1["LSTM 1 (t+1)"]
        F1T1["FiLM 1: gamma1 * out1_t+1 + beta1 (out1_film_t+1)"]
        L2T1["LSTM 2 (t+1)"]
        F2T1["FiLM 2 + Skip Residual: gamma2 * out2_t+1 + beta2 + out1_film_t+1 (h_seq_t+1)"]
        SQT1["seq_head MLP -> y_hat_t+1 (11 canais)"]
        XT1 --> L1T1 --> F1T1 --> L2T1 --> F2T1 --> SQT1
        F1T1 -.->|"skip (+ out1_film_t+1)"| F2T1
    end

    subgraph GBL["3. Agregação Global da Sequência (t = 0..T)"]
        POOL["Attention Pool (softmax) + milestone_head MLP ([pool, h_T, z_static] dim 640 -> 2)"]
        MS["milestone_out: [Ponto A, Ponto B] (dias)"]
        POOL --> MS
    end

    Z -.->|"static_step (32)"| XT
    Z -.->|"static_step (32)"| XT1
    H0 -.->|"init Dia 0"| L1T
    H0 -.->|"init Dia 0"| L2T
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

### Dimensões Camada a Camada
1. **`InitEncoder` e Projeção de Estado Inicial**:
   - Concatena `[emb_fruit(32), emb_stakeholder(8), emb_mode(4), static_cont(6)]` (dim `50`) → `Linear(50, 192) → SiLU → Linear(192, 128) → SiLU` → `z_static [B, 128]`.
   - Projeta `z_static` via `tanh(Linear)` para os estados iniciais `(h0_1, c0_1)` e `(h0_2, c0_2)` (`hidden_size = 256`).
2. **Geradores FiLM (`film_gamma_1/2`, `film_beta_1/2`)**:
   - Para cada camada LSTM $l \in \{1, 2\}$:
     $$\boldsymbol{\gamma}_l = 1 + 0.5 \tanh(W_{\gamma,l} \mathbf{z}_{\text{static}}), \qquad \boldsymbol{\beta}_l = W_{\beta,l} \mathbf{z}_{\text{static}}$$
3. **Backbone LSTM Unidirecional Causal de 2 Camadas**:
   - `step_in = concat([dyn_cont(8), emb_pkg(4), Linear(128→32)(z_static)])` (dim `44`) → `Linear(44, 128) → SiLU`.
   - Camada 1: `out1, _ = lstm1(step_feat, (h0_1, c0_1))` → `out1_film = gamma_1 * out1 + beta_1`.
   - Camada 2: `out2, _ = lstm2(out1_film, (h0_2, c0_2))` → `h_seq = gamma_2 * out2 + beta_2 + out1_film` (ligação residual em profundidade).

### Mecânica Chave da Arquitetura (Porquê Cada Escolha)
- **Porquê dois geradores FiLM (`FiLM 1` e `FiLM 2`)?** Cada camada LSTM opera no seu próprio espaço latente de 256 canais. Geradores separados `(gamma_1, beta_1)` e `(gamma_2, beta_2)` permitem que a Fruta `X` + Parâmetros `I` ajustem independentemente a resposta imediata ao clima na Camada 1 e os acoplamentos profundos na Camada 2.
- **Porquê duas LSTM empilhadas?** A `LSTM 1` recebe os dados ambientais brutos do dia (`step_feat`: temperatura, $\Delta T$, humidade, etileno externo, embalagem) e capta dinâmicas de 1.ª ordem; a `LSTM 2` recebe o fluxo já modulado `out1_film` para modelar interações de 2.ª ordem (maturação × etileno × frio × bolor). O *skip residual* em profundidade (`+ out1_film`) garante gradientes saudáveis em sequências de 366 dias.
- **Contrato exato dos tensores na `nn.LSTM` (FiLM fora da célula):** Cada `nn.LSTM` recebe apenas **duas** entradas: a sequência de entrada e o estado recorrente `(h_{t-1}, c_{t-1})`. A FiLM é aplicada **à saída** de cada camada (`gamma * out + beta`), mantendo a execução nativa em C++ no PyTorch e no ONNX Runtime (10–20× mais rápida que ciclos Python manuais) e alimentando diretamente as gates da `LSTM 2` com `out1_film`.
- **Como funciona o `seq_head` (`h_seq[t] → MLP → ŷ_t`):** A mesma MLP (`256 → 128 → 11`) é aplicada a cada dia $t$ sobre `h_seq[:, t, :]`, produzindo os 11 canais desse dia (`seq_out [B, T, 11]`).
- **Como funciona o `Attention Pool + milestone_head`:** Como `Ponto A` e `Ponto B` são 2 valores escalares para toda a simulação (`[B, 2]`), independentemente de `T`, o `attn_pool` (`Linear(256 → 1)` + `softmax(dim=1)`) aprende a dar maior peso aos dias decisivos (ex.: queda de qualidade ou arranque fúngico) e calcula a média ponderada `pooled = sum(attn * h_seq, dim=1)`. Ao concatenar `[pooled, h_seq[:, -1, :], z_static]` (`640` dimensões) na `milestone_head` (`640 → 128 → 2`), a rede prevê `[Ponto A, Ponto B]` sem expor limiares.
- **Porquê manter restrições físicas só em `train.py`:** Aplicar ancoragem `t = 0` e penalizações de monotonicidade apenas na função de perda privada garante que o ficheiro `.onnx` final não contém quaisquer operadores estruturais `CumSum`, `Softplus` ou `Exp`.

---

## 4. Saídas Genéricas *Black-Box* (Zero Operadores Físicos no ONNX)

Para evitar expor pistas estruturais no grafo `.onnx` (`cumsum`, `softplus`, `exp`), todas as saídas provêm de duas MLPs uniformes (`6` entradas → `2` saídas):

- **`seq_head` (`seq_out [B, T, 11]`)**: `Linear(256, 128) → SiLU → Linear(128, 11)` devolvendo previsões normalizadas de `quality`, `firmness`, `brix`, `acidity`, `mold`, `cold_injury`, `log1p(ethylene)`, `fruit_temp`, `mold_lag`, além de logits auxiliares de sobrevivência (`ch9`, `ch10`).
- **`milestone_head` (`milestone_out [B, 2]`)**: Pooling por atenção (`softmax(Linear(256→1)(h_seq))`) concatenado com `h_seq[:, -1, :]` e `z_static` (`[B, 640]`) → `Linear(640, 128) → SiLU → Linear(128, 2)` devolvendo `point_a` e `point_b` normalizados (`* 100.0` dias).

---

## 5. Função de Perda Privada Informada pela Física

Implementada em [train.py](../teacher/train.py) (`compute_multitask_loss`) — permanece estritamente offline:
- **Perda Huber normalizada** nas 9 trajetórias (`acidity`, `ethylene`, `fruit_temp` e `mold_lag` mascarados quando ausentes).
- **Perda de ancoragem no Dia 0 (`t = 0`)** (`peso = 5.0`) alinhando as previsões iniciais a `f0`, `b0`, `a0`, `0` (bolor/frio/latência) e `T0` sem operadores explícitos no ONNX.
- **Penalizações suaves de monotonicidade** (`peso = 2.0`) punindo subidas de firmeza/acidez e descidas de bolor/frio/latência apenas durante o treino.
- **Perda L1 nas derivadas temporais** (`peso = 1.0`) em `quality`, `firmness`, `brix` e `mold`.
- **BCE auxiliar de sobrevivência + Huber dos marcos e ordem** (`peso = 2.0`) sobre `point_a / 100.0` e `point_b / 100.0`.
