"""Сгенерированный адаптер проекта: детерминированные команды и границы.

Адаптер материализуется из установленного каталога плагинов в
`<SEMA_ROOT>/project/adapter.json`. Ядро исполняет записанные в нём команды и
политику; каталог плагинов используется только как запасной вариант в памяти,
если адаптер ещё не сгенерирован или устарел.

Провенанс (`provenance`) содержит версию схемы, версию и SHA-256 кода ядра, а
также версию и отпечаток каталога плагинов, поэтому после обновления SEMA адаптер
можно обнаружить устаревшим и перегенерировать командами `init --apply` или
`adapter refresh`.
"""
from __future__ import annotations

import copy
import hashlib
import re
from pathlib import Path

import plugins
from paths import SEMA_ROOT, now_iso, project_root, read_json, write_json
from state import SemaError

SCHEMA_VERSION = 1
CORE_VERSION = 1
FINDINGS_VERSION = 1
COMMAND_KINDS = ("lint", "test")
COMMAND_KEYS = frozenset(
    {
        "name",
        "argv",
        "kind",
        "cwd",
        "timeout",
        "fail_if_output",
        "raw_log",
        "infra_markers",
        "fail_markers",
        "env",
    }
)
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
STACK_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
IMAGE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]*$")
PROJECT_DIR = SEMA_ROOT / "project"
ADAPTER_PATH = PROJECT_DIR / "adapter.json"
REL_PATH = "project/adapter.json"


def _inside(path: Path, root: Path) -> bool:
    try:
        return path == root or root in path.parents
    except (OSError, ValueError):
        return False


def _resolved(path: Path | str) -> Path:
    try:
        return Path(path).expanduser().resolve()
    except OSError:
        return Path(path).expanduser().absolute()


def _unique(items: list[str]) -> list[str]:
    result: list[str] = []
    for item in items:
        if item and item not in result:
            result.append(item)
    return result


def core_digest() -> str:
    """Детерминированный отпечаток кода ядра (без тестов и кэша)."""
    root = SEMA_ROOT / "core"
    files: list[Path] = []
    if root.is_dir():
        for path in root.rglob("*.py"):
            try:
                relative = path.relative_to(root)
            except ValueError:
                continue
            if any(part in ("tests", "__pycache__") for part in relative.parts):
                continue
            try:
                if path.is_symlink() or not path.is_file():
                    continue
            except OSError:
                continue
            files.append(path)
    digest = hashlib.sha256()
    for path in sorted(files, key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        try:
            digest.update(path.read_bytes())
        except OSError:
            digest.update(b"<unreadable>")
        digest.update(b"\0")
    return digest.hexdigest()


def core_provenance() -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "version": CORE_VERSION,
        "digest": core_digest(),
    }


def empty_findings() -> dict:
    return {
        "version": FINDINGS_VERSION,
        "commands": {},
        "policy": {"deny": []},
        "sandbox": {"images": {}},
    }


def _normalize_markers(value, field: str) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise SemaError(f"{field}: ожидается список строк")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise SemaError(f"{field}: элементы должны быть непустыми строками")
        if "\x00" in item:
            raise SemaError(f"{field}: недопустимый символ NUL")
        result.append(item.strip())
    return result[:100]


def _normalize_env(value) -> dict[str, str]:
    if not isinstance(value, dict):
        raise SemaError("env: ожидается объект строковых переменных")
    result: dict[str, str] = {}
    for name, raw in value.items():
        if not isinstance(name, str) or not ENV_KEY.fullmatch(name):
            raise SemaError(f"env: недопустимое имя переменной {name!r}")
        if not isinstance(raw, str) or "\x00" in raw:
            raise SemaError(f"env.{name}: ожидается строка без NUL")
        if len(raw) > 4096:
            raise SemaError(f"env.{name}: слишком длинное значение")
        if len(result) >= 128:
            raise SemaError("env: слишком много переменных")
        result[name] = raw
    return result


