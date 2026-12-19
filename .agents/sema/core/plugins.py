"""Каталог адаптеров-плагинов: как ядро узнаёт о технологиях проекта.

Ядро (`core/`) не содержит веток под конкретные языки и инструменты. Оно
загружает модули из этого каталога по единому контракту и исполняет только
универсальные операции: детект, анализ, запуск объявленных команд.

Контракт модуля-плагина:
- `ID`, `TITLE`, `VERSION`, `ORDER` — идентификатор, имя, версия и порядок
  детекта (меньше — раньше);
- `CAPABILITIES` — какие виды проверок умеет плагин (`lint`, `test`);
- `EXTENSIONS` — расширения файлов -> язык для статистики анализа;
- `detect(target) -> bool` — относится ли проект к этому плагину;
- `locate(target) -> list[Path]` — корни компонентов плагина внутри цели;
- `describe(target, *, files=None, policy=None) -> dict` — данные проекта
  для адаптера и `init` (манифест, фреймворки, тесты, линтеры, точки входа,
  миграции, sandbox-образ, дополнительные исключения политики);
- `commands(target, kind, adapter, *, policy=None) -> list[dict]` — команды
  проверки `kind` (`lint`/`test`) из текущего окружения.

Модули с `ADAPTER = False` (например, `languages.py`) не являются адаптерами
проекта и только дополняют карту расширений языков.
"""
from __future__ import annotations

import hashlib
import importlib.util
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from paths import SEMA_ROOT

PLUGINS_DIR = SEMA_ROOT / "plugins"

REQUIRED_ATTRS = ("ID", "TITLE", "VERSION", "ORDER", "EXTENSIONS")


@dataclass(frozen=True)
class Plugin:
    id: str
    title: str
    version: int
    order: int
    digest: str
    module: ModuleType
    path: Path

    @property
    def capabilities(self) -> tuple[str, ...]:
        caps = getattr(self.module, "CAPABILITIES", ())
        return tuple(str(item) for item in caps if item)


_CACHE: list[Plugin] | None = None
_MODULES: dict[str, Plugin] = {}
_EXTENSIONS: dict[str, str] | None = None


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _load_module(path: Path) -> ModuleType:
    name = f"sema_plugin_{path.stem}"
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Не удалось загрузить плагин: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _validate(module: ModuleType, path: Path) -> None:
    if getattr(module, "ADAPTER", True) is False:
        return
    for attr in REQUIRED_ATTRS:
        if not hasattr(module, attr):
            raise AttributeError(f"{path.name}: нет обязательного атрибута {attr}")
    if not callable(getattr(module, "detect", None)):
        raise AttributeError(f"{path.name}: нет функции detect(target)")
    if not callable(getattr(module, "describe", None)):
        raise AttributeError(f"{path.name}: нет функции describe(target)")
    if not callable(getattr(module, "commands", None)):
        raise AttributeError(f"{path.name}: нет функции commands(target, kind, adapter)")


def load() -> list[Plugin]:
    """Загрузить и закэшировать плагины каталога (по ORDER, затем ID)."""
    global _CACHE, _EXTENSIONS
    if _CACHE is not None:
        return list(_CACHE)
    plugins: list[Plugin] = []
    _MODULES.clear()
    extension_plugins: list[ModuleType] = []
    if PLUGINS_DIR.is_dir():
        for path in sorted(PLUGINS_DIR.glob("*.py")):
            if path.name.startswith("_"):
                continue
            module = _load_module(path)
            _validate(module, path)
            if getattr(module, "ADAPTER", True) is False:
                extension_plugins.append(module)
                continue
            plugin_id = str(module.ID).strip().lower()
            if any(item.id == plugin_id for item in plugins):
                raise ValueError(f"Повторяется ID плагина: {plugin_id}")
            plugin = Plugin(
                id=plugin_id,
                title=str(module.TITLE),
                version=int(module.VERSION),
                order=int(module.ORDER),
                digest=_digest(path),
                module=module,
                path=path,
            )
            plugins.append(plugin)
    plugins.sort(key=lambda item: (item.order, item.id))
    _CACHE = plugins
    _MODULES.update({item.id: item for item in plugins})
    _EXTENSIONS = {}
    for module in extension_plugins:
        for ext, lang in (getattr(module, "EXTENSIONS", {}) or {}).items():
            _EXTENSIONS[str(ext).lower()] = str(lang)
    for item in plugins:
        for ext, lang in (getattr(item.module, "EXTENSIONS", {}) or {}).items():
            _EXTENSIONS[str(ext).lower()] = str(lang)
    return list(plugins)


def reload() -> list[Plugin]:
    """Сбросить кэш каталога (нужно после обновления файлов плагинов)."""
    global _CACHE, _EXTENSIONS
    _CACHE = None
    _EXTENSIONS = None
    _MODULES.clear()
    return load()


def plugin(plugin_id: str) -> Plugin | None:
    load()
    return _MODULES.get((plugin_id or "").strip().lower())


def names() -> list[str]:
    return [item.id for item in load()]


