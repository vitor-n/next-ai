# Fase 3: Extração de Intenção e Entidades

## 1. Objetivo
Interpretar o texto livre (`requests.body`) e o contexto temporal (`requests.timestamp`) das solicitações usando um LLM com **Structured Outputs (Pydantic v2)**, convertendo linguagem natural em parâmetros normalizados de busca e persistindo o resultado em cache na tabela `request_extractions` do `data/processed/olx.db`.

## 2. Regras de Arquitetura e Segurança
- **Escopo estrito do LLM:** O modelo atua apenas como parser semântico (texto -> DTO estruturado). Ele não acessa SQLite, não aplica regras de negócio e não decide a ação final (`enviar` / `pedir_informacao` / `escalar`).
- **Privacidade (PII):** Enviar ao modelo exclusivamente `request_id`, `channel`, `timestamp` e `body`. Nunca enviar `requester_email`, `slack_id` ou dados bancários.
- **Cache Idempotente (FinOps):** Antes de chamar a API, consultar `request_extractions` para a dupla `(request_id, prompt_version, model_name)`. Se já existir registro válido, pular a chamada. Toda extração bem-sucedida deve ser comitada imediatamente no SQLite para permitir retomada segura (`resume`) em caso de falha ou interrupção.
- **Pós-validação Determinística:** Após receber o JSON do LLM, normalizar em Python:
  - `beneficiary_names`: `strip`, remoção de itens vazios e deduplicação preservando a ordem.
  - `exact_date`, `date_range_start`, `date_range_end`: validação estrita de data ISO válida (`YYYY-MM-DD`), convertendo valores inválidos para `None`.
  - `amount_cents`: conversão de valores `<= 0` para `None`.

## 3. Persistência no `olx.db`
Criar a tabela de cache sem alterar nem recriar as tabelas existentes:

```sql
CREATE TABLE IF NOT EXISTS request_extractions (
    request_id TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    model_name TEXT NOT NULL,
    extracted_json TEXT NOT NULL,
    tokens_in INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (request_id, prompt_version, model_name),
    FOREIGN KEY (request_id) REFERENCES requests(request_id)
);

CREATE INDEX IF NOT EXISTS idx_extractions_version
    ON request_extractions(prompt_version, model_name);
```

## 4. Contrato de Saída (`src/extraction/models.py`)
Implementar `ExtractedEntities` (Pydantic) com 7 campos objetivos (auditado nos 8.000 pedidos: nenhum pedido cita protocolo, CNPJ ou código de centro de custo no texto):
- `beneficiary_names`: `list[str]` — nomes ou razões sociais de fornecedores/favorecidos citados.
- `amount_cents`: `int | None` — valor monetário em centavos (`R$ 1.250,90` -> `125090`). `None` se ausente.
- `is_amount_approximate`: `bool` — `True` apenas se o texto indicar aproximação (`"uns"`, `"cerca de"`, `"aproximadamente"`, `"por volta de"`, `"~"`).
- `exact_date`: `str | None` — data específica (`YYYY-MM-DD`), resolvendo expressões relativas (`"ontem"`, `"sexta passada"`) usando `requests.timestamp`.
- `date_range_start`: `str | None` — início do período (`YYYY-MM-DD`) quando citado mês/quinzena/semana (ex.: `"março/2026"` -> `"2026-03-01"`).
- `date_range_end`: `str | None` — fim do período (`YYYY-MM-DD`) quando citado mês/quinzena/semana (ex.: `"março/2026"` -> `"2026-03-31"`).
- `is_out_of_scope`: `bool` — `True` apenas se a mensagem não tiver relação alguma com comprovante ou pagamento.

## 5. Prompt (`src/extraction/prompts/extract_entities_v1.xml`)
Prompt estruturado em XML dentro do pacote, carregado dinamicamente via `importlib.resources` a partir de `prompt_version` (`load_extraction_prompt(version)`):
- Instruções conservadoras (nunca inventar fornecedor, valor ou data; retornar `null` / `[]` quando ausente).
- Regra de cálculo de datas relativas a partir de `<timestamp>`.
- Exemplos *few-shot* cobrindo:
  1. Pedido com fornecedor acentuado + valor em formato BR (`R$ 14.126,56`) + data relativa (`"ontem"`).
  2. Pedido com valor aproximado (`"uns 2 mil reais"`) e intervalo mensal (`"em abril"`).
  3. Pedido vago sem identificadores (`"me manda aquele comprovante de novo"`) -> listas vazias e campos `null`.
  4. Mensagem fora de escopo (`is_out_of_scope = true`).

## 6. Escopo de Arquivos e Concorrência
- `pyproject.toml` / `settings.toml` / `.env`: garantir dependência `google-genai`, `google_cloud_location = "global"` e `gemini_model = "gemini-3.5-flash-lite"` em `settings.toml`, `GOOGLE_CLOUD_PROJECT` no `.env` (autenticação via Vertex AI ADC) e seção `[extraction]` com `provider = "vertexai"`, `model_name = "gemini-3.5-flash-lite"`, `prompt_version = "v1"`, `temperature = 0.0`, `max_concurrency = 8`, `timeout_seconds = 30`.
- `src/extraction/prompts/__init__.py` & `extract_entities_v1.xml`: loader via `importlib.resources` e template XML versionado.
- `src/extraction/models.py`: `ExtractedEntities`, `ExtractionRecord`, `ExtractionBatchSummary`.
- `src/extraction/repository.py`: conexão SQLite com `PRAGMA journal_mode=WAL` e `PRAGMA busy_timeout=5000`; criação idempotente de `request_extractions`; leitura de pendentes por split (`train` / `eval` / `all`) e gravação unitária segura contra concorrência com `commit` imediato.
- `src/extraction/client.py`: chamada assíncrona via `google-genai` (`response_mime_type="application/json"`, `response_schema=ExtractedEntities`, `thinking_budget=0`) com retry exponencial para `429`/`5xx` e contagem de `tokens_in`, `tokens_out` e `latency_ms`.
- `src/extraction/pipeline.py`: CLI `uv run python -m src.extraction.pipeline --split train` com `asyncio.Semaphore` e resumo final de tokens e latência.
- `tests/test_extraction.py`: testes unitários sem rede (mock do cliente LLM).

## 7. Critérios de Aceite
1. `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` e `uv run pytest` passando sem erros.
2. Testes em `tests/test_extraction.py` cobrindo carregamento do prompt via pacote (`importlib.resources`), pós-normalização determinística de favorecidos/datas/valores, inicialização Vertex AI via ADC, cache hit (`0` chamadas ao LLM na segunda execução), retomada parcial após falha e ausência de PII (`requester_email`, `slack_id`) no payload enviado ao modelo.
3. Execução piloto em `--split train` (200 registros) concluída e auditada antes de processar os 7.800 pedidos restantes.
