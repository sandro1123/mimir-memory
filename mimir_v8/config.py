"""Mímir centralized path configuration.

All paths must be configured through environment variables or explicit config.
Production mode requires explicit configuration; missing values fail closed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class MimirPaths:
    home: Path
    config_file: Path
    data_dir: Path
    cache_dir: Path
    secrets_dir: Path
    log_dir: Path
    vault_root: Path
    connector_hermes_state_db: Path | None

    @classmethod
    def from_env(cls, *, production: bool = False) -> "MimirPaths":
        errors: list[str] = []
        home = os.environ.get("MIMIR_HOME", "").strip()
        config_file = os.environ.get("MIMIR_CONFIG_FILE", "").strip()
        data_dir = (
            os.environ.get("MIMIR_DATA_DIR", "").strip()
            or os.environ.get("MIMIR_V8_DATA_DIR", "").strip()
        )
        cache_dir = os.environ.get("MIMIR_CACHE_DIR", "").strip()
        secrets_dir = os.environ.get("MIMIR_SECRETS_DIR", "").strip()
        log_dir = os.environ.get("MIMIR_LOG_DIR", "").strip()
        vault_root = os.environ.get("MIMIR_VAULT_ROOT", "").strip()
        hermes_db = os.environ.get("MIMIR_CONNECTOR_HERMES_STATE_DB", "").strip()

        if production:
            if not home:
                errors.append("MIMIR_HOME")
            if not config_file:
                errors.append("MIMIR_CONFIG_FILE")
            if not data_dir:
                errors.append("MIMIR_DATA_DIR")
            if not cache_dir:
                errors.append("MIMIR_CACHE_DIR")
            if not secrets_dir:
                errors.append("MIMIR_SECRETS_DIR")
            if not log_dir:
                errors.append("MIMIR_LOG_DIR")
            if not vault_root:
                errors.append("MIMIR_VAULT_ROOT")

        if errors:
            raise MimirConfigError(
                "production mode requires explicit path configuration; "
                f"missing variables: {', '.join(errors)}"
            )

        # Legacy defaults apply only to unconfigured installations.
        root = Path(home).expanduser() if home else Path.home() / ".hermes" / "mimir"
        return cls(
            home=root,
            config_file=Path(config_file) if config_file else root / "mimir_config.yaml",
            data_dir=Path(data_dir) if data_dir else root / "data",
            cache_dir=Path(cache_dir) if cache_dir else root / "collect",
            secrets_dir=Path(secrets_dir) if secrets_dir else root / "secrets",
            log_dir=Path(log_dir) if log_dir else root / "logs",
            vault_root=Path(vault_root) if vault_root else root / "vault",  # issue #74
            connector_hermes_state_db=Path(hermes_db) if hermes_db else None,
        )


class MimirConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def load_egress_policy(config_file: str | Path | None = None):
    """Load the optional server-side egress policy from the Mímir YAML config.

    Missing config or section preserves legacy behavior. Present but malformed
    policy fails startup rather than silently weakening the egress boundary.
    ``trusted_official`` must not be configured until independent content
    redaction exists for ``redacted_external`` facts.
    """
    from .egress_guard import EgressPolicy
    import yaml

    if config_file is None:
        config_file = MimirPaths.from_env().config_file
    path = Path(config_file)
    if not path.is_file():
        return EgressPolicy()
    try:
        with path.open("r", encoding="utf-8") as handle:
            body = yaml.safe_load(handle)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise MimirConfigError(f"cannot load Mímir config: {path}") from exc
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise MimirConfigError(f"config file is not a mapping: {path}")
    if "egress_policy" not in body:
        return EgressPolicy()
    section = body["egress_policy"]
    if not isinstance(section, dict):
        raise MimirConfigError("egress_policy must be a mapping")
    enforce_unknown = section.get("enforce_unknown", False)
    if not isinstance(enforce_unknown, bool):
        raise MimirConfigError("egress_policy.enforce_unknown must be boolean")
    channels = section.get("channels", {})
    if not isinstance(channels, dict):
        raise MimirConfigError("egress_policy.channels must be a mapping")
    allowed = {"unknown", "external_thirdparty", "trusted_official", "local_offline"}
    normalized = {}
    for principal, channel in channels.items():
        if not isinstance(principal, str) or not principal.strip():
            raise MimirConfigError("egress_policy channel keys must be non-empty strings")
        if not isinstance(channel, str) or channel not in allowed:
            raise MimirConfigError(
                f"invalid egress channel for {principal!r}: {channel!r}"
            )
        if channel == "trusted_official":
            raise MimirConfigError(
                "trusted_official is disabled until independent content redaction is available"
            )
        normalized[principal.strip()] = channel
    return EgressPolicy(channels=normalized, enforce_unknown=enforce_unknown)


def require_paths(production: bool = True) -> MimirPaths:
    """Load and validate paths. In production mode, missing required
    variables cause a non-zero exit."""
    try:
        return MimirPaths.from_env(production=production)
    except MimirConfigError as e:
        import sys
        print(f"MIMIR_CONFIG_ERROR: {e}", file=sys.stderr)
        sys.exit(1)

def load_federation_registry(config_file: str | Path | None = None) -> dict:
    """Wire the dynamic agent/domain registry from the config file.

    Reads the optional ``federation`` section (``agents`` / ``domains``
    lists) and registers every entry via schema.register_agent /
    register_domain. Missing file or missing section is a no-op so worker
    and server paths can call this unconditionally at boot.

    Raises ValueError on structural errors — a malformed federation
    section must fail loudly, never silently skip (iron rule #12).
    """
    import yaml

    from . import schema

    if config_file is None:
        config_file = MimirPaths.from_env().config_file
    path = Path(config_file)
    if not path.is_file():
        return {"agents": [], "domains": []}

    with path.open("r", encoding="utf-8") as handle:
        body = yaml.safe_load(handle) or {}
    if not isinstance(body, dict):
        raise ValueError(f"config file is not a mapping: {path}")

    section = body.get("federation") or {}
    if not isinstance(section, dict):
        raise ValueError("federation section must be a mapping with agents/domains lists")

    registered: dict[str, list[str]] = {"agents": [], "domains": []}
    for key, register in (("agents", schema.register_agent), ("domains", schema.register_domain)):
        entries = section.get(key) or []
        if not isinstance(entries, list):
            raise ValueError(f"federation.{key} must be a list")
        for entry in entries:
            if not isinstance(entry, str) or not entry.strip():
                raise ValueError(f"federation.{key} entries must be non-empty strings")
            register(entry.strip())
            registered[key].append(entry.strip())
    return registered
