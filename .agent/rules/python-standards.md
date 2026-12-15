---
trigger: always_on
---

# Padrões de Código e Arquitetura Python

## Formatação e Estilo
- Todo código Python escrito ou alterado deve seguir a formatação do **Black**.
- Sempre que criar ou modificar arquivos `.py`, execute `black <arquivo>` antes de finalizar a tarefa.
- Use type hints explícitos e docstrings concisas em funções públicas.

## Idioma e Nomenclatura
- **Código:** Escreva nomes de arquivos, classes, funções e variáveis em **inglês**.
- **Documentação e Comentários:** Escreva docstrings, comentários inline, commits e arquivos em `docs/` e `README.md` em **português**.

## Stack e Convenções do Projeto
- **Manipulação de dados:** Polars (`import polars as pl`).
- **Modelos e validação:** Pydantic (`BaseModel`).
- **Configuração:** Dynaconf via `from src.config import settings` (nunca deixe caminhos de pastas ou regras de negócio hardcoded).
- **Segurança:** Nunca altere arquivos dentro de `data/raw/` e nunca exponha `.secrets.toml` ou dados brutos.
