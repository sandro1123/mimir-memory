from unittest.mock import patch
import os

import pytest

from mimir_v8.capture_health import default_watch
from mimir_v8.client import APIClientError, load_token
from mimir_v8.config import MimirConfigError, MimirPaths


def test_home_sets_all_defaults(tmp_path):
    root = tmp_path / "standalone"
    with patch.dict(os.environ, {"MIMIR_HOME": str(root)}, clear=True):
        paths = MimirPaths.from_env()
        assert paths.home == root
        assert paths.config_file == root / "mimir_config.yaml"
        assert paths.data_dir == root / "data"
        assert paths.cache_dir == root / "collect"
        assert paths.secrets_dir == root / "secrets"
        assert paths.log_dir == root / "logs"
        assert paths.vault_root == root / "vault"
        assert default_watch()["mirasim-x1e"]["run_state_file"] == str(root / "state/mirasim_cursor.run.json")
        with pytest.raises(MimirConfigError):
            MimirPaths.from_env(production=True)


def test_explicit_overrides_and_no_cross_root_fallback(tmp_path):
    legacy = tmp_path / ".hermes/mimir/secrets/clients"
    legacy.mkdir(parents=True)
    (legacy / "test.token").write_text("legacy-fixture")
    separate = tmp_path / "separate"
    separate.mkdir()
    env = {"HOME": str(tmp_path), "MIMIR_HOME": str(tmp_path / "new"),
           "MIMIR_SECRETS_DIR": str(separate), "MIMIR_DATA_DIR": str(tmp_path / "live"),
           "MIRASIM_STATE": str(tmp_path / "override.json")}
    with patch.dict(os.environ, env, clear=True):
        assert MimirPaths.from_env().data_dir == tmp_path / "live"
        assert default_watch()["mirasim-x1e"]["run_state_file"] == str(tmp_path / "override.run.json")
        with pytest.raises(APIClientError):
            load_token("test")
        (separate / "test.token").write_text("new-fixture")
        assert load_token("test") == "new-fixture"
