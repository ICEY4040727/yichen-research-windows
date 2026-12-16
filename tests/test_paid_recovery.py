"""Regression cases for charged work. Transports are always local."""
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from yichen_research.core.interface import NormalizedItem, QuoteResult, ResearchEnvelope
from yichen_research.core.normalize import render_envelope_markdown
from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_sba.client import SocialBatchError
from yichen_research.providers.social_tiered.router import TieredSocialProvider

if __package__:
    from .paid_fixture import preflight, receipt_dir
else:
    from paid_fixture import preflight, receipt_dir


class FakeBatch:
    """Replay the expected preflight, submission and polling responses in order."""
    def __init__(self, *pages):
        self.pages = list(pages)
        self.calls = []

    @property
    def requests(self):
        return [(method, url.path) for method, url, _ in self.calls]

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, urlparse(url), headers.get("Idempotency-Key")))
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        code, data = page
        return code, {}, json.dumps(data).encode()


def row(i):
    return {"id": str(i), "status": "completed", "platform": "x",
            "target": f"https://x.com/example/status/{i}", "result": {"id": str(i), "text": f"post {i}"}}


def page(n, *ids):
    return 200, {"batch": {"id": "batch_known", "total": n, "action": "post", "status": "completed",
                            "completed": n, "charged_credits": n * 3, "charged_usd": n * .0003},
                 "items": [row(i) for i in ids]}


ACCEPTED = 202, {"batch_id": "batch_known", "batch": {"status": "queued", "id": "batch_known"}}
UNAVAILABLE = 503, {"error": {"message": "retry later"}}
URL = "https://x.com/example/status/1"
PREFLIGHT = [("GET", "/v1/status"), ("POST", "/v1/quote")]
POST = ("POST", "/v1/posts")
POLL = ("GET", "/v1/batches/batch_known")


