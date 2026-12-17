# Fase 5: Verificação das Regras de Política (`src/policy/`)

## 1. Objetivo e Fronteira
Avaliar de forma determinística os candidatos persistidos em `request_matches` (Fase 4) frente às 6 regras de `politica_atendimento.md`, persistindo um veredito estruturado e auditável em `request_policies` em `data/processed/olx.db`.
- **Faz:** avalia cada uma das 6 regras oficiais (folha `CC-RH-02`, área dona do centro de custo com fallback no padrão do fornecedor, ambiguidade entre pagamentos distintos, dados bancários, ausência de comprovante e informação mínima), mais checagens de integridade e de solicitante, gerando flags e evidências estruturadas.
- **Não faz:** busca/pontuação em `receipts` (Fase 4), escolha final de roteamento entre ações (Fase 6) ou redação de `justificativa` / `resposta_rascunho` (Fase 7).

## 2. Entradas (`data/processed/olx.db`)
- `request_matches` (`id_pedido`, `split`, `requester_json`, `search_signals_json`, `candidate_count`, `candidates_json`)
- `suppliers` / `cost_centers` (tabelas derivadas das abas `fornecedores` e `centros_de_custo` de `centros_de_custo.xlsx`). Usadas para resolver o centro de custo padrão do fornecedor quando o comprovante vier sem `cost_center` (Regra 2).
- `train_labels` (`id_pedido`, `acao`, `protocolo`, `arquivo`, `motivo`), apenas diagnóstico no `--split train`.

## 3. Módulos (`src/policy/`)
- `schema.py`: modelos Pydantic (`RuleStatus`, `RuleEvaluation`, `CandidateVerdict`, `PolicyVerdict`, `PolicyBatchSummary`).
- `rules.py`: funções puras e independentes:
  - **Autorização por candidato (`fail-closed`):** `authorized = False` com motivo registrado se `requester_verified == False`, `requester.area` for nula ou `cost_center` não puder ser resolvido nem pelo fallback em `suppliers`.
  - **Regra 1 (Folha, `CC-RH-02`):** acionada exclusivamente quando o `cost_center` efetivo do comprovante for `CC-RH-02` (`is_payroll = True`). Exige `requester.area` em `{"RH", "Finanças"}`, sem exigir que seja a área dona. Exceção à Regra 2 apenas para esses comprovantes.
  - **Regra 2 (Área dona do centro de custo):** vale para todo comprovante cujo `cost_center` efetivo não seja `CC-RH-02`. Resolve `cost_center` (fallback em `suppliers`) e exige `requester.area == cost_center_area`. Sem bypass para Finanças fora da folha.
  - **`is_payroll_request` (não concede permissão):** sinal complementar. Se o pedido mencionar folha e o candidato não for `CC-RH-02`, o candidato fica sujeito integralmente à Regra 2 e a divergência é registrada em `flags_json`. Nunca isenta uma regra.
  - **Regra 3 (Ambiguidade):** avaliada sobre `authorized_count` (recebido do `evaluator.py`); sinaliza quando `authorized_count >= 2` pagamentos distintos (mesmo `protocol` = mesmo pagamento, já consolidado na Fase 4 com a 2ª via prevalecendo). Expõe apenas candidatos autorizados (até 6) e marca `exposed_truncated` se exceder.
  - **Regra 4 (Dados bancários):** sinaliza qualquer candidato cujos campos de saída tragam conta completa ou código de barras. Garante apenas `masked_account` (últimos 4 dígitos) e `[BOLETO OMITIDO]`. O controle efetivo é a Fase 7 (ver seção 4).
  - **Regra 5 (Sem comprovante):** `candidate_count == 0` e `has_minimum_criteria == True`.
  - **Regra 6 (Informação mínima):** `has_minimum_criteria == False`.
  - **`REQ_01` (Solicitante):** `requester_verified == False` ou solicitante ambíguo.
  - **Integridade (`integrity_ok`):** `quality_flags` críticas e `has_via_conflict`, por candidato.
- `evaluator.py`: calcula `candidate_verdicts` (`authorized`, `motivo`, `is_payroll`, `integrity_ok`), agrega `authorized_count` e `unauthorized_count`, passa `authorized_count` à Regra 3 e executa todas as regras sem curto-circuito. A ordem de execução entre regras é irrelevante.
- `pipeline.py`: CLI idempotente (`--split train|eval|all --evaluate`) persistindo em `request_policies` (`id_pedido`, `split`, `candidate_verdicts_json`, `authorized_count`, `unauthorized_count`, `candidates_truncated`, `exposed_truncated`, `rules_json`, `flags_json`, `is_compliant`, `has_permission_violation`, `has_integrity_issue`, `created_at`).

## 4. Definições
- `has_permission_violation = unauthorized_count > 0`. A Fase 6 decide o tratamento de listas mistas.
- `candidates_truncated` refere-se à lista da Fase 4 (top K); se verdadeiro, `authorized_count` é limite inferior e isso é registrado. `exposed_truncated` refere-se ao corte de exibição da Regra 3.
- **Regra 4:** a política a define para a **resposta** ("na resposta, nunca mostre a conta completa; exiba no máximo os 4 últimos dígitos; omita o código de barras"). A Fase 5 só sinaliza; a verificação final é um teste automatizado de varredura sobre todas as saídas da Fase 7 (`predicoes.csv`).
- O time financeiro não é solicitante neste exercício, exceto na folha. Um solicitante de Finanças fora da folha segue a Regra 2 e é registrado em `flags_json` como caso atípico.

## 5. Critérios de Aceite
- **`train` (200 pedidos):** 100% com `rules_json` preenchido. Os 30 casos de `escalar` por permissão do gabarito (5 de folha, 25 de área) devem ter o candidato esperado (`protocolo`, `arquivo`) com `authorized = False`. Os 100 casos `enviar` devem ter o candidato esperado com `authorized = True` e `integrity_ok = True`.
- Zero bloqueios de permissão perdidos nas Regras 1 e 2 (inclusive com fallback por fornecedor).
- Falsos positivos de bloqueio reportados; tabela de resultados por regra.
- **Determinismo e qualidade:** 8.000 pedidos em poucos segundos offline; `ruff`, `pyright` (0 erros) e `pytest` aprovados.

## 6. Testes de segurança (`tests/test_policy.py`)
- Pedido de RH com a palavra "folha" sobre comprovante de outra área: sujeito à Regra 2.
- Finanças em `CC-RH-02`: autorizado. Finanças fora da folha: sem bypass.
- Folha pedida por área que não é RH nem Finanças: `authorized = False`.
- Mistura de candidatos autorizados e não autorizados: contagens corretas.
- Solicitante não verificado ou área nula: `authorized = False`.
- `cost_center` ausente, com e sem fallback em `suppliers`.
- Conta ou código de barras sem máscara: sinalizado pela Regra 4.
