# SEMA

[English](README.md) · [Русский](README.ru.md)

A self-learning multi-agent system for working with a codebase from OpenCode 2 and Claude Code.

- Core: `.agents/sema/` (Python 3.10+, no external dependencies)
- Agents: `.opencode/agents/`, `.claude/agents/`
- Documentation: [`.agents/sema/docs/README.md`](.agents/sema/docs/README.md)
- Architecture: [`.agents/sema/docs/ARCHITECTURE.md`](.agents/sema/docs/ARCHITECTURE.md)

## Quick start

```powershell
cd D:\Projects\AgentsSystem\.agents\sema
.\sema.cmd install D:\Projects\myapp
```

Then, in OpenCode 2 or Claude Code:

```
/sema Add a REST API for orders in PHP
```

## Checks

```bat
python -m unittest discover -s .agents/sema/core/tests -t .agents/sema/core/tests
```
