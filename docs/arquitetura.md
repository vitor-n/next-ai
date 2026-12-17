# Decisões de Arquitetura

> [README](../README.md) · **Arquitetura** · [Qualidade de Dados](qualidade_dados.md) · [Custos e Produção](custos_producao.md) · [Registro de IA](registro_ia.md)

Este documento registra as escolhas técnicas, alternativas descartadas, regras de decisão, revisão humana e visão de evolução para produção.

## 1. Princípio central

O LLM atua apenas na leitura de texto livre; busca, permissão, decisão e privacidade são código determinístico. Essa escolha combina **parcimônia** e controle de risco: o roteamento segue um conjunto fixo e bem delimitado de regras em fluxo linear, dispensando *tool calling* dinâmico (que só adicionaria custo, latência e não determinismo sem ganho funcional). Assim, cada decisão gera uma trava **explicável e auditável** (`rule_applied`, `decision_line`, `reason_code`, `evidence_json`) que impede o pior erro do case — enviar comprovante sem permissão.

O contrato Pydantic da Fase 3 (`ExtractedEntities`, em `src/extraction/models.py`) restringe o LLM a **7 campos**: `beneficiary_names`, `amount_cents`, `is_amount_approximate`, `exact_date`, `date_range_start`, `date_range_end` e `is_out_of_scope`. Na base sintética atual, regex de valor/data combinada a *dictionary matching* em `suppliers` ou um NER leve resolveria parte das extrações; o LLM foi adotado na Fase 3 para absorver typos, datas relativas (ex.: `"ontem"`) e variações de pedidos humanos reais em produção — mantendo um pré-filtro determinístico/NER leve como otimização natural em escala ([custos_producao.md](custos_producao.md)).

```mermaid
flowchart LR
    T["Texto livre do pedido"] --> L["LLM<br/>temperature 0"]
    L --> J["JSON estruturado<br/>fornecedor, valor, data"]
    J --> R["Regras e SQL<br/>determinísticos"]
    R --> D{"Decisão"}
    D --> O["enviar, pedir_informacao<br/>ou escalar"]

    L -. nunca decide permissão .-> X(("bloqueado"))
    L -. nunca vê dados bancários .-> X
    R -. veta qualquer envio sem permissão .-> D

    classDef llm fill:#fff3cd,stroke:#b8860b,color:#000
    classDef det fill:#d6eaf8,stroke:#1565c0,color:#000
    class L llm
    class R,D det
```

## 2. Fluxo em 7 fases

```mermaid
flowchart LR
    RAW[("data/raw<br/>comprovantes, pedidos,<br/>centros de custo")]

    subgraph DET1["Determinístico: leitura e normalização"]
        F1["Fase 1<br/>ETL de comprovantes<br/>e cadastros"]
        F2["Fase 2<br/>Ingestão de pedidos<br/>CSV, Slack, e-mail"]
    end

    subgraph LLM["Único ponto com LLM"]
        F3["Fase 3<br/>Extração estruturada<br/>gemini-3.5-flash-lite"]
    end

    subgraph DET2["Determinístico: busca, política e decisão"]
        F4["Fase 4<br/>Busca e cruzamento<br/>candidatos, até 50,<br/>sem filtro de permissão"]
        F5["Fase 5<br/>Política<br/>permissão por candidato"]
        F6["Fase 6<br/>Roteamento<br/>enviar, pedir, escalar"]
        F7["Fase 7<br/>Redação por template<br/>e trava de privacidade"]
    end

    DB[("olx.db<br/>SQLite")]
    OUT[/"results/predicoes.csv<br/>7.800 pedidos"/]
    HUM(["Fila do financeiro<br/>revisão humana"])

    RAW --> F1
    RAW --> F2
    F1 --> DB
    F2 --> DB
    DB <--> F3
    DB --> F4
    F4 --> F5
    F5 --> F6
    F6 --> F7
    DET2 -.persiste cada etapa.-> DB
    F7 --> OUT
    F7 -->|escalar e edge_case| HUM
```

As Fases 1 e 2 rodam juntas (`src.main`); as demais executam de forma independente sobre `data/processed/olx.db`:

