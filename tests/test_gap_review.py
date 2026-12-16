"""Public review, scoped quotes and approvals using a synthetic wire and isolated receipts."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research import cli
from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
from yichen_research.gap_merge import merge_gaps
from yichen_research.gap_review import Review
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.catalog import PLATFORM_FUNCTION_MATRIX
from yichen_research.providers.social_free.discovery import label_query_match
from yichen_research.providers.social_sba.client import SocialBatchClient

A = "https://www.tiktok.com/@test/video/7106594312292453601"
B = "https://www.tiktok.com/@test/video/7106594312292453602"
BASE = ["comments", A, B, "--limit", "4", "--no-wait"]


def item(platform="tiktok", kind="comment", **fields):
    return NormalizedItem("social", "social_free", platform, kind, A, **fields)


def public(action, platform, value, *, options):
    if value == A:
        return [item(text="public data", item_id="a")], {}, {}
    return [], {}, {"public_comment_total": 3}


class TestFreeReview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.posts, self.calls = [], []
        self.change, self.line, self.reply = {}, {}, "success"
        original = SocialBatchClient.__init__
        def init(obj, *a, **kw):
            original(obj, *a, **kw)
            obj._transport = self.wire
        for p in (patch.dict(os.environ, {"SOCIALBATCH_API_KEY": "offline-example",
                                          "YICHEN_RESEARCH_STATE_DIR": str(self.home)}, clear=True),
                  patch.object(SocialBatchClient, "__init__", init),
                  patch.object(cli, "_autoload_dotenv", return_value={}),
                  patch.object(SocialFreeProvider, "_fetch_one", side_effect=public)):
            p.start()
            self.addCleanup(p.stop)

    def wire(self, method, url, headers, body, timeout):
        self.assertEqual(urlsplit(url).hostname, "socialbatchapi.com")
        path = urlsplit(url).path
        data = json.loads(body or "{}")
        self.calls.append(path)
        if path in ("/v1/status", "/v1/quote"):
            self.assertNotIn("Authorization", headers)
        if path == "/v1/status":
            out = {"platforms": [dict(platform="tiktok", actions=["comments"])]}
        elif path == "/v1/quote":
            self.assertEqual(data["urls"], [B])
            row = dict(input=B, canonical=B, platform="tiktok", estimated_credits=4, valid=True, effective_limit=4)
            row.update(self.line)
            out = dict(action="comments", total_items=1, valid_items=1, invalid_items=0, requested_limit=4,
                       estimated_total_credits=4, reserved_total_credits=4, duplicate_items=0,
                       estimate_is_minimum=False, unexpanded_links=0, signup_bonus_credits=2000, items=[row])
            out.update(self.change)
        elif path == "/v1/batches/by-idempotency":
            self.assertEqual(method, "GET")
            self.assertEqual(headers["Idempotency-Key"], self.posts[0])
            out = dict(batch_id="sample", action="comments", durable=True, request_hash=self.purchase_hash)
        else:
            self.assertIn(path, ("/v1/comments", "/v1/batches/sample"))
            if path == "/v1/comments":
                self.assertEqual(data["urls"], [B])
                self.assertEqual(data["limit"], 4)
                self.posts.append(headers["Idempotency-Key"])
                self.purchase_hash = SocialBatchClient.request_hash("comments", data)
                if self.reply == "timeout":
                    raise OSError("synthetic interruption")
                if self.reply == "pending":
                    return 202, {}, b'{"batch_id":"sample","batch":{"status":"queued","total":1}}'
            batch = dict(id="sample", action="comments", total=1, status="completed", charged_credits=4,
                         scope={"limit": 4, "sort": "popular"})
            if self.reply == "no_id":
                batch.pop("id")
            if self.reply == "unknown":
                batch.pop("charged_credits")
            if self.reply == "other_action":
                batch["action"] = "post"
            out = {"batch": batch, "items": [dict(status="completed", platform="tiktok",
                   target=A if self.reply == "foreign" else B,
                   result={"comments": [{"text": "new data", "id": "b"}]})]}
            if self.reply == "foreign_comment":
                out["items"][0]["result"]["comments"][0]["url"] = A
        return 200, {}, json.dumps(out).encode()

    @staticmethod
    def run_cli(argv):
        output = io.StringIO()
        with redirect_stdout(output):
            cli.main(argv)
        return json.loads(output.getvalue())

    def review(self, argv=BASE):
        return self.run_cli(["--tier", "free", *argv, "--review-gaps"])

    def quote(self):
        plan = self.review()["follow_up"]["plan"]
        return self.run_cli([*BASE, "--quote-gaps", plan])

    def fill(self, code, maximum="4"):
        return self.run_cli([*BASE, "--fill-gaps", code, "--max-credits", maximum])

    def test_opt_in_only_and_success_notice(self):
        cmd = ["--tier", "free", "comments", A]
        self.assertNotIn("follow_up", self.run_cli(cmd))
        follow = self.run_cli(cmd + ["--review-gaps"])["follow_up"]
        self.assertIn("免费试用积分", follow["notice"])
        self.assertIn("按量付费", follow["notice"])
        self.assertNotIn("plan", follow)
        self.assertFalse(follow["submitted"] or follow["quoted"] or self.calls)

    def test_gap_only_quote_fill_and_offline_merge(self):
        with patch.object(cli, "_autoload_dotenv", side_effect=AssertionError):
            free = self.review()
            self.assertEqual(free["count"], 1)
            follow = free["follow_up"]
            self.assertEqual(follow["candidates"], [dict(input=2, platform="tiktok", reason="count_without_text")])
            self.assertNotIn(B, json.dumps(follow))
            self.assertFalse(self.calls)
            quote = self.run_cli([*BASE, "--quote-gaps", follow["plan"]])
            self.assertEqual(self.calls, ["/v1/status", "/v1/quote"])
            self.assertEqual(quote["signup_bonus_credits"], 2000)
            self.assertEqual(quote["charged_credits"], 0)
            self.assertFalse(quote["submitted"])
        paid = self.fill(quote["confirmation"])
        self.assertEqual(paid["supplement_inputs"], [2])
        self.assertEqual(paid["billing"]["new_charged_credits"], 4)
        self.assertEqual(len(self.posts), 1)
        paths = [self.home / name for name in ("free.json", "supplement.json")]
        for path, data in zip(paths, (free, paid)):
            path.write_text(json.dumps(data), encoding="utf-8")
        self.calls.clear()
        with patch.object(cli, "_autoload_dotenv", side_effect=AssertionError):
            merged = self.run_cli(["merge-gaps", *map(str, paths)])
        self.assertEqual([i["text"] for i in merged["items"]], ["public data", "new data"])
        self.assertTrue(merged["review_required"])
        self.assertFalse(self.calls)
        with self.assertRaises(ValueError):
            merge_gaps(free, dict(paid, supplement_plan="wrong"))
        with self.assertRaises(ValueError):
            merge_gaps(free, dict(paid, billing={"settlement": "unknown"}))

    def test_duplicate_evidence_keeps_free_data_and_anonymous_comments(self):
        free, paid = self.review(), self.fill(self.quote()["confirmation"])
        paid["items"] = [dict(free["items"][0], text="changed", author_name="sample"),
                         dict(platform="tiktok", item_type="comment", canonical_url=A, text="b"),
                         dict(platform="tiktok", item_type="comment", canonical_url=A, text="c")]
        paid["count"] = 3
        combined = merge_gaps(free, paid)
        self.assertEqual(combined["count"], 3)
        first = combined["items"][0]
        self.assertEqual(first["text"], "public data")
        self.assertEqual(first["fields_from_supplement"], ["author_name"])
        self.assertEqual(first["evidence_sources"], ["free", "supplement"])

    def test_zero_count_and_facebook_ordinary_posts_do_not_trigger_quotes(self):
        plain = "https://www.facebook.com/sample/posts/123456789012345"
        follow = self.review(["comments", plain])["follow_up"]
        self.assertEqual(follow["manual"][0]["blocked_by"], "unsupported_facebook_post")
        with patch.object(SocialFreeProvider, "_fetch_one", return_value=([], {}, {"public_comments_empty": True})):
            self.assertNotIn("plan", self.review()["follow_up"])
        self.assertFalse(self.calls)

    def test_same_comment_id_on_two_posts_remains_two_rows(self):
        free, paid = self.review(), self.fill(self.quote()["confirmation"])
        paid["items"][0].update(item_id="a", canonical_url=B, author_name="different author")
        merged = merge_gaps(free, paid)
        self.assertEqual(merged["count"], 2)
        self.assertNotIn("author_name", merged["items"][0])

    def test_conflicting_resolved_post_and_trial_ceiling(self):
        self.line = {"canonical": A}
        self.assertEqual(self.quote()["code"], "invalid_quote")
        self.line = {"canonical": B.replace("/@test/", "/@new_name/")}
        self.change = {"signup_bonus_credits": 2, "covered_by_signup_bonus": True}
        quote = self.quote()
        self.assertFalse(quote["ceiling_within_signup_bonus"])
        self.assertIn("停在报价", quote["notice"])
        self.assertFalse(self.posts)

    def test_same_post_via_two_urls_requires_review(self):
        cmd = ["comments", "https://youtu.be/M7lc1UVf-VE", "https://www.youtube.com/watch?v=M7lc1UVf-VE"]
        follow = self.review(cmd)["follow_up"]
        self.assertNotIn("plan", follow)
        self.assertEqual([r["blocked_by"] for r in follow["manual"]], ["duplicate_input"] * 2)

    def test_titles_and_unavailable_transcript(self):
        with patch.object(SocialFreeProvider, "_fetch_one",
                          return_value=([item(kind="post", title="sample", extra={"content_scope": "title"})], {}, {})):
            for flags, reason in (([], "title_only"), (["--include-transcript"], "transcript_unavailable")):
                self.assertEqual(self.review(["posts", B, *flags])["follow_up"]["candidates"][0]["reason"], reason)
        self.assertFalse(self.calls)

    def test_rss_requires_post_text_match(self):
        for text, expected in (("OpenAI news", "literal"), ("@OpenAI", "unverified"),
                               ("OpenAIsuffix", "unverified"), ("no match", "unverified")):
            row = item("x", "search_hit", text=text, author_handle="OpenAI", extra={"content_scope": "rss_excerpt"})
            label_query_match(row, "OpenAI")
            self.assertEqual(row.extra["query_match"], expected)

    def test_short_search_and_youtube_id(self):
        r = Review(cli.build_parser().parse_args(["search", "--query", "youtube:coffee", "--limit", "30"]))
        hit = item("youtube", "search_hit", title="coffee")
        r.observe(*r.keys[0], [hit], [], [], [])
        env = ResearchEnvelope("social_free", "social", "search", "completed", items=[hit])
        r.finish(env)
        self.assertIn("1/30", env.coverage["follow_up"]["notice"])
        self.assertNotIn("plan", env.coverage["follow_up"])
        r = Review(cli.build_parser().parse_args(["posts", "youtube:M7lc1UVf-VE"]))
        self.assertEqual(r.selected(r.selector([1]))[1], ["https://www.youtube.com/watch?v=M7lc1UVf-VE"])

    def test_short_search_survives_unverified_and_restricted_neighbors(self):
        review = Review(cli.build_parser().parse_args(
            ["search", "--query", "reddit:coffee", "--query", "threads:coffee", "--query", "x:coffee",
             "--limit", "20"]))
        found = [item("reddit", "search_hit", text=str(i)) for i in range(2)]
        leads = [item("threads", "search_hit", extra={"query_match": "unverified"})]
        error = dict(platform="x", query="coffee", code="public_login_required")
        review.observe(*review.keys[0], found, [], [], [])
        review.observe(*review.keys[1], leads, [], ["query_match_unconfirmed"], [])
        review.observe(*review.keys[2], [], [error], [], [])
        env = ResearchEnvelope("social_free", "social", "search", "partial", items=found + leads, errors=[error])
        review.finish(env)
        out = env.coverage["follow_up"]
        self.assertIn("reddit 2/20", out["notice"])
        self.assertIn("threads 1/20", out["notice"])
        self.assertIn("待核", out["notice"])
        self.assertEqual([r["input"] for r in out["shortfalls"]], [1, 2])
        self.assertEqual(out["manual"][0]["blocked_by"], "public_login_required")
        self.assertEqual(review.selected(out["plan"])[0], [2])
        self.assertNotIn("coffee", json.dumps(out))
        self.assertFalse(self.calls)

    def test_restricted_source_does_not_hide_other_platform_count_or_trigger_a_quote(self):
        review = Review(cli.build_parser().parse_args(
            ["search", "--query", "youtube:coffee", "--query", "x:coffee", "--limit", "20"]))
        hits = [item("youtube", "search_hit", text=str(i)) for i in range(3)]
        error = dict(platform="x", query="coffee", code="public_login_required")
        review.observe(*review.keys[0], hits, [], [], [])
        review.observe(*review.keys[1], [], [error], [], [])
        env = ResearchEnvelope("social_free", "social", "search", "partial", items=hits, errors=[error])
        review.finish(env)
        out = env.coverage["follow_up"]
        self.assertIn("youtube 3/20", out["notice"])
        self.assertNotIn("plan", out)
        self.assertNotIn("pricing", out)
        self.assertEqual(out["manual"][0]["platform"], "x")
        self.assertFalse(self.calls)

    def test_restricted_partial_sample_reports_both_limits(self):
        review = Review(cli.build_parser().parse_args(
            ["search", "--query", "x:coffee", "--limit", "20"]))
        hits = [item("x", "search_hit", text="coffee")]
        review.observe(*review.keys[0], hits, [], [], [{"outcome": "public_login_required"}])
        env = ResearchEnvelope("social_free", "social", "search", "partial", items=hits)
        review.finish(env)
        out = env.coverage["follow_up"]
        self.assertIn("x 1/20", out["notice"])
        self.assertNotIn("pricing", out)
        self.assertNotIn("plan", out)
        self.assertEqual(out["manual"][0]["blocked_by"], "public_login_required")
        self.assertFalse(self.calls)

    def test_short_comments_are_not_added_to_paid_selection(self):
        free = self.review()
        follow = free["follow_up"]
        self.assertIn("tiktok 1/4", follow["notice"])
        self.assertEqual([r["input"] for r in follow["shortfalls"]], [1])
        self.assertEqual([r["input"] for r in follow["candidates"]], [2])
        paid = self.fill(self.quote()["confirmation"])
        merged = merge_gaps(free, paid)
        self.assertEqual(merged["sources"]["free"]["shortfalls"], follow["shortfalls"])

    def test_restricted_evidence_never_yields_a_plan(self):
        for cmd, hit in ((["search", "--query", "x:science"],
                          item("x", "search_hit", extra={"query_match": "unverified"})),
                         (["posts", B], item(kind="post", title="headline", extra={"content_scope": "title"}))):
            for access in ("public_login_required", "public_access_required", "public_identity_mismatch",
                           "fresh_share_required", "public_index_disabled"):
                review = Review(cli.build_parser().parse_args(cmd))
                review.observe(*review.keys[0], [hit], [], [], [{"outcome": access}])
                env = ResearchEnvelope("social_free", "social", review.action, "partial", items=[hit])
                review.finish(env)
                follow = env.coverage["follow_up"]
                self.assertNotIn("plan", follow)
                self.assertEqual(follow["manual"][0]["blocked_by"], access)

    def test_search_matrix_and_official_resolution(self):
        self.assertEqual(len(PLATFORM_FUNCTION_MATRIX), 16)
        for platform, abilities in PLATFORM_FUNCTION_MATRIX.items():
            review = Review(cli.build_parser().parse_args(["search", "--query", platform + ":science"]))
            err = dict(platform=platform, query="science", code="public_timeout")
            review.observe(*review.keys[0], [], [err], [], [{"outcome": "cooldown"}])
            env = ResearchEnvelope("social", "social", "search", "failed", errors=[err])
            review.finish(env)
            follow = env.coverage["follow_up"]
            self.assertEqual("plan" in follow, "search" in abilities["paid"] and platform != "linkedin")
            self.assertTrue((follow["candidates"] or follow["manual"])[0]["cooldown"])
            env.errors = [dict(err, code="official_quota_unavailable")]
            review.finish(env)
            self.assertEqual(env.coverage["follow_up"]["manual"][0]["blocked_by"],
                             "official_quota_unavailable")
            env.errors = []
            review.finish(env)
            self.assertNotIn("plan", env.coverage["follow_up"])

    def test_no_automatic_work_for_unsafe_scopes(self):
        for argv in (["comments", B, B], ["comments", B + "?token=redacted"],
                     ["comments", B, "--include-replies"], ["comments", B, "--sort", "latest"],
                     ["search", "--query", "facebook:ads", "--search-type", "ads"],
                     ["search", "--query", "x:science", "--no-index"],
                     ["search", "--query", "x:member@example.org"],
                     ["profiles", "wechat:archive"], ["profiles", "x:account", "--feed-kind", "shorts"]):
            review = Review(cli.build_parser().parse_args(argv))
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                review.selected(review.selector([1]))
        self.assertFalse(self.calls)

    def test_manual_filter_rejection_is_reported(self):
        review = self.review(["search", "--query", "facebook:science", "--search-type", "ads"])
        self.assertEqual(review["follow_up"]["manual"][0]["reason"], "unsupported_filter")
        self.assertFalse(self.calls)

    def test_modified_input_or_budgetless_fill_never_contacts_service(self):
        quote = self.quote()
        code = quote["confirmation"]
        plan = self.review()["follow_up"]["plan"]
        self.calls.clear()
        for cmd in ([*BASE, "--fill-gaps", code], [*BASE, "--quote-gaps", plan, "--max-credits", "4"],
                    ["--tier", "free", *BASE, "--quote-gaps", plan],
                    [*BASE, "--review-gaps", "--max-credits", "4"],
                    ["comments", B, A, "--limit", "4", "--quote-gaps", plan],
                    [*BASE, "--limit", "5", "--fill-gaps", code, "--max-credits", "4"]):
            self.assertNotIn("items", self.run_cli(cmd))
        with patch("time.time", return_value=quote["expires_at_unix"] + 5):
            self.assertEqual(self.fill(code)["code"], "quote_expired")
        self.assertFalse(self.calls)

    def test_requote_changes_and_bad_quotes_never_submit(self):
        confirm = self.quote()["confirmation"]
        for change, line in [({"total_items": 0}, {}), ({"reserved_total_credits": None}, {}),
                             ({"action": None}, {}), ({"duplicate_items": 1}, {}), ({"requested_limit": 9}, {}),
                             ({"estimate_is_minimum": True}, {}), ({"unexpanded_links": 1}, {}),
                             ({}, {"input": A}), ({}, {"effective_limit": 6}), ({}, {"estimated_credits": 7})]:
            self.change, self.line = change, line
            self.assertNotIn("confirmation", self.quote())
            self.assertNotIn("items", self.fill(confirm))
        self.change, self.line = {}, {}
        self.assertEqual(self.fill(confirm, "3")["code"], "budget_exceeded")
        self.change = {"reserved_total_credits": 6}
        self.assertEqual(self.fill(confirm, "8")["code"], "quote_changed")
        self.change, self.line = {}, {"canonical": A}
        self.assertEqual(self.fill(confirm)["code"], "invalid_quote")
        self.assertFalse(self.posts)

    def test_batch_restores_plan_and_requote_cannot_resubmit(self):
        self.reply = "pending"
        free = self.review()
        with patch("time.time", return_value=1800000000):
            token = self.quote()["confirmation"]
            self.fill(token)
        paid = self.run_cli(["batch", "sample", "--wait"])
        self.assertEqual(merge_gaps(free, paid)["count"], 2)
        with patch("time.time", return_value=1800001000):
            for code in (token, self.quote()["confirmation"]):
                self.assertEqual(self.fill(code)["billing"]["new_charged_credits"], 0)
        self.assertEqual(len(self.posts), 1)

    def test_unconfirmed_recovery_never_posts(self):
        self.reply = "timeout"
        code = self.quote()["confirmation"]
        self.fill(code)
        self.reply = "success"
        result = self.run_cli([*BASE, "--fill-gaps", code, "--max-credits", "4", "--recover-batch", "sample"])
        self.assertEqual(result["supplement_inputs"], [2])
        self.assertEqual(self.fill(code)["billing"]["new_charged_credits"], 0)
        self.assertEqual(len(self.posts), 1)

    def test_selected_inputs_only(self):
        argv = ["comments", A.replace("601", "603"), B, "--limit", "4", "--no-wait"]
        free = self.review(argv)
        plan = free["follow_up"]["plan"]
        for value in ("2,2", "2,1", "3", "0", "1-2"):
            self.assertNotIn("confirmation", self.run_cli([*argv, "--quote-gaps", plan, "--inputs", value]))
        quote = self.run_cli([*argv, "--quote-gaps", plan, "--inputs", "2", "--free-source", "monid"])
        paid = self.run_cli([*argv, "--fill-gaps", quote["confirmation"], "--max-credits", "4"])
        self.assertEqual(merge_gaps(free, paid)["supplement_inputs"], [2])

    def test_pending_resumes_only_by_batch(self):
        self.reply = "pending"
        confirm = self.quote()["confirmation"]
        self.assertEqual(self.fill(confirm)["billing"]["settlement"], "pending")
        resumed = self.fill(confirm)
        self.assertEqual(resumed["billing"]["new_charged_credits"], 0)
        self.assertEqual(resumed["count"], 1)
        self.assertEqual(len(self.posts), 1)

    def test_ambiguous_batches_hold_receipt_through_fresh_quotes(self):
        for index, reply in enumerate(("timeout", "unknown", "no_id", "foreign", "other_action", "foreign_comment")):
            self.reply = reply
            with patch.dict(os.environ, {"YICHEN_RESEARCH_STATE_DIR": str(self.home / reply)}):
                with patch("time.time", return_value=1800000000):
                    result = self.fill(self.quote()["confirmation"])
                self.assertNotEqual(result["status"], "completed")
                if reply in ("foreign", "other_action", "foreign_comment"):
                    self.assertFalse(result["items"])
                    self.assertNotIn("supplement_inputs", result)
                else:
                    self.assertEqual(result["billing"]["settlement"], "unknown")
                with patch("time.time", return_value=1800000010):
                    self.fill(self.quote()["confirmation"])
                self.assertEqual(len(self.posts), index + 1)
