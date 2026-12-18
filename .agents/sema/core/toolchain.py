"""Динамический пул линтеров и тестов + запуск в песочнице."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import signal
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

GODOT_MARKER = "project.godot"
# Бандл движка в проекте: tools/godot-<версия>; tools/godot-templates не движок.
GODOT_BUNDLE_DIR = re.compile(r"godot-\d[\w.\-]*", re.IGNORECASE)
GODOT_ARCHIVE_SUFFIXES = {".zip", ".tpz", ".7z", ".tar", ".gz"}
# Гейты godot идут дедлайнами внутри build.ps1 и экспортируют сборку, поэтому
# общий command_timeout для них мал.
GODOT_GATES_TIMEOUT = 1800
# Юнит-тесты ядра живут внутри целевого проекта: <проект>/.agents/sema/core/tests.
CORE_TESTS_PARTS = (".agents", "sema", "core", "tests")
CORE_TESTS_REL = "/".join(CORE_TESTS_PARTS)
# Набор тестов ядра поднимает CLI и копирует систему во временные каталоги,
# поэтому общий command_timeout для него мал.
CORE_TESTS_TIMEOUT = 1800
# Признаки сбоя окружения при ненулевом коде внешней команды: это не провал
# кода, поэтому классифицируется как infra (решение пользователя), а не fail.
ENV_FAILURE_MARKERS = (
    "not recognized",
    "command not found",
    "export template",
    "start-process",
)
# Признаки настоящего провала тестов: они сильнее признаков окружения.
TEST_FAILURE_MARKERS = (
    "script error",
    "assertion failed",
    "assert failed",
    "failed assert",
    "missing markers",
    "not reported",
    "tests failed",
)


def _regular_file(path: Path) -> bool:
    """Обычный файл внутри проекта: симлинки не разыменовываем."""
    try:
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def godot_project(target: Path) -> Path | None:
    """Каталог godot-проекта: корень либо подкаталог первого уровня с project.godot."""
    if _regular_file(target / GODOT_MARKER):
        return target
    try:
        children = sorted(target.iterdir())
    except OSError:
        return None
    for child in children:
        if child.is_symlink() or not child.is_dir() or child.name in SKIP_DIRS:
            continue
        if _regular_file(child / GODOT_MARKER):
            return child
    return None


def _godot_bundle(target: Path) -> Path | None:
    """Бандл движка внутри проекта: tools/godot-<версия> с исполняемым файлом."""
    tools = target / "tools"
    if tools.is_symlink() or not tools.is_dir():
        return None
    try:
        entries = sorted(tools.iterdir())
    except OSError:
        return None
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue
        if not GODOT_BUNDLE_DIR.fullmatch(entry.name):
            continue
        try:
            binaries = [
                item for item in entry.iterdir()
                if _regular_file(item)
                and item.name.lower().startswith("godot")
                and item.suffix.lower() not in GODOT_ARCHIVE_SUFFIXES
            ]
        except OSError:
            continue
        if binaries:
            return entry
    return None


def _powershell() -> list[str] | None:
    """Оболочка для .ps1: PowerShell Core, затем Windows PowerShell."""
    for name in ("pwsh", "powershell"):
        found = exe(name)
        if found:
            return found
    return None


def shell_label(shell: list[str]) -> str:
    """Короткое имя оболочки для команды в описании проекта."""
    command = shell[2] if len(shell) >= 3 and shell[1].lower() == "/c" else shell[0]
    return Path(command).stem.lower()


def godot_project_path(target: Path) -> str:
    """Путь к godot-проекту относительно корня цели: `.` или подкаталог."""
    project = godot_project(target)
    if project is None or project == target:
        return "."
    return project.relative_to(target).as_posix()


def godot_gut_dir(target: Path) -> Path | None:
    """Каталог аддона GUT внутри godot-проекта (корень или подкаталог)."""
    project = godot_project(target)
    if project is None:
        return None
    gut = project / "addons" / "gut"
    try:
        if gut.is_dir() and not gut.is_symlink():
            return gut
    except OSError:
        return None
    return None


def godot_gates_info(target: Path) -> dict | None:
    """Гейты godot-проекта: `<подпроект>/build.ps1` при бандле и оболочке."""
    project = godot_project(target)
    if project is None:
        return None
    script = project / "build.ps1"
    if not _regular_file(script) or _godot_bundle(target) is None:
        return None
    shell = _powershell()
    if not shell:
        return None
    return {
        "script": script,
        "relative": script.relative_to(target).as_posix(),
        "shell": shell,
    }


def _godot_gates(target: Path) -> dict | None:
    """Команда гейтов godot-проекта: единый источник для шага test и analyze."""
    info = godot_gates_info(target)
    if info is None:
        return None
    script = info["script"]
    shell = info["shell"]
    return {
        "name": f"{info['relative']} (гейты godot)",
        "argv": shell
        + ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        "kind": "test",
        "raw_log": True,
        "timeout": GODOT_GATES_TIMEOUT,
    }


def _core_tests_dir(target: Path) -> bool:
    """Каталог юнит-тестов ядра внутри проекта: без симлинков и без выхода наружу."""
    current = target
    for part in CORE_TESTS_PARTS:
        current = current / part
        try:
            if current.is_symlink():
                return False
        except OSError:
            return False
    try:
        if not current.is_dir():
            return False
        current.resolve().relative_to(target.resolve())
    except (OSError, ValueError):
        return False
    return True


def _core_tests_command(target: Path) -> dict | None:
    """Прогон юнит-тестов ядра SEMA: их падение валит шаг test.

    Команда идёт с cwd = корень целевого проекта, поэтому путь к тестам
    относительный: так лог в reports/tests-N.md остаётся читаемым.
    """
    if not _core_tests_dir(target):
        return None
    return {
        "name": f"unittest discover {CORE_TESTS_REL} (тесты ядра)",
        "argv": [sys.executable, "-m", "unittest", "discover", "-s", CORE_TESTS_REL, "-q"],
        "kind": "test",
        "timeout": CORE_TESTS_TIMEOUT,
    }


def detect_stack(target: Path, hint: str = "") -> str:
    hint = (hint or "").strip().lower()
    if hint in {name for name, _, _ in MARKERS}:
        return hint
    if not target.exists():
        return hint
    for name, files, patterns in MARKERS:
        if any((target / marker).exists() for marker in files):
            return name
    # Манифестов в корне нет: godot-проект может жить в подкаталоге (Prototype/).
    if godot_project(target) is not None:
        return "godot"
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
        if godot and godot_gut_dir(target) is not None:
            commands.append(
                {
                    "name": "gut (godot)",
                    "argv": godot
                    + [
                        "--headless",
                        "--path",
                        godot_project_path(target),
                        "-s",
                        "addons/gut/gut_cmdln.gd",
                    ],
                    "kind": "test",
                }
            )
        gates = _godot_gates(target)
        if gates:
            commands.append(gates)

    core_tests = _core_tests_command(target)
    if core_tests:
        commands.append(core_tests)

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


def _child_env() -> dict[str, str] | None:
    """Окружение дочернего процесса без дублей ключей разного регистра.

    На Windows окружение может содержать одновременно HTTPS_PROXY и https_proxy
    (наследие Git Bash), и PowerShell падает на Start-Process с ArgumentException.
    Оставляем по одному ключу на lower(name), предпочитая верхний регистр.
    Для не-Windows возвращаем None: дочерний процесс наследует окружение как раньше.
    """
    if os.name != "nt":
        return None
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        if name.isupper():
            env[name] = value
    taken = {name.upper() for name in env}
    for name, value in os.environ.items():
        if name.upper() in taken:
            continue
        env[name] = value
    return env


def _session_kwargs() -> dict:
    """На POSIX своя сессия: таймаут гасит всю группу процессов, а не один pid."""
    if os.name == "nt":
        return {}
    return {"start_new_session": True}


def _kill_tree(proc: subprocess.Popen) -> None:
    """Гасит всё дерево процессов: внуки не остаются сиротами при таймауте.

    На Windows дочерний процесс (например, Godot, запущенный оболочкой через
    Start-Process) живёт отдельно от прямого pid, поэтому бьём дерево через
    taskkill /T /F. Ошибки гашения не должны скрывать сам таймаут.
    """
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=30,
                shell=False,
                **no_window_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _reap(proc: subprocess.Popen) -> None:
    """Дожидается гибели процесса и закрывает трубы, не виснет на внуках."""
    try:
        proc.communicate(timeout=5)
        return
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    try:
        proc.wait(timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def run_command(command: dict, target: Path, *, timeout: int | None = None, sandbox: str = "subprocess", image: str = "") -> dict:
    cfg = load_config()
    timeout = command.get("timeout") or timeout or int(cfg.get("command_timeout", 600))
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
        "raw_log": bool(command.get("raw_log")),
    }
    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(target),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            env=_child_env(),
            **no_window_kwargs(),
            **_session_kwargs(),
        )
        out, err = proc.communicate(timeout=timeout)
    except FileNotFoundError:
        result.update(code=127, status="infra", note="команда не найдена")
        return result
    except subprocess.TimeoutExpired:
        if proc is not None:
            _kill_tree(proc)
            _reap(proc)
        result.update(code=124, status="infra", note=f"таймаут {timeout} c")
        return result
    except OSError as exc:
        if proc is not None and proc.poll() is None:
            _kill_tree(proc)
            _reap(proc)
        result.update(code=126, status="infra", note=f"ошибка запуска: {exc}")
        return result

    result["code"] = proc.returncode
    result["out"] = out or ""
    result["err"] = err or ""
    if proc.returncode != 0:
        status = _failure_status(result["out"], result["err"])
        if status == "infra":
            text = f"{result['out']}\n{result['err']}".lower()
            note = (
                "команда не найдена в окружении"
                if "not recognized" in text or "command not found" in text
                else "сбой окружения"
            )
            result.update(status="infra", note=note)
        else:
            result["status"] = "fail"
    elif command.get("fail_if_output") and result["out"].strip():
        result.update(status="fail", note="команда вернула замечания")
    return result


def _failure_status(out: str, err: str) -> str:
    """Ненулевой код: провал тестов важнее, иначе сбой окружения — infra."""
    text = f"{out}\n{err}".lower()
    if any(marker in text for marker in TEST_FAILURE_MARKERS):
        return "fail"
    if any(marker in text for marker in ENV_FAILURE_MARKERS):
        return "infra"
    return "fail"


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


RAW_LOG_MAX_LINES = 200
RAW_LOG_MAX_CHARS = 20000


def head(text: str, limit: int = RAW_LOG_MAX_LINES, max_chars: int = RAW_LOG_MAX_CHARS) -> str:
    """Первые строки сырого лога с пометкой об усечении и числом скрытых строк."""
    lines = (text or "").rstrip().splitlines()
    if len(lines) <= limit and sum(len(line) + 1 for line in lines) <= max_chars:
        return "\n".join(lines)
    kept: list[str] = []
    used = 0
    for line in lines[:limit]:
        cost = len(line) + 1
        if used + cost > max_chars:
            break
        kept.append(line)
        used += cost
    hidden = len(lines) - len(kept)
    return "\n".join(kept + [f"… (усечено: скрыто {hidden} строк)"])


def status_label(status: str) -> str:
    return {
        "pass": "успех",
        "fail": "провал",
        "infra": "ошибка окружения",
        "skipped": "нечего запускать",
    }.get(status, status)
