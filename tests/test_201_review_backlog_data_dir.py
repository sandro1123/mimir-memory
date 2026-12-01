# -*- coding: utf-8 -*-
"""1.10 A1：review-backlog 不再静默回退到 ~/.hermes/mimir/data。

生产曾踩到的陷阱（2026-12-01 实测）：不设 MIMIR_DATA_DIR 运行 review-backlog，
MimirPaths 回退到 ~/.hermes/mimir/data/canonical.db（11-16 后不再更新的旧库），
输出「积压 0 条」，而生产库实际有 244 条。审核工具读错库比报错更危险，
所以数据目录必须显式给出，且目录下必须已有 canonical.db（不新建空库）。
"""
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mimir_v8 import worker
from mimir_v8.store import CanonicalStore

REPO = Path(__file__).resolve().parents[1]
WRAPPER = REPO / "scripts" / "review_backlog.sh"
DATA_ENV = ("MIMIR_DATA_DIR", "MIMIR_V8_DATA_DIR")


def _env_without_data_dir(home: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in DATA_ENV and k != "MIMIR_ENV"}
    env["HOME"] = home
    return env


class TestWorkerRefusesImplicitDataDir(unittest.TestCase):
    def test_missing_data_dir_exits_nonzero_without_touching_fallback(self):
        with tempfile.TemporaryDirectory() as home:
            with mock.patch.dict(os.environ, _env_without_data_dir(home), clear=True), \
                    mock.patch("pathlib.Path.home", return_value=Path(home)):
                with self.assertRaises(SystemExit) as cm:
                    worker.main(["review-backlog", "list"])
            self.assertNotIn(cm.exception.code, (0, None))
            self.assertIn("MIMIR_DATA_DIR", str(cm.exception.code))
            self.assertFalse((Path(home) / ".hermes" / "mimir" / "data" / "canonical.db").exists(),
                             "must not create or read the legacy fallback database")

    def test_data_dir_without_canonical_db_exits_nonzero_and_creates_nothing(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as empty:
            env = _env_without_data_dir(home)
            env["MIMIR_DATA_DIR"] = empty
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch("pathlib.Path.home", return_value=Path(home)):
                with self.assertRaises(SystemExit) as cm:
                    worker.main(["review-backlog", "list"])
            self.assertNotIn(cm.exception.code, (0, None))
            self.assertIn("canonical.db", str(cm.exception.code))
            self.assertFalse((Path(empty) / "canonical.db").exists())

    def test_explicit_data_dir_with_database_runs(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as data:
            CanonicalStore(Path(data) / "canonical.db")
            env = _env_without_data_dir(home)
            env["MIMIR_DATA_DIR"] = data
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch("pathlib.Path.home", return_value=Path(home)), \
                    redirect_stdout(buf):
                code = worker.main(["review-backlog", "list", "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(buf.getvalue())["total"], 0)


FAKE_SYSTEMCTL = """#!/bin/sh
# 仿 `systemctl show mimir.service -p MainPID --value`
echo "${FAKE_MAIN_PID:-0}"
"""

FAKE_PYTHON = """#!/bin/sh
# 回显 wrapper 交给 worker 的环境与参数
echo "DATA=$MIMIR_DATA_DIR"
echo "REGISTRY=$MIMIR_V8_TOKEN_FILE"
echo "ARGS=$*"
"""


def _exe(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class TestWrapper(unittest.TestCase):
    """The wrapper reads --data-dir/--token-file from the live API's argv."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        _exe(bin_dir / "systemctl", FAKE_SYSTEMCTL)
        home = self.tmp / "mimir"
        (home / "releases" / "current").mkdir(parents=True)
        (home / "venvs" / "current" / "bin").mkdir(parents=True)
        _exe(home / "venvs" / "current" / "bin" / "python3", FAKE_PYTHON)
        # spaces on purpose: a text-parsed ExecStart would truncate these
        self.data = self.tmp / "prod data"
        self.data.mkdir()
        self.registry = self.tmp / "token registry.json"
        self.env = {k: v for k, v in os.environ.items() if k not in DATA_ENV}
        self.env.update(PATH=f"{bin_dir}:{self.env.get('PATH', '')}", MIMIR_HOME=str(home),
                        MIMIR_V8_TOKEN_FILE=str(self.tmp / "dev-registry.json"))
        self.procs = []

    def tearDown(self):
        for proc in self.procs:
            proc.kill()
            proc.wait()
        self._tmp.cleanup()

    def _fake_api(self, *args: str) -> None:
        """Start a process whose argv looks like `mimir_v8.server ...`."""
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *args])
        self.procs.append(proc)
        self.env["FAKE_MAIN_PID"] = str(proc.pid)

    def _run(self, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(WRAPPER), *argv], env=self.env,
                              capture_output=True, text=True)

    def test_uses_service_data_dir_and_registry_with_spaces(self):
        self._fake_api("--port", "8456", "--data-dir", str(self.data),
                       "--token-file", str(self.registry), "--collection", "c")
        proc = self._run("list", "--limit", "3")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"DATA={self.data}\n", proc.stdout)
        # the service registry wins over the shell's MIMIR_V8_TOKEN_FILE
        self.assertIn(f"REGISTRY={self.registry}\n", proc.stdout)
        self.assertIn("ARGS=-m mimir_v8.worker review-backlog list --limit 3", proc.stdout)

    def test_fails_when_service_has_no_data_dir(self):
        self._fake_api("--port", "8456", "--token-file", str(self.registry))
        proc = self._run("list")
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("ARGS=", proc.stdout, "worker must not run")
        self.assertIn("data-dir", proc.stderr)

    def test_fails_when_service_is_not_running(self):
        self.env["FAKE_MAIN_PID"] = "0"
        proc = self._run("list")
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("ARGS=", proc.stdout, "worker must not run")
        self.assertIn("not running", proc.stderr)


if __name__ == "__main__":
    unittest.main()
