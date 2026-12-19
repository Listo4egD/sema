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
        self.assertEqual(data["provenance"]["core"], {"schema": 1})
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

    def test_adapter_show_without_adapter_and_doctor(self) -> None:
        out = self.cli("adapter", "show", "--target", self.target).stdout
        self.assertIn("не сгенерирован", out)
        doctor = self.cli("doctor").stdout
        self.assertIn("Адаптер проекта:", doctor)
        self.assertIn("Плагины: php, go, js, python, rust, java, godot", doctor)
