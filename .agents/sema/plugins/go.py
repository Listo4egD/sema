"""Адаптер-плагин Go: go.mod, фреймворки, gofmt/vet и go test."""
from __future__ import annotations

import re
from pathlib import Path

ID = "go"
TITLE = "Go"
VERSION = 1
ORDER = 20
CAPABILITIES = ("lint", "test")
ALIASES = ("golang",)
EXTENSIONS = {".go": "go"}

MARKERS = ("go.mod",)
PATTERNS = ("*.go",)
ENTRYPOINTS = ("main.go",)
MIGRATIONS = ("migrations", "db/migrate")
SANDBOX_IMAGE = "golang:1.23"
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
    if (target / "go.mod").exists():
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
        if (child / "go.mod").is_file():
            return child
    return target


def _manifest(target: Path) -> dict:
    base = _base(target)
    path = base / "go.mod"
    if not path.exists():
        return {}
    text = _read_text(path)
    version = re.search(r"^go\s+([\d.]+)", text, re.MULTILINE)
    module = re.search(r"^module\s+(\S+)", text, re.MULTILINE)
    requires = re.findall(r"^\s+([\w./-]+)\s+v", text, re.MULTILINE)
    info = {
        "file": "go.mod",
        "manager": "go modules",
        "name": module.group(1) if module else "",
        "runtime": version.group(1) if version else "",
        "deps": len(requires),
        "dev_deps": 0,
        "packages": requires,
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


def _frameworks(packages: list[str]) -> list[str]:
    found: list[str] = []
    lower = [item.lower() for item in packages]
    for name, marker in (("gin", "gin-gonic/gin"), ("echo", "labstack/echo"), ("fiber", "gofiber/fiber")):
        if any(marker in item for item in lower):
            found.append(name)
    return found


def describe(target: Path, *, files=None, policy=None) -> dict:
    base = _base(target)
    manifest = _manifest(base)
    entrypoints = [name for name in ENTRYPOINTS if (base / name).exists()]
    if (base / "cmd").is_dir() and any((base / "cmd").rglob("main.go")):
        entrypoints.append("cmd/*/main.go")
    migrations = next((name for name in MIGRATIONS if (base / name).is_dir()), "")
    linters = [
        "golangci-lint"
        if any((base / name).exists() for name in (".golangci.yml", ".golangci.yaml"))
        else None
    ]
    linters = [item for item in linters if item]
    return {
        "stack": ID,
        "manifest": manifest,
        "frameworks": _frameworks(manifest.get("packages", [])),
        "tests": {"framework": "go test", "command": "go test ./..."},
        "linters": linters,
        "entrypoints": entrypoints,
        "migrations": migrations,
        "sandbox_image": SANDBOX_IMAGE,
        "policy_deny": list(POLICY_DENY),
    }


def commands(target: Path, kind: str, adapter: dict, *, policy=None) -> list[dict]:
    import toolchain

    base = _base(target)
    cwd = {"cwd": str(base)} if base != target else {}
    result: list[dict] = []
    go = toolchain.exe("go")
    if not go:
        return result
    if kind == "lint":
        if toolchain.exe("gofmt"):
            result.append(
                {
                    "name": "gofmt -l .",
                    "argv": (toolchain.exe("gofmt") or []) + ["-l", "."],
                    "kind": "lint",
                    "fail_if_output": True,
                    **cwd,
                }
            )
        result.append(
            {
                "name": "go vet ./...",
                "argv": go + ["vet", "./..."],
                "kind": "lint",
                **cwd,
            }
        )
    elif kind == "test":
        result.append(
            {
                "name": "go test ./...",
                "argv": go + ["test", "./..."],
                "kind": "test",
                **cwd,
            }
        )
    return result
