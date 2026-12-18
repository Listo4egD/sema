"""Анализ проекта и генерация экспертизы под конкретный проект (команда init).

Анализ полностью детерминированный: без LLM, без сети, с ограничением по числу файлов.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import policy as policy_mod
from paths import (
    EXPERTISE_DIR,
    INDEX_PATH,
    load_config,
    read_text,
    slug,
    today,
    write_text,
)
from state import SemaError
from toolchain import (
    SKIP_DIRS,
    detect_stack,
    godot_gates_info,
    godot_gut_dir,
    godot_project_path,
    shell_label,
)

SOURCE_EXT = {
    ".php": "php",
    ".go": "go",
    ".py": "python",
    ".js": "js",
    ".jsx": "js",
    ".ts": "js",
    ".tsx": "js",
    ".vue": "js",
    ".svelte": "js",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".cs": "csharp",
    ".rb": "ruby",
    ".c": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".swift": "swift",
    ".gd": "godot",
    ".sql": "sql",
    ".sh": "shell",
}

ENTRYPOINTS = (
    "artisan",
    "manage.py",
    "main.py",
    "app.py",
    "main.go",
    "bin/console",
    "public/index.php",
    "index.php",
    "src/main.ts",
    "src/index.js",
    "src/main.js",
    "Program.cs",
)

INFRA_FILES = (
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
    "Makefile",
    "justfile",
    ".gitlab-ci.yml",
)

LINTER_MARKERS = (
    (".eslintrc", "eslint"),
    (".eslintrc.json", "eslint"),
    (".eslintrc.js", "eslint"),
    (".eslintrc.cjs", "eslint"),
    ("eslint.config.js", "eslint"),
    ("eslint.config.mjs", "eslint"),
    ("tsconfig.json", "tsc"),
    ("phpstan.neon", "phpstan"),
    ("phpstan.neon.dist", "phpstan"),
    ("psalm.xml", "psalm"),
    (".php-cs-fixer.php", "php-cs-fixer"),
    (".php-cs-fixer.dist.php", "php-cs-fixer"),
    ("ruff.toml", "ruff"),
    (".ruff.toml", "ruff"),
    ("mypy.ini", "mypy"),
    (".golangci.yml", "golangci-lint"),
    (".golangci.yaml", "golangci-lint"),
    (".rubocop.yml", "rubocop"),
)

TEST_DIRS = ("tests", "test", "spec", "__tests__", "e2e", "cypress", "features")

MAX_FILES = 4000
MAX_LOC_FILES = 1500
MAX_LOC_BYTES = 200_000


def _walk(target: Path, limit: int = MAX_FILES):
    seen = 0
    for root, dirs, files in os.walk(target):
        dirs[:] = sorted(
            name for name in dirs if name not in SKIP_DIRS and not name.startswith(".")
        )
        for name in sorted(files):
            yield Path(root) / name
            seen += 1
            if seen >= limit:
                return


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


MANIFEST_FILES = {
    "php": ("composer.json",),
    "js": ("package.json",),
    "go": ("go.mod",),
    "python": ("pyproject.toml", "requirements.txt"),
    "rust": ("Cargo.toml",),
    "godot": ("project.godot",),
}


def _manifest_base(target: Path, stack: str) -> Path:
    """Каталог с манифестом стека: сам проект или один вложенный подпроект."""
    names = MANIFEST_FILES.get(stack, ())
    if any((target / name).is_file() for name in names):
        return target
    try:
        children = sorted(
            item
            for item in target.iterdir()
            if item.is_dir() and item.name not in SKIP_DIRS and not item.name.startswith(".")
        )
    except OSError:
        return target
    for child in children:
        if any((child / name).is_file() for name in names):
            return child
    return target


def _manifest_info(target: Path, stack: str) -> dict:
    base = _manifest_base(target, stack)
    info = _manifest_info_at(base, stack)
    if info and base != target:
        try:
            info["dir"] = base.relative_to(target).as_posix()
        except ValueError:
            info["dir"] = str(base)
    return info


def _manifest_info_at(target: Path, stack: str) -> dict:
    info: dict = {}
    if stack == "php" and (target / "composer.json").exists():
        data = _read_json(target / "composer.json")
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
    elif stack == "js" and (target / "package.json").exists():
        data = _read_json(target / "package.json")
        deps = dict(data.get("dependencies") or {})
        dev = dict(data.get("devDependencies") or {})
        engines = data.get("engines") or {}
        info = {
            "file": "package.json",
            "manager": "npm",
            "name": data.get("name") or "",
            "runtime": engines.get("node", ""),
            "deps": len(deps),
            "dev_deps": len(dev),
            "packages": list(deps) + list(dev),
            "scripts": data.get("scripts") or {},
        }
    elif stack == "go" and (target / "go.mod").exists():
        text = read_text(target / "go.mod")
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
    elif stack == "python":
        pyproject = target / "pyproject.toml"
        requirements = target / "requirements.txt"
        info = {"manager": "pip"}
        if pyproject.exists():
            text = read_text(pyproject)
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
            lines = [line.strip() for line in read_text(requirements).splitlines() if line.strip() and not line.startswith("#")]
            info.update(file="requirements.txt", deps=len(lines), packages=lines)
    elif stack == "rust" and (target / "Cargo.toml").exists():
        text = read_text(target / "Cargo.toml")
        info = {
            "file": "Cargo.toml",
            "manager": "cargo",
            "name": re.search(r'^name\s*=\s*"([^"]+)"', text, re.MULTILINE).group(1)
            if re.search(r'^name\s*=\s*"([^"]+)"', text, re.MULTILINE)
            else "",
            "deps": len(re.findall(r"^[\w-]+\s*=", text, re.MULTILINE)),
            "packages": re.findall(r"^([\w-]+)\s*=", text, re.MULTILINE),
        }
    elif stack == "godot" and (target / "project.godot").exists():
        text = read_text(target / "project.godot")
        name = re.search(r'config/name="([^"]+)"', text)
        features = re.search(r'features=PackedStringArray\(([^)]*)\)', text)
        version = ""
        if features:
            numbers = re.findall(r'"(\d+\.\d+)"', features.group(1))
            version = numbers[0] if numbers else ""
        main_scene = re.search(r'run/main_scene="([^"]+)"', text)
        renderer = re.search(r'renderer/rendering_method="([^"]+)"', text)
        info = {
            "file": "project.godot",
            "manager": "",
            "name": name.group(1) if name else "",
            "runtime": version,
            "deps": 0,
            "dev_deps": 0,
            "packages": [],
            "main_scene": main_scene.group(1) if main_scene else "",
            "renderer": renderer.group(1) if renderer else "",
        }
    return info


def _frameworks(target: Path, stack: str, packages: list[str]) -> list[str]:
    found: list[str] = []
    lower = {item.lower() for item in packages}
    if stack == "php":
        if (target / "artisan").exists() or "laravel/framework" in lower:
            found.append("laravel")
        if (target / "bin" / "console").exists() or "symfony/framework-bundle" in lower:
            found.append("symfony")
        if (target / "wp-config.php").exists():
            found.append("wordpress")
    elif stack == "js":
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
    elif stack == "python":
        for name, marker in (
            ("django", "django"),
            ("fastapi", "fastapi"),
            ("flask", "flask"),
        ):
            if marker in lower or (target / "manage.py").exists() and name == "django":
                found.append(name)
    elif stack == "go":
        for name, marker in (("gin", "gin-gonic/gin"), ("echo", "labstack/echo"), ("fiber", "gofiber/fiber")):
            if any(marker in item for item in lower):
                found.append(name)
    elif stack == "rust":
        if any("actix" in item or "axum" in item for item in lower):
            found.append("web")
    return found


def _tests(target: Path, stack: str, manifest: dict, files: list[Path]) -> dict:
    dirs = [name for name in TEST_DIRS if (target / name).is_dir()]
    count = 0
    for path in files:
        name = path.name.lower()
        if path.suffix.lower() not in SOURCE_EXT:
            continue
        if "test" in name or "spec" in name:
            count += 1

    framework = ""
    command = ""
    if stack == "php":
        if (target / "phpunit.xml").exists() or (target / "phpunit.xml.dist").exists() or (target / "vendor" / "bin" / "phpunit").exists():
            framework = "phpunit"
        if (target / "artisan").exists():
            framework = framework or "phpunit"
            command = "php artisan test"
        if framework == "phpunit" and not command:
            command = "vendor/bin/phpunit"
    elif stack == "js":
        packages = {item.lower() for item in manifest.get("packages", [])}
        if "vitest" in packages:
            framework = "vitest"
        elif "jest" in packages:
            framework = "jest"
        command = "npm test" if (manifest.get("scripts") or {}).get("test") else ""
    elif stack == "python":
        if (target / "pytest.ini").exists() or "[tool.pytest" in read_text(target / "pyproject.toml"):
            framework = "pytest"
        command = "python -m pytest -q" if framework == "pytest" else "python -m unittest discover -q"
    elif stack == "go":
        framework = "go test"
        command = "go test ./..."
    elif stack == "rust":
        framework = "cargo test"
        command = "cargo test"
    elif stack == "godot":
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

    return {"dirs": dirs, "count": count, "framework": framework, "command": command}


def _linters(target: Path) -> list[str]:
    found: list[str] = []
    for name, tool in LINTER_MARKERS:
        if (target / name).exists() and tool not in found:
            found.append(tool)
    return found


def _entrypoints(target: Path) -> list[str]:
    found = [name for name in ENTRYPOINTS if (target / name).exists()]
    if (target / "cmd").is_dir() and any((target / "cmd").rglob("main.go")):
        found.append("cmd/*/main.go")
    return found


def _top_dirs(target: Path, limit: int = 10) -> list[str]:
    result: list[str] = []
    try:
        for item in sorted(target.iterdir()):
            if item.is_dir() and item.name not in SKIP_DIRS and not item.name.startswith("."):
                result.append(item.name)
    except OSError:
        pass
    return result[:limit]


def _migrations(target: Path) -> str:
    candidates = (
        "database/migrations",
        "migrations",
        "db/migrate",
        "alembic",
        "prisma/migrations",
    )
    for name in candidates:
        if (target / name).is_dir():
            return name
    return ""


def _loc(target: Path, files) -> int:
    total = 0
    for index, path in enumerate(files):
        if index >= MAX_LOC_FILES or path.suffix not in SOURCE_EXT:
            continue
        try:
            if path.stat().st_size > MAX_LOC_BYTES:
                continue
            with path.open("rb") as handle:
                total += sum(1 for _ in handle)
        except OSError:
            continue
    return total


def analyze(target: Path, *, excluded: policy_mod.Policy | None = None) -> dict:
    target = target.resolve()
    if not target.exists():
        raise SemaError(f"Каталог не найден: {target}")

    all_files = list(_walk(target))
    if excluded is not None:
        all_files = [path for path in all_files if not excluded.is_denied(path)]
    languages: dict[str, int] = {}
    ext_counts: dict[str, int] = {}
    for path in all_files:
        suffix = path.suffix.lower() or "(без расширения)"
        ext_counts[suffix] = ext_counts.get(suffix, 0) + 1
        language = SOURCE_EXT.get(path.suffix.lower())
        if language:
            languages[language] = languages.get(language, 0) + 1
    languages = dict(sorted(languages.items(), key=lambda item: -item[1]))
    ext_counts = dict(sorted(ext_counts.items(), key=lambda item: -item[1])[:10])

    stack = detect_stack(target)
    if not stack and languages:
        stack = next(iter(languages))

    code_dirs: dict[str, int] = {}
    for path in all_files:
        if SOURCE_EXT.get(path.suffix.lower()) != stack:
            continue
        rel = path.relative_to(target)
        if len(rel.parts) > 1:
            code_dirs[rel.parts[0]] = code_dirs.get(rel.parts[0], 0) + 1
    code_dirs = dict(sorted(code_dirs.items(), key=lambda item: -item[1])[:5])

    manifest = _manifest_info(target, stack)
    frameworks = _frameworks(target, stack, manifest.get("packages", []))
    tests = _tests(target, stack, manifest, all_files)
    infra = [name for name in INFRA_FILES if (target / name).exists()]
    if (target / ".github" / "workflows").is_dir():
        infra.append("github actions")

    return {
        "target": str(target),
        "name": manifest.get("name") or target.name,
        "slug": slug(manifest.get("name") or target.name, 30),
        "stack": stack or "",
        "languages": languages,
        "ext_counts": ext_counts,
        "files": len(all_files),
        "loc": _loc(target, all_files),
        "manifest": manifest,
        "frameworks": frameworks,
        "tests": tests,
        "linters": _linters(target),
        "dirs": _top_dirs(target),
        "code_dirs": code_dirs,
        "entrypoints": _entrypoints(target),
        "infra": infra,
        "migrations": _migrations(target),
        "docs": [name for name in ("README.md", "README.rst", "docs") if (target / name).exists()],
        "ci": "github actions" if "github actions" in infra else "",
    }


def _fmt_int(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def _stack_line(a: dict) -> str:
    manifest = a["manifest"]
    parts = [a["stack"] or "не определён"]
    if manifest.get("runtime"):
        parts.append(str(manifest["runtime"]))
    if a["frameworks"]:
        parts.append(", ".join(a["frameworks"]))
    if manifest.get("manager") and manifest["manager"] != a["stack"]:
        parts.append(manifest["manager"])
    if manifest.get("deps"):
        deps = f"зависимостей {manifest['deps']}"
        if manifest.get("dev_deps"):
            deps += f" (+{manifest['dev_deps']} dev)"
        parts.append(deps)
    return " · ".join(parts)


def render_analysis(a: dict) -> str:
    stack_line = f"Стек: {_stack_line(a)} · файлов {_fmt_int(a['files'])}"
    if a["loc"]:
        stack_line += f" · ~{_fmt_int(a['loc'])} строк"
    lines = [
        f"Анализ: {a['target']}",
        stack_line,
    ]
    if not a["stack"] and a.get("ext_counts"):
        preview = ", ".join(f"{ext} {count}" for ext, count in a["ext_counts"].items())
        lines.append(f"Файлы: {preview}")
    if a["manifest"].get("dir"):
        lines.append(
            f"Подпроект: {a['manifest']['dir']} ({a['manifest'].get('file')})"
        )
    if a["code_dirs"]:
        preview = ", ".join(f"{name} — {count}" for name, count in a["code_dirs"].items())
        lines.append(f"Код: {preview}")
    tests = a["tests"]
    if tests.get("framework") or tests.get("dirs"):
        test_line = f"Тесты: {tests.get('framework') or 'не определены'}"
        if tests.get("dirs"):
            test_line += f" ({', '.join(tests['dirs'])}, файлов {tests['count']})"
        if tests.get("command"):
            test_line += f" · `{tests['command']}`"
        lines.append(test_line)
    else:
        lines.append("Тесты: не найдены")
    lines.append(f"Линтеры: {', '.join(a['linters']) if a['linters'] else 'нет'}")
    if a["dirs"]:
        lines.append(f"Структура: {', '.join(a['dirs'])}")
    if a["entrypoints"]:
        lines.append(f"Вход: {', '.join(a['entrypoints'])}")
    if a["infra"]:
        lines.append(f"Инфраструктура: {', '.join(a['infra'])}")
    if a["migrations"]:
        lines.append(f"Миграции: {a['migrations']}")
    return "\n".join(lines)


# --------------------------------------------------------------- proposals
def proposals(a: dict) -> list[dict]:
    items: list[dict] = []
    stack = a["stack"]
    project_rel = "project.md"
    items.append(
        {
            "rel": project_rel,
            "kind": "project",
            "action": "update" if (EXPERTISE_DIR / project_rel).exists() else "create",
            "title": "профиль проекта",
            "why": "стек, структура, команды проверок, конвенции",
        }
    )
    if stack:
        rel = f"programming/{stack}.md"
        exists = (EXPERTISE_DIR / rel).exists()
        items.append(
            {
                "rel": rel,
                "kind": "stack",
                "action": "exists" if exists else "create",
                "title": f"экспертиза {stack}",
                "why": "правила для стека" if not exists else "уже есть — не трогаем",
            }
        )
        test_rel = f"testing/{stack}.md"
        test_exists = (EXPERTISE_DIR / test_rel).exists()
        if a["tests"].get("framework") or a["tests"].get("dirs"):
            items.append(
                {
                    "rel": test_rel,
                    "kind": "testing",
                    "action": "exists" if test_exists else "create",
                    "title": f"тестирование {stack}",
                    "why": "как запускать тесты в этом проекте",
                }
            )
    return items


def render_proposals(a: dict, items: list[dict]) -> str:
    lines = ["Предлагаю:", ""]
    index = 1
    for item in items:
        if item["action"] == "exists":
            lines.append(f"{index}. {item['rel']} — уже есть, пропускаю")
        else:
            verb = "создать" if item["action"] == "create" else "обновить"
            lines.append(f"{index}. {item['rel']} — {verb}: {item['why']}")
        index += 1

    irrelevant = _irrelevant_files(a)
    if irrelevant:
        lines.append("")
        lines.append(f"Не относятся к проекту (оставляю как есть): {', '.join(irrelevant)}")
    return "\n".join(lines)


def _irrelevant_files(a: dict) -> list[str]:
    used = {(a["stack"] or "").lower()}
    result: list[str] = []
    for path in sorted((EXPERTISE_DIR / "programming").glob("*.md")):
        if path.stem in ("general",) or path.stem in used:
            continue
        result.append(f"programming/{path.name}")
    return result


# ------------------------------------------------------------------ apply
def _rule_story(a: dict) -> list[str]:
    facts: list[str] = []
    manifest = a["manifest"]
    stack_text = a["stack"] or "не определён"
    if manifest.get("runtime"):
        stack_text += f" {manifest['runtime']}"
    if a["frameworks"]:
        stack_text += f", фреймворк {', '.join(a['frameworks'])}"
    facts.append(f"[Стек]: {stack_text}.")
    if manifest.get("manager"):
        deps = f", зависимостей {manifest.get('deps', 0)}"
        facts.append(f"[Пакеты]: менеджер {manifest['manager']}{deps}.")
    if a["dirs"]:
        facts.append(f"[Структура]: {', '.join(a['dirs'])}.")
    if a["manifest"].get("dir"):
        facts.append(
            f"[Подпроект]: манифест {a['manifest'].get('file')} в {a['manifest']['dir']}."
        )
    if a["code_dirs"]:
        preview = ", ".join(f"{name} — {count}" for name, count in a["code_dirs"].items())
        facts.append(f"[Код]: {preview} файлов.")
    if a["entrypoints"]:
        facts.append(f"[Точки входа]: {', '.join(a['entrypoints'])}.")
    tests = a["tests"]
    if tests.get("framework"):
        line = f"[Тесты]: {tests['framework']}"
        if tests.get("dirs"):
            line += f", каталоги {', '.join(tests['dirs'])}"
        if tests.get("command"):
            line += f", запуск `{tests['command']}`"
        facts.append(line + ".")
    if a["linters"]:
        facts.append(f"[Проверки]: {', '.join(a['linters'])}.")
    if a["migrations"]:
        facts.append(f"[Миграции]: изменения схемы — только через {a['migrations']}.")
    if a["infra"]:
        facts.append(f"[Инфраструктура]: {', '.join(a['infra'])}.")
    return facts


def _project_doc(a: dict) -> str:
    lines = [f"# Экспертиза: проект {a['name']}", "", "## 👍 Практики"]
    for fact in _rule_story(a):
        lines.append(f"* {fact} `← init, {today()}, вес 1`")
    lines.extend(["", "## 👎 Анти-паттерны", ""])
    return "\n".join(lines).rstrip() + "\n"


def _stack_doc(a: dict) -> str:
    lines = [f"# Экспертиза: {a['stack']}", "", "## 👍 Практики"]
    manifest = a["manifest"]
    if manifest.get("runtime"):
        lines.append(f"* [Версия]: проект на {a['stack']} {manifest['runtime']}. `← init, {today()}, вес 1`")
    if manifest.get("dir"):
        lines.append(f"* [Расположение]: проект в {manifest['dir']}, манифест {manifest.get('file')}. `← init, {today()}, вес 1`")
    if a["code_dirs"]:
        preview = ", ".join(f"{name} — {count}" for name, count in a["code_dirs"].items())
        lines.append(f"* [Код]: {preview} файлов. `← init, {today()}, вес 1`")
    if manifest.get("main_scene"):
        lines.append(f"* [Точка входа]: главная сцена {manifest['main_scene']}. `← init, {today()}, вес 1`")
    if manifest.get("renderer"):
        lines.append(f"* [Рендерер]: {manifest['renderer']}. `← init, {today()}, вес 1`")
    if manifest.get("manager"):
        lines.append(f"* [Пакеты]: зависимости через {manifest['manager']}. `← init, {today()}, вес 1`")
    if a["frameworks"]:
        lines.append(f"* [Фреймворк]: {', '.join(a['frameworks'])}. `← init, {today()}, вес 1`")
    if a["linters"]:
        lines.append(f"* [Проверки]: {', '.join(a['linters'])}. `← init, {today()}, вес 1`")
    lines.extend(["", "## 👎 Анти-паттерны", ""])
    return "\n".join(lines).rstrip() + "\n"


def _testing_doc(a: dict) -> str:
    lines = [f"# Экспертиза: тестирование {a['stack']}", "", "## 👍 Практики"]
    tests = a["tests"]
    if tests.get("framework"):
        lines.append(f"* [Фреймворк]: {tests['framework']}. `← init, {today()}, вес 1`")
    if tests.get("command"):
        lines.append(f"* [Запуск]: `{tests['command']}` из корня проекта. `← init, {today()}, вес 1`")
    if tests.get("dirs"):
        lines.append(f"* [Расположение]: тесты в {', '.join(tests['dirs'])}. `← init, {today()}, вес 1`")
    lines.extend(["", "## 👎 Анти-паттерны", ""])
    return "\n".join(lines).rstrip() + "\n"


def _index_row(item: dict, a: dict) -> dict:
    if item["kind"] == "project":
        return {
            "id": f"project-{a['slug']}",
            "domain": "project",
            "stack": "—",
            "tags": "архитектура, структура, проект",
            "file": item["rel"],
            "about": f"профиль проекта {a['name']}",
        }
    if item["kind"] == "testing":
        return {
            "id": f"test-{a['stack']}",
            "domain": "testing",
            "stack": a["stack"],
            "tags": f"тесты, {a['stack']}",
            "file": item["rel"],
            "about": f"тесты проекта на {a['stack']}",
        }
    return {
        "id": f"prog-{a['stack']}",
        "domain": "programming",
        "stack": a["stack"],
        "tags": a["stack"],
        "file": item["rel"],
        "about": f"правила для {a['stack']}",
    }


def _add_index_rows(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    lines = read_text(INDEX_PATH).rstrip("\n").splitlines()
    existing = set()
    for line in lines:
        if line.strip().startswith("|"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if cells:
                existing.add(cells[0])
    new_lines = []
    for row in rows:
        if row["id"] in existing:
            continue
        new_lines.append(
            f"| {row['id']} | {row['domain']} | {row['stack']} | "
            f"{row['tags']} | {row['file']} | {row['about']} |"
        )
    if not new_lines:
        return []
    table_lines = [index for index, line in enumerate(lines) if line.strip().startswith("|")]
    insert_at = table_lines[-1] + 1
    lines[insert_at:insert_at] = new_lines
    write_text(INDEX_PATH, "\n".join(lines) + "\n")
    return new_lines


def apply(a: dict, items: list[dict], *, force: bool = False) -> dict:
    created: list[str] = []
    updated: list[str] = []
    skipped: list[str] = []
    index_rows: list[dict] = []

    writers = {
        "project": _project_doc,
        "stack": _stack_doc,
        "testing": _testing_doc,
    }

    for item in items:
        path = EXPERTISE_DIR / item["rel"]
        if item["action"] == "exists":
            skipped.append(item["rel"])
            continue
        if path.exists() and not force:
            skipped.append(item["rel"])
            continue
        write_text(path, writers[item["kind"]](a))
        (updated if item["action"] == "update" else created).append(item["rel"])
        index_rows.append(_index_row(item, a))

    index_added = _add_index_rows(index_rows)
    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "index_added": index_added,
    }
