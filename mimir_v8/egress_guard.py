"""Pure egress policy checks for hydrated Mímir facts.

The channel supplied by a request is only a sandbox context hint. Production
callers must derive trust from authenticated server-side principal/token data.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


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

    ``principal`` and ``caller_identity`` are reserved for a future server-side
    identity-to-channel policy. They deliberately do not let client claims
    elevate trust in this sandbox prototype.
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
