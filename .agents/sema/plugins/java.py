"""Адаптер-плагин Java/Kotlin: маркеры Maven/Gradle и компиляция Maven."""
from __future__ import annotations

from pathlib import Path

ID = "java"
TITLE = "Java/Kotlin"
VERSION = 1
ORDER = 60
CAPABILITIES = ("lint",)
EXTENSIONS = {".java": "java"}

MARKERS = ("pom.xml", "build.gradle", "build.gradle.kts")
PATTERNS = ("*.java",)
ENTRYPOINTS: tuple[str, ...] = ()
MIGRATIONS = ("migrations",)
SANDBOX_IMAGE = ""
POLICY_DENY: tuple[str, ...] = ()


def _skip_dirs() -> set[str]:
    import toolchain

    return toolchain.SKIP_DIRS


def _base(target: Path) -> Path:
    if any((target / name).exists() for name in MARKERS):
        return target
    try:
        children = sorted(
            item
            for item in target.iterdir()
            if item.is_dir() and item.name not in _skip_dirs() and not item.name.startswith(".")
        )
    except OSError:
        return target
    for child in children:
        if any((child / name).is_file() for name in MARKERS):
            return child
    return target


def detect(target: Path) -> bool:
    try:
        if any((target / name).exists() for name in MARKERS):
            return True
        for pattern in PATTERNS:
            if any(target.glob(pattern)):
                return True
        return False
    except OSError:
        return False


def locate(target: Path) -> list[Path]:
    """Корни компонентов плагина: корень цели или подкаталоги первого уровня."""
    if any((target / name).is_file() for name in MARKERS):
        return [target]
    roots: list[Path] = []
    skip = _skip_dirs()
    try:
        children = sorted(target.iterdir())
    except OSError:
        children = []
    for child in children:
        if child.is_symlink() or not child.is_dir() or child.name in skip or child.name.startswith("."):
            continue
        if any((child / name).is_file() for name in MARKERS):
            roots.append(child)
    if roots:
        return roots
    return [target] if detect(target) else []


def describe(target: Path, *, files=None, policy=None) -> dict:
    base = _base(target)
    migrations = next((name for name in MIGRATIONS if (base / name).is_dir()), "")
    return {
        "stack": ID,
        "manifest": {},
        "frameworks": [],
        "tests": {"framework": "", "command": ""},
        "linters": [],
        "entrypoints": [],
        "migrations": migrations,
        "sandbox_image": SANDBOX_IMAGE,
        "policy_deny": list(POLICY_DENY),
    }


def commands(target: Path, kind: str, adapter: dict, *, policy=None) -> list[dict]:
    import toolchain

    base = _base(target)
    cwd = {"cwd": str(base)} if base != target else {}
    result: list[dict] = []
    if kind == "lint" and toolchain.exe("mvn"):
        result.append(
            {
                "name": "mvn -q -DskipTests compile",
                "argv": (toolchain.exe("mvn") or []) + ["-q", "-DskipTests", "compile"],
                "kind": "lint",
                **cwd,
            }
        )
    return result
