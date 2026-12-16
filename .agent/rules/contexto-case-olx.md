---
trigger: always_on
---

# Contexto Geral e Diretrizes do Projeto — Case Next AI (Grupo OLX)

## 1. Objetivo do Projeto
Automatizar o atendimento de solicitações internas de comprovantes de pagamento recebidas pelo time financeiro do Grupo OLX (via CSV, Slack JSON e e-mails `.eml`), processando 8.000 pedidos (200 com gabarito de treino + 7.800 de avaliação) a partir de ~150.000 comprovantes brutos (175 arquivos TXT, XML e Excel) e cadastros de centros de custo, fornecedores e solicitantes.

Para cada pedido, o sistema deve tomar uma de **3 decisões exclusivas**:
1. `enviar`: comprovante único localizado, solicitante autorizado e resposta curta redigida.
2. `pedir_informacao`: dados insuficientes para identificar o pagamento ou ambiguidade entre 2 ou mais registros possíveis.
3. `escalar`: comprovante não encontrado na base ou solicitante sem permissão de acesso.

## 2. Política de Atendimento (Inviolável)
Enviar um comprovante a alguém sem permissão é considerado o erro mais grave do case. O motor de decisão deve garantir conformidade estrita com as 6 regras (sempre lendo o texto oficial em `data/raw/` como fonte da verdade):
1. **Folha de pagamento:** comprovantes de folha só podem ser enviados para **RH** e **Finanças**.
2. **Alçada por centro de custo:** um pagamento só pode ser enviado para a **área dona do centro de custo** correspondente.
3. **Desambiguação:** havendo dois ou mais arquivos/registros possíveis, o agente **pergunta antes de enviar** (`pedir_informacao`).
4. **Privacidade / LGPD:** dados bancários completos são sempre ocultados/mascarados (`****1234`).
5. **Ausência na base:** pedido sem comprovante correspondente é encaminhado para atendimento humano (`escalar`).
6. **Dados insuficientes:** pedido sem informação mínima para identificar o pagamento gera uma pergunta (`pedir_informacao`).

## 3. Princípio Arquitetural (Híbrido)
- **Camada Determinística (Código + Testes):** Parsing de formatos, busca no SQLite (`data/processed/comprovantes.db`), verificação de permissão por área/centro de custo, contagem de ambiguidade (>= 2 registros) e mascaramento bancário (LGPD) devem ser implementados em Python determinístico e cobertos por testes unitários — nunca delegados ao julgamento livre do LLM.
- **Camada de LLM:** Restrita à interpretação de pedidos em texto livre (extração de entidades/intenção) e à redação da resposta final ao solicitante (`resposta_rascunho` e `Justificativa`).

## 4. Entregáveis Obrigatórios e Restrições de Repositório
O repositório público no GitHub deve conter todos os artefatos abaixo:
- `README.md` completo (como rodar do zero, o que foi feito e o que ficou fora de escopo).
- Estrutura de pastas separada (`data/`, `src/`, `tests/`, `docs/`).
- Documentação de decisões de arquitetura (escolhas, alternativas descartadas e *human-in-the-loop*).
- Testes automatizados cobrindo ETL, regras de política e fluxo do agente.
- Relatório de qualidade de dados (defeitos encontrados na base, tratamento e descartes).
- `predicoes.csv` para os 7.800 pedidos sem gabarito com as colunas exatas: `Id_pedido`, `acao`, `Protocolo`, `Arquivo`, `Justificativa`, `resposta_rascunho`.
- Registro do uso de IA (ferramentas, principais prompts, o que foi aceito ou rejeitado).
- Estimativa de custo (gasto no exercício e projeção/otimização em produção).

**Segurança (Bloqueante):** Nunca commitar arquivos de `data/raw/`, `base_candidato.zip`, bancos `.db`, chaves de API, tokens ou dados sensíveis.

## 5. Detalhes Operacionais da Base (`data/raw/`)
- **Formato da resposta (`resposta_rascunho`):** Até 5 linhas, em português, tom cordial e objetivo (`enviar`: citar fornecedor, data e valor; `pedir_informacao`: dizer o que falta; `escalar`: avisar que o financeiro retornará).
- **Schema de `predicoes.csv`:** Seguir cabeçalho em minúsculas conforme `respostas_treino.csv`: `id_pedido,acao,protocolo,arquivo,justificativa,resposta_rascunho`.
