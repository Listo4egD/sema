"""Хост WorkBuddy AI: адаптеры, политика, хуки и субагенты воркфлоу."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class WorkBuddyHostTest(SemaCLITestCase):
    def app(self) -> Path:
        app = self.tmp / "app"
        app.mkdir(exist_ok=True)
        return app

    def test_install_creates_workbuddy_skill_and_agents(self) -> None:
        app = self.app()
        out = self.cli("install", app, expect=0)
        self.assertIn("WorkBuddy AI", out.stdout)

        skill = app / ".workbuddy-ai" / "skills" / "sema" / "SKILL.md"
        self.assertTrue(skill.exists())
        text = skill.read_text(encoding="utf-8")
        self.assertIn("name: sema", text)
        self.assertNotIn("{{SEMA_HELP}}", text)
        self.assertNotIn("{{SEMA_OFFLINE}}", text)
        self.assertIn("SEMA — самообучающаяся мультиагентная система", text)
        self.assertIn("Agent", text)
        self.assertIn("sema-worker", text)
        self.assertIn("делегируй", text)

        worker = (app / ".workbuddy-ai" / "agents" / "sema-worker.md").read_text(
            encoding="utf-8"
        )
        header = worker.split("---", 2)[1]
        self.assertIn("name: sema-worker", header)
        self.assertIn("Write", header)
        self.assertIn("Edit", header)
        self.assertIn("maxTurns: 80", header)

        auditor = (app / ".workbuddy-ai" / "agents" / "sema-auditor.md").read_text(
            encoding="utf-8"
        )
        auditor_header = auditor.split("---", 2)[1]
        self.assertIn("name: sema-auditor", auditor_header)
        self.assertNotIn("Write", auditor_header)
        self.assertNotIn("Edit", auditor_header)
        self.assertIn("maxTurns: 60", auditor_header)

    def test_host_protocols_share_registry_task_and_audit_fail(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        paths = [
            app / ".claude" / "commands" / "sema.md",
            app / ".opencode" / "agents" / "sema-mentor.md",
            app / ".workbuddy-ai" / "skills" / "sema" / "SKILL.md",
        ]
        for path in paths:
            text = path.read_text(encoding="utf-8")
            self.assertIn("registry match", text)
            self.assertIn("--task <ид>", text)
            self.assertIn("При `fail`", text)
            self.assertIn("`adapter ...`", text)
            self.assertIn("adapter command add|replace", text)
            self.assertIn("adapter deny add", text)
            self.assertIn("adapter image set", text)

    def test_install_syncs_workbuddy_policy_and_hook(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        settings_path = app / ".workbuddy-ai" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))

        deny = settings["permissions"]["deny"]
        self.assertTrue(any(rule.startswith("Read(") for rule in deny))
        self.assertTrue(any(rule.startswith("Edit(") for rule in deny))
        self.assertTrue(any(rule.startswith("Write(") for rule in deny))
        self.assertTrue(any(".env" in rule for rule in deny))

        pre = settings["hooks"]["PreToolUse"]
        commands = [
            hook.get("command", "")
            for item in pre
            for hook in (item.get("hooks") or [])
        ]
        self.assertTrue(any("guard.py" in command for command in commands))
        self.assertTrue(any("--host workbuddy" in command for command in commands))
        matchers = " ".join(str(item.get("matcher", "")) for item in pre)
        self.assertIn("PowerShell", matchers)
        self.assertIn("Read", matchers)

        # Путь к guard.py абсолютный: WorkBuddy запускает хук не из корня проекта.
        guard = (app / ".agents" / "sema" / "core" / "hooks" / "guard.py").resolve()
        hook_command = next(c for c in commands if "guard.py" in c)
        self.assertIn(str(guard), hook_command)
        self.assertNotIn("python .agents/sema", hook_command)

    def test_sync_rewrites_relative_hook_to_absolute(self) -> None:
        settings_path = self.tmp / ".workbuddy-ai" / "settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Read|Edit",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "python .agents/sema/core/hooks/guard.py --host workbuddy",
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        self.cli("policy", "sync", expect=0)

        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        items = settings["hooks"]["PreToolUse"]
        self.assertEqual(len(items), 1)
        command = items[0]["hooks"][0]["command"]
        guard = (self.root / "core" / "hooks" / "guard.py").resolve()
        self.assertIn(str(guard), command)
        self.assertIn("--host workbuddy", command)
        self.assertNotIn("python .agents/sema", command)
        self.assertIn("PowerShell", items[0]["matcher"])

    def test_hook_command_works_from_foreign_cwd(self) -> None:
        """Хост запускает хук из своего каталога — команда всё равно работает."""
        app = self.app()
        self.cli("install", app, expect=0)
        settings = json.loads(
            (app / ".workbuddy-ai" / "settings.json").read_text(encoding="utf-8")
        )
        command = next(
            hook.get("command", "")
            for item in settings["hooks"]["PreToolUse"]
            for hook in (item.get("hooks") or [])
            if "guard.py" in str(hook.get("command", ""))
        )
        foreign = self.tmp / "host-install-dir"
        foreign.mkdir()

        blocked = subprocess.run(
            command,
            shell=True,
            cwd=str(foreign),
            input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": ".env"}}),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(blocked.returncode, 2, blocked.stderr)
        self.assertIn("SEMA:", blocked.stderr)

        allowed = subprocess.run(
            command,
            shell=True,
            cwd=str(foreign),
            input=json.dumps(
                {"tool_name": "Read", "tool_input": {"file_path": "src/main.py"}}
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_workbuddy_settings_preserved_and_backed_up(self) -> None:
        app = self.app()
        settings_path = app / ".workbuddy-ai" / "settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text(
            json.dumps({"theme": "dark", "permissions": {"allow": ["Read"]}}),
            encoding="utf-8",
        )

        self.cli("install", app, expect=0)

        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertEqual(settings["theme"], "dark")
        self.assertIn("Read", settings["permissions"]["allow"])
        self.assertTrue(settings["permissions"]["deny"])
        backups = list((app / ".agents" / "sema" / "backups").rglob("*"))
        self.assertTrue(any(path.name == "settings.json" for path in backups))

    def test_invalid_workbuddy_settings_aborts_install(self) -> None:
        app = self.app()
        settings_path = app / ".workbuddy-ai" / "settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text("{ это не json", encoding="utf-8")

        result = self.cli("install", app, expect=None)

        self.assertEqual(result.returncode, 5)
        self.assertIn("Исправьте файл", result.stderr)
        self.assertEqual(settings_path.read_text(encoding="utf-8"), "{ это не json")
        self.assertFalse((app / ".agents" / "sema").exists())

    def test_policy_sync_updates_workbuddy_settings(self) -> None:
        settings_path = self.tmp / ".workbuddy-ai" / "settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text("{}", encoding="utf-8")

        out = self.cli("policy", "sync", expect=0)

        self.assertIn("WorkBuddy AI", out.stdout)
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertTrue(settings["permissions"]["deny"])
        self.assertTrue(settings["hooks"]["PreToolUse"])

    def test_doctor_reports_workbuddy_hook(self) -> None:
        self.cli("policy", "sync", expect=0)
        out = self.cli("doctor", expect=0).stdout
        self.assertIn("WorkBuddy True", out)

    def test_custom_workflow_generates_workbuddy_agents(self) -> None:
        self.cli(
            "workflow",
            "set",
            "--name",
            "Быстрый",
            "--id",
            "fast",
            "--text",
            "анализ -> правка кода -> миграция данных",
        )
        reviewer = self.tmp / ".workbuddy-ai" / "agents" / "sema-analiz.md"
        self.assertTrue(reviewer.exists())
        header = reviewer.read_text(encoding="utf-8").split("---", 2)[1]
        self.assertIn("name: sema-analiz", header)
        self.assertNotIn("Write", header)
        self.assertIn("maxTurns: 60", header)

        worker = (
            self.tmp / ".workbuddy-ai" / "agents" / "sema-migracija-dannyh.md"
        )
        self.assertTrue(worker.exists())
        worker_header = worker.read_text(encoding="utf-8").split("---", 2)[1]
        self.assertIn("Write", worker_header)
        self.assertIn("Edit", worker_header)
        self.assertIn("maxTurns: 80", worker_header)

    def test_guard_blocks_workbuddy_tool_payload(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        guard = self.root / "core" / "hooks" / "guard.py"
        env = dict(os.environ)
        env["SEMA_ROOT"] = str(self.root)
        env["PYTHONIOENCODING"] = "utf-8"

        blocked = subprocess.run(
            [sys.executable, str(guard), "--host", "workbuddy"],
            input=json.dumps(
                {"tool_name": "Read", "tool_input": {"file_path": ".env"}}
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=str(app),
        )
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("SEMA:", blocked.stderr)

        allowed = subprocess.run(
            [sys.executable, str(guard), "--host", "workbuddy"],
            input=json.dumps(
                {"tool_name": "Read", "tool_input": {"file_path": "src/main.py"}}
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=str(app),
        )
        self.assertEqual(allowed.returncode, 0)

        shell_blocked = subprocess.run(
            [sys.executable, str(guard), "--host", "workbuddy"],
            input=json.dumps(
                {
                    "tool_name": "PowerShell",
                    "tool_input": {"command": "Get-Content .env"},
                }
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=str(app),
        )
        self.assertEqual(shell_blocked.returncode, 2)


if __name__ == "__main__":
    import unittest

    unittest.main()
