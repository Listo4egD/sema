"""Юнит-тесты чистых функций: экспертиза, реестр, инструменты."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

import analyze  # noqa: E402
import cli  # noqa: E402
import expertise  # noqa: E402
import paths  # noqa: E402
import plugins  # noqa: E402
import registry  # noqa: E402
import toolchain  # noqa: E402
import workflow_defs as wf  # noqa: E402
from state import next_action  # noqa: E402


class NoWindowTest(unittest.TestCase):
    def test_windows_hides_child_console(self) -> None:
        with mock.patch.object(paths.os, "name", "nt"), mock.patch.object(
            paths.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True
        ):
            self.assertEqual(paths.no_window_kwargs(), {"creationflags": 0x08000000})

    def test_posix_has_no_extra_flags(self) -> None:
        with mock.patch.object(paths.os, "name", "posix"):
            self.assertEqual(paths.no_window_kwargs(), {})


class ExpertiseTest(unittest.TestCase):
    def test_index_parsed(self) -> None:
        rows = expertise.load_index()
        self.assertGreaterEqual(len(rows), 3)
        self.assertTrue(any(row["domain"] == "programming" for row in rows))
        self.assertTrue(any(row["domain"] == "testing" for row in rows))
        self.assertFalse(any(row["stack"] in ("php", "go", "js", "python") for row in rows))

    def _with_index(self, rows: list[tuple[str, str, str]]) -> None:
        """Подменяет индекс на время теста: стековые файлы создаются по требованию."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        index = Path(self.tmp.name) / "index.md"
        lines = [
            "# Библиотека экспертизы",
            "",
            "| id | домен | стек | теги | файл | о чём |",
            "|----|-------|------|------|------|-------|",
        ]
        for row_id, stack, rel in rows:
            lines.append(f"| {row_id} | programming | {stack} | {stack} | {rel} | правила |")
        index.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._old_index = expertise.INDEX_PATH
        expertise.INDEX_PATH = index
        self.addCleanup(setattr, expertise, "INDEX_PATH", self._old_index)

    def test_match_prefers_stack(self) -> None:
        self._with_index(
            [
                ("prog-general", "—", "programming/general.md"),
                ("prog-php", "php", "programming/php.md"),
                ("prog-python", "python", "programming/python.md"),
            ]
        )
        rows = expertise.match(
            "Добавь REST API для заказов на PHP", domain="programming", stack="php"
        )
        self.assertTrue(rows)
        self.assertEqual(rows[0]["file"], "programming/php.md")

    def test_match_excludes_foreign_stack(self) -> None:
        self._with_index(
            [
                ("prog-general", "—", "programming/general.md"),
                ("prog-php", "php", "programming/php.md"),
                ("prog-go", "go", "programming/go.md"),
                ("prog-python", "python", "programming/python.md"),
            ]
        )
        rows = expertise.match("Проверка деления на ноль", domain="programming", stack="python")
        files = [row["file"] for row in rows]
        self.assertIn("programming/python.md", files)
        self.assertNotIn("programming/go.md", files)
        self.assertNotIn("programming/php.md", files)

    def test_match_generic_when_no_stack(self) -> None:
        rows = expertise.match("Отрефактори модуль", domain="programming")
        self.assertTrue(rows)
        self.assertIn("programming/general.md", [row["file"] for row in rows])

    def test_match_respects_domain(self) -> None:
        rows = expertise.match("Сделай кнопку", domain="design")
        self.assertTrue(rows)
        self.assertTrue(all(row["file"].startswith("design/") for row in rows))

    def test_parse_rules(self) -> None:
        text = (
            "## 👍 Практики\n"
            "* [Правило]: делай так. `← t, 2026-10-29, вес 2`\n"
            "## 👎 Анти-паттерны\n"
            "* 🛑 [Ошибка]: не делай так.\n"
        )
        parsed = expertise.parse_rules(text)
        self.assertEqual(len(parsed["practices"]), 1)
        self.assertEqual(len(parsed["anti"]), 1)
        self.assertEqual(expertise.extract_weight(parsed["practices"][0]), 2)

    def test_item_key_ignores_provenance(self) -> None:
        a = "[Типы]: объявляй типы. `← t1, 2026-01-01, вес 1`"
        b = "[Типы]: объявляй типы. `← t2, 2026-02-02, вес 5`"
        self.assertEqual(expertise.item_key(a), expertise.item_key(b))

    def test_validate_text_flags_missing_section(self) -> None:
        errors = expertise.validate_text("# Файл\n\n## 👍 Практики\n* [A]: правило\n")
        self.assertTrue(any("Анти-паттерны" in error for error in errors))

    def test_validate_all_seed_files(self) -> None:
        self.assertEqual(expertise.validate_all(), [])


