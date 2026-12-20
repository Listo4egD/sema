# SEMA — User Guide

[English](README.md) · [Русский](README.ru.md)

SEMA is a self-learning multi-agent system for performing tasks in a codebase.
It runs from the **OpenCode 2**, **Claude Code** and **WorkBuddy AI** interfaces, requires no API keys
(the host provides the model) and has no external Python dependencies.

## Requirements

- Python 3.10+ (Windows, Linux, macOS)
- git — recommended: it provides knowledge versioning and attempt snapshots
- docker — optional: enabled automatically when the daemon is running

## Installation

Installation is the only step performed from a terminal. After that, all work
happens in OpenCode 2, Claude Code or WorkBuddy AI through `/sema`; the user does not need to
run Python or the CLI.

From the system directory (PowerShell requires `.\` before the file name):

```powershell
.\sema.cmd install D:\Projects\myapp
```

If you run it from `cmd.exe`, the prefix is not needed: `sema.cmd install D:\Projects\myapp`.

The launcher looks for a working Python (`python`, `py`, `python3`). If your
interpreter is non-standard, set `SEMA_PYTHON` — then no probing is performed:
`$env:SEMA_PYTHON = "C:\Python312\python.exe"`. On Windows, SEMA child processes
(git, linters, tests, docker, policy checks) run hidden, without console windows
flashing on screen.

On Linux/macOS:

```sh
sh sema install ~/projects/myapp
```

What happens:

- `D:\Projects\myapp\.agents\sema\` is created — the system itself, **with its own git repository**;
- agents are added to the project: `.opencode/agents/sema-*.md`, `.claude/agents/sema-*.md`, and the `/sema` command;
- skills are added: `.opencode/skills/sema/SKILL.md` and `.claude/skills/sema/SKILL.md` —
  they can be loaded without the command whenever the conversation is about SEMA;
- command help is embedded in the agents and skills (and the Claude Code command): `/sema --help` is answered by the host,
  Python is not started for this. The OpenCode `/sema` command only forwards `/sema $ARGUMENTS`,
  so its internal protocol is never shown as the user's message;
- exclusion policy rules and hooks are added: the `.opencode/plugins/sema-policy/` plugin
  and `.claude/settings.json` (with a backup of the previous settings);
- the project git is not modified — the system **does not touch** `.gitignore`, it only prints a reminder;
- all commits are made only to the system git (`.agents/sema/.git`), never to the project git.

Add the lines printed by the installation to the project's `.gitignore` (this is the user's decision).

## Project analysis (the first step after installation)

```
/sema init
```

The system reads the project and prints a short summary: stack and version, framework,
dependency manager, tests and run command, linters, structure, entry points, infrastructure.
Below it shows what it proposes to create:

```
Stack: php 8.3 · laravel · composer · files 214 · ~18,400 lines
Tests: phpunit (tests, 37 files) · `php artisan test`
Linters: phpstan
Structure: app, database, public, routes, tests

Proposed:
1. project.md — create: stack, structure, check commands, conventions
2. programming/php.md — create: rules for php
3. testing/php.md — create: how to run tests in this project

Exclusions: defaults: 78 patterns (environment 3, keys 16, ...); no custom paths
```

_The core currently prints messages in Russian; samples are translated here for readability._

Until you confirm, **nothing changes**. After you answer "yes", the mentor applies
the changes itself — no separate command is needed.

Additional exclusions are specified relative to the project root:

```
/sema init --exclude private/,data/dumps/
```

You can also do this after installation: `/sema policy add <path>`, then `/sema policy sync`.

Only files for this project are created. The `project.md` profile automatically
enters the context of every task — the worker immediately knows the stack, structure and check commands.
Stack files are created **on demand**: no Go project — no `programming/go.md`.
Existing files are not overwritten (`--force` overwrites them).

`init --apply` also generates the deterministic project check adapter
(`project/adapter.json`) and synchronizes OpenCode/Claude Code rules and hooks with the policy.
Refresh preserves agent discoveries (`adapter command|deny|image`).

Reinstallation is a maintenance operation, also performed from a terminal:
`sema.cmd install D:\Projects\myapp --force`. It does not lose data:
`runs/`, `workflows/`, `policy/project.json`, `expertise/`, agent profiles and registry,
`config.json` and `backups/` are preserved and put back in place; the project adapter
is regenerated from the fresh plugin catalog. Before an existing installation is
updated, a local backup archive of it (working tree plus `.git`, excluding previous
`backups/` and caches) is created in `backups/updates/update-<time>.zip`; if the
backup fails, the update is cancelled and the project is unchanged. System profiles are
updated together with the system, their previous version stays in `backups/`; profiles
you created are not touched. Run reinstallation from the original SEMA distribution,
not from an already installed project copy.

### What installation does not touch

- Project source files: SEMA writes only to `.agents/sema/` and to its adapters
  `.opencode/agents/sema-*`, `.opencode/commands/sema.md`, `.opencode/skills/sema/`,
  `.opencode/plugins/sema-policy/`, `.claude/agents/sema-*`, `.claude/commands/sema.md`,
  `.claude/skills/sema/`.
- The project git and `.gitignore`: the system only reads `.gitignore` to warn you.
  Commits go to its own `.agents/sema/.git`.
- Before overwriting host files, a backup is made in
  `.agents/sema/backups/<time>/hosts/`. `.claude/settings.json` is
  extended, foreign keys are preserved.

Installation is assembled in a temporary directory: if copying or synchronization
fails, the previous system remains in place. `--force` also preserves your
files inside `.agents/sema` that are not part of the distribution.

Installation refuses to run if `.agents/sema` is a symbolic link,
if the source and destination overlap, if the destination is a drive root, or if
`.claude/settings.json` contains invalid JSON: such a file is not overwritten.

Detected stacks: php, js/ts, python, go, rust, java/kotlin, c#/c/c++, ruby, swift,
godot (GDScript). If the manifest is in a subdirectory (for example, `Prototype/project.godot`),
`init` finds it and reports the subproject and script directories.

## Working from OpenCode 2 / Claude Code / WorkBuddy AI

```
/sema Add a REST API for orders in PHP
```

The user does not run Python or call the CLI: all core commands are executed by the mentor.
Help: `/sema help`.

The mentor walks the task through its steps and stops where your decision is needed:
"do we need tests", "sequential or parallel", "approve the acceptance criteria",
"do we accept the result?".

### Task route

The route is selected by the core from the task text and stack — without questions and without a model call.
This is cheap, predictable and prevents "inventing" steps: the set of routes is
fixed, mandatory checks cannot be removed from it.

| Route | When | What is added | Budget |
|---|---|---|---|
| `tiny` | small edit: text, button, rename | linter, audit | 2 attempts, 40 lines |
| `feature` | regular enhancement of one module | context, code, linter, tests, audit | 3 attempts, 80 lines |
| `design` | UI/UX, interface, mockup | design → design review → implementation | 3 attempts, 80 lines |
| `app` | new project, multiple layers | architecture → review → implementation | 4 attempts, 120 lines |
| `risky` | access, payments, secrets, migrations | threat model → architecture → code → security review | 5 attempts, 120 lines |

Risk cannot be lowered: if a `risky` signal fires, the task stays on it,
even when the workflow changes — the core refuses if the new workflow has no
security step. An unknown task → `feature`. Documentation edits
(`документац`, `docs/`, `README`, `changelog`) are not escalated to `design` or
`app` because of a mention of a screen or `mvp` in a file name; an explicit UI action
("add a screen") keeps `design`, and risk always takes priority. Design and
architecture are read-only steps: they design and verify the solution before code,
the result is saved in `runs/<id>/reports/` and automatically enters the implementer's
context on `slice`.

The mentor shows only the line "Route: <name> — <reason>" and the budget.
The route does not need approval.

### Custom workflows

By default the mentor creates tasks through `new --auto`, so there is no need to ask
about the workflow. A custom workflow is used only on direct request; it is described
in words in any format:

```
/sema workflow set --name "Strict" --text "analysis -> code edit -> linter -> tests -> review -> security"
```

System steps (clarification, criteria, report, audit, knowledge) are added automatically;
missing subagents are generated automatically. An already created task stores a
**snapshot** of the workflow, so changing the active workflow does not break it. `--auto` and
`--workflow` are incompatible.

### Workers

A worker is selected for each task, not once at installation. Before a task,
the mentor compares the domain, stack and tags against the registry (`registry match`). If no suitable
profile exists, it proposes a new worker, asks for confirmation and creates the
profile. The same applies at any moment when the work no longer fits the current worker,
not only during `init` or the initial project analysis.

The core remembers the selected profile in the task (`state.json`, field `agent`),
and `finish` advances its statistics in the registry — `registry list` shows who
actually worked and with what success. You can pin the choice manually:
`registry match --domain <domain> --stack <stack> --tags <tags> --task <id>`.

A domain is a class of work, while a stack is a technology. For example, Godot is a stack, not a domain:
`godot-worker` lives in the `programming` domain with the `godot` stack. If a profile is recorded
in an adjacent domain, it is still found by matching stack or tag.

Worker profiles that write code, tests or design architecture must
contain a "Secure development" section: input validation, access rights, injections,
secrets, resources, compatibility and result quality. A profile may strengthen
stack rules, but not weaken them.

### Sequential or parallel

Before the first working step, the system asks for the mode. Only read-only
steps may run in parallel: analysis, linter, tests, review, security checks. Code is always
written sequentially. Without a split plan, the core forces sequential mode.

```
/sema parallel plan 2026-10-29-api-orders --file -
/sema parallel start 2026-10-29-api-orders --mode parallel
/sema parallel ready 2026-10-29-api-orders
```

### Exclusions and secrets

The hard list of secrets is always active: `.env`, keys, SSH, cloud configs,
package manager tokens, `appsettings*.json`, `google-services.json`,
`terraform.tfvars`, `export_presets.cfg` and more. Forbidden paths cannot be
read or modified — this is enforced not only by a rule, but also by a host hook.

```
/sema policy show
/sema policy add private/ secrets/
/sema policy check .env
```

Resume interrupted work:

```
/sema continue
```

If there are several active tasks, the system **does not choose silently** — it shows the list and asks.
Specify a task explicitly: `/sema continue 2026-10-29-api-orders`.

## `/sema` commands

Everything the system does is available from OpenCode 2 or Claude Code. CLI and Python are
an internal layer: the user does not call them.

```
/sema Add a division-by-zero check --target .\app
/sema list
/sema status
/sema continue
```

| Command | What it does |
|---|---|
| `/sema <task text>` | create a task (same as `new`) |
| `/sema help` | command help (without starting Python) |
| `/sema new "<task>"` | create a task (`--auto`, `--workflow`, `--target`, `--stack`, `--domain`, `--tests`, `--design`) |
| `/sema list` | all project tasks |
| `/sema status [id]` | status of a task or a table of all tasks |
| `/sema continue [id]` | what to do next |
| `/sema configure [id]` | adjust flags: tests, design, stack, sandbox |
| `/sema plan note` / `/sema plan show` | add a task note / show the `plan.md` checklist |
| `/sema criteria set\|show\|freeze` | acceptance criteria and their freeze |
| `/sema slice` | assemble expertise context for the worker |
| `/sema advance [--to]` | move to the next step |
| `/sema lint` / `/sema test` | run linters / tests |
| `/sema retry` | new attempt with an error patch |
| `/sema workflow list\|show\|validate` | list, show and validate workflows |
| `/sema workflow set --name "<name>"` | create a workflow from a description |
| `/sema workflow use <name>` | make a workflow active |
| `/sema workflow apply <id> <workflow>` | change a task workflow (`--force`) |
| `/sema parallel plan <id>` | parallelization plan |
| `/sema parallel start <id> --mode ...` | fix sequential or parallel |
| `/sema parallel status` / `/sema parallel ready` | state and steps ready to start |
| `/sema policy show [--task <id>]` | effective exclusions |
| `/sema policy add\|remove <path>` | change custom exclusions |
| `/sema policy check <path>` | check a path |
| `/sema policy sync` | rewrite host rules and hooks |
| `/sema init` | project analysis, expertise, policy |
| `/sema adapter show\|refresh\|validate` | generated project check adapter |
| `/sema adapter command add\|replace\|clear` | persist project lint/test commands (JSON via `--file -`) |
| `/sema adapter deny add\|clear` | extra adapter policy exclusions (then `policy sync`) |
| `/sema adapter image set\|clear` | sandbox image override for a stack |
| `/sema adapter clear` | drop all agent findings from the adapter |
| `/sema snapshot` | snapshot project files |
| `/sema rollback --to N` | roll files back to an attempt snapshot |
| `/sema fork --at N` | branch work from an attempt |
| `/sema knowledge merge` / `/sema knowledge check` | update / validate expertise |
| `/sema knowledge compact --target <file>` | compact a file, evicted rules go to the archive |
| `/sema registry list\|match\|add` | agent profile registry |
| `/sema report show` / `/sema report add` | reports, findings, audit, design and architecture artifacts |
| `/sema finish ok\|fail` | finish the task |
| `/sema doctor` | self-diagnostics |

If there is only one task, its ID can be omitted. If there are several tasks, the system shows
the list and asks which one to work on. Free text without a command is treated as a new task.

## What happens inside (briefly)

1. The core selects a route from the task text; the mentor clarifies tests and mode
   (sequential/parallel).
2. For `design`, `app` and `risky`, read-only steps come first: design/architecture,
   threat model and their independent review; artifacts are saved in reports.
3. The core assembles context only from the needed expertise files and design artifacts.
4. A worker edits the target project code.
5. The core runs linters, then tests. Failure → error patch → new attempt.
6. An auditor compares the result against the frozen criteria. If the verdict is `fail`,
   the core records it and starts the next attempt with the audit report as the patch.
7. A librarian turns errors into rules and appends them to `expertise/`.
   When a file hits its limit, older rules go to `expertise/.archive/`.

Before any agent action, the policy runs: secrets and excluded paths
are blocked at the host level, not just by words in the prompt.

## What accumulates and where

```
.agents/sema/expertise/    rules and anti-patterns (by domains and stacks)
.agents/sema/agents/       worker profiles and success statistics
.agents/sema/workflows/    custom workflows
.agents/sema/policy/       default and project exclusions
.agents/sema/plugins/      technology adapters (detection, checks, exclusions)
.agents/sema/project/      generated deterministic adapter for this project
.agents/sema/runs/<id>/    task: checklist, criteria, design artifacts, context, reports
```

All of this lives in a **separate git** inside `.agents/sema`. The project history is not affected:
attempt snapshots are committed to the system repository, not to the project repository.

## Returning to an interrupted task

Open `runs/<id>/plan.md` — it contains the stage checklist, attempt history and the next action.
Only the core updates `state.json`, so the status always reflects reality.

## Rollback and branching

```
/sema rollback <id> --to 2           restore files after the 2nd attempt
/sema rollback <id> --to 2 --clean   also delete files that did not exist then
/sema fork <id> --at 2               new task from the 2nd attempt state
```

## Security and exclusions

The policy is a single source of truth for the core and the hosts:

- **defaults** (`policy/defaults.json`) — always enabled: `.env*`, `*.pem`, `*.key`,
  `.ssh/*`, `.aws/*`, `.npmrc`, `.pypirc`, `.git/config`, `appsettings*.json`,
  `google-services.json`, `terraform.tfvars`, `*.tfstate`,
  `*.sqlite`, `*.db` and other universal secrets; technology-specific patterns
  (for example, engine export presets) come from plugins and the project adapter;
- **project exclusions** (`policy/project.json`) — added through `init --exclude`
  or `/sema policy add`; only relative paths inside the project root;
- **task exclusions** (`runs/<id>/policy.json`) — relative to `--target`,
  cannot escape the project root.

Safe examples are allowed: `*.env.example`, `*.env.sample`, `*.env.template`, `*.pub`.
The ban applies to both reading and writing; shell commands are checked as well.
During `init` and `policy sync`, host configs are updated with a backup,
foreign settings are preserved.

## FAQ

**Is an API key required?** No. The host thinks (OpenCode/Claude Code); the core only executes commands.

**Why is `.agents/sema` not added to `.gitignore` automatically?** Because it is your repository.
The system only reminds you of the lines for `.gitignore`.

**How many attempts?** It depends on the route: `tiny` — 2, `feature`/`design` — 3,
`app`/`risky` — 4–5. The values live in `core/routing.py`; `config.json → max_attempts`
sets the default when no route is selected. After exhaustion the task is marked failed,
artifacts and reports are preserved.

**What if a linter or test runner is not installed?** The stage is marked skipped, not failed.
If the tool exists but crashes (no docker daemon, command not found), this is `infra_error`:
the task is blocked and the user makes the decision.

**How do I exclude my own folder?** `/sema policy add private/` — a path relative to the project
root. For one task: `/sema policy add private/ --task <id>`. Then
`/sema policy sync` to update hooks. Absolute paths and `..` are rejected.

**Can several workers run at the same time?** No: code writing is always
sequential. Only read-only steps run in parallel — analysis, linter, tests, review,
security; for this you need to fix the `parallel` mode and a split plan.

**Why doesn't the mentor create files itself?** This is a role boundary: the mentor drives
the task, workers write. A request to "create/modify a file" — even a document or prompt file —
is formatted by SEMA as a task and passed to a worker. `write`/`edit` being denied for the mentor is
not a permissions error and not a reason to ask for access: it must delegate. If only text in chat
is needed, no file is created.

**How do I add a custom workflow?** `/sema workflow set --name "Name" --text "analysis -> code -> linter -> tests -> review"`.
Any separators are accepted; system steps and missing subagents are created automatically.
IDs `default`, `tiny`, `feature`, `design`, `app`, `risky` are reserved for routes.
