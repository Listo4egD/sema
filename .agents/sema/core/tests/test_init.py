"""Команды help и init: справка и генерация экспертизы по проекту."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class HelpTest(SemaCLITestCase):
    def test_help_lists_commands(self) -> None:
        out = self.cli("help").stdout
        for command in ("new", "status", "continue", "lint", "init", "knowledge", "rollback"):
            self.assertIn(command, out)
        self.assertIn("Задачи", out)
        self.assertIn("Проект", out)
        self.assertIn("/sema", out)

    def test_double_dash_help(self) -> None:
        out = self.cli("--help").stdout
        self.assertIn("Всё делается из OpenCode 2", out)
        self.assertIn("/sema <запрос>", out)

    def test_help_is_host_facing(self) -> None:
        out = self.cli("help").stdout
        self.assertIn("/sema", out)
        self.assertIn("/sema policy add", out)
        self.assertNotIn("python .agents/sema/core/cli.py", out)
        self.assertNotIn("sema.cmd", out)


class InitTest(SemaCLITestCase):
    def setUp(self) -> None:
        super().setUp()
        # Установленная копия может уже содержать экспертизу проекта.
        # Для проверки init нужна чистая база.
        for rel in (
            "project.md",
            "programming/php.md",
            "testing/php.md",
            "programming/godot.md",
            "testing/godot.md",
        ):
            path = self.root / "expertise" / rel
            if path.exists():
                path.unlink()

    def _php_project(self) -> None:
        target = self.target
        for name in ("app", "routes", "tests/Feature", "database/migrations", "public"):
            (target / name).mkdir(parents=True, exist_ok=True)
        (target / "composer.json").write_text(
            json.dumps(
                {
                    "name": "acme/context",
                    "require": {"php": "8.3", "laravel/framework": "11.*"},
                    "require-dev": {"phpunit/phpunit": "11.*"},
                }
            ),
            encoding="utf-8",
        )
        (target / "artisan").write_text("#!/usr/bin/env php\n", encoding="utf-8")
        (target / "phpunit.xml.dist").write_text("<phpunit/>\n", encoding="utf-8")
        (target / "phpstan.neon").write_text("level: 5\n", encoding="utf-8")
        (target / "public" / "index.php").write_text("<?php\n", encoding="utf-8")
        (target / "app" / "OrderController.php").write_text("<?php\n", encoding="utf-8")
        (target / "tests" / "Feature" / "OrderTest.php").write_text("<?php\n", encoding="utf-8")
        (target / "README.md").write_text("# Context\n", encoding="utf-8")

    def test_dry_run_reports_without_changes(self) -> None:
        self._php_project()
        out = self.cli("init", self.target).stdout

        self.assertIn("Стек: php", out)
        self.assertIn("laravel", out)
        self.assertIn("phpunit", out)
        self.assertIn("phpstan", out)
        self.assertIn("project.md", out)
        self.assertIn("Ничего не изменено", out)

        self.assertFalse((self.root / "expertise" / "project.md").exists())
        self.assertFalse((self.root / "expertise" / "testing" / "php.md").exists())

    def test_apply_creates_files_and_index(self) -> None:
        self._php_project()
        out = self.cli("init", self.target, "--apply").stdout
        self.assertIn("создано: expertise/project.md", out)
        self.assertIn("создано: expertise/testing/php.md", out)

        project_doc = (self.root / "expertise" / "project.md").read_text(encoding="utf-8")
        self.assertIn("laravel", project_doc)
        self.assertIn("php artisan test", project_doc)
        self.assertIn("← init", project_doc)

        testing_doc = (self.root / "expertise" / "testing" / "php.md").read_text(encoding="utf-8")
        self.assertIn("phpunit", testing_doc)

        index = (self.root / "expertise" / "index.md").read_text(encoding="utf-8")
        self.assertIn("project-acme-context", index)
        self.assertIn("test-php", index)

        self.cli("knowledge", "check")

    def test_second_run_skips_existing(self) -> None:
        self._php_project()
        self.cli("init", self.target, "--apply")
        out = self.cli("init", self.target, "--apply").stdout
        self.assertIn("пропущено: expertise/project.md", out)

    def test_force_updates_project_profile(self) -> None:
        self._php_project()
        self.cli("init", self.target, "--apply")
        (self.target / "phpstan.neon").unlink()
        out = self.cli("init", self.target, "--apply", "--force").stdout
        self.assertIn("обновлено: expertise/project.md", out)

    def test_unknown_stack_creates_only_project_profile(self) -> None:
        (self.target / "notes.txt").write_text("hello", encoding="utf-8")
        out = self.cli("init", self.target, "--apply").stdout
        self.assertIn("project.md", out)
        self.assertTrue((self.root / "expertise" / "project.md").exists())
        self.assertFalse((self.root / "expertise" / "testing" / "php.md").exists())

    def test_project_profile_goes_into_context(self) -> None:
        self._php_project()
        self.cli("init", self.target, "--apply")
        self.cli("new", "Добавь эндпоинт заказов", "--target", self.target, "--stack", "php")
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", "yes", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "эндпоинт отвечает 200")
        self.cli("criteria", "freeze", task_id)
        out = self.cli("slice", task_id).stdout
        self.assertIn("project.md", out)
        self.assertIn("laravel", out)

    def test_nested_godot_manifest(self) -> None:
        proto = self.target / "Prototype"
        proto.mkdir()
        (proto / "project.godot").write_text(
            "[application]\n"
            'config/name="Resonance Prototype"\n'
            'run/main_scene="res://Main.tscn"\n'
            'config/features=PackedStringArray("4.7", "GL Compatibility")\n'
            "[rendering]\n"
            'renderer/rendering_method="gl_compatibility"\n',
            encoding="utf-8",
        )
        (proto / "Main.gd").write_text("extends Node\n", encoding="utf-8")

        out = self.cli("init", self.target).stdout
        self.assertIn("Стек: godot · 4.7", out)
        self.assertIn("Подпроект: Prototype", out)
        self.assertIn("Код: Prototype — 1", out)

        self.cli("init", self.target, "--apply")
        doc = (self.root / "expertise" / "programming" / "godot.md").read_text(encoding="utf-8")
        self.assertIn("godot 4.7", doc)
        self.assertIn("Prototype", doc)
        self.assertIn("res://Main.tscn", doc)
        self.assertIn("gl_compatibility", doc)


    def test_nested_godot_gates_are_described(self) -> None:
        proto = self.target / "Prototype"
        proto.mkdir()
        (proto / "project.godot").write_text("[application]\n", encoding="utf-8")
        (proto / "build.ps1").write_text("Write-Output 'GATE_OK'\n", encoding="utf-8")
        engine = self.target / "tools" / "godot-4.7.2"
        engine.mkdir(parents=True)
        (engine / "Godot_v4.7.2-stable_win64_console.exe").write_bytes(b"")

        out = self.cli("init", self.target).stdout
        self.assertIn("Стек: godot", out)
        self.assertIn("гейты godot", out)
        self.assertIn("Prototype/build.ps1", out)
        self.assertNotIn("Тесты: не найдены", out)
        self.assertNotIn("addons/gut", out)

        self.cli("init", self.target, "--apply")
        doc = (self.root / "expertise" / "testing" / "godot.md").read_text(encoding="utf-8")
        self.assertIn("Prototype/build.ps1", doc)

    def test_apply_syncs_policy_and_exclusions(self) -> None:
        self._php_project()
        out = self.cli("init", self.target, "--apply", "--exclude", "proj/private/", expect=0)
        self.assertIn("Исключения", out.stdout)

        project_policy = json.loads(
            (self.root / "policy" / "project.json").read_text(encoding="utf-8")
        )
        self.assertIn("proj/private", project_policy["custom"])

        settings = json.loads(
            (self.tmp / ".claude" / "settings.json").read_text(encoding="utf-8")
        )
        deny = settings["permissions"]["deny"]
        self.assertTrue(any(rule.startswith("Read(") for rule in deny))
        hooks = settings["hooks"]["PreToolUse"]
        commands = [
            hook.get("command", "")
            for item in hooks
            for hook in (item.get("hooks") or [])
        ]
        self.assertTrue(any("guard.py" in command for command in commands))
        self.assertTrue(
            (self.tmp / ".opencode" / "plugins" / "sema-policy" / "index.ts").exists()
        )


if __name__ == "__main__":
    import unittest

    unittest.main()
