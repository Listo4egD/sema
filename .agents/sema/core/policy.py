"""Политика исключений SEMA: что нельзя читать и изменять.

Единый источник правды для ядра, хуков Claude Code и WorkBuddy AI и плагина OpenCode.
Пути всегда трактуются относительно корня проекта; выход выше корня запрещён.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import sys
from pathlib import Path

from help_text import HELP_TEXT, OFFLINE_NOTE
from paths import (
    ADAPTERS_DIR,
    RUNS_DIR,
    SEMA_ROOT,
    now_iso,
    read_json,
    read_text,
    write_json,
    write_text,
)
from state import SemaError

HOST_DIRS = (
    ("opencode", ".opencode"),
    ("claude", ".claude"),
    ("workbuddy", ".workbuddy-ai"),
)
ADAPTER_KINDS = ("agents", "commands", "skills")

# Конфиги хостов с deny-правилами и PreToolUse-хуком: (хост, файл, matcher).
HOST_SETTINGS = (
    (
        "claude",
        Path(".claude") / "settings.json",
        "Read|Edit|Write|MultiEdit|NotebookEdit|Grep|Glob|Bash",
    ),
    (
        "workbuddy",
        Path(".workbuddy-ai") / "settings.json",
        "Read|Edit|Write|MultiEdit|NotebookEdit|Grep|Glob|Bash|PowerShell",
    ),
)


def hook_command(project: Path, host: str) -> str:
    """Абсолютная команда PreToolUse-хука.

    Хост может запускать хук не из корня проекта (WorkBuddy запускает из каталога
    установки), поэтому относительный путь к guard.py недопустим: python не найдёт
    файл и вернёт код 2, который хост считает запретом и блокирует все инструменты.
    """
    project = Path(project).expanduser().resolve()
    guard = (project / ".agents" / "sema" / "core" / "hooks" / "guard.py").resolve()
    guard_arg = str(guard)
    # Обычный `python` из PATH не привязан к версии хоста; абсолютный путь
    # к интерпретатору — запасной вариант, если python не найден в PATH.
    if shutil.which("python"):
        return f'python "{guard_arg}" --host {host}'
    python = Path(sys.executable).resolve() if sys.executable else None
    if python is not None and python.exists():
        return f'"{python}" "{guard_arg}" --host {host}'
    return f'python "{guard_arg}" --host {host}'

POLICY_DIR = SEMA_ROOT / "policy"
DEFAULTS_PATH = POLICY_DIR / "defaults.json"
PROJECT_POLICY_PATH = POLICY_DIR / "project.json"

_PATH_TOKEN = re.compile(r"^[A-Za-z]:[\\/]|^[\\/]|^\.{1,2}[\\/]|[\\/]")
_URL = re.compile(r"^(https?|git|ssh)://|^git@", re.IGNORECASE)


# ----------------------------------------------------------------- defaults
def load_defaults() -> dict:
    data = read_json(DEFAULTS_PATH, None)
    if not isinstance(data, dict):
        data = {"version": 1, "categories": {"basic": ["*.env", "*.pem", "*.key"]}, "allow": []}
    return data


def default_patterns() -> list[str]:
    result: list[str] = []
    for items in (load_defaults().get("categories") or {}).values():
        for item in items or []:
            if item and item not in result:
                result.append(str(item))
    return result


def default_allow() -> list[str]:
    return [str(item) for item in (load_defaults().get("allow") or []) if item]


def _category_summary() -> str:
    data = load_defaults()
    labels = {
        "env": "окружение",
        "keys": "ключи/сертификаты",
        "ssh": "SSH/GPG",
        "cloud": "облака/инфраструктура",
        "packages": "пакетные менеджеры",
        "apps": "приложения/БД",
        "other": "прочее",
    }
    parts = []
    for name, items in (data.get("categories") or {}).items():
        if items:
            parts.append(f"{labels.get(name, name)} {len(items)}")
    return ", ".join(parts)


def _adapter_patterns(base: Path) -> list[str]:
    """Дополнительные исключения из адаптера проекта или каталога плагинов."""
    try:
        import project_adapter

        data = project_adapter.fresh_for(base)
        if data is not None:
            return project_adapter.policy_patterns(data)
    except Exception:
        pass
    try:
        import plugins

        return plugins.policy_deny_for_target(base)
    except Exception:
        return []


# ------------------------------------------------------------------ matching
def _matches(pattern: str, relative: str) -> bool:
    pattern = (pattern or "").replace("\\", "/").strip().strip("/").lower()
    relative = (relative or "").replace("\\", "/").strip().strip("/").lower()
    if not pattern or not relative:
        return False
    if "/" not in pattern:
        if fnmatch.fnmatch(relative.rsplit("/", 1)[-1], pattern):
            return True
        return any(fnmatch.fnmatch(part, pattern) for part in relative.split("/")[:-1])
    if pattern.startswith("**/"):
        return _matches(pattern[3:], relative)
    if fnmatch.fnmatch(relative, pattern):
        return True
    if pattern.endswith("/*"):
        prefix = pattern[:-2]
        if relative == prefix or relative.startswith(prefix + "/"):
            return True
    return False


def normalize_pattern(raw: str, *, root: Path) -> str:
    value = (raw or "").strip().strip("\"'").replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    value = value.strip("/")
    if not value or value in (".", ".."):
        raise SemaError("Пустой путь исключения")
    if value.startswith("~"):
        raise SemaError(f"Путь должен быть относительным, без ~: {raw}")
    if re.match(r"^[A-Za-z]:", value) or value.startswith("/"):
        raise SemaError(f"Путь должен быть относительным: {raw}")
    parts = [part for part in value.split("/") if part]
    if any(part == ".." for part in parts):
        raise SemaError(f"Путь не может выходить выше корня: {raw}")
    # Проверяем не-шаблонную часть пути: она обязана остаться внутри корня.
    prefix = re.split(r"[*?]", value, maxsplit=1)[0].rstrip("/")
    if prefix:
        resolved = (root / prefix).resolve()
        if not _inside(resolved, root.resolve()):
            raise SemaError(f"Путь выходит за корень проекта: {raw}")
    return value


def _inside(path: Path, root: Path) -> bool:
    try:
        return path == root or root in path.parents
    except (OSError, ValueError):
        return False


def _resolve(path: Path | str, base: Path) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        return candidate.resolve()
    except (OSError, ValueError):
        return candidate.absolute()


class Policy:
    """Эффективная политика: дефолты + проект + задача."""

    def __init__(
        self,
        root: Path,
        *,
        deny: list[str],
        allow: list[str],
        custom: list[str] | None = None,
        task_custom: list[str] | None = None,
        sources: dict | None = None,
    ):
        self.root = root.resolve()
        self.deny = _unique(deny)
        self.allow = _unique(allow)
        self.custom = _unique(custom or [])
        self.task_custom = _unique(task_custom or [])
        self.sources = sources or {}

    # ------------------------------------------------------------- factories
    @classmethod
    def for_root(
        cls,
        root: Path | str | None = None,
        *,
        include_project: bool = True,
        task_id: str | None = None,
    ) -> "Policy":
        base = Path(root).expanduser().resolve() if root else project_root()
        deny = default_patterns()
        allow = default_allow()
        custom: list[str] = []
        sources: dict = {"root": str(base)}
        adapter = _adapter_patterns(base)
        if adapter:
            deny = deny + adapter
            sources["adapter"] = str(base)
        project_policy = base / ".agents" / "sema" / "policy" / "project.json"
        if include_project:
            data = read_json(project_policy, {}) or {}
            if isinstance(data, dict):
                custom = [str(item) for item in (data.get("custom") or []) if item]
                sources["project"] = str(project_policy)
        task_custom: list[str] = []
        if task_id:
            task_file = RUNS_DIR / task_id / "policy.json"
            data = read_json(task_file, {}) or {}
            if isinstance(data, dict):
                raw = [str(item) for item in (data.get("custom") or []) if item]
                target = (read_json(RUNS_DIR / task_id / "state.json", {}) or {}).get("target")
                prefix = ""
                if target:
                    target_path = Path(target).expanduser()
                    if target_path.is_absolute() and _inside(target_path.resolve(), base):
                        rel = target_path.resolve().relative_to(base)
                        if rel.parts:
                            prefix = rel.as_posix()
                task_custom = [f"{prefix}/{item}".strip("/") if prefix else item for item in raw]
                sources["task"] = str(task_file)
        return cls(
            base,
            deny=deny + custom + task_custom,
            allow=allow,
            custom=custom,
            task_custom=task_custom,
            sources=sources,
        )

    @classmethod
    def for_task(cls, task) -> "Policy":
        return cls.for_root(project_root(), task_id=task.id)

    # --------------------------------------------------------------- checks
    def is_denied(self, path: Path | str, *, write: bool = False) -> bool:
        if isinstance(path, str) and _URL.match(path):
            return False
        candidate = _resolve(path, self.root)
        if not _inside(candidate, self.root):
            return True
        try:
            relative = candidate.relative_to(self.root).as_posix()
        except ValueError:
            return True
        if any(_matches(pattern, relative) for pattern in self.allow):
            return False
        return any(_matches(pattern, relative) for pattern in self.deny)

    def reason(self, path: Path | str, *, write: bool = False) -> str:
        candidate = _resolve(path, self.root)
        if not _inside(candidate, self.root):
            return f"путь вне корня проекта: {candidate}"
        try:
            relative = candidate.relative_to(self.root).as_posix()
        except ValueError:
            return f"путь вне корня проекта: {candidate}"
        for pattern in self.deny:
            if _matches(pattern, relative):
                return f"путь исключён политикой ({pattern}): {relative}"
        return f"путь исключён: {relative}"

    def guard(self, path: Path | str, *, write: bool = False) -> None:
        if self.is_denied(path, write=write):
            raise SemaError(f"Запрещено политикой: {self.reason(path, write=write)}")

    def command_denied(self, command: str) -> tuple[bool, str]:
        for token in _tokens(command):
            if self._token_denied(token):
                return True, f"команда обращается к исключённому пути: {token}"
        return False, ""

    def _token_denied(self, token: str) -> bool:
        value = token.strip().strip("\"'`").rstrip(",;|&)")
        if not value or value.startswith("-") or _URL.match(value):
            return False
        candidates = [value]
        if "=" in value:
            candidates.append(value.split("=", 1)[1])
        for candidate in candidates:
            candidate = candidate.strip().strip("\"'`")
            if not candidate:
                continue
            name = candidate.replace("\\", "/").rsplit("/", 1)[-1]
            if any(_matches(pattern, name) for pattern in self.allow):
                continue
            if any(_matches(pattern, name) for pattern in self.deny):
                return True
            if not _PATH_TOKEN.search(candidate) and not candidate.startswith("."):
                continue
            resolved = _resolve(candidate, self.root)
            if _inside(resolved, self.root):
                if self.is_denied(resolved):
                    return True
            else:
                # Вне корня: проверяем хотя бы хвост пути и имя файла.
                tail = candidate.replace("\\", "/").lstrip("/")
                if any(_matches(pattern, tail) for pattern in self.deny):
                    return True
                if any(_matches(pattern, name) for pattern in self.deny):
                    return True
        return False

    # -------------------------------------------------------------- editing
    def add(self, patterns: list[str], *, level: str = "project", task_id: str | None = None) -> list[str]:
        if level not in ("project", "task"):
            raise SemaError("Уровень политики: project или task")
        root = self.root
        if level == "task":
            if not task_id:
                raise SemaError("Для уровня task нужен ИД задачи")
            state = read_json(RUNS_DIR / task_id / "state.json", {}) or {}
            target = state.get("target")
            if not target:
                raise SemaError(f"У задачи {task_id} не задан target")
            root = Path(target).expanduser().resolve()
            if not _inside(root, project_root()):
                raise SemaError("Корень задачи вне корня проекта")
        normalized = [normalize_pattern(item, root=root) for item in patterns if str(item).strip()]
        if not normalized:
            raise SemaError("Не передано ни одного пути")
        if level == "project":
            data = read_json(PROJECT_POLICY_PATH, {}) or {}
            current = [str(item) for item in (data.get("custom") or [])]
            merged = _unique(current + normalized)
            write_json(
                PROJECT_POLICY_PATH,
                {
                    "version": 1,
                    "root": str(project_root()),
                    "custom": merged,
                    "updated": now_iso(),
                },
            )
            self.custom = merged
        else:
            path = RUNS_DIR / str(task_id) / "policy.json"
            data = read_json(path, {}) or {}
            current = [str(item) for item in (data.get("custom") or [])]
            merged = _unique(current + normalized)
            write_json(
                path,
                {
                    "version": 1,
                    "root": str(root),
                    "custom": merged,
                    "updated": now_iso(),
                },
            )
        return normalized

    def remove(self, patterns: list[str], *, level: str = "project", task_id: str | None = None) -> list[str]:
        if level == "task" and not task_id:
            raise SemaError("Для уровня task нужен ИД задачи")
        path = PROJECT_POLICY_PATH if level == "project" else RUNS_DIR / str(task_id) / "policy.json"
        data = read_json(path, {}) or {}
        current = [str(item) for item in (data.get("custom") or [])]
        removed = [item for item in patterns if item in current]
        data["custom"] = [item for item in current if item not in removed]
        data["updated"] = now_iso()
        write_json(path, data)
        return removed

    # ---------------------------------------------------------------- render
    def summary(self) -> str:
        parts = [f"по умолчанию: {len(self.deny)} шаблонов ({_category_summary()})"]
        if self.custom:
            parts.append("проект: " + ", ".join(self.custom))
        if self.task_custom:
            parts.append("задача: " + ", ".join(self.task_custom))
        if not self.custom and not self.task_custom:
            parts.append("своих путей нет")
        return "; ".join(parts)

    def opencode_rules(self) -> str:
        lines = [
            "  - action: external_directory",
            '    resource: "*"',
            "    effect: deny",
        ]
        for pattern in self.deny:
            lines.extend(
                [
                    "  - action: read",
                    f"    resource: {json.dumps(pattern, ensure_ascii=False)}",
                    "    effect: deny",
                    "  - action: edit",
                    f"    resource: {json.dumps(pattern, ensure_ascii=False)}",
                    "    effect: deny",
                ]
            )
        for pattern in self.allow:
            lines.extend(
                [
                    "  - action: read",
                    f"    resource: {json.dumps(pattern, ensure_ascii=False)}",
                    "    effect: allow",
                ]
            )
        return "\n".join(lines)

    def host_deny_rules(self, actions: tuple[str, ...] = ("Read", "Edit")) -> list[str]:
        rules: list[str] = []
        for pattern in self.deny:
            normalized = pattern.replace("\\", "/")
            while normalized.startswith("./"):
                normalized = normalized[2:]
            normalized = normalized.lstrip("/")
            candidates = [f"./{normalized}"]
            if "/" not in normalized:
                candidates.append(f"./**/{normalized}")
            for candidate in candidates:
                for action in actions:
                    rule = f"{action}({candidate})"
                    if rule not in rules:
                        rules.append(rule)
        return rules

    def claude_deny_rules(self) -> list[str]:
        return self.host_deny_rules(("Read", "Edit"))

    def workbuddy_deny_rules(self) -> list[str]:
        # В WorkBuddy запись идёт и через Write, поэтому запрещаем и его.
        return self.host_deny_rules(("Read", "Edit", "Write"))

    def project_file(self) -> dict:
        return {
            "version": 1,
            "root": str(project_root()),
            "custom": self.custom,
            "updated": now_iso(),
        }


def project_root() -> Path:
    return SEMA_ROOT.parent.parent


def _unique(items: list[str]) -> list[str]:
    result: list[str] = []
    for item in items:
        if item and item not in result:
            result.append(item)
    return result


def _tokens(command: str) -> list[str]:
    return re.findall(r'"[^"]*"|\'[^\']*\'|`[^`]*`|\S+', command or "")


# ------------------------------------------------------------------- hosts
def render_adapter(
    text: str,
    policy: Policy,
    *,
    help_text: str = HELP_TEXT,
    offline_note: str = OFFLINE_NOTE,
) -> str:
    """Подставляет в шаблон хоста правила политики и статическую справку."""
    if "{{SEMA_POLICY_RULES}}" in text:
        text = text.replace("{{SEMA_POLICY_RULES}}", policy.opencode_rules())
    if help_text and "{{SEMA_HELP}}" in text:
        text = text.replace("{{SEMA_HELP}}", help_text.rstrip("\n"))
    if offline_note and "{{SEMA_OFFLINE}}" in text:
        text = text.replace("{{SEMA_OFFLINE}}", offline_note.rstrip("\n"))
    return text


def write_adapters(
    project: Path,
    *,
    policy: Policy | None = None,
    help_text: str = HELP_TEXT,
    kinds: tuple[str, ...] = ADAPTER_KINDS,
    backup_dir: Path | None = None,
) -> list[str]:
    """Записать адаптеры хостов (агенты, команды, скиллы) в проект.

    Скиллы копируются рекурсивно, чтобы рядом с `SKILL.md` можно было держать
    справочники и скрипты. Изменённые файлы хостов сохраняются в backup_dir.
    """
    project = project.expanduser().resolve()
    pol = policy or Policy.for_root(project)
    written: list[str] = []
    for host, host_dir in HOST_DIRS:
        for kind in kinds:
            source_dir = ADAPTERS_DIR / host / kind
            if not source_dir.exists():
                continue
            for item in sorted(source_dir.rglob("*.md")):
                target = project / host_dir / kind / item.relative_to(source_dir)
                text = render_adapter(read_text(item), pol, help_text=help_text)
                if target.is_symlink():
                    raise SemaError(f"Символическая ссылка вместо адаптера запрещена: {target}")
                if target.exists() and target.is_file() and read_text(target) == text:
                    written.append(target.relative_to(project).as_posix())
                    continue
                if target.exists() and backup_dir is not None:
                    _backup_file(target, backup_dir, project)
                target.parent.mkdir(parents=True, exist_ok=True)
                write_text(target, text)
                written.append(target.relative_to(project).as_posix())
    return written


def _backup_file(path: Path, backup_dir: Path, project: Path) -> None:
    if not path.exists() or not path.is_file():
        return
    try:
        relative = path.relative_to(project)
    except ValueError:
        return
    destination = backup_dir / "hosts" / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)


def _backup_tree(path: Path, backup_dir: Path, project: Path) -> None:
    if not path.exists():
        return
    try:
        relative = path.relative_to(project)
    except ValueError:
        return
    destination = backup_dir / "hosts" / relative
    if destination.exists():
        shutil.rmtree(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(path, destination)


def validate_host_settings(project: Path) -> None:
    """Проверить настройки хостов до любых изменений проекта."""
    project = project.expanduser().resolve()
    _assert_host_paths(project)
    for _host, relative, _matcher in HOST_SETTINGS:
        _read_host_settings(project / relative)


def _assert_host_paths(project: Path) -> None:
    for name in (".claude", ".opencode", ".workbuddy-ai"):
        path = project / name
        if path.is_symlink():
            raise SemaError(f"Символическая ссылка в конфиге хоста запрещена: {path}")
    for _host, relative, _matcher in HOST_SETTINGS:
        settings = project / relative
        if settings.is_symlink():
            raise SemaError(f"Символическая ссылка вместо настроек запрещена: {settings}")


def _read_host_settings(path: Path) -> dict:
    if not path.exists():
        return {}
    data = read_json(path, None)
    if not isinstance(data, dict):
        raise SemaError(
            f"Не удалось прочитать JSON настроек: {path}. "
            "Исправьте файл и повторите — SEMA не перезаписывает его вслепую."
        )
    permissions = data.get("permissions")
    if permissions is not None and not isinstance(permissions, dict):
        raise SemaError(f"В {path} поле permissions должно быть объектом")
    if isinstance(permissions, dict):
        deny = permissions.get("deny")
        if deny is not None and not isinstance(deny, list):
            raise SemaError(f"В {path} поле permissions.deny должно быть списком")
    hooks = data.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        raise SemaError(f"В {path} поле hooks должно быть объектом")
    if isinstance(hooks, dict):
        pre = hooks.get("PreToolUse")
        if pre is not None and not isinstance(pre, list):
            raise SemaError(f"В {path} поле hooks.PreToolUse должно быть списком")
    return data


def _read_claude_settings(path: Path) -> dict:
    return _read_host_settings(path)


def _sync_host_settings(
    project: Path,
    *,
    backup_dir: Path,
    relative: Path,
    command: str,
    matcher: str,
    rules: list[str],
) -> Path:
    """Дописать deny-правила и PreToolUse-хук в settings.json хоста."""
    settings_path = project / relative
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    original = _read_host_settings(settings_path)
    settings = json.loads(json.dumps(original))
    permissions = settings.get("permissions")
    if not isinstance(permissions, dict):
        permissions = {}
    deny = permissions.get("deny")
    if not isinstance(deny, list):
        deny = []
    for rule in rules:
        if rule not in deny:
            deny.append(rule)
    permissions["deny"] = deny
    settings["permissions"] = permissions

    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
    pre = hooks.get("PreToolUse")
    if not isinstance(pre, list):
        pre = []
    # Хук SEMA мог быть записан раньше с относительным путём или без новых
    # инструментов — приводим его команду и matcher к актуальному виду.
    found = False
    for item in pre:
        if not isinstance(item, dict):
            continue
        item_hooks = [
            hook
            for hook in (item.get("hooks") or [])
            if isinstance(hook, dict) and "guard.py" in str(hook.get("command", ""))
        ]
        if not item_hooks:
            continue
        found = True
        for hook in item_hooks:
            hook["command"] = command
        item["matcher"] = matcher
    if not found:
        pre.append(
            {
                "matcher": matcher,
                "hooks": [{"type": "command", "command": command}],
            }
        )
    hooks["PreToolUse"] = pre
    settings["hooks"] = hooks
    if not settings_path.exists() or settings != original:
        if settings_path.exists():
            _backup_file(settings_path, backup_dir, project)
        write_json(settings_path, settings)
    return settings_path


def sync_hosts(
    project: Path,
    *,
    policy: Policy | None = None,
    help_text: str = HELP_TEXT,
) -> dict:
    """Дописать правила и хуки в конфиги хостов, сохранив остальное."""
    project = project.expanduser().resolve()
    pol = policy or Policy.for_root(project)
    _assert_host_paths(project)
    backup_dir = (
        project / ".agents" / "sema" / "backups"
    ) / now_iso().replace(":", "-").replace(" ", "_")
    result = {
        "claude": "",
        "workbuddy": "",
        "opencode": [],
        "adapters": [],
        "backup": "",
    }

    # Claude Code и WorkBuddy AI: settings.json + PreToolUse.
    rules_by_host = {
        "claude": pol.claude_deny_rules(),
        "workbuddy": pol.workbuddy_deny_rules(),
    }
    for host, relative, matcher in HOST_SETTINGS:
        settings_path = _sync_host_settings(
            project,
            backup_dir=backup_dir,
            relative=relative,
            command=hook_command(project, host),
            matcher=matcher,
            rules=rules_by_host.get(host, pol.claude_deny_rules()),
        )
        result[host] = str(settings_path)

    # OpenCode: плагин и перегенерация адаптеров с правилами.
    plugin_src = ADAPTERS_DIR / "opencode" / "plugins" / "sema-policy"
    plugin_dst = project / ".opencode" / "plugins" / "sema-policy"
    if plugin_src.exists():
        if plugin_dst.is_symlink():
            raise SemaError(f"Символическая ссылка вместо плагина запрещена: {plugin_dst}")
        if plugin_dst.exists():
            _backup_tree(plugin_dst, backup_dir, project)
            shutil.rmtree(plugin_dst)
        shutil.copytree(plugin_src, plugin_dst)
        result["opencode"].append(str(plugin_dst))

    # Агенты, команды и скиллы всех хостов: справка встроена, Python не нужен.
    adapters = write_adapters(
        project, policy=pol, help_text=help_text, backup_dir=backup_dir
    )
    result["adapters"] = adapters
    result["opencode"] = list(adapters)
    if backup_dir.exists():
        result["backup"] = str(backup_dir)
    return result
