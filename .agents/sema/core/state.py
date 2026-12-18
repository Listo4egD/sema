"""Машина состояний задачи.

Инвариант: `state.json` и `plan.md` пишет только ядро. Агент не может
«соврать» о статусе — он только вызывает команды CLI.
"""
from __future__ import annotations

from pathlib import Path

from paths import (
    RUNS_DIR,
    load_config,
    now_iso,
    read_json,
    sha256_text,
    slug,
    today,
    write_json,
    write_text,
)
import workflow_defs as wf

STATUS_LABELS = {
    "active": "в работе",
    "blocked": "заблокирована",
    "failed": "провалена",
    "done": "завершена",
}

HISTORY_LABELS = {
    "created": "создана",
    "configured": "настроена",
    "ok": "шаг выполнен",
    "note": "заметка",
    "workflow": "смена воркфлоу",
    "execution": "исполнение",
    "parallel-plan": "параллельный план",
    "retry": "новая попытка",
    "done": "завершена",
    "failed": "провал",
    "infra": "сбой инфраструктуры",
    "agent": "выбран профиль",
}


class SemaError(Exception):
    """Ожидаемая ошибка ядра: печатается без трейсбека."""


class Task:
    def __init__(self, task_id: str):
        self.id = task_id
        self.dir = RUNS_DIR / task_id
        self.state_file = self.dir / "state.json"
        self.input_file = self.dir / "task.json"
        if not self.state_file.exists():
            raise SemaError(f"Задача не найдена: {task_id}")
        self.state = read_json(self.state_file, {})
        self.input = read_json(self.input_file, {})

    # ------------------------------------------------------------------ info
    @property
    def target(self) -> Path:
        return Path(self.state.get("target") or ".").expanduser()

    @property
    def flags(self) -> dict:
        return self.state.setdefault("flags", {})

    @property
    def steps(self) -> list[dict]:
        """Снимок воркфлоу задачи; старые задачи получают стандартный."""
        workflow = self.state.get("workflow")
        if isinstance(workflow, dict) and isinstance(workflow.get("steps"), list):
            return [dict(step) for step in workflow["steps"] if isinstance(step, dict)]
        return [dict(step) for step in wf.BUILTIN_STEPS]

    @property
    def step_labels(self) -> dict[str, str]:
        return wf.labels(self.steps)

    @property
    def current_step(self) -> dict:
        step = wf.step_by_id(self.steps, self.state.get("stage", "intake"))
        return step or self.steps[0]

    def step_title(self, step_id: str | None = None) -> str:
        labels = self.step_labels
        key = step_id or self.state.get("stage", "")
        return labels.get(key, key)

    def anchor(self) -> str:
        s = self.state
        return (
            f"Задача: {self.id} — «{s.get('title', '')}»\n"
            f"Стадия: {self.step_title()} · "
            f"попытка {s.get('attempt', 0)}/{s.get('max_attempts', 3)} · "
            f"обновлено {s.get('updated', '')}"
        )

    def path(self, *parts: str) -> Path:
        return self.dir.joinpath(*parts)

    def report(self, name: str) -> Path:
        return self.dir / "reports" / name

    # ----------------------------------------------------------------- state
    def save(self) -> None:
        self.state["updated"] = now_iso()
        write_json(self.state_file, self.state)
        write_text(self.dir / "plan.md", self.render_plan())

    def log(self, stage: str, status: str, note: str = "", attempt: int | None = None) -> None:
        self.state.setdefault("history", []).append(
            {
                "ts": now_iso(),
                "stage": stage,
                "attempt": self.state.get("attempt", 0) if attempt is None else attempt,
                "status": status,
                "note": note,
            }
        )

    def add_note(self, text: str) -> None:
        self.state.setdefault("notes", []).append({"ts": now_iso(), "text": text})
        self.log(self.state["stage"], "note", text[:120])
        self.save()

    # ------------------------------------------------------------ transitions
    def advance(
        self, to: str | None = None, note: str | None = None, *, force: bool = False
    ) -> str:
        cur = self.state["stage"]
        steps = self.steps
        tests_on = bool(self.flags.get("tests"))
        target_stage = to or wf.next_step(steps, cur, tests_on)
        ids = {str(step["id"]) for step in steps}
        if target_stage not in ids:
            raise SemaError(f"Неизвестная стадия: {target_stage}")
        allowed = wf.allowed_targets(steps, cur, tests_on)
        if not force and target_stage != cur and target_stage not in allowed:
            raise SemaError(
                f"Недопустимый переход: {self.step_title(cur)} → "
                f"{self.step_title(target_stage)}"
            )
        target = wf.step_by_id(steps, target_stage) or {}
        if target.get("kind") == "worker" and target.get("attempts") and cur != target_stage:
            max_attempts = int(self.state.get("max_attempts", 3))
            if int(self.state.get("attempt", 0)) >= max_attempts:
                self.state["status"] = "failed"
                self.log(cur, "failed", "попытки исчерпаны")
                self.save()
                raise SemaError(
                    f"Попытки исчерпаны ({max_attempts}). Заверши задачу: "
                    f"finish {self.id} fail"
                )
            self.state["attempt"] = int(self.state.get("attempt", 0)) + 1
        self.state["stage"] = target_stage
        if target_stage == "done" or target.get("phase") == "done":
            self.state["status"] = "done"
        elif self.state.get("status") in (None, "blocked", "failed"):
            self.state["status"] = "active"
        self._remember_agent(target)
        self.log(target_stage, "ok", note or "")
        self.save()
        return target_stage

    def retry(self, patch_text: str, reason: str = "") -> int:
        """Новая попытка воркера с патчем ошибок. Возвращает номер попытки."""
        max_attempts = int(self.state.get("max_attempts", 3))
        attempt = int(self.state.get("attempt", 0))
        if attempt >= max_attempts:
            self.state["status"] = "failed"
            self.log(self.state["stage"], "failed", "попытки исчерпаны")
            self.save()
            raise SemaError(
                f"Попытки исчерпаны ({max_attempts}). Заверши задачу: finish {self.id} fail"
            )
        attempt += 1
        self.state["attempt"] = attempt
        self.state["stage"] = wf.first_worker(self.steps)
        self.state["status"] = "active"
        self._remember_agent(wf.step_by_id(self.steps, self.state["stage"]) or {})
        write_text(
            self.path("patches", f"attempt-{attempt}.md"),
            f"# Патч ошибок — попытка {attempt}\n\n"
            f"Причина: {reason or 'проверка не пройдена'}\n\n"
            f"{patch_text.strip()}\n",
        )
        self.log("worker", "retry", reason or "патч ошибок")
        self.save()
        return attempt

    def set_flags(
        self,
        *,
        tests: bool | None = None,
        design: str | None = None,
        stack: str | None = None,
        domain: str | None = None,
        sandbox: str | None = None,
    ) -> None:
        flags = self.flags
        if tests is not None:
            flags["tests"] = bool(tests)
        if design is not None:
            flags["design"] = design
        if sandbox is not None:
            flags["sandbox"] = sandbox
        if stack is not None and stack:
            self.state["stack"] = stack
        if domain is not None and domain:
            self.state["domain"] = domain
        self.log("intake", "configured", "флаги обновлены")
        self.save()

    def set_agent(self, agent_id: str) -> None:
        self.state["agent"] = agent_id
        self.log(self.state["stage"], "agent", agent_id)
        self.save()

    def _agent_for(self, step: dict) -> str:
        """Профиль для шага: явный, затем подбор по домену и стеку задачи."""
        agent = wf.step_agent(step)
        if not agent:
            return ""
        if step.get("kind") == "worker" and not step.get("agent"):
            if step.get("id") == "test_writer":
                return agent
            matched = _worker_profile(self.state)
            if matched:
                return matched
        return agent

    def _remember_agent(self, step: dict) -> None:
        """Запоминает профиль рабочего шага, чтобы `finish` обновил статистику."""
        if self.state.get("agent"):
            return
        if step.get("kind") not in ("worker", "custom"):
            return
        agent = self._agent_for(step)
        if agent:
            self.state["agent"] = agent

    def primary_agent(self) -> str:
        """Кто исполнял работу: записанный профиль или первый рабочий шаг."""
        agent = str(self.state.get("agent") or "")
        if agent:
            return agent
        for step in self.steps:
            if step.get("kind") in ("worker", "custom"):
                found = self._agent_for(step)
                if found:
                    return found
        return ""

    def freeze_criteria(self, text: str | None = None) -> str:
        path = self.dir / "acceptance.md"
        if text is not None:
            write_text(path, text if text.endswith("\n") else text + "\n")
        if not path.exists():
            raise SemaError(
                "Критерии приёмки не заданы. Сначала: criteria set <id> --file -"
            )
        body = path.read_text(encoding="utf-8")
        digest = sha256_text(body)
        self.state["acceptance_hash"] = f"sha256:{digest}"
        # Дальше идёт следующий шаг: дизайн/архитектура, если они есть в маршруте,
        # иначе первый воркер. Пропускать проектирование нельзя.
        self.advance(note="критерии заморожены")
        return digest

    def finish(self, ok: bool) -> None:
        if ok:
            self.state["status"] = "done"
            self.state["stage"] = "done"
            self.log("done", "done", "задача завершена")
        else:
            self.state["status"] = "failed"
            self.log(self.state["stage"], "failed", "задача провалена")
        self.save()

    # ------------------------------------------------------------------ plan
    def render_plan(self) -> str:
        s = self.state
        flags = s.get("flags", {})
        current = s.get("stage", "intake")
        steps = self.steps
        ids = [str(step["id"]) for step in steps]
        current_index = ids.index(current) if current in ids else 0
        tests_on = bool(flags.get("tests"))
        lines: list[str] = []

        lines.append(f"# Задача: {s.get('title', '')}")
        lines.append("")
        lines.append(f"- ИД: `{self.id}`")
        lines.append(
            f"- Домен / стек: {s.get('domain') or '—'} / {s.get('stack') or '—'}"
        )
        lines.append(f"- Цель: `{s.get('target')}`")
        workflow = s.get("workflow") or {}
        if workflow.get("title"):
            lines.append(f"- Воркфлоу: {workflow.get('title')} (`{workflow.get('id')}`)")
        route = s.get("route") or {}
        if route.get("preset"):
            reasons = "; ".join(route.get("reasons") or [])
            lines.append(
                f"- Маршрут: {route.get('title', '')} (`{route['preset']}`)"
                + (f" — {reasons}" if reasons else "")
            )
        lines.append(
            "- Флаги: тесты: {tests} · дизайн: {design} · песочница: {sandbox}".format(
                tests="да" if tests_on else ("нет" if flags.get("tests") is False else "не выяснено"),
                design=flags.get("design") or "нет",
                sandbox=flags.get("sandbox") or "auto",
            )
        )
        lines.append(
            f"- Статус: {STATUS_LABELS.get(s.get('status'), s.get('status'))} · "
            f"стадия: {self.step_title(current)} · "
            f"попытка {s.get('attempt', 0)}/{s.get('max_attempts', 3)}"
        )
        if s.get("agent"):
            lines.append(f"- Профиль агента: `{s['agent']}`")
        lines.append(f"- Обновлено: {s.get('updated', '')}")
        lines.append("")
        lines.append("## Чек-лист")
        for index, step in enumerate(steps):
            step_id = str(step["id"])
            if step.get("when") == "tests" and not tests_on:
                mark, suffix = "-", " (отключено)"
            elif index < current_index or current == "done":
                mark, suffix = "x", ""
            elif index == current_index:
                mark = "!" if s.get("status") in ("blocked", "failed") else ">"
                suffix = ""
            else:
                mark, suffix = " ", ""
            lines.append(f"- [{mark}] {step.get('title', step_id)}{suffix}")
        lines.append("")

        notes = s.get("notes") or []
        if notes:
            lines.append("## Заметки")
            for item in notes[-10:]:
                lines.append(f"- `{item.get('ts', '')}` {item.get('text', '')}")
            lines.append("")

        action = next_action(s)
        lines.append("## Следующее действие")
        lines.append(f"- {action['action']}")
        if action.get("command"):
            lines.append(f"- Команда: `{action['command']}`")
        if action.get("question"):
            lines.append(f"- Вопрос пользователю: {action['question']}")
        lines.append("")

        history = s.get("history") or []
        if history:
            lines.append("## История")
            for item in history[-8:]:
                note = item.get("note") or ""
                stage = self.step_title(str(item.get("stage") or ""))
                status_raw = str(item.get("status") or "")
                status = HISTORY_LABELS.get(status_raw, status_raw)
                lines.append(
                    f"- `{item.get('ts', '')}` {stage} · "
                    f"{status} · попытка {item.get('attempt')}"
                    + (f" - {note}" if note else "")
                )
            lines.append("")
        return "\n".join(lines)


