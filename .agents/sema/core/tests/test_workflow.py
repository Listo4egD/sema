"""Воркфлоу: создание из описания, смена, снимок в задаче."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class WorkflowTest(SemaCLITestCase):
    def create(self, name: str = "Быстрый", text: str = "анализ -> правка кода -> линтер -> тесты -> ревью") -> None:
        self.cli("workflow", "set", "--name", name, "--id", "fast", "--text", text)

    def test_builtin_workflow_is_available(self) -> None:
        out = self.cli("workflow", "list", expect=0)
        self.assertIn("default", out.stdout)
        self.assertIn("активный", out.stdout)

    def test_create_from_text_wraps_head_and_tail(self) -> None:
        self.create()
        spec = json.loads((self.root / "workflows" / "fast.json").read_text(encoding="utf-8"))
        ids = [step["id"] for step in spec["steps"]]
        self.assertEqual(ids[:2], ["intake", "criteria"])
        self.assertEqual(ids[-1], "done")
        self.assertIn("report", ids)
        self.assertIn("audit", ids)
        workers = [
            step for step in spec["steps"]
            if step.get("kind") == "worker" and step.get("attempts")
        ]
        self.assertEqual(len(workers), 1)
        kinds = {step["kind"] for step in spec["steps"]}
        self.assertTrue({"orchestrator", "worker", "check", "review"} <= kinds)

    def test_reserved_route_id_rejected(self) -> None:
        result = self.cli(
            "workflow", "set", "--name", "Подмена", "--id", "design",
            "--text", "код -> тесты", expect=None,
        )
        self.assertEqual(result.returncode, 5)
        self.assertIn("зарезервирован", result.stderr)

    def test_create_generates_agents_for_custom_steps(self) -> None:
        self.create()
        text = (self.tmp / ".opencode" / "agents" / "sema-analiz.md").read_text(encoding="utf-8")
        self.assertIn("только чтение", text)
        self.assertTrue((self.tmp / ".claude" / "agents" / "sema-analiz.md").exists())

    def test_generated_custom_agent_can_edit_but_reviewer_cannot(self) -> None:
        self.create(text="анализ -> правка кода -> миграция данных")
        custom = (
            self.tmp / ".opencode" / "agents" / "sema-migracija-dannyh.md"
        ).read_text(encoding="utf-8")
        custom_header = custom.split("---", 2)[1]
        self.assertIn("- action: edit", custom_header)
        self.assertIn("effect: allow", custom_header)

        reviewer = (
            self.tmp / ".opencode" / "agents" / "sema-analiz.md"
        ).read_text(encoding="utf-8")
        reviewer_header = reviewer.split("---", 2)[1]
        self.assertIn("- action: edit", reviewer_header)
        self.assertIn("effect: deny", reviewer_header)

    def test_use_and_new_with_workflow(self) -> None:
        self.create()
        self.cli("workflow", "use", "Быстрый", expect=0)
        self.cli("new", "Задача по быстрому", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        state = json.loads(
            (self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["workflow"]["id"], "fast")
        self.assertEqual(state["stage"], "intake")

    def test_switch_only_before_worker(self) -> None:
        self.create()
        self.cli("new", "Смена воркфлоу", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", "no", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "готово")
        self.cli("criteria", "freeze", task_id)

        denied = self.cli("workflow", "apply", task_id, "Быстрый", expect=None)
        self.assertEqual(denied.returncode, 5)
        self.assertIn("до первого рабочего шага", denied.stderr)

        forced = self.cli("workflow", "apply", task_id, "Быстрый", "--force", expect=0)
        self.assertIn("Быстрый", forced.stdout)
        state = json.loads(
            (self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["workflow"]["id"], "fast")

    def test_invalid_workflow_rejected(self) -> None:
        result = self.cli("workflow", "set", "--name", "Пусто", "--text", "план", expect=None)
        self.assertEqual(result.returncode, 5)
        self.assertIn("нет ни одного шага", result.stderr)

    def test_validate_rejects_workflow_without_audit_or_knowledge(self) -> None:
        workflows = self.root / "workflows"
        workflows.mkdir(parents=True, exist_ok=True)
        bad = {
            "version": 1,
            "id": "bad",
            "title": "Без аудита",
            "source": "user",
            "steps": [
                {"id": "intake", "kind": "orchestrator", "phase": "intake", "title": "старт"},
                {"id": "criteria", "kind": "orchestrator", "phase": "criteria", "title": "критерии"},
                {"id": "worker", "kind": "worker", "title": "код", "attempts": True},
                {"id": "report", "kind": "orchestrator", "phase": "report", "title": "отчёт"},
                {"id": "done", "kind": "orchestrator", "phase": "done", "title": "готово"},
            ],
        }
        (workflows / "bad.json").write_text(
            json.dumps(bad, ensure_ascii=False), encoding="utf-8"
        )
        out = self.cli("workflow", "validate", "bad", expect=None)
        self.assertEqual(out.returncode, 1)
        self.assertIn("audit", out.stdout)
        self.assertIn("knowledge", out.stdout)


if __name__ == "__main__":
    import unittest

    unittest.main()
