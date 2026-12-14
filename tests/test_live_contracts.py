"""No live accounts needed: verify probe evidence, pagination and optional checks."""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from yichen_research.cli import main
from yichen_research.core.doctor import run_doctor
from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
from yichen_research.core.registry import default_registry
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.catalog import ALL_SOCIAL_PLATFORMS
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


def response(data, status=200):
    return HttpResponse(status=status, url="", headers={}, body=json.dumps(data).encode())


def example(plat, action, kind="post"):
    return ResearchEnvelope("social_free", "social", action, "completed", items=[
        NormalizedItem("social", "social_free", plat, kind, "https://example.org/", title="title")])


class LiveContracts(unittest.TestCase):
    def test_offline_is_not_evidence(self):
        reg = default_registry(api_key="fixture")
        with patch.object(reg.get("social_sba").client, "account") as account:
            report = run_doctor(reg)
            self.assertIsNone(report["free_tier"]["ready"])
            self.assertIsNone(report["paid_api"]["authorized"])
            self.assertNotIn("live_probes", report)
            account.assert_not_called()

    def test_free_live_uses_a_sample_per_platform_without_paid_calls(self):
        reg = default_registry(api_key="fixture")
        p = reg.get("social_free")
        p.fetch = Mock(side_effect=lambda action, ts, **kw: example(
            ts[0].split(":")[0], action, {"profile":"profile", "hot":"hot_topic"}.get(action, "post")))
        p.search = Mock(side_effect=lambda qs, **kw: example(qs[0].split(":")[0], "search", "search_hit"))
        with patch.object(reg.get("social_sba").client, "_request") as request:
            report = run_doctor(reg, live=True, tier="free")
            request.assert_not_called()
        self.assertTrue(report["free_tier"]["ready"])
        self.assertEqual({row["platform"] for row in report["live_probes"]}, set(ALL_SOCIAL_PLATFORMS))
        self.assertEqual(p.fetch.call_count + p.search.call_count, 16)
        self.assertTrue(all(row["action"] and row["items"] == 1 for row in report["live_probes"]))

    def test_configured_is_not_authorized(self):
        reg = default_registry(api_key="")
        official = SocialOfficialProvider(douyin_cli_bin="fixture", cmd_runner=lambda *_: (
            0, '{"ok":true,"data":{"logged_in":true,"credential_status":"expired","reauthorization_required":true}}', ""))
        official.configured_channels = Mock(return_value={"douyin_open_cli": True})
        reg.get("social_tiered").official = official
        report = run_doctor(reg, live=True, tier="official")
        self.assertEqual(report["official_keys"]["configured"], 1)
        dy = report["official_keys"]["checks"]["douyin_open_cli"]
        self.assertFalse(dy["authorized"])
        self.assertIsNone(dy["data_ok"])
        self.assertFalse(report["ok"])

    def test_matrix_live_uses_status_does_not_mutate_static(self):
        reg = default_registry(api_key="")
        reg.get("social_sba").client.status = Mock(return_value={"platforms": [
            {"platform":"wechat_mp", "actions":["post","comments"], "paused_actions":["comments"]}]})
        with patch("yichen_research.cli.default_registry", return_value=reg):
            for live in (True, False):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(main(["matrix"] + (["--live"] if live else [])), 0)
                rows = json.loads(buf.getvalue())["platforms"]
                if live:
                    self.assertEqual(rows["wechat"]["paid_available"], ["post"])
                    self.assertEqual(rows["wechat"]["paid_paused"], ["comments"])
                    self.assertIsNone(rows["youtube"]["paid_available"])
                else:
                    self.assertNotIn("paid_available", rows["wechat"])

    def test_tiktok_comments_page_replies_dedup_and_limit(self):
        def wire(method, url, *_):
            args = parse_qs(urlparse(url).query)
            if "/reply/" in url:
                self.assertEqual(args["comment_id"], ["t1"])
                return response({"comments":[{"cid":"r1","text":"reply"}]})
            if args["cursor"] == ["0"]:
                return response({"comments":[{"cid":"t1","text":"1","reply_comment_total":1}],
                                 "has_more":1,"cursor":2})
            return response({"comments":[{"cid":"t1","text":"1"},{"cid":"t2","text":"2"}]})
        p = SocialFreeProvider(transport=wire)
        e = p.fetch("comments", ["tiktok:72000000000"], limit=3, include_replies=True)
        self.assertEqual([x.item_id for x in e.items], ["t1","r1","t2"])
        self.assertEqual(e.to_public_dict()["items"][1]["extra"]["parent_id"], "t1")

    def test_tiktok_reply_error_keeps_root_and_does_not_charge(self):
        def wire(method, url, *_):
            if "/reply/" in url:
                raise TimeoutError("optional")
            return response({"comments":[{"cid":"root","text":"1","reply_comment_total":1}]})
        p = TieredSocialProvider(free_provider=SocialFreeProvider(transport=wire), api_key="fixture")
        p.sba.fetch = Mock(side_effect=AssertionError("unexpected charge"))
        e = p.fetch("comments", ["tiktok:72000000000"], limit=3, include_replies=True)
        self.assertEqual((e.status, len(e.items)), ("partial", 1))
        self.assertIn("replies_unavailable", e.to_public_dict()["warnings"])
        p.sba.fetch.assert_not_called()

    def test_official_before_limited_index_and_quota_falls_back_free(self):
        router = TieredSocialProvider(api_key="fixture")
        router.free.can_handle_natively = Mock(return_value=False)
        router.official.can_handle = Mock(return_value=True)
        events = []
        def official(*args, **kwargs):
            events.append("official")
            return ResearchEnvelope("social_official", "social", "search", "failed",
                                    errors=[dict(platform="youtube", query="coffee", code="official_quota_unavailable")])
        def public(*args, **kwargs):
            events.append("free")
            return ResearchEnvelope("social_free", "social", "search", "completed")
        router.official.search = official
        router.free.search = public
        router.sba.search = Mock(side_effect=AssertionError("unexpected charge"))
        router.search(["youtube:coffee"], max_credits=1)
        self.assertEqual(events, ["official", "free"])
        router.sba.search.assert_not_called()

    def test_explicit_douyin_transcript_supplements_public_video(self):
        cmd = Mock(return_value=(0, json.dumps({"title":"Public video","id":"7400000000001"}), ""))
        off = SocialOfficialProvider(douyin_cli_bin="fixture", cmd_runner=lambda *_: (
            0, '{"ok":true,"data":{"data":{"high_quality_text":"Text"}}}', ""))
        router = TieredSocialProvider(free_provider=SocialFreeProvider(cmd_runner=cmd, transport=Mock()),
                                      official_provider=off, api_key="fixture")
        router.sba.fetch = Mock(side_effect=AssertionError("unexpected charge"))
        e = router.fetch("post",["douyin:7400000000001"],include_transcript=True)
        self.assertEqual((e.status, len(e.items), e.items[0].title, e.items[0].transcript),
                         ("completed",1,"Public video","Text"))
        router.sba.fetch.assert_not_called()

    def test_empty_search_never_triggers_paid_by_itself(self):
        p = TieredSocialProvider(api_key="fixture")
        p.free._search_one = Mock(return_value=([], {}, {}))
        p.sba.search = Mock(side_effect=AssertionError("unexpected charge"))
        result = p.search(["bilibili:does-not-exist"])
        self.assertEqual(result.errors[0]["code"], "empty_result")
        p.sba.search.assert_not_called()
