"""Cross-check request, per-input and platform evidence without making purchases."""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import Mock, patch

from yichen_research.cli import main, _report_products, build_parser
from yichen_research.gap_review import Review
from yichen_research.core.interface import ResearchEnvelope, NormalizedItem
from yichen_research.core.registry import default_registry
from yichen_research.task_plan import annotate_steps


def call(reg, *args, md=False):
    out = StringIO()
    with patch("yichen_research.cli.default_registry", return_value=reg), redirect_stdout(out):
        main(list(args))
    return out.getvalue() if md else json.loads(out.getvalue())


def receipt(action, rows, *, scope=None, status="completed", markdown=False, offset=0):
    reg = default_registry(api_key="")
    batch = dict(id="id", action=action, total=len(rows) + offset, status=status, charged_credits=0)
    if scope is not None:
        batch["scope"] = scope
    client = reg.get("social_sba").client
    client.get_batch = Mock(return_value=dict(batch=batch, offset=offset, items=rows))
    return call(reg, "batch", "id", "--offset", str(offset), "--format",
                "markdown" if markdown else "json", md=markdown)


def job(p, n, status="completed", **result):
    return dict(id="job%s" % n, platform=p, target="fixture%s" % n, status=status, result=result)


def account(name, posts):
    return NormalizedItem("social", "social_official", "instagram", "profile",
                          "https://www.instagram.com/" + name, author_handle=name, metrics={"posts": posts})


