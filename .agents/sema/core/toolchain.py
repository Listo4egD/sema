"""Универсальный раннер проверок и загрузки команд из адаптера/каталога плагинов.

Ядро не знает конкретных технологий: стек определяется каталогом `plugins/`,
команды берутся из сгенерированного `project/adapter.json` (если он актуален),
иначе — из каталога плагинов в памяти. Здесь остаются только общие операции:
запуск процесса, песочница, таймауты, классификация pass/fail/infra/skipped.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import plugins
from paths import load_config, no_window_kwargs, project_root

SKIP_DIRS = {
    ".git", ".agents", "node_modules", "vendor", "__pycache__", ".venv", "venv",
    "dist", "build", "target", ".idea", ".vscode", ".next", "coverage", "bin", "obj",
}

# Универсальные признаки сбоя окружения при ненулевом коде внешней команды.
# Технологические маркеры (например, движка или оболочки) живут в командах
# плагинов в полях infra_markers/fail_markers.
ENV_FAILURE_MARKERS = (
    "not recognized",
    "command not found",
)

CORE_TESTS_PARTS = (".agents", "sema", "core", "tests")
CORE_TESTS_REL = "/".join(CORE_TESTS_PARTS)
CORE_TESTS_TIMEOUT = 1800

RAW_LOG_MAX_LINES = 200
RAW_LOG_MAX_CHARS = 20000


def _regular_file(path: Path) -> bool:
    """Обычный файл внутри проекта: симлинки не разыменовываем."""
    try:
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def _core_tests_dir(target: Path) -> bool:
    """Проверить, что тесты ядра лежат внутри цели и не подменены симлинком."""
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
    """Команда самотестов SEMA: идёт на шаге test, если тесты ядра есть в цели."""
    if not _core_tests_dir(target):
        return None
    return {
        "name": f"unittest discover {CORE_TESTS_REL} (тесты ядра)",
        "argv": [sys.executable, "-m", "unittest", "discover", "-s", CORE_TESTS_REL, "-q"],
        "kind": "test",
        "timeout": CORE_TESTS_TIMEOUT,
    }


def detect_stack(target: Path, hint: str = "") -> str:
    return plugins.detect_stack(Path(target), hint)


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


def _powershell() -> list[str] | None:
    """Оболочка для сценариев PowerShell: Core, затем Windows PowerShell."""
    for name in ("pwsh", "powershell"):
        found = exe(name)
        if found:
            return found
    return None


def _policy_for(target: Path):
    try:
        import policy as policy_mod
    except Exception:
        return None
    base = project_root()
    try:
        resolved_target = Path(target).resolve()
        resolved_base = base.resolve()
        if not (resolved_target == resolved_base or resolved_base in resolved_target.parents):
            base = resolved_target
    except (OSError, ValueError):
        pass
    try:
        return policy_mod.Policy.for_root(base)
    except Exception:
        return None


def _with_component_cwd(command: dict, root: Path) -> dict:
    item = dict(command)
    if not item.get("cwd"):
        item["cwd"] = str(root)
    return item


def catalog_commands(
    target: Path,
    stack: str,
    kind: str,
    *,
    policy=None,
) -> list[dict]:
    """Команды проверки из каталога плагинов (без записи адаптера)."""
    target = Path(target)
    stack = (stack or "").strip().lower() or detect_stack(target)
    commands: list[dict] = []
    if stack and plugins.plugin(stack) is not None:
        roots = plugins.roots_for(stack, target)
        pol = policy if policy is not None else _policy_for(target)
        if len(roots) > 1:
            for root in roots:
                descriptor = plugins.describe(stack, root, policy=pol)
                for command in plugins.commands(
                    stack, root, kind, descriptor, policy=pol
                ):
                    if isinstance(command, dict):
                        commands.append(_with_component_cwd(command, root))
        else:
            plugin_target = (
                plugins.component_target(stack, target, roots[0]) if roots else target
            )
            descriptor = plugins.describe(stack, plugin_target, policy=pol)
            commands.extend(
                plugins.commands(stack, plugin_target, kind, descriptor, policy=pol)
            )
    if kind == "test":
        core_tests = _core_tests_command(target)
        if core_tests:
            commands.append(core_tests)
    return commands


def commands(
    target: Path,
    stack: str,
    kind: str,
    *,
    policy=None,
) -> list[dict]:
    """Команды проверки: из актуального адаптера проекта, иначе из каталога."""
    target = Path(target)
    stack = (stack or "").strip().lower() or detect_stack(target)
    try:
        import project_adapter

        data = project_adapter.fresh_for(target)
        if data is not None:
            selected_stack = stack or str(
                data.get("stack") or data.get("primary_stack") or ""
            ).strip().lower()
            found, saved = project_adapter.commands(data, kind, selected_stack)
            if found:
                return saved
    except Exception:
        pass
    return catalog_commands(target, stack, kind, policy=policy)


def linters(target: Path, stack: str, *, policy=None) -> list[dict]:
    return commands(target, stack, "lint", policy=policy)


def test_commands(target: Path, stack: str, *, policy=None) -> list[dict]:
    return commands(target, stack, "test", policy=policy)


def _docker_available() -> bool:
    return shutil.which("docker") is not None


_DOCKER_READY: bool | None = None


def docker_ready() -> bool:
    """Проверяет, доступен ли движок docker, без запуска контейнеров."""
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


def _docker_wrap(
    argv: list[str],
    target: Path,
    image: str,
    env: dict[str, str] | None = None,
) -> list[str]:
    mapped = list(argv)
    if mapped and Path(mapped[0]).is_absolute():
        if Path(mapped[0]).name.lower().startswith("python"):
            mapped[0] = "python"
        else:
            mapped[0] = Path(mapped[0]).name
    volume = f"{str(target).replace(chr(92), '/')}:/app"
    extra: list[str] = []
    for name, value in (env or {}).items():
        extra.extend(["-e", f"{name}={value}"])
    return ["docker", "run", "--rm", *extra, "-v", volume, "-w", "/app", image] + mapped


def _child_env(extra: dict[str, str] | None = None) -> dict[str, str] | None:
    """Окружение дочернего процесса без дублирующихся регистров на Windows.

    На Windows имена переменных регистронезависимы, и HTTPS_PROXY с https_proxy
    одновременно ломают PowerShell/Start-Process. Оставляем только верхний
    регистр. Дополнительные переменные из команды накладываются поверх.
    """
    if os.name != "nt":
        if not extra:
            return None
        env = dict(os.environ)
        env.update(extra)
        return env
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        if name.isupper():
            env[name] = value
    taken = {name.upper() for name in env}
    for name, value in os.environ.items():
        if name.upper() in taken:
            continue
        env[name] = value
    for name, value in (extra or {}).items():
        for existing in list(env):
            if existing.upper() == name.upper() and existing != name:
                del env[existing]
        env[name] = value
    return env


def _session_kwargs() -> dict:
    if os.name == "nt":
        return {}
    return {"start_new_session": True}


def _kill_tree(proc: subprocess.Popen) -> None:
    """Гасит всё дерево процессов: на Windows taskkill /T /F, на POSIX группу."""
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


def run_command(
    command: dict,
    target: Path,
    *,
    timeout: int | None = None,
    sandbox: str = "subprocess",
    image: str = "",
) -> dict:
    cfg = load_config()
    timeout = command.get("timeout") or timeout or int(cfg.get("command_timeout", 600))
    argv = list(command["argv"])
    mode = sandbox
    workdir = Path(command.get("cwd") or target)
    extra_env = command.get("env") if isinstance(command.get("env"), dict) else None

    if mode == "docker":
        if not _docker_available() or not image:
            mode = "subprocess"
        else:
            argv = _docker_wrap(argv, workdir, image, extra_env)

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
            cwd=str(workdir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            env=_child_env(extra_env),
            **no_window_kwargs(),
            **_session_kwargs(),
        )
        out, err = proc.communicate(timeout=timeout)
    except FileNotFoundError:
        result.update(code=127, status="infra", note="инструмент не найден")
        return result
    except subprocess.TimeoutExpired:
        if proc is not None:
            _kill_tree(proc)
            _reap(proc)
        result.update(code=124, status="infra", note=f"таймаут {timeout} с")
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
        status = _failure_status(result["out"], result["err"], command)
        if status == "infra":
            text = f"{result['out']}\n{result['err']}".lower()
            note = (
                "инструмент не найден или окружение недоступно"
                if "not recognized" in text or "command not found" in text
                else "сбой окружения"
            )
            result.update(status="infra", note=note)
        else:
            result["status"] = "fail"
    elif command.get("fail_if_output") and result["out"].strip():
        result.update(status="fail", note="команда вывела непустой вывод")
    return result


def _failure_status(
    out: str,
    err: str,
    command: dict | None = None,
) -> str:
    """Классификация ненулевого кода: маркеры команды сильнее env-маркеров."""
    text = f"{out}\n{err}".lower()
    payload = command if isinstance(command, dict) else {}
    fail_markers = payload.get("fail_markers") or ()
    if any(str(marker).lower() in text for marker in fail_markers if str(marker)):
        return "fail"
    infra_markers = list(payload.get("infra_markers") or ()) + list(ENV_FAILURE_MARKERS)
    if any(str(marker).lower() in text for marker in infra_markers if str(marker)):
        return "infra"
    return "fail"


def run_all(
    commands: list[dict],
    target: Path,
    *,
    sandbox: str = "subprocess",
    image: str = "",
) -> list[dict]:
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


def head(
    text: str,
    limit: int = RAW_LOG_MAX_LINES,
    max_chars: int = RAW_LOG_MAX_CHARS,
) -> str:
    """Начало длинного вывода: сохраняет первые строки в пределах лимитов."""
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
        "pass": "пройдено",
        "fail": "провалено",
        "infra": "сбой окружения",
        "skipped": "пропущено",
    }.get(status, status)
