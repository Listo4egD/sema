#!/usr/bin/env python3
"""CLI ядра SEMA. Единственная точка входа для агентов и пользователя."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import analyze as analyze_mod
import expertise
import parallel as parallel_mod
import policy as policy_mod
import registry as registry_mod
import reports
import snapshots
import toolchain
import workflow as workflow_mod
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
            lines.append(toolchain.tail(result["out"]))
            lines.append("```")
        if result["err"].strip():
            lines.append("stderr:")
            lines.append("```")
            lines.append(toolchain.tail(result["err"]))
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
HELP_TEXT = """SEMA — самообучающаяся мультиагентная система

Использование: sema <команда> [аргументы]

Задачи
  new "<задача>" --target <путь>    создать задачу (--workflow, --stack, --tests, --design)
  list                              все задачи проекта
  status [ид]                       статус задачи или таблица всех задач
  next | continue [ид]              что делать дальше (действие + команда)
  configure [ид]                    уточнить флаги: тесты, дизайн, стек, песочница
  plan note|show [ид]               план задачи
  criteria set|show|freeze [ид]     критерии приёмки и их заморозка
  advance [ид] [--to ШАГ]           перейти на следующий шаг
  slice [ид]                        собрать контекст экспертизы для воркера
  lint | test [ид]                  запустить линтеры / тесты
  retry [ид] --file -               новая попытка с патчем ошибок
  report show|add [ид]              отчёты, находки, аудит
  finish [ид] ok|fail               завершить задачу

Воркфлоу и режим
  workflow list|show|validate       список, показ и проверка воркфлоу
  workflow set --name "<имя>"       создать воркфлоу из описания (--file -)
  workflow use <имя>                сделать воркфлоу активным
  workflow apply <ид> <воркфлоу>    сменить воркфлоу задачи (--force)
  parallel plan <ид> --file -       план параллелизации
  parallel start <ид> --mode ...    sequential (по умолчанию) или parallel
  parallel status|ready <ид>        состояние и готовые к запуску шаги

Политика исключений
  policy show [--task <ид>]         эффективные исключения
  policy add|remove <путь> [...]    добавить/убрать свои исключения
  policy check <путь> [...]         проверить путь или команду
  policy sync                       переписать правила и хуки хостов

Проект
  install <путь>                    установить систему в проект
  init [путь] [--apply] [--exclude <путь>]
                                    анализ проекта, экспертиза, политика, хуки
  doctor                            самодиагностика

Знания и агенты
  knowledge merge|check             слияние правил в экспертизу / проверка файлов
  registry list|match|add           профили агентов

Снимки
  snapshot [ид]                     снапшот текущей попытки
  rollback [ид] --to N              откатить файлы к снапшоту
  fork [ид] --at N                  ответвить задачу от попытки

Примеры
  .\\sema.cmd init D:\\Projects\\myapp
  .\\sema.cmd new "Добавь API заказов" --target D:\\Projects\\myapp --workflow default --stack php
  .\\sema.cmd workflow set --name "Строгий" --text "анализ -> код -> линтер -> тесты -> ревью"
  .\\sema.cmd policy add private/
  .\\sema.cmd next
