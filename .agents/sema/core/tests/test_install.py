"""Установка системы в проект: адаптеры, политика, безопасная переустановка."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class InstallTest(SemaCLITestCase):
    def app(self) -> Path:
        app = self.tmp / "app"
        app.mkdir()
        (app / "main.py").write_text("print(1)\n", encoding="utf-8")
        return app

    def test_install_creates_system_and_hosts(self) -> None:
        app = self.app()
        out = self.cli("install", app, expect=0)
        self.assertIn("Установлено", out.stdout)
        self.assertIn("/sema init", out.stdout)
        self.assertNotIn("core/cli.py", out.stdout)

        installed = app / ".agents" / "sema"
        self.assertTrue((installed / "core" / "cli.py").exists())
        self.assertTrue((installed / "policy" / "defaults.json").exists())
        self.assertTrue((installed / ".gitignore").exists())
        self.assertTrue((app / ".opencode" / "agents" / "sema-mentor.md").exists())
        self.assertTrue(
            (app / ".opencode" / "plugins" / "sema-policy" / "index.ts").exists()
        )
        self.assertTrue((app / ".claude" / "agents" / "sema-worker.md").exists())

        settings = json.loads(
            (app / ".claude" / "settings.json").read_text(encoding="utf-8")
        )
        deny = settings["permissions"]["deny"]
        self.assertTrue(any(rule.startswith("Read(") for rule in deny))
        commands = [
            hook.get("command", "")
            for item in settings["hooks"]["PreToolUse"]
            for hook in (item.get("hooks") or [])
        ]
        self.assertTrue(any("guard.py" in command for command in commands))

    def test_install_renders_policy_rules_into_agents(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        text = (app / ".opencode" / "agents" / "sema-worker.md").read_text(encoding="utf-8")
        self.assertNotIn("{{SEMA_POLICY_RULES}}", text)
        self.assertIn('"*.env"', text)
        self.assertIn("external_directory", text)

    def test_install_adds_skills_and_embeds_help_without_python(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        for relative in (
            ".opencode/skills/sema/SKILL.md",
            ".claude/skills/sema/SKILL.md",
        ):
            path = app / relative
            self.assertTrue(path.exists(), relative)
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("{{SEMA_HELP}}", text)
            self.assertNotIn("{{SEMA_OFFLINE}}", text)
            self.assertIn("SEMA — самообучающаяся мультиагентная система", text)
            self.assertIn("policy sync", text)

        for relative in (
            ".opencode/agents/sema-mentor.md",
            ".claude/commands/sema.md",
        ):
            text = (app / relative).read_text(encoding="utf-8")
            self.assertNotIn("{{SEMA_HELP}}", text)
            self.assertNotIn("{{SEMA_OFFLINE}}", text)
            self.assertIn("Справка по командам", text)
            self.assertIn("SEMA — самообучающаяся мультиагентная система", text)

        short = (app / ".opencode" / "commands" / "sema.md").read_text(encoding="utf-8")
        self.assertNotIn("{{SEMA_HELP}}", short)
        self.assertIn("Справка по командам", short)
        self.assertIn("Python для этого не запускай", short)

    def test_install_creates_own_git_inside_parent_repo(self) -> None:
        if not shutil.which("git"):
            self.skipTest("git не установлен")
        app = self.app()
        subprocess.run(
            ["git", "init"], cwd=app, check=True, capture_output=True, text=True
        )
        self.cli("install", app, expect=0)
        own_git = app / ".agents" / "sema" / ".git"
        self.assertTrue(own_git.exists())
        top = subprocess.run(
            ["git", "-C", str(own_git.parent), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            Path(top.stdout.strip()).resolve(), own_git.parent.resolve()
        )

    def test_second_install_requires_force(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        result = self.cli("install", app, expect=None)
        self.assertEqual(result.returncode, 5)
        self.assertIn("--force", result.stderr)

    def test_force_keeps_tasks_workflows_and_policy(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        installed = app / ".agents" / "sema"
        run = installed / "runs" / "2026-10-29-test"
        run.mkdir(parents=True)
        (run / "state.json").write_text('{"stage": "plan"}', encoding="utf-8")
        (installed / "workflows").mkdir()
        (installed / "workflows" / "fast.json").write_text("{}", encoding="utf-8")
        project_policy = installed / "policy" / "project.json"
        project_policy.write_text('{"custom": ["private"]}', encoding="utf-8")

        out = self.cli("install", app, "--force", expect=0)
        self.assertIn("Сохранено", out.stdout)
        self.assertIn("runs", out.stdout)
        self.assertTrue((run / "state.json").exists())
        self.assertTrue((installed / "workflows" / "fast.json").exists())
        data = json.loads(project_policy.read_text(encoding="utf-8"))
        self.assertEqual(data["custom"], ["private"])
        self.assertTrue((installed / "backups").exists())

    def test_install_does_not_touch_project_gitignore(self) -> None:
        app = self.app()
        gitignore = app / ".gitignore"
        gitignore.write_text("build/\n", encoding="utf-8")
        out = self.cli("install", app, expect=0)
        self.assertEqual(gitignore.read_text(encoding="utf-8"), "build/\n")
        self.assertIn(".agents/sema/", out.stdout)


if __name__ == "__main__":
    import unittest

    unittest.main()
