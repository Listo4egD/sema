"""Адаптер-плагин Rust: Cargo, фреймворки, cargo check/test."""
from __future__ import annotations

import re
from pathlib import Path

ID = "rust"
TITLE = "Rust"
VERSION = 1
ORDER = 50
CAPABILITIES = ("lint", "test")
EXTENSIONS = {".rs": "rust"}

MARKERS = ("Cargo.toml",)
PATTERNS = ("*.rs",)
ENTRYPOINTS: tuple[str, ...] = ()
MIGRATIONS = ("migrations",)
SANDBOX_IMAGE = ""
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
    if (target / "Cargo.toml").exists():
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
        if (child / "Cargo.toml").is_file():
            return child
    return target


def _manifest(target: Path) -> dict:
    base = _base(target)
    path = base / "Cargo.toml"
    if not path.exists():
        return {}
    text = _read_text(path)
    name = re.search(r'^name\s*=\s*"([^"]+)"', text, re.MULTILINE)
    packages = re.findall(r"^([\w-]+)\s*=", text, re.MULTILINE)
    info = {
        "file": "Cargo.toml",
        "manager": "cargo",
        "name": name.group(1) if name else "",
        "deps": len(packages),
        "packages": packages,
    }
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


def describe(target: Path, *, files=None, policy=None) -> dict:
    base = _base(target)
    manifest = _manifest(base)
    lower = {item.lower() for item in manifest.get("packages", [])}
    frameworks = ["web"] if any("actix" in item or "axum" in item for item in lower) else []
    migrations = next((name for name in MIGRATIONS if (base / name).is_dir()), "")
    return {
        "stack": ID,
        "manifest": manifest,
        "frameworks": frameworks,
        "tests": {"framework": "cargo test", "command": "cargo test"},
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
    cargo = toolchain.exe("cargo")
    if not cargo:
        return result
    if kind == "lint":
        result.append(
            {
                "name": "cargo check",
                "argv": cargo + ["check", "--quiet"],
                "kind": "lint",
                **cwd,
            }
        )
    elif kind == "test":
        result.append(
            {
                "name": "cargo test",
                "argv": cargo + ["test", "--quiet"],
                "kind": "test",
                **cwd,
            }
        )
    return result