class RecoveryTests(unittest.TestCase):
    def test_ack_survives_failed_poll_for_posts_and_search(self):
        for action in ("post", "search"):
            for failure in (UNAVAILABLE, TimeoutError("read timed out"), OSError("disconnect")):
                with self.subTest(action=action, failure=failure):
                    tr = FakeBatch(*preflight(action, ["x"], 3), ACCEPTED, failure)
                    p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
                    e = p.search(["x:ai"], max_credits=3) if action == "search" else p.fetch(action, [URL], max_credits=3)
                    self.assertEqual(e.batch_id, "batch_known")
                    self.assertEqual(e.status, "partial")
                    self.assertEqual(e.errors[0]["code"], "poll_interrupted")
                    self.assertEqual(e.to_public_dict()["billing"]["settlement"], "unknown")
                    self.assertIn("batch_known", render_envelope_markdown(e))
                    order = ("POST", "/v1/search") if action == "search" else POST
                    self.assertEqual(tr.requests, [*PREFLIGHT, order, POLL])

    def test_second_page_interrupt_preserves_data_and_money(self):
        for failure in (UNAVAILABLE, TimeoutError("read timed out"), ConnectionResetError()):
            with self.subTest(failure=failure):
                tr = FakeBatch(*preflight("post", ["x"] * 201, 603), ACCEPTED,
                               page(201, *range(200)), failure, page(201, 200))
                p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
                urls = [f"https://x.com/example/status/{i}" for i in range(201)]
                e = p.fetch("post", urls, max_credits=603)
                self.assertEqual((e.status, e.batch_id, len(e.items)), ("partial", "batch_known", 200))
                self.assertEqual(e.coverage["next_offset"], 200)
                self.assertEqual(e.billing["charged_credits"], 603)
                resumed = p.fetch_batch(e.batch_id, offset=200)
                self.assertEqual(resumed.status, "completed")
                self.assertEqual([i.item_id for i in resumed.items], ["200"])
                self.assertEqual(parse_qs(tr.calls[-1][1].query)["offset"], ["200"])
                self.assertEqual(tr.requests, [*PREFLIGHT, POST, POLL, POLL, POLL])

    def test_duplicate_job_on_first_page_does_not_falsely_complete(self):
        tr = FakeBatch(*preflight("post", ["x"], 6), page(2, 1, 1))
        p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
        e = p.fetch("post", [URL], max_credits=6)
        self.assertEqual((len(e.items), e.status, e.coverage["next_offset"]), (1, "partial", 1))

    def test_pending_mixed_free_and_paid(self):
        router = TieredSocialProvider(api_key="")
        item = NormalizedItem("social", "social_free", "x", "post", URL, text="free")
        f = ResearchEnvelope("social_free", "social", "post", "completed", [item],
                             billing={"charged_credits": 0})
        q = ResearchEnvelope("social_sba", "social", "post", "queued", batch_id="batch_known",
                             billing={"charged_credits": None})
        e = router._merge_envelopes("post", [("free", f), ("paid", q)])
        self.assertEqual(e.status, "partial")
        self.assertEqual(e.to_public_dict()["billing"]["settlement"], "pending")
        self.assertIn("pending", render_envelope_markdown(e))

    def test_restart_reuses_accepted_batch_instead_of_reposting(self):
        tr = FakeBatch(*preflight("post", ["x"], 3), ACCEPTED, UNAVAILABLE, page(1, 1),
                       *preflight("post", ["x"], 3), page(1, 2))
        with tempfile.TemporaryDirectory() as d:
            for n in range(3):
                p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=Path(d))
                result = p.fetch("post", [URL], max_credits=3)
                self.assertEqual(result.status, "partial" if n == 0 else "completed")
                if n == 1:
                    self.assertEqual(result.items[0].item_id, "1")
            self.assertEqual(tr.requests, [*PREFLIGHT, POST, POLL, POLL, *PREFLIGHT, POST])
            for path in Path(d).iterdir():
                self.assertNotIn(URL.encode(), path.read_bytes())
                self.assertNotIn(b"example", path.read_bytes())

    def test_uncertain_submission_does_not_blindly_repost(self):
        tr = FakeBatch(*preflight("post", ["x"], 3), TimeoutError("read timed out"))
        with tempfile.TemporaryDirectory() as d:
            p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=Path(d))
            first = p.fetch("post", [URL], max_credits=3)
            self.assertEqual(first.to_public_dict()["billing"]["settlement"], "unknown")
            second = p.fetch("post", [URL], max_credits=3)
            self.assertEqual(second.errors[0]["code"], "submission_unconfirmed")
            self.assertEqual(tr.requests, [*PREFLIGHT, POST])

    def test_reject_unavailable_search_filters_without_spending(self):
        for opts in [{"search_type":"ads"}, {"search_type":"user"}, {"search_type":"company"},
                     {"location":"Taipei"}, {"region":"TW"}]:
            tr = FakeBatch()
            p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
            with self.assertRaises(SocialBatchError) as ctx:
                p.search(["linkedin:test"], max_credits=3, **opts)
            self.assertEqual(ctx.exception.code, "unsupported_filter")
            self.assertFalse(tr.calls)

    def test_quote_preserves_bounds_and_points_to_invalid_inputs(self):
        terms = {"estimate_is_minimum": True, "max_total_credits_free_tier": 260,
                 "lowest_possible_total_credits": 20, "estimate_may_be_lower": False,
                 "transcript_pricing": {"speech_to_text_per_minute_credits": 50,
                                        "paid_tier_max_minutes_per_item": 60, "internal": "hide"}}
        q = QuoteResult("social_sba", "post", 2, 1, 1, estimated_credits=20, raw=terms,
                        items=[{"valid": True}, {"input": URL+"?token=hide", "error_code": "unsupported_url",
                                                "valid": False, "error": "Invalid URL"}])
        d = q.to_public_dict()
        self.assertTrue(d["estimate_is_minimum"])
        self.assertEqual(d["max_total_credits_free_tier"], 260)
        self.assertEqual(d["transcript_pricing"]["speech_to_text_per_minute_credits"], 50)
        self.assertEqual(d["invalid_details"][0]["index"], 1)
        self.assertEqual(d["invalid_details"][0]["code"], "unsupported_url")
        self.assertNotIn("hide", json.dumps(d))

    def test_preflight_refuses_paused_and_over_budget(self):
        for paused in ([], ["post"]):
            tr = FakeBatch((200, {"platforms": [{"platform": "x", "actions": ["post"], "paused_actions": paused}]}),
                           (200, {"action":"post", "total_items":1, "valid_items":1, "estimated_total_credits":10,
                                  "reserved_total_credits":10, "items":[{"platform":"x","valid":True}]}))
            p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
            with self.assertRaises(SocialBatchError) as ctx:
                p.fetch("post", [URL], preflight=True, max_credits=5)
            self.assertEqual(ctx.exception.code, "action_unavailable" if paused else "budget_exceeded")
            self.assertFalse(any(c[1].path == "/v1/posts" for c in tr.calls))

    def test_budget_includes_voice_recognition_and_contingent_discounts(self):
        tr = FakeBatch((200, {"platforms":[{"platform":"youtube","actions":["post"]}]}),
                       (200, {"action":"post","total_items":1,"valid_items":1,"estimated_total_credits":20,
                              "reserved_total_credits":20,"estimate_is_minimum":True,"max_total_credits_free_tier":260,
                              "transcript_pricing":{"paid_tier_max_minutes_per_item":60,
                                                    "speech_to_text_per_minute_credits":50},
                              "items":[{"platform":"youtube","valid":True}]}))
        p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
        with self.assertRaises(SocialBatchError) as err:
            p.fetch("post", ["https://youtu.be/dQw4w9WgXcQ"], include_transcript=True, max_credits=260)
        self.assertEqual(err.exception.code,"budget_exceeded")
        self.assertEqual(len(tr.calls),2)

    def test_direct_batch_not_found_is_not_success(self):
        p = SocialBatchProvider(api_key="example", transport=FakeBatch((404,{"message":"not found"})))
        e = p.fetch_batch("batch_known")
        self.assertEqual((e.status,e.batch_id),("failed","batch_known"))
        self.assertEqual(e.errors[0]["code"], "batch_unavailable")

    def test_no_result_on_invalid_lookup_never_completed(self):
        p = SocialBatchProvider(api_key="example", transport=FakeBatch((200, {})), receipt_dir=receipt_dir(self))
        e = p.fetch_batch("batch_known")
        self.assertNotEqual(e.status, "completed")
        self.assertIn("unknown", str(e.to_public_dict()))

    def test_preflight_timeout_zero_charge_and_unlock(self):
        tr = FakeBatch(TimeoutError("before POST"), *preflight("post", ["x"], 3), page(1, 1))
        with tempfile.TemporaryDirectory() as d:
            p = SocialBatchProvider(api_key="fixture", transport=tr, receipt_dir=Path(d))
            tiered = TieredSocialProvider(sba_provider=p)
            e = tiered._safe_sba_call("post", [URL], {"preflight": True, "max_credits": 3})
            self.assertEqual(e.billing["charged_credits"],0)
            self.assertEqual(e.errors[0]["code"],"preflight_failed")
            self.assertEqual(p.fetch("post", [URL], max_credits=3).status, "completed")
            self.assertEqual(tr.requests, [("GET", "/v1/status"), *PREFLIGHT, POST])

    def test_post_poll_corrupt_page_keeps_last_snapshot(self):
        first = page(2,1)[1]
        first["batch"]["status"] = "processing"
        tr = FakeBatch(*preflight("post", ["x"], 6), (202, first), (200, {"batch": "unreadable"}))
        p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
        e = p.fetch("post", [URL], max_credits=6)
        self.assertEqual((e.status,len(e.items),e.batch_id),("partial",1,"batch_known"))
        self.assertTrue(e.billing["settlement_unknown"])

    def test_later_page_malformed_job_is_recoverable(self):
        for broken in ({"batch": []}, {"items": "not records"}, {"batch": "invalid"}, {"items": [None]}):
            tr = FakeBatch(*preflight("post", ["x"], 6), page(2, 1), (200, broken))
            p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
            e = p.fetch("post", [URL], max_credits=6)
            self.assertEqual((e.status,len(e.items),e.coverage["next_offset"]), ("partial",1,1))

    def test_first_response_malformed_total_keeps_batch_and_valid_rows(self):
        status, data = page(1, 1)
        data["batch"]["total"] = "unknown"
        tr = FakeBatch(*preflight("post", ["x"], 3), (status, data))
        p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
        e = p.fetch("post", [URL], max_credits=6)
        self.assertEqual((e.batch_id, e.status, len(e.items)), ("batch_known", "partial", 1))
        self.assertEqual(e.to_public_dict()["billing"], {"charged_credits": None, "settlement": "unknown"})
        self.assertIn("unknown", render_envelope_markdown(e))

    def test_missing_settlement_after_completion_never_means_zero(self):
        status, data = page(1, 1)
        data["batch"].pop("charged_credits")
        data["batch"].pop("charged_usd")
        tr = FakeBatch(*preflight("post", ["x"], 3), (status, data))
        p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=receipt_dir(self))
        result = p.fetch("post", [URL], max_credits=3)
        self.assertEqual(result.to_public_dict()["billing"]["settlement"], "unknown")

    def test_empty_completed_job_does_not_fabricate_a_profile(self):
        status, data = page(1, 1)
        data["batch"]["action"] = "profile"
        data["items"][0]["result"] = {"profile": {}}
        tr = FakeBatch(*preflight("profile", ["x"], 3), (status, data))
        p = SocialBatchProvider(api_key="fixture", transport=tr, receipt_dir=receipt_dir(self))
        result = p.fetch("profile", ["x:@example"], include_posts=False, max_credits=3)
        self.assertEqual((result.status, result.items, result.errors[0]["code"]), ("failed", [], "empty_result"))
        self.assertEqual(result.billing["charged_credits"], 3)

    def test_status_only_poll_preserves_delivered_rows_on_later_disconnect(self):
        from unittest.mock import patch
        early = page(2, 1)[1]
        early["batch"]["status"] = "processing"
        tr = FakeBatch(*preflight("post", ["x"], 6), (202, early),
                       (200, {"batch": {"id": "batch_known", "status": "processing"}}),
                       ConnectionResetError())
        p = SocialBatchProvider(api_key="fixture", transport=tr, receipt_dir=receipt_dir(self))
        with patch("yichen_research.providers.social_sba.client.time.sleep"):
            result = p.fetch("post", [URL], max_credits=6)
        self.assertEqual([x.item_id for x in result.items], ["1"])
        self.assertEqual((result.batch_id, result.status), ("batch_known", "partial"))

    def test_receipt_write_failure_after_acceptance_keeps_batch(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d, patch(
                "yichen_research.providers.social_sba.receipts.ReceiptStore.acknowledge",
                side_effect=OSError("read only")):
            tr = FakeBatch(*preflight("post", ["x"], 3), ACCEPTED)
            p = SocialBatchProvider(api_key="example", transport=tr, receipt_dir=Path(d))
            e = p.fetch("post", [URL], wait=False, max_credits=3)
            self.assertEqual(e.batch_id,"batch_known")
            self.assertIn("receipt_write_failed", e.coverage["warnings"])

    def test_local_no_submit_for_incomplete_quote(self):
        p = SocialBatchProvider(api_key="example", receipt_dir=receipt_dir(self), transport=FakeBatch(
            (200, {"platforms":[{"platform":"x","actions":["post"]}]}),
            (200, {"total_items":2,"valid_items":1,"invalid_items":0,"estimated_total_credits":3,
                   "items":[{"platform":"x","valid":True}]})))
        with self.assertRaises(SocialBatchError) as err:
            p.fetch("post", [URL, URL+"1"], preflight=True, max_credits=6)
        self.assertEqual(err.exception.code, "invalid_quote")
