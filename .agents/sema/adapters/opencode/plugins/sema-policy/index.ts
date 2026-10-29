import { spawnSync } from "node:child_process"
import { existsSync } from "node:fs"
import { join } from "node:path"

// SEMA: единая политика исключений. Правила в конфиге агентов — только подсказка,
// этот хук реально блокирует чтение и изменение запрещённых путей.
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
])

const PYTHONS = process.env.SEMA_PYTHON
  ? [process.env.SEMA_PYTHON]
  : ["python", "python3", "py"]

export const SemaPolicyPlugin = async (ctx: any) => {
  const root = String(ctx?.worktree || ctx?.directory || process.cwd())
  const guard = join(root, ".agents", "sema", "core", "hooks", "guard.py")

  const enforce = (tool: string, args: any, fallbackPath?: string) => {
    if (!existsSync(guard)) return
    const payload = {
      tool,
      args: args || {},
      path: fallbackPath,
      cwd: root,
    }
    for (const python of PYTHONS) {
      const proc = spawnSync(python, [guard, "--host", "opencode"], {
        input: JSON.stringify(payload),
        encoding: "utf-8",
        env: { ...process.env, SEMA_ROOT: join(root, ".agents", "sema") },
        cwd: root,
      })
      if (proc.error && (proc.error as any).code === "ENOENT") continue
      if (proc.status === 2) {
        throw new Error(proc.stderr?.trim() || "SEMA: путь запрещён политикой")
      }
      return
    }
  }

  return {
    "tool.execute.before": async (input: any, output: any) => {
      const tool = String(input?.tool || "").toLowerCase()
      if (!TOOLS.has(tool)) return
      enforce(tool, output?.args || {})
    },
    // V2: решение по разрешению до выполнения инструмента.
    "permission.evaluate": async (input: any, output: any) => {
      const tool = String(input?.action || input?.tool || "").toLowerCase()
      const resource = input?.resource || input?.path
      if (!TOOLS.has(tool) && !resource) return
      enforce(tool, output?.args || {}, typeof resource === "string" ? resource : undefined)
    },
  }
}

export default SemaPolicyPlugin