def normalize_command(
    raw: dict,
    kind: str,
    *,
    target: Path | None = None,
) -> dict:
    """Проверить и нормализовать одну записанную команду проверки."""
    if not isinstance(raw, dict):
        raise SemaError("Команда должна быть JSON-объектом")
    unknown = sorted(set(raw) - COMMAND_KEYS)
    if unknown:
        raise SemaError(f"Неизвестные поля команды: {', '.join(unknown)}")
    argv_raw = raw.get("argv")
    if not isinstance(argv_raw, (list, tuple)) or not argv_raw:
        raise SemaError("argv: нужен непустой список аргументов")
    if len(argv_raw) > 256:
        raise SemaError("argv: слишком много аргументов")
    argv: list[str] = []
    for index, part in enumerate(argv_raw):
        if not isinstance(part, str) or "\x00" in part:
            raise SemaError(f"argv[{index}]: ожидается строка без NUL")
        if len(part) > 8192:
            raise SemaError(f"argv[{index}]: слишком длинный аргумент")
        if index == 0 and not part.strip():
            raise SemaError("argv[0]: пустой исполняемый файл")
        argv.append(part)
    declared_kind = raw.get("kind")
    if declared_kind not in (None, "", kind):
        raise SemaError(
            f"kind команды {declared_kind!r} не совпадает с выбранным {kind!r}"
        )

    name_raw = raw.get("name")
    if name_raw is None:
        name = " ".join(argv)
    elif isinstance(name_raw, str) and name_raw.strip():
        name = " ".join(name_raw.splitlines()).strip()
    else:
        raise SemaError("name: ожидается непустая строка")
    if len(name) > 500:
        raise SemaError("name: слишком длинное имя команды")

    item: dict = {"name": name, "argv": argv, "kind": kind}

    cwd_raw = raw.get("cwd")
    if cwd_raw is not None and cwd_raw != "":
        if not isinstance(cwd_raw, str) or "\x00" in cwd_raw or not cwd_raw.strip():
            raise SemaError("cwd: ожидается непустой путь")
        cwd = Path(cwd_raw).expanduser()
        if not cwd.is_absolute():
            if target is None:
                raise SemaError("cwd: относительный путь допустим только внутри цели")
            cwd = target / cwd
        try:
            cwd_resolved = cwd.resolve()
        except OSError as exc:
            raise SemaError(f"cwd: не удалось разрешить путь {cwd_raw}: {exc}") from exc
        if target is not None and not _inside(cwd_resolved, target):
            raise SemaError(f"cwd выходит за корень цели: {cwd_raw}")
        item["cwd"] = str(cwd_resolved)

    if "timeout" in raw and raw["timeout"] is not None:
        timeout = raw["timeout"]
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            raise SemaError("timeout: ожидается положительное целое число секунд")
        if timeout > 86400:
            raise SemaError("timeout: слишком большой (максимум 86400 секунд)")
        item["timeout"] = timeout
    for flag in ("fail_if_output", "raw_log"):
        if flag in raw:
            if not isinstance(raw[flag], bool):
                raise SemaError(f"{flag}: ожидается true или false")
            if raw[flag]:
                item[flag] = True
    for field in ("infra_markers", "fail_markers"):
        if field in raw and raw[field] is not None:
            markers = _normalize_markers(raw[field], field)
            if markers:
                item[field] = markers
    if "env" in raw and raw["env"] is not None:
        env = _normalize_env(raw["env"])
        if env:
            item["env"] = env
    return item


