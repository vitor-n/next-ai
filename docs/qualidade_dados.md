# Relatório de Qualidade de Dados

> [README](../README.md) · [Arquitetura](arquitetura.md) · **Qualidade de Dados** · [Custos e Produção](custos_producao.md) · [Registro de IA](registro_ia.md)

Este relatório mapeia os defeitos encontrados na base, o tratamento aplicado, o perfil dos pedidos, a sensibilidade dos limiares e a auditoria de fronteira.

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

Contagens de flags abaixo referem-se aos registros gravados em `receipts` (`written_flags_by_reason` em `docs/anomalias_log.json`).

### 3.1 Descartes estruturais e deduplicação (Fase 1)
- **Linhas vazias (`163`), linhas de totalização (`48`) e XML malformado (`1`, fragmento truncado no EOF de `pagamentos_jul_71.xml`: `<Registro protocolo="PAG-`):** descartados nos parsers (`src/etl/parsers/`) porque não representam pagamentos; o descarte é isolado por registro sem interromper o arquivo.
- **Duplicatas / 2ª via por protocolo (`1.841`):** resolvidas em `_deduplicate_frame` (`src/etl/pipeline.py`), priorizando maior `version` (`500` casos) e desempatando por completude de campos e nome do arquivo (`1.341`), evitando falsa ambiguidade na busca.

### 3.2 Normalizações tratadas no ETL e na busca
- **Encoding Latin-1 (`7.908` flags em TXT):** decodificado com fallback Latin-1 para preservar acentuação e nomes de beneficiários.
- **Centro de custo inferido (`1.555` flags):** quando ausente no comprovante, inferido pelo CNPJ na tabela `suppliers` (`src/etl/normalizer.py`).
- **Ajustes textuais nos pedidos (Fase 4):** inversão `DD/MM` (`8` casos em `_reconcile_br_exact_date`), escala `"X,Y mil"` (`1` caso em `_reconcile_mil_amount_cents`) e remoção de sufixo societário (`4.637` matches com score 95 em `_strip_legal_suffix`), evitando falsos negativos sem rechamar o LLM.

### 3.3 Anomalias sinalizadas em `receipts` (*fail-closed* na Fase 5)
Em vez de descartar comprovantes com defeito de conteúdo, o ETL grava o registro com `quality_flags` e a Fase 5 (`evaluate_candidate_integrity` e `evaluate_candidate_verdict` em `src/policy/rules.py`) bloqueia o envio automático:

| Flag crítica | Qtd. | Tratamento e efeito prático |
| :--- | ---: | :--- |
| `invalid_cnpj` | 2.467 | Mantido com flag; bloqueia envio automático se o candidato for selecionado |
| `invalid_date` | 1.771 | Gravado com `payment_date` nulo; fica fora de filtros de data e bloqueia envio |
| `unknown_cost_center` / `missing_cost_center` | 1.463 / 36 | Tenta fallback em `suppliers` (`7` pedidos); sem CC válido, escala (`420` pedidos com `cost_center_unresolved`) |
| `invalid_amount` / `negative_amount` / `zero_amount` | 1.139 / 450 / 321 | Valor nulo ou ≤ 0 sinalizado; impede envio automático de comprovante corrompido |
| `missing_protocol` | 950 | Mantido sem protocolo (não descartado) para rastreabilidade; impede envio automático |
| `non_2026_year` | 461 | Data fora de 2026 (ex.: `2062-03-23`); sai do filtro de período e bloqueia envio |
| `truncated_fixed_width` / `truncated_beneficiary` / `truncated_xml_block` | 64 / 27 / 4 | Registro truncado sinalizado; bloqueia envio por integridade incompleta |

Sinalizar em vez de descartar preserva rastreabilidade: quando um pagamento existe na base mas está corrompido, o sistema sabe que houve defeito de integridade em vez de confundi-lo com ausência de pagamento.

### 3.4 Por que regras determinísticas bastam, impacto em produção e dados inéditos
- **Por que determinístico:** anomalias de formato, encoding, datas, valores e integridade são sintáticas e verificáveis por contrato. Código determinístico executa em segundos, a custo zero de API, com reprodutibilidade total e cobertura de testes unitários.
- **Impacto em produção:** cada flag crítica não saneada na origem (ERP/arquivos bancários) converte potenciais envios automáticos em escalonamentos para o financeiro, inflando a fila humana.
- **Dados novos e não vistos:** padrões inéditos de erro ou layout não geram risco de vazamento — caem no comportamento *fail-closed* (sinalizados no ETL ou sem candidato válido na busca, escalando para revisão) e são registrados em `docs/anomalias_log.json` para evolução incremental dos parsers.

