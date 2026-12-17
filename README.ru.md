# SEMA

[English](README.md) · [Русский](README.ru.md)

Самообучающаяся мультиагентная система для работы с кодовой базой из OpenCode 2, Claude Code и WorkBuddy AI.

- Ядро: `.agents/sema/` (Python 3.10+, без внешних зависимостей)
- Агенты: `.opencode/agents/`, `.claude/agents/`, `.workbuddy-ai/agents/`
- Документация: [`.agents/sema/docs/README.md`](.agents/sema/docs/README.md)
- Архитектура: [`.agents/sema/docs/ARCHITECTURE.md`](.agents/sema/docs/ARCHITECTURE.md)

## Быстрый старт

```powershell
cd D:\Projects\AgentsSystem\.agents\sema
.\sema.cmd install D:\Projects\myapp
```

Затем в OpenCode 2, Claude Code или WorkBuddy AI:

```
/sema Добавь REST API для заказов на PHP
```

## Проверка

```bat
python -m unittest discover -s .agents/sema/core/tests -t .agents/sema/core/tests
```
