"""Установка SEMA в целевой проект."""
from __future__ import annotations

import shutil
from pathlib import Path

from paths import ADAPTERS_DIR, SEMA_ROOT
from snapshots import git_init
from state import SemaError

HOSTS = (("opencode", ".opencode"), ("claude", ".claude"))
IGNORE = shutil.ignore_patterns(
    ".git", "__pycache__", "*.pyc", "*.pyo", ".pytest_cache", "runs", ".mypy_cache"
)

GITIGNORE_LINES = [
    ".agents/sema/",
    ".opencode/agents/sema-*",
    ".opencode/commands/sema.md",
    ".claude/agents/sema-*",
    ".claude/commands/sema.md",
]


def is_ignored(project: Path) -> bool:
    gitignore = project / ".gitignore"
    if not gitignore.exists():
        return False
    for line in gitignore.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip().rstrip("/") in (".agents/sema", ".agents"):
            return True
    return False


def install(project_dir: str, *, source: str | None = None, force: bool = False) -> dict:
    project = Path(project_dir).expanduser().resolve()
    if not project.exists():
        project.mkdir(parents=True)

    src = Path(source).expanduser().resolve() if source else SEMA_ROOT
    if not (src / "core").exists():
        raise SemaError(f"Источник не похож на SEMA: {src}")

    dst = project / ".agents" / "sema"
    if dst.exists():
        if not force:
            raise SemaError(
                f"SEMA уже установлена: {dst}. Используй --force для переустановки."
            )
        shutil.rmtree(dst)

    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, ignore=IGNORE)
    (dst / "runs").mkdir(exist_ok=True)

    git_ok = git_init(dst)

    adapters: list[str] = []
    for host, host_dir in HOSTS:
        for kind in ("agents", "commands"):
            source_dir = ADAPTERS_DIR / host / kind
            if not source_dir.exists():
                continue
            target_dir = project / host_dir / kind
            target_dir.mkdir(parents=True, exist_ok=True)
            for item in sorted(source_dir.glob("*.md")):
                shutil.copy2(item, target_dir / item.name)
                adapters.append(str((target_dir / item.name).relative_to(project)))

    return {
        "project": str(project),
        "root": str(dst),
        "git": git_ok,
        "adapters": adapters,
        "ignored": is_ignored(project),
        "gitignore_lines": GITIGNORE_LINES,
    }
