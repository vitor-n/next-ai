---
trigger: always_on
---

# Fluxo de Git, Branches e Commits
- **Proteção da `main`:** Nunca faça commits diretamente na branch `main`.
- **Criação de Branch:** Antes de criar ou modificar arquivos, verifique a branch atual (`git branch --show-current`). Se estiver na `main`, crie e mude para uma branch descritiva (`feat/<nome>`, `fix/<nome>`, `test/<nome>` ou `docs/<nome>`).
- **Padrão de Commit:** Escreva mensagens seguindo **Conventional Commits** com prefixo técnico em inglês e descrição em português (ex.: `feat(etl): implementa parsers de txt, xml e excel`).
- **Pull Request e Aprovação Humana:** Após rodar `black` e confirmar que todos os testes (`pytest`) passaram, faça apenas `git push -u origin <branch>`. Todo merge na `main` exige revisão e aprovação humana explícita no GitHub.