| Fase | Lê | Grava |
| :--- | :--- | :--- |
| 1. ETL | `data/raw/` | `receipts`, `cost_centers`, `requesters`, `suppliers` |
| 2. Ingestão | `data/raw/` | `requests`, `train_labels` |
| 3. Extração | `requests`, `request_extractions` | `request_extractions` |
| 4. Busca | `requests`, `request_extractions`, `receipts`, `requesters`, `cost_centers` | `request_matches` |
| 5. Política | `request_matches`, `cost_centers`, `suppliers` | `request_policies` |
| 6. Decisão | `request_matches`, `request_policies` | `request_decisions` |
| 7. Redação | `request_decisions`, `request_matches` | `request_responses`, `results/predicoes.csv` |

Cada fase persiste sua saída para garantir auditoria e reexecução parcial sem refazer etapas anteriores. Todos os pedidos passam pela Fase 7, inclusive os `escalar`, para que a fila humana receba cada caso já com justificativa e rascunho.

```mermaid
erDiagram
    requesters {
        text email PK
        text name
        text area
        text slack_id
    }
    cost_centers {
        text code PK
        text description
        text owner_area
        int is_restricted
        text allowed_areas
    }
    suppliers {
        text cnpj
        text legal_name
        text default_cost_center FK
    }
    receipts {
        int id PK
        text protocol
        text payment_date
        int amount_cents
        text cnpj
        text beneficiary_name
        text beneficiary_norm
        text cost_center FK
        int version
        text masked_account
        text source_file
        text quality_flags
    }
    requests {
        text request_id PK
        text channel
        text timestamp
        text requester_name
        text requester_email FK
        text slack_id
        text declared_area
        text official_area
        int is_area_divergent
        text body
        int is_train
    }
    request_extractions {
        text request_id PK
        text prompt_version PK
        text model_name PK
        text extracted_json
        int tokens_in
        int tokens_out
        int latency_ms
        text created_at
    }
    request_matches {
        text id_pedido PK
        text split
        text requester_json
        text search_signals_json
        int candidate_count
        text candidates_json
    }
    request_policies {
        text id_pedido PK
        text split
        text candidate_verdicts_json
        int authorized_count
        int unauthorized_count
        int candidates_truncated
        int exposed_truncated
        text rules_json
        text flags_json
        int is_compliant
        int has_permission_violation
        int has_integrity_issue
        text created_at
    }
    request_decisions {
        text id_pedido PK
        text split
        text acao
        text protocolo
        text arquivo
        int decision_line
        text rule_applied
        text reason_code
        int edge_case
        text evidence_json
    }
    request_responses {
        text id_pedido PK
        text justificativa
        text resposta_rascunho
        text validation_flags
    }
    train_labels {
        text request_id PK
        text action
        text protocol
        text source_file
        text reason
    }

    requesters ||--o{ requests : "faz"
    requests ||--o{ request_extractions : "extraído em"
    requests ||--|| request_matches : "cruzado em"
    request_matches ||--|| request_policies : "avaliado em"
    request_policies ||--|| request_decisions : "decidido em"
    request_decisions ||--|| request_responses : "redigido em"
    cost_centers ||--o{ receipts : "classifica"
    cost_centers ||--o{ suppliers : "padrão de"
    suppliers ||--o{ receipts : "recebe"
    requests ||--o| train_labels : "gabarito (só treino)"
```

## 3. Decisões de arquitetura

