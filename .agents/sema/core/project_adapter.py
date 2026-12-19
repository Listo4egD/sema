"""Сгенерированный адаптер проекта: детерминированные команды и границы.

Адаптер материализуется из установленного каталога плагинов в
`<SEMA_ROOT>/project/adapter.json`. Ядро исполняет записанные в нём команды и
политику; каталог плагинов используется только как запасной вариант в памяти,
если адаптер ещё не сгенерирован или устарел.

Провенанс (`provenance`) содержит версию схемы и отпечаток каталога плагинов,
поэтому после обновления SEMA адаптер можно обнаружить устаревшим и
перегенерировать командами `init --apply` или `adapter refresh`.
"""
from __future__ import annotations

import copy
from pathlib import Path

import plugins
from paths import SEMA_ROOT, now_iso, project_root, read_json, write_json
from state import SemaError

SCHEMA_VERSION = 1
PROJECT_DIR = SEMA_ROOT / "project"
ADAPTER_PATH = PROJECT_DIR / "adapter.json"
REL_PATH = "project/adapter.json"


def _resolved(path: Path | str) -> Path:
    try:
        return Path(path).expanduser().resolve()
    except OSError:
        return Path(path).expanduser().absolute()


def _default_policy(target: Path):
    try:
        import policy as policy_mod
    except Exception:
        return None
    base = project_root()
    try:
        target_resolved = _resolved(target)
        base_resolved = _resolved(base)
        if not (target_resolved == base_resolved or base_resolved in target_resolved.parents):
            base = target_resolved
    except (OSError, ValueError):
        base = target_resolved
    try:
        return policy_mod.Policy.for_root(base)
    except Exception:
        return None


def _display_name(name: str, root: Path, relative: str) -> str:
    """Показать путь команды относительно цели, сохраняя имена инструментов."""
    if relative == "." or not name:
        return name
    if name.startswith(relative + "/") or name.startswith(relative + "\\"):
        return name
    first = name.split(" ", 1)[0]
    try:
        path_like = "/" in first or "\\" in first or (root / first).exists()
    except OSError:
        path_like = "/" in first or "\\" in first
    return f"{relative}/{name}" if path_like else name


def _clean_command(command: dict, kind: str, root: Path, relative: str) -> dict:
    item = dict(command)
    item["argv"] = [str(part) for part in (item.get("argv") or [])]
    item["kind"] = str(item.get("kind") or kind)
    item.setdefault("name", " ".join(item["argv"]))
    item["name"] = _display_name(str(item["name"]), root, relative)
    if item.get("cwd"):
        item["cwd"] = str(item["cwd"])
    return item


def _component_roots(
    roots: list[tuple[str, Path]],
    stack: str,
) -> list[tuple[str, Path]]:
    primary = (stack or "").strip().lower()
    matching = [(pid, root) for pid, root in roots if pid == primary]
    if matching:
        first = matching[0]
        return [first] + [item for item in roots if item != first]
    return list(roots)


def build(target: Path, *, stack: str | None = None, policy=None) -> dict:
    """Собрать данные адаптера для цели, не записывая файл."""
    target = _resolved(target)
    if not target.exists():
        raise SemaError(f"Цель адаптера не существует: {target}")
    primary = (stack if stack is not None else plugins.detect_stack(target)) or ""
    primary = str(primary).strip().lower()
    roots = plugins.component_roots(target)
    if not primary and roots:
        primary = roots[0][0]
    ordered = _component_roots(roots, primary)

    pol = policy if policy is not None else _default_policy(target)
    components: list[dict] = []
    used_plugins: list[str] = []
    top_deny: list[str] = []
    images: dict[str, str] = {}

    for index, (plugin_id, root) in enumerate(ordered):
        found = plugins.plugin(plugin_id)
        if found is None:
            continue
        try:
            relative = "." if root == target else root.relative_to(target).as_posix()
        except ValueError:
            relative = str(root)
        plugin_target = plugins.component_target(plugin_id, target, root)
        descriptor = plugins.describe(plugin_id, plugin_target, policy=pol)
        capabilities: dict[str, list[dict]] = {}
        for kind in found.capabilities:
            try:
                commands = plugins.commands(
                    plugin_id,
                    plugin_target,
                    kind,
                    descriptor,
                    policy=pol,
                )
            except Exception:
                commands = []
            if kind == "test" and index == 0:
                try:
                    import toolchain

                    core_tests = toolchain._core_tests_command(target)
                except Exception:
                    core_tests = None
                if core_tests:
                    commands = list(commands) + [core_tests]
            capabilities[kind] = [
                _clean_command(command, kind, root, relative)
                for command in commands
                if isinstance(command, dict)
            ]
        image = str(descriptor.get("sandbox_image") or plugins.sandbox_image(plugin_id) or "")
        deny = [
            str(item)
            for item in (descriptor.get("policy_deny") or plugins.policy_patterns(plugin_id) or [])
            if item
        ]
        for item in deny:
            if item not in top_deny:
                top_deny.append(item)
        if image:
            images[plugin_id] = image
        if plugin_id not in used_plugins:
            used_plugins.append(plugin_id)
        component_id = plugin_id if relative == "." else f"{plugin_id}:{relative}"
        components.append(
            {
                "id": component_id,
                "stack": plugin_id,
                "plugin": f"{plugin_id}@{found.version}",
                "root": relative,
                "primary": index == 0,
                "title": found.title,
                "description": descriptor,
                "capabilities": capabilities,
                "sandbox": {"image": image},
                "policy": {"deny": deny},
            }
        )

    provenance = plugins.provenance(used_plugins)
    provenance["core"] = {"schema": SCHEMA_VERSION}
    return {
        "version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "target": str(target),
        "stack": primary,
        "primary_stack": primary,
        "provenance": provenance,
        "policy": {"deny": top_deny},
        "sandbox": {"images": images},
        "components": components,
    }


