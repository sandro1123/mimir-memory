# -*- coding: utf-8 -*-
"""1.10.0: --golden must fail fast without MIMIR_EVAL_TOKEN.

#116 removed the implicit admin.token fallback from eval_suite. Without an
explicit token the golden run used to send unauthenticated queries and only
surface 401s; the entry point now refuses to start and names the variable.
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "run_benchmarks.py"


class TestGoldenRequiresExplicitToken(unittest.TestCase):
    def test_missing_token_exits_before_any_query(self):
        env = {k: v for k, v in os.environ.items() if k != "MIMIR_EVAL_TOKEN"}
        # Unroutable API: if the guard failed we would see a connection error,
        # not the usage error asserted below.
        env["MIMIR_EVAL_API"] = "http://127.0.0.1:9"
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--golden"],
            cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("MIMIR_EVAL_TOKEN", proc.stderr)


if __name__ == "__main__":
    unittest.main()
