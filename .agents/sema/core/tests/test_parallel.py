"""Параллельный режим: вопрос перед работой, план, принудительный sequential."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class ParallelTest(SemaCLITestCase):
    def ready_task(self, *, tests: str = "yes") -> str:
        self.cli("new", "Задача", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", tests, "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "готово")
        self.cli("criteria", "freeze", task_id)
        return task_id

    def state(self, task_id: str) -> dict:
        return json.loads(
            (self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8")
        )

    def test_next_asks_about_mode_before_worker(self) -> None:
        task_id = self.ready_task()
        result = self.cli("next", task_id, expect=None)
        self.assertEqual(result.returncode, 4)
        self.assertIn("последовательно", result.stdout)
        self.assertIn("параллельно", result.stdout)
        self.assertFalse(self.state(task_id)["execution"]["decided"])

    def test_parallel_without_plan_is_forced_sequential(self) -> None:
        task_id = self.ready_task()
        out = self.cli("parallel", "start", task_id, "--mode", "parallel", expect=0)
        self.assertIn("недоступен", out.stdout)
        execution = self.state(task_id)["execution"]
        self.assertEqual(execution["mode"], "sequential")
        self.assertTrue(execution["decided"])

    def test_plan_enables_parallel(self) -> None:
        task_id = self.ready_task()
        plan = "- анализ: `src/a.py`, `src/b.py`\n- линтер: `src/`\n"
        self.cli("parallel", "plan", task_id, "--file", "-", stdin=plan, expect=0)
        out = self.cli("parallel", "start", task_id, "--mode", "parallel", expect=0)
        self.assertIn("parallel", out.stdout)
        execution = self.state(task_id)["execution"]
        self.assertEqual(execution["mode"], "parallel")
        self.assertTrue(execution["decided"])
        self.assertEqual(len(execution["plan"]["stages"]), 2)

    def test_plan_requires_two_stages(self) -> None:
        task_id = self.ready_task()
        result = self.cli(
            "parallel", "plan", task_id, "--file", "-", stdin="- один этап\n", expect=None
        )
        self.assertEqual(result.returncode, 5)
        self.assertIn("минимум 2", result.stderr)

    def test_ready_lists_read_only_steps(self) -> None:
        task_id = self.ready_task(tests="yes")
        self.cli("advance", task_id, expect=0)
        out = self.cli("parallel", "ready", task_id, expect=0)
        self.assertIn("linter", out.stdout)
        self.assertNotIn("worker", out.stdout)


if __name__ == "__main__":
    import unittest

    unittest.main()
