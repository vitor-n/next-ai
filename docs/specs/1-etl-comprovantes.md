# Fase 1: Pipeline de ETL de Comprovantes

## Contexto
Ler os comprovantes brutos em `@data/raw` (XML, TXT e Excel, ~150.000 registros) e o cadastro `@data/raw/centros_de_custo.xlsx`, sanitizar anomalias e gravar em `data/processed/comprovantes.db` (SQLite).

## Passo 0 — Inspeção de Amostras Aleatórias e Validação (PARE AQUI)
Antes de escrever qualquer código ou regra de normalização, rode um script/comando Python para sortear e inspecionar **5 arquivos aleatórios de cada formato** em `@data/raw` (`seed=42`):

- **TXT (5 arquivos):** encoding detectado, total de linhas, 5 primeiras linhas e 2 últimas linhas (verificar cabeçalhos, separadores e rodapés).
- **XML (5 arquivos):** primeiros 35 nós/linhas de cada arquivo (mapear tags, atributos e subtags).
- **Excel (5 arquivos + `centros_de_custo.xlsx`):** nomes das abas, 6 primeiras linhas e 2 últimas linhas de cada aba.
- **Mapeamento de formatos reais:** listar os formatos/prefixos de `protocol`, faixa de anos das datas, formatos de `cost_center`, tipos de conta/boleto e colunas encontradas nas amostras.

**Regra de Governança:** Resuma os padrões encontrados e proponha a tabela de regras/exemplos de normalização. **Nenhuma regra de negócio ou corte deve ser inferida ou codificada sem minha validação prévia deste resumo.**

## Regras de Negócio e Contrato de Dados

- **DTO (`src/models.py` — `PaymentReceipt`, Pydantic v2):**
  - `protocol`
  - `payment_date`
  - `amount`
  - `cnpj`
  - `beneficiary_name`
  - `cost_center`
  - `version`
  - `masked_account`
  - `source_file`
  - `quality_flags` (`list[str]`)

- **SQLite (`comprovantes`):**
  - Carga idempotente (`DROP TABLE IF EXISTS` + `CREATE TABLE`), índices em `protocol`, `cnpj` e `payment_date`.
  - Substitui `amount` por `amount_cents INTEGER` e serializa `quality_flags` como JSON `TEXT`.

- **Descarte vs. Preservação:**
  - Descartar apenas linhas vazias, linhas de totalização e registros sem `protocol` recuperável (`discarded_by_reason`).
  - Qualquer outro campo inválido vira `None` + flag correspondente.

- **Deduplicação:** Por `protocol`, vence maior `version`; empate vence o primeiro lido (ordem alfabética de `source_file`, depois linha).

- **LGPD:** Mascarar conta bancária no `Adapter` (`****1234` ou `[BOLETO OMITIDO]`). Nunca persistir ou logar conta bruta.

---

### Normalizadores (Base inicial — sujeita à validação no Passo 0)

- **`protocol`**
  - **Regra:** Padronizar separação entre prefixo, ano e sequencial numérico (ex.: `PREFIXO-ANO-NUMERO`, idempotente), conforme padrões confirmados no Passo 0.
  - **Flags:** Nenhuma

- **`amount`**
  - **Regra:** `Decimal` (2 casas), sem `float`. Último separador (`.` ou `,`) é decimal; `.` só é decimal com 1–2 dígitos.
  - **Exemplos e Flags:**
    - `R$ 1.234,56` → `1234.56` (sem flag)
    - `-50,00` → `-50.00` (`negative_amount`)
    - `0,00` → `0.00` (`zero_amount`)

- **`payment_date`**
  - **Regra:** Converter formatos de data encontrados no Passo 0 (ISO, `DD-mmm-YYYY` pt-BR, `DD/MM/YYYY`, `DD/MM/YY`, `AAAAMMDD`, serial Excel `1899-12-30`). Datas inexistentes no calendário ou fora da faixa validada no Passo 0 retornam `None` + `invalid_date`.
  - **Exemplos e Flags:**
    - `15-mar-2026` → `2026-03-15` (sem flag)
    - `46100` → `2026-03-19` (sem flag)
    - `30/02/2026` → `None` (`invalid_date`)

