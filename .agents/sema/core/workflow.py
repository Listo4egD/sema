"""Воркфлоу SEMA: хранение, разбор описания словами, генерация агентов."""
from __future__ import annotations

import re
from pathlib import Path

import policy as policy_mod
import registry as registry_mod
import workflow_defs as wf
from paths import SEMA_ROOT, read_json, read_text, slug, today, write_json, write_text
from state import SemaError

WORKFLOWS_DIR = SEMA_ROOT / "workflows"
ACTIVE_PATH = WORKFLOWS_DIR / "active.json"

# ИД маршрутов зарезервированы: пользовательский воркфлоу не должен
# подменять пресет и обходить его обязательные проверки.
RESERVED_IDS = {"default", "tiny", "feature", "design", "app", "risky"}

KNOWN_AGENTS = {
    "sema-mentor",
    "sema-worker",
    "sema-tester",
    "sema-auditor",
    "sema-librarian",
}

_HEAD_TITLES = {
    "уточнение", "уточни",
}
_TAIL_TITLES = {
    "отчёт", "отчет", "итог", "аудит", "знани", "заверш",
}
_SEPARATORS = re.compile(
    r"\s*(?:->|→|=>|,|;|\n|\r|затем|потом|после этого|далее)\s*",
    re.IGNORECASE,
)


def _copy_steps(steps: list[dict]) -> list[dict]:
    return [dict(step) for step in steps]


# ------------------------------------------------------------------- storage
def load_all() -> list[dict]:
    specs = [dict(wf.BUILTIN_SPEC, steps=_copy_steps(wf.BUILTIN_STEPS))]
    for preset in wf.PRESET_SPECS:
        specs.append(dict(preset, steps=_copy_steps(preset.get("steps") or [])))
    if WORKFLOWS_DIR.exists():
        for path in sorted(WORKFLOWS_DIR.glob("*.json")):
            if path.name == "active.json":
                continue
            data = read_json(path, None)
            if isinstance(data, dict) and isinstance(data.get("steps"), list):
                data.setdefault("source", "user")
                specs.append(data)
    return specs


def preset(name: str) -> dict:
    """Вернуть системный маршрут по ИД, минуя пользовательские воркфлоу."""
    for spec in wf.PRESET_SPECS:
        if str(spec.get("id")) == str(name):
            return dict(spec, steps=_copy_steps(spec.get("steps") or []))
    raise SemaError(f"Маршрут не найден: {name}")


def active() -> dict:
    data = read_json(ACTIVE_PATH, {}) or {}
    wanted = str(data.get("id") or "") if isinstance(data, dict) else ""
    if wanted:
        try:
            return resolve(wanted)
        except SemaError:
            pass
    return load_all()[0]


def set_active(name: str) -> dict:
    spec = resolve(name)
    WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    write_json(ACTIVE_PATH, {"id": spec["id"], "updated": today()})
    return spec


def _prefer_user(specs: list[dict]) -> list[dict]:
    """Пользовательский воркфлоу важнее пресета с тем же названием."""
    users = [spec for spec in specs if spec.get("source") == "user"]
    return users if len(users) == 1 else specs


def resolve(name: str) -> dict:
    query = (name or "").strip().lower()
    if not query:
        return active()
    specs = load_all()
    exact = [
        spec for spec in specs
        if str(spec.get("id", "")).lower() == query
        or str(spec.get("title", "")).lower() == query
    ]
    exact = _prefer_user(exact)
    if len(exact) == 1:
        return exact[0]
    partial = [
        spec for spec in specs
        if query in str(spec.get("id", "")).lower()
        or query in str(spec.get("title", "")).lower()
    ]
    partial = _prefer_user(partial)
    if len(partial) == 1:
        return partial[0]
    if not partial:
        available = ", ".join(f"{spec['title']} ({spec['id']})" for spec in specs)
        raise SemaError(f"Воркфлоу не найден: {name}. Доступны: {available}")
    options = ", ".join(f"{spec['title']} ({spec['id']})" for spec in partial)
    raise SemaError(f"Несколько воркфлоу подходят: {options}. Уточни название.")


