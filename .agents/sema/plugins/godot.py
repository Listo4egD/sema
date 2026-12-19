"""Адаптер-плагин Godot: project.godot, бандл движка, GUT и гейты build.ps1."""
from __future__ import annotations

import re
from pathlib import Path

ID = "godot"
TITLE = "Godot"
VERSION = 1
ORDER = 70
CAPABILITIES = ("lint", "test")
EXTENSIONS = {".gd": "godot"}

GODOT_MARKER = "project.godot"
# Бандл движка в проекте: tools/godot-<версия>; tools/godot-templates не движок.
GODOT_BUNDLE_DIR = re.compile(r"godot-\d[\w.\-]*", re.IGNORECASE)
GODOT_ARCHIVE_SUFFIXES = {".zip", ".tpz", ".7z", ".tar", ".gz"}
# Гейты godot идут дедлайнами внутри build.ps1 и экспортируют сборку, поэтому
# общий command_timeout для них мал.
GODOT_GATES_TIMEOUT = 1800
# Признаки сбоя окружения при ненулевом коде внешней команды: это не провал
# кода, поэтому классифицируется как infra (решение пользователя), а не fail.
GODOT_INFRA_MARKERS = (
    "not recognized",
    "command not found",
    "export template",
    "start-process",
)
# Признаки настоящего провала тестов: они сильнее признаков окружения.
GODOT_FAIL_MARKERS = (
    "script error",
    "assertion failed",
    "assert failed",
    "failed assert",
    "missing markers",
    "not reported",
    "tests failed",
)
ENTRYPOINTS: tuple[str, ...] = ()
MIGRATIONS: tuple[str, ...] = ()
SANDBOX_IMAGE = ""
# export_presets.cfg может содержать пути и пароли экспортных пресетов.
POLICY_DENY = ("export_presets.cfg",)


def _regular_file(path: Path) -> bool:
    """Обычный файл внутри проекта: симлинки не разыменовываем."""
    try:
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def _skip_dirs() -> set[str]:
    import toolchain

    return toolchain.SKIP_DIRS


def godot_project(target: Path) -> Path | None:
    """Каталог godot-проекта: корень либо подкаталог первого уровня с project.godot."""
    if _regular_file(target / GODOT_MARKER):
        return target
    try:
        children = sorted(target.iterdir())
    except OSError:
        return None
    skip = _skip_dirs()
    for child in children:
        if child.is_symlink() or not child.is_dir() or child.name in skip:
            continue
        if _regular_file(child / GODOT_MARKER):
            return child
    return None


def _godot_bundle(target: Path) -> Path | None:
    """Бандл движка внутри проекта: tools/godot-<версия> с исполняемым файлом.

    Когда адаптер вызывает плагин для корня компонента (`Prototype`), бандл
    обычно лежит рядом с ним в корне проекта, поэтому проверяем и родителя.
    """
    candidates = [target]
    if _regular_file(target / GODOT_MARKER):
        candidates.append(target.parent)
    for base in candidates:
        tools = base / "tools"
        if tools.is_symlink() or not tools.is_dir():
            continue
        try:
            entries = sorted(tools.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink() or not entry.is_dir():
                continue
            if not GODOT_BUNDLE_DIR.fullmatch(entry.name):
                continue
            try:
                binaries = [
                    item
                    for item in entry.iterdir()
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
    import toolchain

    return toolchain._powershell()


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
        "infra_markers": list(GODOT_INFRA_MARKERS),
        "fail_markers": list(GODOT_FAIL_MARKERS),
    }


def detect(target: Path) -> bool:
    try:
        if _regular_file(target / GODOT_MARKER):
            return True
        if godot_project(target) is not None:
            return True
        return any(target.glob("*.gd"))
    except OSError:
        return False


def locate(target: Path) -> list[Path]:
    """Корни компонентов godot: корень или подкаталоги первого уровня с project.godot."""
    if _regular_file(target / GODOT_MARKER):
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
        if _regular_file(child / GODOT_MARKER):
            roots.append(child)
    if roots:
        return roots
    return [target] if detect(target) else []


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def _manifest(target: Path) -> dict:
    project = godot_project(target)
    if project is None:
        return {}
    path = project / GODOT_MARKER
    if not path.exists():
        return {}
    text = _read_text(path)
    name = re.search(r'config/name="([^"]+)"', text)
    features = re.search(r"features=PackedStringArray\(([^)]*)\)", text)
    version = ""
    if features:
        numbers = re.findall(r'"(\d+\.\d+)"', features.group(1))
        version = numbers[0] if numbers else ""
    main_scene = re.search(r'run/main_scene="([^"]+)"', text)
    renderer = re.search(r'renderer/rendering_method="([^"]+)"', text)
    info = {
        "file": GODOT_MARKER,
        "manager": "",
        "name": name.group(1) if name else "",
        "runtime": version,
        "deps": 0,
        "dev_deps": 0,
        "packages": [],
        "main_scene": main_scene.group(1) if main_scene else "",
        "renderer": renderer.group(1) if renderer else "",
    }
    if project != target:
        try:
            info["dir"] = project.relative_to(target).as_posix()
        except ValueError:
            info["dir"] = str(project)
    return info


def _tests(target: Path) -> dict:
    framework = ""
    command = ""
    if godot_gut_dir(target) is not None:
        framework = "gut"
        command = (
            f"godot --headless --path {godot_project_path(target)} "
            "-s addons/gut/gut_cmdln.gd"
        )
    gates = godot_gates_info(target)
    if gates:
        framework = "гейты godot"
        command = (
            f"{shell_label(gates['shell'])} -NoProfile -NonInteractive "
            f"-ExecutionPolicy Bypass -File {gates['relative']}"
        )
    return {"framework": framework, "command": command}


def describe(target: Path, *, files=None, policy=None) -> dict:
    return {
        "stack": ID,
        "manifest": _manifest(target),
        "frameworks": [],
        "tests": _tests(target),
        "linters": [],
        "entrypoints": [],
        "migrations": "",
        "sandbox_image": SANDBOX_IMAGE,
        "policy_deny": list(POLICY_DENY),
    }


def commands(target: Path, kind: str, adapter: dict, *, policy=None) -> list[dict]:
    import toolchain

    result: list[dict] = []
    if kind == "lint":
        godot = toolchain.exe("godot") or toolchain.exe("godot4")
        if godot:
            result.append(
                {
                    "name": "godot --headless --quit",
                    "argv": godot
                    + ["--headless", "--path", godot_project_path(target), "--quit"],
                    "kind": "lint",
                }
            )
    elif kind == "test":
        godot = toolchain.exe("godot") or toolchain.exe("godot4")
        if godot and godot_gut_dir(target) is not None:
            result.append(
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
            result.append(gates)
    return result
