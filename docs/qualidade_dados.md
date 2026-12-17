# Relatório de Qualidade de Dados

Este relatório mapeia os defeitos encontrados na base, o tratamento aplicado e o impacto nas decisões. Decisões de arquitetura e uso de IA estão em [arquitetura.md](arquitetura.md) e [registro_ia.md](registro_ia.md).

## 1. Resumo

Na Fase 1, foram lidos **150.211** registros brutos em 175 arquivos (TXT, XML e Excel), dos quais **149.999** passaram na validação estrutural, **212** foram descartados no ETL e **1.841** foram deduplicados por protocolo, resultando em **148.158** comprovantes gravados em `data/processed/olx.db`. Na Fase 2, foram carregados **8.000** pedidos (200 `train`, 7.800 `eval`) e os cadastros oficiais sem descartes.

## 2. Funil de ingestão (Fases 1 e 2)

Origem: `docs/anomalias_log.json` e contagem direta nas tabelas de `data/processed/olx.db`.

| Etapa / Tabela | Lidos | Válidos | Descartados | Deduplicados | Gravados |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Comprovantes TXT (50 arq.) | 50.113 | 49.999 | 114 | 773 | 49.226 |
| Comprovantes XML (100 arq.) | 49.993 | 49.992 | 1 | 719 | 49.273 |
| Comprovantes Excel (25 arq.) | 50.105 | 50.008 | 97 | 349 | 49.659 |
| **Total `receipts`** | **150.211** | **149.999** | **212** | **1.841** | **148.158** |
| `requests` (`train` / `eval`) | 8.000 (200 / 7.800) | 8.000 | 0 | 0 | 8.000 |
| Cadastros (`cost_centers` / `requesters` / `suppliers` / `train_labels`) | 2.083 | 2.083 | 0 | 0 | 54 / 24 / 1.805 / 200 |

## 3. Defeitos encontrados e tratamento

| Defeito | Quantidade | Impacto | Ação | Onde no código |
| :--- | ---: | :--- | :--- | :--- |
| Linhas vazias (`empty`), totais (`total_row`) e XML malformado (`malformed_row`) | 212 (163 / 48 / 1) | Ruído estrutural sem pagamento | Descartado | `src/etl/parsers/` |
| Duplicatas / 2ª via por protocolo (500 maior `version`; 1.341 empates por completude e arquivo) | 1.841 | Falsa ambiguidade se mantidas | Tratado | `_deduplicate_frame` (`src/etl/pipeline.py`) |
| Encoding Latin-1 (`7.908`) e CC inferido (`1.555`) | 9.463 flags | Acentuação ou CC faltante | Tratado | `src/etl/parsers/`, `src/etl/normalizer.py` |
| Campos inválidos em `receipts`: CNPJ (`2.467`), data (`1.771`), valor (`1.139`), protocolo ausente (`950`), ano ≠ 2026 (`461`), valor ≤ 0 (`771`), truncados (`95`) | 7.654 flags | Bloqueia envio automático se crítico | Sinalizado | `quality_flags` (`src/etl/normalizer.py`), `evaluate_candidate_integrity` (`src/policy/rules.py`) |
| Texto de pedidos: inversão `DD/MM` (`8`), escala `"X,Y mil"` (`1`) e sufixo societário (`4.637` matches score 95) | 4.646 ajustes | Evita falso negativo na busca | Tratado | `_reconcile_br_exact_date`, `_reconcile_mil_amount_cents` (`src/matching/candidate_scorer.py`), `_strip_legal_suffix` (`src/matching/supplier_matcher.py`) |
| CC desconhecido (`1.463`) ou ausente (`36`) em `receipts`; `420` pedidos com `cost_center_unresolved` (`7` com fallback em `suppliers`) | 1.499 flags | Impede validar alçada; regra *fail-closed* escala | Sinalizado | `resolve_effective_cost_center`, `evaluate_candidate_verdict` (`src/policy/rules.py`) |

## 4. Impacto no treino (5 divergências de protocolo)

Em 5 pedidos de `pedir_informacao` no `train` (`PED-0622`, `PED-2555`, `PED-4179`, `PED-6136`, `PED-6330`), 1 protocolo esperado não apareceu na lista predita, sem alterar a ação final (**200/200** no `train`):

- **Ausentes na base bruta e em `receipts`:** `PAG-2026-070713` (`PED-0622`), `PAG-2026-130957` (`PED-4179`) e `PAG-2026-134454` (`PED-6330`) não existem em `receipts` nem nos arquivos em `data/raw/comprovantes/` (nos dois primeiros há registro do mês/fornecedor gravado com `missing_protocol`).
- **Sinalizados por data defeituosa (filtrados na Fase 4):** `PAG-2026-039032` (`PED-2555`, `2062-03-23`, `non_2026_year`) e `PAG-2026-055161` (`PED-6136`, `payment_date` nulo, `invalid_date`) existem em `receipts` (não foram descartados no ETL), mas ficaram fora do filtro de período na busca.

## 5. Riscos e dados sinalizados no eval

No `eval`, **782 pedidos** tiveram `candidate_count = 0` após as guardas determinísticas (todos com critérios mínimos, escalados pela Regra 5) e **744** (além de 20 no `train`) atingiram o teto de 50 candidatos persistidos (`candidates_truncated = 1`, todos `pedir_informacao`). Os **8 `edge_case`** do `eval` estão detalhados em [arquitetura.md](arquitetura.md).

## 6. Privacidade e LGPD nos dados

Contas bancárias completas são mascaradas (`****1234`) e boletos substituídos por `[BOLETO OMITIDO]` no ETL, com validação bloqueante na Fase 7 (0 violações em 8.000 pedidos). Na Fase 3, metadados cadastrais são omitidos do payload, mas `body` nos 2.000 e-mails ainda carrega assinatura com nome fictício e área do solicitante.
