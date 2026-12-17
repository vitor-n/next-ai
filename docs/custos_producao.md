# Estimativa de Custo e Otimização em Produção

Detalhes de arquitetura e uso de IA estão em [arquitetura.md](arquitetura.md) e [registro_ia.md](registro_ia.md).

## 1. Resumo

O desembolso de API foi **R$ 0,00** (camada gratuita, ~R$ 50 em créditos com testes); a preço de tabela, as 8.000 chamadas finais somam **US$ 7,23** (**R$ 41,73**, PTAX 16/12/2026: R$ 5,7691) — **US$ 0,000904/pedido** (US$ 0,90/mil), latência média **1.502 ms/request**. Cenários de 1.000 a 100.000 pedidos/mês projetam US$ 0,90 a US$ 90,41/mês no padrão (metade em Flex/Batch).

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

## 5. Revisão humana e comparação com o processo manual

**Medido no `eval` (`olx.db`, 7.800 pedidos):** **1.962 casos (25,15%)** vão para a fila do financeiro — 1.954 `escalar` (25,05%) e 8 `edge_case` (0,10%) — enquanto **5.838 casos (74,85%)** são resolvidos automaticamente (`enviar` e `pedir_informacao` fora da fila humana).

**Cenário hipotético** para 10.000 pedidos/mês sob a hipótese de 5 min por atendimento manual:

| Cenário (hipótese: 10.000 pedidos/mês, 5 min/caso) | Casos manuais/mês | Esforço manual | Custo de LLM/mês |
| :--- | ---: | ---: | :--- |
| Baseline 100% manual | 10.000 (100,00%) | ~833,3 h/mês | R$ 0,00 |
| Com o pipeline (fila residual) | 2.515 (25,15%) | ~209,6 h/mês | US$ 9,04 (R$ 52,16) padrão / US$ 4,52 (R$ 26,08) Flex/Batch |
| **Economia líquida estimada** | **-7.485 (-74,85%)** | **~623,7 h/mês** | — |

Tanto o volume mensal (10.000 pedidos) quanto o tempo médio (5 min/caso) são **hipóteses**: na prática, o tempo de análise de um `escalar` ou `edge_case` pode diferir do tempo de um pedido simples. Para estimar o retorno financeiro líquido, aplica-se `horas economizadas × custo-hora da equipe` contra o custo mensal de LLM e infraestrutura.

## 6. Riscos de custo

Crescimento do prompt fixo e reprocessamentos podem elevar o gasto. O cache em `request_extractions` por `(request_id, prompt_version, model_name)` evita rechamadas.
