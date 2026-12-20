# SEMA — Architecture

[English](ARCHITECTURE.md) · [Русский](ARCHITECTURE.ru.md)

## Principles

1. **Separation of decisions and execution.** The LLM decides what to do; the core deterministically
   records state, runs checks and writes artifacts.
2. **State on disk.** Only the core writes `state.json` and `plan.md`. An interrupted session
   continues from the same place.
3. **Sterile context.** The worker, tester, auditor and librarian run as subagents
   with clean context and receive only paths to the files they need.
4. **Deterministic selection.** The mentor does not read the whole library: first `expertise/index.md`,
   then 1–3 files by domain, stack and tags.
5. **Isolated history.** Everything the system does is versioned in its own git.

## Directory map

```
.agents/sema/
├── core/            core (Python stdlib): cli, state, workflow, workflow_defs,
│                    policy, plugins, project_adapter, parallel, expertise, registry,
│                    toolchain, snapshots, reports, install, analyze + hooks/ + tests/
├── plugins/         technology adapters: detection, analysis and check commands
├── project/         generated project adapter: adapter.json (deterministic checks)
├── expertise/       knowledge library: index.md + programming/ testing/ design/
├── agents/          registry.json + profiles/*.md
├── workflows/       custom workflows + active.json
├── policy/          defaults.json (hard exclusions) + project.json (custom)
├── adapters/        agents, commands and policy hook plugin for OpenCode 2, Claude Code and WorkBuddy AI
├── runs/<id>/       task artifacts
├── docs/            this documentation
├── config.json      limits and timeouts
└── sema / sema.cmd  launchers
```

The core has no technology branches: stack names, manifests, linters and test
commands live in `plugins/`. `plugins/languages.py` only extends file-extension
statistics and is not a project adapter (`ADAPTER = False`).

## Routing and workflows

The route is selected deterministically (`core/routing.py`) from the task text and stack:
keywords and risk signals, without a model call. This saves tokens and prevents the
mentor from "inventing" steps. The set of routes is fixed (`core/workflow_defs.py → PRESET_SPECS`):

| Route | Signals | Additional steps | Budget |
|---|---|---|---|
| `tiny` | small local edit | `linter` | 2 attempts, 40 lines |
| `feature` | default, regular enhancement | `linter`, `test_writer`, `test_runner` | 3 attempts, 80 lines |
| `design` | UI/UX, interface, mockup | `design`, `design_review` | 3 attempts, 80 lines |
| `app` | new project, multiple layers | `architect`, `design_review` | 4 attempts, 120 lines |
| `risky` | access, payments, secrets, migrations | `security_design`, `architect`, `design_review`, `security_review` | 5 attempts, 120 lines |

Risk cannot be lowered: a fired `risky` signal fixes the route, and changing
the workflow to a variant without a security step is rejected. IDs `default`, `tiny`,
`feature`, `design`, `app`, `risky` are reserved for system routes.
An unknown task → `feature`. Documentation is recognized before UI/APP:
`документац`, `docs/`, `README`, `changelog` do not escalate the route, but an explicit
UI action and risk keep priority. `new --auto` uses the route, `new --workflow` —
an explicit workflow; the flags are mutually exclusive. A regular `new` takes the active workflow.

Task steps are described by a workflow, not by a hardcoded list in the code. The built-in
`default` repeats the classic linear cycle:

| Step | Type | Who acts | Result |
|---|---|---|---|
| `intake` | orchestrator | mentor + user | flags: tests, design, stack, sandbox |
| `criteria` | orchestrator | mentor + user | `acceptance.md` + hash (freeze) |
| `worker` | worker | worker subagent | changes in the target project |
| `linter` | check | core | `reports/lint-N.md`, pass/fail/infra/skipped |
| `test_writer` | worker | tester subagent | tests by criteria |
| `test_runner` | check | core | `reports/tests-N.md` |
| `report` | orchestrator | mentor + user | decision: accept / rework |
| `audit` | review | auditor subagent | `reports/audit.md` + verdict |
| `knowledge` | orchestrator | librarian subagent | rules in `expertise/` |
| `done` | orchestrator | — | task summary |

Design steps are read-only. The mentor saves their result through
`report add --section design|design-review|architecture|threat-model|security-review`;
files live in `runs/<id>/reports/` and are injected into the implementer's context on `slice`.

