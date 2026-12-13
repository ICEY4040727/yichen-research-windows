"""Exercise the public CLI with a local wire. No real keys, network or job creation."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research.cli import main
from yichen_research.core.interface import ResearchEnvelope
from yichen_research.core.registry import default_registry
from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_sba.client import SocialBatchError

VIDEO = "https://www.tiktok.com/@tiktok/video/7106594312292453675"


class BudgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = patch.dict(os.environ, {"YICHEN_RESEARCH_STATE_DIR": tmp.name,
                                         "SOCIALBATCH_API_KEY": "offline-fixture"}, clear=True)
        config.start()
        self.addCleanup(config.stop)
        self.requests = []

    def transport(self, method, url, headers, body, timeout):
        path = urlsplit(url).path
        self.requests.append((method, path, headers.get("Idempotency-Key")))
        if path == "/v1/status":
            result = {"platforms": [{"platform": "tiktok", "actions": ["comments", "search"]}]}
        elif path == "/v1/quote":
            result = {"action": json.loads(body)["action"], "valid_items": 1, "invalid_items": 0,
                      "total_items": 1, "items": [{"valid": True, "platform": "tiktok"}],
                      "estimated_total_credits": 4, "reserved_total_credits": 4}
        elif path == "/v1/batches/bat_fixture":
            result = {"batch": {"id": "bat_fixture", "status": "completed", "action": "comments",
                                "total": 1, "charged_credits": 4},
                      "items": [{"status": "completed", "target": VIDEO, "platform": "tiktok",
                                 "result": {"comments": [{"text": "offline", "id": "c1"}]}}]}
        else:
            return 202, {}, b'{"batch_id":"bat_fixture","batch":{"id":"bat_fixture","status":"queued"},"items":null}'
        return 200, {}, json.dumps(result).encode()

    def registry(self, **kwargs):
        reg = default_registry(**kwargs)
        reg.get("social_sba").client._transport = self.transport
        tiered = reg.get("social")
        tiered.official.can_handle = lambda *args, **kwargs: False
        tiered.free.fetch = lambda *args, **kwargs: ResearchEnvelope(
            "social_free", "social", "comments", "failed",
            errors=[{"code": "unavailable", "target": VIDEO, "platform": "tiktok"}])
        tiered.free.search = lambda *args, **kwargs: ResearchEnvelope(
            "social_free", "social", "search", "failed",
            errors=[{"code": "unavailable", "query": "test", "platform": "tiktok"}])
        return reg

    def cli(self, *args):
        buf = io.StringIO()
        with patch("yichen_research.cli.default_registry", self.registry), \
                patch("yichen_research.cli._autoload_dotenv"), redirect_stdout(buf):
            rc = main(list(args))
        self.assertNotIn("offline-fixture", buf.getvalue())
        return rc, json.loads(buf.getvalue())

    def test_key_alone_cannot_enable_auto_or_direct_spending(self):
        for argv in (["comments", VIDEO], ["search", "--query", "tiktok:test"],
                     ["--tier", "sba", "comments", VIDEO],
                     ["--tier", "sba", "profiles", "tiktok:@fixture"],
                     ["--provider", "social_sba", "posts", VIDEO],
                     ["--provider", "social_sba", "comments", VIDEO, "--max-credits", "0"]):
            with self.subTest(argv=argv):
                self.requests.clear()
                rc, _ = self.cli(*argv)
                self.assertEqual([path for _, path, _ in self.requests], [])
                self.assertEqual(rc, 2)

    def test_environment_key_never_grants_spending_to_a_python_provider(self):
        provider = SocialBatchProvider(transport=self.transport)
        with self.assertRaises(SocialBatchError) as ctx:
            provider.fetch("comments", [VIDEO], wait=False)
        self.assertEqual(ctx.exception.code, "budget_required")
        self.assertFalse(self.requests)

    def test_explicit_rest_budget_still_preflights_polls_and_preserves_idempotency(self):
        for tier in ("auto", "sba"):
            with self.subTest(tier=tier):
                self.requests.clear()
                rc, result = self.cli("--tier", tier, "comments", VIDEO, "--max-credits", "4",
                                      "--idempotency-key", "stable")
                self.assertEqual(rc, 0)
                self.assertEqual(result["items"][0]["text"], "offline")
                self.assertEqual([p for _, p, _ in self.requests],
                                 ["/v1/status", "/v1/quote", "/v1/comments", "/v1/batches/bat_fixture"])
                self.assertEqual(self.requests[2][-1], "stable")

    def test_approval_below_quote_never_submits(self):
        rc, result = self.cli("--tier", "sba", "comments", VIDEO, "--max-credits", "3")
        self.assertEqual((rc, result["code"]), (2, "budget_exceeded"))
        self.assertEqual([p for _, p, _ in self.requests], ["/v1/status", "/v1/quote"])
