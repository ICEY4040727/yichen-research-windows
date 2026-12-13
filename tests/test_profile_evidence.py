"""Identity and budget boundaries shared by direct and supplementary public reads."""
import json
import unittest
from unittest.mock import Mock, patch

from yichen_research.core.interface import NormalizedItem
from yichen_research.providers.social_free import platforms_cn as cn
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse


def response(data, status=200):
    return HttpResponse(status=status, url="", headers={}, body=json.dumps(data).encode())


UID = "1234567"
NICK = "新闻台"
URL = "https://weibo.com/u/" + UID
USER = dict(screen_name=NICK, idstr=UID, id=int(UID), domain="sample")
ACCOUNT = dict(id="1001", screen_name="Subject", name="Subject", url="https://x.com/Subject")
POST = dict(id="101", author=ACCOUNT, url="https://x.com/Subject/status/101", text="A public update",
            media={"photos": [{"url": "https://pbs.twimg.com/media/sample.jpg"}]})


def weibo(user):
    return response({"ok": 1, "data": {"user": user}})


def lookup(*replies, candidates=None, budget=2):
    wire = Mock(side_effect=replies)
    provider = SocialFreeProvider(transport=wire)
    provider.candidates = candidates
    hit = NormalizedItem("social", "social_free", "weibo", "search_hit", URL, title=NICK,
                         extra={"query_match": "literal"})
    with patch.object(cn, "_weibo_visitor_cookie", return_value=""), patch.object(
            provider, "_discover", return_value=([hit], {}, {"backend": "public_discovery"})) as discover:
        result = provider.search(["weibo:" + NICK], search_type="user", read_limit=budget)
    discover.assert_called_once()
    return result, wire


def x_profile(*replies, **options):
    wire = Mock(side_effect=replies)
    return SocialFreeProvider(transport=wire).fetch("profile", ["x:Subject"], **options), wire


class ProfileEvidence(unittest.TestCase):
    def test_weibo_uid_vanity_and_candidate_all_need_real_consistent_uid(self):
        for user in [dict(screen_name=NICK, domain="sample"), {**USER, "id": 1234568},
                     {**USER, "id": False}, {**USER, "screen_name": 123}, {**USER, "uid": 3333333},
                     {**USER, "profile_url": "/u/3333333"}, {**USER, "profile_url": "https://weibo.com/u/3333333"}]:
            for target in [URL, "https://weibo.com/sample"]:
                with self.subTest(user=user, target=target), patch.object(cn, "_weibo_visitor_cookie", return_value=""):
                    wire = Mock(return_value=weibo(user))
                    p = SocialFreeProvider(transport=wire)
                    self.assertFalse(p.fetch("profile", [target], include_posts=False).items)
                    p.candidates = [{"url": target, "title": NICK}]
                    result = p.search(["weibo:" + NICK], search_type="user", read_limit=1)
                    self.assertFalse(any(t.item_type == "profile" for t in result.items))
                    self.assertNotEqual(result.status, "completed")

    def test_weibo_recover_uid_only_with_remaining_budget_and_no_access_block(self):
        for code, budget, expected in [(403, 2, 1), (429, 2, 1), (200, 1, 1), (200, 0, 0), (200, 2, 2)]:
            with self.subTest(code=code, budget=budget):
                result, wire = lookup(response({"ok": 0}, code), weibo(USER), budget=budget)
                self.assertEqual(wire.call_count, expected)
                self.assertEqual(any(i.item_type == "profile" for i in result.items), expected == 2)
                if expected < 2:
                    self.assertEqual(result.status, "partial")

    def test_weibo_aliases_are_one_person_with_case_exact_name(self):
        with patch.object(cn, "_weibo_visitor_cookie", return_value=""):
            for nick, count in [("SkySky", 1), ("skysky", 0)]:
                wire = Mock(return_value=weibo({**USER, "screen_name": nick}))
                p = SocialFreeProvider(transport=wire)
                p.candidates = [{"url": url, "title": "SkySky"} for url in (URL, "https://weibo.com/sample")]
                result = p.search(["weibo:SkySky"], search_type="user", read_limit=2)
                self.assertEqual(len([i for i in result.items if i.item_type == "profile"]), count)

    def test_x_confusable_handle_and_invalid_counts(self):
        for options in [{}, {"free_source": "fx"}]:
            bad = {**ACCOUNT, "screen_name": "ſubject"}
            result, _ = x_profile(response({"user": bad}), include_posts=False, **options)
            self.assertFalse(result.items)
            user = {**ACCOUNT, "followers": -1, "following": True, "statuses": 0, "likes": "-3"}
            result, _ = x_profile(response({"user": user}), include_posts=False, **options)
            self.assertEqual(result.items[0].metrics["posts"], 0)
            for field in ("following", "likes", "followers"):
                self.assertIsNone(result.items[0].metrics.get(field))

    def test_x_statuses_reject_residual_errors_and_wrong_owners_or_links(self):
        for code, bad in [(403, {}), (429, {}), (200, {"id": "102"}), (200, {"deleted": True}),
                          (200, {"url": "https://x.com/Other/status/101"}),
                          (200, {"author": {**ACCOUNT, "id": "999"}}),
                          (200, {"author": {**ACCOUNT, "url": "https://x.com/ſubject"}}),
                          (200, {"author": {**ACCOUNT, "is_protected": True}})]:
            with self.subTest(code=code, bad=bad):
                result, wire = x_profile(response({"user": ACCOUNT}), response({"code": code, "tweets": [{**POST, **bad}]}))
                self.assertEqual([i.item_type for i in result.items], ["profile"])
                self.assertEqual(result.status, "partial")
                self.assertEqual(wire.call_count, 2)

    def test_x_valid_later_row_kept_deduplicated_within_limit(self):
        data = {"tweets": [{**POST, "id": "103"}, POST, POST]}
        for limit in (1, 3):
            result, _ = x_profile(response({"user": ACCOUNT}), response(data), limit=limit)
            self.assertEqual([i.item_id for i in result.items], ["1001", "101"])

    def test_x_rejects_bad_media_and_confusable_urls_or_private_accounts(self):
        for bad in [{"media": {"photos": [{"url": url}]}} for url in
                    ("https://", "https://pbs.twimg.com/", "https://bad.invalid/@pbs.twimg.com/path",
                     "https://evil@pbs.twimg.com/img", "https://pbs.twimg.com.evil/path")] + [
                        {"author": {**ACCOUNT, "url": "https://x.com/ſubject"}},
                        {"author": {**ACCOUNT, "is_protected": True}}, {"is_private": True}]:
            post2 = {**POST, "id": "102", "url": "https://x.com/Subject/status/102", **bad}
            result, _ = x_profile(response({}, 404), response({}, 404),
                                  response({"code": 200, "results": [POST, post2]}), include_posts=False)
            self.assertFalse(result.items)

    def test_status_url_is_not_a_profile_and_limited_timeline_is_not_retried(self):
        wire = Mock(side_effect=[response({"user": ACCOUNT}), response({"code": 429, "tweets": [POST]})])
        provider = SocialFreeProvider(transport=wire)
        invalid = provider.fetch("profile", ["x:https://x.com/Subject/status/101"], include_posts=False)
        self.assertFalse(invalid.items)
        wire.assert_not_called()
        limited = provider.fetch("profile", ["x:Subject"])
        self.assertIn("public_read_limited", limited.coverage["warnings"])
        again = provider.fetch("profile", ["x:Subject"])
        self.assertFalse(again.items)
        self.assertEqual(wire.call_count, 2)
