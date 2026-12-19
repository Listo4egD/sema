"""Адаптер-плагин PHP: composer, Laravel/Symfony, php -l и тесты."""
from __future__ import annotations

import json
from pathlib import Path

ID = "php"
TITLE = "PHP"
VERSION = 1
ORDER = 10
CAPABILITIES = ("lint", "test")
EXTENSIONS = {".php": "php"}

MARKERS = ("composer.json",)
PATTERNS = ("*.php",)
ENTRYPOINTS = ("artisan", "bin/console", "public/index.php", "index.php")
MIGRATIONS = ("database/migrations",)
LINTER_MARKERS = (
    ("phpstan.neon", "phpstan"),
    ("phpstan.neon.dist", "phpstan"),
    ("psalm.xml", "psalm"),
    (".php-cs-fixer.php", "php-cs-fixer"),
    (".php-cs-fixer.dist.php", "php-cs-fixer"),
)
SANDBOX_IMAGE = "php:8.3-cli"
POLICY_DENY: tuple[str, ...] = ()


def _skip_dirs() -> set[str]:
    import toolchain

    return toolchain.SKIP_DIRS


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def _base(target: Path) -> Path:
    if (target / "composer.json").exists():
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
        if (child / "composer.json").is_file():
            return child
    return target


def _manifest(target: Path) -> dict:
    base = _base(target)
    path = base / "composer.json"
    if not path.exists():
        return {}
    data = _read_json(path)
    require = dict(data.get("require") or {})
    require_dev = dict(data.get("require-dev") or {})
    info = {
        "file": "composer.json",
        "manager": "composer",
        "name": data.get("name") or "",
        "runtime": require.get("php", ""),
        "deps": max(len(require) - 1, 0),
        "dev_deps": len(require_dev),
        "packages": list(require) + list(require_dev),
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


def _frameworks(target: Path, packages: list[str]) -> list[str]:
    found: list[str] = []
    lower = {item.lower() for item in packages}
    if (target / "artisan").exists() or "laravel/framework" in lower:
        found.append("laravel")
    if (target / "bin" / "console").exists() or "symfony/framework-bundle" in lower:
        found.append("symfony")
    if (target / "wp-config.php").exists():
        found.append("wordpress")
    return found


def _tests(target: Path, manifest: dict) -> dict:
    framework = ""
    command = ""
    if (
        (target / "phpunit.xml").exists()
        or (target / "phpunit.xml.dist").exists()
        or (target / "vendor" / "bin" / "phpunit").exists()
    ):
        framework = "phpunit"
    if (target / "artisan").exists():
        framework = framework or "phpunit"
        command = "php artisan test"
    if framework == "phpunit" and not command:
        command = "vendor/bin/phpunit"
    return {"framework": framework, "command": command}


def describe(target: Path, *, files=None, policy=None) -> dict:
    base = _base(target)
    manifest = _manifest(base)
    entrypoints = [name for name in ENTRYPOINTS if (base / name).exists()]
    migrations = next((name for name in MIGRATIONS if (base / name).is_dir()), "")
    linters = [
        tool for name, tool in LINTER_MARKERS if (base / name).exists() and tool
    ]
    linters = list(dict.fromkeys(linters))
    return {
        "stack": ID,
        "manifest": manifest,
        "frameworks": _frameworks(base, manifest.get("packages", [])),
        "tests": _tests(base, manifest),
        "linters": linters,
        "entrypoints": entrypoints,
        "migrations": migrations,
        "sandbox_image": SANDBOX_IMAGE,
        "policy_deny": list(POLICY_DENY),
    }


def _php_files(target: Path, limit: int = 40, policy=None) -> list[Path]:
    files: list[Path] = []
    skip = _skip_dirs()
    for root, dirs, names in __import__("os").walk(target):
        dirs[:] = [name for name in dirs if name not in skip]
        for name in names:
            if name.endswith(".php"):
                path = Path(root) / name
                if policy is not None and policy.is_denied(path):
                    continue
                files.append(path)
                if len(files) >= limit:
                    return files
    return files


def commands(target: Path, kind: str, adapter: dict, *, policy=None) -> list[dict]:
    import toolchain

    base = _base(target)
    cwd = {"cwd": str(base)} if base != target else {}
    result: list[dict] = []
    if kind == "lint" and toolchain.exe("php"):
        php = toolchain.exe("php") or []
        for path in _php_files(base, policy=policy):
            result.append(
                {
                    "name": f"php -l {path.relative_to(base)}",
                    "argv": php + ["-l", str(path)],
                    "kind": "lint",
                    **cwd,
                }
            )
    elif kind == "test":
        phpunit = base / "vendor" / "bin" / "phpunit"
        if phpunit.exists() and toolchain.exe("php"):
            result.append(
                {
                    "name": "phpunit",
                    "argv": (toolchain.exe("php") or []) + [str(phpunit)],
                    "kind": "test",
                    **cwd,
                }
            )
        elif (base / "artisan").exists() and toolchain.exe("php"):
            result.append(
                {
                    "name": "php artisan test",
                    "argv": (toolchain.exe("php") or []) + ["artisan", "test"],
                    "kind": "test",
                    **cwd,
                }
            )
    return result
