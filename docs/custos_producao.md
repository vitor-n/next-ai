# Estimativa de Custo e Otimização em Produção

> [README](../README.md) · [Arquitetura](arquitetura.md) · [Qualidade de Dados](qualidade_dados.md) · **Custos e Produção** · [Registro de IA](registro_ia.md)

Este documento detalha o custo medido da Fase 3, projeções em produção, otimizações, impacto em horas/dias úteis e relação entre erros Tipo I e Tipo II.

## 1. Resumo

O desembolso com API durante o case foi R$ 0,00 (camada gratuita, ~R$ 50 em créditos com testes); a preço de tabela, as 8.000 chamadas finais somam **US$ 7,23** (**R$ 41,73**, PTAX 16/12/2026: R$ 5,7691) — **US$ 0,000904/pedido** (US$ 0,90/mil), latência média **1.502 ms/request**. Cenários de 500 a 100.000 pedidos/mês projetam US$ 0,45 a US$ 90,41/mês no padrão (metade em Flex/Batch).

## 2. Custo do exercício

**Tokens medidos** em `olx.db` (`request_extractions JOIN requests`, 8.000 chamadas finais de `gemini-3.5-flash-lite`/`v1`):

| Conjunto | Chamadas | Entrada (média) | Saída (média) | Latência média/req | US$ | R$ |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `eval` | 7.800 | 16.828.494 (2.157,5) | 801.206 (102,7) | 1.504 ms | 7,05 | 40,68 |
| `train` | 200 | 431.593 (2.158,0) | 20.611 (103,1) | 1.430 ms | 0,18 | 1,04 |
| Outras | 0 | 0 | 0 | — | 0,00 | 0,00 |
| **Total** | **8.000** | **17.260.087 (2.157,5)** | **821.817 (102,7)** | **1.502 ms** | **7,23** | **41,73** |

Tempo ativo: ~24 min (concorrência 8; soma das latências: 12.017 s).

**Tarifas e fórmula:** `settings.toml` usa `gemini-3.5-flash-lite` (`global`). Em `https://cloud.google.com/model-garden/pricing` (17/12/2026), tarifas globais por 1M tokens: padrão US$ 0,30 entrada / US$ 2,50 saída (resposta e raciocínio); Flex/Batch US$ 0,15 / US$ 1,25; cache US$ 0,03 (não global: US$ 0,33 / US$ 2,75).

`custo = (tokens_entrada / 10⁶) × 0,30 + (tokens_saida / 10⁶) × 2,50`

- **Raciocínio:** `client.py` fixa `thinking_budget=0` (execução sem tokens de raciocínio); `tokens_out` registra `candidates_token_count`.
- **Escolha do provedor e faturamento:** o Gemini foi adotado no exercício pela camada gratuita do GCP e pela assinatura **Google AI Pro** no desenvolvimento ([registro_ia.md](registro_ia.md)).
- **Fora do LLM:** R$ 0,00 em nuvem; Fases 1–2 e 4–7 rodam localmente (SQLite/Polars) em poucos segundos.

## 3. Projeção em produção

Volume mensal se trata de uma hipótese. Fórmula: `pedidos_mês × ((2.157,51 / 10⁶) × preço_entrada + (102,73 / 10⁶) × preço_saída)`.

| Hipótese/mês | Padrão (US$) | Padrão (R$) | Flex/Batch (US$) | Flex/Batch (R$) |
| :--- | ---: | ---: | ---: | ---: |
| 500 pedidos | 0,45 | 2,61 | 0,23 | 1,30 |
| 1.000 pedidos | 0,90 | 5,22 | 0,45 | 2,61 |
| 10.000 pedidos | 9,04 | 52,16 | 4,52 | 26,08 |
| 100.000 pedidos | 90,41 | 521,57 | 45,20 | 260,78 |

Só a Fase 3 usa LLM; demais fases são determinísticas e custam infraestrutura (banco, workers, logs, monitoramento). Em produção, a preferência seria **Amazon Bedrock** (recalibrando pela tabela do modelo adotado), e revisão humana e manutenção tendem a pesar mais que o LLM.

## 4. Otimizações (por impacto esperado)