"""


def cmd_help(args) -> int:
    say(HELP_TEXT)
    return OK


def cmd_install(args) -> int:
    info = install_project(args.project, source=args.source, force=args.force)
    say(f"Установлено: {info['root']}")
    say(f"Собственный git: {'инициализирован' if info['git'] else 'НЕ инициализирован (нет git в PATH)'}")
    if info.get("preserved"):
        say("Сохранено при переустановке: " + ", ".join(info["preserved"]))
    say("")
    say("Адаптеры:")
    for item in info["adapters"]:
        say(f"  {item}")
    say("")
    sync = info.get("policy_sync") or {}
    if sync:
        say("Политика исключений:")
        if sync.get("claude"):
            say(f"  Claude Code: {sync['claude']}")
        for item in sync.get("opencode") or []:
            say(f"  OpenCode: {item}")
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
    say("Дальше — инициализация проекта. Откройте его в OpenCode 2 или Claude Code")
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
    say("  4. синхронизирует правила и хуки OpenCode и Claude Code;")
    say("  5. коммитит изменения в собственный git системы")
    say(f"     ({info['root']}\\.git), а не в git проекта.")
    say("")
    say("То же самое из терминала (без --apply только показывает предложение):")
    say(f"  cd \"{info['project']}\"")
    say(f"  python .agents/sema/core/cli.py init \"{info['project']}\" --apply")
    say("")
    say("Свои исключения можно добавить сразу: в /sema init их спросят отдельно")
    say("или укажите вручную — --exclude private/,data/dumps/")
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
            "Свои исключения не заданы. Добавить: init --exclude <путь> "
            "(или policy add <путь>)"
        )

    if not args.apply:
        say("")
        say("Ничего не изменено. Применить:")
        say(f"  python .agents/sema/core/cli.py init \"{target}\" --apply")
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
    for item in hosts["opencode"]:
        say(f"OpenCode: {item}")
    if hosts["backup"]:
        say(f"Резервная копия конфигов: {hosts['backup']}")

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
    )
    say(task.anchor())
    say(f"Воркфлоу: {spec.get('title')} ({spec.get('id')})")
    for item in created:
        say(f"Добавлены файлы шага: {item}")
    say()
    print_action(task)
    if not (SEMA_ROOT / "expertise" / "project.md").exists():
        say("")
        say("Совет: профиль проекта ещё не создан. Запусти анализ:")
        say(f"  python .agents/sema/core/cli.py init \"{task.state.get('target')}\"")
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


def _sandbox(task: Task, stack: str) -> tuple[str, str]:
    cfg = load_config()
    mode = str(task.flags.get("sandbox") or "auto")
    image = (cfg.get("sandbox", {}).get("images") or {}).get(stack, "")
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

    mode, image = _sandbox(task, stack)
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
    say("Линтер не пройден. Нужен патч:")
    say(f"  python .agents/sema/core/cli.py retry {task.id} --file - --reason \"линтер: <кратко>\"")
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

    mode, image = _sandbox(task, stack)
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
    say("Тесты не пройдены. Нужен патч:")
    say(f"  python .agents/sema/core/cli.py retry {task.id} --file - --reason \"тесты: <кратко>\"")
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
        for item in info["opencode"]:
            say(f"OpenCode: {item}")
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
        agent = registry_mod.match(
            args.domain or "", args.stack or "", [item.strip() for item in (args.tags or "").split(",") if item.strip()]
        )
        if not agent:
            say("Подходящий профиль не найден — создай нового агента.")
            return FAIL
        say(f"{agent['id']} · {agent['name']} · профиль: {agent['profile']}")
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
        path = reports.audit(task, body)
        say(f"Аудит записан: {path}")
        verdict = (args.verdict or "").lower()
        if verdict == "ok":
            task.advance("knowledge", note="аудит: принято")
            say("")
            print_action(task)
        elif verdict == "fail":
            say("Аудит не пройден — нужен патч и новая попытка.")
        return OK
    if args.section == "findings":
        path = reports.findings(task, body)
        say(f"Находки записаны: {path}")
        return OK
    task.add_note(body.strip())
    say("Заметка добавлена.")
    return OK


def cmd_finish(args) -> int:
    task = pick_task(args)
    ok = args.result.strip().lower() in ("ok", "success", "успех", "да")
    agent_id = task.state.get("agent")
    if agent_id:
        registry_mod.bump(agent_id, ok)
    task.finish(ok)
    say(f"Задача {task.id}: {'завершена' if ok else 'провалена'}")
    say(f"Итог: {task.path('plan.md')}")
    return OK if ok else FAIL


def cmd_doctor(args) -> int:
    say(f"Корень SEMA: {SEMA_ROOT}")
    say(f"Корень проекта: {SEMA_ROOT.parent.parent}")
    cfg = load_config()
    say(f"Максимум попыток: {cfg.get('max_attempts')}")
    say(f"Git: {'есть' if snapshots.git_available() else 'НЕТ'}")
    say(f"Docker: {'готов' if toolchain.docker_ready() else 'нет/не запущен'}")
    pol = policy_mod.Policy.for_root(project_root())
    say(f"Политика: {pol.summary()}")
    workflows = workflow_mod.load_all()
    active = workflow_mod.active()
    say(f"Воркфлоу: {len(workflows)} · активный {active.get('title')} ({active.get('id')})")
    settings = project_root() / ".claude" / "settings.json"
    plugin = project_root() / ".opencode" / "plugins" / "sema-policy" / "index.ts"
    say(
        "Хуки: "
        f"Claude {settings.exists()}, OpenCode {plugin.exists()}"
    )
    problems = expertise.validate_all()
    say(f"Экспертиза: {'ок' if not problems else f'{len(problems)} проблем'}")
    for problem in problems:
        say(f"  {problem}")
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
    p.add_argument("--workflow", default=None, help="название или ИД воркфлоу")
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

    p = sub.add_parser("knowledge", help="экспертиза: слияние и проверка")
    p.add_argument("action", choices=["merge", "check"])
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
    p.add_argument("--file", default="-")
    p.add_argument("--text", default=None)
    p.set_defaults(handler=cmd_registry)

    p = sub.add_parser("report", help="отчёты и находки")
    p.add_argument("action", choices=["show", "add"])
    p.add_argument("id", nargs="?")
    p.add_argument("--section", choices=["audit", "findings", "notes"], default="notes")
    p.add_argument("--verdict", default=None, help="ok|fail (для аудита)")
    p.add_argument("--file", default="-")
    p.add_argument("--text", default=None)
    p.set_defaults(handler=cmd_report, cmd_hint="report")

    p = sub.add_parser("finish", help="завершить задачу")
    p.add_argument("id", nargs="?")
    p.add_argument("result", choices=["ok", "fail"])
    p.set_defaults(handler=cmd_finish, cmd_hint="finish")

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
