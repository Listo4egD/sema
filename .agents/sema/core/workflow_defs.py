"""Чистые определения воркфлоу: шаги, порядок, подписи.

Модуль без побочных эффектов и без импортов ядра — его используют и state, и workflow.
"""
from __future__ import annotations


def _head() -> list[dict]:
    return [
        {"id": "intake", "kind": "orchestrator", "phase": "intake", "title": "уточнение задачи"},
        {"id": "criteria", "kind": "orchestrator", "phase": "criteria", "title": "критерии приёмки"},
    ]


def _work() -> list[dict]:
    return [
        {"id": "worker", "kind": "worker", "title": "работа воркера", "attempts": True},
        {"id": "linter", "kind": "check", "check": "lint", "title": "линтер"},
        {"id": "test_writer", "kind": "worker", "title": "написание тестов", "when": "tests"},
        {"id": "test_runner", "kind": "check", "check": "test", "title": "запуск тестов", "when": "tests"},
    ]


def _tiny_work() -> list[dict]:
    return [
        {"id": "worker", "kind": "worker", "title": "работа воркера", "attempts": True},
        {"id": "linter", "kind": "check", "check": "lint", "title": "линтер"},
    ]


def _tail() -> list[dict]:
    return [
        {"id": "report", "kind": "orchestrator", "phase": "report", "title": "отчёт"},
        {"id": "audit", "kind": "review", "phase": "audit", "title": "аудит", "agent": "sema-auditor"},
        {"id": "knowledge", "kind": "orchestrator", "phase": "knowledge", "title": "обновление знаний"},
        {"id": "done", "kind": "orchestrator", "phase": "done", "title": "завершено"},
    ]


def _design_steps() -> list[dict]:
    return [
        {
            "id": "design",
            "kind": "review",
            "title": "дизайн",
            "agent": "sema-designer",
            "agent_kind": "designer",
            "report_section": "design",
        },
        {
            "id": "design_review",
            "kind": "review",
            "title": "проверка дизайна",
            "agent": "sema-design-reviewer",
            "agent_kind": "design_review",
            "report_section": "design-review",
        },
    ]


def _architecture_steps() -> list[dict]:
    return [
        {
            "id": "architect",
            "kind": "review",
            "title": "архитектура",
            "agent": "sema-architect",
            "agent_kind": "architect",
            "report_section": "architecture",
        },
        {
            "id": "design_review",
            "kind": "review",
            "title": "проверка архитектуры",
            "agent": "sema-design-reviewer",
            "agent_kind": "design_review",
            "report_section": "design-review",
        },
    ]


def _security_design_steps() -> list[dict]:
    return [
        {
            "id": "security_design",
            "kind": "review",
            "title": "модель угроз",
            "agent": "sema-security",
            "agent_kind": "security",
            "report_section": "threat-model",
        },
    ]


def _security_review_steps() -> list[dict]:
    return [
        {
            "id": "security_review",
            "kind": "review",
            "title": "проверка безопасности",
            "agent": "sema-security",
            "agent_kind": "security",
            "report_section": "security-review",
        },
    ]


BUILTIN_STEPS: list[dict] = _head() + _work() + _tail()

BUILTIN_SPEC = {
    "version": 1,
    "id": "default",
    "title": "Стандартный",
    "source": "builtin",
    "steps": BUILTIN_STEPS,
}

# Маршруты выбираются ядром по признакам задачи. Это не свободная генерация:
# набор шагов фиксирован, обязательные проверки нельзя убрать.
PRESET_SPECS: list[dict] = [
    {
        "version": 1,
        "id": "tiny",
        "title": "Быстрый",
        "source": "preset",
        "about": "мелкая правка: один воркер, линтер и аудит",
        "steps": _head() + _tiny_work() + _tail(),
    },
    {
        "version": 1,
        "id": "feature",
        "title": "Доработка",
        "source": "preset",
        "about": "обычная фича: контекст, реализация, линтер, тесты, аудит",
        "steps": _head() + _work() + _tail(),
    },
    {
        "version": 1,
        "id": "design",
        "title": "Дизайн",
        "source": "preset",
        "about": "UI/UX: дизайн, независимая проверка, затем реализация",
        "steps": _head() + _design_steps() + _work() + _tail(),
    },
    {
        "version": 1,
        "id": "app",
        "title": "Приложение",
        "source": "preset",
        "about": "новое приложение: архитектура, проверка, реализация, проверки",
        "steps": _head() + _architecture_steps() + _work() + _tail(),
    },
    {
        "version": 1,
        "id": "risky",
        "title": "Рискованный",
        "source": "preset",
        "about": "авторизация, платежи, миграции: модель угроз, архитектура, security-ревью",
        "steps": (
            _head()
            + _security_design_steps()
            + _architecture_steps()
            + _work()
            + _security_review_steps()
            + _tail()
        ),
    },
]