## 4. Perfil dos pedidos e regras de busca (*fuzzy matching*)

**Inspeção dos pedidos (`requests`):** os 8.000 pedidos (`3.000` CSV, `3.000` Slack, `2.000` e-mail) têm comprimento concentrado (32 a 207 caracteres; mediana 100), **428 corpos exatamente idênticos** (7.572 únicos) e repetição de templates fixos com preenchimento de slots (saudação + fornecedor quase completo + data/valor, com typos pontuais como `Orbitl`; nos 2.000 e-mails, o mesmo miolo vem envolto em assunto e assinatura padrão). São claramente **dados sintéticos**.

**Regras de busca e *fuzzy matching* (`src/matching/supplier_matcher.py`):** a recuperação de `beneficiary_norm` opera em 4 camadas em cascata:
1. **Exata (`100`):** igualdade direta após normalização (minúsculas, sem acentos).
2. **Raiz sem sufixo societário (`95`):** remove `LTDA`, `ME`, `EPP`, `S.A.`, `EIRELI`, `S/S` no fim do nome.
3. **Fuzzy lexical (`>= 90`):** `rapidfuzz.fuzz.ratio` sobre a string inteira (limite de 20 candidatos), eficaz para typos pequenos quando o nome é quase completo.
4. **Fallback por subconjunto de tokens (`88`):** só roda se as 3 camadas anteriores não retornarem nada; exige que todos os tokens distintivos da consulta apareçam no beneficiário.

**Risco em pedidos humanos reais e abordagem recomendada:** o *fuzzy matching* atual **pode quebrar** se o solicitante informar apenas parte do nome ou um apelido/nome fantasia. Como `fuzz.ratio` compara a string inteira, um nome parcial cai abaixo de 90; o fallback por tokens mitiga nomes parciais exatos, mas falha se houver **nome parcial + typo** simultâneos, gera excesso de ambiguidade em termos curtos/genéricos (ex.: `"Costa"` → `pedir_informacao`) e retorna zero candidatos para **siglas/nomes fantasia** diferentes da razão social (ex.: `"AWS"` vs. `"Amazon Web Services..."` → `escalar`). Em pedidos reais (threads longas, encaminhamentos, múltiplos pedidos na mesma mensagem), a abordagem recomendada é manter o LLM na Fase 3 para segmentação/extração, adicionar tabela de *aliases*/nomes fantasia em `suppliers`, e combinar busca parcial (`token_set_ratio`/trigramas) com desempate por valor, data e CNPJ.

## 5. Impacto no treino (5 divergências de protocolo)

Em 5 pedidos de `pedir_informacao` no `train` (`PED-0622`, `PED-2555`, `PED-4179`, `PED-6136`, `PED-6330`), 1 protocolo esperado não apareceu na lista predita, sem alterar a ação final (**200/200** no `train`, **100/100** de protocolo em `enviar` e **30/30** em `escalar`):

- **Ausentes na base bruta e em `receipts`:** `PAG-2026-070713` (`PED-0622`), `PAG-2026-130957` (`PED-4179`) e `PAG-2026-134454` (`PED-6330`) não existem em `receipts` nem nos arquivos em `data/raw/comprovantes/` (nos dois primeiros há registro do mês/fornecedor gravado com `missing_protocol`).
- **Sinalizados por data defeituosa (filtrados na Fase 4):** `PAG-2026-039032` (`PED-2555`, `2062-03-23`, `non_2026_year`) e `PAG-2026-055161` (`PED-6136`, `payment_date` nulo, `invalid_date`) existem em `receipts`, mas ficaram fora do filtro de período na busca.

## 6. Análise de sensibilidade, fronteira e risco de *overfitting*

Os 5 limiares numéricos de `[matching]` (`settings.toml`) foram calibrados sobre os 200 pedidos de `train`, sem *holdout* rotulado separado. A distribuição de ações no `eval` (`49,92%` `enviar`, `25,03%` `pedir_informacao`, `25,05%` `escalar`) acompanha a do `train` (`50% / 25% / 25%`), o que indica consistência agregada, mas **não prova acerto fora da amostra**.