class ExpertiseLimitsTest(unittest.TestCase):
    def _text(self, rules: list[str]) -> str:
        return (
            "# Экспертиза: тест\n\n## 👍 Практики\n"
            + "\n".join(rules)
            + "\n\n## 👎 Анти-паттерны\n"
        )

    def _learned(self, count: int, *, weight: int = 1, date: str = "2026-02-01") -> list[str]:
        return [
            f"* Правило номер {index}: делай конкретно и проверяемо. `← t, {date}, вес {weight}`"
            for index in range(count)
        ]

    def test_fit_limits_skips_small_file(self) -> None:
        text = self._text(self._learned(3))
        fitted, archived = expertise.fit_limits(
            text, {"expertise_max_rules": 10, "expertise_max_bytes": 65536}
        )
        self.assertEqual(archived, [])
        self.assertEqual(fitted, text)

    def test_fit_limits_keeps_headroom(self) -> None:
        text = self._text(self._learned(30))
        fitted, archived = expertise.fit_limits(
            text, {"expertise_max_rules": 20, "expertise_max_bytes": 65536}, force=True
        )
        rules = expertise.parse_rules(fitted)
        total = len(rules["practices"]) + len(rules["anti"])
        self.assertEqual(total, 17)  # 85% от 20
        self.assertEqual(len(archived), 13)

    def test_fit_limits_does_not_touch_file_below_limit(self) -> None:
        text = self._text(self._learned(19))
        fitted, archived = expertise.fit_limits(
            text, {"expertise_max_rules": 20, "expertise_max_bytes": 65536}
        )
        self.assertEqual(archived, [])
        self.assertEqual(fitted, text)

    def test_fit_limits_protects_seed_rules(self) -> None:
        seeds = [
            f"* [База {index}]: опорное правило шаблона. `← seed, 2026-01-01, вес 1`"
            for index in range(5)
        ]
        text = self._text(self._learned(5) + seeds)
        fitted, archived = expertise.fit_limits(
            text, {"expertise_max_rules": 6, "expertise_max_bytes": 65536}
        )
        rules = expertise.parse_rules(fitted)
        self.assertEqual(len(rules["practices"]), 5)
        self.assertTrue(all("[База" in item for item in rules["practices"]))
        self.assertEqual(len(archived), 5)
        self.assertTrue(all("Правило номер" in entry["item"] for entry in archived))

    def test_fit_limits_keeps_last_rule_of_each_section(self) -> None:
        text = (
            "# Экспертиза: тест\n\n## 👍 Практики\n"
            "* Единственная практика: держись её. `← t, 2026-01-01, вес 1`\n\n"
            "## 👎 Анти-паттерны\n"
            + "\n".join(self._learned(9, date="2026-02-01"))
            + "\n"
        )
        fitted, archived = expertise.fit_limits(
            text, {"expertise_max_rules": 5, "expertise_max_bytes": 65536}
        )
        rules = expertise.parse_rules(fitted)
        self.assertEqual(len(rules["practices"]), 1)
        self.assertTrue(all(entry["section"] == "anti" for entry in archived))

    def test_merge_archives_overflow_instead_of_failing(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        old_dir = expertise.EXPERTISE_DIR
        old_archive = expertise.ARCHIVE_DIR
        expertise.EXPERTISE_DIR = base
        expertise.ARCHIVE_DIR = base / ".archive"
        self.addCleanup(setattr, expertise, "EXPERTISE_DIR", old_dir)
        self.addCleanup(setattr, expertise, "ARCHIVE_DIR", old_archive)

        path = base / "programming" / "huge.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self._text(self._learned(121)), encoding="utf-8")

        patch = "## 👍 Практики\n* Новый урок: не дублируй одно и то же правило.\n"
        result = expertise.merge_file("programming/huge.md", patch, "t")

        self.assertGreater(result["archived"], 0)
        self.assertTrue(result["archive"].endswith("programming/huge.md"))
        kept = expertise.parse_rules(path.read_text(encoding="utf-8"))
        self.assertLessEqual(len(kept["practices"]) + len(kept["anti"]), 102)
        archive = expertise.ARCHIVE_DIR / "programming" / "huge.md"
        self.assertTrue(archive.exists())
        self.assertIn("Правило номер", archive.read_text(encoding="utf-8"))
        # Архив не считается активным файлом: проверка его не ругает.
        self.assertEqual(expertise.validate_all(), [])

    def test_usage_rows_sorted_and_non_empty(self) -> None:
        rows = expertise.usage_rows()
        self.assertTrue(rows)
        levels = [max(row["rules_pct"], row["bytes_pct"]) for row in rows]
        self.assertEqual(levels, sorted(levels, reverse=True))

    def test_resolve_file_rejects_escape(self) -> None:
        with self.assertRaises(Exception):
            expertise.resolve_file("../config.json")
        with self.assertRaises(Exception):
            expertise.resolve_file("programming/../../config.json")
        self.assertTrue(str(expertise.resolve_file("programming/general.md")).endswith("general.md"))


class RegistryTest(unittest.TestCase):
    def test_general_worker_matches_any_domain(self) -> None:
        agent = registry.match("programming", "php")
        self.assertIsNotNone(agent)
        self.assertEqual(agent["id"], "general-worker")

    def test_match_unknown_domain_still_generic(self) -> None:
        self.assertIsNotNone(registry.match("design"))

    def test_stack_match_beats_other_domain(self) -> None:
        data = {
            "agents": [
                {"id": "general-worker", "domain": "any", "stack": [], "tags": [], "stats": {}},
                {
                    "id": "godot-worker",
                    "domain": "game",
                    "stack": ["godot"],
                    "tags": ["godot"],
                    "stats": {},
                },
            ]
        }
        with mock.patch.object(registry, "load", return_value=data):
            agent = registry.match("programming", "godot")
        self.assertIsNotNone(agent)
        self.assertEqual(agent["id"], "godot-worker")

    def test_other_domain_without_stack_is_ignored(self) -> None:
        data = {
            "agents": [
                {
                    "id": "designer",
                    "domain": "design",
                    "stack": ["figma"],
                    "tags": ["ui"],
                    "stats": {},
                }
            ]
        }
        with mock.patch.object(registry, "load", return_value=data):
            self.assertIsNone(registry.match("programming", "godot"))

    def test_exact_domain_wins_without_stack(self) -> None:
        data = {
            "agents": [
                {
                    "id": "programming-worker",
                    "domain": "programming",
                    "stack": [],
                    "tags": [],
                    "stats": {},
                },
                {
                    "id": "game-worker",
                    "domain": "game",
                    "stack": ["godot"],
                    "tags": ["godot"],
                    "stats": {},
                },
            ]
        }
        with mock.patch.object(registry, "load", return_value=data):
            agent = registry.match("programming")
        self.assertIsNotNone(agent)
        self.assertEqual(agent["id"], "programming-worker")

    def test_profile_file_exists(self) -> None:
        for agent in registry.load()["agents"]:
            path = registry.PROFILES_DIR / Path(agent["profile"]).name
            self.assertTrue(path.exists(), agent["id"])


class ToolchainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sema-stack-"))

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_detect_python(self) -> None:
        (self.tmp / "pyproject.toml").write_text("", encoding="utf-8")
        self.assertEqual(toolchain.detect_stack(self.tmp), "python")

    def test_detect_php(self) -> None:
        (self.tmp / "composer.json").write_text("{}", encoding="utf-8")
        self.assertEqual(toolchain.detect_stack(self.tmp), "php")

    def test_detect_js(self) -> None:
        (self.tmp / "package.json").write_text("{}", encoding="utf-8")
        self.assertEqual(toolchain.detect_stack(self.tmp), "js")

    def test_detect_go(self) -> None:
        (self.tmp / "go.mod").write_text("module x", encoding="utf-8")
        self.assertEqual(toolchain.detect_stack(self.tmp), "go")

    def test_detect_unknown(self) -> None:
        self.assertEqual(toolchain.detect_stack(self.tmp), "")

    def test_detect_godot(self) -> None:
        (self.tmp / "project.godot").write_text("[application]\n", encoding="utf-8")
        self.assertEqual(toolchain.detect_stack(self.tmp), "godot")

    def test_hint_wins(self) -> None:
        self.assertEqual(toolchain.detect_stack(self.tmp, hint="rust"), "rust")

    def _godot_tree(self, *, script: bool = True, bundle: bool = True) -> None:
        """Проект вида «Prototype/project.godot + build.ps1 + бандл в tools/»."""
        project = self.tmp / "Prototype"
        project.mkdir(parents=True, exist_ok=True)
        (project / "project.godot").write_text("[application]\n", encoding="utf-8")
        if script:
            (project / "build.ps1").write_text("Write-Host 'gates'\n", encoding="utf-8")
        if bundle:
            engine = self.tmp / "tools" / "godot-4.7.2"
            engine.mkdir(parents=True, exist_ok=True)
            (engine / "Godot_v4.7.2-stable_win64_console.exe").write_bytes(b"")

    def _godot_commands(self) -> list[dict]:
        with mock.patch.object(toolchain, "_powershell", return_value=["powershell"]):
            return toolchain.test_commands(self.tmp, "godot")

    def _gates_command(self) -> dict | None:
        """The build.ps1 gate command of the godot project, if it is offered."""
        gates = [cmd for cmd in self._godot_commands() if "build.ps1" in cmd["name"]]
        return gates[0] if gates else None

    def _exe_without_godot(self):
        """PATH lookup where only PowerShell exists: no godot, no godot4."""
        def fake_exe(name: str):
            return ["pwsh"] if name in ("pwsh", "powershell") else None

        return mock.patch.object(toolchain, "exe", side_effect=fake_exe)

    def test_detect_godot_in_subdir(self) -> None:
        self._godot_tree()
        self.assertEqual(toolchain.detect_stack(self.tmp), "godot")

    def test_root_manifest_wins_over_nested_godot(self) -> None:
        self._godot_tree()
        (self.tmp / "pyproject.toml").write_text("", encoding="utf-8")
        self.assertEqual(toolchain.detect_stack(self.tmp), "python")

    def test_no_godot_without_project_marker(self) -> None:
        (self.tmp / "Prototype").mkdir()
        (self.tmp / "Prototype" / "Main.gd").write_text("", encoding="utf-8")
        self.assertEqual(toolchain.detect_stack(self.tmp), "")

    def test_no_godot_deeper_than_first_level(self) -> None:
        deep = self.tmp / "Prototype" / "inner"
        deep.mkdir(parents=True)
        (deep / "project.godot").write_text("[application]\n", encoding="utf-8")
        self.assertEqual(toolchain.detect_stack(self.tmp), "")

    def test_godot_gates_command_runs_build_ps1(self) -> None:
        self._godot_tree()
        gates = [cmd for cmd in self._godot_commands() if "build.ps1" in cmd["name"]]
        self.assertEqual(len(gates), 1)
        gate = gates[0]
        self.assertEqual(gate["kind"], "test")
        self.assertTrue(gate["raw_log"])
        self.assertIn("-File", gate["argv"])
        self.assertTrue(gate["argv"][-1].endswith("build.ps1"))
        self.assertTrue(Path(gate["argv"][-1]).is_file())
        self.assertEqual(
            Path(gate["argv"][-1]).resolve(), (self.tmp / "Prototype" / "build.ps1").resolve()
        )

    def test_godot_gates_need_bundle(self) -> None:
        self._godot_tree(bundle=False)
        self.assertFalse([cmd for cmd in self._godot_commands() if "build.ps1" in cmd["name"]])

    def test_godot_gates_ignore_templates_dir(self) -> None:
        self._godot_tree(bundle=False)
        templates = self.tmp / "tools" / "godot-templates"
        templates.mkdir(parents=True)
        (templates / "Godot_v4.7.2-stable_export_templates.tpz").write_bytes(b"")
        self.assertFalse([cmd for cmd in self._godot_commands() if "build.ps1" in cmd["name"]])

    def test_godot_gates_need_script(self) -> None:
        self._godot_tree(script=False)
        self.assertFalse([cmd for cmd in self._godot_commands() if "build.ps1" in cmd["name"]])

    def test_godot_gates_need_shell(self) -> None:
        self._godot_tree()
        with mock.patch.object(toolchain, "_powershell", return_value=None):
            commands = toolchain.test_commands(self.tmp, "godot")
        self.assertFalse([cmd for cmd in commands if "build.ps1" in cmd["name"]])

    def test_godot_gates_not_added_for_other_stack(self) -> None:
        self._godot_tree()
        with mock.patch.object(toolchain, "_powershell", return_value=["powershell"]):
            commands = toolchain.test_commands(self.tmp, "python")
        self.assertFalse([cmd for cmd in commands if "build.ps1" in cmd["name"]])

    def test_godot_gates_do_not_need_godot_in_path(self) -> None:
        """The bundle gates run without godot in PATH and without addons/gut."""
        self._godot_tree()
        with self._exe_without_godot():
            commands = toolchain.test_commands(self.tmp, "godot")
        self.assertGreaterEqual(len(commands), 1)
        gates = [cmd for cmd in commands if "build.ps1" in cmd["name"]]
        self.assertEqual(len(gates), 1)
        self.assertFalse([cmd for cmd in commands if "gut" in cmd["name"]])

    def test_godot_project_detected_and_has_commands(self) -> None:
        """The whole chain: nested project.godot -> stack godot -> >=1 command."""
        self._godot_tree()
        with self._exe_without_godot():
            stack = toolchain.detect_stack(self.tmp)
            commands = toolchain.test_commands(self.tmp, stack)
        self.assertEqual(stack, "godot")
        self.assertGreaterEqual(len(commands), 1)

    def test_godot_gates_run_from_project_root(self) -> None:
        self._godot_tree()
        gate = self._gates_command()
        self.assertIsNotNone(gate)
        proc = mock.Mock(returncode=0)
        proc.communicate.return_value = ("GATE_OK\n", "")
        with mock.patch.object(toolchain, "load_config", return_value={}), mock.patch.object(
            toolchain.subprocess, "Popen", return_value=proc
        ) as popen:
            result = toolchain.run_command(gate, self.tmp, sandbox="subprocess")
        self.assertEqual(popen.call_args.kwargs["cwd"], str(self.tmp))
        self.assertEqual(result["status"], "pass")
        self.assertTrue(result["raw_log"])

    def test_godot_gut_uses_nested_project_path(self) -> None:
        self._godot_tree(script=False, bundle=False)
        (self.tmp / "Prototype" / "addons" / "gut").mkdir(parents=True)

        def fake_exe(name: str):
            return [name] if name in ("godot", "pwsh", "powershell") else None

        with mock.patch.object(toolchain, "exe", side_effect=fake_exe):
            commands = toolchain.test_commands(self.tmp, "godot")
        gut = [cmd for cmd in commands if "gut" in cmd["name"]]
        self.assertEqual(len(gut), 1)
        argv = gut[0]["argv"]
        self.assertIn("--path", argv)
        self.assertEqual(argv[argv.index("--path") + 1], "Prototype")

    def test_godot_gates_need_bundle_binary(self) -> None:
        """A bundle dir with archives only is not an engine: no gate command."""
        self._godot_tree(bundle=False)
        engine = self.tmp / "tools" / "godot-4.7.2"
        engine.mkdir(parents=True)
        (engine / "godot.zip").write_bytes(b"")
        self.assertIsNone(self._gates_command())

    def test_godot_gates_need_regular_script(self) -> None:
        """A directory named build.ps1 is not the gates script."""
        self._godot_tree(script=False)
        (self.tmp / "Prototype" / "build.ps1").mkdir()
        self.assertIsNone(self._gates_command())

    def test_godot_stage_skipped_without_gates(self) -> None:
        self._godot_tree(script=False, bundle=False)
        with self._exe_without_godot():
            commands = toolchain.test_commands(self.tmp, "godot")
        self.assertEqual(commands, [])
        self.assertEqual(toolchain.classify(commands), "skipped")

    def test_no_godot_in_skipped_dir(self) -> None:
        for name in ("node_modules", "vendor", ".venv"):
            nested = self.tmp / name
            nested.mkdir(parents=True, exist_ok=True)
            (nested / "project.godot").write_text("[application]\n", encoding="utf-8")
        self.assertEqual(toolchain.detect_stack(self.tmp), "")

    def test_no_godot_when_marker_is_directory(self) -> None:
        (self.tmp / "Prototype" / "project.godot").mkdir(parents=True)
        self.assertEqual(toolchain.detect_stack(self.tmp), "")

    def test_classify(self) -> None:
        self.assertEqual(toolchain.classify([]), "skipped")
        self.assertEqual(toolchain.classify([{"status": "pass"}]), "pass")
        self.assertEqual(toolchain.classify([{"status": "pass"}, {"status": "fail"}]), "fail")
        self.assertEqual(toolchain.classify([{"status": "infra"}]), "infra")

    def test_tail_keeps_last_lines(self) -> None:
        text = "\n".join(str(i) for i in range(100))
        result = toolchain.tail(text, limit=10)
        self.assertIn("90", result)
        self.assertNotIn("\n5\n", result)


class CoreTestsCommandTest(unittest.TestCase):
    """Шаг test прогоняет юнит-тесты ядра, если они есть в целевом проекте."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sema-core-tests-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _make_core_tests_dir(self) -> Path:
        path = self.tmp.joinpath(*toolchain.CORE_TESTS_PARTS)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _core_commands(self, stack: str = "") -> list[dict]:
        return [
            cmd
            for cmd in toolchain.test_commands(self.tmp, stack)
            if "тесты ядра" in cmd["name"]
        ]

    def test_core_tests_added_when_dir_exists(self) -> None:
        self._make_core_tests_dir()
        commands = self._core_commands("godot")
        self.assertEqual(len(commands), 1)
        command = commands[0]
        self.assertEqual(command["kind"], "test")
        self.assertEqual(command["argv"][0], sys.executable)
        self.assertEqual(
            command["argv"][1:],
            ["-m", "unittest", "discover", "-s", ".agents/sema/core/tests", "-q"],
        )

    def test_no_core_tests_without_dir(self) -> None:
        self.assertEqual(self._core_commands("godot"), [])

    def test_core_tests_do_not_need_project_stack(self) -> None:
        self._make_core_tests_dir()
        self.assertEqual(len(self._core_commands("")), 1)

    def test_core_tests_symlink_ignored(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.tmp / ".agents" / "sema" / "core").mkdir(parents=True)
        try:
            (self.tmp / ".agents" / "sema" / "core" / "tests").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("симлинки недоступны")
        self.assertEqual(self._core_commands("godot"), [])

    def _run_core_command(self) -> dict:
        command = self._core_commands("")[0]
        return toolchain.run_command(command, self.tmp, sandbox="subprocess")

    def test_core_tests_pass_status(self) -> None:
        tests = self._make_core_tests_dir()
        (tests / "test_ok.py").write_text(
            "import unittest\n\n\nclass Ok(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        result = self._run_core_command()
        self.assertEqual(result["status"], "pass", msg=f"{result['out']}\n{result['err']}")

    def test_core_tests_failure_fails_stage(self) -> None:
        tests = self._make_core_tests_dir()
        (tests / "test_broken.py").write_text(
            "import unittest\n\n\nclass Broken(unittest.TestCase):\n"
            "    def test_fail(self):\n        self.assertEqual(1, 2)\n",
            encoding="utf-8",
        )
        result = self._run_core_command()
        self.assertEqual(result["status"], "fail", msg=f"{result['out']}\n{result['err']}")
        self.assertEqual(toolchain.classify([result]), "fail")


class ChildEnvTest(unittest.TestCase):
    """Windows env must not carry HTTPS_PROXY and https_proxy at the same time."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sema-env-"))

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_non_windows_inherits_env(self) -> None:
        with mock.patch.object(toolchain.os, "name", "posix"):
            self.assertIsNone(toolchain._child_env())

    def test_windows_dedups_case_insensitive_keys(self) -> None:
        env = {"HTTPS_PROXY": "http://a", "https_proxy": "http://b", "PATH": "/bin"}
        with mock.patch.object(toolchain.os, "name", "nt"), mock.patch.object(
            toolchain.os, "environ", env
        ):
            child = toolchain._child_env()
        self.assertEqual(child, {"HTTPS_PROXY": "http://a", "PATH": "/bin"})

    def test_windows_keeps_lowercase_without_uppercase_twin(self) -> None:
        with mock.patch.object(toolchain.os, "name", "nt"), mock.patch.object(
            toolchain.os, "environ", {"https_proxy": "http://b"}
        ):
            child = toolchain._child_env()
        self.assertEqual(child, {"https_proxy": "http://b"})

    def _fake_proc(self) -> mock.Mock:
        proc = mock.Mock(returncode=0)
        proc.communicate.return_value = ("", "")
        return proc

    def test_run_command_passes_deduped_env(self) -> None:
        env = {"HTTPS_PROXY": "http://a", "https_proxy": "http://b"}
        with mock.patch.object(toolchain.os, "name", "nt"), mock.patch.object(
            toolchain.os, "environ", env
        ), mock.patch.object(
            toolchain.subprocess, "Popen", return_value=self._fake_proc()
        ) as popen:
            toolchain.run_command({"name": "echo", "argv": ["echo", "1"]}, self.tmp)
        self.assertEqual(popen.call_args.kwargs["env"], {"HTTPS_PROXY": "http://a"})

    def test_run_command_inherits_env_off_windows(self) -> None:
        with mock.patch.object(toolchain.os, "name", "posix"), mock.patch.object(
            toolchain.subprocess, "Popen", return_value=self._fake_proc()
        ) as popen:
            toolchain.run_command({"name": "echo", "argv": ["echo", "1"]}, self.tmp)
        self.assertIsNone(popen.call_args.kwargs["env"])

    def test_child_env_merges_command_variables(self) -> None:
        with mock.patch.object(toolchain.os, "name", "posix"), mock.patch.object(
            toolchain.os, "environ", {"BASE": "1"}
        ):
            child = toolchain._child_env({"EXTRA": "2"})
            mixed = toolchain._child_env({"BASE": "new"})
        self.assertEqual(child, {"BASE": "1", "EXTRA": "2"})
        self.assertEqual(mixed, {"BASE": "new"})

    def test_docker_wrap_passes_command_env_into_container(self) -> None:
        argv = toolchain._docker_wrap(
            [sys.executable, "-m", "pytest"],
            self.tmp,
            "python:3.12-slim",
            {"SEMA_MODE": "check"},
        )
        self.assertIn("-e", argv)
        self.assertIn("SEMA_MODE=check", argv)
        self.assertLess(argv.index("SEMA_MODE=check"), argv.index("python:3.12-slim"))
        self.assertEqual(argv[-3:], ["python", "-m", "pytest"])


