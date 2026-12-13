"""Exact public Weibo account lookup has a narrow scope and an independent identity check."""
import json
import unittest
from unittest.mock import Mock, patch

from yichen_research.providers.social_free import platforms_cn as cn
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse


def response(user, status=200):
    payload = {"ok": 1, "data": {"user": user}}
    return HttpResponse(status=status, url="", headers={}, body=json.dumps(payload).encode())


def account(**fields):
    return dict({"id": 1234567, "idstr": "1234567", "screen_name": "新闻台", "followers_count": 15,
                 "friends_count": 0, "statuses_count": 5}, **fields)


def by_name(reply, term="新闻台", **options):
    wire = Mock(return_value=reply)
    provider = SocialFreeProvider(transport=wire)
    with patch.object(cn, "_weibo_visitor_cookie", return_value=""):
        result = provider.search(["weibo:" + term], search_type="user", no_index=True, explain=True, **options)
    return result, wire


class TestWeiboPublicName(unittest.TestCase):
    def test_public_exact_name_has_uid_and_cannot_claim_full_search(self):
        result, wire = by_name(response(account()))
        self.assertEqual(wire.call_count, 1)
        self.assertEqual(wire.call_args[0][1], "https://weibo.com/ajax/profile/info?screen_name=%E6%96%B0%E9%97%BB%E5%8F%B0")
        self.assertEqual(result.status, "partial")
        self.assertIn("exact_user_only", result.coverage["warnings"])
        item, = result.items
        self.assertEqual(item.canonical_url, "https://weibo.com/u/1234567")
        self.assertEqual(item.item_id, item.author_id)
        self.assertEqual(item.extra["content_scope"], "verified_profile")
        self.assertEqual(item.extra["query_match"], "literal")
        self.assertEqual(item.metrics["following"], 0)
        self.assertEqual(item.metrics["followers"], 15)

    def test_no_wrong_name_or_missing_conflicting_or_malformed_ids(self):
        for user in [account(screen_name="新闻台1"), account(screen_name=None), account(screen_name=["新闻台"]),
                     account(idstr="1234568"), account(idstr=None, id=None), account(idstr="1234567", id=True),
                     account(idstr="００００", id="００００"), account(idstr="000000", id="000000"),
                     account(idstr="12345/6789", id="12345/6789"), account(idstr="1234567", id=1234567.0),
                     {}, ["新闻台"]]:
            with self.subTest(user=user):
                result, wire = by_name(response(user))
                self.assertEqual(wire.call_count, 1)
                self.assertFalse(result.items)
                self.assertIn(result.errors[0]["code"], {"public_identity_mismatch", "public_parse_failed"})

    def test_gates_and_limits_are_not_retried(self):
        for status, code in [(403, "public_login_required"), (429, "public_read_limited")]:
            result, wire = by_name(response(account(), status))
            self.assertFalse(result.items)
            self.assertEqual(result.errors[0]["code"], code)
            self.assertEqual(wire.call_count, 1)

    def test_no_reads_with_zero_budget_unsafe_queries_or_explicit_source(self):
        for word, options in [("新闻台", {"read_limit": 0}), ("新闻台", {"free_source": "wikidata"}),
                              ("新闻 台", {}), ("新闻台&uid=12345", {}), ("https://weibo.com/name", {})]:
            with self.subTest(word=word):
                result, wire = by_name(response(account()), word, **options)
                self.assertFalse(result.items)
                wire.assert_not_called()

    def test_numeric_and_vanity_queries_are_still_distinct(self):
        for term, param in [("1234567", "uid=1234567"), ("@sample", "custom=sample")]:
            result, wire = by_name(response(account(domain="sample")), term)
            self.assertEqual(len(result.items), 1)
            self.assertEqual(wire.call_args[0][1].split("?")[1], param)

    def test_missing_account_keeps_index_discovery_eligible(self):
        provider = SocialFreeProvider(transport=Mock(return_value=response({})))
        with patch.object(cn, "_weibo_visitor_cookie", return_value=""), \
                patch.object(provider, "_discover", return_value=([], {}, {})) as fallback:
            result = provider.search(["weibo:新闻台"], search_type="user")
        self.assertFalse(result.items)
        fallback.assert_called_once()
