"""Расширения языков, для которых пока нет отдельного адаптера-плагина.

Модуль не является адаптером проекта (`ADAPTER = False`): он только дополняет
карту расширений для статистики анализа, чтобы `init` видел языки проекта.
"""
from __future__ import annotations

ADAPTER = False

EXTENSIONS = {
    ".kt": "kotlin",
    ".cs": "csharp",
    ".rb": "ruby",
    ".c": "cpp",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".swift": "swift",
    ".sql": "sql",
    ".sh": "shell",
}
