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
        plan_text = (self.root / "runs" / task_id / "plan.md").read_text(encoding="utf-8")
        self.assertIn("создана", plan_text)
        self.assertIn("заметка", plan_text)
        self.assertNotIn("`note`", plan_text)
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


class RegistryStatsTest(SemaCLITestCase):
    """Профиль рабочего шага фиксируется в задаче, а `finish` двигает статистику."""

    def prepare(self, *, domain: str | None = None, stack: str = "python") -> str:
        (self.target / "main.py").write_text("x = 1\n", encoding="utf-8")
        args = ["new", "Сложить два числа", "--target", self.target, "--stack", stack]
        if domain:
            args += ["--domain", domain]
        self.cli(*args)
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", "no", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "код работает")
        self.cli("criteria", "freeze", task_id)
        return task_id

    def state(self, task_id: str) -> dict:
        path = self.root / "runs" / task_id / "state.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def stats(self, agent_id: str) -> dict | None:
        path = self.root / "agents" / "registry.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for agent in data["agents"]:
            if agent["id"] == agent_id:
                return agent.get("stats")
        return None

    def test_worker_step_records_profile(self) -> None:
        task_id = self.prepare()
        state = self.state(task_id)
        self.assertEqual(state["stage"], "worker")
        self.assertEqual(state["agent"], "general-worker")
        plan = (self.root / "runs" / task_id / "plan.md").read_text(encoding="utf-8")
        self.assertIn("general-worker", plan)

    def test_finish_ok_bumps_success(self) -> None:
        task_id = self.prepare()
        self.cli("finish", task_id, "ok")
        self.assertEqual(
            self.stats("general-worker"), {"runs": 1, "success": 1, "fail": 0}
        )

    def test_finish_fail_bumps_fail(self) -> None:
        task_id = self.prepare()
        self.cli("finish", task_id, "fail", expect=1)
        self.assertEqual(
            self.stats("general-worker"), {"runs": 1, "success": 0, "fail": 1}
        )

    def test_matched_profile_gets_stats(self) -> None:
        prompt = "Роль: писать Python-код и тесты, минимальный диф, без секретов в логах.\n"
        self.cli(
            "registry", "add", "py-worker",
            "--name", "Python-воркер",
            "--domain", "programming",
            "--stack", "python",
            "--file", "-",
            stdin=prompt,
            expect=0,
        )
        task_id = self.prepare(domain="programming")
        self.assertEqual(self.state(task_id)["agent"], "py-worker")
        self.cli("finish", task_id, "ok")
        self.assertEqual(self.stats("py-worker")["success"], 1)
        self.assertEqual(self.stats("general-worker")["runs"], 0)

    def test_stack_profile_from_neighbor_domain_is_used(self) -> None:
        prompt = "Роль: писать Godot/GDScript-код, минимальный диф, без секретов в логах.\n"
        self.cli(
            "registry", "add", "godot-worker",
            "--name", "Godot-воркер",
            "--domain", "game",
            "--stack", "godot",
            "--tags", "godot",
            "--file", "-",
            stdin=prompt,
            expect=0,
        )
        task_id = self.prepare(domain="programming", stack="godot")
        self.assertEqual(self.state(task_id)["agent"], "godot-worker")
        self.cli("finish", task_id, "ok")
        self.assertEqual(self.stats("godot-worker")["success"], 1)
        self.assertEqual(self.stats("general-worker")["runs"], 0)

    def test_registry_match_pins_profile_to_task(self) -> None:
        prompt = "Роль: писать Python-код и тесты, минимальный диф, без секретов в логах.\n"
        self.cli(
            "registry", "add", "py-worker",
            "--name", "Python-воркер",
            "--domain", "programming",
            "--stack", "python",
            "--file", "-",
            stdin=prompt,
            expect=0,
        )
        (self.target / "main.py").write_text("x = 1\n", encoding="utf-8")
        self.cli(
            "new", "Сложить два числа",
            "--target", self.target, "--stack", "python", "--domain", "programming",
        )
        task_id = self.only_task()
        out = self.cli(
            "registry", "match",
            "--domain", "programming", "--stack", "python", "--task", task_id,
        )
        self.assertIn("py-worker", out.stdout)
        self.assertEqual(self.state(task_id)["agent"], "py-worker")

        self.cli("configure", task_id, "--tests", "no", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "код работает")
        self.cli("criteria", "freeze", task_id)
        self.assertEqual(self.state(task_id)["agent"], "py-worker")

        self.cli("finish", task_id, "ok")
        self.assertEqual(self.stats("py-worker")["success"], 1)


if __name__ == "__main__":
    import unittest

    unittest.main()
