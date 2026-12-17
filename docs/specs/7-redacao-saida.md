# Fase 7: Redação e Saída (`src/response/`)

## 1. Objetivo e Fronteira
Gerar `justificativa` e `resposta_rascunho` para cada decisão de `request_decisions` (Fase 6) e exportar `predicoes.csv`.
- **Faz:** redação por template determinístico, validação de saída (privacidade e vazamento) e exportação.
- **Não faz:** alterar `acao`, `protocolo` ou `arquivo` (Fases 4 a 6).

## 2. Saída
- `results/predicoes.csv`: apenas os 7.800 pedidos do `eval`, colunas `id_pedido, acao, protocolo, arquivo, justificativa, resposta_rascunho` (minúsculas, como no README e no treino). Uma linha por pedido, sem duplicatas, `protocolo` e `arquivo` vazios quando não houver.
- `results/predicoes_train.csv`: os 200 do treino, para diagnóstico.
- `request_responses` no SQLite (`id_pedido`, `justificativa`, `resposta_rascunho`, `validation_flags`).

## 3. Redação
**`justificativa`** (uso interno): uma frase com a regra da política e a evidência, no estilo do `motivo` do gabarito. Cita número de regra conforme `politica_atendimento.md`. Para `escalar` por permissão, pode citar a área do solicitante e a área dona.

**`resposta_rascunho`** (vai ao solicitante): até 5 linhas, português, tom cordial e objetivo.
| Caso | Conteúdo |
|---|---|
| `enviar` | Cita fornecedor, data (dd/mm/aaaa) e valor (R$ 1.234,56) do pagamento, e informa o envio do comprovante. Sem conta, agência ou código de barras. |
| `pedir_informacao` (Regra 6) | Diz exatamente o que falta (data, valor ou ambos), conforme `search_signals`. |
| `pedir_informacao` (Regra 3) | Informa que há mais de um pagamento possível e pede data ou valor. **Genérica:** não cita protocolo, fornecedor, valor ou data de nenhum candidato. |
| `escalar` | Informa que o financeiro vai retornar. Nos casos de permissão (Regras 1 e 2) **não** revela que o comprovante existe, o centro de custo, a área dona ou o motivo do bloqueio. Nos casos de ausência (Regra 5) pode dizer que não foi localizado. |

## 4. LLM
Redação 100% por template por padrão. Polimento por LLM é opcional (flag desligada), só sobre `resposta_rascunho`, com a validação da seção 5 e fallback para o template. Se for usado, medir custo e registrar no relatório de IA.

## 5. Validação de saída (bloqueante)
Executada sobre todas as linhas antes da exportação; qualquer falha impede gerar o arquivo.
- Nenhuma ocorrência de conta, agência ou código de barras (padrões numéricos e `[BOLETO]`); no máximo os 4 últimos dígitos.
- `resposta_rascunho` ≤ 5 linhas, não vazia, em português.
- `pedir_informacao` por Regra 3 e `escalar` por permissão: a resposta não contém protocolo, nome de fornecedor, valor nem data de candidato.
- `enviar`: a resposta contém fornecedor, data e valor do candidato escolhido.
- Colunas, tipos e contagem (`eval` = 7.800, ids únicos).
- `protocolo` em `pedir_informacao` por Regra 3: formato definido na Fase 6 (autorizados, ordenados, ` | `, até 6 mais ` | ...`).

## 6. Critérios de Aceite
- Zero falhas na validação da seção 5 no treino e no `eval`.
- No treino, as respostas seguem o formato da política (revisão manual de uma amostra de 20 por ação).
- Teste de varredura automatizado sobre o `predicoes.csv` final (conta/código de barras e vazamento).
- `predicoes.csv` com 7.800 linhas e as colunas exatas.
- `ruff`, `pyright` e `pytest` aprovados.

## 7. Testes
- Um caso por tipo de resposta, 5 no total: `enviar`, `pedir_informacao` por Regra 6, `pedir_informacao` por Regra 3, `escalar` por permissão (Regras 1 e 2) e `escalar` por ausência (Regra 5), cada um com e sem dados bancários no candidato.
- Resposta de `escalar` por permissão não contém fornecedor, valor, data, centro de custo nem área dona.
- Regra 3 com lista mista: a resposta não cita nenhum candidato.
- Linha ≥ 6 de resposta é rejeitada pela validação.
