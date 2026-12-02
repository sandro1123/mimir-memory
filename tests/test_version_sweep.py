"""Tests for scripts/version_sweep.py — 版本号派生登记表扫描器。

三问：
1. 扫描器能扫到东西（真仓跑一遍，至少 5 条全 OK）。
2. 反向注入红（故意传假版本号 → 至少 1 条 STALE）。
3. 不误伤（CHANGELOG 里引用旧版本号不报 STALE）。
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 把 scripts/ 加到路径，使 version_sweep 可 import
sys.path.insert(0, str(ROOT / "scripts"))

import version_sweep  # noqa: E402


class TestVersionSweep(unittest.TestCase):

    def test_current_version_all_ok(self):
        """真仓跑一遍：当前版本号在所有登记点都在。"""
        expected = version_sweep._read_current_version(ROOT)
        results = version_sweep.sweep(ROOT, expected)
        self.assertTrue(len(results) >= 7, f"登记点不足 7 条: {len(results)}")
        for r in results:
            self.assertEqual(
                r.status, "OK",
                f"{r.relpath}: {r.description} — "
                f"found {r.found_version}, expected {r.expected_version}",
            )

    def test_fake_version_triggers_stale(self):
        """反向注入：假版本号 → 至少 1 条 STALE。"""
        results = version_sweep.sweep(ROOT, "0.0.0-nonexistent")
        stale = [r for r in results if r.status != "OK"]
        self.assertGreater(len(stale), 0,
                           "假版本号 0.0.0-nonexistent 居然全 OK？扫描器失效")

    def test_all_five_known_registries_scanned(self):
        """扫描器登记表至少覆盖已知七处。"""
        relpaths = {e.relpath for e in version_sweep.REGISTRY}
        for expected_path in (
            "mimir_v8/schema.py",
            "pyproject.toml",
            "dashboard/backend/main.py",
            "ARCHITECTURE.md",
            "tests/test_r8_release.py",
            "README.md",
            "README_en.md",
        ):
            self.assertIn(expected_path, relpaths,
                          f"登记表缺少 {expected_path}")

    def test_publication_targets_is_registered(self):
        """stage2 Task 6：声明式发布白名单必须在登记表里（防删防改名）。"""
        relpaths = {e.relpath for e in version_sweep.REGISTRY}
        self.assertIn("mimir_v8/publication_targets.yaml", relpaths)

    def _assert_readme_label_versions(self, fixtures):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for relpath, label in fixtures:
                for version, status in (("2.3.4", "OK"), ("0.0.0", "STALE")):
                    with self.subTest(relpath=relpath, version=version):
                        (root / relpath).write_text(f"{label}`{version}`", encoding="utf-8")
                        results = version_sweep.sweep(root, "2.3.4")
                        finding = next(item for item in results if item.relpath == relpath)
                        self.assertEqual(finding.status, status)
                        self.assertEqual(finding.found_version, version)

    def test_current_code_labels_match_expected_version(self):
        """新标签通过完整扫描返回 OK，旧版本明确返回 STALE。"""
        self._assert_readme_label_versions((
            ("README.md", "当前代码版本："),
            ("README_en.md", "Current Code Version: "),
        ))

    def test_legacy_production_labels_remain_supported(self):
        """旧生产标签继续通过完整扫描识别当前及过时版本。"""
        self._assert_readme_label_versions((
            ("README.md", "当前生产版本："),
            ("README_en.md", "Current Production Release: "),
        ))

    def test_changelog_old_versions_not_flagged(self):
        """CHANGELOG 中引用旧版本号属于历史记录，不应出现在扫描结果中。"""
        # version_sweep 只扫 REGISTRY 里列出的文件，CHANGELOG 不在其中。
        relpaths = {e.relpath for e in version_sweep.REGISTRY}
        self.assertNotIn("CHANGELOG.md", relpaths,
                         "CHANGELOG.md 不应被列为登记点（会误伤历史条目）")


if __name__ == "__main__":
    unittest.main()
