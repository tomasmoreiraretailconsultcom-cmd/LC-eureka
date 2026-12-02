**Português (PT)** | [English (EN)](./README.md)

# Ofuscação LSTM — Documentação Técnica

Documentação técnica do módulo autónomo de **Ofuscação por Rede Neuronal LSTM (Teacher–Student)** (`obfuscation/`), cobrindo destilação do modelo, exportação ONNX, execução em produção sem fugas de propriedade intelectual e fronteiras de segurança.

---

## Índice de Documentação

| Documento | Português | English | Âmbito |
| :--- | :--- | :--- | :--- |
| **01** | [Arquitetura de Ofuscação LSTM](./01-lstm-obfuscation-architecture.pt.md) | [LSTM Obfuscation Architecture](./01-lstm-obfuscation-architecture.md) | Destilação Teacher–Student, embeddings, backbone FiLM-LSTM, cabeças MLP genéricas de caixa-negra e função de perda privada |
| **02** | [Pipeline & Operações](./02-pipeline-and-operations.pt.md) | [Pipeline & Operations](./02-pipeline-and-operations.md) | Instalação, CLI `pipeline.py`, geração de dados, treino, exportação ONNX opset 17 e avaliação em 3 níveis |
| **03** | [Runtime API & Interface](./03-runtime-api-and-ui.pt.md) | [Runtime API & UI](./03-runtime-api-and-ui.md) | `LifecycleEngine`, endpoints FastAPI, esquemas JSON e UI Streamlit desacoplada |
| **04** | [Segurança & Modelo de Ameaças](./04-security-and-threat-model.pt.md) | [Security & Threat Model](./04-security-and-threat-model.md) | Fronteira privado vs. distribuído, modelo de ameaças, defesa em profundidade e auditoria AST de fugas de PI |

---

## Início Rápido

```bash
# Instalar dependências de treino + runtime
pip install -r obfuscation/requirements-train.txt

# Gerar trajetórias sintéticas, treinar FiLM-LSTM, exportar ONNX e avaliar
python -m obfuscation.pipeline all --preset quick

# Executar auditoria estática de fugas de PI nos módulos distribuídos
python -m obfuscation.pipeline audit

# Iniciar o microsserviço FastAPI de inferência
uvicorn obfuscation.runtime.api:app --host 127.0.0.1 --port 8182

# Iniciar a interface Streamlit desacoplada
streamlit run obfuscation/runtime/ui.py
```

---

## Visão Geral da Estrutura do Módulo

```text
obfuscation/
├── README.md                  # Guia rápido e fronteiras de segurança do módulo
├── requirements-train.txt     # Dependências de treino offline e exportação ONNX
├── requirements-runtime.txt   # Dependências leves de produção (sem PyTorch)
├── pipeline.py                # Orquestrador CLI unificado (generate/train/export/evaluate/audit)
├── common/                    # Esquemas sem fugas, IPMA autónoma, catálogo público e normalizadores
├── model/                     # Arquitetura PyTorch FiLM-Conditioned Multi-Head LSTM (privada)
├── teacher/                   # Wrapper ODE privado, gerador, treinador, exportador e avaliador
├── runtime/                   # Motor ONNX Runtime distribuível, API FastAPI e UI desacoplada
└── docs/                      # Documentação técnica bilingue (EN + PT)
```