def save(spec: dict, *, force: bool = False) -> Path:
    spec = wf.normalize_spec(spec)
    spec.setdefault("source", "user")
    if str(spec.get("id")) in RESERVED_IDS:
        raise SemaError(
            f"Идентификатор «{spec.get('id')}» зарезервирован за системным маршрутом. "
            "Выбери другое имя или ИД."
        )
    spec["created"] = spec.get("created") or today()
    errors = validate(spec)
    if errors:
        raise SemaError("Воркфлоу отклонён: " + "; ".join(errors))
    WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    path = WORKFLOWS_DIR / f"{spec['id']}.json"
    if path.exists() and not force:
        raise SemaError(f"Воркфлоу уже существует: {spec['id']} (--force — перезаписать)")
    write_json(path, spec)
    return path


def render(spec: dict) -> str:
    kind_labels = {
        "orchestrator": "оркестратор",
        "worker": "воркер",
        "check": "проверка",
        "review": "ревью",
        "custom": "свой шаг",
    }
    lines = [f"Воркфлоу: {spec.get('title')} ({spec.get('id')})", ""]
    for index, step in enumerate(spec.get("steps") or [], 1):
        kind = step.get("kind", "custom")
        suffix = ""
        if kind == "check":
            suffix = f": {step.get('check')}"
        if step.get("when") == "tests":
            suffix += " (если тесты включены)"
        if step.get("agent"):
            suffix += f" · агент {step['agent']}"
        lines.append(f"{index:>2}. [{kind_labels.get(kind, kind)}] {step.get('title')}{suffix}")
    return "\n".join(lines)


def validate(spec: dict) -> list[str]:
    errors: list[str] = []
    steps = spec.get("steps")
    if not isinstance(steps, list) or not steps:
        return ["нет шагов"]
    ids: set[str] = set()
    for step in steps:
        step_id = str(step.get("id") or "")
        if not step_id:
            errors.append("шаг без id")
        elif step_id in ids:
            errors.append(f"повторяется id шага: {step_id}")
        ids.add(step_id)
        kind = step.get("kind")
        if kind not in wf.STEP_KINDS:
            errors.append(f"{step_id}: неизвестный тип {kind}")
        if kind == "check" and step.get("check") not in wf.CHECKS:
            errors.append(f"{step_id}: проверка должна быть lint или test")
        if kind == "orchestrator" and step.get("phase") not in wf.PHASES:
            errors.append(f"{step_id}: неизвестная фаза {step.get('phase')}")
    first = steps[0]
    if not (first.get("kind") == "orchestrator" and first.get("phase") == "intake"):
        errors.append("первый шаг должен быть оркестратором (фаза intake)")
    last = steps[-1]
    if not (last.get("kind") == "orchestrator" and last.get("phase") == "done"):
        errors.append("последний шаг должен быть оркестратором (фаза done)")
    phases = {str(step.get("phase")) for step in steps if step.get("phase")}
    for required in ("intake", "criteria", "report", "audit", "knowledge"):
        if required not in phases:
            errors.append(f"нет системного шага: {required}")
    has_action = any(
        step.get("kind") in ("worker", "check", "review", "custom") for step in steps
    )
    if not has_action:
        errors.append("нет ни одного рабочего шага")
    return errors


