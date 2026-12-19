"""Анализ проекта и генерация экспертизы под конкретный проект (команда init).

Анализ полностью детерминированный: без LLM, без сети, с ограничением по числу файлов.
Технологические подробности приходят из каталога `plugins/`; ядро считает только
общие метрики (файлы, строки, структура, инфраструктура) и компоненты проекта.
"""
from __future__ import annotations

import os
from pathlib import Path

import plugins
import policy as policy_mod
from paths import (
    EXPERTISE_DIR,
    INDEX_PATH,
    read_text,
    slug,
    today,
    write_text,
)
from state import SemaError
from toolchain import SKIP_DIRS, detect_stack

SOURCE_EXT = plugins.extensions()

TEST_DIRS = ("tests", "test", "spec", "__tests__", "e2e", "cypress", "features")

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


def _empty_description(stack: str = "") -> dict:
    return {
        "stack": stack,
        "manifest": {},
        "frameworks": [],
        "tests": {"framework": "", "command": ""},
        "linters": [],
        "entrypoints": [],
        "migrations": "",
        "sandbox_image": "",
        "policy_deny": [],
    }


def _component_roots(target: Path) -> list[tuple[str, Path]]:
    return plugins.component_roots(target)


def _components(target: Path, excluded: policy_mod.Policy | None) -> list[dict]:
    result: list[dict] = []
    for plugin_id, root in _component_roots(target):
        description = plugins.describe(
            plugin_id,
            plugins.component_target(plugin_id, target, root),
            policy=excluded,
        )
        try:
            relative = "." if root == target else root.relative_to(target).as_posix()
        except ValueError:
            relative = str(root)
        result.append(
            {
                "stack": plugin_id,
                "root": relative,
                "title": (plugins.plugin(plugin_id).title if plugins.plugin(plugin_id) else plugin_id),
                "description": description,
            }
        )
    return result


def _primary_component(components: list[dict], stack: str) -> dict | None:
    for item in components:
        if item.get("stack") == stack:
            return item
    return components[0] if components else None


def _source_language(path: Path) -> str:
    return SOURCE_EXT.get(path.suffix.lower(), "")


def _tests(target: Path, files: list[Path], description: dict) -> dict:
    dirs = [name for name in TEST_DIRS if (target / name).is_dir()]
    count = 0
    for path in files:
        name = path.name.lower()
        if not _source_language(path):
            continue
        if "test" in name or "spec" in name:
            count += 1
    described = description.get("tests") or {}
    return {
        "dirs": dirs,
        "count": count,
        "framework": str(described.get("framework") or ""),
        "command": str(described.get("command") or ""),
    }


def _top_dirs(target: Path, limit: int = 10) -> list[str]:
    result: list[str] = []
    try:
        for item in sorted(target.iterdir()):
            if item.is_dir() and item.name not in SKIP_DIRS and not item.name.startswith("."):
                result.append(item.name)
    except OSError:
        pass
    return result[:limit]


def _loc(target: Path, files) -> int:
    total = 0
    for index, path in enumerate(files):
        if index >= MAX_LOC_FILES or not _source_language(path):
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
        language = _source_language(path)
        if language:
            languages[language] = languages.get(language, 0) + 1
    languages = dict(sorted(languages.items(), key=lambda item: -item[1]))
    ext_counts = dict(sorted(ext_counts.items(), key=lambda item: -item[1])[:10])

    stack = detect_stack(target)
    if not stack and languages:
        stack = next(iter(languages))

    components = _components(target, excluded)
    primary = _primary_component(components, stack)
    description = (primary or {}).get("description") or _empty_description(stack)
    manifest = dict(description.get("manifest") or {})
    tests = _tests(target, all_files, description)
    frameworks = [str(item) for item in (description.get("frameworks") or []) if item]
    linters = [str(item) for item in (description.get("linters") or []) if item]
    entrypoints = [str(item) for item in (description.get("entrypoints") or []) if item]
    migrations = str(description.get("migrations") or "")

    code_dirs: dict[str, int] = {}
    for path in all_files:
        if _source_language(path) != stack:
            continue
        rel = path.relative_to(target)
        if len(rel.parts) > 1:
            code_dirs[rel.parts[0]] = code_dirs.get(rel.parts[0], 0) + 1
    code_dirs = dict(sorted(code_dirs.items(), key=lambda item: -item[1])[:5])

    infra = [name for name in INFRA_FILES if (target / name).exists()]
    if (target / ".github" / "workflows").is_dir():
        infra.append("github actions")

    shown_components: list[dict] = []
    for item in components:
        descriptor = item.get("description") or {}
        shown_components.append(
            {
                "stack": item["stack"],
                "root": item["root"],
                "title": item["title"],
                "primary": item is primary,
                "manifest": descriptor.get("manifest") or {},
                "frameworks": list(descriptor.get("frameworks") or []),
                "tests": descriptor.get("tests") or {},
                "linters": list(descriptor.get("linters") or []),
                "entrypoints": list(descriptor.get("entrypoints") or []),
                "migrations": descriptor.get("migrations") or "",
            }
        )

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
        "linters": linters,
        "dirs": _top_dirs(target),
        "code_dirs": code_dirs,
        "entrypoints": entrypoints,
        "infra": infra,
        "migrations": migrations,
        "docs": [name for name in ("README.md", "README.rst", "docs") if (target / name).exists()],
        "ci": "github actions" if "github actions" in infra else "",
        "components": shown_components,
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
    components = a.get("components") or []
    if len(components) > 1:
        preview = ", ".join(f"{item['root']} ({item['stack']})" for item in components)
        lines.append(f"Компоненты: {preview}")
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