The user can create a custom workflow in one line in any format:

```
workflow set --name "Strict" --text "analysis -> code edit -> linter -> tests -> review -> security"
```

Separators are `->`, `→`, comma, semicolon or newline. The core recognizes step
types by words (analysis, review, linter, tests, security, documentation), **adds system steps
itself**: `intake/criteria` at the start and `report/audit/knowledge/done` at the end,
and generates missing subagents.

A task receives a **snapshot** of the workflow when created (`state.json → workflow`), so
changing the active workflow does not break running tasks. Changing a task workflow is
allowed only before the first working step; forced with `workflow apply <id> <name> --force`
and a warning.

Transitions are computed from the step list: the current or the next step is allowed
(`workflow_defs.next_step`). An invalid transition is an error. A linter or test failure
leaves the stage in place and requires `retry` with a patch. Writing an audit without
`--verdict ok|fail` is rejected: there is no silent audit without a verdict. A failed audit
(`--verdict fail`) is recorded and immediately opens the next attempt via `retry`, using the
audit report as the error patch; when attempts are exhausted the task becomes `failed`.
`workflow.validate` requires the system phases `intake`, `criteria`, `report`, `audit` and
`knowledge`, so a custom workflow cannot drop audit or learning. `infra_error` moves the task
to `blocked`. `doctor` lists active tasks that have not been started (`intake`, attempt 0).

## Parallel mode (v1)

Before the first working step, the mentor asks: sequential (default) or
parallel. The decision is recorded in `state.json → execution`:

```json
{"mode": "parallel", "decided": true, "plan": {"path": "runs/<id>/parallel-plan.md", "stages": [...]}}
```

- **Only read-only steps** may run in parallel: analysis, linter, tests, review, security.
- Code writing is always sequential: two workers never edit the project at the same time.
- The plan is provided by a human: `parallel plan <id> --file -` (at least 2 items).
- Without a plan, the core forces `sequential` and reports the reason.
- `parallel ready <id>` shows what the host can start simultaneously.

## Exclusion policy

`policy/defaults.json` — the hard list of secrets: `.env`, keys and certificates,
SSH/GPG, cloud configs, package manager tokens, `appsettings*.json`,
`google-services.json`, `terraform.tfvars`, `.git/config`, database files, etc.
Only safe examples (`*.env.example`, `*.pub`) are allowed.

Technology-specific exclusions (for example export presets of a game engine) are
declared by plugins (`POLICY_DENY`) and land in the generated project adapter.
The core adds them to the defaults; `defaults.json` keeps only universal secrets.

Effective policy = `defaults.json` ∪ plugin/adapter patterns ∪ `policy/project.json`
∪ `runs/<id>/policy.json`.
All paths are treated relative to the **project root**; escaping above the root is forbidden.
Task exclusions are set relative to `--target` and cannot escape the root.

Checks work at three levels:

1. **core** — `policy.is_denied` in analysis, snapshots, context slices;
2. **OpenCode** — `read`/`edit` rules + the `.opencode/plugins/sema-policy` plugin;
3. **Claude Code** — `settings.json` deny rules + a `PreToolUse` hook;
4. **WorkBuddy AI** — `Read/Edit/Write` deny rules and a `PreToolUse` hook in
   `.workbuddy-ai/settings.json`.

## Data

**`runs/<id>/task.json`** — immutable input: title, domain, stack, target, flags.

**`runs/<id>/state.json`** — machine-readable state:

```json
{
  "id": "2026-10-29-api-orders",
  "stage": "worker",
  "status": "active",
  "attempt": 2,
  "max_attempts": 3,
  "flags": {"tests": true, "design": "none", "sandbox": "auto"},
  "workflow": {"id": "default", "title": "Standard", "steps": [...]},
  "execution": {"mode": "sequential", "decided": true, "plan": null},
  "agent": "php-backend",
  "acceptance_hash": "sha256:…",
  "history": [{"ts": "…", "stage": "linter", "status": "fail", "note": "…"}]
}
```

**`runs/<id>/plan.md`** — human-readable representation: stage checklist, notes, history,
next action. Regenerated on every state change.

**`runs/<id>/acceptance.md`** — acceptance criteria. After `criteria freeze` the hash is fixed:
criteria cannot be changed retroactively.

