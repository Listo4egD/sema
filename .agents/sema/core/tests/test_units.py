"""Юнит-тесты чистых функций: экспертиза, реестр, инструменты."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

import expertise  # noqa: E402
import paths  # noqa: E402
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