class EnvironmentFailureTest(unittest.TestCase):
    """Сбой окружения при ненулевом коде — infra, провал тестов — fail."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sema-infra-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _run(self, *, out: str = "", err: str = "", code: int = 1) -> dict:
        proc = mock.Mock(returncode=code)
        proc.communicate.return_value = (out, err)
        godot = plugins.plugin("godot").module
        command = {
            "name": "Prototype/build.ps1 (гейты godot)",
            "argv": ["pwsh", "-File", "build.ps1"],
            "kind": "test",
            "infra_markers": list(godot.GODOT_INFRA_MARKERS),
            "fail_markers": list(godot.GODOT_FAIL_MARKERS),
        }
        with mock.patch.object(toolchain, "load_config", return_value={}), mock.patch.object(
            toolchain.subprocess, "Popen", return_value=proc
        ):
            return toolchain.run_command(command, self.tmp)

    def test_missing_export_templates_is_infra(self) -> None:
        result = self._run(
            err="ERROR: Cannot export project with preset \"Web\" due to configuration errors:\n"
            "No export template found at expected path: .godot_appdata/export_templates\n"
        )
        self.assertEqual(result["status"], "infra")
        self.assertEqual(toolchain.classify([result]), "infra")

    def test_start_process_failure_is_infra(self) -> None:
        result = self._run(
            err="Start-Process : This command cannot be run due to the error: "
            "The system cannot find the file specified.\n"
        )
        self.assertEqual(result["status"], "infra")

    def test_script_error_is_fail(self) -> None:
        result = self._run(out="SCRIPT ERROR: Assertion failed at tests/test_sim.gd:12\n")
        self.assertEqual(result["status"], "fail")
        self.assertEqual(toolchain.classify([result]), "fail")

    def test_missing_marker_is_fail(self) -> None:
        result = self._run(
            err="Flow tests failed: missing markers [FLOW_OK] (log: test_flow.log).\n"
        )
        self.assertEqual(result["status"], "fail")


class TimeoutTreeTest(unittest.TestCase):
    """Таймаут run_command должен гасить всё дерево процессов, а не оболочку."""

    PARENT = (
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "with open(sys.argv[1], 'w', encoding='utf-8') as handle:\n"
        "    handle.write(str(child.pid))\n"
        "time.sleep(120)\n"
    )

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sema-tree-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _alive(self, pid: int) -> bool:
        if os.name == "nt":
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel32.OpenProcess(0x1000, 0, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return True
        # Зомби уже мёртв: его просто не успел забрать родитель.
        return not stat.rsplit(")", 1)[-1].strip().startswith("Z")

    def test_timeout_kills_child_tree(self) -> None:
        pidfile = self.tmp / "child.pid"
        command = {
            "name": "tree",
            "argv": [sys.executable, "-c", self.PARENT, str(pidfile)],
            "kind": "test",
        }
        with mock.patch.object(toolchain, "load_config", return_value={}):
            result = toolchain.run_command(command, self.tmp, timeout=3)
        self.assertEqual(result["code"], 124)
        self.assertEqual(result["status"], "infra")
        self.assertTrue(pidfile.exists(), "дочерний процесс не успел записать pid")
        pid = int(pidfile.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 5
        while self._alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(self._alive(pid), "дочерний процесс пережил таймаут")


class RawGatesLogTest(unittest.TestCase):
    """Raw gate output must reach the report, not only the last lines."""

    def _result(self, *, raw_log: bool, lines: int = 60) -> dict:
        return {
            "name": "Prototype/build.ps1 (гейты godot)",
            "argv": ["pwsh", "-File", "Prototype/build.ps1"],
            "kind": "test",
            "code": 0,
            "out": "\n".join(f"RAW-LINE-{index:03d}" for index in range(1, lines + 1)) + "\n",
            "err": "",
            "status": "pass",
            "note": "",
            "sandbox": "subprocess",
            "raw_log": raw_log,
        }

    def test_raw_log_keeps_first_lines(self) -> None:
        body = cli.render_results([self._result(raw_log=True)], "pass")
        self.assertIn("RAW-LINE-001", body)
        self.assertIn("RAW-LINE-060", body)
        self.assertNotIn("пропущено", body)

    def test_tail_used_without_raw_log(self) -> None:
        body = cli.render_results([self._result(raw_log=False)], "pass")
        self.assertNotIn("RAW-LINE-001", body)
        self.assertIn("RAW-LINE-060", body)

    def test_raw_log_truncated_by_line_limit(self) -> None:
        total = toolchain.RAW_LOG_MAX_LINES + 300
        body = cli.render_results([self._result(raw_log=True, lines=total)], "pass")
        self.assertIn("RAW-LINE-001", body)
        self.assertNotIn(f"RAW-LINE-{total:03d}", body)
        self.assertIn("усечено: скрыто 300 строк", body)

    def test_raw_log_truncated_by_char_limit(self) -> None:
        result = self._result(raw_log=True, lines=10)
        result["out"] = "\n".join("X" * 5000 for _ in range(10)) + "\n"
        body = cli.render_results([result], "pass")
        self.assertIn("усечено: скрыто 7 строк", body)
        self.assertEqual(body.count("X" * 5000), 3)


class ProjectLayoutTest(unittest.TestCase):
    """The repository itself must stay a godot project with a nested manifest."""

    def test_repo_root_is_detected_as_godot(self) -> None:
        root = Path(__file__).resolve().parents[4]
        if not (root / "Prototype" / "project.godot").is_file():
            self.skipTest("repository has no nested Prototype/project.godot")
        self.assertEqual(toolchain.detect_stack(root), "godot")


class GodotAnalyzeTest(unittest.TestCase):
    """Анализ init видит godot-проект в подкаталоге и его гейты build.ps1."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sema-analyze-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _godot_project(self) -> None:
        project = self.tmp / "Prototype"
        project.mkdir(parents=True)
        (project / "project.godot").write_text("[application]\n", encoding="utf-8")
        (project / "build.ps1").write_text("Write-Output 'GATE_OK'\n", encoding="utf-8")
        engine = self.tmp / "tools" / "godot-4.7.2"
        engine.mkdir(parents=True)
        (engine / "Godot_v4.7.2-stable_win64_console.exe").write_bytes(b"")

    def test_nested_godot_tests_are_build_ps1_gates(self) -> None:
        self._godot_project()
        with mock.patch.object(toolchain, "_powershell", return_value=["powershell"]):
            result = analyze.analyze(self.tmp)
        self.assertEqual(result["stack"], "godot")
        self.assertEqual(result["tests"]["framework"], "гейты godot")
        self.assertIn("Prototype/build.ps1", result["tests"]["command"])
        text = analyze.render_analysis(result)
        self.assertIn("Prototype/build.ps1", text)
        self.assertNotIn("Тесты: не найдены", text)
        self.assertNotIn("addons/gut", text)

    def test_analyze_matches_test_commands(self) -> None:
        self._godot_project()
        with mock.patch.object(toolchain, "_powershell", return_value=["pwsh"]):
            result = analyze.analyze(self.tmp)
            stack = toolchain.detect_stack(self.tmp)
            commands = toolchain.test_commands(self.tmp, stack)
        self.assertEqual(stack, result["stack"])
        gates = [cmd for cmd in commands if "build.ps1" in cmd["name"]]
        self.assertEqual(len(gates), 1)
        self.assertIn("Prototype/build.ps1", gates[0]["name"])
        self.assertTrue(result["tests"]["command"].startswith("pwsh "))
        self.assertIn("Prototype/build.ps1", result["tests"]["command"])

    def test_analyze_gates_need_bundle(self) -> None:
        project = self.tmp / "Prototype"
        project.mkdir(parents=True)
        (project / "project.godot").write_text("[application]\n", encoding="utf-8")
        (project / "build.ps1").write_text("Write-Output 'GATE_OK'\n", encoding="utf-8")
        with mock.patch.object(toolchain, "_powershell", return_value=["powershell"]):
            result = analyze.analyze(self.tmp)
        self.assertEqual(result["tests"]["framework"], "")
        self.assertEqual(result["tests"]["command"], "")

    def test_analyze_gates_need_shell(self) -> None:
        self._godot_project()
        with mock.patch.object(toolchain, "_powershell", return_value=None):
            result = analyze.analyze(self.tmp)
        self.assertEqual(result["tests"]["framework"], "")
        self.assertEqual(result["tests"]["command"], "")

    def test_analyze_finds_gut_inside_nested_project(self) -> None:
        project = self.tmp / "Prototype"
        project.mkdir(parents=True)
        (project / "project.godot").write_text("[application]\n", encoding="utf-8")
        (project / "addons" / "gut").mkdir(parents=True)
        with mock.patch.object(toolchain, "_powershell", return_value=["powershell"]):
            result = analyze.analyze(self.tmp)
        self.assertEqual(result["tests"]["framework"], "gut")
        self.assertIn("--path Prototype", result["tests"]["command"])

    def test_godot_without_build_ps1_has_no_gates(self) -> None:
        project = self.tmp / "Prototype"
        project.mkdir(parents=True)
        (project / "project.godot").write_text("[application]\n", encoding="utf-8")
        with mock.patch.object(toolchain, "_powershell", return_value=["powershell"]):
            result = analyze.analyze(self.tmp)
        self.assertEqual(result["tests"]["framework"], "")
        self.assertEqual(result["tests"]["command"], "")


