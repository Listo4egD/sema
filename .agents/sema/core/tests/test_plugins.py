"""Плагины каталога и сгенерированный адаптер проекта."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from helpers import SemaCLITestCase  # noqa: E402


class PluginCatalogTest(SemaCLITestCase):
    def _py(self, code: str) -> str:
        env = dict(os.environ)
        env["SEMA_ROOT"] = str(self.root)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            cwd=str(self.tmp),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        return proc.stdout

    def test_catalog_order_aliases_and_extensions(self) -> None:
        out = self._py(
            "import json, sys\n"
            f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
            "import plugins\n"
            "print(json.dumps({"
            "'names': plugins.names(), "
            "'aliases': plugins.aliases(), "
            "'ext': plugins.extensions()"
            "}, ensure_ascii=False))\n"
        )
        data = json.loads(out)
        self.assertEqual(
            data["names"],
            ["php", "go", "js", "python", "rust", "java", "godot"],
        )
        self.assertEqual(data["aliases"]["golang"], "go")
        self.assertEqual(data["aliases"]["typescript"], "js")
        self.assertEqual(data["ext"][".ts"], "js")
        self.assertEqual(data["ext"][".rs"], "rust")

    def test_core_sources_have_no_stack_branches(self) -> None:
        banned = (
            "project.godot",
            "build.ps1",
            "addons/gut",
            "export_presets.cfg",
            "composer.json",
            "go.mod",
            "package.json",
            "pyproject.toml",
            "Cargo.toml",
            "phpunit",
            "artisan",
            "npm test",
            "cargo test",
            "go test",
            "pytest",
        )
        offenders: list[str] = []
        for path in sorted((self.root / "core").rglob("*.py")):
            if "tests" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for token in banned:
                if token in text:
                    offenders.append(f"{path.name}: {token}")
        self.assertEqual(offenders, [])


class ProjectAdapterTest(SemaCLITestCase):
    def _multi_project(self) -> None:
        target = self.target
        (target / "pyproject.toml").write_text(
            '[project]\nname = "ctx"\n[tool.pytest.ini_options]\n',
            encoding="utf-8",
        )
        (target / "app.py").write_text("print(1)\n", encoding="utf-8")

        proto = target / "Prototype"
        proto.mkdir()
        (proto / "project.godot").write_text("[application]\n", encoding="utf-8")
        (proto / "build.ps1").write_text("Write-Output 'GATE_OK'\n", encoding="utf-8")
        engine = target / "tools" / "godot-4.7.2"
        engine.mkdir(parents=True)
        (engine / "Godot_v4.7.2-stable_win64_console.exe").write_bytes(b"")

        backend = target / "Backend"
        backend.mkdir()
        (backend / "go.mod").write_text("module example.com/backend\n\ngo 1.23\n", encoding="utf-8")
        (backend / "main.go").write_text("package main\nfunc main() {}\n", encoding="utf-8")

    def _py(self, code: str) -> str:
        env = dict(os.environ)
        env["SEMA_ROOT"] = str(self.root)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            cwd=str(self.tmp),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        return proc.stdout

    def test_init_applies_and_generates_multi_component_adapter(self) -> None:
        self._multi_project()
        reader = self.root / "project" / "adapter.json"
        self.assertFalse(reader.exists())
        self.cli("adapter", "validate", "--target", self.target, expect=1)

        out = self.cli("init", self.target, "--apply").stdout
        self.assertIn("Адаптер проекта:", out)
        self.assertTrue(reader.exists())
        data = json.loads(reader.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertEqual(Path(data["target"]).resolve(), self.target.resolve())
        self.assertEqual(data["stack"], "python")
        self.assertEqual(data["primary_stack"], "python")

        components = {item["stack"]: item for item in data["components"]}
        self.assertEqual(set(components), {"python", "go", "godot"})
        self.assertTrue(components["python"]["primary"])
        self.assertEqual(components["python"]["root"], ".")
        self.assertEqual(components["go"]["root"], "Backend")
        self.assertEqual(components["godot"]["root"], "Prototype")
        self.assertEqual(components["go"]["sandbox"]["image"], "golang:1.23")
        self.assertEqual(components["python"]["sandbox"]["image"], "python:3.12-slim")
        self.assertIn("export_presets.cfg", data["policy"]["deny"])
        self.assertIn("export_presets.cfg", components["godot"]["policy"]["deny"])
        core_provenance = data["provenance"]["core"]
        self.assertEqual(core_provenance["schema"], 1)
        self.assertEqual(core_provenance["version"], 1)
        self.assertEqual(len(core_provenance["digest"]), 64)
        self.assertTrue(data["provenance"]["catalog"])
        provenance_ids = {item["id"] for item in data["provenance"]["plugins"]}
        self.assertTrue({"python", "go", "godot"} <= provenance_ids)
        self.assertTrue(components["go"]["capabilities"]["test"])
        go_test = components["go"]["capabilities"]["test"][0]
        self.assertEqual(Path(go_test["cwd"]).resolve(), (self.target / "Backend").resolve())

        show = self.cli("adapter", "show", "--target", self.target).stdout
        self.assertIn("Состояние: актуален", show)
        self.assertIn("python", show)
        self.assertIn("Backend", show)
        self.assertIn("Prototype", show)
        self.cli("adapter", "validate", "--target", self.target, expect=0)

    def test_adapter_used_at_runtime_and_fallback_when_stale(self) -> None:
        self._multi_project()
        self.cli("init", self.target, "--apply")
        adapter_path = self.root / "project" / "adapter.json"
        data = json.loads(adapter_path.read_text(encoding="utf-8"))
        python = next(item for item in data["components"] if item["stack"] == "python")
        python["capabilities"]["lint"] = [
            {
                "name": "adapter sentinel",
                "argv": [sys.executable, "-c", "print('from-adapter')"],
                "kind": "lint",
            }
        ]
        adapter_path.write_text(json.dumps(data), encoding="utf-8")

        code = (
            "import json, sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
            "import toolchain\n"
            f"target = Path({str(self.target)!r})\n"
            "print(json.dumps([cmd['name'] for cmd in toolchain.linters(target, 'python')]))\n"
        )
        self.assertEqual(json.loads(self._py(code)), ["adapter sentinel"])

        data["provenance"]["catalog"] = "stale-fingerprint"
        adapter_path.write_text(json.dumps(data), encoding="utf-8")
        out = self._py(
            "import json, sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
            "import project_adapter, toolchain\n"
            f"target = Path({str(self.target)!r})\n"
            "data = project_adapter.load()\n"
            "print(json.dumps({"
            "'reason': project_adapter.stale_reason(data), "
            "'fresh': project_adapter.fresh_for(target) is not None, "
            "'lint': [cmd['name'] for cmd in toolchain.linters(target, 'python')]"
            "}, ensure_ascii=False))\n"
        )
        report = json.loads(out)
        self.assertIn("каталог плагинов", report["reason"])
        self.assertFalse(report["fresh"])
        self.assertNotIn("adapter sentinel", report["lint"])
        self.assertIn("compileall", report["lint"])
        self.cli("adapter", "validate", "--target", self.target, expect=1)
        self.cli("adapter", "refresh", "--target", self.target, expect=0)
        self.cli("adapter", "validate", "--target", self.target, expect=0)

    def test_core_provenance_invalidates_adapter_until_refresh(self) -> None:
        self._multi_project()
        self.cli("init", self.target, "--apply")
        adapter_path = self.root / "project" / "adapter.json"
        original = json.loads(adapter_path.read_text(encoding="utf-8"))
        digest = original["provenance"]["core"]["digest"]

        cases = [
            ({"version": 2}, "версия ядра обновилась"),
            ({"digest": "0" * 64}, "код ядра изменился"),
            ({"schema": 9}, "изменилась схема ядра"),
            ({"digest": ""}, "нет провенанса ядра"),
        ]
        for patch, reason in cases:
            with self.subTest(reason=reason):
                data = json.loads(json.dumps(original))
                data["provenance"]["core"].update(patch)
                adapter_path.write_text(json.dumps(data), encoding="utf-8")
                report = json.loads(
                    self._py(
                        "import json, sys\n"
                        "from pathlib import Path\n"
                        f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
                        "import project_adapter, toolchain\n"
                        f"target = Path({str(self.target)!r})\n"
                        "data = project_adapter.load()\n"
                        "print(json.dumps({"
                        "'reason': project_adapter.stale_reason(data), "
                        "'fresh': project_adapter.fresh_for(target) is not None, "
                        "'lint': [cmd['name'] for cmd in toolchain.linters(target, 'python')]"
                        "}, ensure_ascii=False))\n"
                    )
                )
                self.assertIn(reason, report["reason"])
                self.assertFalse(report["fresh"])
                self.assertIn("compileall", report["lint"])
                self.cli("adapter", "validate", "--target", self.target, expect=1)

        self.cli("adapter", "refresh", "--target", self.target, expect=0)
        refreshed = json.loads(adapter_path.read_text(encoding="utf-8"))
        self.assertEqual(refreshed["provenance"]["core"]["version"], 1)
        self.assertEqual(refreshed["provenance"]["core"]["digest"], digest)
        self.assertEqual(refreshed["provenance"]["core"]["schema"], 1)
        self.cli("adapter", "validate", "--target", self.target, expect=0)

    def test_adapter_applies_plugin_policy_patterns(self) -> None:
        self._multi_project()
        self.cli("init", self.target, "--apply")
        out = self._py(
            "import json, sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
            "import policy\n"
            f"root = Path({str(self.target)!r})\n"
            "pol = policy.Policy.for_root(root)\n"
            "print(json.dumps({"
            "'deny_preset': pol.is_denied(root / 'export_presets.cfg'), "
            "'default_preset': 'export_presets.cfg' in policy.default_patterns(), "
            "'deny_env': pol.is_denied(root / '.env')"
            "}))\n"
        )
        report = json.loads(out)
        self.assertTrue(report["deny_preset"])
        self.assertFalse(report["default_preset"])
        self.assertTrue(report["deny_env"])

    def test_install_generates_and_refreshes_adapter(self) -> None:
        app = self.tmp / "app"
        app.mkdir()
        (app / "requirements.txt").write_text("requests\n", encoding="utf-8")
        (app / "main.py").write_text("print(1)\n", encoding="utf-8")

        out = self.cli("install", app).stdout
        self.assertIn("Адаптер проекта:", out)
        installed = app / ".agents" / "sema"
        adapter_path = installed / "project" / "adapter.json"
        self.assertTrue(adapter_path.exists())
        data = json.loads(adapter_path.read_text(encoding="utf-8"))
        self.assertEqual(Path(data["target"]).resolve(), app.resolve())
        self.assertEqual(data["stack"], "python")

        data["provenance"]["catalog"] = "stale"
        adapter_path.write_text(json.dumps(data), encoding="utf-8")
        (installed / "runs" / "keep").mkdir(parents=True)
        self.cli("install", app, "--force")
        refreshed = json.loads(adapter_path.read_text(encoding="utf-8"))
        self.assertNotEqual(refreshed["provenance"]["catalog"], "stale")
        self.assertEqual(Path(refreshed["target"]).resolve(), app.resolve())
        self.assertTrue((installed / "runs" / "keep").is_dir())

    def test_findings_commands_persist_and_execute(self) -> None:
        self._multi_project()
        self.cli("init", self.target, "--apply")
        custom = self.target / "custom"
        custom.mkdir()
        script = (
            "import os, pathlib; "
            "assert os.environ.get('SEMA_FLAG') == 'on'; "
            "assert pathlib.Path.cwd().name == 'custom'; "
            "print('sentinel-ok')"
        )
        payload = {
            "name": "custom lint sentinel",
            "argv": [sys.executable, "-c", script],
            "kind": "lint",
            "cwd": "custom",
            "env": {"SEMA_FLAG": "on"},
        }
        out = self.cli(
            "adapter",
            "command",
            "replace",
            "--target",
            self.target,
            "--stack",
            "python",
            "--kind",
            "lint",
            "--file",
            "-",
            stdin=json.dumps(payload),
        ).stdout
        self.assertIn("Находка сохранена", out)
        adapter_path = self.root / "project" / "adapter.json"
        data = json.loads(adapter_path.read_text(encoding="utf-8"))
        python = next(item for item in data["components"] if item["stack"] == "python")
        self.assertEqual(
            [item["name"] for item in python["capabilities"]["lint"]],
            ["custom lint sentinel"],
        )
        saved = python["capabilities"]["lint"][0]
        self.assertEqual(Path(saved["cwd"]).resolve(), custom.resolve())
        self.assertEqual(saved["env"], {"SEMA_FLAG": "on"})
        self.assertEqual(
            data["findings"]["commands"]["python"]["lint"]["mode"], "replace"
        )

        self.cli("adapter", "refresh", "--target", self.target)
        refreshed = json.loads(adapter_path.read_text(encoding="utf-8"))
        python = next(item for item in refreshed["components"] if item["stack"] == "python")
        self.assertEqual(
            [item["name"] for item in python["capabilities"]["lint"]],
            ["custom lint sentinel"],
        )
        self.assertEqual(
            refreshed["findings"]["commands"]["python"]["lint"]["mode"], "replace"
        )

        report = json.loads(
            self._py(
                "import json, sys\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
                "import toolchain\n"
                f"target = Path({str(self.target)!r})\n"
                "results = toolchain.run_all(toolchain.linters(target, 'python'), target)\n"
                "print(json.dumps({"
                "'status': toolchain.classify(results), "
                "'out': results[0]['out'], "
                "'cwd': results[0].get('sandbox')"
                "}))\n"
            )
        )
        self.assertEqual(report["status"], "pass")
        self.assertIn("sentinel-ok", report["out"])

        self.cli(
            "adapter",
            "command",
            "clear",
            "--target",
            self.target,
            "--stack",
            "python",
            "--kind",
            "lint",
        )
        cleared = json.loads(adapter_path.read_text(encoding="utf-8"))
        python = next(item for item in cleared["components"] if item["stack"] == "python")
        names = [item["name"] for item in python["capabilities"]["lint"]]
        self.assertIn("compileall", names)
        self.assertNotIn("custom lint sentinel", names)
        self.assertEqual(cleared["findings"]["commands"], {})
        self.cli("adapter", "validate", "--target", self.target, expect=0)

    def test_findings_append_for_nested_component_and_clear(self) -> None:
        self._multi_project()
        self.cli("init", self.target, "--apply")
        payload = {
            "commands": [
                {
                    "name": "backend extra test",
                    "argv": [sys.executable, "-c", "print('extra')"],
                }
            ]
        }
        out = self.cli(
            "adapter",
            "command",
            "add",
            "--target",
            self.target,
            "--component",
            "Backend",
            "--kind",
            "test",
            "--file",
            "-",
            stdin=json.dumps(payload),
        ).stdout
        self.assertIn("go:Backend", out)
        adapter_path = self.root / "project" / "adapter.json"
        data = json.loads(adapter_path.read_text(encoding="utf-8"))
        go = next(item for item in data["components"] if item["stack"] == "go")
        tests = go["capabilities"]["test"]
        self.assertEqual(tests[-1]["name"], "backend extra test")
        self.assertEqual(
            Path(tests[-1]["cwd"]).resolve(), (self.target / "Backend").resolve()
        )
        self.assertIn("go test ./...", [item["name"] for item in tests])
        self.assertEqual(data["findings"]["commands"]["go:Backend"]["test"]["mode"], "append")
        python = next(item for item in data["components"] if item["stack"] == "python")
        self.assertNotIn(
            "backend extra test",
            [item["name"] for item in python["capabilities"]["test"]],
        )

        self.cli(
            "adapter",
            "command",
            "clear",
            "--target",
            self.target,
            "--component",
            "Backend",
            "--kind",
            "test",
        )
        cleared = json.loads(adapter_path.read_text(encoding="utf-8"))
        go = next(item for item in cleared["components"] if item["stack"] == "go")
        names = [item["name"] for item in go["capabilities"]["test"]]
        self.assertNotIn("backend extra test", names)
        self.assertIn("go test ./...", names)

    def test_findings_policy_and_image_persist(self) -> None:
        self._multi_project()
        self.cli("init", self.target, "--apply")
        self.cli(
            "adapter",
            "deny",
            "add",
            "--target",
            self.target,
            "--text",
            "secrets/local.cfg,*.private",
        )
        self.cli(
            "adapter",
            "image",
            "set",
            "--target",
            self.target,
            "--stack",
            "go",
            "--value",
            "golang:1.24-alpine",
        )
        adapter_path = self.root / "project" / "adapter.json"
        self.cli("adapter", "refresh", "--target", self.target)
        data = json.loads(adapter_path.read_text(encoding="utf-8"))
        self.assertIn("secrets/local.cfg", data["policy"]["deny"])
        self.assertIn("*.private", data["policy"]["deny"])
        self.assertIn("export_presets.cfg", data["policy"]["deny"])
        self.assertEqual(data["findings"]["policy"]["deny"], ["secrets/local.cfg", "*.private"])
        go = next(item for item in data["components"] if item["stack"] == "go")
        self.assertEqual(go["sandbox"]["image"], "golang:1.24-alpine")
        self.assertEqual(data["sandbox"]["images"]["go"], "golang:1.24-alpine")

        report = json.loads(
            self._py(
                "import json, sys\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
                "import policy\n"
                f"root = Path({str(self.target)!r})\n"
                "pol = policy.Policy.for_root(root)\n"
                "print(json.dumps({"
                "'secret': pol.is_denied(root / 'secrets' / 'local.cfg'), "
                "'private': pol.is_denied(root / 'x.private'), "
                "'preset': pol.is_denied(root / 'export_presets.cfg')"
                "}))\n"
            )
        )
        self.assertTrue(report["secret"])
        self.assertTrue(report["private"])
        self.assertTrue(report["preset"])

        self.cli(
            "adapter",
            "image",
            "clear",
            "--target",
            self.target,
            "--stack",
            "go",
        )
        cleared_image = json.loads(adapter_path.read_text(encoding="utf-8"))
        go = next(item for item in cleared_image["components"] if item["stack"] == "go")
        self.assertEqual(go["sandbox"]["image"], "golang:1.23")
        self.assertEqual(cleared_image["findings"]["sandbox"]["images"], {})

        self.cli("adapter", "deny", "clear", "--target", self.target)
        cleared_deny = json.loads(adapter_path.read_text(encoding="utf-8"))
        self.assertNotIn("*.private", cleared_deny["policy"]["deny"])
        self.assertIn("export_presets.cfg", cleared_deny["policy"]["deny"])
        self.assertEqual(cleared_deny["findings"]["policy"]["deny"], [])
        self.cli("adapter", "validate", "--target", self.target, expect=0)

    def test_findings_reject_invalid_and_denied_commands(self) -> None:
        self._multi_project()
        self.cli("init", self.target, "--apply")
        bad_field = {
            "argv": [sys.executable, "-c", "print(1)"],
            "shell": "echo hacked",
        }
        proc = self.cli(
            "adapter",
            "command",
            "add",
            "--target",
            self.target,
            "--stack",
            "python",
            "--kind",
            "lint",
            "--file",
            "-",
            stdin=json.dumps(bad_field),
            expect=5,
        )
        self.assertIn("Неизвестные поля команды: shell", proc.stderr)

        escape = {
            "argv": [sys.executable, "-c", "print(1)"],
            "cwd": "../outside",
        }
        proc = self.cli(
            "adapter",
            "command",
            "add",
            "--target",
            self.target,
            "--stack",
            "python",
            "--kind",
            "lint",
            "--file",
            "-",
            stdin=json.dumps(escape),
            expect=5,
        )
        self.assertIn("cwd выходит за корень цели", proc.stderr)

        denied = {"argv": ["cat", "secrets/local.cfg"]}
        proc = self.cli(
            "adapter",
            "command",
            "add",
            "--target",
            self.target,
            "--stack",
            "python",
            "--kind",
            "lint",
            "--file",
            "-",
            stdin=json.dumps(denied),
            expect=5,
        )
        self.assertIn("политик", proc.stderr)

        proc = self.cli(
            "adapter",
            "command",
            "add",
            "--target",
            self.target,
            "--stack",
            "python",
            "--kind",
            "lint",
            "--file",
            "-",
            stdin="[]",
            expect=5,
        )
        self.assertIn("JSON-массив команд", proc.stderr)

        data = json.loads((self.root / "project" / "adapter.json").read_text(encoding="utf-8"))
        self.assertEqual(data["findings"]["commands"], {})

    def test_same_stack_components_aggregate_in_adapter_and_catalog(self) -> None:
        for name in ("ServiceA", "ServiceB"):
            component = self.target / name
            component.mkdir()
            (component / "requirements.txt").write_text("", encoding="utf-8")
            (component / "main.py").write_text("print(1)\n", encoding="utf-8")

        self.cli("init", self.target, "--apply")
        adapter_path = self.root / "project" / "adapter.json"
        data = json.loads(adapter_path.read_text(encoding="utf-8"))
        self.assertEqual(data["stack"], "python")
        self.assertEqual(data["primary_stack"], "python")
        self.assertEqual(
            [item["id"] for item in data["components"]],
            ["python:ServiceA", "python:ServiceB"],
        )
        for name, item in zip(("ServiceA", "ServiceB"), data["components"]):
            self.assertEqual(item["root"], name)
            lint = item["capabilities"]["lint"]
            self.assertTrue(lint)
            self.assertEqual(
                Path(lint[0]["cwd"]).resolve(), (self.target / name).resolve()
            )

        report = json.loads(
            self._py(
                "import json, sys\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
                "import project_adapter, toolchain\n"
                f"target = Path({str(self.target)!r})\n"
                "data = project_adapter.load()\n"
                "found, saved = project_adapter.commands(data, 'lint', 'python')\n"
                "cwd = lambda items: [str(Path(cmd['cwd']).resolve()) for cmd in items]\n"
                "print(json.dumps({"
                "'found': found, "
                "'saved_cwds': cwd(saved), "
                "'saved_names': [cmd['name'] for cmd in saved], "
                "'explicit_cwds': cwd(toolchain.linters(target, 'python')), "
                "'detected_cwds': cwd(toolchain.linters(target, '')), "
                "'detected_names': [cmd['name'] for cmd in toolchain.linters(target, '')]"
                "}, ensure_ascii=False))\n"
            )
        )
        expected_cwds = [
            str((self.target / "ServiceA").resolve()),
            str((self.target / "ServiceB").resolve()),
        ]
        self.assertTrue(report["found"])
        self.assertEqual(report["saved_cwds"], expected_cwds)
        self.assertEqual(report["saved_names"], ["compileall", "compileall"])
        self.assertEqual(report["explicit_cwds"], expected_cwds)
        self.assertEqual(report["detected_cwds"], expected_cwds)
        self.assertEqual(report["detected_names"], ["compileall", "compileall"])

        for name in ("ServiceA", "ServiceB"):
            script = (
                "import pathlib; "
                f"assert pathlib.Path.cwd().name == {name!r}; "
                f"print('{name}-ok')"
            )
            payload = {
                "name": f"{name} sentinel",
                "argv": [sys.executable, "-c", script],
            }
            self.cli(
                "adapter",
                "command",
                "replace",
                "--target",
                self.target,
                "--stack",
                "python",
                "--component",
                name,
                "--kind",
                "lint",
                "--file",
                "-",
                stdin=json.dumps(payload),
            )

        runtime = json.loads(
            self._py(
                "import json, sys\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
                "import toolchain\n"
                f"target = Path({str(self.target)!r})\n"
                "commands = toolchain.linters(target, 'python')\n"
                "results = toolchain.run_all(commands, target)\n"
                "print(json.dumps({"
                "'status': toolchain.classify(results), "
                "'outs': [result['out'].strip() for result in results], "
                "'names': [cmd['name'] for cmd in commands]"
                "}, ensure_ascii=False))\n"
            )
        )
        self.assertEqual(runtime["status"], "pass")
        self.assertEqual(runtime["outs"], ["ServiceA-ok", "ServiceB-ok"])
        self.assertEqual(
            runtime["names"], ["ServiceA sentinel", "ServiceB sentinel"]
        )

        data = json.loads(adapter_path.read_text(encoding="utf-8"))
        data["provenance"]["catalog"] = "stale"
        adapter_path.write_text(json.dumps(data), encoding="utf-8")
        fallback = json.loads(
            self._py(
                "import json, sys\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(self.root / 'core')!r})\n"
                "import toolchain\n"
                f"target = Path({str(self.target)!r})\n"
                "commands = toolchain.linters(target, 'python')\n"
                "print(json.dumps({"
                "'names': [cmd['name'] for cmd in commands], "
                "'cwds': [str(Path(cmd['cwd']).resolve()) for cmd in commands]"
                "}, ensure_ascii=False))\n"
            )
        )
        self.assertEqual(fallback["names"], ["compileall", "compileall"])
        self.assertEqual(fallback["cwds"], expected_cwds)

    def test_adapter_show_without_adapter_and_doctor(self) -> None:
        out = self.cli("adapter", "show", "--target", self.target).stdout
        self.assertIn("не сгенерирован", out)
        doctor = self.cli("doctor").stdout
        self.assertIn("Адаптер проекта:", doctor)
        self.assertIn("Плагины: php, go, js, python, rust, java, godot", doctor)
