"""In-process /v8/query -> real QueryKernel, with synthetic dependencies only."""

import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from mimir_v8.api import ServiceContext, create_app
from mimir_v8.auth import Principal, TokenStore
from mimir_v8.query import QueryKernel, QueryRequest
from mimir_v8.store import CanonicalStore


READER = "synthetic-reader"
QUERY = {"text": "synthetic recall policy", "fact_type": "iron_rule",
         "use_anchor": False, "limit": 4}
VISIBLE = ["local", "restricted", "redacted", "allowed"]


def _row(fact_id, policy, sensitivity="internal"):
    return {
        "fact_id": fact_id, "content": f"synthetic {fact_id}", "summary": fact_id,
        "status": "active", "owner_principal": "synthetic-owner", "domain": "knowledge",
        "fact_type": "iron_rule", "confidence_score": 0.9, "current_version": 1,
        "updated_at": "2025-01-01T00:00:00+00:00", "sensitivity": sensitivity,
        "egress_policy": policy,
    }


class EgressQueryTest(unittest.TestCase):
    def setUp(self):
        rows = [
            _row("denied", "external_allowed"),
            _row("local", "local_only"),
            _row("restricted", "external_allowed", "restricted"),
            _row("redacted", "redacted_external"),
            _row("allowed", "external_allowed"),
        ]
        self.facts = {row["fact_id"]: row for row in rows}
        self.store = Mock(spec=CanonicalStore)
        self.store.get_fact.side_effect = lambda key: self.facts[key].copy()
        self.store.can_read.side_effect = self._can_read
        self.fts = Mock()
        self.fts.search_ids.return_value = list(self.facts)
        self.kernel = QueryKernel(self.store, fts=self.fts)
        self.enterContext(patch.object(self.kernel, "_evidence_for", return_value=[]))
        self.enterContext(patch("mimir_v8.opinion.OpinionService.get_opinions_for_facts",
                                return_value=[]))
        tokens = Mock(spec=TokenStore)
        tokens.authenticate.return_value = Principal(READER, frozenset({"read"}))
        context = ServiceContext(store=self.store, token_store=tokens, query=self.kernel)
        self.client = self.enterContext(TestClient(create_app(context)))

    @staticmethod
    def _can_read(fact_id, principal_id, *, is_admin, roles):
        return principal_id == READER and not is_admin and fact_id != "denied"

    def _post(self, **options):
        response = self.client.post("/v8/query", json={**QUERY, **options})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _assert_hits(self, result, expected):
        self.assertEqual([row["fact_id"] for row in result["results"]], expected)
        self.assertEqual(result["budget"]["returned"], len(expected))
        self.assertEqual(result["filtered"]["acl"], 1)

    def test_legacy_api_and_kernel_keep_all_acl_visible_facts(self):
        direct = self.kernel.search(QueryRequest(principal_id=READER, **QUERY))
        self._assert_hits(direct, VISIBLE)
        self.assertEqual(self._post(), direct)

    def test_channel_hint_alone_or_explicit_false_preserves_legacy_response(self):
        legacy = self._post()
        for options in ({}, {"use_egress_guard": False}):
            with self.subTest(options=options):
                self.assertEqual(self._post(egress_channel="external_thirdparty", **options),
                                 legacy)

    def test_opt_in_filters_inside_kernel_after_acl_without_padding(self):
        # Snapshot before the handler can post-filter or mutate the kernel response.
        search = self.kernel.search
        snapshots = []

        def capture(request):
            result = search(request)
            snapshots.append(deepcopy(result))
            return result

        with patch.object(self.kernel, "search", side_effect=capture) as spy:
            response = self._post(use_egress_guard=True, egress_channel="external_thirdparty")

        spy.assert_called_once()
        request = spy.call_args.args[0]
        self.assertIsInstance(request, QueryRequest)
        self.assertEqual(request.principal_id, READER)
        self.assertTrue(request.use_egress_guard)
        self.assertEqual(request.egress_channel, "external_thirdparty")
        self.fts.search_ids.assert_called_once()
        for method in (self.store.get_fact, self.store.can_read):
            self.assertCountEqual([call.args[0] for call in method.call_args_list], self.facts)
        self._assert_hits(snapshots[0], ["allowed"])
        self._assert_hits(response, ["allowed"])
        self.assertEqual(response["budget"]["requested"], QUERY["limit"])
        self.assertLess(len(response["results"]), QUERY["limit"])

    def test_kernel_channel_policy_never_overrides_acl(self):
        for channel, expected in (("local_offline", VISIBLE),
                                  ("trusted_official", ["redacted", "allowed"]),
                                  ("unknown", [])):
            with self.subTest(channel=channel):
                request = QueryRequest(principal_id=READER, use_egress_guard=True,
                                       egress_channel=channel, **QUERY)
                self._assert_hits(self.kernel.search(request), expected)

    def test_missing_or_unknown_channel_returns_no_facts_on_opt_in(self):
        for channel in (None, "", "unsupported"):
            with self.subTest(channel=channel):
                result = self._post(use_egress_guard=True, egress_channel=channel)
                self._assert_hits(result, [])
                self.assertEqual(result["filtered"]["egress"], len(VISIBLE))

    def test_index_and_explanation_only_identify_permitted_hits(self):
        body = {**QUERY, "detail": "index", "use_egress_guard": True,
                "egress_channel": "external_thirdparty"}
        response = self.client.post("/v8/query?trace=true", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self._assert_hits(result, ["allowed"])
        self.assertIn("recall_cursor", result)
        self.assertEqual(result["budget"]["drop_reasons"]["egress"], 3)
        for blocked in ("local", "restricted", "redacted", "denied"):
            self.assertNotIn(f'"{blocked}"', response.text)

    def test_trace_route_does_not_silently_accept_unsupported_opt_in(self):
        body = {**QUERY, "use_egress_guard": True, "egress_channel": "external_thirdparty"}
        response = self.client.post("/v12/search/trace", json=body)
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
