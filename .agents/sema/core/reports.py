"""Артефакты и отчёты задачи."""
from __future__ import annotations

from pathlib import Path

from paths import now_iso, read_text, write_text
from state import Task


def write_report(task: Task, name: str, title: str, body: str) -> Path:
    path = task.report(name)
    content = f"# {title}\n\n_Обновлено: {now_iso()}_\n\n{body.rstrip()}\n"
    write_text(path, content)
    return path


def append_report(task: Task, name: str, title: str, body: str) -> Path:
    path = task.report(name)
    existing = read_text(path)
    if not existing.strip():
        return write_report(task, name, title, body)
    content = existing.rstrip() + "\n\n---\n\n" + f"_Добавлено: {now_iso()}_\n\n{body.rstrip()}\n"
    write_text(path, content)
    return path


def findings(task: Task, body: str) -> Path:
    return append_report(task, "findings.md", "Находки", body)


def audit(task: Task, body: str) -> Path:
    return write_report(task, "audit.md", "Аудит результата", body)


def lint_report(task: Task, attempt: int, body: str) -> Path:
    return write_report(task, f"lint-{attempt}.md", f"Линтер — попытка {attempt}", body)


def test_report(task: Task, attempt: int, body: str) -> Path:
    return write_report(task, f"tests-{attempt}.md", f"Тесты — попытка {attempt}", body)


def artifact(task: Task, name: str, title: str, body: str) -> Path:
    return write_report(task, f"{name}.md", title, body)


def summary(task: Task) -> str:
    """Короткая сводка для пользователя (не грузится в контекст целиком)."""
    state = task.state
    lines = [
        f"# Итог: {state.get('title', '')}",
        "",
        f"- ИД: `{task.id}`",
        f"- Статус: {state.get('status')}",
        f"- Стадия: {state.get('stage')}",
        f"- Попыток: {state.get('attempt')}/{state.get('max_attempts')}",
        f"- Критерии: {state.get('acceptance_hash') or 'не зафиксированы'}",
        "",
        "## Отчёты",
    ]
    reports_dir = task.dir / "reports"
    if reports_dir.exists():
        for path in sorted(reports_dir.glob("*.md")):
            lines.append(f"- `{path.relative_to(task.dir).as_posix()}`")
    else:
        lines.append("- (пусто)")
    return "\n".join(lines) + "\n"
