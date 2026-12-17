#!/usr/bin/env python3
"""Хук политики SEMA: запрещает читать и изменять исключённые пути.

Используется хостом (OpenCode / Claude Code / WorkBuddy AI) как внешний процесс.
Вход — JSON события инструмента в stdin. При запрете печатает причину в stderr
и завершается кодом 2 (Claude Code и WorkBuddy блокируют вызов). Иначе — код 0.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

import policy as policy_mod  # noqa: E402
from paths import ensure_utf8  # noqa: E402

PATH_KEYS = (
    "filePath",
    "file_path",
    "path",
    "paths",
    "notebook_path",
    "notebookPath",
    "target",
    "files",
)
COMMAND_KEYS = ("command", "cmd", "script")


def _values(data: dict, keys: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            found.append(value)
        elif isinstance(value, list):
            found.extend(str(item) for item in value if str(item).strip())
    return found


def collect(payload: dict) -> tuple[list[str], list[str]]:
    """Возвращает пути и команды из события любого хоста."""
    data: dict = {}
    for key in ("args", "input", "tool_input", "toolInput", "parameters"):
        value = payload.get(key)
        if isinstance(value, dict):
            data.update(value)
    for key in ("file_path", "filePath", "path", "command", "pattern", "query"):
        if key in payload and key not in data:
            data[key] = payload[key]
    if not data:
        data = payload
    return _values(data, PATH_KEYS), _values(data, COMMAND_KEYS)


def check(payload: dict) -> str:
    tool = str(payload.get("tool") or payload.get("tool_name") or "").lower()
    paths, commands = collect(payload)
    if not paths and not commands:
        return ""

    policy = policy_mod.Policy.for_root(policy_mod.project_root())
    for path in paths:
        if policy.is_denied(path):
            return f"SEMA: {policy.reason(path)} (инструмент {tool or '—'})"
    for command in commands:
        denied, reason = policy.command_denied(command)
        if denied:
            return f"SEMA: {reason}"
    return ""


def main(argv: list[str] | None = None) -> int:
    ensure_utf8()
    args = list(sys.argv[1:] if argv is None else argv)
    if "--path" in args:
        target = args[args.index("--path") + 1]
        policy = policy_mod.Policy.for_root(policy_mod.project_root())
        if policy.is_denied(target):
            print(policy.reason(target), file=sys.stderr)
            return 2
        print("разрешено")
        return 0

    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return 0
    if not isinstance(payload, dict):
        return 0
    try:
        reason = check(payload)
    except Exception as exc:  # хук не должен ломать хост
        print(f"SEMA: хук политики не сработал: {exc}", file=sys.stderr)
        return 0
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