| Decisão | Por quê | Alternativa descartada | Trade-off aceito |
| :--- | :--- | :--- | :--- |
| LLM só na extração (`gemini-3.5-flash-lite`, `temperature=0.0`) | Parcimônia e controle de risco: regras fixas em fluxo linear dispensam *tool calling* e garantem trava explicável/auditável | Agente com *tool calling* ou LLM decidindo | Menos flexível fora do schema |
| Busca em SQLite/memória com fuzzy lexical (`RapidFuzz`) | Valores, datas e fornecedores pedem correspondência exata ou lexical | Embeddings ou busca vetorial | Não captura sinônimos distantes |
| Fase 4 devolve até 50 candidatos sem filtrar permissão; Fase 5 filtra | Distingue "não existe" (Regra 5) de "sem acesso" (Regras 1–2) | Filtrar permissão na busca | Limite `max_candidates_persisted=50` trunca buscas amplas |
| Negar por padrão (*fail-closed*) | Dado ausente equivale a sem permissão | Permitir sem restrição explícita | Pode escalar caso válido com cadastro incompleto |
| Permissão antes da desambiguação e pergunta genérica | Impede expor pagamentos de outra área | Listar candidatos na pergunta | Pede um turno adicional ao solicitante |
| Regra 6 antes da Regra 3 | Sem critério mínimo não há busca confiável para checar ambiguidade | Checar candidatos antes de critério mínimo | Pedidos vagos não disparam busca |
| Folha (`CC-RH-02`) pelo CC do comprovante (ou fornecedor) | Evita burlar Regra 1 pelo texto do pedido | Classificar folha só pelo texto | Depende do CC no comprovante e em `suppliers` |
| Consolidação de vias por protocolo, prevalecendo a 2ª via | Evita falsa ambiguidade entre vias do mesmo pagamento | Tratar cada via como pagamento distinto | Conflito factual entre vias exige escalonamento |
| Templates determinísticos (`use_llm_polish=false`) | Garante até 5 linhas, custo zero na Fase 7 e zero alucinação | Redação ou polimento por LLM | Texto padronizado |
| Limiares em `settings.toml` calibrados no treino | Separa parâmetros do código para ajuste auditável | Constantes fixas ou modelo treinado | Risco de degradação fora dos padrões do treino |
| Cache em `request_extractions` e SQLite idempotente | Chave `(request_id, prompt_version, model_name)` com commit unitário evita rechamar LLM | Reprocessar em memória | SQLite local não suporta escrita concorrente multiusuário |

## 4. Como a política é aplicada

```mermaid
flowchart TD
    START(["Pedido"]) --> Q1{"Solicitante<br/>verificado?"}
    Q1 -->|não| E1["ESCALAR<br/>REQ_01"]
    Q1 -->|sim| Q2{"Informação mínima<br/>para identificar?"}
    Q2 -->|não| P1["PEDIR INFORMAÇÃO<br/>Regra 6"]
    Q2 -->|sim| Q3{"Algum<br/>candidato?"}
    Q3 -->|nenhum| E2["ESCALAR<br/>Regra 5"]
    Q3 -->|sim| Q4{"Quantos candidatos<br/>autorizados?"}
    Q4 -->|zero| E3["ESCALAR<br/>Regras 1 ou 2"]
    Q4 -->|dois ou mais| P2["PEDIR INFORMAÇÃO<br/>Regra 3<br/>pergunta genérica"]
    Q4 -->|um| Q5{"Há candidatos<br/>bloqueados?"}
    Q5 -->|não| Q6{"Registro<br/>íntegro?"}
    Q6 -->|sim| S1["ENVIAR"]
    Q6 -->|não| E4["ESCALAR<br/>integridade"]
    Q5 -->|sim, centro de custo<br/>desconhecido| Q7{"Registro<br/>íntegro?"}
    Q7 -->|sim| S2["ENVIAR<br/>edge_case"]
    Q7 -->|não| E4
    Q5 -->|sim, outra área| P3["PEDIR INFORMAÇÃO<br/>edge_case"]

    classDef enviar fill:#d4edda,stroke:#2e7d32,color:#000
    classDef pedir fill:#d6eaf8,stroke:#1565c0,color:#000
    classDef escalar fill:#fde2cf,stroke:#e65100,color:#000
    class S1,S2 enviar
    class P1,P2,P3 pedir
    class E1,E2,E3,E4 escalar
```

```mermaid
flowchart TD
    C(["Candidato"]) --> A{"Solicitante verificado,<br/>com área, e centro de custo<br/>resolvido?"}
    A -->|não| N["NÃO AUTORIZADO<br/>negar por padrão"]
    A -->|sim| B{"Centro de custo<br/>efetivo é CC-RH-02?"}
    B -->|sim, folha| R1{"Área é RH<br/>ou Finanças?"}
    R1 -->|sim| OK["AUTORIZADO"]
    R1 -->|não| N
    B -->|não| R2{"Área do solicitante =<br/>área dona do centro de custo?"}
    R2 -->|sim| OK
    R2 -->|não| N

    classDef ok fill:#d4edda,stroke:#2e7d32,color:#000
    classDef no fill:#fde2cf,stroke:#e65100,color:#000
    class OK ok
    class N no
```