def _normalize_image(value, stack: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SemaError(f"Образ для стека {stack}: нужна непустая строка")
    image = value.strip()
    if len(image) > 255 or not IMAGE_REF.fullmatch(image):
        raise SemaError(f"Образ для стека {stack}: недопустимая ссылка {value!r}")
    return image


def normalize_findings(raw, *, target: Path | None = None) -> dict:
    """Проверить сохранённый блок находок агента."""
    result = empty_findings()
    if raw is None:
        return result
    if not isinstance(raw, dict):
        raise SemaError("findings: ожидается JSON-объект")
    version = raw.get("version", FINDINGS_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version != FINDINGS_VERSION:
        raise SemaError(f"findings: неподдерживаемая версия {version!r}")

    commands_raw = raw.get("commands") or {}
    if not isinstance(commands_raw, dict):
        raise SemaError("findings.commands: ожидается объект по компонентам")
    for component_id in sorted(str(key) for key in commands_raw):
        kind_map = commands_raw.get(component_id)
        if not isinstance(kind_map, dict):
            raise SemaError(f"findings.commands.{component_id}: ожидается объект")
        normalized_kinds: dict = {}
        for kind, entry in kind_map.items():
            kind_name = str(kind).strip().lower()
            if kind_name not in COMMAND_KINDS:
                raise SemaError(f"findings.commands.{component_id}.{kind}: вид проверки неизвестен")
            if not isinstance(entry, dict):
                raise SemaError(f"findings.commands.{component_id}.{kind_name}: ожидается объект")
            mode = str(entry.get("mode") or "append").strip().lower()
            if mode not in ("append", "replace"):
                raise SemaError(
                    f"findings.commands.{component_id}.{kind_name}: режим {mode!r} неизвестен"
                )
            raw_commands = entry.get("commands")
            if not isinstance(raw_commands, list):
                raise SemaError(
                    f"findings.commands.{component_id}.{kind_name}.commands: ожидается список"
                )
            normalized = [
                normalize_command(command, kind_name, target=target)
                for command in raw_commands
            ]
            normalized_kinds[kind_name] = {"mode": mode, "commands": normalized}
        if normalized_kinds:
            result["commands"][component_id] = normalized_kinds

    policy_raw = raw.get("policy") or {}
    if not isinstance(policy_raw, dict):
        raise SemaError("findings.policy: ожидается объект")
    deny_raw = policy_raw.get("deny") or []
    if not isinstance(deny_raw, (list, tuple)):
        raise SemaError("findings.policy.deny: ожидается список путей")
    deny: list[str] = []
    for item in deny_raw:
        if not isinstance(item, str) or not item.strip():
            raise SemaError("findings.policy.deny: элементы должны быть непустыми строками")
        if target is not None:
            import policy as policy_mod

            pattern = policy_mod.normalize_pattern(item, root=target)
        else:
            pattern = item.strip().replace("\\", "/")
        if pattern not in deny:
            deny.append(pattern)
    result["policy"]["deny"] = deny

    sandbox_raw = raw.get("sandbox") or {}
    if not isinstance(sandbox_raw, dict):
        raise SemaError("findings.sandbox: ожидается объект")
    images_raw = sandbox_raw.get("images") or {}
    if not isinstance(images_raw, dict):
        raise SemaError("findings.sandbox.images: ожидается объект по стекам")
    for raw_stack, raw_image in images_raw.items():
        stack = str(raw_stack).strip().lower()
        if not STACK_ID.fullmatch(stack):
            raise SemaError(f"findings.sandbox.images: недопустимый стек {raw_stack!r}")
        result["sandbox"]["images"][stack] = _normalize_image(raw_image, stack)
    return result


def findings_for_update(data: dict, goal: Path) -> dict:
    """Валидированные находки текущего адаптера для изменения."""
    return normalize_findings(data.get("findings"), target=goal)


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
    elif relative != ".":
        # Несколько компонентов одного стека получают свой корень при вызове
        # плагина, и команда без явного cwd всё равно должна исполняться в нём.
        item["cwd"] = str(root)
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


def build(
    target: Path,
    *,
    stack: str | None = None,
    policy=None,
    findings: dict | None = None,
) -> dict:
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
    normalized_findings = normalize_findings(findings, target=target)
    finding_commands = normalized_findings["commands"]
    finding_images = normalized_findings["sandbox"]["images"]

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
            capabilities[kind] = [
                _clean_command(command, kind, root, relative)
                for command in commands
                if isinstance(command, dict)
            ]

        component_id = plugin_id if relative == "." else f"{plugin_id}:{relative}"
        overrides = finding_commands.get(component_id) or {}
        for kind in COMMAND_KINDS:
            override = overrides.get(kind)
            if not isinstance(override, dict):
                continue
            recorded = [
                _clean_command(command, kind, root, relative)
                for command in (override.get("commands") or [])
                if isinstance(command, dict)
            ]
            if override.get("mode") == "replace":
                capabilities[kind] = recorded
            else:
                capabilities[kind] = list(capabilities.get(kind) or []) + recorded

        if index == 0:
            try:
                import toolchain

                core_tests = toolchain._core_tests_command(target)
            except Exception:
                core_tests = None
            if core_tests:
                core_command = dict(core_tests)
                core_command.setdefault("cwd", str(target))
                capabilities["test"] = list(capabilities.get("test") or []) + [
                    _clean_command(core_command, "test", root, relative)
                ]

        image = str(descriptor.get("sandbox_image") or plugins.sandbox_image(plugin_id) or "")
        if finding_images.get(plugin_id):
            image = finding_images[plugin_id]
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

    for stack_name, image in finding_images.items():
        images[stack_name] = image
    for item in normalized_findings["policy"]["deny"]:
        if item not in top_deny:
            top_deny.append(item)

    provenance = plugins.provenance(used_plugins)
    provenance["core"] = core_provenance()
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
        "findings": normalized_findings,
    }


def findings_warnings(data: dict) -> list[str]:
    """Записи находок, которые не удалось применить к компонентам адаптера."""
    warnings: list[str] = []
    components = [item for item in (data.get("components") or []) if isinstance(item, dict)]
    ids = {str(item.get("id") or ""): item for item in components}
    stacks = {str(item.get("stack") or "") for item in components}
    findings = normalize_findings(data.get("findings"))
    for component_id in sorted(findings["commands"]):
        if component_id not in ids:
            warnings.append(f"находки команд для неизвестного компонента {component_id}")
    for stack_name in sorted(findings["sandbox"]["images"]):
        if stack_name not in stacks:
            warnings.append(f"образ для стека {stack_name} не найден среди компонентов")
    return warnings


def save(data: dict, path: Path | None = None) -> Path:
    destination = Path(path) if path is not None else ADAPTER_PATH
    write_json(destination, data)
    return destination


def load(path: Path | None = None) -> dict | None:
    source = Path(path) if path is not None else ADAPTER_PATH
    data = read_json(source, None)
    return data if isinstance(data, dict) else None


def refresh(
    target: Path | None = None,
    *,
    stack: str | None = None,
    policy=None,
    findings: dict | None = None,
) -> dict:
    """Перегенерировать и сохранить адаптер, сохранив находки агента."""
    goal = _resolved(target) if target is not None else project_root()
    if findings is None:
        existing = load()
        if existing is not None and covers(existing, goal):
            findings = existing.get("findings")
    data = build(goal, stack=stack, policy=policy, findings=findings)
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
    try:
        normalize_findings(
            data.get("findings"),
            target=_resolved(str(data.get("target") or ".")),
        )
    except (SemaError, OSError, ValueError) as exc:
        return f"блок находок адаптера повреждён: {exc}"
    provenance = data.get("provenance")
    if not isinstance(provenance, dict):
        return "нет провенанса адаптера"
    core = provenance.get("core")
    if not isinstance(core, dict) or not core.get("digest"):
        return "нет провенанса ядра"
    try:
        core_schema = int(core.get("schema") or 0)
        core_version = int(core.get("version") or 0)
    except (TypeError, ValueError):
        return "провенанс ядра повреждён"
    if core_schema not in (0, SCHEMA_VERSION):
        return "изменилась схема ядра"
    if core_version != CORE_VERSION:
        return f"версия ядра обновилась: {core_version} → {CORE_VERSION}"
    if core.get("digest") != core_digest():
        return "код ядра изменился"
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


def _goal_from(data: dict, target: Path | str) -> Path:
    return _resolved(str(data.get("target") or target))


def _load_for_update(target: Path | str) -> dict:
    data = fresh_for(target)
    if data is None:
        data = refresh(Path(target))
    return data


def _canonical_stack(value: str) -> str:
    stack = str(value or "").strip().lower()
    if not stack:
        return ""
    return plugins.aliases().get(stack, stack)


def _component_id(item: dict) -> str:
    return str(item.get("id") or item.get("stack") or "")


def component_by_selector(data: dict, *, stack: str = "", component: str = "") -> dict:
    """Найти компонент адаптера по стеку и/или относительному корню."""
    components = [item for item in (data.get("components") or []) if isinstance(item, dict)]
    if not components:
        raise SemaError("В адаптере проекта нет компонентов")
    available = ", ".join(
        f"{item.get('root')} ({item.get('stack')})" for item in components
    )
    raw_component = str(component or "").strip()
    wanted_stack = _canonical_stack(stack)
    if raw_component:
        normalized = raw_component.replace("\\", "/")
        while normalized.startswith("./"):
            normalized = normalized[2:]
        normalized = normalized.strip("/") or "."
        matches = [
            item
            for item in components
            if (
                str(item.get("root") or "").replace("\\", "/").strip("/").lower()
                == normalized.lower()
                or _component_id(item).lower() == raw_component.lower()
            )
        ]
        if not matches:
            raise SemaError(
                f"Компонент {raw_component!r} не найден. Доступны: {available}"
            )
        if wanted_stack:
            matches = [
                item for item in matches if str(item.get("stack") or "") == wanted_stack
            ]
            if not matches:
                raise SemaError(
                    f"Компонент {raw_component!r} не относится к стеку {wanted_stack}. "
                    f"Доступны: {available}"
                )
        return matches[0]
    if wanted_stack:
        matches = [
            item for item in components if str(item.get("stack") or "") == wanted_stack
        ]
        if not matches:
            raise SemaError(
                f"Компонент со стеком {wanted_stack!r} не найден. Доступны: {available}"
            )
        for item in matches:
            if item.get("primary"):
                return item
        return matches[0]
    for item in components:
        if item.get("primary"):
            return item
    return components[0]


def _component_root(goal: Path, item: dict) -> Path:
    relative = str(item.get("root") or ".").replace("\\", "/").strip("/") or "."
    root = goal if relative == "." else (goal / relative).resolve()
    if not _inside(root, goal):
        raise SemaError(f"Корень компонента вне цели адаптера: {relative}")
    return root


def _rebuild(target: Path | str, data: dict, findings: dict) -> dict:
    goal = _goal_from(data, target)
    normalized = normalize_findings(findings, target=goal)
    result = build(goal, stack=data.get("stack") or None, findings=normalized)
    save(result)
    return result


def set_command_finding(
    target: Path | str,
    *,
    kind: str,
    mode: str,
    commands: list[dict],
    stack: str = "",
    component: str = "",
) -> tuple[dict, dict, list[dict]]:
    """Записать находку агента: команды lint/test для компонента."""
    kind_name = str(kind or "").strip().lower()
    if kind_name not in COMMAND_KINDS:
        raise SemaError(f"Вид проверки должен быть одним из: {', '.join(COMMAND_KINDS)}")
    mode_name = str(mode or "").strip().lower()
    if mode_name not in ("append", "replace"):
        raise SemaError("Режим команд: append или replace")
    if not isinstance(commands, list) or not commands:
        raise SemaError("Нужна хотя бы одна команда проверки")

    data = _load_for_update(target)
    goal = _goal_from(data, target)
    selected = component_by_selector(data, stack=stack, component=component)
    root = _component_root(goal, selected)
    policy = _default_policy(goal)
    records: list[dict] = []
    for raw in commands:
        if not isinstance(raw, dict):
            raise SemaError("Каждая команда должна быть JSON-объектом")
        item = dict(raw)
        if item.get("cwd") in (None, ""):
            item["cwd"] = str(root)
        normalized = normalize_command(item, kind_name, target=goal)
        if policy is not None:
            denied, reason = policy.command_denied(" ".join(normalized["argv"]))
            if denied:
                raise SemaError(f"Команда отклонена политикой: {reason}")
            cwd = Path(normalized.get("cwd") or str(root))
            if policy.is_denied(cwd):
                raise SemaError(
                    f"Рабочий каталог команды запрещён политикой: {policy.reason(cwd)}"
                )
        records.append(normalized)

    findings = findings_for_update(data, goal)
    component_id = _component_id(selected)
    findings["commands"].setdefault(component_id, {})[kind_name] = {
        "mode": mode_name,
        "commands": records,
    }
    result = _rebuild(target, data, findings)
    return result, selected, records


def clear_command_finding(
    target: Path | str,
    *,
    kind: str,
    stack: str = "",
    component: str = "",
) -> tuple[dict, dict, bool]:
    kind_name = str(kind or "").strip().lower()
    if kind_name not in COMMAND_KINDS:
        raise SemaError(f"Вид проверки должен быть одним из: {', '.join(COMMAND_KINDS)}")
    data = _load_for_update(target)
    goal = _goal_from(data, target)
    selected = component_by_selector(data, stack=stack, component=component)
    findings = findings_for_update(data, goal)
    component_id = _component_id(selected)
    kinds = findings["commands"].get(component_id) or {}
    removed = bool(kinds.pop(kind_name, None))
    if not kinds and component_id in findings["commands"]:
        del findings["commands"][component_id]
    if not removed:
        return data, selected, False
    return _rebuild(target, data, findings), selected, True


def add_policy_findings(target: Path | str, patterns: list[str]) -> tuple[dict, list[str]]:
    if not isinstance(patterns, list) or not patterns:
        raise SemaError("Нужно хотя бы одно исключение")
    data = _load_for_update(target)
    goal = _goal_from(data, target)
    import policy as policy_mod

    normalized: list[str] = []
    for raw in patterns:
        if not isinstance(raw, str) or not raw.strip():
            raise SemaError("Исключение должно быть непустой строкой")
        value = policy_mod.normalize_pattern(raw, root=goal)
        if value not in normalized:
            normalized.append(value)
    findings = findings_for_update(data, goal)
    added: list[str] = []
    for pattern in normalized:
        if pattern not in findings["policy"]["deny"]:
            findings["policy"]["deny"].append(pattern)
            added.append(pattern)
    if not added:
        return data, []
    return _rebuild(target, data, findings), added


def clear_policy_findings(target: Path | str) -> tuple[dict, int]:
    data = _load_for_update(target)
    goal = _goal_from(data, target)
    findings = findings_for_update(data, goal)
    count = len(findings["policy"]["deny"])
    if not count:
        return data, 0
    findings["policy"]["deny"] = []
    return _rebuild(target, data, findings), count


def set_image_finding(
    target: Path | str,
    stack: str,
    image: str,
) -> tuple[dict, str, str]:
    stack_name = _canonical_stack(stack)
    if not stack_name:
        raise SemaError("Укажи стек: --stack <стек>")
    image_ref = _normalize_image(image, stack_name)
    data = _load_for_update(target)
    goal = _goal_from(data, target)
    components = [
        item for item in (data.get("components") or []) if isinstance(item, dict)
    ]
    if not any(str(item.get("stack") or "") == stack_name for item in components):
        available = ", ".join(
            sorted({str(item.get("stack") or "") for item in components})
        )
        raise SemaError(
            f"Стек {stack_name!r} не найден среди компонентов (есть: {available or 'нет'})"
        )
    findings = findings_for_update(data, goal)
    findings["sandbox"]["images"][stack_name] = image_ref
    return _rebuild(target, data, findings), stack_name, image_ref


def clear_image_findings(target: Path | str, stack: str = "") -> tuple[dict, list[str]]:
    data = _load_for_update(target)
    goal = _goal_from(data, target)
    findings = findings_for_update(data, goal)
    images = findings["sandbox"]["images"]
    if stack:
        stack_name = _canonical_stack(stack)
        removed = [stack_name] if stack_name in images else []
        if removed:
            del images[stack_name]
    else:
        removed = sorted(images)
        images.clear()
    if not removed:
        return data, []
    return _rebuild(target, data, findings), removed


def clear_all_findings(target: Path | str) -> tuple[dict, dict]:
    data = _load_for_update(target)
    goal = _goal_from(data, target)
    findings = findings_for_update(data, goal)
    stats = findings_stats({"findings": findings})
    if not any(stats.values()):
        return data, stats
    return _rebuild(target, data, empty_findings()), stats


def findings_stats(data: dict) -> dict:
    findings = normalize_findings(data.get("findings"))
    command_overrides = 0
    commands = 0
    for kinds in findings["commands"].values():
        for entry in kinds.values():
            command_overrides += 1
            commands += len(entry.get("commands") or [])
    return {
        "command_overrides": command_overrides,
        "commands": commands,
        "deny": len(findings["policy"]["deny"]),
        "images": len(findings["sandbox"]["images"]),
    }


def components(data: dict, stack: str = "") -> list[dict]:
    """Все компоненты адаптера; при стеке — только компоненты этого стека."""
    items = [
        item for item in (data.get("components") or []) if isinstance(item, dict)
    ]
    if not str(stack or "").strip():
        return items
    wanted = _canonical_stack(stack)
    return [
        item
        for item in items
        if _canonical_stack(str(item.get("stack") or "")) == wanted
    ]


def component(data: dict, stack: str = "") -> dict | None:
    components = [item for item in (data.get("components") or []) if isinstance(item, dict)]
    if not components:
        return None
    wanted = _canonical_stack(stack)
    if wanted:
        matching = [
            item
            for item in components
            if _canonical_stack(str(item.get("stack") or "")) == wanted
        ]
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
    """Вернуть (найден_ли_компонент, команды) из адаптера.

    Если стек не задан, берётся основной компонент. Если задан — команды всех
    компонентов этого стека собираются по порядку адаптера.
    """
    if str(stack or "").strip():
        selected = components(data, stack)
        if not selected:
            return False, []
    else:
        item = component(data)
        if item is None:
            return False, []
        selected = [item]
    result: list[dict] = []
    for item in selected:
        capabilities = item.get("capabilities") or {}
        if not isinstance(capabilities, dict):
            continue
        entries = capabilities.get(kind)
        if not isinstance(entries, list):
            continue
        result.extend(copy.deepcopy(entry) for entry in entries if isinstance(entry, dict))
    return True, result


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