# --------------------------------------------------------------- text parse
def _infer(chunk: str) -> dict:
    low = chunk.lower()
    if any(token in low for token in ("уточн",)) or low in _HEAD_TITLES:
        return {"kind": "orchestrator", "phase": "intake", "system": True}
    if low.startswith("план") or low == "план":
        return {"kind": "orchestrator", "phase": "plan", "system": True}
    if "критери" in low or "приёмк" in low or "приемк" in low:
        return {"kind": "orchestrator", "phase": "criteria", "system": True}
    if "аудит" in low:
        return {"kind": "orchestrator", "phase": "audit", "system": True}
    if "отчёт" in low or "отчет" in low or "итог" in low:
        return {"kind": "orchestrator", "phase": "report", "system": True}
    if "знани" in low:
        return {"kind": "orchestrator", "phase": "knowledge", "system": True}
    if "линт" in low or "статическ" in low:
        return {"kind": "check", "check": "lint"}
    if "тест" in low:
        return {"kind": "check", "check": "test"}
    if "безопас" in low or "уязвим" in low or "security" in low:
        return {"kind": "review", "agent_kind": "security"}
    if "анализ" in low or "контекст" in low or "исслед" in low or "разбор" in low:
        return {"kind": "review", "agent_kind": "analyst"}
    if "ревью" in low or "провер" in low:
        return {"kind": "review"}
    if "докум" in low:
        return {"kind": "worker", "attempts": True}
    if any(token in low for token in ("напис", "реализ", "код", "измен", "фикс", "исправ", "добав")):
        return {"kind": "worker", "attempts": True}
    return {"kind": "custom"}


def from_text(text: str, *, name: str = "", workflow_id: str = "") -> dict:
    raw = (text or "").strip()
    if not raw:
        raise SemaError("Пустое описание воркфлоу")
    chunks = [chunk.strip(" .-–—\t") for chunk in _SEPARATORS.split(raw)]
    chunks = [re.sub(r"^\s*\d+[.)]\s*", "", chunk) for chunk in chunks if chunk.strip()]
    if not chunks:
        raise SemaError("Не удалось разобрать описание воркфлоу")

    steps: list[dict] = []
    used: set[str] = set()
    for chunk in chunks:
        info = _infer(chunk)
        kind = info.pop("kind")
        system = info.pop("system", False)
        if system:
            continue  # системные шаги добавляются автоматически
        title = chunk[:1].upper() + chunk[1:] if chunk else "Шаг"
        base = slug(title, 28) or "step"
        step_id = base
        counter = 2
        while step_id in used:
            step_id = f"{base}-{counter}"
            counter += 1
        used.add(step_id)
        step = {"id": step_id, "kind": kind, "title": title}
        step.update(info)
        if kind == "worker":
            step.setdefault("attempts", True)
        if kind in ("review", "custom"):
            step.setdefault("parallel", True)
        steps.append(step)

    if not steps:
        raise SemaError("В описании нет ни одного шага, кроме системных")

    head = _copy_steps(
        [step for step in wf.BUILTIN_STEPS if step.get("phase") in wf.HEAD_PHASES]
    )
    tail_phases = {"report", "audit", "knowledge", "done"}
    tail = [
        dict(step) for step in wf.BUILTIN_STEPS
        if step.get("phase") in tail_phases
    ]
    spec = {
        "version": 1,
        "id": workflow_id or slug(name or "workflow", 32),
        "title": name or "Свой воркфлоу",
        "source": "user",
        "steps": head + steps + tail,
    }
    spec = wf.normalize_spec(spec)
    return spec


# ------------------------------------------------------------------- agents
SAFE_DEV_RULES = (
    "## Безопасная разработка\n"
    "- безопасность и качество важнее скорости; не ослабляй защиту «чтобы заработало»;\n"
    "- проверяй внешний ввод, права доступа и пути; не доверяй данным и симлинкам;\n"
    "- SQL — параметризованный, команды — без shell и склейки строк;\n"
    "- никаких секретов в коде, логах и отчётах; не отключай TLS/CORS/CSP/валидацию;\n"
    "- минимальный диф, стиль проекта, явная обработка ошибок, освобождение ресурсов;\n"
    "- сохраняй совместимость API и данных; миграции описывай явно;\n"
    "- архитектура: сначала границы и потоки данных, зависимости направляй внутрь;\n"
    "- небезопасное требование — остановись и объясни риск.\n\n"
)


