"""Снапшоты, откат, форк."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class SnapshotTest(SemaCLITestCase):
    def _reach_worker(self, task_id: str) -> None:
        self.cli("configure", task_id, "--tests", "no", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "файл a.txt существует")
        self.cli("criteria", "freeze", task_id)

    def test_snapshot_rollback_and_clean(self) -> None:
        (self.target / "a.txt").write_text("1", encoding="utf-8")
        self.cli("new", "Проверка снапшотов", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self._reach_worker(task_id)

        self.cli("snapshot", task_id)
        manifest = json.loads(
            (self.root / "runs" / task_id / "snapshots" / "attempt-1" / "manifest.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual([entry["path"] for entry in manifest["files"]], ["a.txt"])

        (self.target / "a.txt").write_text("2", encoding="utf-8")
        (self.target / "b.txt").write_text("new", encoding="utf-8")

        self.cli("rollback", task_id, "--to", "1")
        self.assertEqual((self.target / "a.txt").read_text(encoding="utf-8"), "1")
        self.assertTrue((self.target / "b.txt").exists())

        self.cli("rollback", task_id, "--to", "1", "--clean")
        self.assertFalse((self.target / "b.txt").exists())

    def test_fork_creates_new_task(self) -> None:
        (self.target / "a.txt").write_text("1", encoding="utf-8")
        self.cli("new", "Проверка форка", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self._reach_worker(task_id)
        self.cli("snapshot", task_id)

        self.cli("fork", task_id, "--at", "1")
        ids = self.task_ids()
        self.assertEqual(len(ids), 2)
        forked = [item for item in ids if item != task_id][0]

        state = json.loads((self.root / "runs" / forked / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["stage"], "worker")
        self.assertEqual(state["attempt"], 0)
        self.assertTrue((self.root / "runs" / forked / "snapshots" / "attempt-0" / "manifest.json").exists())

    def test_rollback_missing_snapshot(self) -> None:
        self.cli("new", "Нет снапшота", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        result = self.cli("rollback", task_id, "--to", "7", expect=None)
        self.assertEqual(result.returncode, 5)
        self.assertIn("не найден", result.stderr)


if __name__ == "__main__":
    import unittest

    unittest.main()
