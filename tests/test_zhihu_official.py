"""Sanitized shapes observed on the Zhihu Open Platform on 2026-12-12."""
import json
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


def resp(data, status=200):
    return HttpResponse(status, "", {}, json.dumps(data).encode())


def allowance(remaining=3):
    return resp({"Code": 0, "Data": [{"APIID": "zhihu_search", "RemainingQuota": remaining}]})


def api(transport):
    return SocialOfficialProvider(zhihu_open_token="example", transport=transport)


class ZhihuOfficial(unittest.TestCase):
    def test_live_envelope_and_normalized_fields(self):
        row = {"Title": "  测试标题", "ContentID": "100", "ContentType": "answer",
               "Url": "https://www.zhihu.com/question/1/answer/100", "ContentText": "正文",
               "VoteUpCount": 0, "CommentCount": 4, "AuthorName": "测试作者",
               "CreateTime": 1704067200}
        payload = {"Code": 0, "Message": "OK", "Data": {
            "HasMore": True, "SearchHashId": "local", "Items": [row, dict(row, ContentID="101")]}}

        transport = Mock(side_effect=[allowance(), resp(payload)])
        out = api(transport).search(["zhihu:人工智能"], limit=1)
        self.assertEqual(out.status, "completed", out.errors)
        self.assertEqual(len(out.items), 1)
        item = out.items[0]
        self.assertEqual((item.title, item.text, item.author_name), ("测试标题", "正文", "测试作者"))
        self.assertEqual((item.item_id, item.canonical_url), ("100", row["Url"]))
        self.assertEqual((item.metrics["likes"], item.metrics["comments"]), (0, 4))
        self.assertEqual(item.published_at, "2024-01-01T00:00:00+00:00")
        calls = [call.args for call in transport.call_args_list]
        self.assertEqual([urlsplit(a[1]).path for a in calls], ["/api/v1/quota", "/api/v1/content/zhihu_search"])
        self.assertEqual(parse_qs(urlsplit(calls[0][1]).query), {"APIIDs": ["zhihu_search"]})
        self.assertEqual(parse_qs(urlsplit(calls[1][1]).query), {"Query": ["人工智能"], "Count": ["1"]})
        for method, url, headers, body, _, follow in calls:
            self.assertEqual((method, urlsplit(url).netloc, body, follow), ("GET", "developer.zhihu.com", None, False))
            self.assertTrue(headers["X-Request-Timestamp"].isdigit())
            self.assertEqual(headers["Authorization"], "Bearer example")

    def test_legacy_cli_and_wrapped_cli(self):
        for payload in ([{"id": "a", "title": "Title"}],
                        {"items": [{"id": "a", "title": "Title"}]},
                        {"data": [{"content_id": "a", "title": "Title"}]},
                        {"data": {"items": [{"id": "a", "title": "Title"}]}},
                        {"Code": 0, "Data": {"Items": [{"ContentID": "a", "Title": "Title"}]}}):
            with self.subTest(shape=type(payload).__name__):
                transport = Mock(side_effect=AssertionError("no API from CLI adapter"))
                p = SocialOfficialProvider(zhihu_open_token="", zhihu_cli_bin="fixture", transport=transport,
                                           cmd_runner=Mock(return_value=(0, json.dumps(payload), "")))
                out = p.search(["zhihu:q"])
                self.assertEqual([(i.item_id, i.title) for i in out.items], [("a", "Title")])
                self.assertIsNone(out.items[0].metrics.get("likes"))
                transport.assert_not_called()

    def test_quota_is_checked_for_each_query(self):
        transport = Mock(side_effect=[allowance(2), resp({"Code": 0, "Data": {"Items": [
            {"Title": "first", "ContentID": "1"}]}}), allowance(0)])
        out = api(transport).search(["zhihu:first", "zhihu:second"])
        self.assertEqual(out.status, "partial")
        self.assertEqual([i.title for i in out.items], ["first"])
        self.assertEqual(out.errors[0]["code"], "official_quota_unavailable")
        self.assertEqual(transport.call_count, 3)

    def test_lagging_quota_report_cannot_reuse_last_free_call_in_batch(self):
        transport = Mock(side_effect=[allowance(1), resp({"Code": 0, "Data": {"Items": []}}),
                                      allowance(1), resp({"Code": 0, "Data": {"Items": []}})])
        out = api(transport).search(["zhihu:one", "zhihu:two"])
        self.assertEqual([e["code"] for e in out.errors], ["empty_result", "official_quota_unavailable"])
        self.assertEqual(sum("/content/" in c.args[1] for c in transport.call_args_list), 1)

    def test_unavailable_quota_never_cascades_to_paid(self):
        for obj in (allowance(0), allowance(True), allowance(-1), allowance("3"),
                    resp({"Code": 4, "Data": [{"APIID": "zhihu_search", "RemainingQuota": 10}]}),
                    resp({"Code": 0, "Data": [{"APIID": "global_search", "RemainingQuota": 9}]}),
                    resp({}, 503), resp({}), TimeoutError("network")):
            with self.subTest(status=getattr(obj, "status", None)):
                transport = Mock(side_effect=[obj])
                router = TieredSocialProvider(api_key="fixture", official_provider=api(transport))
                router.free.can_handle_free = Mock(return_value=False)
                router.sba.search = Mock(side_effect=AssertionError("no billable search"))
                result = router.search(["zhihu:test"])
                self.assertEqual(result.errors[0]["code"], "official_quota_unavailable")
                router.sba.search.assert_not_called()
                self.assertEqual(transport.call_count, 1)
                self.assertIn("/quota?", transport.call_args.args[1])

    def test_errors_are_not_empty_hits(self):
        for payload in ({"Code": 10001, "Message": "private error", "Data": {"Items": []}},
                        {"Code": 0, "Data": {"Items": [{}]}},
                        {"Code": 0, "Data": {"Items": "bad"}}, {"unexpected": {}}):
            out = api(Mock(side_effect=[allowance(), resp(payload)])).search(["zhihu:test"])
            self.assertEqual(out.errors[0]["code"], "official_channel_failed")
            self.assertNotIn("private error", str(out.errors))
        empty = api(Mock(side_effect=[allowance(), resp({"Code": 0, "Data": {"Items": []}})]))
        self.assertEqual(empty.search(["zhihu:test"]).errors[0]["code"], "empty_result")
