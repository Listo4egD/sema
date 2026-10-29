"""Политика исключений: проверка путей, запрет выхода за корень, хук."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402

CORE = Path(__file__).resolve().parents[1]


class PolicyTest(SemaCLITestCase):
    def test_defaults_deny_secrets_and_allow_examples(self) -> None:
        self.cli("policy", "check", ".env", expect=1)
        self.cli("policy", "check", "config/appsettings.Production.json", expect=1)
        self.cli("policy", "check", ".ssh/id_rsa", expect=1)
        self.cli("policy", "check", ".env.example", expect=0)
        self.cli("policy", "check", "*.pub", expect=0)
        self.cli("policy", "check", "src/main.py", expect=0)

    def test_show_lists_defaults(self) -> None:
        out = self.cli("policy", "show", "--verbose", expect=0)
        self.assertIn("по умолчанию", out.stdout)
        self.assertIn("deny: *.env", out.stdout)
        self.assertIn("allow: *.env.example", out.stdout)

    def test_add_rejects_absolute_and_parent(self) -> None:
        absolute = self.tmp / "secret.txt"
        result = self.cli("policy", "add", str(absolute), expect=None)
        self.assertEqual(result.returncode, 5)
        result = self.cli("policy", "add", "../outside", expect=None)
        self.assertEqual(result.returncode, 5)
        project_policy = self.root / "policy" / "project.json"
        self.assertFalse(project_policy.exists())

    def test_add_and_check_custom_path(self) -> None:
        self.cli("policy", "add", "private/notes.md", expect=0)
        policy = json.loads(
            (self.root / "policy" / "project.json").read_text(encoding="utf-8")
        )
        self.assertIn("private/notes.md", policy["custom"])
        self.cli("policy", "check", "private/notes.md", expect=1)
        self.cli("policy", "remove", "private/notes.md", expect=0)
        self.cli("policy", "check", "private/notes.md", expect=0)

    def test_task_level_exclusions_stay_inside_root(self) -> None:
        self.cli("new", "Секреты", "--target", self.target, "--stack", "python")
        task_id = self.only_task()
        self.cli("policy", "add", "private/notes.md", "--task", task_id, expect=0)
        task_policy = json.loads(
            (self.root / "runs" / task_id / "policy.json").read_text(encoding="utf-8")
        )
        self.assertEqual(task_policy["custom"], ["private/notes.md"])
        self.cli("policy", "check", "private/notes.md", "--task", task_id, expect=1)

    def test_guard_blocks_read_and_shell(self) -> None:
        env = dict(os.environ)
        env["SEMA_ROOT"] = str(self.root)
        env["PYTHONIOENCODING"] = "utf-8"
        guard = CORE / "hooks" / "guard.py"

        def run(payload: dict) -> subprocess.CompletedProcess:
            return subprocess.run(
                [sys.executable, str(guard)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                cwd=str(self.tmp),
            )

        denied = run({"tool": "read", "args": {"filePath": ".env"}})
        self.assertEqual(denied.returncode, 2, denied.stderr)
        self.assertIn("SEMA", denied.stderr)

        allowed = run({"tool": "read", "args": {"filePath": "src/main.py"}})
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

        shell = run({"tool": "bash", "args": {"command": "cat .env"}})
        self.assertEqual(shell.returncode, 2, shell.stderr)

        example = run({"tool": "bash", "args": {"command": "cat .env.example"}})
        self.assertEqual(example.returncode, 0, example.stderr)


if __name__ == "__main__":
    import unittest

    unittest.main()
