import { spawnSync } from "node:child_process"
import { existsSync } from "node:fs"
import { join } from "node:path"
import { Plugin } from "@opencode/plugin"

// SEMA: единая политика исключений. Правила в конфиге агентов — только декларация,
// этот плагин реально блокирует чтение и изменение запрещённых путей.
const SHELL_TOOLS = new Set(["bash", "shell", "powershell"])
const TOOLS = new Set([
  "read",
  "write",
  "edit",
  "multiedit",
  "patch",
  "grep",
  "glob",
  "list",
  "bash",
  "shell",
  "powershell",
  "external_directory",
])

const PYTHONS = process.env.SEMA_PYTHON
  ? [process.env.SEMA_PYTHON]
  : ["python", "python3", "py"]

function makeCheck(root: string) {
  const guard = join(root, ".agents", "sema", "core", "hooks", "guard.py")
  if (!existsSync(guard)) return null

  return (tool: string, input: any, resource?: string): string => {
    const payload: Record<string, any> = {
      tool,
      args: input || {},
      cwd: root,
    }
    if (typeof resource === "string") {
      payload[SHELL_TOOLS.has(tool) ? "command" : "path"] = resource
    }
    for (const python of PYTHONS) {
      const args =
        python === "py"
          ? ["-3", guard, "--host", "opencode"]
          : [guard, "--host", "opencode"]
      const proc = spawnSync(python, args, {
        input: JSON.stringify(payload),
        encoding: "utf-8",
        env: { ...process.env, SEMA_ROOT: join(root, ".agents", "sema") },
        cwd: root,
        // На Windows дочерний python иначе на миг открывает консольное окно.
        windowsHide: true,
      })
      if (proc.status === 2) {
        return String(proc.stderr || "").trim() || "SEMA: путь запрещён политикой"
      }
      if (proc.status === 0) return ""
      // Интерпретатор не найден или упал — пробуем следующий.
    }
    return ""
  }
}

export default {
  ...Plugin.define({
    id: "sema.policy",
    async setup(ctx: any) {
      const root = String(ctx?.location?.directory || ctx?.directory || process.cwd())
      const check = makeCheck(root)
      if (!check) return

      // Основная блокировка: решение по разрешению до выполнения инструмента.
      if (typeof ctx?.permission?.hook === "function") {
        await ctx.permission.hook("evaluate", (event: any) => {
          const tool = String(event?.action || "").toLowerCase()
          if (!TOOLS.has(tool)) return
          for (const resource of event.resources || []) {
            const reason = check(tool, {}, String(resource))
            if (reason) {
              event.effect = "deny"
              event.message = reason
              return
            }
          }
        })
      }

      // Страховка: тот же запрет до запуска инструмента.
      if (typeof ctx?.tool?.hook === "function") {
        await ctx.tool.hook("execute.before", (event: any) => {
          const tool = String(event?.tool || "").toLowerCase()
          if (!TOOLS.has(tool)) return
          const reason = check(tool, event?.input || {})
          if (reason) throw new Error(reason)
        })
      }
    },
  }),
  // Совместимость с OpenCode 1.
  async server() {
    const root = String(process.cwd())
    const check = makeCheck(root)
    if (!check) return {}
    return {
      "tool.execute.before": async (input: any, output: any) => {
        const tool = String(input?.tool || "").toLowerCase()
        if (!TOOLS.has(tool)) return
        const reason = check(tool, output?.args || {})
        if (reason) throw new Error(reason)
      },
    }
  },
}
