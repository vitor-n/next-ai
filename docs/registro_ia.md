# Registro do Uso de IA

> [README](../README.md) · [Arquitetura](arquitetura.md) · [Qualidade de Dados](qualidade_dados.md) · [Custos e Produção](custos_producao.md) · **Registro de IA**

Este documento detalha onde a IA atua no pipeline, como foi utilizada no desenvolvimento (ferramentas, specs, regras, iterações e prompts) e o que foi aceito ou rejeitado.

## 1. Resumo

Em execução, a IA atua **apenas na Fase 3** (`gemini-3.5-flash-lite` via Vertex AI) para extrair entidades de pedidos em texto livre; todas as demais fases são determinísticas. No desenvolvimento, a IA operou em **duas camadas**: um modelo separado para refinar ideias, estruturar especificações e revisar prompts, e o agente **Antigravity CLI (`agy`)** para implementação, testes e auditoria técnica, sempre sob governança de specs, regras de repositório e revisão humana em Pull Requests.

As principais decisões de arquitetura (modelagem em 7 fases como problema de busca, parcimônia restringindo o LLM à Fase 3 sem *tool calling* e postura *fail-closed*) foram decisões humanas, discutidas e refinadas com apoio da IA. A IA acelerou a exploração inicial da base, a detecção de anomalias na Fase 1, a implementação modular e as auditorias, com cada saída verificada contra o banco, testes e código antes da aprovação humana nos PRs.

## 2. IA em execução vs. código determinístico

| Etapa | Usa IA? | Detalhes / Configuração |
| :--- | :---: | :--- |
| Fases 1 e 2 (ETL e pedidos) | Não | Parsers e normalizadores determinísticos em Python/Polars |
| **Fase 3 (Extração)** | **Sim** | `gemini-3.5-flash-lite` (`global`, `temperature=0.0`, `thinking_budget=0`) |
| Fases 4 a 6 (Busca, política e decisão) | Não | Regras determinísticas e *fail-closed* |
| Fase 7 (Redação e trava LGPD) | Não | Templates fixos (`use_llm_polish = false`) e validação regex |

- **Payload e cache:** o payload da Fase 3 omite metadados cadastrais (nome, e-mail, Slack ID e área), mas `body` nos 2.000 e-mails ainda carrega assinatura com nome fictício e área. As extrações ficam em cache em `request_extractions` no `olx.db` por `(request_id, prompt_version, model_name)`.

## 3. Como a IA foi usada no desenvolvimento

- **Meta-prompting com segundo modelo:** antes de acionar o agente de código, outro LLM foi usado para discutir arquitetura, desenhar especificações e refinar os prompts enviados ao `agy` — separando quem planeja e critica de quem implementa.
- **Desenvolvimento orientado a especificações (*spec-driven development*, `docs/specs/`):** cada fase recebeu uma spec própria (`1-etl-comprovantes.md` a `7-redacao-saida.md`) definindo **Objetivo e Fronteira** (o que a fase faz e o que é proibido misturar), schema esperado em `olx.db` e critérios de validação. Isso impediu o agente de acoplar regra de política dentro da busca ou lógica de roteamento dentro do avaliador de política.
- **Regras persistentes (`.agent/rules/`):** três arquivos carregados automaticamente em toda sessão do `agy`:
  - `contexto-case-olx.md`: fixa as 6 regras invioláveis da política, a separação determinístico vs. LLM e o bloqueio de commit de `data/raw/`, `.db` e segredos.
  - `git-workflow.md`: proíbe commits na `main`, exige branch por entrega, Conventional Commits em português e aprovação humana nos Pull Requests.
  - `python-standards.md`: impõe Polars, Pydantic, Dynaconf (`settings.toml`), nomes de código em inglês, documentação em português e passagem obrigatória em `ruff check`, `ruff format` e `pyright`.
- **Ambiente e plano:** Google AI Pro (assinatura fixa) para o desenvolvimento e camada gratuita do GCP para a Fase 3 (ver [custos_producao.md](custos_producao.md)).

## 4. Ciclo de iteração e principais prompts

O desenvolvimento seguiu um ciclo repetível por fase com revisão humana em cada Pull Request: `gerar/refinar spec e prompt -> implementar no agy -> validar saída e guiar (aceitar/rejeitar ajustes) -> rodar ruff, pyright e pytest -> abrir PR -> revisar e dar merge`.

Principais prompts e iterações registradas nos logs do `agy`:

