**Português (PT)** | [English (EN)](./04-security-and-threat-model.md)

# 04 — Arquitetura de Segurança, Modelo de Ameaças e Auditoria de PI

## 1. Matriz de Ativos: Privado vs. Distribuído

O isolamento rigoroso entre o treino offline e o runtime distribuído é a invariante de segurança central do pacote `obfuscation/`:

| Ativo / Caminho | Classificação | Conteúdo | Distribuído em Produção? |
| :--- | :---: | :--- | :---: |
| [LC_model_v0_2_0.py](../../LC_model_v0_2_0.py) | **PI Privada** | Equações ODE, `PRESETS`, `STAKEHOLDER_CONFIG_BY_GROUP`, `PACKAGING_FACTORS` | **Não** |
| `obfuscation/teacher/` | **PI Privada** | Wrapper ODE, gerador sintético, treinador, exportador, avaliador | **Não** |
| `obfuscation/model/` | **Privado** | Definição PyTorch de `LifecycleLSTM` | **Não** |
| `obfuscation/data/*.npz`, `*.pt` | **Privado** | Trajetórias ODE geradas e checkpoints PyTorch | **Não** |
| `obfuscation/common/` | **Distribuível** | Esquemas, imputação IPMA autónoma, normalizadores afins | **Sim** |
| `obfuscation/runtime/` | **Distribuível** | `LifecycleEngine`, API FastAPI, UI Streamlit desacoplada | **Sim** |
| [catalog.json](../artifacts/catalog.json) | **Distribuível** | Apenas IDs, rótulos e valores por omissão genéricos da UI | **Sim** |
| `lifecycle_lstm.onnx` | **Distribuível** | Grafo computacional ONNX compilado e pesos neuronais treinados | **Sim** |

---

## 2. Modelo de Ameaças Honesto

### O Que a Destilação LSTM + ONNX Protege Eficazmente
- **Inspeção white-box do código**: Ler `obfuscation/runtime/` ou `obfuscation/common/` revela zero constantes de Arrhenius, zero equações VPD/Magnus-Tetens/Hill, zero `PRESETS` e zero limiares comerciais por stakeholder.
- **Extração de parâmetros**: Os parâmetros cinéticos ficam distribuídos por ~1,3M+ pesos entrelaçados (LSTM, MLP, embeddings); recuperar fórmulas fechadas (`Ea_J`, `SL_ref`, `CI_zone_min/max`) a partir de matrizes ONNX é computacionalmente intratável, e as MLPs uniformes (`seq_head`/`milestone_head`) não expõem quaisquer operadores físicos (`CumSum`, `Softplus`, `Exp`) no grafo.

### O Que a Ofuscação Neuronal Isolada NÃO Impede
- **Sondagem black-box via API**: Um utilizador ou atacante com consultas ilimitadas ao `/forecast` consegue observar curvas entrada–saída (risco de extração de modelo substituto).
- **Reutilização local do binário**: Quem tiver acesso direto ao ficheiro `lifecycle_lstm.onnx` pode executar inferência localmente via ONNX Runtime, embora sem compreender a física subjacente.

---

## 3. Recomendações de Defesa em Profundidade

1. **Privilegiar Inferência no Servidor**:
   - Alojar `obfuscation/runtime/api.py` atrás de um gateway autenticado e executar `obfuscation/runtime/ui.py` com `LC_API_URL` — o cliente nunca recebe sequer o ficheiro `.onnx`.
2. **Aplicar Rate Limiting e Quotas**:
   - Limitar pedidos `/forecast` por `client_id` / chave de API e monitorizar varrimentos sistemáticos de parâmetros.
3. **Para Empacotamento Local / Envio a Parceiros**:
   - Nunca incluir `.git/`, `LC_model_v0_2_0.py`, `ui.py`, `obfuscation/teacher/`, `obfuscation/model/`, `obfuscation/data/` nem checkpoints `.pt`.
   - Opcionalmente compilar `obfuscation/common/` e `obfuscation/runtime/engine.py` com Cython ou Nuitka se distribuir para máquinas não confiáveis.

---

## 4. Auditoria Automática AST de Fugas de PI

[evaluate.py](../teacher/evaluate.py) implementa `run_ip_leak_audit`, executável a qualquer momento:
```bash
python -m obfuscation.pipeline audit
```

A auditoria realiza duas verificações determinísticas:
1. **Análise AST de Imports**: Percorre todos os ficheiros `.py` em `obfuscation/common/` e `obfuscation/runtime/` e falha se detetar qualquer `import` ou `from ... import` de `LC_model_v0_2_0`, `obfuscation.teacher`, `obfuscation.model` ou `torch`.
2. **Análise de Chaves do Catálogo**: Inspeciona recursivamente `catalog.json` contra `FORBIDDEN_CATALOG_KEYS` (`Ea_J`, `k_firm_ref`, `SL_ref`, `CI_thr`, `CI_zone_min`, `min_quality`, `mold_limit`, `touch_sensitivity`, `PACKAGING_FACTORS`, `brix_min`, `brix_max`, `firmness_min`, etc.), falhando imediatamente se qualquer constante ou limiar vazar para o catálogo público.
