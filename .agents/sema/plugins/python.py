"""Адаптер-плагин Python: манифест, фреймворки, линтеры и тесты."""
from __future__ import annotations

import re
from pathlib import Path

ID = "python"
TITLE = "Python"
VERSION = 1
ORDER = 40
CAPABILITIES = ("lint", "test")
ALIASES = ("py",)
EXTENSIONS = {".py": "python"}

MARKERS = ("pyproject.toml", "requirements.txt", "setup.py", "manage.py")
PATTERNS = ("*.py",)
ENTRYPOINTS = ("manage.py", "main.py", "app.py")
MIGRATIONS = ("migrations", "alembic")
SANDBOX_IMAGE = "python:3.12-slim"
POLICY_DENY: tuple[str, ...] = ()


def _skip_dirs() -> set[str]:
    import toolchain

    return toolchain.SKIP_DIRS


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def _base(target: Path) -> Path:
    if (target / "pyproject.toml").exists() or (target / "requirements.txt").exists():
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
        if (child / "pyproject.toml").is_file() or (child / "requirements.txt").is_file():
            return child
    return target


def _manifest(target: Path) -> dict:
    base = _base(target)
    pyproject = base / "pyproject.toml"
    requirements = base / "requirements.txt"
    info: dict = {"manager": "pip"}
    if pyproject.exists():
        text = _read_text(pyproject)
        requires_python = re.search(r'requires-python\s*=\s*"([^"]+)"', text)
        deps = re.findall(r'^\s*"([\w.\-]+)', text, re.MULTILINE)
        info.update(
            file="pyproject.toml",
            runtime=requires_python.group(1) if requires_python else "",
            deps=len(deps),
            packages=deps,
        )
        if "[tool.poetry]" in text:
            info["manager"] = "poetry"
        elif "[tool.pdm]" in text:
            info["manager"] = "pdm"
    elif requirements.exists():
        lines = [
            line.strip()
            for line in _read_text(requirements).splitlines()
            if line.strip() and not line.startswith("#")
        ]
        info.update(file="requirements.txt", deps=len(lines), packages=lines)
    else:
        return {}
    if base != target:
        try:
            info["dir"] = base.relative_to(target).as_posix()
        except ValueError:
            info["dir"] = str(base)
    return info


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


def _frameworks(target: Path, packages: list[str]) -> list[str]:
    found: list[str] = []
    lower = {item.lower() for item in packages}
    for name, marker in (("django", "django"), ("fastapi", "fastapi"), ("flask", "flask")):
        if marker in lower or ((target / "manage.py").exists() and name == "django"):
            found.append(name)
    return found


def _tests(target: Path) -> dict:
    framework = ""
    if (target / "pytest.ini").exists() or "[tool.pytest" in _read_text(target / "pyproject.toml"):
        framework = "pytest"
    command = "python -m pytest -q" if framework == "pytest" else "python -m unittest discover -q"
    return {"framework": framework, "command": command}


def describe(target: Path, *, files=None, policy=None) -> dict:
    base = _base(target)
    manifest = _manifest(base)
    entrypoints = [name for name in ENTRYPOINTS if (base / name).exists()]
    migrations = next((name for name in MIGRATIONS if (base / name).is_dir()), "")
    markers = (("ruff.toml", "ruff"), (".ruff.toml", "ruff"), ("mypy.ini", "mypy"))
    linters = [
        tool for name, tool in markers if (base / name).exists() and tool
    ]
    linters = list(dict.fromkeys(linters))
    return {
        "stack": ID,
        "manifest": manifest,
        "frameworks": _frameworks(base, manifest.get("packages", [])),
        "tests": _tests(base),
        "linters": linters,
        "entrypoints": entrypoints,
        "migrations": migrations,
        "sandbox_image": SANDBOX_IMAGE,
        "policy_deny": list(POLICY_DENY),
    }


def commands(target: Path, kind: str, adapter: dict, *, policy=None) -> list[dict]:
    import sys

    import toolchain

    base = _base(target)
    cwd = {"cwd": str(base)} if base != target else {}
    result: list[dict] = []
    if kind == "lint":
        result.append(
            {
                "name": "compileall",
                "argv": [sys.executable, "-m", "compileall", "-q", "."],
                "kind": "lint",
                **cwd,
            }
        )
        if toolchain._has_module("ruff"):
            result.append(
                {
                    "name": "ruff check",
                    "argv": [sys.executable, "-m", "ruff", "check", "."],
                    "kind": "lint",
                    **cwd,
                }
            )
        if toolchain._has_module("mypy") and (
            (base / "mypy.ini").exists() or (base / "pyproject.toml").exists()
        ):
            result.append(
                {
                    "name": "mypy",
                    "argv": [sys.executable, "-m", "mypy", "."],
                    "kind": "lint",
                    **cwd,
                }
            )
    elif kind == "test":
        if toolchain._has_module("pytest"):
            result.append(
                {
                    "name": "pytest",
                    "argv": [sys.executable, "-m", "pytest", "-q"],
                    "kind": "test",
                    **cwd,
                }
            )
        else:
            result.append(
                {
                    "name": "unittest",
                    "argv": [sys.executable, "-m", "unittest", "discover", "-q"],
                    "kind": "test",
                    **cwd,
                }
            )
    return result
