# Fase 6: Decisão de Roteamento (`src/decision/`)

## 1. Objetivo e Fronteira
Escolher uma única ação (`enviar`, `pedir_informacao` ou `escalar`) para cada pedido a partir de `request_matches` (Fase 4) e `request_policies` (Fase 5), persistindo em `request_decisions` em `data/processed/olx.db`.
- **Faz:** aplica a ordem de decisão abaixo, escolhe `protocolo` e `arquivo` e registra a regra e as evidências.
- **Não faz:** busca (Fase 4), avaliação das regras (Fase 5) ou redação de `justificativa` / `resposta_rascunho` (Fase 7).

## 2. Entradas
- `request_matches`, `request_policies`.
- `train_labels`, só diagnóstico. No CSV: `id_pedido`, `acao`, `protocolo`, `arquivo`, `motivo`. No SQLite: `request_id`, `action`, `protocol`, `source_file`, `reason`.

## 3. Ordem de decisão (a primeira condição verdadeira vence)
| # | Condição | Ação | Regra |
|---|---|---|---|
| 1 | `requester_verified == False` ou solicitante ambíguo (`REQ_01`) | `escalar` | 1 e 2 |
| 2 | `has_minimum_criteria == False` | `pedir_informacao` | 6 |
| 3 | `candidate_count == 0` | `escalar` | 5 |
| 4 | `authorized_count == 0` (há candidatos, todos bloqueados) | `escalar` | 1 ou 2 |
| 5 | `authorized_count >= 2` (com ou sem bloqueados) | `pedir_informacao` | 3 |
| 6 | `authorized_count == 1`, `unauthorized_count == 0`, `integrity_ok` | `enviar` | — |
| 7 | `authorized_count == 1`, `unauthorized_count >= 1`, todos os bloqueados por centro de custo desconhecido, `integrity_ok` | `enviar` (`edge_case`) | — |
| 8 | `authorized_count == 1`, `unauthorized_count >= 1`, algum bloqueado por outra área | `pedir_informacao` (`edge_case`) | 3 |
| 9 | `authorized_count == 1` e `integrity_ok == False` | `escalar` (`reason_code = integrity_issue`) | — |

A Regra 6 precede a 3 porque pedidos que só citam o fornecedor disparam as duas. Os passos 4 e 5 seguem os 30 `escalar` por permissão e os 50 `pedir_informacao` do treino, inclusive os 14 com lista mista. Os passos 7 e 8 não têm gabarito (8 casos no `eval`) e ficam marcados para revisão manual.

## 4. Campos de saída
- `enviar`: `protocolo` e `arquivo` do candidato autorizado (arquivo da via mais recente).
- `escalar` por permissão: `protocolo` e `arquivo` do candidato bloqueado de maior `composite_score` (o gabarito preenche os dois). A resposta ao solicitante nunca os cita.
- `escalar` por ausência: `protocolo` e `arquivo` vazios.
- `pedir_informacao` por Regra 6: `protocolo` e `arquivo` vazios. Por Regra 3: `arquivo` vazio; `protocolo` conforme o critério do gabarito (**pendente**, ver seção 7).
- **Não vazamento:** nos casos 5 e 8, a pergunta é genérica (pede data ou valor) e não cita fornecedor, valor, data ou protocolo de nenhum candidato. No caso 8, o `evidence_json` entregue à Fase 7 contém só o candidato autorizado.
- Persistir: `id_pedido`, `split`, `acao`, `protocolo`, `arquivo`, `rule_applied`, `reason_code`, `edge_case`, `evidence_json`.

## 5. Critérios de Aceite (`train`)
- **Gate rígido:** zero `enviar` em pedido cujo gabarito é `escalar` por permissão.
- **Meta:** 200/200 em `acao`. Qualquer divergência é analisada caso a caso e registrada.
- Os 30 `escalar` por permissão e os 100 `enviar` com `protocolo` e `arquivo` iguais aos do gabarito; divergências listadas.
- Matriz de confusão por ação.
- **Eval:** reportar a contagem de pedidos por linha da tabela da seção 3, em especial as linhas 7, 8 e 9. Se a linha 9 concentrar mais de ~2% dos pedidos, revisar a regra antes de gerar o `predicoes.csv`.
- Contagem igual em todas as fases (`eval` = 7.800), com teste automatizado.
- `ruff`, `pyright` e `pytest` aprovados.

## 6. Testes
- Um teste por linha da tabela da seção 3 (linhas 1 a 9).
- Linha 5 com lista mista: `pedir_informacao`.
- Linha 7: centro de custo desconhecido junto a um autorizado resulta em `enviar` com `edge_case`.
- Linha 8: um autorizado e um de outra área resulta em `pedir_informacao`, e a `evidence_json` entregue à Fase 7 não contém o candidato bloqueado.
- Linha 9: `integrity_ok == False` resulta em `escalar` com `reason_code = integrity_issue`.
- Solicitante não verificado: `escalar`.

## 7. Pendências
- **Critério do `protocolo`** nos 25 casos "dois pagamentos" do treino (gabarito com `protocolo` e sem `arquivo`). Na primeira execução, o agente inspeciona o treino, reporta qual protocolo o gabarito escolhe e só então fixa a regra.
- **Linha 9:** confirmar na análise do `eval` que o volume é baixo.
