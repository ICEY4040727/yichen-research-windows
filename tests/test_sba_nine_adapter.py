"""Exercise the paid adapter with a closed transport and an in-memory receipt journal."""

import json
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research.core.attribution import report_products
from yichen_research.core.interface import QuoteResult
from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_sba.client import SocialBatchError


SHORT = "https://weixin.qq.com/sph/AwsGU4v7Fd"
PREVIEW = "https://channels.weixin.qq.com/finder-preview/pages/sph?id=AwsGU4v7Fd"


def receipt(mode, platform, query, rows, units=1, charge=73, limit=20):
    basis = "searched_units" if platform in ("facebook", "xiaohongshu") else "delivered_accounts"
    if mode != "accounts":
        basis = "nonempty_list"
    result = dict(platform=platform, query=query, search_type=mode, count=len(rows), items=rows,
                  billing_basis=basis, billable_units=units)
    job = dict(platform=platform, action="search", status="completed", target=query,
               search_type=mode, result=result, charged_credits=charge)
    return {"batch": dict(id="fixture", action="search", status="completed", total=1,
                          scope=dict(search_type=mode, limit=limit, sort="relevance"),
                          charged_credits=charge), "items": [job]}


class JournalCase(unittest.TestCase):
    def setUp(self):
        self.orders, self.quotes = [], []
        db = "file:nine_adapter?mode=memory&cache=shared"
        connect = sqlite3.connect
        anchor = connect(db, uri=True)
        self.addCleanup(anchor.close)
        exists = Path.exists
        for mock in (patch.object(sqlite3, "connect", lambda *a, **kw: connect(db, uri=True)),
                     patch.object(Path, "exists", lambda p: p.name == "paid-batches.sqlite3" or exists(p))):
            mock.start()
            self.addCleanup(mock.stop)
        self.provider = self.new_provider()

    def new_provider(self):
        return SocialBatchProvider(api_key="fixture", transport=self.wire, receipt_dir=Path(__file__).parent)


