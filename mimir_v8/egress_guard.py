"""Pure egress policy checks for hydrated Mímir facts.

The authenticated principal sets the trust ceiling. Request hints can only
narrow it; owner filters and admin privileges never change the ceiling.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any


_THIRD = "external_thirdparty"
_TRUST_ORDER = ("unknown", _THIRD, "trusted_official", "local_offline")


@dataclass(frozen=True)
class EgressPolicy:
    """Server configuration. None means legacy mode; unknown means deny all."""

    channels: Mapping[str, str] = field(default_factory=dict)
    enforce_unknown: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "channels", MappingProxyType(dict(self.channels)))

    def resolve(self, principal: str | None, *hints: str | None,
                opt_in: bool = False) -> str | None:
        name = (principal or "").strip()
        if name in self.channels:
            ceiling = self.channels[name]
            if ceiling not in _TRUST_ORDER:
                return "unknown"
        elif self.enforce_unknown:
            ceiling = _THIRD
        elif not opt_in:
            # Egress is opt-in: without an explicit principal rule or the
            # unknown-principal enforcement switch, preserve 1.11 behavior.
            return None
        elif all(hint is None for hint in hints):
            # Opt-in without a known destination must not release facts.
            return "unknown"
        else:
            # A client hint cannot establish a trusted transport for an
            # unmapped principal; it can only narrow this server ceiling.
            ceiling = _THIRD

        claims = [hint for hint in hints if hint is not None]
        if any(hint not in _TRUST_ORDER for hint in claims):
            return "unknown"
        return min([ceiling, *claims], key=_TRUST_ORDER.index)


DEFAULT_POLICY = EgressPolicy()


# Only the two known non-restricted values from the canonical facts schema.
_EXTERNAL_SENSITIVITIES = ("internal", "confidential")


def is_fact_allowed_for_egress(
    fact: Mapping[str, Any],
    *,
    channel: str | None,
    principal: str | None = None,
    caller_identity: str | None = None,
) -> bool:
    """Return whether a hydrated fact is usable by the requested channel.

    ``channel`` is the resolved ceiling, not a raw request parameter.
    Identity arguments are retained for compatibility; they grant no access.
    """
    if channel == "local_offline":
        return True
    if fact.get("sensitivity") not in _EXTERNAL_SENSITIVITIES:
        return False
    policy = fact.get("egress_policy")
    if channel == "external_thirdparty":
        return policy == "external_allowed"
    if channel == "trusted_official":
        return policy in ("redacted_external", "external_allowed")
    return False


def filter_facts_for_egress(
    facts: Iterable[Mapping[str, Any]],
    *,
    channel: str | None,
    principal: str | None = None,
    caller_identity: str | None = None,
) -> list[Mapping[str, Any]]:
    """Return allowed facts in input order without mutating any input mapping."""
    return [
        fact
        for fact in facts
        if is_fact_allowed_for_egress(
            fact,
            channel=channel,
            principal=principal,
            caller_identity=caller_identity,
        )
    ]