def _profile_text(step: dict) -> str:
    title = step.get("title") or step.get("id")
    kind = step.get("kind") or "custom"
    agent_kind = step.get("agent_kind") or kind
    if kind == "custom":
        focus = (
            "Выполни шаг строго по его названию и границам задачи. Если нужна запись — "
            "меняй только целевые файлы, последовательно, без затрагивания секретов."
        )
        read_only = False
    elif agent_kind == "security":
        focus = "Ищи уязвимости, утечки секретов, небезопасные зависимости и ошибки доступа."
        read_only = True
    elif agent_kind == "designer":
        focus = (
            "Спроектируй UI/UX: сценарии, экраны и состояния (пусто, загрузка, ошибка, успех), "
            "компоненты, доступность, адаптивность и компромиссы."
        )
        read_only = True
    elif agent_kind == "architect":
        focus = (
            "Спроектируй архитектуру: границы, зависимости, потоки данных, API, хранение, "
            "отказы, безопасность, миграции и компромиссы."
        )
        read_only = True
    elif agent_kind == "design_review":
        focus = (
            "Проверь дизайн или архитектуру на полноту, непротиворечивость, безопасность, "
            "доступность и реализуемость. Найди пробелы и открытые вопросы."
        )
        read_only = True
    elif agent_kind == "analyst":
        focus = "Разбери контекст задачи: затронутые файлы, зависимости, риски и точки изменения."
        read_only = True
    else:
        focus = "Выполни шаг строго в описанных границах и запиши результат."
        read_only = True
    restrictions = (
        "- только чтение: не изменяй файлы проекта и `.agents/sema/`;\n"
        if read_only
        else "- запись только в файлы, необходимые для шага; не трогай `.agents/sema/`;\n"
    )
    safety = "" if read_only else SAFE_DEV_RULES
    if agent_kind in ("designer", "architect", "design_review"):
        report_rule = (
            "## Артефакт\n"
            "До 60 строк, без воды: решения и обоснование, риски, открытые вопросы. "
            "Не пересказывай задачу.\n"
        )
    else:
        report_rule = (
            "## Отчёт\n"
            "Не более 10 строк: что сделано, изменённые файлы, находки с `файл:строка`, "
            "серьёзность и что исправить. Если проблем нет — напиши `чисто`.\n"
        )
    return (
        f"# Роль: {title}\n\n"
        f"Ты — субагент SEMA «{title}». {focus}\n\n"
        "## Вход\n"
        "- текст задачи и критерии приёмки (`acceptance.md`);\n"
        "- срез контекста `runs/<ид>/context/attempt-N.md`;\n"
        "- список изменённых файлов и патч ошибок, если он есть.\n\n"
        "## Ограничения\n"
        f"{restrictions}"
        "- не выходи за корень проекта;\n"
        "- не читай пути, исключённые политикой;\n"
        "- не запускай линтеры и тесты — это делает ядро;\n"
        "- не меняй `task.json`, `state.json`, `acceptance.md`.\n\n"
        f"{safety}"
        f"{report_rule}"
    )


def _opencode_agent(step: dict, profile: str, policy: policy_mod.Policy) -> str:
    title = step.get("title") or step.get("id")
    rules = policy.opencode_rules()
    write_kind = step.get("kind") in ("worker", "custom")
    edit_effect = "allow" if write_kind else "deny"
    mode = "SEMA-{0} — шаг воркфлоу".format(title)
    return (
        "---\n"
        f"description: {mode}\n"
        "mode: subagent\n"
        "permissions:\n"
        "  - action: edit\n"
        '    resource: "*"\n'
        f"    effect: {edit_effect}\n"
        "  - action: shell\n"
        '    resource: "*"\n'
        "    effect: deny\n"
        f"{rules}\n"
        "steps: 30\n"
        "---\n\n"
        f"{profile}"
    )


def _claude_agent(step: dict, profile: str) -> str:
    title = step.get("title") or step.get("id")
    tools = (
        "Read, Grep, Glob, Edit, Write"
        if step.get("kind") in ("worker", "custom")
        else "Read, Grep, Glob"
    )
    return (
        "---\n"
        f"description: SEMA-{title} — шаг воркфлоу\n"
        f"tools: {tools}\n"
        "---\n\n"
        f"{profile}"
    )


