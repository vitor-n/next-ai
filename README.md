# Automação de Solicitações de Comprovantes Financeiros

Pipeline híbrido para ler, validar e responder pedidos de comprovantes de pagamento vindos de múltiplos canais (e-mail, Slack e CSV). O sistema combina extração estruturada via LLM **apenas na interpretação do texto livre** com **regras determinísticas** de busca, permissão, decisão e privacidade (LGPD).

## Visão geral do pipeline

```text
data/raw/ → Fase 1 (ETL) → Fase 2 (Pedidos) → Fase 3 (Extração LLM)
          → Fase 4 (Matching) → Fase 5 (Política) → Fase 6 (Decisão)
          → Fase 7 (Redação + Trava LGPD) → results/predicoes.csv
```

- **Banco central:** `data/processed/olx.db` (SQLite idempotente).
- **LLM usado:** `gemini-3.5-flash-lite` apenas na Fase 3 (`temperature=0.0`, sem envio de PII).
- **Saída principal:** `results/predicoes.csv` (7.800 pedidos de `eval`, 0 falhas de validação).

## Resultados principais

| Métrica | Treino (`200` pedidos) | Eval (`7.800` pedidos) |
| :--- | ---: | ---: |
| **Acurácia em `acao`** | `200/200` (100%) | — (sem gabarito) |
| **Envios indevidos (gate rígido)** | `0` | — |
| **Distribuição (`enviar` / `pedir_informacao` / `escalar`)** | 50,0% / 25,0% / 25,0% | 49,9% / 25,0% / 25,1% |
| **Falhas na trava de privacidade (LGPD)** | `0` | `0` |
| **Testes automatizados** | `174 passed` | `ruff` e `pyright` zerados |

## Estrutura de pastas

```text
data/
  raw/            # Base bruta: comprovantes/, pedidos/, centros_de_custo.xlsx, treino/ (não versionados)
  processed/      # Banco SQLite olx.db
src/
  etl/            # Fase 1: leitura multi-formato e deduplicação
  requests/       # Fase 2: ingestão e normalização de pedidos (CSV, Slack e .eml)
  extraction/     # Fase 3: extração estruturada via LLM (com cache)
  matching/       # Fase 4: busca de comprovantes e guardas determinísticas
  policy/         # Fase 5: regras de negócio, permissão e integridade
  decision/       # Fase 6: roteamento final (enviar / pedir_informacao / escalar)
  response/       # Fase 7: templates, trava LGPD e exportação dos CSVs
tests/            # Testes unitários e de integração (sem depender de data/raw/)
docs/             # Documentação de apoio e specs técnicas
results/          # predicoes.csv (eval) e predicoes_train.csv (diagnóstico)
```

## Como rodar do zero

**Pré-requisitos:** Python 3.11+, [`uv`](https://docs.astral.sh/uv/), base bruta extraída em `data/raw/` (`comprovantes/`, `pedidos/`, `centros_de_custo.xlsx` e `treino/`) e credenciais GCP/Vertex AI com `GOOGLE_CLOUD_PROJECT` definido no `.env` para a Fase 3.

```bash
# 1. Instalar dependências
uv sync

# 2. Executar as fases em ordem
uv run python -m src.main                                      # Fases 1 e 2: ETL de comprovantes, cadastros e pedidos
uv run python -m src.extraction.pipeline --split all           # Fase 3: Extração LLM
uv run python -m src.matching.pipeline --split all             # Fase 4: Matching
uv run python -m src.policy.pipeline --split all               # Fase 5: Política
uv run python -m src.decision.pipeline --split all --evaluate  # Fase 6: Decisão
uv run python -m src.response.pipeline --split all             # Fase 7: Redação e CSV

# 3. Validar qualidade e testes
uv run ruff check .
uv run pyright
uv run pytest
```

## O que ficou fora de escopo

- Envio automático real de e-mails ou mensagens no Slack (apenas geração de `resposta_rascunho`).
- Polimento de texto por LLM na Fase 7 (mantido desligado: `use_llm_polish = false`).
- Painel/interface visual para revisão humana da fila de escalonamento (apenas saída estruturada em CSV/SQLite).

## Documentação complementar

- [Decisões de arquitetura](docs/arquitetura.md)
- [Qualidade de dados](docs/qualidade_dados.md)
- [Registro do uso de IA](docs/registro_ia.md)
- [Estimativa de custos e produção](docs/custos_producao.md)