# ------------------------------------------------------------------ helpers
def _steps(state: dict) -> list[dict]:
    workflow = state.get("workflow")
    if isinstance(workflow, dict) and isinstance(workflow.get("steps"), list):
        steps = [dict(step) for step in workflow["steps"] if isinstance(step, dict)]
        if steps:
            return steps
    return [dict(step) for step in wf.BUILTIN_STEPS]


def default_next(state: dict) -> str:
    steps = _steps(state)
    tests_on = bool(state.get("flags", {}).get("tests"))
    return wf.next_step(steps, state.get("stage", "intake"), tests_on)


def _worker_profile(state: dict) -> str:
    """Профиль воркера по домену и стеку задачи. Подбор тот же, что у registry match."""
    from registry import match

    found = match(state.get("domain") or "", state.get("stack") or "")
    return str(found.get("id")) if found else ""


def next_action(state: dict) -> dict:
    """Что делать дальше. Используется командой `next` и в plan.md."""
    task_id = state.get("id", "<id>")
    stage = state.get("stage", "intake")
    flags = state.get("flags", {})
    attempt = state.get("attempt", 0)
    status = state.get("status", "active")
    cli = "python .agents/sema/core/cli.py"
    context = f"runs/{task_id}/context/attempt-{max(attempt, 1)}.md"
    steps = _steps(state)
    step = wf.step_by_id(steps, stage) or steps[0]
    kind = step.get("kind")
    phase = step.get("phase")
    title = step.get("title") or stage

    if status == "failed":
        return {
            "stage": stage,
            "action": "Задача провалена: попытки исчерпаны. Заверши её или ответвь от рабочей попытки.",
            "command": f"{cli} fork {task_id} --at {max(attempt - 1, 1)}",
            "hint": f"или: {cli} finish {task_id} fail",
            "needs_user": True,
            "question": "Завершаем задачу или пробуем другой подход?",
        }
    if status == "blocked":
        return {
            "stage": stage,
            "action": "Задача заблокирована ошибкой окружения. Нужно решение пользователя.",
            "command": f"{cli} configure {task_id} --sandbox subprocess",
            "hint": "после решения: advance, чтобы вернуть задачу в работу",
            "needs_user": True,
            "question": "Установить инструмент, сменить песочницу или отложить задачу?",
        }

    execution = state.get("execution")
    if (
        kind == "worker"
        and step.get("attempts")
        and isinstance(execution, dict)
        and not execution.get("decided")
    ):
        return {
            "stage": stage,
            "action": (
                "Оцени, можно ли выполнить задачу параллельно несколькими агентами. "
                "Если нет — зафиксируй последовательный режим."
            ),
            "command": f"{cli} parallel start {task_id} --mode sequential|parallel",
            "hint": f"план разбиения: {cli} parallel plan {task_id} --file -",
            "needs_user": True,
            "question": "Запускаем последовательно (по умолчанию) или параллельно?",
        }

    if phase == "intake":
        return {
            "stage": stage,
            "action": "Уточни у пользователя тесты и способ проверки дизайна.",
            "command": f"{cli} configure {task_id} --tests yes|no --design none|manual|auto",
            "needs_user": True,
            "question": "Нужны тесты? Как проверяем визуальную часть (если применимо)?",
        }
    if phase == "plan":
        if flags.get("tests") is None:
            return {
                "stage": stage,
                "action": "Сначала выясни у пользователя, нужны ли тесты.",
                "command": f"{cli} configure {task_id} --tests yes|no",
                "needs_user": True,
                "question": "Нужны тесты?",
            }
        return {
            "stage": stage,
            "action": "Составь короткий план и запиши его, затем перейди к критериям.",
            "command": f"{cli} plan note {task_id} --file -",
            "hint": f"после записи: {cli} advance {task_id} --to {wf.next_step(steps, stage, bool(flags.get('tests')))}",
            "needs_user": False,
        }
    if phase == "criteria":
        return {
            "stage": stage,
            "action": "Сформулируй критерии приёмки, покажи пользователю; после согласия заморозь.",
            "command": f"{cli} criteria set {task_id} --file -",
            "hint": f"после согласия: {cli} criteria freeze {task_id}",
            "needs_user": True,
            "question": "Утверждаешь критерии приёмки?",
        }
    if kind == "check":
        check = step.get("check") or "lint"
        return {
            "stage": stage,
            "action": f"Запусти {'линтер' if check == 'lint' else 'тесты'}.",
            "command": f"{cli} {check} {task_id}",
            "needs_user": False,
        }
    if kind == "worker":
        patch = f"runs/{task_id}/patches/attempt-{attempt}.md"
        if stage == "test_writer" or step.get("writes") == "tests":
            return {
                "stage": stage,
                "action": "Запусти субагента-тестера: тесты строго по acceptance.md.",
                "command": None,
                "hint": f"после отчёта: {cli} advance {task_id}",
                "needs_user": False,
            }
        agent = wf.step_agent(step) or "sema-worker"
        profile = str(state.get("agent") or "")
        note = (
            f" с профилем `agents/profiles/{profile}.md`"
            if profile and profile != agent
            else ""
        )
        return {
            "stage": stage,
            "action": (
                f"Запусти субагента `{agent}`{note}. Передай: путь к контексту `{context}`, "
                f"задачу и (если есть) патч `{patch}`."
            ),
            "command": None,
            "hint": f"после отчёта: {cli} advance {task_id}",
            "needs_user": False,
        }
    if kind == "review":
        if phase == "audit":
            return {
                "stage": stage,
                "action": (
                    "Запусти субагента-аудитора: сверка с acceptance.md. "
                    "Запиши вердикт: ok — принять, fail — вернуть на доработку "
                    "(ядро сразу откроет новую попытку)."
                ),
                "command": (
                    f"{cli} report add {task_id} "
                    "--section audit --verdict ok --file -"
                ),
                "hint": (
                    f"если аудит не пройден: {cli} report add {task_id} "
                    "--section audit --verdict fail --file -"
                ),
                "needs_user": False,
            }
        agent = wf.step_agent(step) or f"sema-{stage}"
        section = step.get("report_section")
        if section:
            return {
                "stage": stage,
                "action": (
                    f"Запусти субагента `{agent}`: {title}. Только чтение, без правок. "
                    "Сохрани его результат как артефакт задачи."
                ),
                "command": f"{cli} report add {task_id} --section {section} --file -",
                "hint": f"после артефакта: {cli} advance {task_id}",
                "needs_user": False,
            }
        return {
            "stage": stage,
            "action": f"Запусти субагента `{agent}`: {title}. Только чтение, без правок.",
            "command": None,
            "hint": f"после отчёта: {cli} advance {task_id}",
            "needs_user": False,
        }
    if kind == "custom":
        agent = wf.step_agent(step) or f"sema-{stage}"
        return {
            "stage": stage,
            "action": (
                f"Выполни шаг «{title}» субагентом `{agent}`. "
                "Если шаг требует записи — делай её последовательно и только в границах задачи."
            ),
            "command": None,
            "hint": f"после отчёта: {cli} advance {task_id}",
            "needs_user": False,
        }
    if phase == "report":
        return {
            "stage": stage,
            "action": "Покажи пользователю сводку и получи решение: принять или дорабатывать.",
            "command": f"{cli} report show {task_id}",
            "needs_user": True,
            "question": "Принимаем результат или дорабатываем?",
        }
    if phase == "knowledge":
        return {
            "stage": stage,
            "action": "Запусти субагента-библиотекаря: уроки из истории попыток → обновление экспертизы.",
            "command": f"{cli} knowledge merge {task_id} --file -",
            "needs_user": False,
        }
    if phase == "done" or stage == "done":
        return {
            "stage": stage,
            "action": "Задача завершена. Можно начинать следующую.",
            "command": f"{cli} list",
            "needs_user": False,
        }
    return {
        "stage": stage,
        "action": f"Выполни шаг «{title}» и запиши результат.",
        "command": f"{cli} advance {task_id}",
        "needs_user": False,
    }