class NineAdapter(JournalCase):
    def setUp(self):
        super().setUp()
        self.override = {}
        self.payload = receipt("accounts", "facebook", "K:Q", [
            dict(id="7", name="Account", handle="demo", verified=True, stats={"followers": 101},
                 stats_estimated=["followers"])], units=2, charge=146, limit=40)
        self.pending = False
        self.guarded = self.replay = self.lost = False
        self.proof = None
        self.pricing_change = {}

    def wire(self, method, url, headers, body, timeout):
        path = urlsplit(url).path
        data = json.loads(body or "{}")
        if path == "/v1/status":
            result = {"platforms": [dict(platform=p, actions=["search"]) for p in
                                    ("facebook", "xiaohongshu", "wechat_channels", "tiktok", "x")]}
            if self.guarded:
                result["order_safety"] = dict(version=1, lookup=True, durable=True)
        elif path == "/v1/pricing":
            result = {"platforms": [
                dict(platform=p, account_search_credits_per_page=73, account_search_unit_items=20,
                     account_search_max_items=40, account_search_billing_basis="searched_units")
                for p in ("facebook", "xiaohongshu")] + [
                    dict(platform="wechat_channels", collection_credits_per_page=73,
                         collection_max_items=20, collection_unit_items=20, collection_billing_basis="nonempty_list"),
                    dict(platform="x", trending_credits_per_page=73, trending_max_items=20,
                         trending_unit_items=20, trending_billing_basis="nonempty_list")]}
            result["platforms"][0].update(self.pricing_change)
        elif path == "/v1/quote":
            self.quotes.append(data)
            q = data["queries"][0]
            mode = data.get("search_type", "posts")
            effective = min(data.get("limit", 20), 40 if mode == "accounts" else 20)
            pages = (effective + 19) // 20
            amount = 73 * pages
            item = dict(valid=True, platform=q["platform"], input=q["query"], canonical=q["query"],
                        effective_limit=effective, reserved_pages=pages, billing_unit_items=20,
                        estimated_credits=amount, billing_basis="searched_units" if mode == "accounts" else "nonempty_list")
            result = dict(action="search", total_items=1, valid_items=1, invalid_items=0, items=[item],
                          estimated_total_credits=amount, reserved_total_credits=amount,
                          requested_limit=data.get("limit", 20), search_type=mode)
            result.update(self.override)
        elif path == "/v1/search":
            self.orders.append((headers["Idempotency-Key"], data))
            if self.lost:
                raise TimeoutError("lost acknowledgement")
            if self.replay:
                return 200, {"Idempotent-Replayed": "true"}, json.dumps(self.payload).encode()
            if self.pending:
                return 202, {}, json.dumps(dict(batch=dict(self.payload["batch"], status="queued"),
                                                items=[])).encode()
            result = self.payload
        elif path == "/v1/batches/by-idempotency":
            self.assertEqual(headers["Idempotency-Key"], self.orders[0][0])
            result = self.proof
        elif path == "/v1/batches/fixture":
            self.assertEqual(method, "GET")
            result = self.payload
        else:
            self.fail(path)
        return 200, {}, json.dumps(result).encode()

    def test_transcript_terms_public(self):
        terms = dict(transcript_budget_credits=500, default_transcription_credits=60,
                     stt_media_credits_by_platform={"youtube": 70})
        quote = QuoteResult("social_sba", "post", 1, 1, 0, raw={"transcript_pricing": dict(terms, private="hidden")})
        self.assertEqual(quote.to_public_dict()["transcript_pricing"], terms)

    def test_identity_and_default_compatibility(self):
        self.assertTrue({"search_accounts", "collection", "trending"} <= set(self.provider.capabilities().products))
        ids = [self.provider.request_identity("search", ["tiktok:1234567"], {"search_type": kind})
               for kind in ("accounts", "collection", "content")]
        self.assertNotIn(None, ids)
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(ids[-1], self.provider.request_identity("search", ["tiktok:1234567"], {}))
        self.assertEqual(ids[-1], self.provider.request_identity("search", ["tiktok:1234567"], {"search_type": "posts"}))
        names = [self.provider.purchase_names("search", ["x:hot"], {"search_type": kind})
                 for kind in ("trending", "accounts", "content")]
        self.assertTrue(all(names))
        self.assertEqual(sum(map(len, names)), len(set().union(*names)))
        self.provider.quote("search", ["x:hot"], search_type="content")
        self.assertNotIn("search_type", self.quotes[-1])

    def test_account_receipt_uses_actual_units_even_for_one_profile(self):
        options = dict(search_type="accounts", limit=40, max_credits=146)
        quoted = self.provider.quote("search", ["facebook:K:Q"], **options).to_public_dict()
        self.assertEqual(quoted["search_type"], "accounts")
        self.assertEqual(quoted["billing_terms"][0]["billing_basis"], "searched_units")
        result = self.provider.search(["facebook:K:Q"], **options)
        self.assertEqual(result.status, "completed", result.errors)
        for data in (self.quotes[-1], self.orders[-1][1]):
            self.assertEqual(data["queries"], [{"platform": "facebook", "query": "K:Q"}])
            self.assertEqual(data["search_type"], "accounts")
            self.assertNotIn("sort", data)
        self.assertEqual(self.quotes[-1]["action"], "search")
        self.assertEqual(self.orders[-1][1]["max_new_hold_credits"], 146)
        item, = result.items
        self.assertEqual((item.item_type, item.author_handle), ("profile", "demo"))
        self.assertIn("followers", item.approx_metrics)
        self.assertTrue(item.extra["verified"])
        public = result.to_public_dict()
        self.assertEqual(public["billing"]["new_charged_credits"], 146)
        self.assertEqual(public["billing"]["search_receipts"][0]["billable_units"], 2)
        self.assertEqual(public["billing"]["search_type"], "accounts")
        self.assertNotIn("K:Q", json.dumps(public["billing"]))

    def test_lists(self):
        for mode, platform, query, row, kind in [
            ("collection", "wechat_channels", "sample@finder:1234567", {"id": "1", "title": "Clip", "position": 3}, "post"),
            ("trending", "x", "hot", {"id": "2", "title": "#Topic", "position": 2, "rank": 7, "volume": 77}, "hot_topic")
        ]:
            with self.subTest(mode=mode):
                self.payload = receipt(mode, platform, query, [row])
                result = self.provider.search([platform + ":" + query], search_type=mode, max_credits=73)
                self.assertEqual(result.status, "completed", result.errors)
                self.assertEqual(result.coverage["_batch_products"], (mode,))
                self.assertEqual(result.items[0].item_type, kind)
                extra = result.items[0].to_public_dict()["extra"]
                self.assertEqual(extra["search_type"], mode)
                self.assertEqual(extra["position"], row["position"])
                if mode == "collection":
                    self.assertIs(extra["collection_member"], True)
                else:
                    self.assertEqual(extra["hot_rank"], 7)
                self.assertEqual(result.billing["search_receipts"][0]["billable_units"], 1)
                self.assertEqual(self.orders[-1][1]["queries"][0]["query"], query)
                self.assertEqual(self.orders[-1][1]["search_type"], mode)
                self.assertNotIn("sort", self.orders[-1][1])

    def test_hot_requested_limit_retained_when_board_has_a_lower_cap(self):
        self.payload = receipt("trending", "x", "hot", [dict(title="Topic", position=1)], limit=30)
        env = self.provider.search(["x:hot"], search_type="trending", limit=30, max_credits=73)
        self.assertEqual(env.status, "completed")
        self.assertEqual(self.orders[0][1]["limit"], 30)
        self.assertEqual(env.billing["search_receipts"][0]["billable_units"], 1)

    def test_unapproved_or_mismatched_quote_never_submits(self):
        for override, budget in [({}, 145), (dict(search_type="posts"), 146),
                                 (dict(search_type=None), 146), (dict(requested_limit=20), 146),
                                 (dict(items=[dict(valid=True, platform="facebook", canonical="k:q")]), 146)]:
            with self.subTest(override=override):
                self.override = override
                with self.assertRaises(SocialBatchError):
                    self.provider.search(["facebook:K:Q"], search_type="accounts", limit=40, max_credits=budget)
        self.assertEqual(self.orders, [])

    def test_recovery_rejects_changed_scope_and_query(self):
        options = dict(search_type="accounts", max_credits=146, limit=40, wait=False)
        self.pending = True
        self.assertEqual(self.provider.search(["facebook:K:Q"], **options).status, "queued")
        self.pending = False
        original = self.payload
        for mode, query, limit in [("accounts", "K:q", 40), ("accounts", "K:Q", 20), ("posts", "K:Q", 40)]:
            self.payload = receipt(mode, "facebook", query, [{"id": "7", "title": "a post"}], limit=limit)
            out = self.new_provider().search(["facebook:K:Q"], **options)
            self.assertFalse(out.items)
            self.assertEqual(out.errors[0]["code"], "search_scope_mismatch")
        self.payload = original
        out = self.new_provider().search(["facebook:K:Q"], **options)
        self.assertEqual(out.items[0].item_type, "profile")
        self.assertEqual(out.billing["new_charged_credits"], 0)
        self.assertEqual(len(self.orders), 1)

    def test_malformed_and_empty_results(self):
        for row in ({"id": "work", "title": "Clip"}, {"id": "work", "text": "Content", "author": {"id": "7"}},
                    {"id": "42", "item_type": "post"}, {"id": "42", "url": "https://x.com/example/status/42"}):
            data = receipt("accounts", "facebook", "x", [row])
            self.assertFalse(self.provider._to_envelope("search", data, 200).items)
        self.payload["items"][0]["result"]["search_type"] = "posts"
        result = self.provider._to_envelope("search", self.payload, 200)
        self.assertFalse(result.items)
        self.assertEqual(result.errors[0]["code"], "search_scope_mismatch")
        empty = receipt("trending", "x", "hot", [], units=0, charge=0)
        result = self.provider._to_envelope("search", empty, 200)
        self.assertEqual(result.coverage["_jobs"][0]["state"], "empty")
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.billing["search_receipts"][0]["billable_units"], 0)

    def test_later_page_cannot_change_search_scope(self):
        self.payload["batch"]["total"] = 2
        page = receipt("accounts", "facebook", "K:Q", [dict(id="8", handle="other")], limit=40)
        page["batch"]["scope"]["search_type"] = "posts"
        page["batch"]["total"] = 2
        with patch.object(self.provider.client, "get_batch", side_effect=[self.payload, page]):
            result = self.provider.fetch_batch("fixture")
        self.assertEqual(result.coverage["next_offset"], 1)
        self.assertEqual([item.item_id for item in result.items], ["7"])

    def test_account_and_list_terms_cannot_be_swapped(self):
        self.payload["items"][0]["result"]["billing_basis"] = "nonempty_list"
        env = self.provider._to_envelope("search", self.payload, 200)
        self.assertFalse(env.items)
        self.assertEqual(env.errors[0]["code"], "search_scope_mismatch")

    def test_projection_does_not_lose_receipt_fields(self):
        self.provider.search(["facebook:K:Q"], max_credits=146, limit=40, search_type="accounts", fields=["items"])
        self.assertTrue({"search_type", "query", "count", "items", "billing_basis", "billable_units"}
                        <= set(self.orders[0][1]["fields"]))

    def test_reject_filters_before_quote(self):
        for value, options in [("x:something", {"search_type": "trending"}),
                               ("x:hot", {"search_type": "trending", "sort": "latest"}),
                               (dict(platform="x", query="hot", search_type="accounts"), {})]:
            with self.assertRaises((ValueError, SocialBatchError)):
                self.provider.quote("search", [value], **options)
        self.assertFalse(self.quotes)

    def test_delivery_uses_job_units_and_replayed_batch_is_not_a_new_charge(self):
        self.replay = True
        args = dict(search_type="accounts", limit=40, max_credits=146)
        env = self.provider.search(["facebook:K:Q"], **args)
        report_products(env, "search", ["facebook:K:Q"], args)
        public = env.to_public_dict()
        self.assertEqual(public["billing"]["charged_credits"], 146)
        self.assertEqual(public["billing"]["new_charged_credits"], 0)
        self.assertEqual(public["input_delivery"][0]["billable_units"], 2)
        self.assertEqual(public["input_delivery"][0]["products"]["search_accounts"]["state"], "observed")

    def test_no_implicit_scope_change_for_direct_python_call(self):
        for value, options in [("x:hot", dict(search_type="trending", board="local")),
                               ("x:hot", dict(search_type="trending", within="week")),
                               ("x:hot", dict(search_type="accounts", platform="tiktok")),
                               ({"platform": "x", "query": "hot"}, dict(search_type="accounts", platform="tiktok")),
                               ("x:hot", dict(search_type="accounts", limit=True))]:
            with self.subTest(options=options), self.assertRaises((ValueError, SocialBatchError)):
                self.provider.quote("search", [value], **options)
        self.assertFalse(self.quotes)

    def test_bad_total_or_mismatched_live_rate_blocks_order(self):
        for change, self.override in [
                ({}, dict(estimated_total_credits=1, reserved_total_credits=1)),
                (dict(account_search_credits_per_page=77), {}),
                (dict(account_search_billing_basis="delivered_accounts"), {}),
                (dict(account_search_credits_per_page=None), {}),
                (dict(paused_actions=["search"]), {})]:
            self.pricing_change = change
            with self.subTest(change=change), self.assertRaises(SocialBatchError):
                self.provider.search(["facebook:K:Q"], max_credits=146, search_type="accounts", limit=40)
        self.assertFalse(self.orders)

    def test_different_modes_can_be_pending_for_the_same_keyword(self):
        self.pending = True
        opts = dict(wait=False, max_credits=73)
        shared = "facebook:#test"
        self.payload = receipt("accounts", "facebook", "#test", [])
        account = self.provider.search([shared], search_type="accounts", **opts)
        self.payload["batch"].update(id="second", scope={"limit": 20, "sort": "relevance"})
        post = self.new_provider().search([shared], search_type="content", **opts)
        self.assertEqual((account.batch_id, post.batch_id), ("fixture", "second"))
        self.assertEqual(len(self.orders), 2)
        self.assertNotEqual(self.orders[0][0], self.orders[1][0])
        self.assertEqual(self.orders[0][1]["search_type"], "accounts")
        self.assertNotIn("search_type", self.orders[1][1])
        self.assertEqual(self.orders[1][1]["sort"], "relevance")
        self.assertFalse(self.new_provider().fetch_batch("fixture").items)

    def test_batch_and_auto_read_keep_original_paid_subset(self):
        self.pending = True
        opts = dict(search_type="accounts", limit=40, max_credits=146, wait=False)
        full = ["facebook:free", "facebook:K:Q"]
        identity, _ = self.provider.auto_receipt("search", full, opts)
        self.provider.search(full[1:], _auto_receipt=identity, **opts)
        self.pending = False
        self.payload["items"][0]["target"] = "free"
        self.payload["items"][0]["result"]["query"] = "free"
        self.assertEqual(self.new_provider().fetch_batch("fixture").errors[0]["code"], "search_scope_mismatch")
        self.payload["items"][0]["target"] = "K:Q"
        self.payload["items"][0]["result"]["query"] = "K:Q"
        _, restored = self.new_provider().auto_receipt("search", full, opts)
        self.assertEqual(restored.items[0].item_type, "profile")
        self.assertEqual(restored.billing["new_charged_credits"], 0)
        self.assertEqual(len(self.orders), 1)

    def test_multiple_receipts_separate_reuse_failure_and_success(self):
        payload = receipt("accounts", "xiaohongshu", "duplicate", [{"handle": "duplicate"}],
                          units=2, charge=0, limit=40)
        payload["batch"].update(total=4, charged_credits=73, status="partial")
        payload["items"].append(dict(platform="x", target="err", search_type="accounts",
                                     status="failed", charged_credits=0))
        payload["items"].extend(receipt("accounts", "x", "ok", [{"handle": "ok"}])["items"])
        env = self.provider._to_envelope("search", payload, 200, offset=1)
        rows = env.to_public_dict()["billing"]["search_receipts"]
        self.assertEqual([r["input"] for r in rows], [2, 3, 4])
        self.assertEqual([r["charged_credits"] for r in rows], [0, 0, 73])
        self.assertEqual([r.get("billable_units") for r in rows], [2, None, 1])
        self.assertEqual([r.get("billing_basis") for r in rows], ["searched_units", None, "delivered_accounts"])
        self.assertEqual(env.billing["charged_credits"], 73)

    def test_real_position_is_not_a_rank_and_topic_has_no_author(self):
        for platform, kind in [("reddit", "post"), ("bilibili", "post"), ("douyin", "hot_topic"), ("x", "hot_topic")]:
            data = receipt("trending", platform, "hot", [
                dict(id="42", title="A", position=3, author={"name": "search"}, post_count=540)])
            env = self.provider._to_envelope("search", data, 200)
            item, = env.items
            self.assertEqual(item.item_type, kind)
            self.assertEqual(item.extra["position"], 3)
            self.assertNotIn("hot_rank", item.extra)
            self.assertEqual(item.extra["post_count"], 540)
            self.assertIsNone(item.metrics["posts"])
            self.assertEqual(item.author_name, None if kind == "hot_topic" else "search")
            report_products(env, "search", [platform + ":hot"], {"search_type": "trending"})
            self.assertEqual(env.to_public_dict()["input_delivery"][0]["products"]["trending"]["state"], "observed")

    def test_guarded_lookup_requires_hash_of_actual_mode(self):
        self.guarded = self.lost = True
        options = dict(max_credits=146, limit=40, search_type="accounts")
        env = self.provider.search(["facebook:K:Q"], **options)
        self.assertEqual(env.errors[0]["code"], "submission_unconfirmed")
        body = self.orders[0][1]
        self.assertEqual((body["order_safety"], body["max_credits"]), (1, 146))
        self.assertNotIn("max_new_hold_credits", body)
        digest = self.provider.client.request_hash
        self.proof = dict(batch_id="fixture", action="search", durable=True,
                          request_hash=digest("search", dict(body, search_type="posts")))
        with self.assertRaises(SocialBatchError) as caught:
            self.new_provider().search(["facebook:K:Q"], **options)
        self.assertEqual(caught.exception.code, "receipt_conflict")
        self.proof["request_hash"] = digest("search", body)
        recovered = self.new_provider().search(["facebook:K:Q"], **options)
        self.assertEqual(recovered.items[0].item_type, "profile")
        self.assertEqual(recovered.billing["new_charged_credits"], 0)
        self.assertEqual(len(self.orders), 1)