- **`cnpj`**
  - **Regra:** Trocar `O` por `0`, manter apenas dígitos; `len != 14` sinaliza.
  - **Exemplos e Flags:**
    - `12.345.678/0001-9O` → `12345678000190` (sem flag)
    - `1234567800019` → `1234567800019` (`invalid_cnpj`)

- **`cost_center`**
  - **Regra:** Padronizar formato conforme padrão confirmado no Passo 0; se ausente, buscar no `supplier_cc_lookup` (`{cnpj_14_digitos: cc}`).
  - **Exemplos e Flags:**
    - `cc-abc-7` → `CC-ABC-07` (sem flag)
    - Ausente + match no lookup → valor do lookup (`cost_center_inferred`)
    - Ausente sem match → `None` (`missing_cost_center`)

- **`masked_account`**
  - **Regra:** Manter apenas os 4 últimos dígitos da conta ou aplicar marcador de boleto.
  - **Exemplos e Flags:**
    - `00012345-6` → `****3456` (sem flag)
    - `34191.79001...` → `[BOLETO OMITIDO]` (sem flag)

## Arquitetura (`src/`)

1. **`settings.toml` & `src/config.py` (Dynaconf):** `raw_dir`, `db_path`, `cost_centers_path`, `anomalies_log_path`.
2. **`src/etl/normalizer.py`:** Funções puras baseadas nas regras validadas após o Passo 0.
3. **`src/etl/adapters.py`:** Mapeia dicts brutos para `PaymentReceipt` (mascarando conta na borda).
4. **`src/etl/strategies/`:** `ParserStrategy` (`base.py`) + Factory por extensão:
   - **TXT:** Fallback `UTF-8` para `latin-1`/`cp1252` (`encoding_latin1`). Detecção e parsing dos layouts confirmados no Passo 0; arquivo inválido vai para `file_errors` sem parar o pipeline.
   - **XML:** Suportar estruturas de tags/atributos confirmadas no Passo 0.
   - **Excel:** Ler abas via Polars (`infer_schema_length=0`), pular abas auxiliares, localizar cabeçalho dinamicamente e ignorar rodapés de totalização.
5. **`src/etl/pipeline.py` & `scripts/run_etl.py`:** Consolida em Polars, deduplica, grava SQLite e salva `docs/anomalias_log.json` com chaves: `totals` (`read`, `written`, `discarded`, `deduplicated`), `flags_by_type`, `flags_by_format`, `discarded_by_reason` (`total_row`, `empty`, `no_protocol`) e `file_errors`.
6. **`tests/test_etl.py`:** Testes parametrizados das regras validadas + fixtures sintéticas por formato (sem ler `data/raw/` nos testes).

## Marcos de Execução (Um por vez — PARE e peça aprovação após cada etapa)

1. **Marco 0 — Inspeção e Validação das Regras:** Executar apenas o **Passo 0**, apresentar o resumo das amostras e **PARAR** aguardando minha aprovação explícita das regras antes de criar arquivos de código.
2. **Marco 1 — Fundação e Normalizadores:** `settings.toml`, `config.py`, `models.py`, `normalizer.py` e testes unitários (`pytest -k normalizer`).
3. **Marco 2 — Parsers e Adapter:** `adapters.py`, `strategies/*` e Factory na ordem **TXT → XML → Excel**, validando contagem de leitura em `@data/raw` e testes sintéticos após cada formato.
4. **Marco 3 — Pipeline, CLI e Aceite:** `pipeline.py`, `scripts/run_etl.py` e geração de `docs/anomalias_log.json`.

## Restrições e Critérios de Aceite
- **Escopo:** Não inferir regras não observadas nos dados nem avançar sem validação do Marco 0. Não implementar parser de pedidos, motor das 6 regras, agente LLM nem novas dependências sem perguntar. Funções curtas (~30 linhas).
- **Aceite final:** `pytest` verde; `read == written + discarded + deduplicated`; `COUNT(*) == COUNT(DISTINCT protocol)` no SQLite; `typeof(amount_cents) = 'integer'`; nenhuma sequência `> 4` dígitos de conta no banco ou no log.
