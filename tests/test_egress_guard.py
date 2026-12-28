"""Pure policy contract. No store validation: even malformed legacy rows matter."""

import inspect
import unittest
from copy import deepcopy


def _fact(fact_id, policy, sensitivity="internal"):
    return {"fact_id": fact_id, "egress_policy": policy, "sensitivity": sensitivity}


class EgressGuardTest(unittest.TestCase):
    def setUp(self):
        from mimir_v8.egress_guard import filter_facts_for_egress

        self.filter = filter_facts_for_egress
        self.allowed = _fact("allowed", "external_allowed")
        self.confidential = _fact("confidential", "external_allowed", "confidential")
        self.redacted = _fact("redacted", "redacted_external")
        self.facts = [
            _fact("local", "local_only"),
            self.allowed,
            _fact("restricted", "external_allowed", "restricted"),
            _fact("restricted-redacted", "redacted_external", "restricted"),
            self.redacted,
            _fact("null", None),
            {"fact_id": "missing", "sensitivity": "internal"},
            _fact("empty", ""),
            _fact("unknown", "future_policy"),
            _fact("padded", "external_allowed "),
            _fact("wrong-case", "EXTERNAL_ALLOWED"),
            self.confidential,
        ]

    def test_thirdparty_requires_exact_allowlist_and_preserves_inputs(self):
        original = deepcopy(self.facts)
        result = self.filter(self.facts, channel="external_thirdparty")
        self.assertEqual(self.facts, original)
        self.assertEqual(result, [self.allowed, self.confidential])

    def test_official_also_accepts_redacted_but_never_restricted(self):
        result = self.filter(self.facts, channel="trusted_official")
        self.assertEqual(result, [self.allowed, self.redacted, self.confidential])

    def test_local_preserves_all_acl_visible_rows(self):
        original = deepcopy(self.facts)
        self.assertEqual(self.filter(self.facts, channel="local_offline"), original)

    def test_unknown_or_absent_channel_fails_closed(self):
        for channel in ("future_channel", "local_offline ", "", None):
            with self.subTest(channel=channel):
                self.assertEqual(self.filter(self.facts, channel=channel), [])

    def test_reserved_identity_parameters_are_explicit_optional_and_do_not_elevate(self):
        parameters = inspect.signature(self.filter).parameters
        for name in ("principal", "caller_identity"):
            self.assertIn(name, parameters)
            self.assertIsNone(parameters[name].default)
        result = self.filter(self.facts, channel="external_thirdparty",
                             principal="synthetic-reader", caller_identity="local_offline")
        self.assertEqual(result, [self.allowed, self.confidential])

    def test_null_policy_is_never_allowed_for_thirdparties(self):
        self.assertEqual(self.filter([_fact("null", None)], channel="external_thirdparty"), [])

    def test_external_channels_require_known_nonrestricted_sensitivity(self):
        for channel in ("external_thirdparty", "trusted_official"):
            for sensitivity in (None, "", "unknown", "RESTRICTED"):
                with self.subTest(channel=channel, sensitivity=sensitivity):
                    row = _fact("malformed", "external_allowed", sensitivity)
                    self.assertEqual(self.filter([row], channel=channel), [])


if __name__ == "__main__":
    unittest.main()
