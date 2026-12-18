"""Godot gates end to end: stack, build.ps1 command and the raw log report.

The project is laid out like this repository: a nested ``Prototype/project.godot``
manifest, gates in ``Prototype/build.ps1`` and the engine bundle in
``tools/godot-4.7.2``. PowerShell is replaced by a fake ``pwsh`` shim on PATH,
so the test never starts a real engine, a real gate script or a real shell.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class GodotGatesTest(SemaCLITestCase):
    RAW_LINES = 60

    # ------------------------------------------------------------------ setup
    def _project(self, target: Path, *, bundle: bool = True, script: bool = True) -> None:
        project = target / "Prototype"
        project.mkdir(parents=True, exist_ok=True)
        (project / "project.godot").write_text("[application]\n", encoding="utf-8")
        if script:
            (project / "build.ps1").write_text("Write-Output 'GATE_OK'\n", encoding="utf-8")
        if bundle:
            engine = target / "tools" / "godot-4.7.2"
            engine.mkdir(parents=True, exist_ok=True)
            (engine / "Godot_v4.7.2-stable_win64_console.exe").write_bytes(b"")

    def _fake_powershell(self) -> None:
        """Prepend a fake pwsh to PATH: gates run without a real PowerShell."""
        if os.name == "nt" and " " in str(self.tmp):
            self.skipTest("cmd /c cannot quote a shim path with spaces")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        lines = [f"RAW-LINE-{index:03d}" for index in range(1, self.RAW_LINES + 1)]
        lines.append("GATE_OK")
        if os.name == "nt":
            shim = bin_dir / "pwsh.cmd"
            body = (
                "@echo off\n"
                + "".join(f"echo {line}\n" for line in lines)
                + "echo ERR-LINE-001 1>&2\n"
                + "exit /b 0\n"
            )
        else:
            shim = bin_dir / "pwsh"
            body = (
                "#!/bin/sh\n"
                + "".join(f"echo {line}\n" for line in lines)
                + "echo ERR-LINE-001 >&2\n"
                + "exit 0\n"
            )
        shim.write_text(body, encoding="utf-8")
        if os.name != "nt":
            shim.chmod(0o755)
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(bin_dir) + os.pathsep + old_path
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)

    # ---------------------------------------------------------------- helpers
    def _state(self, task_id: str) -> dict:
        path = self.root / "runs" / task_id / "state.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def _start_task(self, target: Path) -> str:
        """Task without --stack: the core has to detect the stack itself."""
        self.cli("new", "Godot gates", "--target", target)
        task_id = self.only_task()
        self.cli("configure", task_id, "--tests", "yes", "--design", "none")
        self.cli("criteria", "set", task_id, "--text", "gates in Prototype/build.ps1 run")
        self.cli("criteria", "freeze", task_id)
        return task_id

    def _reach_test_runner(self, task_id: str) -> None:
        self.cli("advance", task_id)  # worker -> linter
        self.cli("lint", task_id, expect=None)
        for _ in range(2):
            if self._state(task_id)["stage"] == "test_runner":
                break
            self.cli("advance", task_id)
        self.assertEqual(self._state(task_id)["stage"], "test_runner")

    # ------------------------------------------------------------------ tests
    def test_godot_test_stage_reports_stack_and_raw_log(self) -> None:
        target = self.tmp / "godot-proj"
        self._project(target)
        self._fake_powershell()
        task_id = self._start_task(target)
        self._reach_test_runner(task_id)

        out = self.cli("test", task_id).stdout
        self.assertIn("Стек: godot", out)
        self.assertNotIn("не определён", out)
        found = re.search(r"команд: (\d+)", out)
        self.assertIsNotNone(found, out)
        self.assertGreaterEqual(int(found.group(1)), 1)

        report = self.root / "runs" / task_id / "reports" / "tests-1.md"
        self.assertTrue(report.exists(), out)
        text = report.read_text(encoding="utf-8")
        self.assertIn("Prototype/build.ps1", text)
        # Raw log: the first line survives, the tail would drop it.
        self.assertIn("RAW-LINE-001", text)
        self.assertIn(f"RAW-LINE-{self.RAW_LINES:03d}", text)
        self.assertIn("GATE_OK", text)
        self.assertIn("stderr:", text)
        self.assertIn("ERR-LINE-001", text)
        self.assertNotIn("пропущено", text)
        self.assertNotIn("не определён", text)
        self.assertNotIn("Тесты не найдены", text)
        self.assertEqual(self._state(task_id)["stage"], "report")

    def test_godot_stage_skipped_without_bundle(self) -> None:
        self._assert_skipped(bundle=False)

    def test_godot_stage_skipped_without_script(self) -> None:
        self._assert_skipped(script=False)

    def _assert_skipped(self, *, bundle: bool = True, script: bool = True) -> None:
        target = self.tmp / "godot-proj"
        self._project(target, bundle=bundle, script=script)
        self._fake_powershell()
        task_id = self._start_task(target)
        self._reach_test_runner(task_id)

        out = self.cli("test", task_id, expect=3).stdout
        self.assertIn("Стек: godot", out)
        self.assertIn("команд: 0", out)
        self.assertIn("Тесты не найдены", out)
        report = self.root / "runs" / task_id / "reports" / "tests-1.md"
        self.assertTrue(report.exists(), out)
        self.assertIn("Тесты не найдены", report.read_text(encoding="utf-8"))
        self.assertEqual(self._state(task_id)["stage"], "report")


if __name__ == "__main__":
    import unittest

    unittest.main()