class TestConsistency(unittest.TestCase):
    def test_mixed_and_pending_only(self):
        rows = [job("youtube", 1, comments=[dict(text="body")]), job("douyin", 2, "processing"),
                job("x", 3, "failed"), job("youtube", 4, "queued")]
        out = receipt("comments", rows, status="processing")
        report = out["product_delivery"]
        self.assertEqual(report["douyin"]["comments"]["state"], "pending")
        self.assertEqual(report["x"]["comments"]["state"], "failed")
        self.assertEqual(report["youtube"]["comments"], dict(state="limited", evidence_items=1))
        self.assertEqual([x["products"]["comments"]["state"] for x in out["input_delivery"]],
                         ["observed", "pending", "failed", "pending"])
        no_results = receipt("comments", rows[1:3], status="processing")
        self.assertEqual(set(no_results["product_delivery"]), {"douyin", "x"})
        md = receipt("comments", rows, status="processing", markdown=True)
        self.assertIn("#2 douyin", md)
        self.assertIn("#3 x", md)

    def test_scope_survives_missing_addons_and_offsets(self):
        rows = [job("youtube", 1, text="body"), job("youtube", 2, text="body", transcript="subtitle")]
        out = receipt("post", rows, scope=dict(include_transcript=True), offset=2)
        self.assertEqual(out["input_delivery"][0]["input"], 3)
        self.assertEqual(out["input_delivery"][0]["products"]["transcript"]["state"], "missing")
        self.assertEqual(out["product_delivery"]["youtube"]["transcript"]["state"], "limited")
        one = receipt("profile", [job("youtube", 1, profile={"name": "abc", "bio": "bio"})],
                      scope=dict(include_posts=True))
        self.assertEqual(one["product_delivery"]["youtube"]["account_posts"]["state"], "missing")
        history = receipt("profile", [job("wechat_mp", 1, "failed")],
                          scope=dict(include_posts=True, history_only=True))
        self.assertEqual(set(history["product_delivery"]["wechat"]), {"account_posts"})
        posts_only = receipt("post", rows, scope=dict(include_transcript=False))
        self.assertEqual(set(posts_only["product_delivery"]["youtube"]), {"post"})

    def test_comment_only_article_empty_and_mixed_failures(self):
        article = dict(url="https://mp.weixin.qq.com/s/example", delivered=["comments"],
                       failed=[], comments=[])
        out = receipt("post", [job("wechat_mp", 1, articles=[article])])
        report = out["product_delivery"]["wechat"]
        self.assertEqual(report, {"comments": dict(state="empty", evidence_items=0)})
        failed = dict(article, delivered=[], failed=["comments"])
        success = dict(article, comments=[dict(text="one")])
        for rows, state in [([failed], "failed"), ([success, failed], "limited"), ([article, success], "observed")]:
            with self.subTest(state=state):
                out = receipt("post", [job("wechat_mp", 1, articles=rows)])
                self.assertEqual(out["product_delivery"]["wechat"]["comments"]["state"], state)

    def test_unresolved_official_only_result(self):
        argv = ["profiles", "instagram:sample", "--with-posts", "--review-gaps"]
        args = build_parser().parse_args(argv)
        env = ResearchEnvelope("social_official", "social", "profile", "partial",
                               items=[account("sample", 4)], coverage=dict(warnings=["recent_posts_unavailable"]))
        _report_products(env, args)
        Review(args).finish(env)
        self.assertEqual(env.coverage["follow_up"]["product_gaps"], [
            dict(input=1, platform="instagram", missing=["account_posts"], limited=[])])
        self.assertNotIn("plan", env.coverage["follow_up"])

    def test_official_first_multiple_profiles_one_incomplete(self):
        reg = default_registry(api_key="")
        official = reg.get("social_official")
        official._meta_token = official._meta_ig_uid = "fixture"
        post = NormalizedItem("social", "social_official", "instagram", "post",
                              "https://www.instagram.com/p/abc", text="body")
        official._ig_business_discovery = Mock(side_effect=[
            ([account("ok", 1), post], {}, {}), ([account("sample", 4)], {}, {}),
            ([account("empty", 0)], {}, {})])
        reg.get("social_sba").fetch = Mock(side_effect=AssertionError("paid fallback"))
        out = call(reg, "profiles", "instagram:ok", "instagram:sample", "instagram:empty",
                   "--with-posts", "--review-gaps")
        self.assertEqual(out["follow_up"]["product_gaps"], [
            dict(input=2, platform="instagram", missing=["account_posts"], limited=[])])
        self.assertEqual([x["products"]["account_posts"]["state"] for x in out["input_delivery"]],
                         ["observed", "missing", "empty"])
        self.assertEqual(out["product_delivery"]["instagram"]["account_posts"]["state"], "limited")
        self.assertFalse(out["follow_up"]["candidates"])
        self.assertNotIn("plan", out["follow_up"])
        self.assertNotIn("sample", str(out["input_delivery"]))

    def test_official_recovery_after_free_error(self):
        reg = default_registry(api_key="")
        official = reg.get("social_official")
        official._youtube_key = "fixture"
        official._youtube_profile_efficient = Mock(return_value=([
            NormalizedItem("social", "social_official", "youtube", "profile",
                           "https://www.youtube.com/@demo", title="creator", metrics={"posts": 1})], {}, {}))
        reg.get("social_free")._fetch_one = Mock(side_effect=RuntimeError("fixture failed"))
        out = call(reg, "profiles", "youtube:@demo", "--with-posts", "--review-gaps")
        self.assertEqual(out["follow_up"]["product_gaps"][0]["missing"], ["account_posts"])
        self.assertFalse(out["follow_up"]["candidates"])
        self.assertNotIn("plan", out["follow_up"])

    def test_explicit_plan_stage_does_not_certify_all_inputs(self):
        result = dict(status="partial", delivered_stage="comments",
                      results=[dict(url="https://youtu.be/M7lc1UVf-VE", comments=[dict(text="real")])])
        out = annotate_steps(result)
        self.assertEqual(out["stage_delivery"]["comments"]["state"], "limited")
        self.assertEqual(out["stage_delivery"]["comments"]["evidence_items"], 1)
        self.assertNotIn("stage_delivery", result)
        self.assertNotIn("stage_delivery", annotate_steps(dict(status="ready", steps=[dict(kind="comments")])))

    def test_legacy_batch_and_search_accounts(self):
        hit = dict(id="42", handle="demo", name="Account", stats={"followers": 23})
        for scope in (None, dict(search_type="accounts")):
            rows = [job("youtube", 1, search_type="accounts", items=[hit])]
            out = receipt("search", rows, scope=scope)
            self.assertEqual(out["product_delivery"]["youtube"], {
                "search_accounts": dict(state="observed", evidence_items=1)})
            self.assertEqual(out["items"][0]["author_handle"], "demo")
        denied = receipt("search", [job("youtube", 1, "failed")], scope=dict(search_type="accounts"))
        self.assertEqual(denied["product_delivery"]["youtube"]["search_accounts"]["state"], "failed")
        unknown = receipt("post", [job("youtube", 1, text="body")])
        self.assertTrue(unknown["input_delivery"][0]["scope_unknown"])

    def test_collection_public_evidence_is_an_explicit_boolean(self):
        post = NormalizedItem("social", "social_free", "youtube", "post",
                              "https://youtu.be/M7lc1UVf-VE", text="content")
        for marker in (True, False, "true", None):
            post.extra["_collection_member"] = marker
            evidence = post.to_public_dict().get("extra", {})
            self.assertNotIn("_collection_member", evidence)
            self.assertIs(evidence.get("collection_member"), True if marker is True else None)

    def test_same_platform_free_failure_not_hidden(self):
        reg = default_registry(api_key="")
        x = account("sample", 4)
        reg.get("social_free")._fetch_one = Mock(side_effect=[RuntimeError("failure"), ([x], {}, {})])
        out = call(reg, "--tier", "free", "profiles", "instagram:bad", "instagram:sample",
                   "--no-posts", "--review-gaps")
        self.assertEqual([r["products"]["profile"]["state"] for r in out["input_delivery"]],
                         ["failed", "observed"])
        self.assertEqual(out["product_delivery"]["instagram"]["profile"],
                         dict(state="limited", evidence_items=1))
        self.assertEqual([r["input"] for r in out["follow_up"]["product_gaps"]], [1])

    def test_older_envelope_without_boundaries(self):
        env = ResearchEnvelope("social_sba", "social", "comments", "partial",
                               coverage=dict(pending_platforms=["douyin"]),
                               errors=[dict(code="failed", platform="x")])
        _report_products(env, build_parser().parse_args(["batch", "id"]))
        self.assertEqual(env.coverage["product_delivery"]["douyin"]["comments"]["state"], "pending")
        self.assertEqual(env.coverage["product_delivery"]["x"]["comments"]["state"], "failed")
        self.assertNotIn("input_delivery", env.coverage)

    def test_merge_retains_ambiguous_or_unconfirmed_gaps(self):
        from yichen_research.gap_merge import merge_gaps
        plan = "g1.1-2." + "a"*32
        gaps = [dict(input=n, platform="x", missing=["comments"], limited=[]) for n in (1, 2)]
        free = dict(count=0, items=[], action="comments", follow_up=dict(plan=plan, product_gaps=gaps,
                    candidates=[dict(input=n, platform="x") for n in (1, 2)]))
        jobs = [dict(batch_input=n, platform="x", products=dict(comments=dict(
            state="observed", evidence_items=1))) for n in (1, 2)]
        paid = dict(count=2, items=[dict(platform="x", item_type="comment", text=t) for t in ("one", "two")],
                    status="completed", action="comments", billing=dict(charged_credits=2),
                    supplement_inputs=[1, 2], supplement_plan=plan, batch_id="id", input_delivery=jobs)
        merged = merge_gaps(free, paid)
        self.assertEqual(merged["product_gaps"], [])
        self.assertEqual(merged["sources"]["free"]["product_gaps"], gaps)
        jobs[0]["products"]["comments"].update(state="failed", evidence_items=0)
        self.assertEqual(merge_gaps(free, paid)["product_gaps"], gaps)
        self.assertEqual(merge_gaps(free, dict(paid, input_delivery=[]))["product_gaps"], gaps)
        single = dict(paid, supplement_inputs=[2], input_delivery=[dict(jobs[1], batch_input=1)])
        self.assertEqual(merge_gaps(free, single)["product_gaps"], [gaps[0]])

    def test_real_empty_wechat_comments_are_not_a_failed_or_unauthorized_body(self):
        link = "https://mp.weixin.qq.com/s/example"
        article = dict(url=link, comments=[], delivered=[], failed=[], charged_credits=0)
        for scope in (None, {"products": ["comments"]}):
            out = receipt("post", [job("wechat_mp", 1, articles=[article], products=["comments"])], scope=scope)
            self.assertEqual(out["product_delivery"]["wechat"], {"comments": dict(state="empty", evidence_items=0)})
        out = receipt("comments", [job("wechat_mp", 1, url=link, comments=[], count=0)])
        self.assertEqual(out["status"], "completed")
        self.assertEqual(out["product_delivery"]["wechat"]["comments"]["state"], "empty")
        for count in (1, None, False):
            out = receipt("comments", [job("wechat_mp", 1, url=link, comments=[], count=count)])
            self.assertNotEqual(out["product_delivery"]["wechat"]["comments"]["state"], "empty")

    def test_selective_history_keeps_directory_fields_and_empty_list(self):
        base = dict(url="https://mp.weixin.qq.com/s/example", title="Directory", author="A",
                    published_at="2026-12-01T00:00:00Z", delivered=[], failed=[])
        for fields, data in [(["comments"], dict(comments=[])),
                             (["metrics"], dict(delivered=["metrics"], metrics={"read_count": 2})),
                             (["content","comments"], dict(content={"text": "Body"}, comments=[], delivered=["content"]))]:
            for scope in (None, dict(include_posts=True, history_only=True, products=fields)):
                row = job("wechat_mp", 1, articles=[dict(base, **data)], products=fields, count=1, history_status="end")
                out = receipt("profile", [row], scope=scope)
                item, report = out["items"][0], out["product_delivery"]["wechat"]
                self.assertEqual((item["title"], item["author_name"]), ("Directory", "A"))
                self.assertTrue(item["published_at"].startswith("2026-12-01"))
                self.assertEqual(report["account_posts"], dict(state="observed", evidence_items=1))
                if "comments" in fields:
                    self.assertEqual(report["comments"]["state"], "empty")
                if fields == ["comments"]:
                    self.assertNotIn("post", report)

    def test_job_platform_and_explicit_purchase_fields_cannot_be_substituted(self):
        wrong = dict(job("youtube", 1), result=dict(platform="douyin", text="body"))
        out = receipt("post", [wrong], scope=dict(include_transcript=False))
        self.assertEqual(out["product_delivery"]["youtube"]["post"]["state"], "failed")
        self.assertEqual(out["count"], 0)
        row = dict(url="https://mp.weixin.qq.com/s/example", title="Directory", delivered=["metrics"],
                   failed=[], metrics={"read_count":123})
        out = receipt("post", [job("wechat_mp", 1, articles=[row])], scope={"products":["content","metrics"]})
        self.assertEqual(out["product_delivery"]["wechat"]["post"]["state"], "limited")

    def test_identical_targets_preserve_occurrences(self):
        for source in ("free", "auto"):
            for failed_first in (True, False):
                reg = default_registry(api_key="")
                events = [RuntimeError("failure"), ([account("sample", 4)], {}, {})]
                source_events = events if failed_first else events[::-1]
                if source == "free":
                    reg.get("social_free")._fetch_one = Mock(side_effect=source_events)
                else:
                    official = reg.get("social_official")
                    official._meta_token = official._meta_ig_uid = "fixture"
                    official._ig_business_discovery = Mock(side_effect=source_events)
                    reg.get("social_free")._fetch_one = Mock(side_effect=RuntimeError("no fallback"))
                out = call(reg, "--tier", source, "profiles", "instagram:sample", "instagram:sample",
                           "--no-posts", "--review-gaps")
                expected = ["failed", "observed"] if failed_first else ["observed", "failed"]
                self.assertEqual([i["products"]["profile"]["state"] for i in out["input_delivery"]], expected)
                self.assertEqual([g["input"] for g in out["follow_up"]["product_gaps"]], [expected.index("failed")+1])
                self.assertFalse(out["follow_up"]["candidates"])

    def test_empty_is_consistent_in_auto_and_plan_status(self):
        reg = default_registry(api_key="")
        empty = job("wechat_mp", 1, comments=[], count=0)
        env = reg.get("social_sba")._to_envelope("comments", dict(items=[empty]), 200)
        merged = reg.get("social_tiered")._merge_envelopes("comments", [("paid", env)])
        self.assertEqual(merged.status, "completed")
        result = annotate_steps(dict(status="completed", delivered_stage="comments", results=[empty["result"]]))
        self.assertEqual(result["stage_delivery"]["comments"]["state"], "empty")
