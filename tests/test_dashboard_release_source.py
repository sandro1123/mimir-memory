# -*- coding: utf-8 -*-
"""1.10.1 #1: the dashboard must run the code shipped in the release.

The production unit used a hand-copied backend outside the release tree, so a
release switch changed the venv but not the dashboard code. That copy had
missed later security fixes (scrypt passwords, session revocation, secure
cookies, no server-side title fetch). The repo now ships a unit template whose
code, frontend and interpreter all come from releases/current and
venvs/current.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / "scripts" / "systemd" / "mimir-dashboard.service"
DASH = ROOT / "dashboard"
README = DASH / "README.md"


def _service_entries(text: str) -> dict[str, list[str]]:
    entries: dict[str, list[str]] = {}
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        if section == "Service" and "=" in line:
            key, value = line.split("=", 1)
            entries.setdefault(key, []).append(value)
    return entries


class DashboardUnitTemplateTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(UNIT.is_file(), f"missing unit template {UNIT}")
        self.text = UNIT.read_text(encoding="utf-8")
        self.svc = _service_entries(self.text)

    def test_code_comes_from_release(self):
        self.assertEqual(self.svc["WorkingDirectory"],
                         ["@MIMIR_HOME@/releases/current/dashboard"])
        envs = self.svc.get("Environment", [])
        self.assertIn("PYTHONPATH=@MIMIR_HOME@/releases/current", envs)
        (execstart,) = self.svc["ExecStart"]
        self.assertTrue(execstart.startswith(
            "@MIMIR_HOME@/venvs/current/bin/python3 -m uvicorn backend.main:app "))

    def test_no_out_of_release_copy(self):
        self.assertNotIn("mimir-dashboard/backend", self.text)
        self.assertNotIn("~/", self.text)
        for key in ("WorkingDirectory", "ExecStart"):
            for value in self.svc.get(key, []):
                self.assertTrue(value.startswith("@MIMIR_HOME@/"), value)

    def test_paths_are_explicit(self):
        envs = self.svc.get("Environment", [])
        for expected in (
            "MIMIR_HOME=@MIMIR_HOME@",
            "MIMIR_DATA_DIR=@MIMIR_DATA_DIR@",
            "MIMIR_SECRETS_DIR=@MIMIR_HOME@/secrets",
            "MIMIR_CONFIG_FILE=@MIMIR_HOME@/mimir_config.yaml",
        ):
            self.assertIn(expected, envs)
        self.assertIn("--host @DASHBOARD_HOST@", self.svc["ExecStart"][0])

    def test_hardening_kept(self):
        self.assertEqual(self.svc.get("UMask"), ["0077"])
        self.assertEqual(self.svc.get("NoNewPrivileges"), ["true"])
        self.assertEqual(self.svc.get("User"), ["@USER@"])


class DashboardPackageLayoutTest(unittest.TestCase):
    def test_backend_is_a_package(self):
        self.assertTrue((DASH / "backend" / "__init__.py").is_file())

    def test_imports_from_release_dir_with_bundled_frontend(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": tmp,
                "MIMIR_HOME": tmp,
                "MIMIR_SECRETS_DIR": str(Path(tmp) / "secrets"),
                "MIMIR_DATA_DIR": str(Path(tmp) / "data"),
                "PYTHONPATH": str(ROOT),
            }
            code = (
                "import backend.main as m;"
                "print(m.FRONTEND_DIR.resolve());"
                "print((m.FRONTEND_DIR / 'index.html').is_file())"
            )
            out = subprocess.run(
                [sys.executable, "-c", code], cwd=DASH, env=env,
                capture_output=True, text=True, timeout=60,
            )
        self.assertEqual(out.returncode, 0, out.stderr)
        frontend, has_index = out.stdout.strip().splitlines()[-2:]
        self.assertEqual(Path(frontend), (DASH / "frontend").resolve())
        self.assertEqual(has_index, "True")


class DashboardReadmeTest(unittest.TestCase):
    def test_readme_points_at_release_tree(self):
        text = README.read_text(encoding="utf-8")
        self.assertNotIn("WorkingDirectory=/home/<user>/mimir-dashboard", text)
        self.assertIn("releases/current/dashboard", text)
        self.assertIn("scripts/systemd/mimir-dashboard.service", text)


if __name__ == "__main__":
    unittest.main()
