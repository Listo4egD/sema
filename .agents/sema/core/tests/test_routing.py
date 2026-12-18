"""Маршрутизация: детерминированный выбор пресета, бюджеты и артефакты."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SEMA_SRC, SemaCLITestCase  # noqa: E402

sys.path.insert(0, str(SEMA_SRC / "core"))

import routing  # noqa: E402


class ClassifyTest(SemaCLITestCase):
    def test_presets_are_selected_by_signals(self) -> None:
        self.assertEqual(routing.classify("Поправь опечатку в тексте кнопки")["preset"], "tiny")
        self.assertEqual(routing.classify("Добавь API заказов")["preset"], "feature")
        self.assertEqual(routing.classify("Сделай экран профиля и UI")["preset"], "design")
        self.assertEqual(routing.classify("Разработай приложение с нуля")["preset"], "app")
        self.assertEqual(routing.classify("Добавь авторизацию через OAuth")["preset"], "risky")

    def test_risk_cannot_be_downgraded(self) -> None:
        decision = routing.classify("Поправь опечатку в форме авторизации")
        self.assertEqual(decision["preset"], "risky")
        self.assertEqual(decision["risk"], "high")

    def test_docs_do_not_escalate_to_design_or_app(self) -> None:
        cases = [
            "Актуализировать документацию проекта под текущий код: изменились герои и экран выбора",
            "Доактуализировать документацию: plan/core-mechanics.md и plan/mvp-and-next.md",
            "Написать документацию с нуля",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(routing.classify(text)["preset"], "feature")

    def test_short_docs_edit_is_tiny(self) -> None:
        self.assertEqual(routing.classify("Поправить README")["preset"], "tiny")

    def test_docs_with_ui_action_stays_design(self) -> None:
        decision = routing.classify("Добавить экран профиля и обновить документацию")
        self.assertEqual(decision["preset"], "design")

    def test_docs_risk_stays_risky(self) -> None:
        decision = routing.classify("Обновить документацию по доступам и секретам")
        self.assertEqual(decision["preset"], "risky")

    def test_app_creation_still_wins_over_docs(self) -> None:
        self.assertEqual(
            routing.classify("Создать приложение с нуля и документацию")["preset"], "app"
        )
        self.assertEqual(routing.classify("Сделай MVP")["preset"], "app")

    def test_budgets_grow_with_complexity(self) -> None:
        attempts = [
            routing.classify(text)["max_attempts"]
            for text in ("опечатка", "добавь метод", "сделай экран", "приложение с нуля", "oauth")
        ]
        self.assertEqual(attempts, sorted(attempts))
        self.assertEqual(routing.classify("Поправь опечатку")["context_lines"], 40)
        self.assertEqual(routing.classify("oauth")["context_lines"], 120)

    def test_description_contains_reason(self) -> None:
        line = routing.describe(routing.classify("Добавь API заказов"))
        self.assertIn("Маршрут:", line)
        self.assertIn("feature", line)


class AutoRouteTest(SemaCLITestCase):
    def test_new_auto_selects_route_and_budget(self) -> None:
        out = self.cli(
            "new", "Добавь API заказов", "--auto",
            "--target", self.target, "--stack", "python",
        )
        task_id = self.only_task()
        state = json.loads(
            (self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["route"]["preset"], "feature")
        self.assertEqual(state["workflow"]["id"], "feature")
        self.assertEqual(state["max_attempts"], 3)
        self.assertEqual(state["context_lines"], 80)
        self.assertIn("Маршрут:", out.stdout)
        self.assertIn("Бюджет:", out.stdout)

    def test_new_auto_and_workflow_are_mutually_exclusive(self) -> None:
        result = self.cli(
            "new", "Задача", "--auto", "--workflow", "default",
            "--target", self.target, expect=None,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_default_workflow_has_no_plan_step(self) -> None:
        self.cli("new", "Обычная задача", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        state = json.loads(
            (self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8")
        )
        ids = [step["id"] for step in state["workflow"]["steps"]]
        self.assertNotIn("plan", ids)
        self.assertEqual(ids[0], "intake")
        self.assertEqual(ids[1], "criteria")

    def test_presets_validate_and_keep_gates(self) -> None:
        out = self.cli("workflow", "validate", expect=0)
        for preset in ("tiny", "feature", "design", "app", "risky"):
            self.assertIn(f"{preset}: ок", out.stdout)

        design = self.cli("workflow", "show", "design", expect=0)
        self.assertLess(design.stdout.index("дизайн"), design.stdout.index("работа воркера"))
        self.assertIn("проверка дизайна", design.stdout)
        self.assertIn("аудит", design.stdout)

        tiny = self.cli("workflow", "show", "tiny", expect=0)
        self.assertIn("линтер", tiny.stdout)
        self.assertNotIn("запуск тестов", tiny.stdout)
        feature = self.cli("workflow", "show", "feature", expect=0)
        self.assertIn("запуск тестов", feature.stdout)

    def test_risky_route_cannot_be_downgraded_by_workflow_switch(self) -> None:
        self.cli(
            "new", "Добавь авторизацию через OAuth", "--auto",
            "--target", self.target, "--stack", "python",
        )
        task_id = self.only_task()
        result = self.cli(
            "workflow", "apply", task_id, "default", "--force", expect=None
        )
        self.assertEqual(result.returncode, 5)
        self.assertIn("Риск нельзя понизить", result.stderr)

    def test_auto_route_ignores_user_workflow_with_preset_id(self) -> None:
        workflows = self.root / "workflows"
        workflows.mkdir(parents=True, exist_ok=True)
        fake = {
            "version": 1,
            "id": "design",
            "title": "Подмена",
            "source": "user",
            "steps": [
                {"id": "intake", "kind": "orchestrator", "phase": "intake", "title": "старт"},
                {"id": "worker", "kind": "worker", "title": "код", "attempts": True},
                {"id": "done", "kind": "orchestrator", "phase": "done", "title": "итог"},
            ],
        }
        (workflows / "design.json").write_text(
            json.dumps(fake, ensure_ascii=False), encoding="utf-8"
        )
        self.cli(
            "new", "Сделай экран профиля", "--auto",
            "--target", self.target, "--stack", "python",
        )
        task_id = self.only_task()
        state = json.loads(
            (self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8")
        )
        ids = [step["id"] for step in state["workflow"]["steps"]]
        self.assertEqual(state["workflow"]["id"], "design")
        self.assertIn("design", ids)
        self.assertIn("design_review", ids)

    def test_design_route_runs_design_before_code(self) -> None:
        self.cli(
            "new", "Сделай экран профиля", "--auto",
            "--target", self.target, "--stack", "python",
        )
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", "no", "--design", "manual")
        self.cli("criteria", "set", task_id, "--text", "экран открывается")
        self.cli("criteria", "freeze", task_id)

        state = json.loads(
            (self.root / "runs" / task_id / "state.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["stage"], "design")

        design = self.cli("next", task_id, expect=0)
        self.assertIn("--section design", design.stdout)
        self.cli(
            "report", "add", task_id, "--section", "design",
            "--text", "Экран профиля: аватар, имя, кнопка выхода.",
        )
        self.cli("advance", task_id)
        review = self.cli("next", task_id, expect=0)
        self.assertIn("--section design-review", review.stdout)


class ArtifactTest(SemaCLITestCase):
    def test_slice_injects_design_artifacts(self) -> None:
        self.cli(
            "new", "Сделай экран профиля", "--auto",
            "--target", self.target, "--stack", "python",
        )
        task_id = self.only_task()
        self.cli(
            "report", "add", task_id, "--section", "design",
            "--text", "Экран профиля: аватар, имя, кнопка выхода.",
        )
        self.cli(
            "report", "add", task_id, "--section", "architecture",
            "--text", "Слой UI вызывает доменный сервис профиля.",
        )
        self.cli("slice", task_id)

        context = (
            self.root / "runs" / task_id / "context" / "attempt-1.md"
        ).read_text(encoding="utf-8")
        self.assertIn("Артефакт: Дизайн", context)
        self.assertIn("кнопка выхода", context)
        self.assertIn("Артефакт: Архитектура", context)
        self.assertIn("доменный сервис", context)

    def test_unknown_artifact_section_rejected(self) -> None:
        self.cli("new", "Задача", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        result = self.cli(
            "report", "add", task_id, "--section", "unknown",
            "--text", "текст", expect=None,
        )
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    import unittest

    unittest.main()
