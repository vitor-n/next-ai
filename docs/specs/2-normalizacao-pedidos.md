# Fase 2: Normalização dos Pedidos e Cadastros

## 1. Objetivo
Ingerir e padronizar os **8.000 pedidos** (`pedidos.csv`, `slack_export.json` e `emails/*.eml`) e os cadastros de `data/raw/centros_de_custo.xlsx` (`centros_de_custo`, `fornecedores`, `solicitantes`), garantindo que todo pedido chegue às próximas etapas com estrutura única, encoding limpo e `area` do solicitante resolvida autoritativamente.

## 2. Entradas e Mapeamento
- **Cadastros (`data/raw/centros_de_custo.xlsx`):**
  - `centros_de_custo` (54 linhas): `codigo`, `descricao`, `area_dona`, `restrito` (`CC-RH-02` = folha, restrito a `RH` e `Finanças`).
  - `fornecedores` (1.805 linhas): `razao_social`, `cnpj`, `centro_custo_padrao`.
  - `solicitantes` (24 linhas): `nome`, `email`, `area`, `id_slack` (fonte oficial para resolução de `area`).
- **Canais de Pedidos (`data/raw/pedidos/`):**
  - `pedidos.csv` (3.000): ler `id_pedido`, `solicitante`, `email`, `area`, `data_hora`, texto; reconciliar `area` via `email` em `solicitantes`.
  - `slack_export.json` (3.000): ler `user` (`id_slack`), `user_name`, `ts` (Unix epoch -> `datetime`), `text`; resolver `area` via `id_slack` em `solicitantes`.
  - `emails/PED-*.eml` (2.000): ler via `email.message_from_bytes(..., policy=email.policy.default)` para preservar UTF-8 sem mojibake; extrair `From` (`nome`, `email`), `Date` (RFC 2822 -> `datetime`), `Subject` e corpo texto; resolver `area` via `email` em `solicitantes`.

## 3. Escopo de Código
- `src/requests/models.py`: DTOs Pydantic v2 (`RequesterIdentity`, `PaymentRequest`).
- `src/policy/catalog.py`: leitura de `centros_de_custo.xlsx` e métodos de consulta (`area_dona`, `is_folha`, `cc_padrao_por_fornecedor`, `resolver_solicitante`).
- `src/requests/loaders.py`: parsers de CSV, Slack JSON e `.eml` retornando uma lista unificada de `PaymentRequest` ordenada por `id_pedido`.
- `settings.toml`: adicionar caminhos dos arquivos de pedidos, cadastros e treino.

## 4. Critérios de Aceite
- **Volume:** `8.000` pedidos carregados (`3.000` CSV + `3.000` Slack + `2.000` EML), com 0 erros de leitura/encoding.
- **Identidade:** Pedidos com `RequesterIdentity.area` resolvida contra `solicitantes`.
- **Qualidade:** testes unitários em `tests/test_catalog.py` e `tests/test_requests.py`, `ruff`, `pyright` e `pytest`.
