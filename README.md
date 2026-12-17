# Automação de Comprovantes Financeiros

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![uv](https://img.shields.io/badge/uv-package%20manager-DE5FE9?style=flat-square&logo=uv&logoColor=white)
![Ruff](https://img.shields.io/badge/Ruff-lint%20%26%20format-D7FF64?style=flat-square&logo=ruff&logoColor=black)
![Pyright](https://img.shields.io/badge/Pyright-0%20errors-3178C6?style=flat-square)
![Pytest](https://img.shields.io/badge/Pytest-175%20passed-0A9EDC?style=flat-square&logo=pytest&logoColor=white)
![Vertex AI](https://img.shields.io/badge/Vertex%20AI-gemini--3.5--flash--lite-4285F4?style=flat-square&logo=googlecloud&logoColor=white)

Pipeline para processar e rotear pedidos internos de comprovantes financeiros (CSV, Slack e e-mail) sobre 8.000 pedidos (200 de treino e 7.800 de avaliação) e 148.158 comprovantes, sob regras estritas de permissão e LGPD.

A arquitetura é híbrida e orientada por **parcimônia**: apenas a Fase 3 usa LLM (`gemini-3.5-flash-lite` via Vertex AI) para extrair um contrato fixo de entidades (fornecedor, valor/aproximação, data/período e escopo) a partir de texto livre. Como o roteamento segue um conjunto fixo e bem delimitado de regras, não há necessidade de *tool calling* — ETL, busca, política, decisão e redação são determinísticos, com persistência idempotente em SQLite (`data/processed/olx.db`) e travas *fail-closed* explicáveis e auditáveis.

## Arquitetura em alto nível

```mermaid
flowchart LR
    RAW[("data/raw")]
    subgraph DET1["Determinístico"]
        F1["Fase 1: ETL"]
        F2["Fase 2: Pedidos"]
    end
    subgraph LLM["LLM"]
        F3["Fase 3: Extração<br/>gemini-3.5-flash-lite"]
    end
    subgraph DET2["Determinístico"]
        F4["Fase 4: Busca"]
        F5["Fase 5: Política"]
        F6["Fase 6: Decisão"]
        F7["Fase 7: Redação e LGPD"]
    end
    DB[("olx.db")]
    OUT[/"results/predicoes.csv"/]
    HUM(["Fila do financeiro"])

    RAW --> F1 & F2 --> DB
    DB <--> F3
    DB --> F4 --> F5 --> F6 --> F7
    DET2 -.persiste.-> DB
    F7 --> OUT
    F7 -->|escalar / edge_case| HUM
```

## Principais resultados

| Dimensão | Resultado |
| :--- | :--- |
| **`train` (200)** | `acao` 200/200; `arquivo` 130/130; `protocolo` 150/155; `false enviar` = 0 |
| **`eval` (7.800)** | 3.894 `enviar` (49,92%); 1.952 `pedir_informacao` (25,03%); 1.954 `escalar` (25,05%); 0 violações de permissão/privacidade/LGPD |
| **Código** | `175` testes passando (`uv run pytest -q`); `ruff` e `pyright` com 0 erros |
| **Custo (Fase 3)** | R$ 0,00 na camada gratuita (US$ 7,23 / R$ 41,73 a tabela em 8.000 chamadas; latência média 1.502 ms) |

## Como executar

**Pré-requisitos:** Python 3.11+, [`uv`](https://docs.astral.sh/uv/) e projeto no Google Cloud com a API da **Vertex AI** habilitada (para a Fase 3).

**1. Dados brutos:** extraia os arquivos originais do case em `data/raw/` mantendo as subpastas configuradas em `settings.toml` (`comprovantes/`, `pedidos/` com `pedidos.csv`, `slack_export.json` e `emails/`, `treino/respostas_treino.csv`, além de `centros_de_custo.xlsx` e cadastros na raiz de `data/raw/`). O banco `data/processed/olx.db` é criado automaticamente na Fase 1.

**2. Dependências e autenticação (Vertex AI):**

```bash
uv sync
cp .env.example .env
# Preencha GOOGLE_CLOUD_PROJECT e GOOGLE_CLOUD_LOCATION=global no .env

# Autenticação local (ou defina GOOGLE_APPLICATION_CREDENTIALS para uma Service Account)
gcloud auth application-default login
```

**3. Execução do pipeline e validações:**

```bash
# Fases 1–2: ETL de comprovantes/cadastros e ingestão de pedidos (cria olx.db)
uv run python -m src.main
# Fase 3: extração estruturada via Vertex AI (com cache em olx.db)
uv run python -m src.extraction.pipeline --split all
# Fase 4: busca e cruzamento determinístico de candidatos
uv run python -m src.matching.pipeline --split all
# Fase 5: avaliação fail-closed de política e integridade
uv run python -m src.policy.pipeline --split all
# Fase 6: roteamento final e avaliação sobre o treino
uv run python -m src.decision.pipeline --split all --evaluate
# Fase 7: redação por templates, trava LGPD e exportação de results/predicoes.csv
uv run python -m src.response.pipeline --split all

# Testes, lint, formatação e tipagem
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

## Estrutura do repositório

```text
.
├── src/            # Pipeline em 7 fases (etl, requests, extraction, matching, policy, decision, response)
├── tests/          # Suíte com 175 testes
├── docs/           # Documentação técnica, specs das fases e anomalias_log.json
├── results/        # predicoes.csv (eval) e predicoes_train.csv (train)
├── settings.toml   # Configurações Dynaconf
└── .env.example    # Variáveis de ambiente (Vertex AI)
```

## O que foi implementado e o que ficou fora de escopo

**Implementado:**
- Pipeline modular em 7 fases com persistência idempotente em SQLite (`olx.db`).
- Extração estruturada via LLM na Fase 3 com cache em `request_extractions`.
- Regras determinísticas *fail-closed* de permissão, integridade e LGPD.
- Geração de `results/predicoes.csv` e `results/predicoes_train.csv`, coberta por 175 testes (`pytest`, `ruff`, `pyright`).

**Fora de escopo:**
- Deploy em nuvem e conectores em tempo real para Slack e e-mail (execução local).
- Interface gráfica ou painel operacional do financeiro.
- Orquestrador CLI único (`run-all`) e polimento de resposta por LLM na Fase 7 (`use_llm_polish = false`).
- Sanitização automática de assinaturas no `body` dos e-mails.

## Documentação completa

- [`docs/arquitetura.md`](docs/arquitetura.md) — desenho das 7 fases, esquema do `olx.db`, decisões técnicas e *human-in-the-loop*.
- [`docs/qualidade_dados.md`](docs/qualidade_dados.md) — funil de ingestão, defeitos, *fuzzy matching*, sensibilidade dos limiares, auditoria da fronteira no `eval` e LGPD.
- [`docs/registro_ia.md`](docs/registro_ia.md) — uso de IA em execução e no desenvolvimento, prompts, governança e decisões aceitas/rejeitadas.
- [`docs/custos_producao.md`](docs/custos_producao.md) — custo medido, projeções mensais, otimizações, impacto em horas por decisão e erros Tipo I vs. Tipo II.