| Otimização | O que muda | Efeito estimado | Como medir |
| :--- | :--- | :--- | :--- |
| Prompt e cache de contexto | Entrada é 21,0x a saída (71,6% do custo); `min(tokens_in)=2.128` e `body` médio de 111 caracteres indicam >95% de instrução fixa (`extract_entities_v1.xml`). Cache custa US$ 0,03/1M, mas exige ≥4.096 tokens no Gemini 3 (TTL 60 min explícito / 24 h implícito, Vertex AI) | A medir (prompt < 4.096 tokens) | Tokens e acurácia |
| Flex/Batch | Lotes sem urgência em Batch (24 h) ou Flex (global, maior latência) | **-50%** no LLM (US$ 0,45/mil) | Faturamento e p95 |
| Regex antes do LLM | No `train` (200), regex acha 0 protocolos, 60 datas e 140 valores; 188 exigem fornecedor | A medir (requer extrator de fornecedor) | Taxa de desvio e acurácia |
| Cache por conteúdo | Reusar extração para `body` idêntico | **-5,35%** de chamadas (428/8.000; 5,32% no eval) | *Cache hit* por hash |

## 5. Revisão humana e impacto em horas e dias úteis

**Medido no `eval` (`olx.db`, 7.800 pedidos):** **1.962 casos (25,15%)** vão para a fila do financeiro — 1.954 `escalar` (25,05%) e 8 `edge_case` (0,10%: 1 em `enviar` e 7 em `pedir_informacao`) — enquanto **5.838 casos (74,85%)** são resolvidos automaticamente fora da fila humana.

**Cenário-base hipotético** para **500 pedidos/mês** (hipóteses: 5 min/caso no atendimento manual = **~41,7 h/mês** ou ~5,2 dias úteis de 8 h; custo de LLM de **US$ 0,45 / R$ 2,61** no padrão ou **US$ 0,23 / R$ 1,30** em Flex/Batch):

| Tipo de decisão (proporção no `eval`) | Casos/mês | Destino | Impacto (5 min/caso; 8 h/dia útil) |
| :--- | ---: | :--- | :--- |
| `enviar` automático (`3.893/7.800` = 49,91%) | ~250 | Automático | **-20,8 h/mês (~2,6 dias úteis)** — resolve ponta a ponta |
| `pedir_informacao` automático (`1.945/7.800` = 24,94%) | ~125 | Automático | **-10,4 h/mês (~1,3 dia útil)** na 1ª triagem (parte retorna depois com dados) |
| `escalar` (`1.954`) + `edge_case` (`8`) (25,15%) | ~126 | Fila humana | **~10,5 h/mês (~1,3 dia útil)** de esforço residual |
| **Total / economia líquida estimada** | **500** | **74,85% auto** | **~31,2 h/mês (~3,9 dias úteis — quase 1 semana)** economizadas |

O impacto escala linearmente com o volume: em **1.000 pedidos/mês**, a economia estimada sobe para **~62,4 h/mês (~7,8 dias úteis)** com ~21,0 h residuais; em alta escala (**10.000 pedidos/mês**), chega a **~623,7 h/mês (~78,0 dias úteis)**. Como casos escalados tendem a ser mais complexos que um envio simples, se o atendimento residual levar 10 min/caso no cenário de 500 pedidos/mês, o esforço humano sobe de ~10,5 h para **~21,0 h/mês**, mantendo economia líquida de **~20,7 h/mês (~2,6 dias úteis)**. Para o retorno financeiro líquido, aplica-se `horas economizadas × custo-hora da equipe` contra o custo mensal de LLM e infraestrutura.

## 6. Riscos: erros Tipo I vs. Tipo II e qualidade da base

No contexto do case, o custo dos erros é fortemente assimétrico:

| Tipo de erro | Definição no pipeline | Impacto | Postura adotada |
| :--- | :--- | :--- | :--- |
| **Erro Tipo I** (falso positivo de envio) | Enviar comprovante sem permissão, errado ou com dado bancário exposto (`false enviar`) | **Severo:** violação de compliance/LGPD e vazamento interno, potencialmente irreversível | Bloqueado por política determinística *fail-closed* e trava LGPD (`0` no `train` e `0` violações na saída) |
| **Erro Tipo II** (falso negativo de envio) | Deixar de enviar automaticamente, roteando para `escalar` ou `pedir_informacao` | **Moderado / reversível:** consome minutos extras de revisão humana ou 1 rodada de pergunta | Aceito como margem de segurança para garantir Erro Tipo I = 0 |

Em produção, o principal risco sobre o orçamento de horas é a **degradação na qualidade da base de comprovantes** (ex.: aumento de `unknown_cost_center` ou `invalid_date`), que empurra mais pedidos para Erro Tipo II (fila do financeiro). O cache em `request_extractions` por `(request_id, prompt_version, model_name)` protege o custo de API contra reprocessamentos.

---

> [README](../README.md) · [Arquitetura](arquitetura.md) · [Qualidade de Dados](qualidade_dados.md) · **Custos e Produção** · [Registro de IA](registro_ia.md)
