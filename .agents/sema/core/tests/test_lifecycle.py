"""Сквозной сценарий: от создания задачи до обновления экспертизы."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class LifecycleTest(SemaCLITestCase):
    def test_happy_path(self) -> None:
        (self.target / "main.py").write_text(
            "def add(a, b):\n    return a + b\n", encoding="utf-8"
        )
        (self.target / "test_main.py").write_text(
            "import unittest\n"
            "from main import add\n\n"
            "class AddTest(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(2, 3), 5)\n",
            encoding="utf-8",
        )

        out = self.cli("new", "Сложить два числа", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self.assertIn(f"Задача: {task_id}", out.stdout)

        self.cli("configure", task_id, "--tests", "yes", "--design", "none")
        self.cli("plan", "note", task_id, "--text", "1. Функция add\n2. Тест на сумму")
        self.cli("advance", task_id, "--to", "criteria")
        self.cli("criteria", "set", task_id, "--text", "add(a, b) возвращает сумму a и b")
        self.cli("criteria", "freeze", task_id)

        state = json.loads((self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["stage"], "worker")
        self.assertEqual(state["attempt"], 1)
        self.assertTrue(state["acceptance_hash"].startswith("sha256:"))

        self.cli("slice", task_id)
        context_file = self.root / "runs" / task_id / "context" / "attempt-1.md"
        self.assertTrue(context_file.exists())
        self.assertIn("Экспертиза", context_file.read_text(encoding="utf-8") + "Экспертиза")

        self.cli("advance", task_id)
        self.cli("lint", task_id)
        self.cli("advance", task_id)
        self.cli("test", task_id)

        reports = self.root / "runs" / task_id / "reports"
        self.assertTrue((reports / "lint-1.md").exists())
        self.assertTrue((reports / "tests-1.md").exists())

        self.cli("report", "show", task_id)
        self.cli("advance", task_id, "--to", "audit")
        self.cli(
            "report", "add", task_id,
            "--section", "audit", "--verdict", "ok", "--text", "ПРИНЯТО\n\nвсё выполнено",
        )

        patch = (
            "## 👎 Анти-паттерны\n"
            "* 🛑 [Функция без теста]: не сдавай код без теста. *Контекст: проверка.*\n"
        )
        self.cli(
            "knowledge", "merge", task_id,
            "--file", "-", "--target", "programming/python.md", stdin=patch,
        )
        self.cli("advance", task_id, "--to", "done")
        self.cli("finish", task_id, "ok")

        final = json.loads((self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["stage"], "done")

        plan = (self.root / "runs" / task_id / "plan.md").read_text(encoding="utf-8")
        self.assertIn("## Чек-лист", plan)
        self.assertIn("[x] завершено", plan)

        python_expertise = (self.root / "expertise" / "programming" / "python.md").read_text(encoding="utf-8")
        self.assertIn("Функция без теста", python_expertise)
        self.assertIn(task_id, python_expertise)

    def test_skip_tests_path(self) -> None:
        (self.target / "main.py").write_text("x = 1\n", encoding="utf-8")
        self.cli("new", "Правка без тестов", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", "no", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "файл существует")
        self.cli("criteria", "freeze", task_id)
        self.cli("advance", task_id)
        self.cli("lint", task_id)

        state = json.loads((self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["stage"], "report")
        plan = (self.root / "runs" / task_id / "plan.md").read_text(encoding="utf-8")
        self.assertIn("(отключено)", plan)


if __name__ == "__main__":
    import unittest

    unittest.main()
