"""Установка SEMA в целевой проект."""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
from pathlib import Path

import policy as policy_mod
from paths import ADAPTERS_DIR, SEMA_ROOT
from snapshots import git_init
from state import SemaError

HOSTS = (("opencode", ".opencode"), ("claude", ".claude"))
IGNORE = shutil.ignore_patterns(
    ".git", "__pycache__", "*.pyc", "*.pyo", ".pytest_cache", "runs", ".mypy_cache"
)

# Что нельзя потерять при переустановке: история системы, результаты задач,
# воркфлоу пользователя, его исключения, профили агентов и резервные копии.
PRESERVE = (
    ".git",
    "runs",
    "workflows",
    "backups",
    "agents/profiles",
    "policy/project.json",
)

GITIGNORE_LINES = [
    ".agents/sema/",
    ".opencode/agents/sema-*",
    ".opencode/commands/sema.md",
    ".opencode/plugins/sema-policy/",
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
    preserved: list[str] = []
    stash: Path | None = None
    if dst.exists():
        if not force:
            raise SemaError(
                f"SEMA уже установлена: {dst}. Используй --force для переустановки."
            )
        stash = Path(tempfile.mkdtemp(prefix=".sema-upgrade-", dir=str(dst.parent)))
        preserved = _stash(dst, stash)
        _rmtree(dst)

    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, ignore=IGNORE)
    if stash is not None:
        _restore(dst, stash)
        _rmtree(stash)
    (dst / "runs").mkdir(exist_ok=True)

    git_ok = git_init(dst)

    pol = policy_mod.Policy.for_root(project)
    adapters: list[str] = []
    for host, host_dir in HOSTS:
        for kind in ("agents", "commands"):
            source_dir = ADAPTERS_DIR / host / kind
            if not source_dir.exists():
                continue
            target_dir = project / host_dir / kind
            target_dir.mkdir(parents=True, exist_ok=True)
            for item in sorted(source_dir.glob("*.md")):
                text = item.read_text(encoding="utf-8")
                if host == "opencode":
                    text = policy_mod.render_adapter(text, pol)
                (target_dir / item.name).write_text(text, encoding="utf-8", newline="\n")
                adapters.append(str((target_dir / item.name).relative_to(project)))

    hosts = policy_mod.sync_hosts(project, policy=pol)

    return {
        "project": str(project),
        "root": str(dst),
        "git": git_ok,
        "preserved": preserved,
        "adapters": adapters,
        "ignored": is_ignored(project),
        "gitignore_lines": GITIGNORE_LINES,
        "policy_sync": hosts,
    }


def _stash(dst: Path, stash: Path) -> list[str]:
    """Убирает во временный каталог то, что нужно сохранить при переустановке."""
    kept: list[str] = []
    for rel in PRESERVE:
        source = dst / rel
        if not source.exists():
            continue
        target = stash / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
        kept.append(rel)
    return kept


def _rmtree(path: Path) -> None:
    """Удаляет каталог, снимая защиту «только чтение» (git-паки в .git)."""
    if not path.exists():
        return
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                os.chmod(os.path.join(root, name), stat.S_IWRITE)
            except OSError:
                pass
    shutil.rmtree(path)


def _restore(dst: Path, stash: Path) -> None:
    """Возвращает сохранённое поверх свежей копии системы."""
    for rel in PRESERVE:
        source = stash / rel
        if not source.exists():
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        else:
            shutil.copy2(source, target)