class AudioPurchase(JournalCase):
    def setUp(self):
        super().setUp()
        self.echo = None
        self.canonical = SHORT
        self.addon = 50
        self.media = 0
        self.default = 3000
        self.amount = 590

    def wire(self, method, url, headers, body, timeout):
        path = urlsplit(url).path
        data = json.loads(body or "{}")
        if path == "/v1/status":
            result = dict(platforms=[dict(platform="wechat_channels", actions=["post"])],
                          order_safety=dict(version=1, lookup=True, durable=True))
        elif path == "/v1/quote":
            self.quotes.append(data)
            target = data["urls"][0]
            row = dict(valid=True, platform="wechat_channels", input=self.echo or target, canonical=self.canonical,
                       unexpanded=True, estimated_credits=self.amount)
            result = dict(action="post", total_items=1, valid_items=1, invalid_items=0, unexpanded_links=1,
                          estimate_is_minimum=False, items=[row], estimated_total_credits=self.amount,
                          reserved_total_credits=self.amount)
            if data.get("include_transcript"):
                budget = data.get("transcript_budget_credits")
                cap = budget or max(self.amount, self.amount - self.addon + self.media + self.default)
                row.update(max_credits_paid_tier=cap)
                result.update(max_total_credits_paid_tier=cap, max_total_credits_free_tier=min(790, cap),
                              transcript_pricing=dict(paid_tier_max_minutes_per_item=None,
                                  default_transcription_credits=self.default, transcript_budget_credits=budget,
                                  speech_to_text_per_minute_credits=50,
                                  caption_addon_credits_by_platform={"wechat_channels": self.addon},
                                  stt_media_credits_by_platform={"wechat_channels": self.media}))
        elif path == "/v1/posts":
            self.orders.append(data)
            result = dict(batch=dict(id="batch" + str(len(self.orders)), action="post",
                                     status="queued", total=1), items=None)
            return 202, {}, json.dumps(result).encode()
        elif path.startswith("/v1/batches/batch"):
            result = dict(batch=dict(id=path.split("/")[-1], action="post", status="completed",
                                     scope=dict(include_transcript=True), charged_credits=590, total=1),
                          items=[dict(platform="wechat_channels", target=SHORT, status="completed",
                                      result=dict(id="123456", title="Clip", transcript="hello"))])
        else:
            self.fail(path)
        return 200, {}, json.dumps(result).encode()

    def purchase(self, amount=None, target=SHORT, *, transcript=True, limit=3540):
        opts = {} if amount is None else dict(transcript_budget_credits=amount)
        return self.new_provider().fetch("post", [target], include_transcript=transcript,
                                         max_credits=limit, wait=False, **opts)

    def check_equivalent(self, first, second, limit=3540):
        env = self.purchase(first, limit=limit)
        self.assertEqual(env.status, "queued")
        self.assertEqual(self.orders[0].get("transcript_budget_credits"), first)
        self.assertEqual(self.quotes[0].get("transcript_budget_credits"), first)
        self.assertEqual("transcript_budget_credits" in self.orders[0], first is not None)
        self.assertEqual(self.orders[0]["max_credits"], limit)
        restored = self.purchase(second, limit=limit)
        self.assertEqual(len(self.orders), 1)
        self.assertEqual(restored.batch_id, env.batch_id)
        self.assertEqual(restored.billing["new_charged_credits"], 0)
        self.assertEqual(restored.items[0].transcript, "hello")

    def test_default_then_explicit_same_authorization(self):
        self.check_equivalent(None, 3540)

    def test_explicit_then_omitted_same_authorization(self):
        self.check_equivalent(3540, None)

    def test_media_included_in_default_and_total_cap_is_not_unit_cap(self):
        self.amount, self.addon, self.media, self.default = 245, 130, 80, 1070
        self.check_equivalent(None, 1265, limit=5000)

    def test_different_authorizations_stay_distinct(self):
        self.purchase(None)
        self.purchase(3500)
        self.assertEqual([r.get("transcript_budget_credits") for r in self.orders], [None, 3500])

    def test_channels_truncation_with_or_without_audio(self):
        for audio in (True, False):
            for echo in (None, SHORT):
                with self.subTest(audio=audio, echo=echo):
                    self.echo = echo
                    with self.assertRaises(SocialBatchError):
                        self.purchase(target=SHORT + "-X", transcript=audio)
        self.assertFalse(self.orders)

    def test_truncated_free_quote_must_not_be_presented(self):
        for audio in (True, False):
            with self.assertRaises(SocialBatchError):
                self.provider.quote("post", [SHORT + "-X"], include_transcript=audio)

    def test_channels_preview_same_code_allowed(self):
        self.assertEqual(self.purchase(target=PREVIEW).status, "queued")
        self.assertEqual(self.orders[0]["urls"], [PREVIEW])

    def test_preserved_hyphenated_code_is_allowed(self):
        self.canonical = SHORT + "-X"
        self.assertEqual(self.purchase(target=self.canonical).status, "queued")
        self.assertEqual(self.orders[0]["urls"], [self.canonical])

    def test_legacy_omitted_identity_and_new_explicit_match(self):
        store = self.provider._receipts()
        params = self.provider._submission_params("post", dict(include_transcript=True, wait=False))
        operation, _, _ = store.reserve("post", [SHORT], params,
                                        dispatch=dict(body_hash="0" * 64, guarded=True))
        store.acknowledge(operation, "batchOld")
        result = self.purchase(3540)
        self.assertEqual(result.batch_id, "batchOld")
        self.assertEqual(result.billing["new_charged_credits"], 0)
        self.assertFalse(self.orders)

    def test_legacy_explicit_identity_and_new_default_match(self):
        store = self.provider._receipts()
        params = self.provider._submission_params("post", dict(include_transcript=True, wait=False,
                                                              transcript_budget_credits=3540))
        operation, _, _ = store.reserve("post", [SHORT], params,
                                        dispatch=dict(body_hash="1" * 64, guarded=True))
        store.acknowledge(operation, "batchOld")
        self.assertEqual(self.purchase().batch_id, "batchOld")
        self.assertFalse(self.orders)

    def test_equivalent_alias_does_not_allow_retry_with_changed_wire_body(self):
        def lose(method, url, headers, body, timeout):
            if urlsplit(url).path == "/v1/batches/by-idempotency":
                return 404, {}, b'{"error":{"code":"idempotency_not_found"}}'
            result = self.wire(method, url, headers, body, timeout)
            if urlsplit(url).path == "/v1/posts":
                raise TimeoutError("ack lost")
            return result
        self.provider.client._transport = lose
        params = dict(include_transcript=True, wait=False, max_credits=3540)
        self.assertEqual(self.provider.fetch("post", [SHORT], **params).errors[0]["code"], "submission_unconfirmed")
        changed = self.provider.fetch("post", [SHORT], transcript_budget_credits=3540, _retry=True, **params)
        self.assertEqual(changed.errors[0]["code"], "submission_unconfirmed")
        self.assertEqual(len(self.orders), 1)

    def test_auto_pending_and_canonical_alias(self):
        params = dict(include_transcript=True, wait=False, max_credits=3540)
        self.purchase()
        _, recovered = self.provider.auto_receipt("post", [SHORT], dict(params, transcript_budget_credits=3540))
        self.assertEqual(recovered.batch_id, "batch1")
        self.assertEqual(len(self.orders), 1)
        self.purchase(3540, target=PREVIEW)
        result = self.purchase()
        self.assertEqual(result.batch_id, "batch2")
        self.assertEqual(len(self.orders), 2)
