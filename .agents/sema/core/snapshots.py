"""Снапшоты попыток, откат, форк и git-операции внутри репозитория системы."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import policy as policy_mod
from paths import (
    SEMA_ROOT,
    load_config,
    no_window_kwargs,
    now_iso,
    read_json,
    sha256_file,
    write_json,
)
from state import SemaError, Task

IGNORE_DIRS = {
    ".git", ".agents", "node_modules", "vendor", "__pycache__", ".venv", "venv",
    "dist", "build", "target", ".idea", ".vscode", ".next", "coverage",
}
IGNORE_FILES = {".DS_Store", "Thumbs.db"}


def iter_files(target: Path, policy: policy_mod.Policy | None = None):
    for root, dirs, files in os.walk(target):
        dirs[:] = sorted(directory for directory in dirs if directory not in IGNORE_DIRS)
        for name in sorted(files):
            if name in IGNORE_FILES:
                continue
            path = Path(root) / name
            if not path.is_file():
                continue
            if policy is not None and policy.is_denied(path):
                continue
            yield path


def git_available() -> bool:
    return shutil.which("git") is not None


def git_run(args: list[str], cwd: Path) -> subprocess.CompletedProcess | None:
    if not git_available():
        return None
    env = dict(os.environ)
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    ):
        env.pop(key, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        return subprocess.run(
            ["git", "-C", str(cwd)] + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            shell=False,
            env=env,
            **no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _own_git(root: Path) -> bool:
    """True, только если в root лежит собственный репозиторий, а не git проекта."""
    if not (root / ".git").exists():
        return False
    result = git_run(["rev-parse", "--show-toplevel"], root)
    if not result or result.returncode != 0:
        return False
    try:
        top = Path(result.stdout.strip()).resolve()
    except (OSError, ValueError):
        return False
    return top == root.resolve()


def git_init(root: Path) -> bool:
    if not git_available():
        return False
    # Собственный репозиторий системы, а не родительский git проекта.
    if (root / ".git").exists():
        return _own_git(root)
    init = git_run(["init"], root)
    if not init or init.returncode != 0:
        return False
    git_run(["add", "-A"], root)
    git_run(["commit", "-m", "sema: инициализация системы", "--no-gpg-sign"], root)
    return True


def git_commit(message: str) -> bool:
    if not git_available():
        return False
    root = SEMA_ROOT
    # Никогда не коммитим в родительский git проекта.
    if not _own_git(root):
        return False
    git_run(["add", "-A"], root)
    result = git_run(["commit", "-m", message, "--no-gpg-sign"], root)
    return bool(result and result.returncode == 0)


def _manifest_path(task: Task, attempt: int) -> Path:
    return task.path("snapshots", f"attempt-{attempt}", "manifest.json")


def _load_manifest(task: Task, attempt: int) -> dict | None:
    return read_json(_manifest_path(task, attempt), None)


def snapshot(task: Task, label: str = "") -> dict:
    cfg = load_config()
    target = task.target
    if not target.exists():
        raise SemaError(f"Цель не существует: {target}")
    attempt = max(int(task.state.get("attempt", 1)), 1)
    dest = task.path("snapshots", f"attempt-{attempt}")
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    max_file = int(cfg.get("snapshot_max_file_bytes", 2 * 1024 * 1024))
    max_total = int(cfg.get("snapshot_max_total_bytes", 20 * 1024 * 1024))
    total = 0
    entries: list[dict] = []
    skipped: list[str] = []
    pol = policy_mod.Policy.for_root(target)

    for path in iter_files(target, pol):
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > max_file or total + size > max_total:
            skipped.append(str(path.relative_to(target)))
            continue
        relative = path.relative_to(target)
        copy_to = dest / "files" / relative
        copy_to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, copy_to)
        total += size
        entries.append(
            {"path": relative.as_posix(), "size": size, "sha256": sha256_file(path)}
        )

    manifest = {
        "created": now_iso(),
        "attempt": attempt,
        "target": str(target),
        "label": label,
        "files": entries,
        "skipped": skipped,
        "total_bytes": total,
    }
    write_json(dest / "manifest.json", manifest)
    committed = git_commit(
        f"snapshot: {task.id} попытка {attempt}" + (f" ({label})" if label else "")
    )
    return {
        "attempt": attempt,
        "path": str(dest),
        "files": len(entries),
        "bytes": total,
        "skipped": skipped,
        "commit": committed,
    }


def rollback(task: Task, attempt: int, *, clean: bool = False) -> dict:
    manifest = _load_manifest(task, attempt)
    if not manifest:
        raise SemaError(f"Снапшот attempt-{attempt} не найден у задачи {task.id}")
    source = task.path("snapshots", f"attempt-{attempt}", "files")
    target = task.target
    restored: list[str] = []
    known = set()

    for entry in manifest.get("files", []):
        relative = entry["path"]
        known.add(relative)
        src = source / relative
        if not src.exists():
            continue
        dst = target / relative
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        restored.append(relative)

    removed: list[str] = []
    if clean:
        pol = policy_mod.Policy.for_root(target)
        for path in iter_files(target, pol):
            relative = path.relative_to(target).as_posix()
            if relative not in known:
                path.unlink()
                removed.append(relative)

    git_commit(f"rollback: {task.id} → попытка {attempt}")
    return {"restored": restored, "removed": removed, "attempt": attempt}


def fork(task: Task, attempt: int, new_id: str | None = None) -> str:
    source_snapshot = task.path("snapshots", f"attempt-{attempt}")
    if not source_snapshot.exists():
        raise SemaError(f"Снапшот attempt-{attempt} не найден у задачи {task.id}")

    base = (new_id or f"{task.id}-f").strip()
    candidate = base
    counter = 2
    while (task.dir.parent / candidate).exists():
        candidate = f"{base}{counter}"
        counter += 1

    new_dir = task.dir.parent / candidate
    (new_dir / "snapshots").mkdir(parents=True)
    shutil.copytree(source_snapshot, new_dir / "snapshots" / "attempt-0")

    state = dict(task.state)
    state.update(
        {
            "id": candidate,
            "title": f"{task.state.get('title', '')} (форк от {task.id}@{attempt})",
            "updated": now_iso(),
            "stage": "worker",
            "status": "active",
            "attempt": 0,
            "history": [
                {
                    "ts": now_iso(),
                    "stage": "worker",
                    "attempt": 0,
                    "status": "fork",
                    "note": f"форк от {task.id}, попытка {attempt}",
                }
            ],
        }
    )
    input_data = dict(task.input)
    input_data.update({"id": candidate, "forked_from": task.id, "forked_at_attempt": attempt})
    write_json(new_dir / "task.json", input_data)
    write_json(new_dir / "state.json", state)
    if (task.dir / "acceptance.md").exists():
        shutil.copy2(task.dir / "acceptance.md", new_dir / "acceptance.md")

    forked = Task(candidate)
    forked.save()
    git_commit(f"fork: {task.id}@{attempt} → {candidate}")
    return candidate
