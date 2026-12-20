"""Установка системы в проект: адаптеры, политика, безопасная переустановка."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import install as install_mod  # noqa: E402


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
        self.assertIn("не изменяются", out.stdout)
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

    def test_worker_and_tester_can_edit_project_files(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        for name in ("sema-worker.md", "sema-tester.md"):
            text = (app / ".opencode" / "agents" / name).read_text(encoding="utf-8")
            header = text.split("---", 2)[1]
            self.assertIn("- action: edit", header, name)
            self.assertIn('resource: "*"', header, name)
            self.assertIn("effect: allow", header, name)

        auditor = (app / ".opencode" / "agents" / "sema-auditor.md").read_text(encoding="utf-8")
        self.assertIn("effect: deny", auditor.split("---", 2)[1])
        mentor = (app / ".opencode" / "agents" / "sema-mentor.md").read_text(encoding="utf-8")
        self.assertIn("effect: deny", mentor.split("---", 2)[1])

    def test_mentor_is_read_only_and_delegates_file_writes(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        mentor = (app / ".opencode" / "agents" / "sema-mentor.md").read_text(encoding="utf-8")
        header = mentor.split("---", 2)[1]
        edit_block = header.split("- action: edit", 1)[1].split("- action:", 1)[0]
        self.assertIn("effect: deny", edit_block)
        self.assertIn("## Запись файлов", mentor)
        self.assertIn("делегируй", mentor)
        self.assertIn("sema.cmd", mentor)

        for relative in (
            ".opencode/skills/sema/SKILL.md",
            ".claude/commands/sema.md",
        ):
            text = (app / relative).read_text(encoding="utf-8")
            self.assertIn("делегируй", text, relative)
            self.assertIn("Отказ", text, relative)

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
            self.assertIn("adapter ...", text)

        for relative in (
            ".opencode/agents/sema-mentor.md",
            ".claude/commands/sema.md",
        ):
            text = (app / relative).read_text(encoding="utf-8")
            self.assertNotIn("{{SEMA_HELP}}", text)
            self.assertNotIn("{{SEMA_OFFLINE}}", text)
            self.assertIn("Справка по командам", text)
            self.assertIn("SEMA — самообучающаяся мультиагентная система", text)
            self.assertIn("`adapter ...`", text)
            self.assertIn("adapter command add|replace", text)

        command = (app / ".opencode" / "commands" / "sema.md").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("{{SEMA_HELP}}", command)
        self.assertNotIn("{{SEMA_OFFLINE}}", command)
        self.assertIn("agent: sema-mentor", command)
        self.assertEqual(command.split("---", 2)[2].strip(), "/sema $ARGUMENTS")
        self.assertNotIn("Запрос SEMA", command)
        self.assertNotIn("Справка по командам", command)
        self.assertNotIn("Python", command)
        self.assertNotIn("write", command)

        mentor = (app / ".opencode" / "agents" / "sema-mentor.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("отбрось этот префикс", mentor)
        self.assertIn("Python не запускай", mentor)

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

    def test_force_preserves_expertise_registry_and_config(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        installed = app / ".agents" / "sema"

        project_note = installed / "expertise" / "project.md"
        project_note.write_text("мой проект\n", encoding="utf-8")
        godot_note = installed / "expertise" / "programming" / "godot.md"
        godot_note.write_text("правила godot\n", encoding="utf-8")
        index = installed / "expertise" / "index.md"
        index.write_text(
            index.read_text(encoding="utf-8")
            + "| godot-project | programming | godot | сцены, сигналы | programming/godot.md | для godot |\n",
            encoding="utf-8",
        )

        registry_path = installed / "agents" / "registry.json"
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        registry["agents"].append(
            {"id": "custom-worker", "name": "Свой", "domain": "any", "stack": [], "tags": []}
        )
        registry_path.write_text(json.dumps(registry), encoding="utf-8")

        config_path = installed / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["max_attempts"] = 7
        config_path.write_text(json.dumps(config), encoding="utf-8")

        self.cli("install", app, "--force", expect=0)

        self.assertEqual(project_note.read_text(encoding="utf-8"), "мой проект\n")
        self.assertEqual(godot_note.read_text(encoding="utf-8"), "правила godot\n")
        index_text = index.read_text(encoding="utf-8")
        self.assertIn("godot-project", index_text)
        self.assertIn("prog-general", index_text)
        ids = {
            item["id"]
            for item in json.loads(registry_path.read_text(encoding="utf-8"))["agents"]
        }
        self.assertIn("custom-worker", ids)
        self.assertIn("general-worker", ids)
        self.assertEqual(
            json.loads(config_path.read_text(encoding="utf-8"))["max_attempts"], 7
        )

    def test_install_backs_up_overwritten_host_files(self) -> None:
        app = self.app()
        worker = app / ".opencode" / "agents" / "sema-worker.md"
        worker.parent.mkdir(parents=True)
        worker.write_text("мой старый воркер\n", encoding="utf-8")
        settings_path = app / ".claude" / "settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text(
            json.dumps({"theme": "dark", "permissions": {"allow": ["Read"]}}),
            encoding="utf-8",
        )

        self.cli("install", app, expect=0)

        self.assertNotEqual(worker.read_text(encoding="utf-8"), "мой старый воркер\n")
        backups = list((app / ".agents" / "sema" / "backups").rglob("*"))
        self.assertTrue(
            any(
                path.is_file()
                and path.name == "sema-worker.md"
                and path.read_text(encoding="utf-8") == "мой старый воркер\n"
                for path in backups
            )
        )
        self.assertTrue(any(path.name == "settings.json" for path in backups))
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertEqual(settings["theme"], "dark")
        self.assertIn("Read", settings["permissions"]["allow"])
        self.assertTrue(settings["permissions"]["deny"])

    def test_install_refuses_to_overwrite_own_source(self) -> None:
        result = self.cli("install", self.tmp, "--force", expect=None)
        self.assertEqual(result.returncode, 5)
        self.assertIn("пересекаются", result.stderr)
        self.assertTrue((self.root / "core" / "cli.py").exists())

    def test_force_creates_backup_before_update(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        installed = app / ".agents" / "sema"
        config_path = installed / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["max_attempts"] = 7
        config_path.write_text(json.dumps(config), encoding="utf-8")
        sentinel = installed / "runs" / "pre-update" / "state.json"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text('{"stage": "done"}', encoding="utf-8")
        old_backup = installed / "backups" / "old-marker.txt"
        old_backup.parent.mkdir(parents=True, exist_ok=True)
        old_backup.write_text("keep old archive\n", encoding="utf-8")

        out = self.cli("install", app, "--force", expect=0)
        self.assertIn("Резервная копия перед обновлением:", out.stdout)

        archives = sorted((installed / "backups" / "updates").glob("update-*.zip"))
        self.assertEqual(len(archives), 1)
        self.assertTrue(old_backup.exists())
        self.assertEqual(old_backup.read_text(encoding="utf-8"), "keep old archive\n")

        with zipfile.ZipFile(archives[0]) as zf:
            self.assertIsNone(zf.testzip())
            names = set(zf.namelist())
            self.assertIn("config.json", names)
            self.assertIn("runs/pre-update/state.json", names)
            self.assertIn("project/adapter.json", names)
            self.assertIn("expertise/index.md", names)
            self.assertIn("core/cli.py", names)
            if (installed / ".git").exists():
                self.assertTrue(any(name.startswith(".git/") for name in names))
            self.assertFalse(any(name.startswith("backups/") for name in names))
            saved_config = json.loads(zf.read("config.json").decode("utf-8"))
            self.assertEqual(saved_config["max_attempts"], 7)
            self.assertEqual(
                zf.read("runs/pre-update/state.json").decode("utf-8"),
                '{"stage": "done"}',
            )

        # Архив — снимок старой установки, а новая копия остаётся рабочей.
        self.assertEqual(
            json.loads(config_path.read_text(encoding="utf-8"))["max_attempts"], 7
        )
        self.assertTrue((installed / "project" / "adapter.json").exists())

    def test_backup_failure_aborts_update_without_changes(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        installed = app / ".agents" / "sema"
        config_path = installed / "config.json"
        original = config_path.read_text(encoding="utf-8")
        sentinel = installed / "runs" / "keep" / "state.json"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text('{"stage": "done"}', encoding="utf-8")

        with mock.patch.object(
            install_mod, "_backup_installation", side_effect=install_mod.SemaError("нет места")
        ):
            with self.assertRaises(install_mod.SemaError) as ctx:
                install_mod.install(str(app), source=str(self.root), force=True)

        self.assertIn("нет места", str(ctx.exception))
        self.assertEqual(config_path.read_text(encoding="utf-8"), original)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), '{"stage": "done"}')
        self.assertEqual(
            list(p.name for p in (app / ".agents").iterdir()),
            ["sema"],
        )

    def test_force_preserves_user_files_inside_system(self) -> None:
        app = self.app()
        self.cli("install", app, expect=0)
        installed = app / ".agents" / "sema"
        note = installed / "my-notes" / "plan.txt"
        note.parent.mkdir()
        note.write_text("не удалять\n", encoding="utf-8")
        script = installed / "core" / "my_helper.py"
        script.write_text("# мой скрипт\n", encoding="utf-8")

        self.cli("install", app, "--force", expect=0)

        self.assertEqual(note.read_text(encoding="utf-8"), "не удалять\n")
        self.assertEqual(script.read_text(encoding="utf-8"), "# мой скрипт\n")

    def test_install_refuses_invalid_host_settings(self) -> None:
        app = self.app()
        settings_path = app / ".claude" / "settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text("{ это не json", encoding="utf-8")

        result = self.cli("install", app, expect=None)

        self.assertEqual(result.returncode, 5)
        self.assertIn("Исправьте файл", result.stderr)
        self.assertEqual(
            settings_path.read_text(encoding="utf-8"), "{ это не json"
        )

    def test_install_does_not_modify_project_files(self) -> None:
        app = self.app()
        source = app / "src" / "game.gd"
        source.parent.mkdir()
        source.write_text("extends Node\n", encoding="utf-8")
        readme = app / "README.md"
        readme.write_text("# проект\n", encoding="utf-8")

        self.cli("install", app, expect=0)

        self.assertEqual(source.read_text(encoding="utf-8"), "extends Node\n")
        self.assertEqual(readme.read_text(encoding="utf-8"), "# проект\n")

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


class InstallRecoveryTest(SemaCLITestCase):
    """Сбой переустановки не должен оставлять проект без данных."""

    def app(self) -> Path:
        app = self.tmp / "app"
        app.mkdir()
        (app / "main.py").write_text("print(1)\n", encoding="utf-8")
        return app

    def installed_app(self) -> tuple[Path, Path]:
        app = self.app()
        install_mod.install(str(app), source=str(self.root))
        installed = app / ".agents" / "sema"
        note = installed / "expertise" / "programming" / "godot.md"
        note.write_text("* моё правило `← init, 2026-01-01, вес 1`\n", encoding="utf-8")
        run = installed / "runs" / "2026-10-29-test"
        run.mkdir(parents=True)
        (run / "state.json").write_text('{"stage": "done"}', encoding="utf-8")
        return app, installed

    def temp_leftovers(self, app: Path) -> list[str]:
        return sorted(
            p.name
            for p in (app / ".agents").iterdir()
            if p.name.startswith((".sema-stage-", ".sema-upgrade-"))
        )

    def test_failed_restore_rolls_data_back(self) -> None:
        app, installed = self.installed_app()
        config = (installed / "config.json").read_text(encoding="utf-8")

        with mock.patch.object(
            install_mod, "_restore", side_effect=RuntimeError("сбой сборки")
        ):
            with self.assertRaises(RuntimeError):
                install_mod.install(str(app), source=str(self.root), force=True)

        note = installed / "expertise" / "programming" / "godot.md"
        self.assertIn("моё правило", note.read_text(encoding="utf-8"))
        self.assertEqual(
            (installed / "runs" / "2026-10-29-test" / "state.json").read_text(
                encoding="utf-8"
            ),
            '{"stage": "done"}',
        )
        self.assertEqual((installed / "config.json").read_text(encoding="utf-8"), config)
        self.assertEqual(self.temp_leftovers(app), [])

    def test_unreadable_data_aborts_before_touching_project(self) -> None:
        app, installed = self.installed_app()
        blocked = installed / "expertise" / "programming" / "general.md"
        before = blocked.read_text(encoding="utf-8")
        real = install_mod._can_read

        def fake(path: Path) -> bool:
            if path.name == "general.md":
                return False
            return real(path)

        with mock.patch.object(install_mod, "_can_read", side_effect=fake):
            with self.assertRaises(install_mod.SemaError) as ctx:
                install_mod.install(str(app), source=str(self.root), force=True)

        message = str(ctx.exception)
        self.assertIn("переустановка отменена", message)
        self.assertIn("general.md", message)
        self.assertEqual(blocked.read_text(encoding="utf-8"), before)
        self.assertTrue(
            (installed / "expertise" / "programming" / "godot.md").exists()
        )
        self.assertEqual(self.temp_leftovers(app), [])

    def test_merge_tree_overwrites_readonly_target(self) -> None:
        source = self.tmp / "fresh"
        target = self.tmp / "old"
        source.mkdir()
        target.mkdir()
        (source / "note.md").write_text("новое\n", encoding="utf-8")
        (target / "note.md").write_text("старое\n", encoding="utf-8")
        os.chmod(target / "note.md", stat.S_IREAD)

        install_mod._merge_tree(source, target)

        self.assertEqual(
            (target / "note.md").read_text(encoding="utf-8"), "новое\n"
        )


if __name__ == "__main__":
    import unittest

    unittest.main()