Para avaliar o risco de *overfitting* sem custo adicional de API, a busca/política/decisão (Fases 4–6) foi reexecutada em memória sobre o cache de `olx.db` variando cada limiar:

- **Faixa de confiança no `eval` (7.800 pedidos):** **89,56%** resolvem em caminho de alta confiança (`exact_100`: `6.080` / 77,95%; `payroll`: `487` / 6,24%; `stripped_suffix_95`: `419` / 5,37%) e **10,03%** (`782`) não têm candidato; apenas **0,41% (`32` pedidos)** caem na faixa cinzenta (`token_fallback_88`: `27`; `fuzzy_90_95`: `5`). Em produção com pedidos humanos, isso justifica um funil por confiança: manter o núcleo determinístico para alta confiança e restringir *fuzzy*/LLM à desambiguação nominal dessa pequena faixa ambígua (sempre mantendo política e permissão determinísticas).
- **Estabilidade dos limiares (platô largo):**

| Parâmetro (base) | Platô no `train` (`200/200`, `false enviar = 0`) | Variação no `eval` perto da base | Degradação nos extremos |
| :--- | :--- | :--- | :--- |
| `supplier_fuzzy_threshold` (`90.0`) | `85,0` a `95,0` | `88,0`: 8 (`0,10%`); `92,0`: 7 (`0,09%`); `95,0`: 9 (`0,12%`) | `80,0` (107 mudanças) e `98,0` (`train` `191/200`; 264 mudanças) |
| `approx_amount_tolerance_pct` (`0.12`) | `0,10` a `0,25` | `0,10`: 2 (`0,03%`); `0,15`: 2 (`0,03%`) | `0,05` (`train` `199/200`; 18 mudanças) |
| `date_relaxation_days` (`3`) | `0` a `10` | `0` (`0,00%`) em toda a faixa | Não dispara nesta base |
| `date_relaxation_min_beneficiary_score` (`90.0`) | `80,0` a `100,0` | `0` (`0,00%`) em toda a faixa | Não dispara nesta base |

A estabilidade em platôs largos mostra que os limiares não estão superajustados em um ponto frágil, mas a validação de acurácia em produção depende de um ***golden set* cego** rotulado pelo time financeiro.

- **Auditoria de invariantes e fronteira no `eval`:** checagem independente dos 7.800 pedidos em `results/predicoes.csv` contra `requests`, `receipts` e `cost_centers` encontrou **0 violações de permissão**, **0 divergências de protocolo/arquivo** em `enviar` e **0 omissões óbvias de valor/data** na extração da Fase 3. Na inspeção manual de **100% dos 40 casos de menor confiança** (`27` `token_fallback_88`, `5` `fuzzy_90_95` e `8` `edge_case`) e de 30 amostras aleatórias estratificadas (`10` por ação), todos os `27` `token_fallback` e `30` amostras aleatórias mostraram-se coerentes; apenas **2 casos** (`PED-1009` e `PED-1704`) tiveram falso match lexical (`Tufão` → `Tupã`), mas o bloqueio *fail-closed* manteve a ação correta (`escalar`). A única incerteza residual concentra-se nos **7 `edge_case`** (`0,09%` do `eval`) com 1 candidato autorizado e ≥1 de outra área (`mixed_single_authorized_other_area`).

## 7. Riscos e dados sinalizados no eval

No `eval`, **782 pedidos** tiveram `candidate_count = 0` após as guardas determinísticas (todos com critérios mínimos, escalados pela Regra 5) e **744** (além de 20 no `train`) atingiram o teto de 50 candidatos persistidos (`candidates_truncated = 1`, todos `pedir_informacao`). Os **8 `edge_case`** do `eval` estão detalhados em [arquitetura.md](arquitetura.md).

## 8. Privacidade e LGPD nos dados

Contas bancárias completas são mascaradas (`****1234`) e boletos substituídos por `[BOLETO OMITIDO]` no ETL, com validação bloqueante na Fase 7 (0 violações em 8.000 pedidos). Na Fase 3, metadados cadastrais são omitidos do payload, mas `body` nos 2.000 e-mails ainda carrega assinatura com nome fictício e área do solicitante.

---

> [README](../README.md) · [Arquitetura](arquitetura.md) · **Qualidade de Dados** · [Custos e Produção](custos_producao.md) · [Registro de IA](registro_ia.md)
