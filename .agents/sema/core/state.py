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

STAGES = [
    "intake",
    "plan",
    "criteria",
    "worker",
    "linter",
    "test_writer",
    "test_runner",
    "report",
    "audit",
    "knowledge",
    "done",
]

STAGE_LABELS = {
    "intake": "уточнение задачи",
    "plan": "план",
    "criteria": "критерии приёмки",
    "worker": "работа воркера",
    "linter": "линтер",
    "test_writer": "написание тестов",
    "test_runner": "запуск тестов",
    "report": "отчёт",
    "audit": "аудит",
    "knowledge": "обновление знаний",
    "done": "завершено",
}

STATUS_LABELS = {
    "active": "в работе",
    "blocked": "заблокирована",
    "failed": "провалена",
    "done": "завершена",
}

ALLOWED = {
    "intake": {"plan"},
    "plan": {"criteria", "worker"},
    "criteria": {"worker"},
    "worker": {"linter"},
    "linter": {"test_writer", "report", "worker"},
    "test_writer": {"test_runner", "worker"},
    "test_runner": {"report", "worker"},
    "report": {"audit", "knowledge", "done"},
    "audit": {"knowledge", "worker", "done"},
    "knowledge": {"done"},
    "done": set(),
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

    def anchor(self) -> str:
        s = self.state
        return (
            f"Задача: {self.id} — «{s.get('title', '')}»\n"
            f"Стадия: {STAGE_LABELS.get(s.get('stage', ''), s.get('stage'))} · "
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
    def advance(self, to: str | None = None, note: str | None = None) -> str:
        cur = self.state["stage"]
        target_stage = to or default_next(self.state)
        if target_stage not in STAGES:
            raise SemaError(f"Неизвестная стадия: {target_stage}")
        if target_stage != cur and target_stage not in ALLOWED.get(cur, set()):
            raise SemaError(
                f"Недопустимый переход: {STAGE_LABELS.get(cur, cur)} → "
                f"{STAGE_LABELS.get(target_stage, target_stage)}"
            )
        if target_stage == "worker" and cur != "worker":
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
        if target_stage == "done":
            self.state["status"] = "done"
        elif self.state.get("status") in (None, "blocked", "failed"):
            self.state["status"] = "active"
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
        self.state["stage"] = "worker"
        self.state["status"] = "active"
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
        self.advance("worker", note="критерии заморожены")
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
        current_index = STAGES.index(current) if current in STAGES else 0
        tests_on = bool(flags.get("tests"))
        lines: list[str] = []

        lines.append(f"# Задача: {s.get('title', '')}")
        lines.append("")
        lines.append(f"- ИД: `{self.id}`")
        lines.append(
            f"- Домен / стек: {s.get('domain') or '—'} / {s.get('stack') or '—'}"
        )
        lines.append(f"- Цель: `{s.get('target')}`")
        lines.append(
            "- Флаги: тесты: {tests} · дизайн: {design} · песочница: {sandbox}".format(
                tests="да" if tests_on else ("нет" if flags.get("tests") is False else "не выяснено"),
                design=flags.get("design") or "нет",
                sandbox=flags.get("sandbox") or "auto",
            )
        )
        lines.append(
            f"- Статус: {STATUS_LABELS.get(s.get('status'), s.get('status'))} · "
            f"стадия: {STAGE_LABELS.get(current, current)} · "
            f"попытка {s.get('attempt', 0)}/{s.get('max_attempts', 3)}"
        )
        if s.get("agent"):
            lines.append(f"- Профиль агента: `{s['agent']}`")
        lines.append(f"- Обновлено: {s.get('updated', '')}")
        lines.append("")
        lines.append("## Чек-лист")
        for index, stage in enumerate(STAGES):
            if stage in ("test_writer", "test_runner") and not tests_on:
                mark, suffix = "-", " (отключено)"
            elif index < current_index or current == "done":
                mark, suffix = "x", ""
            elif index == current_index:
                mark = "!" if s.get("status") in ("blocked", "failed") else ">"
                suffix = ""
            else:
                mark, suffix = " ", ""
            lines.append(f"- [{mark}] {STAGE_LABELS[stage]}{suffix}")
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
                lines.append(
                    f"- `{item.get('ts', '')}` {item.get('stage')} · "
                    f"{item.get('status')} · попытка {item.get('attempt')}"
                    + (f" — {note}" if note else "")
                )
            lines.append("")
        return "\n".join(lines)


# ------------------------------------------------------------------ helpers
def default_next(state: dict) -> str:
    cur = state.get("stage", "intake")
    tests_on = bool(state.get("flags", {}).get("tests"))
    mapping = {
        "intake": "plan",
        "plan": "criteria",
        "criteria": "worker",
        "worker": "linter",
        "linter": "test_writer" if tests_on else "report",
        "test_writer": "test_runner",
        "test_runner": "report",
        "report": "audit",
        "audit": "knowledge",
        "knowledge": "done",
    }
    return mapping.get(cur, "done")


def next_action(state: dict) -> dict:
    """Что делать дальше. Используется командой `next` и в plan.md."""
    task_id = state.get("id", "<id>")
    stage = state.get("stage", "intake")
    flags = state.get("flags", {})
    attempt = state.get("attempt", 0)
    status = state.get("status", "active")
    cli = "python .agents/sema/core/cli.py"
    context = f"runs/{task_id}/context/attempt-{max(attempt, 1)}.md"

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

    if stage == "intake":
        return {
            "stage": stage,
            "action": "Уточни у пользователя тесты и способ проверки дизайна.",
            "command": f"{cli} configure {task_id} --tests yes|no --design none|manual|auto",
            "needs_user": True,
            "question": "Нужны тесты? Как проверяем визуальную часть (если применимо)?",
        }
    if stage == "plan":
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
            "hint": f"после записи: {cli} advance {task_id} --to criteria",
            "needs_user": False,
        }
    if stage == "criteria":
        return {
            "stage": stage,
            "action": "Сформулируй критерии приёмки, покажи пользователю; после согласия заморозь.",
            "command": f"{cli} criteria set {task_id} --file -",
            "hint": f"после согласия: {cli} criteria freeze {task_id}",
            "needs_user": True,
            "question": "Утверждаешь критерии приёмки?",
        }
    if stage == "worker":
        patch = f"runs/{task_id}/patches/attempt-{attempt}.md"
        return {
            "stage": stage,
            "action": (
                f"Запусти субагента-воркера. Передай: путь к контексту `{context}`, "
                f"задачу и (если есть) патч `{patch}`."
            ),
            "command": None,
            "needs_user": False,
        }
    if stage == "linter":
        return {
            "stage": stage,
            "action": "Запусти линтер.",
            "command": f"{cli} lint {task_id}",
            "needs_user": False,
        }
    if stage == "test_writer":
        return {
            "stage": stage,
            "action": "Запусти субагента-тестера: тесты строго по acceptance.md.",
            "command": None,
            "needs_user": False,
        }
    if stage == "test_runner":
        return {
            "stage": stage,
            "action": "Запусти тесты.",
            "command": f"{cli} test {task_id}",
            "needs_user": False,
        }
    if stage == "report":
        return {
            "stage": stage,
            "action": "Покажи пользователю сводку и получи решение: принять или дорабатывать.",
            "command": f"{cli} report show {task_id}",
            "needs_user": True,
            "question": "Принимаем результат или дорабатываем?",
        }
    if stage == "audit":
        return {
            "stage": stage,
            "action": "Запусти субагента-аудитора: сверка с acceptance.md и запись вердикта.",
            "command": f"{cli} report add {task_id} --section audit --file -",
            "needs_user": False,
        }
    if stage == "knowledge":
        return {
            "stage": stage,
            "action": "Запусти субагента-библиотекаря: уроки из истории попыток → обновление экспертизы.",
            "command": f"{cli} knowledge merge {task_id} --file -",
            "needs_user": False,
        }
    return {
        "stage": stage,
        "action": "Задача завершена. Можно начинать следующую.",
        "command": f"{cli} list",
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
            "stage": "intake",
            "status": "active",
            "attempt": 0,
            "max_attempts": int(cfg.get("max_attempts", 3)),
            "agent": None,
            "acceptance_hash": None,
            "notes": [],
            "history": [],
        },
    )
    task = Task(candidate)
    task.log("intake", "created", title)
    task.save()
    return task


def list_tasks() -> list[dict]:
    if not RUNS_DIR.exists():
        return []
    rows: list[dict] = []
    for state_file in sorted(RUNS_DIR.glob("*/state.json")):
        state = read_json(state_file, {}) or {}
        rows.append(
            {
                "id": state.get("id") or state_file.parent.name,
                "title": state.get("title", ""),
                "stage": state.get("stage", ""),
                "status": state.get("status", ""),
                "attempt": state.get("attempt", 0),
                "updated": state.get("updated", ""),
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