STEP_KINDS = {"orchestrator", "worker", "check", "review", "custom"}
CHECKS = {"lint", "test"}
PHASES = {
    "intake", "plan", "criteria", "slice", "report", "audit", "knowledge", "done",
}
TAIL_PHASES = ("report", "audit", "knowledge", "done")
HEAD_PHASES = ("intake", "criteria")


def labels(steps: list[dict]) -> dict[str, str]:
    return {str(step.get("id")): str(step.get("title") or step.get("id")) for step in steps}


def step_by_id(steps: list[dict], step_id: str) -> dict | None:
    for step in steps:
        if step.get("id") == step_id:
            return step
    return None


def index_of(steps: list[dict], step_id: str) -> int:
    for index, step in enumerate(steps):
        if step.get("id") == step_id:
            return index
    return 0


def enabled(step: dict, tests_on: bool) -> bool:
    return not (step.get("when") == "tests" and not tests_on)


def next_step(steps: list[dict], current: str, tests_on: bool) -> str:
    start = index_of(steps, current)
    for step in steps[start + 1:]:
        if enabled(step, tests_on):
            return str(step["id"])
    return "done" if any(step.get("id") == "done" for step in steps) else str(steps[-1]["id"])


def allowed_targets(steps: list[dict], current: str, tests_on: bool) -> set[str]:
    return {current, next_step(steps, current, tests_on)}


def first_worker(steps: list[dict]) -> str:
    for step in steps:
        if step.get("kind") == "worker" and step.get("attempts"):
            return str(step["id"])
    for step in steps:
        if step.get("kind") == "worker":
            return str(step["id"])
    return "worker"


def is_worker(step: dict) -> bool:
    return step.get("kind") == "worker"


def is_read_only(step: dict) -> bool:
    return step.get("kind") in ("check", "review")


def step_agent(step: dict) -> str:
    """Профиль, исполняющий шаг. Пустая строка — шаг ведёт оркестратор или проверка."""
    agent = step.get("agent")
    if agent:
        return str(agent)
    kind = step.get("kind")
    step_id = str(step.get("id") or "")
    if kind == "worker":
        if step_id == "test_writer" or step.get("writes") == "tests":
            return "sema-tester"
        return "sema-worker"
    if kind == "review":
        return f"sema-{step.get('phase') or step_id}"
    if kind == "custom":
        return f"sema-{step_id}"
    return ""


def parallelizable(step: dict) -> bool:
    return bool(step.get("parallel", True)) and is_read_only(step)


def normalize_spec(spec: dict) -> dict:
    """Приводит spec к каноническому виду, не меняя порядок шагов."""
    result = dict(spec)
    result["version"] = 1
    result["id"] = str(result.get("id") or "custom")
    result["title"] = str(result.get("title") or result["id"])
    result["source"] = str(result.get("source") or "user")
    steps: list[dict] = []
    seen: set[str] = set()
    for raw in spec.get("steps") or []:
        step = dict(raw)
        step_id = str(step.get("id") or "").strip() or "step"
        base = step_id
        counter = 2
        while step_id in seen:
            step_id = f"{base}-{counter}"
            counter += 1
        step["id"] = step_id
        step["kind"] = str(step.get("kind") or "custom")
        step["title"] = str(step.get("title") or step_id)
        if step["kind"] == "check":
            step["check"] = str(step.get("check") or "lint")
        seen.add(step_id)
        steps.append(step)
    result["steps"] = steps
    return result
