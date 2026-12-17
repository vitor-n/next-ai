# Automação de Comprovantes Financeiros

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![uv](https://img.shields.io/badge/uv-package%20manager-5B21B6?style=flat-square&logo=uv&logoColor=white)
![Ruff](https://img.shields.io/badge/Ruff-lint%20%26%20format-D7FF64?style=flat-square&logo=ruff&logoColor=black)
![Vertex AI](https://img.shields.io/badge/Vertex%20AI-gemini--3.5--flash--lite-4285F4?style=flat-square&logo=googlecloud&logoColor=white)

Pipeline para processar, buscar e rotear solicitações de comprovantes financeiros (CSV, Slack e e-mail) sob regras estritas de permissão, integridade e LGPD: decidindo entre `enviar`, `pedir_informacao` ou `escalar` para o time financeiro.

O problema foi modelado em **7 fases modulares** como um fluxo de **busca e filtragem por regras**: ingestão e indexação dos comprovantes (Fases 1–2), extração estruturada da consulta (Fase 3), recuperação e ranqueamento de candidatos (Fase 4), regras determinísticas de permissão, integridade e roteamento (Fases 5–6) e redação final da resposta (Fase 7).

A arquitetura segue o princípio da **parcimônia**: apenas a Fase 3 usa LLM (`gemini-3.5-flash-lite` via Vertex AI) para extrair um contrato fixo de entidades (fornecedor, valor/aproximação, data/período e escopo) a partir de texto livre. Como o roteamento segue um conjunto fixo e bem delimitado de regras, não há necessidade de *tool calling* — as demais fases são determinísticas, com persistência idempotente em SQLite (`data/processed/olx.db`) e travas *fail-closed* explicáveis e auditáveis.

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
| **`train` (200)** | `acao` 200/200; `arquivo` 130/130; `protocolo` 150/155 (`100/100` em `enviar`); `false enviar` = 0 |
| **`eval` (7.800)** | 3.894 `enviar` (49,92%); 1.952 `pedir_informacao` (25,03%); 1.954 `escalar` (25,05%); 0 vazamentos na trava LGPD |
| **Custo LLM** | A preço de tabela, 8.000 chamadas somam US$ 7,23 (R$ 41,73), ou ~US$ 0,90/mil pedidos (latência média 1,5 s) |

## Como executar

**Pré-requisitos:** Python 3.11+, [`uv`](https://docs.astral.sh/uv/) (recomendado pelo `uv.lock`; o `pyproject.toml` também é compatível com `venv` + `pip`, rodando os comandos abaixo com `python -m ...`) e projeto no Google Cloud com a API da **Vertex AI** habilitada (para a Fase 3).

**1. Dados brutos:** extraia a base original do case em `data/raw/` mantendo a estrutura abaixo (o banco `data/processed/olx.db` é criado automaticamente na Fase 1):

```text
data/raw/
├── centros_de_custo.xlsx   # abas de centros de custo, fornecedores e solicitantes
├── comprovantes/           # arquivos TXT, XML e Excel
├── pedidos/                # pedidos.csv, slack_export.json e emails/
└── treino/                 # respostas_treino.csv
```

**2. Dependências e autenticação (Vertex AI):**

```sh
uv sync
cp .env.example .env
# Preencha GOOGLE_CLOUD_PROJECT e GOOGLE_CLOUD_LOCATION=global no .env

# Autenticação local (ou defina GOOGLE_APPLICATION_CREDENTIALS para uma Service Account)
gcloud auth application-default login
```

**3. Execução do pipeline e validações:**

```sh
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

| Documento | O que cobre |
| :--- | :--- |
| [Arquitetura](docs/arquitetura.md) | 7 fases, esquema de `olx.db`, parcimônia e *human-in-the-loop* |
| [Qualidade de Dados](docs/qualidade_dados.md) | Funil de ingestão, anomalias, *fuzzy matching*, sensibilidade e auditoria no `eval` |
| [Registro de IA](docs/registro_ia.md) | IA em execução e desenvolvimento, prompts e decisões aceitas/rejeitadas |
| [Custos e Produção](docs/custos_producao.md) | Custo medido, projeções, horas por decisão e erros Tipo I vs. Tipo II |