def extensions() -> dict[str, str]:
    load()
    return dict(_EXTENSIONS or {})


def capabilities(plugin_id: str) -> tuple[str, ...]:
    found = plugin(plugin_id)
    return found.capabilities if found else ()


def sandbox_image(plugin_id: str) -> str:
    found = plugin(plugin_id)
    if not found:
        return ""
    return str(getattr(found.module, "SANDBOX_IMAGE", "") or "")


def policy_patterns(plugin_id: str) -> list[str]:
    found = plugin(plugin_id)
    if not found:
        return []
    return [str(item) for item in (getattr(found.module, "POLICY_DENY", ()) or []) if item]


def catalog_entries() -> list[dict]:
    entries: list[dict] = []
    for item in load():
        entries.append(
            {
                "id": item.id,
                "title": item.title,
                "version": item.version,
                "order": item.order,
                "digest": item.digest,
                "capabilities": list(item.capabilities),
            }
        )
    return entries


def catalog_fingerprint() -> str:
    """Стабильный отпечаток установленного каталога плагинов."""
    payload = "|".join(
        f"{item.id}:{item.version}:{item.digest}" for item in load()
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def provenance(used: list[str] | tuple[str, ...] | None = None) -> dict:
    selected = (
        [item for item in load() if item.id in set(used)]
        if used is not None
        else load()
    )
    return {
        "catalog": catalog_fingerprint(),
        "plugins": [
            {"id": item.id, "version": item.version, "digest": item.digest}
            for item in selected
        ],
    }


def roots_for(plugin_id: str, target: Path) -> list[Path]:
    """Корни компонентов одного плагина внутри цели."""
    found = plugin(plugin_id)
    target = Path(target)
    if found is None:
        return []
    locate = getattr(found.module, "locate", None)
    try:
        roots = list(locate(target)) if callable(locate) else []
        if not roots and found.module.detect(target):
            roots = [target]
    except OSError:
        roots = []
    result: list[Path] = []
    seen: set[str] = set()
    for root in sorted(Path(path) for path in roots):
        try:
            resolved = root.resolve()
        except OSError:
            continue
        if not resolved.is_dir():
            continue
        key = str(resolved)
        if key in seen:
            continue
        seen.add(key)
        result.append(resolved)
    return result


def component_target(plugin_id: str, target: Path, root: Path) -> Path:
    """Цель вызова describe/commands для компонента плагина.

    Если у плагина в цели один компонент, он получает общий корень цели и сам
    вычисляет вложенный подпроект и относительные пути. При нескольких
    компонентах одного плагина вызов идёт по конкретному корню.
    """
    target = Path(target)
    try:
        resolved = Path(root).resolve()
    except OSError:
        resolved = Path(root)
    roots = roots_for(plugin_id, target)
    if len(roots) <= 1 or resolved not in roots:
        return target
    return resolved


def aliases() -> dict[str, str]:
    """Синонимы идентификаторов стеков из плагинов (например, сокращения)."""
    result: dict[str, str] = {}
    for item in load():
        for alias in getattr(item.module, "ALIASES", ()) or ():
            key = str(alias).strip().lower()
            if key:
                result[key] = item.id
    return result


def detect_stack(target: Path, hint: str = "") -> str:
    """Определить стек проекта по каталогу плагинов.

    Подсказка пользователя сильнее детекта, если совпадает с ID плагина.
    """
    hinted = (hint or "").strip().lower()
    load()
    if hinted in _MODULES:
        return hinted
    try:
        exists = Path(target).exists()
    except OSError:
        exists = False
    if not exists:
        return hinted
    for item in _CACHE or []:
        try:
            if item.module.detect(Path(target)):
                return item.id
        except OSError:
            continue
    return hinted


def component_roots(target: Path) -> list[tuple[str, Path]]:
    """Найти компоненты проекта всех плагинов (основной стек — отдельно)."""
    target = Path(target)
    found: list[tuple[str, Path]] = []
    if not target.exists():
        return found
    for item in load():
        for root in roots_for(item.id, target):
            found.append((item.id, root))
    return found


def describe(plugin_id: str, target: Path, *, policy=None) -> dict:
    found = plugin(plugin_id)
    if not found:
        return {}
    try:
        data = found.module.describe(Path(target), policy=policy)
    except TypeError:
        data = found.module.describe(Path(target))
    return data if isinstance(data, dict) else {}


def commands(
    plugin_id: str,
    target: Path,
    kind: str,
    adapter: dict | None = None,
    *,
    policy=None,
) -> list[dict]:
    found = plugin(plugin_id)
    if not found or kind not in found.capabilities:
        return []
    try:
        result = found.module.commands(
            Path(target), kind, adapter or {}, policy=policy
        )
    except TypeError:
        result = found.module.commands(Path(target), kind, adapter or {})
    return [dict(item) for item in (result or []) if isinstance(item, dict)]


def policy_deny_for_target(target: Path) -> list[str]:
    stack = detect_stack(Path(target))
    if not stack:
        return []
    return policy_patterns(stack)