**`expertise/index.md`** — library map: `id | domain | stack | tags | file | about`.
Each expertise file has two sections: `## 👍 Practices` and `## 👎 Anti-patterns`.
A rule carries provenance: `` `← <task id>, <date>, weight N` ``. A repeated lesson increases its weight.

An expertise file has a ceiling (`expertise_max_rules`, `expertise_max_bytes`). The ceiling
does not break learning: on merge the core evicts the least valuable rules — first non-seed,
then lower weight, then oldest — and appends them to `expertise/.archive/<file>`.
The archive is not indexed and does not enter context, but stays in the system repository.
`knowledge check` warns at 90% fill, `knowledge compact --target <file>`
compacts the file in advance or manually.

**`agents/registry.json`** — worker profiles: domain, stack, tags, prompt path, statistics.
Matching is deterministic by domain/stack/tags. The mentor checks the registry before every
task and when the nature of work changes; on a miss it creates a new profile after
confirmation instead of reusing an unsuitable one. When entering a working step, the core
remembers the profile in `state.json` (`agent`): an explicit step agent, otherwise the result
of matching by domain and stack. The mentor can pin the choice explicitly:
`registry match ... --task <id>`. `finish` updates this profile's statistics
(`runs`, `success`, `fail`), so the registry shows the real worker load.
A domain is a class of work (`programming`, `testing`, `design`, `project`), a stack is
a specific technology (`godot`, `gdscript`, `python`). A profile from an adjacent domain
participates in matching only if the stack or tag matches: a narrow domain label
does not hide a specialized worker from a profile task.
Profiles of writing and architecture
roles must contain a "Secure development" section; read-only roles — reading boundaries
and finding criteria. A profile may strengthen stack rules, but not weaken them.

## Snapshots and git

- `snapshot` copies target project files to `runs/<id>/snapshots/attempt-N/`
  (excluding `.git`, `.agents`, `node_modules`, `vendor`, and anything forbidden by policy)
  and commits to the system repository.
- `rollback` restores files from the manifest; `--clean` deletes extra files.
- `fork` creates a new task from the snapshot of the specified attempt.
- The user's project git is never touched.

## Sandbox and checks

The core (`core/toolchain.py`) is a universal runner: it starts processes, applies
timeouts and sandbox mode, and classifies `pass/fail/infra/skipped`. It does not know
stacks or tools.

Check commands come from two layers:

1. **Generated project adapter** — `<SEMA_ROOT>/project/adapter.json`. It records the
   target, the primary stack, every project component, deterministic `lint`/`test`
   commands, the sandbox image and policy exclusions. The adapter carries provenance
   (core version, schema and source digest, plugin versions and digests, catalog
   fingerprint), so a core update also marks the adapter stale.
2. **Plugin catalog in memory** — `plugins/<id>.py` is the fallback when the adapter is
   absent, belongs to another target or is stale. It is also the source used by
   `init --apply` and `adapter refresh` to materialize the adapter.

A plugin declares its own markers, manifests, linters, tests and tools. Current
catalog: PHP, Go, JS/TS, Python, Rust, Java/Kotlin and Godot. A plugin without a
matching tool reports no command instead of inventing a check.

The adapter is refreshed by `init --apply`, by reinstall (`install --force`) and by
`adapter refresh`. `adapter show` prints components, effective check counts and
state; `adapter validate` fails when the adapter is missing, stale, or findings
cannot be applied. The runtime treats a stale adapter as absent and falls back
to the catalog, so checks keep working after an update until the adapter is
regenerated.

### Agent findings

The generated part of the adapter is rebuilt from plugins. Project specifics
that an agent (or user) discovers during `init`/analysis and plugins cannot infer
are stored in the adapter's `findings` block. Refresh (`init --apply`,
`install --force`, `adapter refresh`) regenerates plugin-derived data but keeps
`findings`. The core applies findings deterministically at build time, so runtime
checks execute only recorded commands and never call an LLM.