A Regra 4 (mascaramento bancário e omissão de boleto) é aplicada no ETL, checada na Fase 5 e validada por varredura bloqueante em `src/response/validator.py` sobre o CSV final (0 falhas nos 200 pedidos de treino e 7.800 de eval).

## 5. Pontos de intervenção humana

- **Fila do financeiro (`escalar`):** os 1.954 `escalar` do eval (782 sem comprovante e 1.172 sem permissão) chegam à fila já com justificativa e rascunho.
- **Casos de borda (`edge_case`):** 8 pedidos do eval (1 `enviar` ignorando CC desconhecido e 7 `pedir_informacao` com 1 autorizado e outra área) ficam marcados em `request_decisions.edge_case` para revisão.
- **Regra vs. pessoa:** regras decidem `enviar`, `pedir_informacao` e o enfileiramento de `escalar`; pessoas decidem exceções de alçada, buscas fora da base, correções cadastrais e revisão de `edge_case`.

## 6. Riscos e limites

- **Calibração no conjunto de medição:** limiares calibrados nos 200 pedidos de treino (200/200 ações), sem *holdout* rotulado nos 7.800 de eval; a análise de sensibilidade em [qualidade_dados.md](qualidade_dados.md) confirma platô largo sem *overfitting* fino, mas não substitui gabarito fora da amostra.
- **Candidatos truncados:** o teto de 50 persistidos atingiu 20 pedidos no treino e 744 no eval (todos `pedir_informacao`), tornando `authorized_count` um limite inferior.
- **Casos sem gabarito:** os 8 `edge_case` do eval não têm paralelo no treino e dependem de revisão humana.
- **Protocolos omitidos no treino:** em 5 de 25 `pedir_informacao` ambíguos do treino, a busca omitiu parte dos protocolos esperados sem alterar a ação.
- **Dependência de LLM externo:** a Fase 3 depende do `gemini-3.5-flash-lite` (Vertex AI), mitigada pelo cache em `request_extractions`; metadados cadastrais não são enviados, mas `body` nos 2.000 e-mails inclui assinatura com nome fictício e área.

## 7. Evolução para produção

No case, a execução permaneceu local por parcimônia e reprodutibilidade: custo zero de nuvem (SQLite, Polars e camada gratuita do GCP) e foco na corretude das regras e da qualidade de dados. Em produção, a arquitetura manteria o mesmo núcleo determinístico *fail-closed*, evoluindo a infraestrutura de forma gradual:

| Camada | No case (local) | Em produção (visão alvo) | Motivo |
| :--- | :--- | :--- | :--- |
| **Canais e execução** | Arquivos estáticos e scripts locais | Conectores em tempo real (Slack/e-mail) via fila de mensagens e workers assíncronos | Absorve picos, isola falhas e garante reprocessamento sem perda |
| **Banco e busca** | SQLite (`olx.db`) + busca em memória | Banco relacional gerenciado + tabela de *aliases*/nomes fantasia em `suppliers` | Escrita concorrente multiusuário e maior recall em nomes parciais |
| **LLM** | Vertex AI (`gemini-3.5-flash-lite`) | **Amazon Bedrock** (em ambiente corporativo como **SageMaker Unified Studio**) | Governança de acesso, conformidade LGPD e faturamento unificado |
| **Auditoria e *HITL*** | Logs locais e CSV | Fila operacional do financeiro (`escalar`/`edge_case`), consultas analíticas (ex.: **Amazon Athena**) e *golden set* cego | Rastreabilidade histórica, monitoramento de deriva e validação contínua |

Um LLM também poderia atuar como apoio apenas em casos ambíguos dentro do conjunto já autorizado — sempre com veto determinístico de permissão e privacidade, e somente após ablação medida sobre amostras rotuladas de produção.

---

> [README](../README.md) · **Arquitetura** · [Qualidade de Dados](qualidade_dados.md) · [Custos e Produção](custos_producao.md) · [Registro de IA](registro_ia.md)
