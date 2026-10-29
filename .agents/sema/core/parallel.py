"""Параллельный режим SEMA (v1): только чтение, запись кода всегда последовательна.

Ядро не запускает агентов само — оно фиксирует решение, проверяет границы и
подсказывает хосту, какие шаги можно выполнить одновременно.
"""
from __future__ import annotations

import re
from pathlib import Path

import workflow_defs as wf
from paths import now_iso, read_text, write_text
from state import SemaError

PLAN_FILE = "parallel-plan.md"
MIN_PARALLEL = 2

_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+?)\s*$")
_BACKTICK = re.compile(r"`([^`]+)`")


def _enabled_steps(task) -> list[dict]:
    tests_on = bool(task.flags.get("tests"))
    return [step for step in task.steps if wf.enabled(step, tests_on)]


def parallel_steps(task) -> list[dict]:
    """Все включённые шаги, которые допустимо запускать одновременно."""
    return [
        step
        for step in _enabled_steps(task)
        if wf.is_read_only(step) and wf.parallelizable(step)
    ]


def parse_plan(text: str) -> list[dict]:
    """Разбирает человекочитаемый план: пункт = один параллельный этап."""
    stages: list[dict] = []
    for line in (text or "").splitlines():
        match = _BULLET.match(line)
        if not match:
            continue
        body = match.group(1).strip()
        title, _, rest = body.partition(":")
        files = [item.strip() for item in _BACKTICK.findall(rest)]
        if not files:
            files = [
                item.strip()
                for item in re.split(r"[,;]", rest)
                if item.strip()
            ]
        stages.append(
            {
                "title": title.strip()[:80] or f"этап {len(stages) + 1}",
                "files": files[:12],
            }
        )
    return stages


def plan(task, text: str) -> dict:
    body = (text or "").strip()
    if not body:
        raise SemaError("Пустой план параллелизации")
    stages = parse_plan(body)
    if len(stages) < MIN_PARALLEL:
        raise SemaError(
            f"Для параллельного режима нужно минимум {MIN_PARALLEL} этапа "
            "(по одному пункту на строку)"
        )
    path = task.path(PLAN_FILE)
    write_text(path, body.rstrip() + "\n")
    record = {
        "created": now_iso(),
        "path": str(path),
        "stages": stages,
    }
    execution = task.state.setdefault(
        "execution", {"mode": "sequential", "decided": False, "plan": None}
    )
    execution["plan"] = record
    execution["decided"] = False
    task.log(task.state.get("stage", ""), "parallel-plan", f"этапов {len(stages)}")
    task.save()
    return record


def can_parallel(task) -> tuple[bool, str]:
    execution = task.state.get("execution") or {}
    record = execution.get("plan") if isinstance(execution, dict) else None
    if not isinstance(record, dict) or len(record.get("stages") or []) < MIN_PARALLEL:
        return False, "нет плана параллелизации (parallel plan)"
    if not parallel_steps(task):
        return False, "в воркфлоу нет шагов только для чтения"
    return True, ""


def start(task, mode: str, *, reason: str = "") -> dict:
    mode = (mode or "").strip().lower()
    if mode not in ("sequential", "parallel"):
        raise SemaError("Режим: sequential или parallel")
    forced = False
    note = reason
    if mode == "parallel":
        allowed, why = can_parallel(task)
        if not allowed:
            mode, forced = "sequential", True
            note = f"параллельный режим недоступен: {why}"
    execution = task.state.setdefault(
        "execution", {"mode": "sequential", "decided": False, "plan": None}
    )
    execution["mode"] = mode
    execution["decided"] = True
    execution["decided_at"] = now_iso()
    if note:
        execution["reason"] = note
    task.log(task.state.get("stage", ""), "execution", f"режим: {mode}")
    task.save()
    return {"mode": mode, "forced": forced, "reason": note}


def status(task) -> dict:
    execution = task.state.get("execution") or {}
    record = execution.get("plan") if isinstance(execution, dict) else None
    steps = parallel_steps(task)
    return {
        "mode": execution.get("mode", "sequential") if isinstance(execution, dict) else "sequential",
        "decided": bool(execution.get("decided")) if isinstance(execution, dict) else False,
        "plan": record,
        "steps": steps,
    }


def ready(task) -> list[dict]:
    """Шаги, которые можно запустить прямо сейчас (только чтение)."""
    current = task.state.get("stage", "")
    steps = _enabled_steps(task)
    ids = [str(step["id"]) for step in steps]
    if current not in ids:
        return []
    start_at = ids.index(current)
    result: list[dict] = []
    for step in steps[start_at:]:
        if not (wf.is_read_only(step) and wf.parallelizable(step)):
            break
        result.append(step)
    return result


def render_status(task) -> str:
    info = status(task)
    lines = [
        f"Режим: {info['mode']} · решение {'принято' if info['decided'] else 'не принято'}",
    ]
    record = info["plan"]
    if isinstance(record, dict):
        stages = record.get("stages") or []
        lines.append(f"План: {record.get('path')} · этапов {len(stages)}")
        for index, stage in enumerate(stages, 1):
            files = ", ".join(stage.get("files") or []) or "—"
            lines.append(f"  {index}. {stage.get('title')} · {files}")
    else:
        lines.append("План параллелизации не задан.")
    parallel = info["steps"]
    lines.append(
        "Параллельные шаги: "
        + (", ".join(f"{step['id']} ({step.get('title')})" for step in parallel) or "нет")
    )
    if not info["decided"]:
        lines.append("")
        lines.append("Нужно решение пользователя: parallel start <ид> --mode sequential|parallel")
    return "\n".join(lines)


def render_ready(task) -> str:
    rows = ready(task)
    if not rows:
        return "Сейчас нет шагов, которые можно запустить параллельно."
    lines = ["Можно запустить одновременно (только чтение):"]
    for step in rows:
        if step.get("kind") == "check":
            actor = f"ядро: {'линтер' if step.get('check') == 'lint' else 'тесты'}"
        else:
            actor = f"агент {step.get('agent') or 'sema-' + str(step['id'])}"
        lines.append(f"- {step['id']} · {step.get('title')} · {actor}")
    lines.append("")
    lines.append("Запись кода всегда последовательна.")
    return "\n".join(lines)
