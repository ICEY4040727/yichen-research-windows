"""X profile failover only uses public posts from the requested identity."""
import json
import unittest
from unittest.mock import Mock

from yichen_research.cli import _item_from_dict
from yichen_research.core.state import aggregate_for_agent
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider
from yichen_research.providers.social_free.http_utils import HttpResponse


def response(data=None, status=200):
    return HttpResponse(status=status, url="", headers={}, body=json.dumps(data or {}).encode())


def post(key="123", **fields):
    owner = dict(id="32", url="https://x.com/Example", name="Example Labs", screen_name="Example",
                 description="Research notes", followers=15, following=0, protected=False, statuses=3)
    return dict(id=key, author={**owner, **fields}, url="https://x.com/example/status/" + key,
                text="This is post text", media={"photos": [{"url": "https://pbs.twimg.com/media/a.jpg"}]})


def stream(*posts):
    return response({"code": 200, "results": posts or [post(), post("456")]})


def fetch(*replies, target="x:example", source="", include_posts=False):
    wire = Mock(side_effect=replies)
    provider = SocialFreeProvider(wire)
    provider.free_source = source
    e = provider.fetch("profile", [target], include_posts=include_posts, explain=True)
    return e, [c.args[1] for c in wire.call_args_list]


missing = response(status=404)


class XAuthorTests(unittest.TestCase):
    def test_two_outages_then_verified_author(self):
        e, urls = fetch(missing, missing, stream())
        self.assertEqual([u.split(".com/")[-1] for u in urls],
                         ["2/profile/example", "example", "2/profile/example/media"])
        self.assertEqual((e.status, len(e.items)), ("partial", 1))
        item = e.items[0]
        self.assertEqual((item.item_type, item.author_id, item.item_id, item.author_handle),
                         ("profile", "32", "32", "Example"))
        self.assertEqual((item.text, item.title), ("Research notes", "Example Labs"))
        self.assertEqual((item.metrics["followers"], item.metrics["following"]), (15, 0))
        self.assertEqual(item.extra["public_source"], "fx-media")
        self.assertEqual(item.extra["content_scope"], "post_author")
        self.assertIn("author_media_only", e.to_public_dict()["warnings"])
        self.assertNotIn("This is post text", json.dumps(e.to_public_dict()))

    def test_missing_and_changing_counts_are_not_fabricated(self):
        e, _ = fetch(missing, missing, stream(post(), post("456", followers=42, following=False)))
        self.assertIsNone(e.items[0].metrics.get("followers"))
        self.assertIsNone(e.items[0].metrics.get("following"))
        self.assertEqual(e.items[0].text, "Research notes")

    def test_renamed_protected_or_foreign_profiles_are_not_replacements(self):
        for broken in ({"id": "123"}, {"url": "https://x.com/Other"}, {"screen_name": "Other"},
                       {"protected": True}, {"id": "0"}, {"name": "Different"}):
            with self.subTest(broken=broken):
                e, _ = fetch(missing, missing, stream(post(), post("456", **broken)))
                self.assertFalse(e.items)
                self.assertEqual(e.status, "failed")

    def test_empty_media_repeats_and_foreign_post_links_are_not_corroboration(self):
        for broken in ({"media": {}}, {"media": {"photos": []}},
                       {"url": "https://x.com/y/status/456"}, {"id": "123"}):
            with self.subTest(broken=broken):
                e, _ = fetch(missing, missing, stream(post(), {**post("456"), **broken}))
                self.assertFalse(e.items)

    def test_does_not_cross_access_gates_or_limits(self):
        for gate in (response(status=403), response(status=429), response(status=999),
                     response({"code": 403}), response({"code": 429})):
            for prefix in ([], [missing]):
                with self.subTest(gate=gate.status, n=len(prefix)):
                    e, urls = fetch(*prefix, gate, stream())
                    self.assertFalse(e.items)
                    self.assertEqual(len(urls), len(prefix) + 1)

    def test_wrong_direct_identity_must_stop(self):
        for payload in ({"screen_name": "someone", "id": "8", "name": "Example"},
                        post(protected=True)["author"], post(url="https://x.com/Other")["author"]):
            for prefix in ([], [missing]):
                with self.subTest(n=len(prefix), value=payload.get("screen_name")):
                    e, urls = fetch(*prefix, response({"code": 200, "user": payload}), stream())
                    self.assertFalse(e.items)
                    self.assertEqual(len(urls), len(prefix) + 1)

    def test_regular_profile_success_and_explicit_source_skip_media(self):
        direct = response({"code": 200, "user": post()["author"]})
        for prefix, source in (([], ""), ([missing], ""), ([], "fx")):
            e, urls = fetch(*prefix, direct, stream(), source=source)
            self.assertEqual(len(e.items), 1)
            self.assertEqual(len(urls), len(prefix) + 1)
            self.assertEqual(e.items[0].item_id, "32")
        e, urls = fetch(missing, stream(), source="fx")
        self.assertFalse(e.items)
        self.assertEqual(len(urls), 1)

    def test_profile_does_not_claim_timeline_or_reuse_search_as_profile(self):
        e, _ = fetch(missing, missing, stream(), include_posts=True)
        self.assertEqual([x.item_type for x in e.items], ["profile"])
        self.assertIn("recent_posts_unavailable", e.to_public_dict()["warnings"])

    def test_no_media_probe_after_timeout_server_error_or_business_gate(self):
        for errors in ((response(status=503), missing), (missing, response(status=502)),
                       (TimeoutError("temporary"), missing), (response({"code": 429}),)):
            with self.subTest(count=len(errors)):
                e, urls = fetch(*errors, stream())
                self.assertFalse(e.items)
                self.assertEqual(len(urls), len(errors))

    def test_corroboration_survives_export_import_and_checks_its_original_handle(self):
        e, _ = fetch(missing, missing, stream())
        row = e.to_public_dict()["items"][0]
        self.assertEqual(row["extra"]["corroborating_posts"], 2)
        fresh = _item_from_dict(row)
        self.assertIn('"corroborating_posts": 2', json.dumps(aggregate_for_agent([fresh])))
        for bad in (dict(row, canonical_url="https://x.com/NotExample"), dict(row, item_id=""),
                    dict(row, extra={**row["extra"], "corroborating_posts": True})):
            item = _item_from_dict(bad)
            self.assertEqual(item.extra["content_scope"], "unverified")
            self.assertNotIn("corroborating_posts", item.public_evidence())
            self.assertFalse(item.metrics)

    def test_missing_public_profile_never_activates_paid_fallback(self):
        wire = Mock(return_value=missing)
        provider = TieredSocialProvider(free_provider=SocialFreeProvider(wire), api_key="test-only")
        provider.sba.fetch = Mock(side_effect=AssertionError("unexpected paid operation"))
        provider.official.fetch = Mock(return_value=SocialFreeProvider(wire).fetch(
            "profile", ["x:example"], include_posts=False))
        out = provider.fetch("profile", ["x:example"], include_posts=False, max_credits=10)
        self.assertFalse(out.items)
        provider.sba.fetch.assert_not_called()

    def test_shared_fx_backoff_is_observed_before_read(self):
        wire = Mock(side_effect=[response(status=429), stream()])
        provider = SocialFreeProvider(wire)
        for target in ["x:example", "x:second"]:
            self.assertFalse(provider.fetch("profile", [target], include_posts=False).items)
        self.assertEqual(wire.call_count, 1)