class StepAgentTest(unittest.TestCase):
    def test_builtin_worker_and_tester(self) -> None:
        self.assertEqual(wf.step_agent({"id": "worker", "kind": "worker"}), "sema-worker")
        self.assertEqual(wf.step_agent({"id": "test_writer", "kind": "worker"}), "sema-tester")

    def test_explicit_agent_wins(self) -> None:
        step = {"id": "design", "kind": "review", "agent": "sema-designer"}
        self.assertEqual(wf.step_agent(step), "sema-designer")

    def test_custom_step_uses_own_agent(self) -> None:
        self.assertEqual(wf.step_agent({"id": "migracija", "kind": "custom"}), "sema-migracija")

    def test_orchestrator_has_no_agent(self) -> None:
        step = {"id": "criteria", "kind": "orchestrator", "phase": "criteria"}
        self.assertEqual(wf.step_agent(step), "")


class NextActionTest(unittest.TestCase):
    def test_intake_needs_user(self) -> None:
        action = next_action({"stage": "intake", "flags": {"tests": None}, "id": "t"})
        self.assertTrue(action["needs_user"])

    def test_worker_mentions_context(self) -> None:
        action = next_action({"stage": "worker", "attempt": 2, "flags": {"tests": True}, "id": "t"})
        self.assertIn("context/attempt-2.md", action["action"])

    def test_worker_mentions_chosen_profile(self) -> None:
        action = next_action(
            {"stage": "worker", "attempt": 1, "flags": {}, "id": "t", "agent": "godot-worker"}
        )
        self.assertIn("sema-worker", action["action"])
        self.assertIn("agents/profiles/godot-worker.md", action["action"])

    def test_worker_without_profile_has_no_profile_path(self) -> None:
        action = next_action({"stage": "worker", "attempt": 1, "flags": {}, "id": "t"})
        self.assertNotIn("agents/profiles/", action["action"])

    def test_linter_command(self) -> None:
        action = next_action({"stage": "linter", "flags": {"tests": True}, "id": "t"})
        self.assertIn("lint t", action["command"])

    def test_audit_command_requires_verdict(self) -> None:
        action = next_action({"stage": "audit", "flags": {"tests": False}, "id": "t"})
        self.assertIn("--section audit", action["command"])
        self.assertIn("--verdict ok", action["command"])
        self.assertIn("--verdict fail", action["hint"])

    def test_done_stage(self) -> None:
        action = next_action({"stage": "done", "flags": {}, "id": "t"})
        self.assertFalse(action["needs_user"])

    def test_failed_status_needs_user(self) -> None:
        action = next_action(
            {"stage": "linter", "status": "failed", "flags": {}, "id": "t", "attempt": 3}
        )
        self.assertTrue(action["needs_user"])
        self.assertIn("fork", action["command"])

    def test_blocked_status_needs_user(self) -> None:
        action = next_action(
            {"stage": "linter", "status": "blocked", "flags": {}, "id": "t", "attempt": 1}
        )
        self.assertTrue(action["needs_user"])
        self.assertIn("sandbox", action["command"])


if __name__ == "__main__":
    unittest.main()
