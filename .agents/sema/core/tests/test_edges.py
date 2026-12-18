"""Граничные случаи: неоднозначность задачи, переходы, лимит попыток, провал линтера."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class EdgeCaseTest(SemaCLITestCase):
    def reach_audit(self, title: str = "Аудит") -> str:
        (self.target / "main.py").write_text("x = 1\n", encoding="utf-8")
        self.cli("new", title, "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", "no", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "код работает")
        self.cli("criteria", "freeze", task_id)
        for _ in range(3):
            self.cli("advance", task_id)
        return task_id

    def test_ambiguous_continue_requires_id(self) -> None:
        self.cli("new", "Задача один", "--target", self.target, "--stack", "python")
        self.cli("new", "Задача два", "--target", self.target, "--stack", "python")
        first = self.task_ids()[0]
        self.cli("configure", first, "--tests", "no", "--design", "none")
        second = [item for item in self.task_ids() if item != first][0]
        self.cli("configure", second, "--tests", "no", "--design", "none")

        result = self.cli("next", expect=None)
        self.assertEqual(result.returncode, 4)
        self.assertIn("Несколько активных задач", result.stdout)

        self.cli("criteria", "set", first, "--text", "готово")
        self.cli("criteria", "freeze", first)
        self.cli("parallel", "start", first, "--mode", "sequential")
        explicit = self.cli("next", first, expect=0)
        self.assertIn(f"Задача: {first}", explicit.stdout)

    def test_status_without_id_lists_all(self) -> None:
        self.cli("new", "Задача один", "--target", self.target, "--stack", "python")
        self.cli("new", "Задача два", "--target", self.target, "--stack", "python")
        out = self.cli("status", expect=0)
        self.assertIn("← последняя", out.stdout)
        for task_id in self.task_ids():
            self.assertIn(task_id, out.stdout)

    def test_invalid_transition_rejected(self) -> None:
        self.cli("new", "Плохой переход", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        result = self.cli("advance", task_id, "--to", "done", expect=None)
        self.assertEqual(result.returncode, 5)
        self.assertIn("Недопустимый переход", result.stderr)

    def test_retry_limit(self) -> None:
        (self.target / "main.py").write_text("x = 1\n", encoding="utf-8")
        self.cli("new", "Лимит попыток", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", "no", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "ok")
        self.cli("criteria", "freeze", task_id)

        self.cli("retry", task_id, "--text", "патч 1", expect=0)
        self.cli("retry", task_id, "--text", "патч 2", expect=0)
        result = self.cli("retry", task_id, "--text", "патч 3", expect=None)
        self.assertEqual(result.returncode, 5)
        self.assertIn("Попытки исчерпаны", result.stderr)

        state = json.loads((self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["status"], "failed")

    def test_lint_failure_keeps_stage_and_writes_report(self) -> None:
        (self.target / "broken.py").write_text("def broken(:\n", encoding="utf-8")
        self.cli("new", "Сломанный файл", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", "no", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "код компилируется")
        self.cli("criteria", "freeze", task_id)
        self.cli("advance", task_id)

        result = self.cli("lint", task_id, expect=None)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

        state = json.loads((self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["stage"], "linter")
        self.assertTrue((self.root / "runs" / task_id / "reports" / "lint-1.md").exists())

        self.cli("retry", task_id, "--text", "## 👎 Анти-паттерны\n* 🛑 [Синтаксис]: закрой скобку.")
        state = json.loads((self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["stage"], "worker")
        self.assertEqual(state["attempt"], 2)
        self.assertTrue((self.root / "runs" / task_id / "patches" / "attempt-2.md").exists())

    def test_audit_without_verdict_is_rejected(self) -> None:
        task_id = self.reach_audit("Аудит без вердикта")
        result = self.cli(
            "report", "add", task_id,
            "--section", "audit", "--text", "ПРИНЯТО",
            expect=None,
        )
        self.assertEqual(result.returncode, 5)
        self.assertIn("--verdict", result.stderr)
        self.assertFalse((self.root / "runs" / task_id / "reports" / "audit.md").exists())

    def test_audit_fail_returns_to_worker_with_next_attempt(self) -> None:
        task_id = self.reach_audit("Аудит с провалом")
        out = self.cli(
            "report", "add", task_id,
            "--section", "audit", "--verdict", "fail", "--text", "НЕ ПРИНЯТО",
        ).stdout
        state = json.loads((self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["stage"], "worker")
        self.assertEqual(state["status"], "active")
        self.assertEqual(state["attempt"], 2)
        self.assertTrue((self.root / "runs" / task_id / "reports" / "audit.md").exists())
        self.assertTrue((self.root / "runs" / task_id / "patches" / "attempt-2.md").exists())
        self.assertIn("попытка 2", out)

    def test_doctor_reports_unstarted_tasks_and_install_temp_dirs(self) -> None:
        self.cli("new", "Задача в очереди", "--target", self.target, "--stack", "python")
        (self.root.parent / ".sema-upgrade-test").mkdir()
        out = self.cli("doctor", expect=0).stdout
        self.assertIn("не начато 1", out)
        self.assertIn("intake, попытка 0", out)
        self.assertIn(".sema-upgrade-test", out)

    def test_knowledge_merge_rejects_empty_patch(self) -> None:
        self.cli("new", "Пустой патч", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        result = self.cli("knowledge", "merge", task_id, "--file", "-", stdin="   ", expect=None)
        self.assertEqual(result.returncode, 5)
        self.assertIn("нет правил", result.stderr)

    def test_knowledge_merge_dedupes_and_bumps_weight(self) -> None:
        self.cli("new", "Дедупликация", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        patch = (
            "## 👎 Анти-паттерны\n"
            "* 🛑 [Магия]: не используй магические числа. *Контекст: тест.*\n"
        )
        self.cli("knowledge", "merge", task_id, "--file", "-", "--target", "programming/go.md", stdin=patch)
        self.cli("knowledge", "merge", task_id, "--file", "-", "--target", "programming/go.md", stdin=patch)

        text = (self.root / "expertise" / "programming" / "go.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("[Магия]"), 1)
        self.assertIn("вес 2", text)
        index = (self.root / "expertise" / "index.md").read_text(encoding="utf-8")
        self.assertIn("programming/go.md", index)

    def test_knowledge_compact_moves_overflow_to_archive(self) -> None:
        path = self.root / "expertise" / "programming" / "huge.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        rules = "".join(f"* Правило {index}: конкретное действие номер {index}.\n" for index in range(125))
        path.write_text(
            "# Экспертиза: huge\n\n## 👍 Практики\n" + rules + "\n## 👎 Анти-паттерны\n",
            encoding="utf-8",
        )

        result = self.cli("knowledge", "compact", "--target", "programming/huge.md")

        self.assertIn("в архив", result.stdout)
        text = path.read_text(encoding="utf-8")
        self.assertLessEqual(len([line for line in text.splitlines() if line.startswith("* ")]), 102)
        archive = self.root / "expertise" / ".archive" / "programming" / "huge.md"
        self.assertTrue(archive.exists(), result.stdout)
        self.assertIn("Правило", archive.read_text(encoding="utf-8"))
        self.cli("knowledge", "check")


if __name__ == "__main__":
    import unittest

    unittest.main()
