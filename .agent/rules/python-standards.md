---
trigger: always_on
---

# Padrões de Código e Arquitetura Python

## Formatação, Linting e Tipagem
- Todo código Python escrito ou alterado deve seguir o padrão **Black** utilizando o **Ruff**. Não utilize Black, Flake8 ou isort separadamente.
- Use type hints explícitos e docstrings concisas em funções públicas.
- Antes de finalizar qualquer tarefa ou realizar commits, execute obrigatoriamente:
  `uv run ruff check --fix . && uv run ruff format . && uv run pyright`
- Nenhum arquivo deve ser entregue com avisos pendentes de lint, formatação ou erros de tipagem.

## Idioma e Nomenclatura
- **Código:** Escreva nomes de arquivos, classes, funções e variáveis em **inglês**.
- **Documentação e Comentários:** Escreva docstrings, comentários inline, commits e arquivos em `docs/` e `README.md` em **português**.

## Stack e Convenções do Projeto
- **Manipulação de dados:** Polars (`import polars as pl`).
- **Modelos e validação:** Pydantic (`BaseModel`).
- **Configuração:** Dynaconf via `from src.config import settings` (nunca deixe caminhos de pastas ou regras de negócio hardcoded).
- **Segurança:** Nunca altere arquivos dentro de `data/raw/` e nunca exponha `.secrets.toml` ou dados brutos.
