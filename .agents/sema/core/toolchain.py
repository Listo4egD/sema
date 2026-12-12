"""Динамический пул линтеров и тестов + запуск в песочнице."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from paths import load_config, no_window_kwargs

SKIP_DIRS = {
    ".git", ".agents", "node_modules", "vendor", "__pycache__", ".venv", "venv",
    "dist", "build", "target", ".idea", ".vscode", ".next", "coverage", "bin", "obj",
}

MARKERS: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
    ("php", ("composer.json",), ("*.php",)),
    ("go", ("go.mod",), ("*.go",)),
    ("js", ("package.json", "tsconfig.json", "package-lock.json"), ("*.js", "*.ts")),
    ("python", ("pyproject.toml", "requirements.txt", "setup.py", "manage.py"), ("*.py",)),
    ("rust", ("Cargo.toml",), ("*.rs",)),
    ("java", ("pom.xml", "build.gradle", "build.gradle.kts"), ("*.java",)),
    ("godot", ("project.godot",), ("*.gd",)),
]


def detect_stack(target: Path, hint: str = "") -> str:
    hint = (hint or "").strip().lower()
    if hint in {name for name, _, _ in MARKERS}:
        return hint
    if not target.exists():
        return hint
    for name, files, patterns in MARKERS:
        if any((target / marker).exists() for marker in files):
            return name
    for name, _, patterns in MARKERS:
        for pattern in patterns:
            if any(target.glob(pattern)):
                return name
    return hint


def exe(name: str) -> list[str] | None:
    path = shutil.which(name)
    if not path:
        return None
    if os.name == "nt" and path.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", path]
    return [path]


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _local_bin(target: Path, name: str) -> bool:
    """Есть ли локально установленный бинарник проекта (node_modules/.bin)."""
    base = target / "node_modules" / ".bin"
    return any((base / candidate).exists() for candidate in (name, f"{name}.cmd", f"{name}.ps1"))


def _php_files(target: Path, limit: int = 40, policy=None) -> list[Path]:
    files: list[Path] = []
    for root, dirs, names in os.walk(target):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            if name.endswith(".php"):
                path = Path(root) / name
                if policy is not None and policy.is_denied(path):
                    continue
                files.append(path)
                if len(files) >= limit:
                    return files
    return files


def linters(target: Path, stack: str) -> list[dict]:
    commands: list[dict] = []
    stack = stack or detect_stack(target)
    try:
        import policy as policy_mod

        pol = policy_mod.Policy.for_root(target)
    except Exception:
        pol = None

    if stack == "php" and exe("php"):
        php = exe("php") or []
        for path in _php_files(target, policy=pol):
            commands.append({"name": f"php -l {path.relative_to(target)}", "argv": php + ["-l", str(path)], "kind": "lint"})
    elif stack == "go" and exe("go"):
        go = exe("go") or []
        if exe("gofmt"):
            commands.append({"name": "gofmt -l .", "argv": (exe("gofmt") or []) + ["-l", "."], "kind": "lint", "fail_if_output": True})
        commands.append({"name": "go vet ./...", "argv": go + ["vet", "./..."], "kind": "lint"})
    elif stack == "js":
        npx = exe("npx")
        if npx and (target / "tsconfig.json").exists() and _local_bin(target, "tsc"):
            commands.append({"name": "tsc --noEmit", "argv": npx + ["--no-install", "tsc", "--noEmit"], "kind": "lint"})
        eslint_cfg = any((target / name).exists() for name in (".eslintrc", ".eslintrc.json", ".eslintrc.js", ".eslintrc.cjs", "eslint.config.js", "eslint.config.mjs"))
        if npx and eslint_cfg and _local_bin(target, "eslint"):
            commands.append({"name": "eslint .", "argv": npx + ["--no-install", "eslint", "."], "kind": "lint"})
    elif stack == "python":
        commands.append({"name": "compileall", "argv": [sys.executable, "-m", "compileall", "-q", "."], "kind": "lint"})
        if _has_module("ruff"):
            commands.append({"name": "ruff check", "argv": [sys.executable, "-m", "ruff", "check", "."], "kind": "lint"})
        if _has_module("mypy") and ((target / "mypy.ini").exists() or (target / "pyproject.toml").exists()):
            commands.append({"name": "mypy", "argv": [sys.executable, "-m", "mypy", "."], "kind": "lint"})
    elif stack == "rust" and exe("cargo"):
        commands.append({"name": "cargo check", "argv": (exe("cargo") or []) + ["check", "--quiet"], "kind": "lint"})
    elif stack == "java" and exe("mvn"):
        commands.append({"name": "mvn -q -DskipTests compile", "argv": (exe("mvn") or []) + ["-q", "-DskipTests", "compile"], "kind": "lint"})
    elif stack == "godot":
        godot = exe("godot") or exe("godot4")
        if godot:
            commands.append(
                {
                    "name": "godot --headless --quit",
                    "argv": godot + ["--headless", "--path", ".", "--quit"],
                    "kind": "lint",
                }
            )

    return commands


def test_commands(target: Path, stack: str) -> list[dict]:
    stack = stack or detect_stack(target)
    commands: list[dict] = []

    if stack == "php":
        phpunit = target / "vendor" / "bin" / "phpunit"
        if phpunit.exists() and exe("php"):
            commands.append({"name": "phpunit", "argv": (exe("php") or []) + [str(phpunit)], "kind": "test"})
        elif (target / "artisan").exists() and exe("php"):
            commands.append({"name": "php artisan test", "argv": (exe("php") or []) + ["artisan", "test"], "kind": "test"})
    elif stack == "go" and exe("go"):
        commands.append({"name": "go test ./...", "argv": (exe("go") or []) + ["test", "./..."], "kind": "test"})
    elif stack == "js" and exe("npm"):
        package = target / "package.json"
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if isinstance(data.get("scripts"), dict) and data["scripts"].get("test"):
            commands.append({"name": "npm test", "argv": (exe("npm") or []) + ["test", "--silent"], "kind": "test"})
    elif stack == "python":
        if _has_module("pytest"):
            commands.append({"name": "pytest", "argv": [sys.executable, "-m", "pytest", "-q"], "kind": "test"})
        else:
            commands.append({"name": "unittest", "argv": [sys.executable, "-m", "unittest", "discover", "-q"], "kind": "test"})
    elif stack == "rust" and exe("cargo"):
        commands.append({"name": "cargo test", "argv": (exe("cargo") or []) + ["test", "--quiet"], "kind": "test"})
    elif stack == "godot":
        godot = exe("godot") or exe("godot4")
        if godot and (target / "addons" / "gut").exists():
            commands.append(
                {
                    "name": "gut (godot)",
                    "argv": godot
                    + ["--headless", "--path", ".", "-s", "addons/gut/gut_cmdln.gd"],
                    "kind": "test",
                }
            )

    return commands


def _docker_available() -> bool:
    return shutil.which("docker") is not None


_DOCKER_READY: bool | None = None


def docker_ready() -> bool:
    """Проверяет не только наличие docker, но и живость демона (с кэшем)."""
    global _DOCKER_READY
    if _DOCKER_READY is not None:
        return _DOCKER_READY
    if not _docker_available():
        _DOCKER_READY = False
        return False
    try:
        result = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            shell=False,
            **no_window_kwargs(),
        )
        _DOCKER_READY = result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _DOCKER_READY = False
    return _DOCKER_READY


def _docker_wrap(argv: list[str], target: Path, image: str) -> list[str]:
    mapped = list(argv)
    if mapped and Path(mapped[0]).is_absolute():
        if Path(mapped[0]).name.lower().startswith("python"):
            mapped[0] = "python"
        else:
            mapped[0] = Path(mapped[0]).name
    volume = f"{str(target).replace(chr(92), '/')}:/app"
    return ["docker", "run", "--rm", "-v", volume, "-w", "/app", image] + mapped


def run_command(command: dict, target: Path, *, timeout: int | None = None, sandbox: str = "subprocess", image: str = "") -> dict:
    cfg = load_config()
    timeout = timeout or int(cfg.get("command_timeout", 600))
    argv = list(command["argv"])
    mode = sandbox

    if mode == "docker":
        if not _docker_available() or not image:
            mode = "subprocess"
        else:
            argv = _docker_wrap(argv, target, image)

    result = {
        "name": command.get("name", " ".join(argv)),
        "argv": argv,
        "kind": command.get("kind", "lint"),
        "code": 0,
        "out": "",
        "err": "",
        "status": "pass",
        "note": "",
        "sandbox": mode,
    }
    try:
        completed = subprocess.run(
            argv,
            cwd=str(target),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
            **no_window_kwargs(),
        )
    except FileNotFoundError:
        result.update(code=127, status="infra", note="команда не найдена")
        return result
    except subprocess.TimeoutExpired:
        result.update(code=124, status="infra", note=f"таймаут {timeout} c")
        return result
    except OSError as exc:
        result.update(code=126, status="infra", note=f"ошибка запуска: {exc}")
        return result

    result["code"] = completed.returncode
    result["out"] = completed.stdout or ""
    result["err"] = completed.stderr or ""
    stderr_lower = result["err"].lower()
    if completed.returncode != 0 and ("not recognized" in stderr_lower or "command not found" in stderr_lower):
        result.update(status="infra", note="команда не найдена в окружении")
    elif completed.returncode != 0:
        result["status"] = "fail"
    elif command.get("fail_if_output") and result["out"].strip():
        result.update(status="fail", note="команда вернула замечания")
    return result


def run_all(commands: list[dict], target: Path, *, sandbox: str = "subprocess", image: str = "") -> list[dict]:
    results: list[dict] = []
    for command in commands:
        result = run_command(command, target, sandbox=sandbox, image=image)
        results.append(result)
        if result["status"] == "infra":
            break
    return results


def classify(results: list[dict]) -> str:
    if not results:
        return "skipped"
    if any(result["status"] == "infra" for result in results):
        return "infra"
    if any(result["status"] == "fail" for result in results):
        return "fail"
    if all(result["status"] == "pass" for result in results):
        return "pass"
    return "fail"


def tail(text: str, limit: int = 40) -> str:
    lines = (text or "").rstrip().splitlines()
    if len(lines) <= limit:
        return "\n".join(lines)
    return "\n".join([f"… (пропущено {len(lines) - limit} строк)"] + lines[-limit:])


def status_label(status: str) -> str:
    return {
        "pass": "успех",
        "fail": "провал",
        "infra": "ошибка окружения",
        "skipped": "нечего запускать",
    }.get(status, status)
