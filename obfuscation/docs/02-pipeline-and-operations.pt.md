**Português (PT)** | [English (EN)](./02-pipeline-and-operations.md)

# 02 — Guia de Pipeline, Treino, Exportação ONNX e Avaliação

## 1. Instalação

### Ambiente Completo (Treino Offline + Runtime)
Instala PyTorch, ONNX, ONNX Runtime, FastAPI e Streamlit:
```bash
pip install -r requirements.txt
# ou apenas as dependências de treino:
pip install -r obfuscation/requirements-train.txt
```

### Ambiente Leve de Produção (Sem PyTorch)
```bash
pip install -r obfuscation/requirements-runtime.txt
```

---

## 2. CLI Unificado ([pipeline.py](../pipeline.py))

O comando `obfuscation.pipeline` orquestra geração de dados, treino, exportação ONNX, avaliação em 3 níveis e auditoria estática de PI.

### Perfis (`--preset`)
| Perfil | `n_train` | `n_val` | `horizon_days` | `epochs` | `batch_size` | `workers` | Finalidade |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `--preset quick` | `400` | `80` | `180` | `10` | `32` | `4` | Verificação rápida ponta a ponta |
| `--preset full` | `40000` | `8000` | `365` | `20` | `64` | `8` | Destilação de produção |

### Subcomandos
```bash
# Executar pipeline completo (generate -> train -> export -> evaluate + audit)
python -m obfuscation.pipeline all --preset quick

# Etapas individuais
python -m obfuscation.pipeline generate --preset full --workers 8
python -m obfuscation.pipeline train --preset full --lr 0.002 --hidden-size 256 --latent-dim 128
python -m obfuscation.pipeline export
python -m obfuscation.pipeline evaluate
python -m obfuscation.pipeline audit
```

Qualquer parâmetro pode ser substituído com `--n-train`, `--n-val`, `--horizon-days`, `--epochs`, `--batch-size`, `--workers`, `--hidden-size`, `--latent-dim`, `--lr`, `--data-dir` e `--artifacts-dir`.

---

## 3. Detalhes por Etapa

### Etapa 1: Geração de Dataset Sintético (`dataset_generator.py`)
- Usa [ode_teacher.py](../teacher/ode_teacher.py) para executar `LC_model_v0_2_0.py` a `dt = 0.05` e extrair amostras diárias `[0..horizon_days]`.
- Equilibra todos os `20` frutos × `4` stakeholders × `2` modos (`no_ethylene` / `with_ethylene`).
- Usa uma **distribuição mista de 75% operacional / 25% extremos (*outliers*)**:
  - **75% operacional**: `T ∈ [-0,5, 28] °C`, `RH ∈ [40, 100]%`, `E ∈ [0,01, 5] ppm` log-uniforme e condições iniciais perturbadas em torno de `PRESETS` (`caliber_mm` e `handling_damage` ativos em `50%` das amostras).
  - **25% *outliers* fora da gama normal**: `T ∈ [-20, 45] °C`, `RH ∈ [0, 100]%`, `E ∈ [0, 20] ppm` e parâmetros iniciais alargados (`firmness ∈ [0, 150] N`, `brix ∈ [0, 40] °Bx`, `acidity ∈ [0, 10]%`).
- Amostra **3 regimes temporais**: `25%` armazenamento constante, `45%` cadeias alinhadas com a inferência (`H ∈ [1, 180]` dias variáveis seguidos de cauda constante até `horizon_days`) e `30%` cadeias multi-segmento completas (`2–8` segmentos).
- Gera `obfuscation/data/train.npz`, `obfuscation/data/val.npz` e [catalog.json](../artifacts/catalog.json).

### Etapa 2: Treino Multi-Tarefa (`train.py`)
- Seleciona automaticamente `cuda` → `mps` → `cpu`.
- Usa `AdamW` (`weight_decay = 1e-4`), `CosineAnnealingLR` e corte de gradiente (`1.0`).
- Interrompe se ocorrer perda não finita e guarda o melhor checkpoint em `obfuscation/artifacts/best_model.pt` e `train_metrics.json`.

### Etapa 3: Exportação ONNX (`export_onnx.py`)
- Exporta `LifecycleLSTM` para `obfuscation/artifacts/lifecycle_lstm.onnx` em **ONNX opset 17** com eixos dinâmicos `batch` e `seq_len` (forçando `dynamo=False` quando disponível em PyTorch 2.x para estabilidade de grafos LSTM dinâmicos).
- Valida o grafo com `onnx.checker.check_model`.
- Executa verificação de paridade numérica face ao `onnxruntime.InferenceSession` para `seq_len = 30` e `seq_len = 200`, exigindo `max_abs_diff < 1e-3`.
- Grava os metadados de exportação (`onnx_path`, `catalog_path`, `opset_version`, `max_abs_diff`) em `obfuscation/artifacts/export_manifest.json`.

### Etapa 4: Avaliação em 3 Níveis e Auditoria (`evaluate.py`)
- **Nível 1 (`val.npz`)**: Calcula MAE em `quality (%)`, `firmness (N)`, `brix`, `mold (%)`, `point_a (dias)` e `point_b (dias)`.
- **Nível 2 (`cenarios_excel/`)**: Compara o Professor ODE com o Estudante ONNX nos 92 ficheiros Excel em `cenarios_excel/`, gravando `obfuscation/artifacts/scenario_comparison.csv`.
- **Nível 3 (`cenarios_reais/`)**: Diretório opcional de validação com dados reais; detetado automaticamente se existir, ignorado de forma limpa caso contrário.
- **Auditoria Estática de Fugas de PI**: Analisa a AST de `obfuscation/common/` e `obfuscation/runtime/` bem como `catalog.json` (executável via `python -m obfuscation.pipeline audit`).

---

## 4. Fluxo de Recalibração

Sempre que forem adicionados frutos ou ajustados parâmetros cinéticos em `LC_model_v0_2_0.py`:
1. Re-executar `python -m obfuscation.pipeline all --preset full`.
2. Verificar `obfuscation/artifacts/eval_report.json` e `scenario_comparison.csv`.
3. Atualizar em produção apenas `lifecycle_lstm.onnx` (e `catalog.json` se a lista de frutos mudar).
