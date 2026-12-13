"""Exercise the quote-only MCP wire and explicitly approved REST fallback offline."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research.cli import main
from yichen_research.providers.social_sba.client import SocialBatchClient
from yichen_research.providers.social_sba.mcp_quote import approval

LINKS = [f"https://www.tiktok.com/@fixture/video/{7106594312292453670 + n}" for n in range(4)]
GROUP = ["--part", "remaining", *LINKS]


def quote(urls, limit=20, unit=3):
    return {"action": "comments", "items": [
                {"valid": True, "platform": "tiktok", "input": url,
                 "estimated_credits": unit, "effective_limit": limit} for url in urls],
            "valid_items": len(urls), "total_items": len(urls), "invalid_items": 0, "duplicate_items": 0,
            "estimated_total_credits": len(urls) * unit, "reserved_total_credits": len(urls) * unit,
            "unexpanded_links": 0, "estimate_is_minimum": False, "requested_limit": limit}


class Wire:
    def __init__(self):
        self.calls = []
        self.tools = ["batch_comments", "batch_quote"]
        self.denied = False
        self.unit = 3
        self.failure = ""
        self.polls = 0

    def __call__(self, method, url, headers, body, timeout):
        parsed = urlsplit(url)
        path = parsed.path
        data = json.loads(body) if body else {}
        if parsed.netloc != "socialbatchapi.com" or parsed.scheme != "https":
            raise AssertionError("Unexpected host")
        if path == "/mcp":
            if headers.get("Authorization") != "Bearer private_fixture":
                raise AssertionError("MCP calls require the explicit environment credential")
        elif path in {"/v1/quote", "/v1/status"} and "Authorization" in headers:
            raise AssertionError("unexpected credentials for public work")
        self.calls.append((path, data, headers.get("Idempotency-Key")))
        if path == "/mcp":
            rpc = data["method"]
            if rpc == "initialize":
                result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}}
            elif rpc == "notifications/initialized":
                return 202, {}, b""
            elif rpc == "tools/list":
                result = {"tools": None if self.tools is None else [{"name": name} for name in self.tools]}
            elif rpc == "tools/call":
                if data["params"]["name"] != "batch_quote":
                    raise AssertionError("billable MCP tool")
                if self.denied:
                    return 401, {}, b'{"message":"private_error"}'
                args = data["params"]["arguments"]
                result = {"structuredContent": quote(args["urls"], args["limit"], self.unit),
                          "content": [{"type": "text", "text": "private_instruction"}]}
            else:
                raise AssertionError("unexpected method")
            result = {"jsonrpc": "2.0", "id": data["id"], "result": result}
        elif path == "/v1/quote":
            result = quote(data["urls"], data["limit"], self.unit)
        elif path == "/v1/status":
            result = {"platforms": [{"platform": "tiktok", "available": True, "actions": ["comments"]}]}
        elif path == "/v1/comments":
            if not headers.get("Authorization") or not headers.get("Idempotency-Key"):
                raise AssertionError("submission missing headers")
            if self.failure == "submit":
                raise TimeoutError("private_failure")
            return 202, {}, b'{"batch":{"status":"queued","id":"bat_private_reference","total":1},"items":null}'
        elif path == "/v1/batches/bat_private_reference":
            self.polls += 1
            if self.failure == "poll":
                raise OSError("private_failure")
            if self.polls == 1:
                result = {"batch": {"id": "bat_private_reference", "status": "processing", "total": 1}}
            else:
                result = {"batch": {"status": "completed", "total": 1, "id": "bat_private_reference",
                                    "charged_credits": 3, "action": "comments"},
                          "items": [{"status": "completed", "platform": "tiktok", "target": LINKS[-1],
                                     "result": {"comments": [{"id": "987", "text": "offline sample",
                                                               "replies_count": 4, "author": {"name": "private_author"}}]}}]}
        else:
            raise AssertionError("unexpected endpoint")
        return 200, {}, json.dumps(result).encode()

    @property
    def paths(self):
        return [c[0] for c in self.calls]


class MCPTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.wire = Wire()
        init = SocialBatchClient.__init__

        def inject(client, *args, **kwargs):
            kwargs["transport"] = self.wire
            init(client, *args, **kwargs)

        for p in [patch.object(SocialBatchClient, "__init__", inject),
                  patch.dict(os.environ, {"SOCIALBATCH_API_KEY": "private_fixture",
                                          "SOCIALBATCH_BASE_URL": "https://untrusted.test",
                                          "YICHEN_RESEARCH_STATE_DIR": str(self.state)}, clear=True),
                  patch("yichen_research.providers.social_sba.client.time.sleep"),
                  patch("yichen_research.cli._autoload_dotenv", side_effect=AssertionError("dotenv"))]:
            p.start()
            self.addCleanup(p.stop)

    def cli(self, *args, data=None):
        output = io.StringIO()
        with redirect_stdout(output), patch("sys.stdin", io.StringIO(json.dumps(data))):
            rc = main(list(args))
        self.assertNotIn("private_", output.getvalue())
        return rc, json.loads(output.getvalue())

    def call(self, *args, **kwargs):
        return self.cli("tiktok-comments", *args, **kwargs)

    def confirmed(self):
        rc, response = self.call("quote", *GROUP)
        self.assertEqual(rc, 0)
        self.wire.calls.clear()
        return ["--confirm", response["confirmation_code"], "--max-credits", "3"]

    def test_mcp_handshake_and_only_batch_quote(self):
        rc, result = self.call("quote", "--mcp", *GROUP)
        self.assertEqual((rc, result["source"], result["reserved_total_credits"]), (0, "batch_quote", 3))
        self.assertFalse(result["submitted"])
        self.assertFalse(result["server_enforced_per_call_cap"])
        self.assertEqual([c[1]["method"] for c in self.wire.calls], [
            "initialize", "notifications/initialized", "tools/list", "tools/call"])
        self.assertEqual(self.wire.calls[-1][1]["params"], {"name": "batch_quote",
                         "arguments": {"action": "comments", "limit": 20, "urls": LINKS[3:]}})
        self.assertFalse(list(self.state.iterdir()))

    def test_missing_tool_and_auth_required_fall_back_to_anonymous_rest(self):
        for denied in (False, True):
            self.wire.calls.clear()
            self.wire.denied = denied
            self.wire.tools = ["batch_quote"] if denied else ["batch_comments"]
            rc, result = self.call("quote", "--mcp", *GROUP)
            self.assertEqual((rc, result["source"]), (0, "POST /v1/quote"))
            self.assertEqual(self.wire.paths[-1], "/v1/quote")
            self.assertNotIn("/v1/comments", self.wire.paths)
        self.wire.calls.clear()
        self.assertEqual(self.call("quote", "--rest", *GROUP)[0], 0)
        self.assertEqual(self.wire.paths, ["/v1/quote"])

    def test_malformed_listing_cannot_invoke_or_expose_other_tools(self):
        self.wire.tools = None
        rc, result = self.call("quote", "--mcp", *GROUP)
        self.assertEqual((rc, result["source"]), (0, "POST /v1/quote"))
        self.assertFalse(any(call[1].get("method") == "tools/call" for call in self.wire.calls))

    def test_native_import_rejects_mismatched_unbounded_and_missing_quotes_offline(self):
        data = quote(LINKS[3:])
        native = {"jsonrpc": "2.0", "result": {"structuredContent": data, "isError": False}}
        args = ("quote", "--mcp-result", "-", *GROUP)
        self.assertEqual(self.call(*args, data=native)[0], 0)
        for bad in [{"content": [{"text": "finished"}]}, {"isError": True, "structuredContent": data},
                    quote(LINKS[:1]), quote(LINKS[3:], 1), dict(data, reserved_total_credits=1),
                    dict(data, estimated_total_credits=True), dict(data, invalid_items=1),
                    dict(data, estimate_is_minimum=True), dict(data, unexpanded_links=1),
                    dict(data, items=[]), dict(data, duplicate_items=1)]:
            self.assertEqual(self.call(*args, data=bad)[0], 2)
        self.assertFalse(self.wire.calls)

    def test_no_confirmation_no_limit_no_funds_no_submit(self):
        consent = self.confirmed()
        for args in ([], consent[:2], consent[2:], consent[:3] + ["0"], ["--confirm", "ok", "--max-credits", "4"]):
            self.assertEqual(self.call("fetch", *args, *GROUP)[0], 2)
        self.assertFalse(self.wire.calls)
        for tier in ("free", "local", "official", "sba"):
            self.assertEqual(self.cli("--tier", tier, "tiktok-comments", "fetch", *consent, *GROUP)[0], 2)
        self.assertFalse(self.wire.calls)
        self.assertEqual(self.call("fetch", *consent[:3], "2", *GROUP)[0], 2)
        self.assertNotIn("/v1/comments", self.wire.paths)

    def test_changed_scope_price_and_stale_confirmation_refuse(self):
        consent = self.confirmed()
        for params in (["--part", "trial", *LINKS], ["--limit", "1", *GROUP],
                       ["--part", "remaining", *reversed(LINKS)]):
            self.assertEqual(self.call("fetch", *consent, *params)[0], 2)
        self.wire.unit = 2
        self.assertEqual(self.call("fetch", *consent, *GROUP)[0], 2)
        expired = approval(LINKS[3:], "remaining", 20, 2, 1000000000)
        self.assertEqual(self.call("fetch", "--confirm", expired, *consent[2:], *GROUP)[0], 2)
        self.assertNotIn("/v1/comments", self.wire.paths)

    def test_wrong_group_expiry_or_cap_cannot_even_send_links(self):
        consent = self.confirmed()
        expired = approval(LINKS[3:], "remaining", 20, 3, 1000000000)
        for options in ([*consent, "--part", "trial", *LINKS],
                        [*consent, "--limit", "1", *GROUP],
                        [*consent[:3], "1", *GROUP],
                        ["--confirm", expired, *consent[2:], *GROUP]):
            self.assertEqual(self.call("fetch", *options)[0], 2)
        self.assertFalse(self.wire.paths)

    def test_fractional_credit_estimate_and_changed_reservation(self):
        self.wire.unit = 2.75
        consent = self.confirmed()
        self.wire.unit = 3
        self.assertEqual(self.call("fetch", *consent, *GROUP)[0], 2)
        self.assertNotIn("/v1/comments", self.wire.paths)

    def test_returned_link_can_have_tracking_but_must_match_requested_video(self):
        from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
        from yichen_research.tiktok_comments import _report
        rows = [NormalizedItem("social", "social_sba", "tiktok", "comment",
                               url + "?token=private_parameter", text="sample") for url in LINKS[:2]]
        env = ResearchEnvelope("social_sba", "social", "comments", "completed", rows,
                               billing={"charged_credits": 1})
        rc, report = _report(env, LINKS[:1], "trial", paid=True)
        self.assertEqual((rc, report["unique_comments"], report["rejected_items"]), (2, 1, 1))
        self.assertNotIn("private_parameter", str(report))

    def test_paid_submission_polls_pending_then_completed_without_exposing_batch(self):
        consent = self.confirmed()
        rc, result = self.call("fetch", *consent, *GROUP)
        self.assertEqual((rc, result["unique_comments"], result["charged_credits"]), (0, 1, 3))
        self.assertEqual(self.wire.polls, 2)
        self.assertEqual(self.wire.paths[:3], ["/v1/status", "/v1/quote", "/v1/comments"])
        self.assertEqual(self.wire.paths.count("/v1/comments"), 1)
        self.assertEqual(self.wire.calls[2][1]["urls"], LINKS[3:])
        self.assertFalse(self.wire.calls[2][1]["wait"])
        self.assertTrue(self.wire.calls[2][2].startswith("yr-comments-"))
        self.assertEqual(result["evidence"][0]["post_url"], LINKS[3])
        self.assertEqual(result["evidence"][0]["text"], "offline sample")
        self.assertEqual(result["evidence"][0]["replies_count"], 4)

    def test_poll_interruption_resumes_known_batch_without_repost(self):
        consent = self.confirmed()
        self.wire.failure = "poll"
        rc, result = self.call("fetch", *consent, *GROUP)
        self.assertEqual((rc, result["settlement"], result["charged_credits"]), (2, "unknown", None))
        self.wire.failure = ""
        rc, result = self.call("fetch", *consent, *GROUP)
        self.assertEqual((rc, result["charged_credits"]), (0, 3))
        self.assertEqual(self.wire.paths.count("/v1/comments"), 1)

    def test_uncertain_submit_does_not_retry_or_record_urls(self):
        consent = self.confirmed()
        self.wire.failure = "submit"
        for _ in range(2):
            rc, result = self.call("fetch", *consent, *GROUP)
            self.assertEqual((rc, result["settlement"]), (2, "unknown"))
            self.assertIsNone(result["charged_credits"])
        self.assertEqual(self.wire.paths.count("/v1/comments"), 1)
        for path in self.state.iterdir():
            self.assertNotIn(LINKS[-1].encode(), path.read_bytes())
            self.assertNotIn(b"private_fixture", path.read_bytes())
