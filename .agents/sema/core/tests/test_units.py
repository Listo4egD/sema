"""Юнит-тесты чистых функций: экспертиза, реестр, инструменты."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

import expertise  # noqa: E402
import registry  # noqa: E402
import toolchain  # noqa: E402
from state import next_action  # noqa: E402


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


class RegistryTest(unittest.TestCase):
    def test_general_worker_matches_any_domain(self) -> None:
        agent = registry.match("programming", "php")
        self.assertIsNotNone(agent)
        self.assertEqual(agent["id"], "general-worker")

    def test_match_unknown_domain_still_generic(self) -> None:
        self.assertIsNotNone(registry.match("design"))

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


class NextActionTest(unittest.TestCase):
    def test_intake_needs_user(self) -> None:
        action = next_action({"stage": "intake", "flags": {"tests": None}, "id": "t"})
        self.assertTrue(action["needs_user"])

    def test_worker_mentions_context(self) -> None:
        action = next_action({"stage": "worker", "attempt": 2, "flags": {"tests": True}, "id": "t"})
        self.assertIn("context/attempt-2.md", action["action"])

    def test_linter_command(self) -> None:
        action = next_action({"stage": "linter", "flags": {"tests": True}, "id": "t"})
        self.assertIn("lint t", action["command"])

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