def _workbuddy_agent(step: dict, profile: str, agent_id: str) -> str:
    title = step.get("title") or step.get("id")
    write_kind = step.get("kind") in ("worker", "custom")
    tools = (
        "Read, Write, Edit, Glob, Grep"
        if write_kind
        else "Read, Glob, Grep"
    )
    turns = 80 if write_kind else 60
    return (
        "---\n"
        f"name: {agent_id}\n"
        f"description: SEMA-{title} — шаг воркфлоу\n"
        f"tools: {tools}\n"
        f"maxTurns: {turns}\n"
        "---\n\n"
        f"{profile}"
    )


def ensure_agents(spec: dict, *, project: Path | None = None) -> list[str]:
    project = (project or SEMA_ROOT.parent.parent).resolve()
    pol = policy_mod.Policy.for_root(project)
    created: list[str] = []
    for step in spec.get("steps") or []:
        if step.get("kind") not in ("review", "custom") and not step.get("agent"):
            continue
        if step.get("phase") == "audit":
            continue
        agent_id = str(step.get("agent") or f"sema-{step.get('id')}")
        if agent_id in KNOWN_AGENTS:
            continue
        profile_path = SEMA_ROOT / "agents" / "profiles" / f"{agent_id}.md"
        profile = _profile_text(step)
        if not profile_path.exists():
            write_text(profile_path, profile)
            created.append(str(profile_path.relative_to(SEMA_ROOT)))
        if registry_mod.get(agent_id) is None:
            registry_mod.add(
                agent_id,
                f"SEMA: {step.get('title')}",
                domain="any",
                tags=["workflow", str(step.get("id"))],
                prompt=profile,
            )
        opencode = project / ".opencode" / "agents" / f"{agent_id}.md"
        if not opencode.exists():
            write_text(opencode, _opencode_agent(step, profile, pol))
            created.append(str(opencode.relative_to(project)))
        claude = project / ".claude" / "agents" / f"{agent_id}.md"
        if not claude.exists():
            write_text(claude, _claude_agent(step, profile))
            created.append(str(claude.relative_to(project)))
        workbuddy = project / ".workbuddy-ai" / "agents" / f"{agent_id}.md"
        if not workbuddy.exists():
            write_text(workbuddy, _workbuddy_agent(step, profile, agent_id))
            created.append(str(workbuddy.relative_to(project)))
    return created


# ------------------------------------------------------------------- switch
def _has_security_step(steps: list[dict]) -> bool:
    return any(
        step.get("agent_kind") == "security"
        or step.get("id") in ("security_design", "security_review")
        for step in steps
    )


def switch_task(task, name: str, *, force: bool = False) -> dict:
    spec = resolve(name)
    steps = spec.get("steps") or []
    route = task.state.get("route") or {}
    if route.get("preset") == "risky" and not _has_security_step(steps):
        raise SemaError(
            "Риск нельзя понизить: в выбранном воркфлоу нет шага безопасности. "
            "Оставь маршрут risky или добавь шаг безопасности."
        )
    current = task.state.get("stage", "intake")
    head_ids = {
        str(step["id"]) for step in steps
        if step.get("kind") == "orchestrator" and step.get("phase") in wf.HEAD_PHASES
    }
    if current not in head_ids and not force:
        raise SemaError(
            "Воркфлоу можно менять только до первого рабочего шага "
            "(intake/criteria). Для принудительной смены: --force"
        )
    task.state["workflow"] = spec
    if current not in {str(step["id"]) for step in steps}:
        task.state["stage"] = str(steps[0]["id"]) if steps else "intake"
    task.state["execution"] = {"mode": "sequential", "decided": False, "plan": None}
    task.input["workflow"] = {"id": spec.get("id"), "title": spec.get("title")}
    write_json(task.dir / "task.json", task.input)
    task.log(task.state["stage"], "workflow", f"воркфлоу → {spec.get('id')}")
    task.save()
    return spec
