"""Установка SEMA в целевой проект.

Безопасность:
- пишем только в `<проект>/.agents/sema` и известные файлы адаптеров хостов;
- исходные файлы проекта не читаем и не изменяем;
- при переустановке сохраняем данные системы, делаем резервные копии
  перезаписываемых файлов хостов и полный локальный бэкап старой установки;
- сборка идёт во временном каталоге, подмена — только после успешной сборки.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import policy as policy_mod
from help_text import HELP_TEXT
from paths import (
    SEMA_ROOT,
    no_window_kwargs,
    now_iso,
    read_json,
    read_text,
    write_json,
    write_text,
)
from snapshots import git_init
from state import SemaError

IGNORE = shutil.ignore_patterns(
    ".git", "__pycache__", "*.pyc", "*.pyo", ".*_cache", "runs"
)

# Что нельзя потерять при переустановке: история системы, результаты задач,
# воркфлоу, исключения, профили, реестр, экспертиза и настройки.
PRESERVE = (
    ".git",
    "runs",
    "workflows",
    "backups",
    "agents/profiles",
    "agents/registry.json",
    "policy/project.json",
    "expertise",
    "config.json",
    "project",
)

GITIGNORE_LINES = [
    ".agents/sema/",
    ".opencode/agents/sema-*",
    ".opencode/commands/sema.md",
    ".opencode/plugins/sema-policy/",
    ".opencode/skills/sema/",
    ".claude/agents/sema-*",
    ".claude/commands/sema.md",
    ".claude/skills/sema/",
    ".workbuddy-ai/agents/sema-*",
    ".workbuddy-ai/skills/sema/",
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
    if project.exists() and not project.is_dir():
        raise SemaError(f"Путь проекта не является каталогом: {project}")
    if not project.exists():
        project.mkdir(parents=True)

    src = Path(source).expanduser().resolve() if source else SEMA_ROOT
    if not (src / "core").exists():
        raise SemaError(f"Источник не похож на SEMA: {src}")

    dst = project / ".agents" / "sema"
    _assert_safe_paths(project, src, dst)
    if dst.exists() and not force:
        raise SemaError(
            f"SEMA уже установлена: {dst}. Используй --force для переустановки."
        )
    policy_mod.validate_host_settings(project)

    preserved: list[str] = []
    stash: Path | None = None
    backup: Path | None = None
    if dst.exists():
        if dst.is_symlink() or not dst.is_dir():
            raise SemaError(f"Каталог системы должен быть обычным каталогом: {dst}")
        _assert_readable(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        backup = _backup_installation(dst)
        stash = Path(tempfile.mkdtemp(prefix=".sema-upgrade-", dir=str(dst.parent)))
        try:
            preserved = _stash(dst, stash)
            if _stash_custom(dst, stash / "custom", src):
                preserved.append("свои файлы")
        except Exception:
            _rollback(dst, stash)
            _rmtree(stash)
            raise

    # Собираем новую версию рядом, ничего не удаляя у проекта.
    stage_root: Path | None = None
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        stage_root = Path(tempfile.mkdtemp(prefix=".sema-stage-", dir=str(dst.parent)))
        staged = stage_root / "sema"
        shutil.copytree(src, staged, ignore=IGNORE)
        if stash is not None:
            _restore(staged, stash)
            _restore_custom(staged, stash / "custom")
        (staged / "runs").mkdir(exist_ok=True)
    except Exception:
        if stash is not None:
            if _rollback(dst, stash):
                _rmtree(stash)
        if stage_root is not None:
            _rmtree(stage_root)
        raise

    old_root: Path | None = None
    try:
        if dst.exists():
            old_root = Path(tempfile.mkdtemp(prefix=".sema-old-", dir=str(dst.parent)))
            shutil.move(str(dst), str(old_root / "sema"))
        shutil.move(str(stage_root / "sema"), str(dst))
    except Exception:
        if dst.exists():
            _rmtree(dst)
        if old_root is not None and (old_root / "sema").exists():
            shutil.move(str(old_root / "sema"), str(dst))
        if stage_root is not None:
            _rmtree(stage_root)
        raise
    finally:
        if old_root is not None:
            _rmtree(old_root)

    if stash is not None:
        _rmtree(stash)
    if stage_root is not None:
        _rmtree(stage_root)

    git_ok = git_init(dst)

    adapter = _refresh_adapter(dst, project)
    pol = policy_mod.Policy.for_root(project)
    hosts = policy_mod.sync_hosts(project, policy=pol, help_text=HELP_TEXT)

    return {
        "project": str(project),
        "root": str(dst),
        "git": git_ok,
        "preserved": preserved,
        "backup": str(backup) if backup is not None else "",
        "adapters": hosts.get("adapters") or [],
        "adapter": adapter,
        "ignored": is_ignored(project),
        "gitignore_lines": GITIGNORE_LINES,
        "policy_sync": hosts,
    }


def _backup_installation(dst: Path) -> Path:
    """Полный локальный архив текущей установки перед обновлением.

    Включает рабочую копию и `.git` (историю, экспертизу, задачи, адаптер).
    Прежние архивы в `backups/` и кэши не дублируются; при сбое обновление
    отменяется до перемещения данных.
    """
    backups = dst / "backups" / "updates"
    existed = backups.exists()
    backups.mkdir(parents=True, exist_ok=True)
    base = f"update-{_stamp()}"
    archive = backups / f"{base}.zip"
    counter = 2
    while archive.exists():
        archive = backups / f"{base}-{counter}.zip"
        counter += 1
    temp = backups / f".{archive.name}.tmp"
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for root, dirs, files in os.walk(dst, topdown=True, followlinks=False):
                root_path = Path(root)
                dirs[:] = sorted(
                    name
                    for name in dirs
                    if not (root_path / name).is_symlink()
                    and name not in ("__pycache__",)
                    and not (root_path == dst and name == "backups")
                )
                for name in sorted(files):
                    path = root_path / name
                    if path.is_symlink() or not path.is_file():
                        continue
                    if path.suffix in (".pyc", ".pyo"):
                        continue
                    try:
                        zf.write(path, path.relative_to(dst).as_posix())
                    except OSError as exc:
                        raise SemaError(
                            f"Не удалось прочитать {path.relative_to(dst).as_posix()}: {exc}"
                        ) from exc
        os.replace(temp, archive)
    except Exception as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        if not existed:
            try:
                backups.rmdir()
            except OSError:
                pass
        raise SemaError(
            f"Не удалось создать резервную копию перед обновлением — "
            f"переустановка отменена, проект не изменён: {exc}"
        ) from exc
    return archive


def _refresh_adapter(dst: Path, project: Path) -> dict:
    """Перегенерировать адаптер установленной копией, не ломая установку."""
    cli = dst / "core" / "cli.py"
    adapter_path = dst / "project" / "adapter.json"
    if not cli.exists():
        return {"path": str(adapter_path), "fresh": False, "reason": "нет core/cli.py"}
    try:
        env = dict(os.environ)
        env["SEMA_ROOT"] = str(dst)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [
                sys.executable,
                str(cli),
                "adapter",
                "refresh",
                "--target",
                str(project),
            ],
            cwd=str(project),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            shell=False,
            env=env,
            **no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"path": str(adapter_path), "fresh": False, "reason": f"ошибка запуска: {exc}"}
    if proc.returncode == 0 and adapter_path.exists():
        return {"path": str(adapter_path), "fresh": True, "reason": ""}
    detail = (proc.stderr or proc.stdout or "").strip().splitlines()
    reason = detail[-1] if detail else f"код {proc.returncode}"
    return {"path": str(adapter_path), "fresh": False, "reason": reason}


def _is_inside(path: Path, root: Path) -> bool:
    try:
        return path == root or root in path.parents
    except (OSError, ValueError):
        return False


def _assert_safe_paths(project: Path, src: Path, dst: Path) -> None:
    """Не даём установке выйти за проект или затереть собственный исходник."""
    project = project.resolve()
    src = src.resolve()
    dst = dst.resolve() if dst.exists() else (project / ".agents" / "sema").resolve()
    if project == Path(project.anchor):
        raise SemaError("Нельзя устанавливать SEMA в корень диска")
    if dst == project or not _is_inside(dst, project):
        raise SemaError(f"Каталог системы выходит за корень проекта: {dst}")
    if _is_inside(dst, src) or _is_inside(src, dst):
        raise SemaError(
            "Источник и каталог установки пересекаются. "
            "Запусти установку из отдельной копии SEMA."
        )
    agents = project / ".agents"
    if agents.is_symlink() or dst.is_symlink():
        raise SemaError("Символические ссылки в .agents запрещены: установка небезопасна")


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


def _stash_custom(dst: Path, stash: Path, src: Path) -> list[str]:
    """Сохраняет файлы, которых нет в исходной поставке (пользовательские)."""
    kept: list[str] = []
    for root, _dirs, files in os.walk(dst):
        for name in files:
            path = Path(root) / name
            rel = path.relative_to(dst)
            if path.is_symlink() or (src / rel).exists():
                continue
            target = stash / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
            kept.append(rel.as_posix())
    return kept


def _can_read(path: Path) -> bool:
    try:
        with open(path, "rb") as handle:
            handle.read(1)
        return True
    except OSError:
        return False


def _assert_readable(dst: Path) -> None:
    """До перемещения данных проверяем, что всё сохраняемое читается.

    Иначе копирование в новую версию упадёт уже после того, как старый каталог
    разобран, и проект останется без истории и экспертизы.
    """
    blocked: list[str] = []
    for rel in PRESERVE:
        source = dst / rel
        try:
            if source.is_symlink() or not source.exists():
                continue
            if source.is_dir():
                for root, _dirs, files in os.walk(source):
                    for name in files:
                        path = Path(root) / name
                        if path.is_symlink() or _can_read(path):
                            continue
                        blocked.append(path.relative_to(dst).as_posix())
            elif not _can_read(source):
                blocked.append(rel)
        except OSError:
            blocked.append(rel)
    if not blocked:
        return
    shown = "\n".join(f"  {item}" for item in blocked[:5])
    rest = f"\n  … ещё {len(blocked) - 5}" if len(blocked) > 5 else ""
    raise SemaError(
        "Не удалось прочитать сохранённые данные SEMA — переустановка отменена, "
        "проект не изменён.\n"
        "Обычно причина в правах доступа: файлы созданы другим пользователем "
        "или скопированы из резервной копии.\n"
        f"Файлы:\n{shown}{rest}\n"
        "Проверь права на эти файлы и повтори установку."
    )


def _rollback(dst: Path, stash: Path) -> bool:
    """Возвращает сохранённое на место переименованием, без чтения файлов.

    Чтение может быть запрещено (чужие права, «только чтение»), а переименование
    внутри тома работает. Возвращает False, если что-то вернуть не удалось.
    """
    ok = True
    for rel in PRESERVE:
        source = stash / rel
        try:
            if not source.exists() and not source.is_symlink():
                continue
        except OSError:
            ok = False
            continue
        target = dst / rel
        try:
            if target.is_symlink() or target.is_file():
                _remove_file(target)
            elif target.exists():
                _rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
        except OSError:
            ok = False
    custom = stash / "custom"
    if custom.exists():
        for root, _dirs, files in os.walk(custom):
            for name in files:
                source = Path(root) / name
                target = dst / source.relative_to(custom)
                try:
                    if target.exists():
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
                except OSError:
                    ok = False
    return ok


def _remove_file(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass
    path.unlink(missing_ok=True)


def _merge_tree(source: Path, target: Path) -> None:
    """Копирует дерево поверх существующего, снимая «только чтение» с целей."""
    target.mkdir(parents=True, exist_ok=True)
    for root, _dirs, files in os.walk(source):
        base = target / Path(root).relative_to(source)
        base.mkdir(parents=True, exist_ok=True)
        for name in files:
            src = Path(root) / name
            if src.is_symlink():
                continue
            dst = base / name
            if dst.exists():
                try:
                    os.chmod(dst, stat.S_IWRITE)
                except OSError:
                    pass
            shutil.copy2(src, dst)


def _restore_custom(dst: Path, source: Path) -> None:
    if not source.exists():
        return
    for root, _dirs, files in os.walk(source):
        for name in files:
            path = Path(root) / name
            rel = path.relative_to(source)
            target = dst / rel
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def _rmtree(path: Path) -> None:
    """Удаляет каталог, снимая защиту «только чтение» (git-паки в .git)."""
    if not path.exists():
        return
    for root, _dirs, files in os.walk(path):
        for name in files:
            full = os.path.join(root, name)
            if os.path.islink(full):
                continue
            try:
                os.chmod(full, stat.S_IWRITE)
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
        if rel == "expertise" and source.is_dir():
            _restore_expertise(target, source)
        elif rel == "agents/registry.json" and source.is_file():
            _restore_registry(target, source)
        elif rel == "config.json" and source.is_file():
            _restore_config(target, source)
        elif rel == "agents/profiles" and source.is_dir():
            _restore_profiles(target, source, dst / "backups" / _stamp())
        elif source.is_dir():
            _merge_tree(source, target)
        else:
            shutil.copy2(source, target)


def _stamp() -> str:
    return now_iso().replace(":", "-").replace(" ", "_")


def _restore_profiles(target: Path, source: Path, backup_root: Path) -> None:
    """Системные профили обновляются, пользовательские сохраняются.

    Файл, который есть в свежей поставке, считается системным: старая версия
    уходит в `backups/<время>/profiles/`. Остальные профили не трогаем.
    """
    for root, _dirs, files in os.walk(source):
        for name in files:
            path = Path(root) / name
            rel = path.relative_to(source)
            fresh = target / rel
            if fresh.exists():
                if fresh.is_file() and read_text(fresh) != read_text(path):
                    backup = backup_root / rel
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, backup)
                continue
            fresh.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, fresh)


def _restore_expertise(target: Path, source: Path) -> None:
    """Сохраняет экспертизу проекта и изученные правила, не теряя новые файлы."""
    fresh_index = target / "index.md"
    fresh_text = read_text(fresh_index, "") if fresh_index.exists() else ""
    _merge_tree(source, target)
    old_text = read_text(target / "index.md", "") if (target / "index.md").exists() else ""
    merged = _merge_index(fresh_text, old_text)
    if merged != old_text:
        write_text(fresh_index, merged)


def _merge_index(fresh: str, old: str) -> str:
    """Объединяет строки таблицы индекса: свежие первыми, старые уникальные следом."""
    fresh = (fresh or "").rstrip()
    if not old.strip():
        return fresh + ("\n" if fresh else "")
    if not fresh:
        return old.rstrip() + "\n"
    fresh_keys = {key for key, _line in _index_rows(fresh)}
    extra = [line for key, line in _index_rows(old) if key not in fresh_keys]
    if not extra:
        return fresh + "\n"
    return fresh + "\n" + "\n".join(extra) + "\n"


def _index_rows(text: str) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if not cells or not cells[0] or cells[0].lower() == "id":
            continue
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        rows.append((cells[0].lower(), line))
    return rows


def _restore_registry(target: Path, source: Path) -> None:
    fresh = read_json(target, {}) or {}
    old = read_json(source, {}) or {}
    agents = list(old.get("agents") or [])
    known = {str(item.get("id")) for item in agents if isinstance(item, dict)}
    for item in fresh.get("agents") or []:
        if isinstance(item, dict) and str(item.get("id")) not in known:
            agents.append(item)
    merged = {
        "version": fresh.get("version", old.get("version", 1)),
        "agents": agents,
    }
    if merged == fresh:
        return
    write_json(target, merged)


def _restore_config(target: Path, source: Path) -> None:
    fresh = read_json(target, {}) or {}
    old = read_json(source, {}) or {}
    merged = _deep_merge(fresh, old)
    if merged == fresh:
        return
    write_json(target, merged)


def _deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result