def new_task(
    title: str,
    *,
    domain: str = "programming",
    stack: str = "",
    target: str | None = None,
    tests: bool | None = None,
    design: str = "none",
    sandbox: str | None = None,
    task_id: str | None = None,
    workflow: dict | None = None,
    route: dict | None = None,
    max_attempts: int | None = None,
    context_lines: int | None = None,
) -> Task:
    cfg = load_config()
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    base = task_id or f"{today()}-{slug(title)}"
    candidate = base
    counter = 2
    while (RUNS_DIR / candidate).exists():
        candidate = f"{base}-{counter}"
        counter += 1

    task_dir = RUNS_DIR / candidate
    task_dir.mkdir(parents=True, exist_ok=False)
    target_path = str(Path(target).expanduser().resolve()) if target else ""
    spec = dict(workflow or wf.BUILTIN_SPEC)
    steps = [dict(step) for step in (spec.get("steps") or wf.BUILTIN_STEPS)]
    first_stage = str(steps[0]["id"]) if steps else "intake"

    write_json(
        task_dir / "task.json",
        {
            "id": candidate,
            "title": title,
            "created": now_iso(),
            "domain": domain,
            "stack": stack,
            "target": target_path,
            "tests": tests,
            "design": design,
            "workflow": {"id": spec.get("id"), "title": spec.get("title")},
            "route": route or None,
        },
    )
    write_json(
        task_dir / "state.json",
        {
            "id": candidate,
            "title": title,
            "created": now_iso(),
            "updated": now_iso(),
            "domain": domain,
            "stack": stack,
            "target": target_path,
            "flags": {
                "tests": tests,
                "design": design,
                "sandbox": sandbox or cfg.get("sandbox", {}).get("mode", "auto"),
            },
            "workflow": spec,
            "route": route or None,
            "execution": {"mode": "sequential", "decided": False, "plan": None},
            "stage": first_stage,
            "status": "active",
            "attempt": 0,
            "max_attempts": int(max_attempts or cfg.get("max_attempts", 3)),
            "context_lines": int(context_lines or cfg.get("context_lines_max", 80)),
            "agent": None,
            "acceptance_hash": None,
            "notes": [],
            "history": [],
        },
    )
    task = Task(candidate)
    task.log(first_stage, "created", title)
    task.save()
    return task


