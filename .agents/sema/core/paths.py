"""Пути, конфигурация и общие утилиты SEMA.

Модуль намеренно без внешних зависимостей: работает на Windows, Linux, macOS.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

_env_root = os.environ.get("SEMA_ROOT")
SEMA_ROOT: Path = (
    Path(_env_root).expanduser().resolve()
    if _env_root
    else Path(__file__).resolve().parent.parent
)

CORE_DIR = SEMA_ROOT / "core"
EXPERTISE_DIR = SEMA_ROOT / "expertise"
# Архив правил, вытесненных из активных файлов по лимиту. В контекст не попадает,
# но остаётся в репозитории системы, чтобы знание не терялось.
ARCHIVE_DIR = EXPERTISE_DIR / ".archive"
AGENTS_DIR = SEMA_ROOT / "agents"
PROFILES_DIR = AGENTS_DIR / "profiles"
RUNS_DIR = SEMA_ROOT / "runs"
DOCS_DIR = SEMA_ROOT / "docs"
ADAPTERS_DIR = SEMA_ROOT / "adapters"
CONFIG_PATH = SEMA_ROOT / "config.json"
REGISTRY_PATH = AGENTS_DIR / "registry.json"
INDEX_PATH = EXPERTISE_DIR / "index.md"

DEFAULTS = {
    "version": 1,
    "max_attempts": 3,
    "context_files_max": 3,
    "context_lines_max": 80,
    "expertise_max_bytes": 65536,
    "expertise_max_rules": 120,
    "command_timeout": 600,
    "snapshot_max_file_bytes": 2097152,
    "snapshot_max_total_bytes": 20971520,
    "sandbox": {"mode": "auto", "images": {}},
}


def no_window_kwargs() -> dict:
    """На Windows не даём дочерним консольным процессам мигать окном."""
    if os.name != "nt":
        return {}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return {"creationflags": flags} if flags else {}

_PAIRS = (
    "а:a,б:b,в:v,г:g,д:d,е:e,ё:e,ж:zh,з:z,и:i,й:j,к:k,л:l,м:m,н:n,"
    "о:o,п:p,р:r,с:s,т:t,у:u,ф:f,х:h,ц:c,ч:ch,ш:sh,щ:sch,ъ:,ы:y,ь:,э:e,ю:ju,я:ja"
)
_TRANSLIT = dict(item.split(":", 1) for item in _PAIRS.split(","))


def ensure_utf8() -> None:
    """Принудительный UTF-8 в stdout/stderr (важно для Windows-консоли)."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            # В консоли Windows Python сам использует WriteConsoleW —
            # принудительный UTF-8 нужен только для пайпов (агенты, тесты).
            if stream.isatty():
                continue
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def project_root() -> Path:
    """Корень проекта, в который установлена система (`<проект>/.agents/sema`)."""
    return SEMA_ROOT.parent.parent


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def today() -> str:
    return dt.date.today().isoformat()


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(user, dict):
                for key, value in user.items():
                    if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                        merged = dict(cfg[key])
                        merged.update(value)
                        cfg[key] = merged
                    else:
                        cfg[key] = value
        except (OSError, json.JSONDecodeError):
            pass
    return cfg


def read_text(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return default


def write_text(path: Path, text: str) -> None:
    """Атомарная запись: недописанный файл не заменит рабочий."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        newline="\n",
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    try:
        with handle:
            handle.write(text)
        os.replace(handle.name, path)
    except Exception:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def slug(text: str, max_len: int = 40) -> str:
    lowered = text.lower()
    translit = "".join(_TRANSLIT.get(ch, ch) for ch in lowered)
    cleaned = re.sub(r"[^a-z0-9]+", "-", translit).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)[:max_len].strip("-")
    if not cleaned:
        cleaned = "task-" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:6]
    return cleaned


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_dirs() -> None:
    for path in (RUNS_DIR, PROFILES_DIR, EXPERTISE_DIR):
        path.mkdir(parents=True, exist_ok=True)