- `adapter command add|replace|clear --kind lint|test [--stack <stack>]
  [--component <root>] --file -` records commands from JSON (an array, a single
  object, or `{"commands": [...]}`). `add` appends to the plugin commands,
  `replace` replaces them for that component/kind, `clear` removes the override.
  A command requires a non-empty `argv` list (no shell); optional fields are
  `name`, `cwd` (relative to the project root, default component root),
  `timeout`, `raw_log`, `fail_if_output`, `infra_markers`, `fail_markers` and
  `env`. Unknown fields, paths outside the project, and commands touching
  policy-excluded paths are rejected. SEMA core self-tests are still appended to
  the test step after findings.
- `adapter deny add|clear [--file - | --text <paths>]` adds or clears extra
  adapter policy exclusions; they are additive to defaults and plugin denies.
  Run `policy sync` to update host hooks.
- `adapter image set --stack <stack> --value <image>` / `adapter image clear
  [--stack <stack>]` stores sandbox image overrides for detected stacks.
- `adapter clear` drops all findings while keeping the generated adapter.

Commands are normalized once (absolute `cwd`, typed fields) and then executed by
the universal runner; command `env` is passed both to subprocesses and to Docker
containers via `-e`. Findings do not affect provenance: a stale catalog, plugin or
core source still invalidates the adapter until refreshed.

Components that share one stack stay separate adapter components with their own
roots and default `cwd`. At runtime `toolchain.commands` aggregates `lint`/`test`
commands across all components of the requested stack in adapter order; when stack
detection is empty it uses the adapter's primary stack. The plugin-catalog fallback
aggregates the same way over all `locate` roots, so checks keep covering every
component even without a fresh adapter.

Mode `auto`: docker if the daemon is running and the adapter/plugin provides an image
for the stack; otherwise `subprocess` with a timeout. An image configured in
`config.json → sandbox.images` still overrides the plugin value. A tool launch error
is classified as `infra`, not as a code failure. Commands do not read paths forbidden
by policy (for example, a per-file syntax check skips secrets).

## Installation guarantees

`install` writes only to `<project>/.agents/sema` and to the host files listed above.
Project sources, the project `.git` and `.gitignore` are not modified.

- A new version is assembled in a temporary directory and replaces the old one only after
  successful copying; on error the previous system remains.
- Before dismantling the old directory, the installer verifies that all preserved files are readable.
  If not (for example, files were created by another user), installation is cancelled
  and the project is unchanged — with a list of inaccessible paths.
- Before updating an existing installation, the installer creates a local full backup
  archive in `backups/updates/update-<time>.zip` (working tree and `.git`, excluding
  previous `backups/` and caches). If the backup cannot be created, the update is
  cancelled and the project is unchanged.
- Rollback returns preserved paths by renaming, so it also works for
  read-only files and `.git` objects.
- `--force` preserves `runs/`, `workflows/`, `policy/project.json`, `expertise/`,
  `agents/registry.json`, `config.json`, `project/` (including the generated adapter),
  `backups/`, as well as user files inside `.agents/sema` that are not part of the distribution.
  Profiles absent from the fresh distribution are preserved; system profiles are updated, their
  previous version goes to `backups/<time>/profiles/`. After the files are in place the installed
  copy regenerates `project/adapter.json` from the fresh plugin catalog; the live adapter is
  therefore refreshed by reinstall without touching task data.
- Overwritten host files are copied to `.agents/sema/backups/<time>/hosts/`.
- Invalid `.claude/settings.json`, symbolic links in `.agents`, overlapping source and
  destination, and installation into a drive root are rejected.
- `git_commit` works only when the system has its own `.git` and never
  commits to the parent project repository.

## Host integration

`.agents/sema/adapters/` is the source of truth. `install` copies:

- OpenCode 2: `.opencode/agents/sema-{mentor,worker,tester,auditor,librarian}.md`,
  `.opencode/commands/sema.md`, `.opencode/skills/sema/SKILL.md`,
  the `.opencode/plugins/sema-policy/` plugin. OpenCode submits the expanded command template
  as the visible user message, so `/sema` only forwards `/sema $ARGUMENTS`; the mentor protocol
  and help live in `sema-mentor.md` and the skill;
- Claude Code: `.claude/agents/sema-{worker,tester,auditor,librarian}.md`,
  `.claude/commands/sema.md` (the mentor protocol lives in the command, because the main session is primary),
  `.claude/skills/sema/SKILL.md`;