def list_tasks() -> list[dict]:
    if not RUNS_DIR.exists():
        return []
    rows: list[dict] = []
    for state_file in sorted(RUNS_DIR.glob("*/state.json")):
        state = read_json(state_file, {}) or {}
        workflow = state.get("workflow") or {}
        steps = workflow.get("steps") if isinstance(workflow, dict) else None
        if not isinstance(steps, list) or not steps:
            steps = wf.BUILTIN_STEPS
        labels = wf.labels(steps)
        stage = state.get("stage", "")
        rows.append(
            {
                "id": state.get("id") or state_file.parent.name,
                "title": state.get("title", ""),
                "stage": stage,
                "stage_label": labels.get(stage, stage),
                "status": state.get("status", ""),
                "attempt": state.get("attempt", 0),
                "updated": state.get("updated", ""),
                "workflow": workflow.get("title") if isinstance(workflow, dict) else "",
            }
        )
    rows.sort(key=lambda row: row.get("updated") or "", reverse=True)
    return rows


def resolve(task_id: str | None) -> Task | None:
    """Найти задачу: явный ИД → последняя активная → единственная активная.

    Возвращает None, если без ИД выбрать нельзя (несколько активных).
    """
    if task_id:
        return Task(task_id)
    rows = list_tasks()
    if not rows:
        raise SemaError("Задач пока нет. Создай: new \"<задача>\" --target <путь>")
    active = [row for row in rows if row.get("status") in ("active", "blocked")]
    if len(active) == 1:
        return Task(active[0]["id"])
    if not active:
        return Task(rows[0]["id"])
    return None
