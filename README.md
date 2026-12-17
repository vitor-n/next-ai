# Automação de Comprovantes Financeiros

Pipeline para processar e rotear pedidos internos de comprovantes financeiros (CSV, Slack e e-mail) sobre 8.000 pedidos (200 de treino e 7.800 de avaliação) e 148.158 comprovantes, sob regras estritas de permissão e LGPD.

A arquitetura é híbrida: apenas a Fase 3 usa LLM (`gemini-3.5-flash-lite` via Vertex AI) para extração estruturada de texto livre. ETL, busca, política, decisão e redação são determinísticos, com persistência idempotente em SQLite (`data/processed/olx.db`) e postura *fail-closed*.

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
| **Código** | `174` testes passando (`uv run pytest -q`); `ruff` e `pyright` com 0 erros |
| **Custo (Fase 3)** | R$ 0,00 na camada gratuita (US$ 7,23 / R$ 41,73 a tabela em 8.000 chamadas; latência média 1.502 ms) |

## Como executar

**Pré-requisitos:** Python 3.11+, `uv`, base bruta em `data/raw/` (não versionada) e credenciais GCP para a Fase 3.

```bash
# Dependências e ambiente (preencher GOOGLE_CLOUD_PROJECT e GOOGLE_CLOUD_LOCATION=global no .env)
uv sync
cp .env.example .env

# Fases 1–2 (src.main) e Fases 3–7 sobre data/processed/olx.db
uv run python -m src.main
uv run python -m src.extraction.pipeline --split all
uv run python -m src.matching.pipeline --split all
uv run python -m src.policy.pipeline --split all
uv run python -m src.decision.pipeline --split all --evaluate
uv run python -m src.response.pipeline --split all

# Testes, lint e tipagem
uv run pytest -q
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

## Estrutura do repositório

```text
.
├── src/            # Pipeline em 7 fases (etl, requests, extraction, matching, policy, decision, response)
├── tests/          # Suíte com 174 testes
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
- Geração de `results/predicoes.csv` e `results/predicoes_train.csv`, coberta por 174 testes (`pytest`, `ruff`, `pyright`).

**Fora de escopo:**
- Deploy em nuvem e conectores em tempo real para Slack e e-mail (execução local).
- Interface gráfica ou painel operacional do financeiro.
- Orquestrador CLI único (`run-all`) e polimento de resposta por LLM na Fase 7 (`use_llm_polish = false`).
- Sanitização automática de assinaturas no `body` dos e-mails.

## Documentação completa

- [`docs/arquitetura.md`](docs/arquitetura.md) — desenho das 7 fases, esquema do `olx.db`, decisões técnicas e *human-in-the-loop*.
- [`docs/qualidade_dados.md`](docs/qualidade_dados.md) — funil de ingestão, defeitos tratados/sinalizados/descartados e LGPD.
- [`docs/registro_ia.md`](docs/registro_ia.md) — uso de IA em execução e no desenvolvimento, prompts, governança e decisões aceitas/rejeitadas.
- [`docs/custos_producao.md`](docs/custos_producao.md) — custo medido, projeções mensais, otimizações e impacto na revisão humana.
