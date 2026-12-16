"""Offline unit tests for SocialBatchClient, SocialBatchProvider, and CLI."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from yichen_research.cli import build_parser, main as cli_main
from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_sba.client import SocialBatchClient, SocialBatchError
from yichen_research.providers.social_sba.free_preview import preview_single_url

if __package__:
    from .paid_fixture import preflight, receipt_dir
else:
    from paid_fixture import preflight, receipt_dir


class _MockTransport:
    """Recorded, deterministic HTTP transport for 100% offline tests."""

    def __init__(self, responses: List[Tuple[int, Dict[str, Any]]]) -> None:
        self.responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def __call__(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        timeout: float,
    ) -> Tuple[int, Dict[str, str], bytes]:
        parsed_body = json.loads(body.decode("utf-8")) if body else None
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": parsed_body,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError(f"Unexpected HTTP call: {method} {url}")
        status, payload = self.responses.pop(0)
        return status, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8")


class TestSocialBatchProvider(unittest.TestCase):
    def test_capabilities_offline_skips_network_and_refresh_discovers_16_platforms(self) -> None:
        platforms_16 = [
            {"platform": f"plat_{i}", "available": True, "paused_actions": ["comments"] if i == 1 else []}
            for i in range(1, 17)
        ]
        transport = _MockTransport([(200, {"platforms": platforms_16})])
        provider = SocialBatchProvider(api_key="", transport=transport)

        # Offline capabilities makes zero HTTP calls
        offline_caps = provider.capabilities(refresh=False)
        self.assertEqual(len(transport.calls), 0)
        self.assertEqual(offline_caps.platforms, [])

        # Refresh pulls live catalog dynamically (16 platforms + paused actions)
        live_caps = provider.capabilities(refresh=True)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(len(live_caps.platforms), 16)
        self.assertEqual(live_caps.paused_actions, ["plat_1:comments"])

    def test_quote_all_four_actions_zero_auth_and_exact_payloads(self) -> None:
        quote_ok = {
            "action": "search",
            "total_items": 1,
            "valid_items": 1,
            "invalid_items": 0,
            "estimated_total_credits": 10,
            "estimated_total_usd": 0.005,
            "reserved_total_credits": 10,
            "covered_by_signup_bonus": True,
            "items": [{"valid": True}],
        }
        transport = _MockTransport(
            [
                (200, {**quote_ok, "action": "post"}),
                (200, {**quote_ok, "action": "profile"}),
                (200, {**quote_ok, "action": "comments"}),
                (200, {**quote_ok, "action": "search"}),
            ]
        )
        provider = SocialBatchProvider(api_key="", transport=transport)

        q_post = provider.quote("posts", ["https://www.youtube.com/watch?v=abc"], include_transcript=True)
        self.assertEqual(q_post.action, "post")
        self.assertEqual(transport.calls[0]["body"]["action"], "post")
        self.assertEqual(transport.calls[0]["body"]["urls"], ["https://www.youtube.com/watch?v=abc"])
        self.assertTrue(transport.calls[0]["body"]["include_transcript"])
        self.assertNotIn("Authorization", transport.calls[0]["headers"])

        q_prof = provider.quote("profiles", ["x:@gengdaJ"], include_posts=True, limit=20)
        self.assertEqual(q_prof.action, "profile")
        self.assertEqual(transport.calls[1]["body"]["action"], "profile")
        self.assertEqual(transport.calls[1]["body"]["targets"], ["x:@gengdaJ"])

        q_comm = provider.quote("comments", ["https://x.com/gengdaJ/status/1"], limit=20)
        self.assertEqual(q_comm.action, "comments")
        self.assertEqual(transport.calls[2]["body"]["urls"], ["https://x.com/gengdaJ/status/1"])

        q_srch = provider.quote("search", ["tiktok:ai agent"], limit=20)
        self.assertEqual(q_srch.action, "search")
        self.assertEqual(
            transport.calls[3]["body"]["queries"],
            [{"platform": "tiktok", "query": "ai agent"}],
        )
        self.assertTrue(q_srch.covered_by_signup_bonus)

    def test_missing_api_key_raises_structured_401_without_network(self) -> None:
        transport = _MockTransport([])
        client = SocialBatchClient(api_key="", transport=transport)
        with self.assertRaises(SocialBatchError) as ctx:
            client.posts(["https://x.com/gengdaJ/status/1"])
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.code, "missing_api_key")
        self.assertIn("https://socialbatchapi.com/pricing", str(ctx.exception))
        self.assertEqual(len(transport.calls), 0)

    def test_posts_partial_failure_idempotency_and_cleaning(self) -> None:
        payload = {
            "batch": {
                "id": "bat_123",
                "status": "completed",
                "total": 2,
                "completed": 1,
                "failed": 1,
                "charged_credits": 10,
                "charged_usd": 0.005,
            },
            "items": [
                {
                    "id": "job_1",
                    "status": "completed",
                    "platform": "xiaohongshu",
                    "target": "https://www.xiaohongshu.com/explore/123",
                    "result": {
                        "id": "123",
                        "title": "Clean\u200b Title",
                        "text": "Body\u2066 text",
                        "created_at": 1700000000,
                        "stats": {"digg_count": "1.2万", "play_count": None},
                    },
                },
                {
                    "id": "job_2",
                    "status": "failed",
                    "platform": "tiktok",
                    "target": "https://www.tiktok.com/@bad/video/999",
                    "error": {"code": "not_found", "message": "Video deleted"},
                },
            ],
        }
        transport = _MockTransport([*preflight("post", ["xiaohongshu", "tiktok"], 20), (200, payload)])
        provider = SocialBatchProvider(api_key="test_key_only", transport=transport, receipt_dir=receipt_dir(self))
        urls = ["https://www.xiaohongshu.com/explore/123", "https://www.tiktok.com/@bad/video/999"]
        env = provider.fetch("post", urls, max_credits=20)

        status, quote, order = transport.calls
        self.assertTrue(status["url"].endswith("/v1/status"))
        self.assertTrue(quote["url"].endswith("/v1/quote"))
        self.assertTrue(order["url"].endswith("/v1/posts"))
        for request in (status, quote):
            self.assertNotIn("Authorization", request["headers"])
        self.assertEqual(quote["body"]["urls"], urls)
        self.assertEqual(order["body"]["urls"], urls)
        self.assertEqual(order["body"]["max_new_hold_credits"], 20)
        self.assertEqual(order["headers"]["Authorization"], "Bearer test_key_only")
        self.assertIn("Idempotency-Key", order["headers"])
        self.assertEqual(env.status, "partial")
        self.assertEqual(len(env.items), 1)
        self.assertEqual(len(env.errors), 1)
        self.assertEqual(env.billing["failed_items_cost_credits"], 0)
        self.assertEqual(env.items[0].title, "Clean Title")
        self.assertEqual(env.items[0].text, "Body text")
        self.assertEqual(env.items[0].metrics["likes"], 12000)
        self.assertIsNone(env.items[0].metrics["views"])
        self.assertTrue(env.items[0].approx_metrics["likes"])

    def test_async_202_polling_resolves_batch(self) -> None:
        transport = _MockTransport(
            [
                *preflight("profile", ["x"], 10),
                (202, {"batch_id": "bat_async_1", "batch": {"id": "bat_async_1", "status": "queued"}}),
                (
                    200,
                    {
                        "batch": {"id": "bat_async_1", "status": "completed", "total": 1, "completed": 1, "failed": 0},
                        "items": [
                            {
                                "id": "job_a1",
                                "status": "completed",
                                "platform": "x",
                                "target": "x:@gengdaJ",
                                "result": {
                                    "profile": {
                                        "id": "u1",
                                        "name": "Yichen",
                                        "handle": "gengdaJ",
                                        "stats": {"followers": "50K"},
                                    },
                                    "recent_posts": [
                                        {"id": "p1", "text": "Hello", "stats": {"likes": 42, "views": 0}}
                                    ],
                                },
                            }
                        ],
                    },
                ),
            ]
        )
        provider = SocialBatchProvider(api_key="test_key_only", transport=transport, receipt_dir=receipt_dir(self))
        env = provider.fetch("profile", ["x:@gengdaJ"], poll=True, max_wait_sec=5.0,
                             include_posts=True, max_credits=10)
        self.assertEqual(len(transport.calls), 4)
        self.assertTrue(transport.calls[1]["body"]["include_posts"])
        self.assertTrue(transport.calls[2]["body"]["include_posts"])
        self.assertTrue(transport.calls[3]["url"].endswith("/v1/batches/bat_async_1?format=json&limit=200&offset=0"))
        self.assertEqual(env.status, "completed")
        self.assertEqual(len(env.items), 2)  # 1 profile + 1 recent post
        self.assertEqual(env.items[0].item_type, "profile")
        self.assertEqual(env.items[0].metrics["followers"], 50000)
        self.assertEqual(env.items[1].metrics["views"], 0)

    def test_preview_unsupported_platform_returns_clean_error(self) -> None:
        env = preview_single_url("https://www.instagram.com/p/ABC123/")
        self.assertEqual(env.status, "failed")
        self.assertEqual(env.errors[0]["code"], "preview_unsupported_platform")


class TestCLI(unittest.TestCase):
    def test_global_flags_accepted_before_and_after_subcommand(self) -> None:
        parser = build_parser()
        args_before = parser.parse_args(["--format", "markdown", "preview", "https://youtu.be/dQw4w9WgXcQ"])
        args_after = parser.parse_args(["preview", "https://youtu.be/dQw4w9WgXcQ", "--format", "markdown"])
        self.assertEqual(args_before.format, "markdown")
        self.assertEqual(args_after.format, "markdown")

    def test_cli_providers_offline_and_aggregate_demo(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["providers", "--offline"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        ids = [p["provider_id"] for p in data["active_providers"]]
        self.assertEqual(ids[0], "social_tiered")
        self.assertEqual(set(ids), {"social_tiered", "social_free", "social_official", "social_sba"})
        # Planned domains intentionally omitted from public `providers` output to keep Agent context minimal.
        self.assertNotIn("planned_domains", data)

        demo_path = Path(__file__).resolve().parent.parent / "examples" / "social_quote_and_clean_demo.json"
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = cli_main(["aggregate", str(demo_path), "--token-budget", "8000"])
        self.assertEqual(rc2, 0)
        agg = json.loads(buf2.getvalue())
        self.assertEqual(agg["unique_items"], 3)
        self.assertEqual(agg["selected_count"], 3)


if __name__ == "__main__":
    unittest.main()
