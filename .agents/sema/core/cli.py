#!/usr/bin/env python3
"""CLI ядра SEMA. Единственная точка входа для агентов и пользователя."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import analyze as analyze_mod
import expertise
import parallel as parallel_mod
import plugins
import policy as policy_mod
import project_adapter
import registry as registry_mod
import reports
import routing
import snapshots
import toolchain
import workflow as workflow_mod
from help_text import HELP_TEXT
from install import install as install_project
from paths import SEMA_ROOT, ensure_utf8, load_config, project_root, read_text, write_text
from state import (
    SemaError,
    Task,
    list_tasks,
    new_task,
    next_action,
    resolve,
)

OK, FAIL, INFRA, SKIPPED, NEEDS_USER, ERROR = 0, 1, 2, 3, 4, 5


# ------------------------------------------------------------------ helpers
def say(text: str = "") -> None:
    print(text)


def read_input(args) -> str:
    text = getattr(args, "text", None)
    if text:
        return text
    source = getattr(args, "file", None)
    if not source or source == "-":
        return sys.stdin.read()
    path = Path(source)
    if not path.exists():
        raise SemaError(f"Файл не найден: {source}")
    return path.read_text(encoding="utf-8")


def parse_yes_no(value: str | None) -> bool | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in ("yes", "y", "да", "true", "1"):
        return True
    if normalized in ("no", "n", "нет", "false", "0"):
        return False
    raise SemaError(f"Ожидалось yes/no, получено: {value}")


def print_ambiguous(hint: str) -> None:
    rows = [row for row in list_tasks() if row["status"] in ("active", "blocked")]
    say("Несколько активных задач — укажи ИД:")
    say("")
    for row in rows:
        say(
            f"  {row['id']}  ·  {row['title'][:58]}  ·  "
            f"{row['stage_label']}  ·  попытка {row['attempt']}"
        )
    say("")
    say(f"Например: {hint} <id>")


def pick_task(args) -> Task:
    task = resolve(getattr(args, "id", None))
    if task is None:
        print_ambiguous(getattr(args, "cmd_hint", "sema"))
        raise SystemExit(NEEDS_USER)
    say(task.anchor())
    say()
    return task


def print_action(task: Task) -> None:
    action = next_action(task.state)
    say(f"Действие: {action['action']}")
    if action.get("command"):
        say(f"Команда: {action['command']}")
    if action.get("hint"):
        say(f"Далее: {action['hint']}")
    if action.get("question"):
        say(f"Вопрос пользователю: {action['question']}")


def _excerpt(result: dict, text: str) -> str:
    """Сырой вывод для команд с raw_log, иначе последние строки."""
    if result.get("raw_log"):
        return toolchain.head(text)
    return toolchain.tail(text)


def render_results(results: list[dict], status: str, extra_hint: str = "") -> str:
    lines = [f"## Результат: {toolchain.status_label(status)}", "", "## Команды"]
    for result in results:
        note = f"; {result['note']}" if result.get("note") else ""
        lines.append(
            f"- `{result['name']}` — {toolchain.status_label(result['status'])} "
            f"(код {result['code']}){note}"
        )
    lines.append("")
    lines.append("## Вывод")
    for result in results:
        if result["status"] == "pass" and not result["out"].strip() and not result["err"].strip():
            continue
        lines.append(f"### {result['name']} (код {result['code']})")
        if result["out"].strip():
            lines.append("```")
            lines.append(_excerpt(result, result["out"]))
            lines.append("```")
        if result["err"].strip():
            lines.append("stderr:")
            lines.append("```")
            lines.append(_excerpt(result, result["err"]))
            lines.append("```")
    if status == "infra":
        lines.append("")
        lines.append("## Что делать")
        lines.append(
            "Это ошибка окружения, а не кода. Нужно решение пользователя: установить "
            "инструмент, переключить песочницу (`configure --sandbox docker|subprocess`) "
            "или отложить задачу."
        )
    if extra_hint:
        lines.append("")
        lines.append(extra_hint)
    return "\n".join(lines)


# ------------------------------------------------------------------ commands
def cmd_help(args) -> int:
    say(HELP_TEXT)
    return OK


def cmd_install(args) -> int:
    info = install_project(args.project, source=args.source, force=args.force)
    say(f"Установлено: {info['root']}")
    say(f"Собственный git: {'инициализирован' if info['git'] else 'НЕ инициализирован (нет git в PATH)'}")
    say("Исходные файлы проекта, git проекта и .gitignore не изменяются.")
    if info.get("preserved"):
        say("Сохранено при переустановке: " + ", ".join(info["preserved"]))
    if info.get("backup"):
        say(f"Резервная копия перед обновлением: {info['backup']}")
    say("")
    say("Адаптеры:")
    for item in info["adapters"]:
        say(f"  {item}")
    adapter = info.get("adapter") or {}
    if adapter:
        state = "актуален" if adapter.get("fresh") else adapter.get("reason") or "не сгенерирован"
        say(f"  Адаптер проекта: {adapter.get('path', '')} ({state})")
    say("")
    sync = info.get("policy_sync") or {}
    if sync:
        say("Политика исключений:")
        if sync.get("claude"):
            say(f"  Claude Code: {sync['claude']}")
        if sync.get("workbuddy"):
            say(f"  WorkBuddy AI: {sync['workbuddy']}")
        if sync.get("adapters"):
            say(f"  Адаптеры хостов: {len(sync['adapters'])} файлов")
        if sync.get("backup"):
            say(f"  Резервная копия: {sync['backup']}")
        say("")
    if info["ignored"]:
        say("Проект уже игнорирует .agents/sema — ок.")
    else:
        say("ВНИМАНИЕ: добавь в .gitignore проекта:")
        for line in info["gitignore_lines"]:
            say(f"  {line}")
        say("")
        say("Система не меняет .gitignore сама — это решение пользователя.")
    say("")
    say("Дальше — инициализация проекта. Откройте его в OpenCode 2, Claude Code или WorkBuddy AI")
    say("и выполните команду:")
    say("")
    say("  /sema init")
    say("")
    say("Ментор проанализирует проект, покажет предложение и спросит подтверждение,")
    say("и только после «да» применит изменения.")
    say("")
    say("Что делает инициализация:")
    say("  1. анализирует проект: стек, структуру, команды линтеров и тестов;")
    say("  2. создаёт экспертизу под этот проект (стек-файлы — только нужные);")
    say("  3. настраивает политику исключений: секреты и ваши приватные пути;")
    say("  4. синхронизирует правила и хуки OpenCode, Claude Code и WorkBuddy AI;")
    say("  5. коммитит изменения в собственный git системы")
    say(f"     ({info['root']}\\.git), а не в git проекта.")
    say("")
    say("Дальше работайте только из OpenCode 2, Claude Code или WorkBuddy AI: команды ядра")
    say("запускаются автоматически, вручную Python вызывать не нужно.")
    say("")
    say("Справка и список команд:  /sema help")
    say("Свои исключения: добавьте при init (--exclude private/,data/dumps/)")
    say("или позже: /sema policy add private/")
    return OK


def cmd_init(args) -> int:
    target = Path(args.path).expanduser().resolve() if args.path else project_root()
    extra = [
        item.strip()
        for chunk in (args.exclude or [])
        for item in chunk.split(",")
        if item.strip()
    ]
    normalized: list[str] = []
    for item in extra:
        try:
            normalized.append(policy_mod.normalize_pattern(item, root=project_root()))
        except SemaError as exc:
            raise SemaError(f"Исключение отклонено: {item} — {exc}") from exc

    pol = policy_mod.Policy.for_root(target)
    if normalized:
        pol.deny = list(dict.fromkeys(pol.deny + normalized))
    analysis = analyze_mod.analyze(target, excluded=pol)
    items = analyze_mod.proposals(analysis)

    say(analyze_mod.render_analysis(analysis))
    say("")
    say(analyze_mod.render_proposals(analysis, items))
    say("")
    say(f"Исключения: {pol.summary()}")
    if extra:
        say("Дополнительно исключить: " + ", ".join(extra))
    else:
        say(
            "Свои исключения не заданы. Если нужно — назовите пути, "
            "я добавлю их при применении."
        )

    if not args.apply:
        say("")
        say("Ничего не изменено. Подтвердите — применю изменения.")
        return OK

    if normalized:
        pol.add(normalized, level="project")

    result = analyze_mod.apply(analysis, items, force=args.force)
    say("")
    for rel in result["created"]:
        say(f"создано: expertise/{rel}")
    for rel in result["updated"]:
        say(f"обновлено: expertise/{rel}")
    for rel in result["skipped"]:
        say(f"пропущено: expertise/{rel}")
    if result["index_added"]:
        say(f"индекс: добавлено строк {len(result['index_added'])}")
    if normalized:
        say("политика: добавлено " + ", ".join(normalized))

    hosts = policy_mod.sync_hosts(project_root(), policy=policy_mod.Policy.for_root(project_root()))
    say(f"Claude Code: {hosts['claude']}")
    if hosts.get("workbuddy"):
        say(f"WorkBuddy AI: {hosts['workbuddy']}")
    say(f"Адаптеры хостов: {len(hosts.get('adapters') or [])} файлов")
    if hosts["backup"]:
        say(f"Резервная копия конфигов: {hosts['backup']}")

    adapter = project_adapter.refresh(target, policy=policy_mod.Policy.for_root(target))
    say(
        "Адаптер проекта: "
        f"{project_adapter.ADAPTER_PATH} · компонентов {len(adapter.get('components') or [])}"
    )

    committed = snapshots.git_commit(f"init: экспертиза проекта {analysis['name']}")
    say(f"Коммит: {'да' if committed else 'нет (git недоступен)'}")

    problems = expertise.validate_all()
    if problems:
        say("")
        say("ВНИМАНИЕ: проблемы в экспертизе:")
        for problem in problems:
            say(f"  {problem}")
        return FAIL
    return OK


def cmd_new(args) -> int:
    tests = parse_yes_no(args.tests)
    if not args.target:
        raise SemaError("Укажи целевой проект: --target <путь>")
    auto = bool(getattr(args, "auto", False))
    decision = routing.classify(args.title, stack=args.stack or "") if auto else None
    if decision is not None:
        spec = workflow_mod.preset(decision["preset"])
    else:
        spec = (
            workflow_mod.resolve(args.workflow)
            if getattr(args, "workflow", None)
            else workflow_mod.active()
        )
    created = workflow_mod.ensure_agents(spec, project=project_root())
    task = new_task(
        args.title,
        domain=args.domain,
        stack=args.stack or "",
        target=args.target,
        tests=tests,
        design=args.design,
        sandbox=args.sandbox,
        task_id=args.task_id,
        workflow=spec,
        route=decision,
        max_attempts=(decision or {}).get("max_attempts"),
        context_lines=(decision or {}).get("context_lines"),
    )
    say(task.anchor())
    say(f"Воркфлоу: {spec.get('title')} ({spec.get('id')})")
    if decision is not None:
        say(routing.describe(decision))
        steps = " → ".join(
            str(step.get("title") or step.get("id")) for step in spec.get("steps") or []
        )
        say(f"Шаги: {steps}")
        say(
            f"Бюджет: попыток {decision['max_attempts']}, "
            f"строк контекста {decision['context_lines']}"
        )
    for item in created:
        say(f"Добавлены файлы шага: {item}")
    say()
    print_action(task)
    if not (SEMA_ROOT / "expertise" / "project.md").exists():
        say("")
        say("Совет: профиль проекта ещё не создан. Запусти анализ: /sema init")
    return OK


def cmd_list(args) -> int:
    rows = list_tasks()
    if not rows:
        say("Задач пока нет.")
        return OK
    id_width = max(34, max(len(row["id"]) for row in rows) + 2)
    stage_width = max(
        22, max(len(row["stage_label"]) for row in rows) + 2
    )
    say(f"{'ИД':<{id_width}} {'СТАДИЯ':<{stage_width}} {'ПОПЫТКА':<9} {'СТАТУС':<12} НАЗВАНИЕ")
    for index, row in enumerate(rows):
        marker = " ← последняя" if index == 0 else ""
        say(
            f"{row['id']:<{id_width}} "
            f"{row['stage_label']:<{stage_width}} "
            f"{str(row['attempt']):<9} {row['status']:<12} {row['title'][:50]}{marker}"
        )
    return OK


def cmd_status(args) -> int:
    if not args.id:
        return cmd_list(args)
    task = pick_task(args)
    say(f"Цель: {task.state.get('target') or '—'}")
    say(f"Домен / стек: {task.state.get('domain') or '—'} / {task.state.get('stack') or '—'}")
    say(f"Критерии: {task.state.get('acceptance_hash') or 'не зафиксированы'}")
    say(f"Профиль агента: {task.state.get('agent') or '—'}")
    workflow = task.state.get("workflow") or {}
    if isinstance(workflow, dict) and workflow.get("id"):
        say(f"Воркфлоу: {workflow.get('title')} ({workflow.get('id')})")
    execution = task.state.get("execution") or {}
    if isinstance(execution, dict):
        mode = execution.get("mode", "sequential")
        decided = "решение принято" if execution.get("decided") else "решение не принято"
        say(f"Режим: {mode} · {decided}")
    say("")
    print_action(task)
    say("")
    say(f"План: {task.path('plan.md')}")
    report_dir = task.dir / "reports"
    if report_dir.exists():
        files = sorted(path.name for path in report_dir.glob("*.md"))
        if files:
            say("Отчёты: " + ", ".join(files))
    return OK


def cmd_next(args) -> int:
    task = pick_task(args)
    action = next_action(task.state)
    print_action(task)
    return NEEDS_USER if action.get("needs_user") else OK


def cmd_configure(args) -> int:
    task = pick_task(args)
    task.set_flags(
        tests=parse_yes_no(args.tests),
        design=args.design,
        stack=args.stack,
        domain=args.domain,
        sandbox=args.sandbox,
    )
    if task.current_step.get("phase") == "intake" and task.flags.get("tests") is not None:
        task.advance(note="задача настроена")
    say(f"Стадия: {task.step_title()}")
    say("")
    print_action(task)
    return OK


def cmd_advance(args) -> int:
    task = pick_task(args)
    target = args.to
    stage = task.advance(target, note=args.note or "")
    say(f"Стадия: {task.step_title(stage)}")
    say("")
    print_action(task)
    return OK


def cmd_plan(args) -> int:
    task = pick_task(args)
    if args.action == "show":
        say(read_text(task.path("plan.md")))
    else:
        body = read_input(args)
        if not body.strip():
            raise SemaError("Пустой план: передай текст через --file - или --text")
        task.add_note(body.strip())
        say("План записан.")
    return OK


def cmd_criteria(args) -> int:
    task = pick_task(args)
    path = task.dir / "acceptance.md"
    if args.action == "set":
        body = read_input(args)
        if not body.strip():
            raise SemaError("Пустые критерии приёмки")
        from paths import write_text

        write_text(path, body if body.endswith("\n") else body + "\n")
        say(f"Критерии записаны: {path}")
        say("После согласия с пользователем: criteria freeze " + task.id)
        return OK
    if args.action == "show":
        say(read_text(path, "Критерии не заданы."))
        return OK
    digest = task.freeze_criteria()
    say(f"Критерии заморожены: sha256:{digest}")
    say("")
    print_action(task)
    return OK


def cmd_slice(args) -> int:
    task = pick_task(args)
    attempt = max(int(task.state.get("attempt", 0)), 1)
    path, body = expertise.slice_context(
        task_id=task.id,
        attempt=attempt,
        title=task.state.get("title", ""),
        task_text=task.state.get("title", ""),
        domain=args.domain or task.state.get("domain") or "programming",
        stack=args.stack if args.stack is not None else (task.state.get("stack") or ""),
        tags=[item.strip() for item in (args.tags or "").split(",") if item.strip()],
        extra_domains=[item.strip() for item in (args.extra_domains or "").split(",") if item.strip()],
        max_lines=task.state.get("context_lines"),
    )
    say(f"Контекст: {path}")
    say("")
    say(body.rstrip())
    return OK


def _prepare_checks(args, check: str, label: str):
    task = pick_task(args)
    step = task.current_step
    if step.get("kind") != "check" or (step.get("check") or "lint") != check:
        raise SemaError(
            f"Сейчас шаг «{task.step_title()}», а {label} "
            f"запускается только на шаге проверки «{check}»."
        )
    target = task.target
    if not target.exists():
        raise SemaError(f"Целевой проект не существует: {target}")
    stack = task.state.get("stack") or toolchain.detect_stack(target)
    if not task.state.get("stack") and stack:
        task.state["stack"] = stack
        task.save()
    return task, target, stack


def _sandbox(task: Task, stack: str, target: Path) -> tuple[str, str]:
    cfg = load_config()
    mode = str(task.flags.get("sandbox") or "auto")
    images = cfg.get("sandbox", {}).get("images") or {}
    image = str(images.get(stack, "") or "")
    if not image:
        data = project_adapter.fresh_for(target)
        if data is not None:
            image = project_adapter.image_for(data, stack)
    if not image:
        image = plugins.sandbox_image(stack)
    if mode == "auto":
        mode = "docker" if image and toolchain.docker_ready() else "subprocess"
    return mode, image


def cmd_lint(args) -> int:
    task, target, stack = _prepare_checks(args, "lint", "линтер")
    attempt = max(int(task.state.get("attempt", 1)), 1)
    commands = toolchain.linters(target, stack)
    say(f"Стек: {stack or 'не определён'} · команд: {len(commands)}")
    if not commands:
        body = f"Стек: {stack or 'не определён'}\n\nЛинтеры для этого проекта не найдены — стадия пропущена."
        reports.lint_report(task, attempt, body)
        say("Линтеры не найдены — стадия пропущена.")
        task.advance(note="линтеры не найдены")
        print_action(task)
        return SKIPPED

    mode, image = _sandbox(task, stack, target)
    say(f"Песочница: {mode}")
    results = toolchain.run_all(commands, target, sandbox=mode, image=image)
    status = toolchain.classify(results)
    reports.lint_report(task, attempt, render_results(results, status))

    if status == "pass":
        say(f"Линтер пройден ({len(results)} команд).")
        task.advance(note="линтер пройден")
        print_action(task)
        return OK
    if status == "infra":
        task.state["status"] = "blocked"
        task.log("linter", "infra", "ошибка окружения")
        task.save()
        say("Ошибка окружения. Нужно решение пользователя.")
        say(f"Отчёт: {task.report(f'lint-{attempt}.md')}")
        return INFRA
    say("Линтер не пройден. Нужен патч из отчёта — подготовь его и повтори попытку.")
    say(f"Отчёт: {task.report(f'lint-{attempt}.md')}")
    return FAIL


def cmd_test(args) -> int:
    task, target, stack = _prepare_checks(args, "test", "тесты")
    attempt = max(int(task.state.get("attempt", 1)), 1)
    commands = toolchain.test_commands(target, stack)
    say(f"Стек: {stack or 'не определён'} · команд: {len(commands)}")
    if not commands:
        body = f"Стек: {stack or 'не определён'}\n\nТесты не найдены — стадия пропущена."
        reports.test_report(task, attempt, body)
        say("Тесты не найдены — стадия пропущена.")
        task.advance(note="тесты не найдены")
        print_action(task)
        return SKIPPED

    mode, image = _sandbox(task, stack, target)
    say(f"Песочница: {mode}")
    results = toolchain.run_all(commands, target, sandbox=mode, image=image)
    status = toolchain.classify(results)
    reports.test_report(task, attempt, render_results(results, status))

    if status == "pass":
        say("Тесты пройдены.")
        task.advance(note="тесты пройдены")
        print_action(task)
        return OK
    if status == "infra":
        task.state["status"] = "blocked"
        task.log("test_runner", "infra", "ошибка окружения")
        task.save()
        say("Ошибка окружения. Нужно решение пользователя.")
        say(f"Отчёт: {task.report(f'tests-{attempt}.md')}")
        return INFRA
    say("Тесты не пройдены. Нужен патч из отчёта — подготовь его и повтори попытку.")
    say(f"Отчёт: {task.report(f'tests-{attempt}.md')}")
    return FAIL


def cmd_retry(args) -> int:
    task = pick_task(args)
    body = read_input(args)
    if not body.strip():
        raise SemaError("Пустой патч: опиши файл, строки и правило")
    attempt = task.retry(body, reason=args.reason or "")
    say(f"Попытка {attempt}. Патч: {task.path('patches', f'attempt-{attempt}.md')}")
    say("")
    print_action(task)
    return OK


def cmd_snapshot(args) -> int:
    task = pick_task(args)
    info = snapshots.snapshot(task, label=args.label or "")
    say(f"Снапшот attempt-{info['attempt']}: файлов {info['files']}, байт {info['bytes']}")
    if info["skipped"]:
        say(f"Пропущено крупных файлов: {len(info['skipped'])}")
    say(f"Коммит: {'да' if info['commit'] else 'нет (git недоступен)'}")
    say(f"Путь: {info['path']}")
    return OK


def cmd_rollback(args) -> int:
    task = pick_task(args)
    info = snapshots.rollback(task, args.to, clean=args.clean)
    say(f"Восстановлено файлов: {len(info['restored'])}")
    if info["removed"]:
        say(f"Удалено лишних файлов: {len(info['removed'])}")
    return OK


def cmd_fork(args) -> int:
    task = pick_task(args)
    new_id = snapshots.fork(task, args.at, new_id=args.new_id)
    forked = Task(new_id)
    say(f"Создан форк: {new_id}")
    say("")
    say(forked.anchor())
    return OK


def cmd_workflow(args) -> int:
    action = args.action
    if action == "list":
        current = workflow_mod.active()
        for spec in workflow_mod.load_all():
            mark = " ← активный" if spec.get("id") == current.get("id") else ""
            steps = len(spec.get("steps") or [])
            say(f"{spec.get('id'):<24} {spec.get('title')} · шагов {steps}{mark}")
        return OK
    if action == "show":
        spec = workflow_mod.resolve(args.name) if args.name else workflow_mod.active()
        say(workflow_mod.render(spec))
        return OK
    if action == "validate":
        specs = (
            [workflow_mod.resolve(args.name)] if args.name else workflow_mod.load_all()
        )
        failed = 0
        for spec in specs:
            errors = workflow_mod.validate(spec)
            if errors:
                failed += 1
                say(f"{spec.get('id')}: ошибки — " + "; ".join(errors))
            else:
                say(f"{spec.get('id')}: ок")
        return FAIL if failed else OK
    if action == "set":
        body = read_input(args)
        name = args.wf_name or args.name or "Свой воркфлоу"
        spec = workflow_mod.from_text(
            body,
            name=name,
            workflow_id=args.workflow_id or "",
        )
        path = workflow_mod.save(spec, force=args.force)
        created = workflow_mod.ensure_agents(spec, project=project_root())
        say(f"Воркфлоу сохранён: {path}")
        for item in created:
            say(f"Добавлен агент шага: {item}")
        say("")
        say(workflow_mod.render(spec))
        return OK
    if action == "use":
        if not args.name:
            raise SemaError("Укажи название или ИД воркфлоу: workflow use <название>")
        spec = workflow_mod.set_active(args.name)
        say(f"Активный воркфлоу: {spec.get('title')} ({spec.get('id')})")
        return OK
    if action in ("apply", "switch"):
        if not args.name:
            raise SemaError("Укажи ИД задачи: workflow apply <ид-задачи> <воркфлоу>")
        if not args.workflow:
            raise SemaError("Укажи воркфлоу: workflow apply <ид-задачи> <воркфлоу>")
        setattr(args, "id", args.name)
        setattr(args, "cmd_hint", "workflow apply")
        task = pick_task(args)
        spec = workflow_mod.switch_task(task, args.workflow, force=args.force)
        created = workflow_mod.ensure_agents(spec, project=project_root())
        say(f"Воркфлоу задачи: {spec.get('title')} ({spec.get('id')})")
        for item in created:
            say(f"Добавлен агент шага: {item}")
        say("")
        print_action(task)
        return OK
    if action == "reset":
        target = args.name or ""
        if not target:
            raise SemaError("Укажи ИД воркфлоу для удаления: workflow reset <ид>")
        path = workflow_mod.WORKFLOWS_DIR / f"{target}.json"
        if not path.exists():
            raise SemaError(f"Воркфлоу не найден: {target}")
        path.unlink()
        say(f"Удалён воркфлоу: {target}")
        return OK
    raise SemaError(f"Неизвестное действие workflow: {action}")


def _policy_task(args):
    task_id = getattr(args, "task", None)
    if not task_id:
        return None
    setattr(args, "id", task_id)
    setattr(args, "cmd_hint", "policy")
    return pick_task(args)


def cmd_policy(args) -> int:
    action = args.action
    if action == "show":
        task = _policy_task(args)
        pol = (
            policy_mod.Policy.for_root(project_root(), task_id=task.id)
            if task
            else policy_mod.Policy.for_root(project_root())
        )
        say(f"Корень: {pol.root}")
        say(f"Исключения: {pol.summary()}")
        if args.verbose:
            say("")
            for pattern in pol.deny:
                say(f"  deny: {pattern}")
            for pattern in pol.allow:
                say(f"  allow: {pattern}")
        return OK
    if action in ("add", "remove"):
        if not args.paths:
            raise SemaError("Укажи пути: policy add <путь> [...]")
        task = _policy_task(args)
        level = args.level or ("task" if task else "project")
        pol = policy_mod.Policy.for_root(project_root())
        if action == "add":
            changed = pol.add(args.paths, level=level, task_id=task.id if task else None)
            say("Добавлено: " + ", ".join(changed))
        else:
            changed = pol.remove(args.paths, level=level, task_id=task.id if task else None)
            say("Удалено: " + (", ".join(changed) if changed else "ничего"))
        return OK
    if action == "check":
        if not args.paths:
            raise SemaError("Укажи пути для проверки: policy check <путь> [...]")
        task = _policy_task(args)
        pol = (
            policy_mod.Policy.for_root(project_root(), task_id=task.id)
            if task
            else policy_mod.Policy.for_root(project_root())
        )
        base = task.target if task else pol.root
        denied = 0
        for item in args.paths:
            candidate = Path(item)
            if not candidate.is_absolute():
                candidate = Path(base) / candidate
            if pol.is_denied(candidate):
                denied += 1
                say(f"запрещено: {pol.reason(candidate)}")
            else:
                say(f"разрешено: {item}")
        return FAIL if denied else OK
    if action == "sync":
        pol = policy_mod.Policy.for_root(project_root())
        info = policy_mod.sync_hosts(project_root(), policy=pol)
        say(f"Claude Code: {info['claude']}")
        if info.get("workbuddy"):
            say(f"WorkBuddy AI: {info['workbuddy']}")
        say(f"Адаптеры хостов: {len(info.get('adapters') or [])} файлов")
        if info["backup"]:
            say(f"Резервная копия: {info['backup']}")
        return OK
    raise SemaError(f"Неизвестное действие policy: {action}")


def cmd_parallel(args) -> int:
    if args.action == "plan":
        task = pick_task(args)
        body = read_input(args)
        record = parallel_mod.plan(task, body)
        say(f"План: {record['path']} · этапов {len(record['stages'])}")
        for index, stage in enumerate(record["stages"], 1):
            files = ", ".join(stage.get("files") or []) or "—"
            say(f"  {index}. {stage['title']} · {files}")
        say("")
        say("Теперь зафиксируй режим: parallel start <ид> --mode parallel")
        return OK
    if args.action == "start":
        if not args.mode:
            raise SemaError("Укажи режим: --mode sequential|parallel")
        task = pick_task(args)
        info = parallel_mod.start(task, args.mode, reason=args.reason or "")
        if info["forced"]:
            say(f"Параллельный режим недоступен — выбран последовательный: {info['reason']}")
        else:
            say(f"Режим выполнения: {info['mode']}")
        say("")
        print_action(task)
        return OK
    task = pick_task(args)
    if args.action == "ready":
        say(parallel_mod.render_ready(task))
    else:
        say(parallel_mod.render_status(task))
    return OK


def cmd_knowledge(args) -> int:
    if args.action == "check":
        problems = expertise.validate_all()
        if problems:
            say("Найдены проблемы:")
            for problem in problems:
                say(f"  {problem}")
            return FAIL
        say("Файлы экспертизы корректны.")
        for row in expertise.usage_rows():
            level = max(row["rules_pct"], row["bytes_pct"])
            if level >= expertise.WARN_PCT:
                say(
                    f"  Внимание: {row['file']} заполнен на {level}% "
                    f"(правил {row['rules']}, байт {row['bytes']}). "
                    "Уплотни: knowledge compact --target <файл>."
                )
        return OK

    if args.action == "compact":
        target = (args.target or "").replace("\\", "/").strip("/")
        if not target:
            raise SemaError("Укажи --target <путь внутри expertise/>")
        path = expertise.resolve_file(target)
        if not path.exists():
            raise SemaError(f"Файл экспертизы не найден: {target}")
        original = read_text(path)
        text, archived = expertise.fit_limits(original, force=True)
        if not archived:
            say(f"Уплотнение не нужно: {target} в пределах лимитов.")
            return OK
        if args.dry_run:
            say(f"Будет вытеснено в архив правил: {len(archived)}.")
            say("")
            say(text)
            return OK
        write_text(path, text)
        archive = expertise.append_archive(target, archived)
        snapshots.git_commit(f"knowledge: compact {target}")
        say(f"Уплотнено: {target} · в архив ушло правил: {len(archived)}")
        say(f"Архив: {archive.relative_to(SEMA_ROOT).as_posix()}")
        return OK

    task = pick_task(args)
    body = read_input(args)
    target = args.target
    if not target:
        rows = expertise.match(
            task.state.get("title", ""),
            domain=task.state.get("domain") or "programming",
            stack=task.state.get("stack") or "",
        )
        if rows:
            target = rows[0]["file"]
    if not target:
        raise SemaError("Не удалось выбрать файл экспертизы. Укажи --target <путь внутри expertise/>")

    result = expertise.merge_file(target, body, task.id, dry_run=args.dry_run)
    verb = "Проверено (dry-run)" if args.dry_run else "Слито"
    say(f"{verb}: {result['rel_path']}")
    say(f"Добавлено: {result['added']} · обновлено: {result['updated']} · байт: {result['bytes']}")
    if result["archived"]:
        say(f"В архив ушло правил: {result['archived']} → {result['archive']}")
    if args.dry_run:
        say("")
        say(result["text"])
    else:
        committed = snapshots.git_commit(f"knowledge: {task.id} → {result['rel_path']}")
        say(f"Коммит: {'да' if committed else 'нет (git недоступен)'}")
    return OK


def cmd_registry(args) -> int:
    if args.action == "list":
        data = registry_mod.load()
        for agent in data["agents"]:
            stats = agent.get("stats", {})
            say(
                f"{agent['id']:<24} {agent.get('domain', ''):<12} "
                f"успех {stats.get('success', 0)} / провал {stats.get('fail', 0)}  {agent.get('name', '')}"
            )
        return OK
    if args.action == "match":
        task = None
        if getattr(args, "task", None):
            args.id = args.task
            task = pick_task(args)
        agent = registry_mod.match(
            args.domain or "", args.stack or "", [item.strip() for item in (args.tags or "").split(",") if item.strip()]
        )
        if not agent:
            say("Подходящий профиль не найден — создай нового агента.")
            return FAIL
        say(f"{agent['id']} · {agent['name']} · профиль: {agent['profile']}")
        if task is not None:
            task.set_agent(agent["id"])
            say("Профиль закреплён за задачей и попадёт в статистику после finish.")
        return OK
    body = read_input(args)
    entry = registry_mod.add(
        args.agent_id,
        args.name or args.agent_id,
        domain=args.domain or "any",
        stack=[item.strip() for item in (args.stack or "").split(",") if item.strip()],
        tags=[item.strip() for item in (args.tags or "").split(",") if item.strip()],
        prompt=body,
    )
    say(f"Агент добавлен: {entry['id']} → agents/{entry['profile']}")
    return OK


def cmd_report(args) -> int:
    task = pick_task(args)
    if args.action == "show":
        say(reports.summary(task).rstrip())
        return OK
    body = read_input(args)
    if not body.strip():
        raise SemaError("Пустой отчёт")
    if args.section == "audit":
        verdict = (args.verdict or "").lower()
        if verdict not in ("ok", "fail"):
            raise SemaError("Для аудита укажи вердикт: --verdict ok|fail")
        path = reports.audit(task, body)
        say(f"Аудит записан: {path}")
        if verdict == "ok":
            task.advance("knowledge", note="аудит: принято")
            say("")
            print_action(task)
        else:
            attempt = task.retry(body, reason="аудит не пройден")
            say(f"Аудит не пройден — задача возвращена на доработку (попытка {attempt}).")
            say(f"Патч: {task.path('patches', f'attempt-{attempt}.md')}")
            say("")
            print_action(task)
        return OK
    if args.section == "findings":
        path = reports.findings(task, body)
        say(f"Находки записаны: {path}")
        return OK
    artifacts = {
        "design": ("design", "Дизайн"),
        "design-review": ("design-review", "Проверка дизайна"),
        "architecture": ("architecture", "Архитектура"),
        "threat-model": ("threat-model", "Модель угроз"),
        "security-review": ("security-review", "Проверка безопасности"),
    }
    if args.section in artifacts:
        name, title = artifacts[args.section]
        path = reports.artifact(task, name, title, body)
        say(f"Артефакт записан: {path}")
        return OK
    task.add_note(body.strip())
    say("Заметка добавлена.")
    return OK


def cmd_finish(args) -> int:
    task = pick_task(args)
    ok = args.result.strip().lower() in ("ok", "success", "успех", "да")
    agent_id = task.primary_agent()
    if agent_id:
        registry_mod.bump(agent_id, ok)
    task.finish(ok)
    say(f"Задача {task.id}: {'завершена' if ok else 'провалена'}")
    say(f"Итог: {task.path('plan.md')}")
    return OK if ok else FAIL


def _parse_json_value(text: str, label: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SemaError(f"{label}: ожидался JSON ({exc.msg})") from exc


def _command_payload(text: str) -> list[dict]:
    raw = _parse_json_value(text, "Команды")
    if isinstance(raw, dict) and "argv" not in raw and isinstance(raw.get("commands"), list):
        raw = raw["commands"]
    if isinstance(raw, dict) and "argv" in raw:
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise SemaError("Ожидался JSON-массив команд (или один объект с argv)")
    if not all(isinstance(item, dict) for item in raw):
        raise SemaError("Каждая команда должна быть JSON-объектом с argv")
    return raw


def _deny_payload(text: str) -> list[str]:
    text = (text or "").strip()
    if not text:
        raise SemaError("Нужно хотя бы одно исключение")
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        raw = [
            item.strip()
            for line in text.splitlines()
            for item in line.split(",")
            if item.strip()
        ]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise SemaError("Ожидались пути исключений (JSON-массив, строка или через запятую)")
    patterns: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise SemaError("Каждое исключение должно быть непустой строкой")
        patterns.append(item.strip())
    return patterns


def _findings_brief(stats: dict) -> str:
    parts: list[str] = []
    if stats.get("command_overrides"):
        parts.append(
            f"команд {stats.get('commands', 0)} "
            f"(переопределений {stats.get('command_overrides', 0)})"
        )
    if stats.get("deny"):
        parts.append(f"исключений {stats.get('deny', 0)}")
    if stats.get("images"):
        parts.append(f"образов {stats.get('images', 0)}")
    return " · ".join(parts)


def cmd_adapter(args) -> int:
    target = Path(args.target).expanduser().resolve() if args.target else project_root()
    action = args.action
    if action == "refresh":
        data = project_adapter.refresh(target, stack=args.stack or None)
        say(f"Адаптер проекта: {project_adapter.ADAPTER_PATH}")
        say(f"Цель: {data.get('target')} · стек: {data.get('stack') or 'не определён'}")
        for item in data.get("components") or []:
            marker = "основной" if item.get("primary") else "компонент"
            say(f"  {item.get('root')} ({item.get('stack')}) — {marker}")
        stats = project_adapter.findings_stats(data)
        say(f"Находки: {_findings_brief(stats) if any(stats.values()) else 'нет'}")
        return OK

    if action in ("command", "deny", "image", "clear"):
        verb = str(getattr(args, "verb", None) or "").strip().lower()
        if action == "clear":
            if verb:
                raise SemaError("adapter clear не принимает подкоманду")
            data, stats = project_adapter.clear_all_findings(target)
            if any(stats.values()):
                say(f"Находки адаптера очищены: {_findings_brief(stats)}")
            else:
                say("Находок адаптера нет.")
            say(f"Адаптер проекта: {project_adapter.ADAPTER_PATH}")
            return OK

        if action == "command":
            if verb not in ("add", "replace", "clear"):
                raise SemaError(
                    "Использование: adapter command add|replace|clear --kind lint|test "
                    "[--stack <стек>] [--component <корень>] [--file -]"
                )
            if not args.kind:
                raise SemaError("Укажи вид проверки: --kind lint|test")
            if verb == "clear":
                data, comp, removed = project_adapter.clear_command_finding(
                    target,
                    kind=args.kind,
                    stack=args.stack or "",
                    component=args.component or "",
                )
                label = f"{comp.get('root')} ({comp.get('stack')}) · {args.kind}"
                prefix = "Переопределение снято" if removed else "Переопределения не было"
                say(f"{prefix}: {label}")
                return OK
            commands = _command_payload(read_input(args))
            mode = "replace" if verb == "replace" else "append"
            data, comp, records = project_adapter.set_command_finding(
                target,
                kind=args.kind,
                mode=mode,
                commands=commands,
                stack=args.stack or "",
                component=args.component or "",
            )
            state = "заменены" if mode == "replace" else "добавлены"
            say(
                f"Находка сохранена: команды {args.kind} {state} для "
                f"{comp.get('root')} ({comp.get('stack')}) · {comp.get('id')} · "
                f"{len(records)}"
            )
            say(f"Адаптер проекта: {project_adapter.ADAPTER_PATH}")
            return OK

        if action == "deny":
            if verb == "add":
                patterns = _deny_payload(read_input(args))
                data, added = project_adapter.add_policy_findings(target, patterns)
                if added:
                    say("Находка сохранена: исключения адаптера + " + ", ".join(added))
                    say("Хосты: обнови правила и хуки командой /sema policy sync")
                else:
                    say("Такие исключения в адаптере уже записаны.")
                return OK
            if verb == "clear":
                data, count = project_adapter.clear_policy_findings(target)
                say(
                    f"Исключения адаптера очищены: {count}"
                    if count
                    else "Исключений адаптера не было."
                )
                if count:
                    say("Хосты: обнови правила и хуки командой /sema policy sync")
                return OK
            raise SemaError(
                "Использование: adapter deny add|clear [--file - | --text <пути>]"
            )

        if action == "image":
            if verb == "set":
                stack = (args.stack or "").strip()
                if not stack:
                    raise SemaError("Укажи стек: adapter image set --stack <стек> --value <образ>")
                value = args.value if args.value is not None else args.text
                if not value:
                    raise SemaError("Укажи образ: --value <образ>")
                data, stack_name, image = project_adapter.set_image_finding(
                    target, stack, value
                )
                say(f"Находка сохранена: образ {stack_name} → {image}")
                return OK
            if verb == "clear":
                data, removed = project_adapter.clear_image_findings(
                    target, args.stack or ""
                )
                if removed:
                    say("Образы адаптера очищены: " + ", ".join(removed))
                else:
                    say("Образов адаптера не было.")
                return OK
            raise SemaError(
                "Использование: adapter image set --stack <стек> --value <образ> | "
                "adapter image clear [--stack <стек>]"
            )

    if getattr(args, "verb", None):
        raise SemaError(f"Лишний аргумент для adapter {action}: {args.verb}")
    info = project_adapter.inspect(target)
    if action == "show":
        if not info["exists"]:
            say("Адаптер проекта не сгенерирован. Выполни: /sema init --apply")
            return OK
        data = info["data"] or {}
        say(f"Файл: {project_adapter.ADAPTER_PATH}")
        say(f"Цель: {data.get('target')} · стек: {data.get('stack') or 'не определён'}")
        say(f"Состояние: {'актуален' if info['fresh'] else info['reason']}")
        for item in data.get("components") or []:
            marker = "основной" if item.get("primary") else "компонент"
            say(f"  {item.get('root')} ({item.get('stack')}) — {marker}")
            capabilities = item.get("capabilities") or {}
            if isinstance(capabilities, dict) and capabilities:
                summary = ", ".join(
                    f"{kind} {len(value) if isinstance(value, list) else 0}"
                    for kind, value in capabilities.items()
                )
                say(f"    команды: {summary}")
        try:
            stats = project_adapter.findings_stats(data)
            say(f"Находки: {_findings_brief(stats) if any(stats.values()) else 'нет'}")
            warnings = project_adapter.findings_warnings(data)
            for warning in warnings:
                say(f"  Внимание: {warning}")
        except SemaError as exc:
            say(f"Находки: повреждены ({exc})")
        return OK

    if not info["exists"]:
        say("Адаптер проекта не сгенерирован. Выполни: /sema init --apply")
        return FAIL
    if not info["fresh"]:
        say(f"Адаптер устарел: {info['reason']}. Выполни: /sema adapter refresh")
        return FAIL
    warnings = project_adapter.findings_warnings(info["data"] or {})
    if warnings:
        say("Адаптер проекта актуален, но находки применены не полностью:")
        for warning in warnings:
            say(f"  {warning}")
        return FAIL
    say("Адаптер проекта актуален.")
    return OK


def cmd_doctor(args) -> int:
    say(f"Корень SEMA: {SEMA_ROOT}")
    say(f"Корень проекта: {SEMA_ROOT.parent.parent}")
    cfg = load_config()
    say(f"Максимум попыток: {cfg.get('max_attempts')} по умолчанию · маршруты 2–5")
    say(f"Git: {'есть' if snapshots.git_available() else 'НЕТ'}")
    say(f"Docker: {'готов' if toolchain.docker_ready() else 'нет/не запущен'}")
    pol = policy_mod.Policy.for_root(project_root())
    say(f"Политика: {pol.summary()}")
    workflows = workflow_mod.load_all()
    active = workflow_mod.active()
    say(f"Воркфлоу: {len(workflows)} · активный {active.get('title')} ({active.get('id')})")
    adapter = project_adapter.inspect(project_root())
    if adapter["exists"]:
        adapter_state = "актуален" if adapter["fresh"] else adapter["reason"]
        say(f"Адаптер проекта: {adapter_state}")
    else:
        say("Адаптер проекта: не сгенерирован (нужен init --apply или adapter refresh)")
    say(f"Плагины: {', '.join(plugins.names()) or 'нет'}")
    settings = project_root() / ".claude" / "settings.json"
    plugin = project_root() / ".opencode" / "plugins" / "sema-policy" / "index.ts"
    workbuddy = project_root() / ".workbuddy-ai" / "settings.json"
    say(
        "Хуки: "
        f"Claude {settings.exists()}, OpenCode {plugin.exists()}, "
        f"WorkBuddy {workbuddy.exists()}"
    )
    problems = expertise.validate_all()
    say(f"Экспертиза: {'ок' if not problems else f'{len(problems)} проблем'}")
    usage = expertise.usage_rows()
    if usage:
        top = usage[0]
        level = max(top["rules_pct"], top["bytes_pct"])
        say(
            f"  Полнее всех: {top['file']} — {level}% лимита "
            f"(правил {top['rules']}, байт {top['bytes']})"
        )
    for problem in problems:
        say(f"  {problem}")
    rows = list_tasks()
    active_rows = [row for row in rows if row.get("status") in ("active", "blocked")]
    unstarted = [
        row for row in active_rows
        if row.get("stage") == "intake" and int(row.get("attempt") or 0) == 0
    ]
    say(f"Задачи: {len(rows)} · активных {len(active_rows)} · не начато {len(unstarted)}")
    if unstarted:
        shown = ", ".join(str(row["id"]) for row in unstarted[:5])
        more = f" и ещё {len(unstarted) - 5}" if len(unstarted) > 5 else ""
        say(f"  Не начаты (intake, попытка 0): {shown}{more}")
    temp_dirs = sorted(
        path.name
        for pattern in (".sema-upgrade-*", ".sema-stage-*", ".sema-old-*")
        for path in SEMA_ROOT.parent.glob(pattern)
    )
    if temp_dirs:
        more = f" и ещё {len(temp_dirs) - 5}" if len(temp_dirs) > 5 else ""
        say(f"  Временные каталоги установки: {', '.join(temp_dirs[:5])}{more}")
    return OK


# ------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sema",
        description="SEMA — самообучающаяся мультиагентная система (ядро).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("install", help="установить систему в проект")
    p.add_argument("project")
    p.add_argument("--source", default=None)
    p.add_argument("--force", action="store_true")
    p.set_defaults(handler=cmd_install)

    p = sub.add_parser("help", help="список команд")
    p.set_defaults(handler=cmd_help)

    p = sub.add_parser("init", help="анализ проекта и генерация экспертизы")
    p.add_argument("path", nargs="?", default=None)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument(
        "--exclude",
        action="append",
        default=None,
        help="дополнительные исключения относительно корня проекта (через запятую)",
    )
    p.set_defaults(handler=cmd_init)

    p = sub.add_parser("new", help="создать задачу")
    p.add_argument("title")
    p.add_argument("--target", required=True)
    p.add_argument("--domain", default="programming")
    p.add_argument("--stack", default="")
    p.add_argument("--tests", default=None, help="yes|no")
    p.add_argument("--design", default="none", help="none|manual|auto")
    p.add_argument("--sandbox", default=None, help="auto|docker|subprocess")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--auto", action="store_true", help="выбрать маршрут по признакам задачи")
    group.add_argument("--workflow", default=None, help="название или ИД воркфлоу")
    p.add_argument("--id", dest="task_id", default=None)
    p.set_defaults(handler=cmd_new)

    p = sub.add_parser("list", help="список задач")
    p.set_defaults(handler=cmd_list)

    p = sub.add_parser("status", help="статус задачи")
    p.add_argument("id", nargs="?")
    p.set_defaults(handler=cmd_status, cmd_hint="status")

    p = sub.add_parser("next", aliases=["continue"], help="что делать дальше")
    p.add_argument("id", nargs="?")
    p.set_defaults(handler=cmd_next, cmd_hint="next")

    p = sub.add_parser("configure", help="уточнить флаги задачи")
    p.add_argument("id", nargs="?")
    p.add_argument("--tests", default=None)
    p.add_argument("--design", default=None)
    p.add_argument("--stack", default=None)
    p.add_argument("--domain", default=None)
    p.add_argument("--sandbox", default=None)
    p.set_defaults(handler=cmd_configure, cmd_hint="configure")

    p = sub.add_parser("advance", help="перейти на следующую стадию")
    p.add_argument("id", nargs="?")
    p.add_argument("--to", default=None)
    p.add_argument("--note", default=None)
    p.set_defaults(handler=cmd_advance, cmd_hint="advance")

    p = sub.add_parser("plan", help="план задачи")
    p.add_argument("action", choices=["show", "note"])
    p.add_argument("id", nargs="?")
    p.add_argument("--file", default=None)
    p.add_argument("--text", default=None)
    p.set_defaults(handler=cmd_plan, cmd_hint="plan")

    p = sub.add_parser("criteria", help="критерии приёмки")
    p.add_argument("action", choices=["set", "show", "freeze"])
    p.add_argument("id", nargs="?")
    p.add_argument("--file", default=None)
    p.add_argument("--text", default=None)
    p.set_defaults(handler=cmd_criteria, cmd_hint="criteria")

    p = sub.add_parser("slice", help="срез контекста экспертизы")
    p.add_argument("id", nargs="?")
    p.add_argument("--domain", default=None)
    p.add_argument("--stack", default=None)
    p.add_argument("--tags", default=None)
    p.add_argument("--extra-domains", dest="extra_domains", default=None)
    p.set_defaults(handler=cmd_slice, cmd_hint="slice")

    p = sub.add_parser("lint", help="запустить линтеры")
    p.add_argument("id", nargs="?")
    p.set_defaults(handler=cmd_lint, cmd_hint="lint")

    p = sub.add_parser("test", help="запустить тесты")
    p.add_argument("id", nargs="?")
    p.set_defaults(handler=cmd_test, cmd_hint="test")

    p = sub.add_parser("retry", help="новая попытка с патчем ошибок")
    p.add_argument("id", nargs="?")
    p.add_argument("--file", default="-")
    p.add_argument("--text", default=None)
    p.add_argument("--reason", default=None)
    p.set_defaults(handler=cmd_retry, cmd_hint="retry")

    p = sub.add_parser("snapshot", help="снапшот текущей попытки")
    p.add_argument("id", nargs="?")
    p.add_argument("--label", default=None)
    p.set_defaults(handler=cmd_snapshot, cmd_hint="snapshot")

    p = sub.add_parser("rollback", help="откатить файлы к снапшоту")
    p.add_argument("id", nargs="?")
    p.add_argument("--to", type=int, required=True)
    p.add_argument("--clean", action="store_true")
    p.set_defaults(handler=cmd_rollback, cmd_hint="rollback")

    p = sub.add_parser("fork", help="форк задачи от попытки")
    p.add_argument("id", nargs="?")
    p.add_argument("--at", type=int, required=True)
    p.add_argument("--new-id", dest="new_id", default=None)
    p.set_defaults(handler=cmd_fork, cmd_hint="fork")

    p = sub.add_parser("knowledge", help="экспертиза: слияние, проверка и уплотнение")
    p.add_argument("action", choices=["merge", "check", "compact"])
    p.add_argument("id", nargs="?")
    p.add_argument("--file", default="-")
    p.add_argument("--text", default=None)
    p.add_argument("--target", default=None)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(handler=cmd_knowledge, cmd_hint="knowledge merge")

    p = sub.add_parser("registry", help="реестр агентов")
    p.add_argument("action", choices=["list", "match", "add"])
    p.add_argument("agent_id", nargs="?")
    p.add_argument("--name", default=None)
    p.add_argument("--domain", default=None)
    p.add_argument("--stack", default=None)
    p.add_argument("--tags", default=None)
    p.add_argument("--task", default=None)
    p.add_argument("--file", default="-")
    p.add_argument("--text", default=None)
    p.set_defaults(handler=cmd_registry)

    p = sub.add_parser("report", help="отчёты и находки")
    p.add_argument("action", choices=["show", "add"])
    p.add_argument("id", nargs="?")
    p.add_argument(
        "--section",
        choices=[
            "audit", "findings", "notes", "design", "design-review",
            "architecture", "threat-model", "security-review",
        ],
        default="notes",
    )
    p.add_argument("--verdict", default=None, help="ok|fail (для аудита)")
    p.add_argument("--file", default="-")
    p.add_argument("--text", default=None)
    p.set_defaults(handler=cmd_report, cmd_hint="report")

    p = sub.add_parser("finish", help="завершить задачу")
    p.add_argument("id", nargs="?")
    p.add_argument("result", choices=["ok", "fail"])
    p.set_defaults(handler=cmd_finish, cmd_hint="finish")

    p = sub.add_parser("adapter", help="адаптер проекта: показать, обновить, проверить, дополнить")
    p.add_argument(
        "action",
        choices=["show", "refresh", "validate", "command", "deny", "image", "clear"],
    )
    p.add_argument("verb", nargs="?", default=None, help="add|replace|clear|set")
    p.add_argument("--target", default=None)
    p.add_argument("--stack", default=None)
    p.add_argument("--component", default=None, help="корень компонента в адаптере")
    p.add_argument("--kind", choices=["lint", "test"], default=None)
    p.add_argument("--file", default=None, help="JSON-файл находок или - (stdin)")
    p.add_argument("--text", default=None, help="JSON/текст находок")
    p.add_argument("--value", default=None, help="образ песочницы для image set")
    p.set_defaults(handler=cmd_adapter, cmd_hint="adapter")

    p = sub.add_parser("doctor", help="самодиагностика")
    p.set_defaults(handler=cmd_doctor)

    p = sub.add_parser("workflow", help="воркфлоу задач")
    p.add_argument(
        "action",
        choices=["list", "show", "set", "use", "apply", "switch", "validate", "reset"],
    )
    p.add_argument("name", nargs="?", default=None)
    p.add_argument("workflow", nargs="?", default=None)
    p.add_argument("--name", dest="wf_name", default=None)
    p.add_argument("--id", dest="workflow_id", default=None)
    p.add_argument("--file", default="-")
    p.add_argument("--text", default=None)
    p.add_argument("--force", action="store_true")
    p.set_defaults(handler=cmd_workflow, cmd_hint="workflow")

    p = sub.add_parser("policy", help="политика исключений")
    p.add_argument("action", choices=["show", "add", "remove", "check", "sync"])
    p.add_argument("paths", nargs="*", default=[])
    p.add_argument("--task", default=None, help="ИД задачи для уровня task")
    p.add_argument("--level", choices=["project", "task"], default=None)
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(handler=cmd_policy, cmd_hint="policy")

    p = sub.add_parser("parallel", help="параллельный режим (только чтение)")
    p.add_argument("action", choices=["plan", "start", "status", "ready"])
    p.add_argument("id", nargs="?")
    p.add_argument("--mode", choices=["sequential", "parallel"], default=None)
    p.add_argument("--reason", default=None)
    p.add_argument("--file", default="-")
    p.add_argument("--text", default=None)
    p.set_defaults(handler=cmd_parallel, cmd_hint="parallel")

    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].lower() in ("help", "-h", "--help", "?", "/?"):
        say(HELP_TEXT)
        return OK
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args) or 0)
    except SemaError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return ERROR
    except KeyboardInterrupt:
        print("Прервано.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