- WorkBuddy AI: `.workbuddy-ai/agents/sema-{worker,tester,auditor,librarian}.md`,
  `.workbuddy-ai/skills/sema/SKILL.md` (the mentor protocol lives in the skill — it is the
  `/sema` entry point), `.workbuddy-ai/settings.json` with deny rules and a `PreToolUse` hook.
  The mentor launches subagents through the `Agent` tool: a native `sema-*` agent type when
  available, otherwise `general-purpose` following the role file in `.workbuddy-ai/agents/`.

Permissions are set in the adapters: the mentor and auditor cannot edit files, the worker and tester
write, and only the core runs linters and tests. The mentor does not bypass the ban through
shell: any write goes through a task and a worker, even for documents and prompts.
`write`/`edit` being denied for the mentor is an expected role boundary, not a permissions error.
Agent templates are filled with
policy rules (`{{SEMA_POLICY_RULES}}`), and the agents and skills (plus the Claude Code
command) receive static help (`{{SEMA_HELP}}`) and a Python boundary reminder
(`{{SEMA_OFFLINE}}`). Therefore the host prints help and the system description itself,
without starting the CLI.

Mentor protocols route `adapter ...` to the corresponding core subcommand and instruct
the mentor to persist project check commands, exclusions and sandbox images discovered
outside plugins with `adapter command|deny|image` (`--file -`) instead of running checks
by hand.

The user works only through `/sema` or plain text. CLI and Python are
an internal layer: they are called by the mentor and subagents, not by the user.

Rules in the config are only a declaration. The real blocking:

- **OpenCode 2** — the `.opencode/plugins/sema-policy/` plugin on `permission.hook("evaluate")`
  sets `effect: deny` with a reason, and `tool.hook("execute.before")` additionally
  prevents the tool from running (read/write/edit/patch/grep/glob/list/shell,
  external_directory); both call `core/hooks/guard.py`. For OpenCode 1 a compatible
  `tool.execute.before` remains;
- **Claude Code** — `settings.json` receives `Read/Edit` deny rules and a
  `PreToolUse` hook; on a ban the hook writes the reason to stderr and exits with code 2;
- **WorkBuddy AI** — `.workbuddy-ai/settings.json` receives `Read/Edit/Write` deny rules and a
  `PreToolUse` hook (`Read|Edit|Write|…|Bash|PowerShell`); the mentor is additionally bound
  by the skill protocol: it does not call `Write`/`Edit` for project files and delegates to a worker.

Host configs are updated with a backup in `backups/<time>/`; foreign settings
are preserved. `policy sync` rewrites rules and hooks at any time. The hook command uses an
absolute path to `guard.py`: the host may run it from its own directory rather than from the
project root, and a relative path would make Python exit with code 2 (treated as a ban).
`policy sync` also rewrites an already written stale hook (relative path or old matcher).

## Extension

- **New domain/stack:** `init` creates a file in `expertise/` based on the project; manually — add a
  file and a row to `index.md`.
- **Project profile:** `init` analyzes the project deterministically (without an LLM) and creates
  `expertise/project.md`, `expertise/testing/<stack>.md` and, if the stack file is missing,
  `expertise/programming/<stack>.md`. The `project` domain is always added to the context slice.
- **New linter/test/technology:** add a plugin module in `plugins/` implementing the contract
  documented in `core/plugins.py` and refresh the project adapter (`init --apply`,
  `install --force`, `adapter refresh`). Tool availability is checked by the plugin at
  command assembly time; the core only runs the recorded commands.
- **New workflow:** `workflow set --name "<name>" --file -`; the core generates missing
  subagents and saves a snapshot in each new task.
- **New step type:** add `kind`/`phase` in `core/workflow_defs.py` and handling in
  `state.next_action`, `workflow.validate`.
- **New exclusion:** `policy add <path>` (project) or `policy add <path> --task <id>`;
  then `policy sync` to update host hooks.
- **New agent profile:** `registry add` or through the mentor subagent.
- **Different model:** nothing needs to change — the model is set in the host configuration.

## v1 limitations

- Parallelism only for read-only steps; code writing is always sequential.
- No automatic screenshot testing (`manual` mode: the user attaches a screenshot;
  `auto` is reserved).
- Docker mode works when the daemon is available; images come from plugins/adapter and
  can still be overridden in `config.json → sandbox.images`.
- The policy checks paths and commands; it does not analyze file contents for secrets.
