"""Адаптер-плагин JS/TS: package.json, фреймворки, tsc/eslint и npm test."""
from __future__ import annotations

import json
from pathlib import Path

ID = "js"
TITLE = "JS/TS"
VERSION = 1
ORDER = 30
CAPABILITIES = ("lint", "test")
ALIASES = ("ts", "typescript", "javascript", "node", "nodejs")
EXTENSIONS = {
    ".js": "js",
    ".jsx": "js",
    ".ts": "js",
    ".tsx": "js",
    ".vue": "js",
    ".svelte": "js",
}

MARKERS = ("package.json", "tsconfig.json", "package-lock.json")
PATTERNS = ("*.js", "*.ts")
ENTRYPOINTS = ("src/main.ts", "src/index.js", "src/main.js")
MIGRATIONS = ("prisma/migrations", "migrations", "db/migrate")
SANDBOX_IMAGE = "node:22-slim"
POLICY_DENY: tuple[str, ...] = ()
ESLINT_MARKERS = (
    ".eslintrc",
    ".eslintrc.json",
    ".eslintrc.js",
    ".eslintrc.cjs",
    "eslint.config.js",
    "eslint.config.mjs",
)


def _skip_dirs() -> set[str]:
    import toolchain

    return toolchain.SKIP_DIRS


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _base(target: Path) -> Path:
    if (target / "package.json").exists():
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
        if (child / "package.json").is_file():
            return child
    return target


def _manifest(target: Path) -> dict:
    base = _base(target)
    path = base / "package.json"
    if not path.exists():
        return {}
    data = _read_json(path)
    deps = dict(data.get("dependencies") or {})
    dev = dict(data.get("devDependencies") or {})
    engines = data.get("engines") or {}
    info = {
        "file": "package.json",
        "manager": "npm",
        "name": data.get("name") or "",
        "runtime": engines.get("node", "") if isinstance(engines, dict) else "",
        "deps": len(deps),
        "dev_deps": len(dev),
        "packages": list(deps) + list(dev),
        "scripts": data.get("scripts") or {},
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
    lower = {item.lower() for item in packages}
    for name, marker in (
        ("next", "next"),
        ("react", "react"),
        ("vue", "vue"),
        ("svelte", "svelte"),
        ("nuxt", "nuxt"),
        ("express", "express"),
        ("nestjs", "@nestjs/core"),
        ("vite", "vite"),
    ):
        if marker in lower:
            found.append(name)
    return found


def _tests(manifest: dict) -> dict:
    packages = {item.lower() for item in manifest.get("packages", [])}
    framework = ""
    if "vitest" in packages:
        framework = "vitest"
    elif "jest" in packages:
        framework = "jest"
    command = "npm test" if (manifest.get("scripts") or {}).get("test") else ""
    return {"framework": framework, "command": command}


def describe(target: Path, *, files=None, policy=None) -> dict:
    base = _base(target)
    manifest = _manifest(base)
    entrypoints = [name for name in ENTRYPOINTS if (base / name).exists()]
    migrations = next((name for name in MIGRATIONS if (base / name).is_dir()), "")
    linters: list[str] = []
    markers = (
        (".eslintrc", "eslint"),
        (".eslintrc.json", "eslint"),
        (".eslintrc.js", "eslint"),
        (".eslintrc.cjs", "eslint"),
        ("eslint.config.js", "eslint"),
        ("eslint.config.mjs", "eslint"),
        ("tsconfig.json", "tsc"),
    )
    for name, tool in markers:
        if (base / name).exists() and tool not in linters:
            linters.append(tool)
    return {
        "stack": ID,
        "manifest": manifest,
        "frameworks": _frameworks(manifest.get("packages", [])),
        "tests": _tests(manifest),
        "linters": linters,
        "entrypoints": entrypoints,
        "migrations": migrations,
        "sandbox_image": SANDBOX_IMAGE,
        "policy_deny": list(POLICY_DENY),
    }


def _local_bin(target: Path, name: str) -> bool:
    """Есть ли локальный исполняемый файл пакета в node_modules/.bin."""
    base = target / "node_modules" / ".bin"
    return any((base / candidate).exists() for candidate in (name, f"{name}.cmd", f"{name}.ps1"))


def commands(target: Path, kind: str, adapter: dict, *, policy=None) -> list[dict]:
    import toolchain

    base = _base(target)
    cwd = {"cwd": str(base)} if base != target else {}
    result: list[dict] = []
    if kind == "lint":
        npx = toolchain.exe("npx")
        if npx and (base / "tsconfig.json").exists() and _local_bin(base, "tsc"):
            result.append(
                {
                    "name": "tsc --noEmit",
                    "argv": npx + ["--no-install", "tsc", "--noEmit"],
                    "kind": "lint",
                    **cwd,
                }
            )
        eslint_cfg = any((base / name).exists() for name in ESLINT_MARKERS)
        if npx and eslint_cfg and _local_bin(base, "eslint"):
            result.append(
                {
                    "name": "eslint .",
                    "argv": npx + ["--no-install", "eslint", "."],
                    "kind": "lint",
                    **cwd,
                }
            )
    elif kind == "test" and toolchain.exe("npm"):
        data = _read_json(base / "package.json")
        scripts = data.get("scripts")
        if isinstance(scripts, dict) and scripts.get("test"):
            result.append(
                {
                    "name": "npm test",
                    "argv": (toolchain.exe("npm") or []) + ["test", "--silent"],
                    "kind": "test",
                    **cwd,
                }
            )
    return result