1. **Extração em execução (`src/extraction/prompts/extract_entities_v1.xml`):** instrui o modelo a retornar JSON estruturado (Pydantic) com fornecedor, valor, data e escopo apenas com fatos explícitos no texto, sem inferir dados ausentes.
2. **Execução com checkpoints humanos (Fases 1 e 2):** na Fase 1, o prompt determinou executar o Marco 0 e **parar para validação humana** antes de avançar. A inspeção dos descartes levou ao PR #3 (recuperação de registros sem protocolo/truncados com desempate por completude) e ao PR #4 (padronização do schema de `olx.db` em inglês).
3. **Implementação isolada por fronteira (Fases 3 a 7):** cada sessão recebeu a spec da fase exigindo inspeção prévia do schema real em `olx.db` e proibindo invadir a fase seguinte (ex.: Fase 4 sem bloqueio de política; Fase 5 sem roteamento final).
4. **Correções determinísticas pós-erro (PR #10):** ao revisar falhas da Fase 4 no `train`, novos prompts focados em correção pontual implementaram `_reconcile_br_exact_date`, `_reconcile_mil_amount_cents` e `_strip_legal_suffix`, reprocessando Fases 4–7 sobre o cache sem custo adicional de API.
5. **Auditoria técnica simulando banca:** após fechar o pipeline, uma sessão dedicada pediu ao agente para atuar como avaliador sênior e conferir aderência ao case apenas com evidências no código, testes, logs e CSVs.
6. **Documentação verificada:** os prompts de `README.md`, `arquitetura.md`, `custos_producao.md` e `qualidade_dados.md` foram refinados com limites de palavras, estrutura fixa e exigência de confirmar cada número e diagrama no banco e no código antes de escrever.

## 5. O que foi aceito e o que foi rejeitado

| Sugestão / abordagem | Decisão | Motivo objetivo |
| :--- | :---: | :--- |
| *Meta-prompting* (segundo modelo para planejar/refinar) separado da execução (`agy`) | **Aceito** | Reduziu retrabalho e manteve fronteiras claras entre as 7 fases |
| Specs por fase (`docs/specs/`) e regras fixas (`.agent/rules/`) | **Aceito** | Manteve padrão de código, tipagem, testes e isolamento de responsabilidade |
| LLM restrito à Fase 3 com cache idempotente em `request_extractions` | **Aceito** | Isola incerteza no texto livre e evita custo em reprocessamentos |
| Auditoria técnica independente antes da entrega final | **Aceito** | Detectou divergências em diagramas, schema e justificativas de dados |
| Incorporar diagramas Mermaid corrigidos diretamente em `arquitetura.md` | **Aceito** | Removeu link externo e corrigiu divergências de `olx.db` e do ramo de integridade |
| Agente com *tool calling* ou LLM decidindo permissão/ação | **Rejeitado** | Risco inaceitável frente ao pior erro do case (enviar sem permissão) |
| Polimento de resposta por LLM na Fase 7 (`use_llm_polish = false`) | **Rejeitado** | Templates determinísticos garantem tom, limite de 5 linhas e trava LGPD a custo zero |
| Rechamar LLM para corrigir `DD/MM`, `"X,Y mil"` e sufixo societário | **Rejeitado** | Guardas determinísticas em `src/matching/` corrigem sem custo e protegem lotes futuros |
| Aceitar números ou classificações de referência sem checar o banco | **Rejeitado** | Auditoria mostrou que `non_2026_year` e `invalid_date` são sinalizados no ETL (não descartados) |
| Detalhar tratamento por anomalia, limites do *fuzzy matching* e impacto em horas/erros Tipo I vs. II | **Aceito** | Explicita limites de generalização da base sintética e o trade-off risco vs. esforço humano da postura *fail-closed* |
| Expandir riscos de custo com deriva de `tokens_in` e crescimento de prompt em `custos_producao.md` | **Rejeitado** | Pouco relevante frente ao custo dominante (horas humanas) e à assimetria entre erros Tipo I e Tipo II |
| Rodar análise de sensibilidade dos 5 limiares no `train` e `eval` (em vez de apenas citar o risco) | **Aceito** | Comprovou platô largo (`false enviar = 0`) e quantificou a faixa cinzenta (`0,41%`), mantendo transparência sobre ausência de *holdout* |
| Usar *LLM-as-a-Judge* agora no `eval` | **Rejeitado** | Política já é determinística; e julgar mesma familia de modelo gera *self-preference bias* e não cria *ground truth* sem *golden set* humano |
| Usar 10.000 pedidos/mês como cenário-base de horas em `custos_producao.md` | **Rejeitado** | Volume irreal para demanda interna; substituído por cenário-base de 500 pedidos/mês (~3,9 dias úteis economizados/mês) |

## 6. Limitações e riscos

A Fase 3 depende da clareza do texto livre; falhas de extração podem gerar ausência de candidatos, mas nunca burlam a política nem a trava de privacidade. Em produção com dados reais, a inferência deve rodar em endpoint corporativo pago (como Vertex AI ou Amazon Bedrock, sem retenção para treino) em conformidade com a LGPD.

---

> [README](../README.md) · [Arquitetura](arquitetura.md) · [Qualidade de Dados](qualidade_dados.md) · [Custos e Produção](custos_producao.md) · **Registro de IA**
