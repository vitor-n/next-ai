# Pipeline de ETL e Conciliação de Comprovantes

Pipeline em Python (Polars, Pydantic v2, Dynaconf e SQLite) para ingestão, sanitização, mascaramento LGPD e deduplicação de comprovantes de pagamento multi-formato (TXT, XML e Excel).

## Estrutura de Dados (`data/`)

> **Nota de segurança:** Os dados brutos e o banco gerado não são versionados no repositório (`.gitignore`).

Posicione a base bruta em `data/raw/` respeitando a estrutura esperada por `settings.toml`:

```text
data/
├── raw/
│   ├── centros_de_custo.xlsx
│   └── comprovantes/
│       ├── excel/   # 25 arquivos .xlsx
│       ├── txt/     # 50 arquivos .txt
│       └── xml/     # 100 arquivos .xml
└── processed/
    └── comprovantes.db  # gerado automaticamente pelo pipeline
```

## Requisitos e Instalação

Gerenciamento de ambiente e pacotes via [uv](https://docs.astral.sh/uv/):

```bash
uv sync
```

## Como Executar o Pipeline ETL (Fase 1)

Para processar os 175 arquivos de comprovantes, popular o banco SQLite idempotente (`data/processed/comprovantes.db`) e gerar o relatório de reconciliação e qualidade (`docs/anomalias_log.json`):

```bash
uv run python -m src.main
```

Parâmetros opcionais de linha de comando:

```bash
uv run python -m src.main \
  --raw-dir data/raw \
  --db-path data/processed/comprovantes.db \
  --cost-centers-path data/raw/centros_de_custo.xlsx \
  --anomalies-log-path docs/anomalias_log.json
```

## Testes, Lint e Tipagem

Executar a suíte de testes unitários e de integração (100% isolada em fixtures sintéticas, sem depender de `data/raw/`):

```bash
uv run pytest
```

Executar testes com relatório de cobertura de linhas e branches:

```bash
uv run pytest --cov=src --cov-branch --cov-report=term-missing
```

Executar verificação obrigatória de lint, formatação (padrão Black via Ruff) e checagem estática de tipos (Pyright):

```bash
uv run ruff check --fix . && uv run ruff format . && uv run pyright
```
