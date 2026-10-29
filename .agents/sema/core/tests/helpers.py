"""Общая обвязка для тестов: копия системы во временном каталоге."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SEMA_SRC = Path(__file__).resolve().parents[2]
CLI_SRC = SEMA_SRC / "core" / "cli.py"


class SemaCLITestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sema-test-"))
        self.root = self.tmp / ".agents" / "sema"
        shutil.copytree(
            SEMA_SRC,
            self.root,
            ignore=shutil.ignore_patterns("runs", ".git", "__pycache__", "*.pyc"),
        )
        (self.root / "runs").mkdir(parents=True, exist_ok=True)
        self.target = self.tmp / "proj"
        self.target.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *args, stdin: str | None = None, expect: int | None = 0):
        env = dict(os.environ)
        env["SEMA_ROOT"] = str(self.root)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(self.root / "core" / "cli.py"), *[str(arg) for arg in args]],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(self.tmp),
        )
        if expect is not None:
            self.assertEqual(
                proc.returncode,
                expect,
                msg=f"\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
            )
        return proc

    def task_ids(self) -> list[str]:
        runs = self.root / "runs"
        return sorted(path.name for path in runs.iterdir() if path.is_dir())

    def only_task(self) -> str:
        ids = self.task_ids()
        self.assertEqual(len(ids), 1, ids)
        return ids[0]

    def make_task(self, *, tests: str = "yes", stack: str = "python") -> str:
        self.cli("new", "Сложить два числа", "--target", self.target, "--stack", stack)
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", tests, "--design", "none")
        return task_id