def save(data: dict, path: Path | None = None) -> Path:
    destination = Path(path) if path is not None else ADAPTER_PATH
    write_json(destination, data)
    return destination


def load(path: Path | None = None) -> dict | None:
    source = Path(path) if path is not None else ADAPTER_PATH
    data = read_json(source, None)
    return data if isinstance(data, dict) else None


def refresh(target: Path | None = None, *, stack: str | None = None, policy=None) -> dict:
    """Перегенерировать и сохранить адаптер проекта."""
    goal = _resolved(target) if target is not None else project_root()
    data = build(goal, stack=stack, policy=policy)
    save(data)
    return data


def stale_reason(data: dict) -> str:
    """Причина устаревания адаптера или пустая строка, если он актуален."""
    if not isinstance(data, dict):
        return "файл адаптера повреждён"
    if int(data.get("version") or 0) != SCHEMA_VERSION:
        return (
            f"версия схемы адаптера {data.get('version')!r} "
            f"не совпадает с {SCHEMA_VERSION}"
        )
    provenance = data.get("provenance")
    if not isinstance(provenance, dict):
        return "нет провенанса адаптера"
    core = provenance.get("core") or {}
    if isinstance(core, dict) and int(core.get("schema") or 0) not in (0, SCHEMA_VERSION):
        return "изменилась схема ядра"
    if provenance.get("catalog") != plugins.catalog_fingerprint():
        return "каталог плагинов изменился"
    for entry in provenance.get("plugins") or []:
        if not isinstance(entry, dict):
            continue
        found = plugins.plugin(str(entry.get("id") or ""))
        if found is None:
            return f"плагин {entry.get('id')} больше не установлен"
        if found.version != int(entry.get("version") or -1):
            return (
                f"плагин {found.id} обновлён: "
                f"{entry.get('version')} → {found.version}"
            )
        if entry.get("digest") and entry.get("digest") != found.digest:
            return f"код плагина {found.id} изменился"
    return ""


def target_matches(data: dict, target: Path | str) -> bool:
    """Совпадает ли цель с записанной в адаптере (без вложенных путей)."""
    try:
        recorded = _resolved(str(data.get("target") or ""))
        wanted = _resolved(target)
    except (OSError, ValueError):
        return False
    if recorded == wanted:
        return True
    return str(recorded).lower() == str(wanted).lower()


def covers(data: dict, target: Path | str) -> bool:
    """Относится ли адаптер к цели: сама цель, её родитель или подкаталог."""
    if target_matches(data, target):
        return True
    try:
        recorded = _resolved(str(data.get("target") or ""))
        wanted = _resolved(target)
    except (OSError, ValueError):
        return False
    return recorded in wanted.parents or wanted in recorded.parents


def fresh_for(target: Path | str, path: Path | None = None) -> dict | None:
    """Загрузить актуальный адаптер, только если он относится к цели."""
    data = load(path)
    if data is None:
        return None
    if stale_reason(data):
        return None
    if not covers(data, target):
        return None
    return data


def inspect(target: Path | str | None = None) -> dict:
    data = load()
    if data is None:
        return {"exists": False, "fresh": False, "reason": "адаптер не сгенерирован", "data": None}
    reason = stale_reason(data)
    matches = True if target is None else covers(data, target)
    if not matches and not reason:
        reason = "адаптер относится к другой цели"
    return {
        "exists": True,
        "fresh": not reason,
        "reason": reason,
        "target": data.get("target", ""),
        "data": data,
    }


def component(data: dict, stack: str = "") -> dict | None:
    components = [item for item in (data.get("components") or []) if isinstance(item, dict)]
    if not components:
        return None
    wanted = (stack or "").strip().lower()
    if wanted:
        matching = [item for item in components if str(item.get("stack") or "").lower() == wanted]
        if not matching:
            return None
        for item in matching:
            if item.get("primary"):
                return item
        return matching[0]
    for item in components:
        if item.get("primary"):
            return item
    return components[0]


def commands(data: dict, kind: str, stack: str = "") -> tuple[bool, list[dict]]:
    """Вернуть (найден_ли_компонент, команды) из адаптера."""
    item = component(data, stack)
    if item is None:
        return False, []
    capabilities = item.get("capabilities") or {}
    if not isinstance(capabilities, dict):
        return True, []
    selected = capabilities.get(kind)
    if not isinstance(selected, list):
        return True, []
    return True, [copy.deepcopy(entry) for entry in selected if isinstance(entry, dict)]


def image_for(data: dict, stack: str = "") -> str:
    item = component(data, stack)
    if item is not None:
        sandbox = item.get("sandbox") or {}
        if isinstance(sandbox, dict) and sandbox.get("image"):
            return str(sandbox["image"])
    images = (data.get("sandbox") or {}).get("images") or {}
    if isinstance(images, dict):
        return str(images.get((stack or "").strip().lower()) or "")
    return ""


def policy_patterns(data: dict | None) -> list[str]:
    if not isinstance(data, dict):
        return []
    policy = data.get("policy") or {}
    if not isinstance(policy, dict):
        return []
    return [str(item) for item in (policy.get("deny") or []) if item]
