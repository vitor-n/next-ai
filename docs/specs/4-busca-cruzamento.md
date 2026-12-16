# Fase 4: Busca e Cruzamento Determinístico (`src/matching/`)

## 1. Objetivo e Fronteira
Cruzar `request_extractions` (Fase 3) com `receipts` e cadastros em `data/processed/olx.db`, persistindo candidatos ranqueados e enriquecidos em `request_matches`.
- **Faz:** resolve solicitante, identifica folha ou recupera fornecedores por similaridade lexical, aplica filtros escalonados de valor/data, consolida vias (`version`), anexa `cost_center_area` e `quality_flags`.
- **Não faz:** verificação de alçada/política (Fase 5), decisão final (Fase 6) ou redação (Fase 7).

## 2. Tabelas de Entrada (`data/processed/olx.db`)
- `requests` (`id_pedido`, `split`, `channel`, `timestamp`, `requester_email`, `requester_name`, `body`)
- `request_extractions` (`beneficiary_names`, `amount_cents`, `is_amount_approximate`, `exact_date`, `date_range_start`, `date_range_end`)
- `receipts` (`id`, `protocol`, `payment_date`, `amount_cents`, `cnpj`, `beneficiary_name`, `beneficiary_norm`, `cost_center`, `version`, `masked_account`, `source_file`, `quality_flags`)
- `cost_centers` / `requesters` / `train_labels` (validação de *recall* e calibração)

## 3. Módulos (`src/matching/`)
- `normalizer.py`: normalização determinística de texto alinhada à geração de `beneficiary_norm` e padronização de identificadores de solicitante.
- `requester_resolver.py`: resolução cadastral em `requesters` (chave primária por `email`, fallback por `name` normalizado), retornando `requester_id`, `area` e `requester_verified`.
- `supplier_matcher.py`: detecta solicitação de folha (`is_payroll_request`) ou executa *fuzzy matching* lexical (`rapidfuzz`) contra o vocabulário distinto de `beneficiary_norm`, filtrando por limiar de corte parametrizado via configuração (`settings.toml`) e calibrado no `train`.
- `candidate_scorer.py`:
  - **Suficiência:** sinaliza `has_minimum_criteria` (entidade/folha + discriminador de valor ou data), executando a recuperação mesmo em consultas subespecificadas para mensurar cardinalidade e ambiguidade.
  - **Valor:** correspondência exata quando `is_amount_approximate=False`; banda de tolerância relativa configurável (calibrada empiricamente sobre o `train`) quando `is_amount_approximate=True`.
  - **Data:** correspondência exata em `exact_date` com estratégia de relaxamento controlado (janela de compensação parametrizada quando houver alta confiança em beneficiário e valor) ou filtragem fechada no intervalo `date_range_start..date_range_end`.
  - **Vias e Metadados:** deduplicação lógica por `protocol` selecionando `MAX(version)`, contabilizando `total_vias` e sinalizando `has_via_conflict`; enriquecimento com `cost_center_area` e cálculo de `composite_score` ponderado.
- `schema.py` & `pipeline.py`: contratos Pydantic, parâmetros externalizados e CLI idempotente persistindo em `request_matches` (`id_pedido`, `split`, `requester_json`, `search_signals_json`, `candidate_count`, `candidates_json`).

## 4. Critérios de Aceite e Calibração (`train`)
- **Recall e Precisão de Cardinalidade (`train` / 5-Fold CV):**
  - **Casos `enviar`:** maximizar conjuntamente o *recall* do par `(protocol, source_file)` esperado **e** a precisão de unicidade (`candidate_count == 1`), evitando falsa ambiguidade (Regra 3).
  - **Casos `escalar`:** `candidate_count == 0` quando o motivo for ausência na base (Regra 5), e `candidate_count == 1` quando o comprovante existir mas exigir bloqueio de política/integridade (Regras 1 e 2).
  - **Casos `pedir_informacao`:** `candidate_count >= 2` nos cenários de ambiguidade real (Regra 3) ou ausência de critérios mínimos (Regra 6).
  - **Diagnóstico obrigatório:** relatório de distribuição de `candidate_count` (`0`, `1`, `>= 2`) estratificado por `acao` do gabarito.
- **Performance e Qualidade:** execução batch offline em poucos segundos sobre os 8.000 pedidos; `ruff`, `pyright` e `pytest` aprovados.
