"""Offline CLI, routing, approval and status checks. No credentials or transport."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import Mock, patch

from yichen_research import cli, gap_quote, task_plan
from yichen_research.core.interface import QuoteResult, ResearchEnvelope
from yichen_research.gap_merge import merge_gaps
from yichen_research.gap_review import Review, post_key
from yichen_research.providers.social_sba.client import DEFAULT_BASE_URL, SocialBatchError
from yichen_research.providers.social_tiered.router import TieredSocialProvider


SHORT = "https://weixin.qq.com/sph/AwsGU4v7Fd"
PREVIEW = "https://channels.weixin.qq.com/finder-preview/pages/sph?id=AwsGU4v7Fd"
CHANNEL = "wechat_channels:hello@finder:123456789"
CASES = (
    (["search", "--search-type", "user", "--query", "twitter:coffee:tea"], "accounts", "x:coffee:tea"),
    (["search", "--search-type", "accounts", "--platform", "x", "--query", "coffee:tea"], "accounts", "x:coffee:tea"),
    (["collection", CHANNEL], "collection", CHANNEL),
    (["hot", "twitter"], "trending", "x:hot"),
)


def empty(action="search"):
    return ResearchEnvelope("social_sba", "social", action, "completed")


def estimate(action, target, mode=None, *, limit=20, budget=None):
    platform, value = target.split(":", 1) if action == "search" else ("wechat_channels", target)
    row = dict(platform=platform, input=value, canonical=value, valid=True, estimated_credits=5)
    raw = dict(action=action, total_items=1, valid_items=1, invalid_items=0, duplicate_items=0,
               estimated_total_credits=5, reserved_total_credits=5, estimate_is_minimum=False,
               unexpanded_links=0, items=[row])
    if action == "search":
        raw.update(requested_limit=limit, search_type=mode)
        row.update(effective_limit=min(limit, 20))
    else:
        raw.update(unexpanded_links=1)
        row.update(canonical=SHORT, unexpanded=True)
        if budget:
            raw.update(max_total_credits_paid_tier=budget, max_total_credits_free_tier=5,
                       transcript_pricing={"transcript_budget_credits": budget})
            row.update(max_credits_paid_tier=budget)
    return QuoteResult("social_sba", action, 1, 1, 0, estimated_credits=5, reserved_credits=5,
                       items=[row], raw=raw)


class NinePaths(unittest.TestCase):
    def setUp(self):
        self.sba = Mock()
        self.sba.client.has_api_key = self.sba.client.guarded_orders = True
        self.sba.client.base_url = DEFAULT_BASE_URL
        self.sba.budget_allowed.side_effect = lambda opts: (opts.get("max_credits") or 0) > 0
        self.sba.auto_receipt.return_value = ("identity", None)
        self.sba._receipts.return_value = None
        self.sba.search.side_effect = lambda *a, **kw: empty()
        self.sba.fetch.side_effect = lambda *a, **kw: empty("post")
        self.free, self.official, self.local = Mock(), Mock(), Mock()
        self.official.can_handle.return_value = self.local.auto_enabled = False
        self.local.can_handle.return_value = False
        self.router = TieredSocialProvider(free_provider=self.free, official_provider=self.official,
                                           local_provider=self.local, sba_provider=self.sba)
        registry = {"social": self.router, "social_tiered": self.router, "social_free": self.free,
                    "social_sba": self.sba, "social_official": self.official}
        for p in (patch.object(cli, "default_registry", return_value=registry),
                  patch.object(cli, "_autoload_dotenv", return_value={}),
                  patch.object(gap_quote, "SocialBatchProvider", return_value=self.sba)):
            p.start()
            self.addCleanup(p.stop)

    def invoke(self, argv, expected=0):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()):
            code = cli.main(argv)
        self.assertEqual(code, expected, (argv, out.getvalue()))
        return json.loads(out.getvalue())

    def test_paid_aliases_and_canonical_targets(self):
        for argv, mode, target in CASES:
            with self.subTest(argv=argv):
                self.invoke([*argv, "--tier", "sba", "--max-credits", "50"])
                args, opts = self.sba.search.call_args
                self.assertEqual((args[0], opts["search_type"], opts["max_credits"]), ([target], mode, 50))
                self.assertFalse(opts.get("platform"))
        self.sba.fetch.assert_not_called()

    def test_quote_kinds_and_scope(self):
        for mode, target, product in (("posts", "x:tea:milk", "search_posts"),
                                      ("accounts", "x:tea:milk", "search_accounts"),
                                      ("collection", CHANNEL, "collection"), ("trending", "x:hot", "trending")):
            self.sba.quote.return_value = estimate("search", target, mode)
            data = self.invoke(["quote", "--action", "search", "--search-type", mode, "--target", target])
            args, opts = self.sba.quote.call_args
            self.assertEqual(args, ("search", [target]))
            self.assertEqual(opts["search_type"], "content" if mode == "posts" else mode)
            self.assertEqual(data["requested_products"], [product])

    def test_never_drop_filters_or_spend_without_approval(self):
        for argv, _, _ in CASES:
            self.invoke([*argv, "--tier", "sba"], 2)
        for argv in (["hot", "x", "--region", "US"], ["hot", "x", "--board", "local"],
                     ["collection", "youtube:PL123456789", "--feed-kind", "popular"],
                     ["collection", "youtube:UC" + "x"*22], ["collection", "tiktok:@author"],
                     ["search", "--search-type", "user", "--query", "x:abc", "--sort", "latest"]):
            self.invoke([*argv, "--tier", "sba", "--max-credits", "50"], 2)
        self.sba.search.assert_not_called()
        self.sba.fetch.assert_not_called()

    def test_transcript_budget_is_explicit_and_bound(self):
        flag = ["--transcript-budget-credits", "800"]
        self.sba.quote.return_value = estimate("post", SHORT, budget=800)
        self.invoke(["quote", "--action", "post", "--target", SHORT, "--include-transcript", *flag])
        self.assertEqual(self.sba.quote.call_args.kwargs["transcript_budget_credits"], 800)
        cmd = ["posts", SHORT, "--include-transcript"]
        self.invoke([*cmd, *flag, "--tier", "sba", "--max-credits", "800"])
        self.assertEqual(self.sba.fetch.call_args.kwargs["transcript_budget_credits"], 800)
        self.invoke([*cmd, "--tier", "sba", "--max-credits", "800"])
        self.assertNotIn("transcript_budget_credits", self.sba.fetch.call_args.kwargs)
        for bad in (["posts", SHORT, *flag], [*cmd, flag[0], "0"], [*cmd, flag[0], "-1"],
                    ["quote", "--action", "comments", "--target", SHORT, "--include-transcript", *flag]):
            self.invoke(bad, 2)
        parser = cli.build_parser()
        review = Review(parser.parse_args([*cmd, *flag]))
        self.assertEqual(review.params["transcript_budget_credits"], 800)
        for altered in (cmd, [*cmd, flag[0], "801"]):
            with self.assertRaises(ValueError):
                Review(parser.parse_args(altered)).selected(review.selector([1]))

    def test_channels_only_strict_guarded_quotes(self):
        self.assertTrue(post_key("wechat_channels", SHORT))
        self.assertEqual(post_key("wechat_channels", SHORT), post_key("wechat_channels", PREVIEW))
        for bad in (SHORT+"?key=secret", PREVIEW+"&id=other", PREVIEW+"#x",
                    SHORT.replace("weixin.", "evil.weixin."), PREVIEW.replace("/pages/", "/private/")):
            self.assertIsNone(post_key("wechat_channels", bad))
        for url in (SHORT, PREVIEW):
            args = cli.build_parser().parse_args(["posts", url, "--include-transcript", "--transcript-budget-credits", "800"])
            review = Review(args)
            positions, targets = review.selected(review.selector([1]))
            self.assertEqual(targets, [url])
            q = estimate("post", targets[0], budget=800)
            check = lambda: gap_quote._terms(review, positions, targets, q, 800, guarded=True)
            self.assertTrue(check())
            with self.assertRaises(SocialBatchError):
                gap_quote._terms(review, positions, targets, q, 800, guarded=False)
            for field, value in (("canonical", SHORT+"Z"), ("platform", "wechat_mp"), ("input", SHORT+"Y"),
                                 ("input", SHORT if url == PREVIEW else PREVIEW), ("max_credits_paid_tier", 601)):
                with patch.dict(q.items[0], {field: value}), self.assertRaises(SocialBatchError):
                    check()
            q.raw.pop("max_total_credits_paid_tier")
            with self.assertRaises(SocialBatchError):
                check()

    def test_fixed_channels_share_requires_full_hold_and_exact_input(self):
        for url in (SHORT, PREVIEW):
            review = Review(cli.build_parser().parse_args(["posts", url]))
            positions, targets = review.selected(review.selector([1]))
            quote = estimate("post", url)
            check = lambda: gap_quote._terms(review, positions, targets, quote, 5, guarded=True)
            self.assertTrue(check())
            for key, value in (("unexpanded_links", 0), ("estimate_is_minimum", True),
                               ("reserved_total_credits", None), ("reserved_total_credits", 4)):
                with patch.dict(quote.raw, {key: value}), self.assertRaises(SocialBatchError):
                    check()
        for other in ("https://v.douyin.com/abcdef/", "https://b23.tv/demo", SHORT+"?token=x"):
            review = Review(cli.build_parser().parse_args(["posts", other]))
            with self.assertRaises(ValueError):
                review.selected(review.selector([1]))

    def test_transcript_gap_recovery_needs_budget_proof(self):
        cmd = ["posts", PREVIEW, "--include-transcript", "--transcript-budget-credits", "800"]
        plan = Review(cli.build_parser().parse_args(cmd)).selector([1])
        self.sba.checked_quote.return_value = estimate("post", PREVIEW, budget=800)
        self.sba.quote_ceiling.return_value = 800
        quote = self.invoke([*cmd, "--quote-gaps", plan])
        fill = ["--fill-gaps", quote["confirmation"], "--max-credits", "800"]
        self.invoke([*cmd, *fill])
        opts = self.sba.fetch.call_args.kwargs
        self.assertEqual(opts["transcript_budget_credits"], 800)
        opts["_review_quote"](self.sba.checked_quote.return_value, 800)
        self.invoke([*cmd, *fill, "--recover-batch", "unknown"], 2)
        self.sba.fetch_batch.assert_not_called()
        self.invoke([*cmd[:-1], "801", *fill], 2)
        self.invoke(["posts", SHORT, *cmd[2:], *fill], 2)
        self.sba.fetch.assert_called_once()

    def test_plan_trending_and_steps(self):
        self.sba.client.plan.return_value = {"steps": [{"kind": "trending"}]}
        data = self.invoke(["plan", "--goal", "trending", "--platform", "x"])
        self.assertEqual(data["step_products"], ["trending"])
        self.assertEqual(self.sba.client.plan.call_args.args[0].get("query", "hot"), "hot")
        self.invoke(["plan", "--goal", "trending", "--platform", "x", "--query", "JP"], 2)
        body = {"steps": [{"kind": "search", "search_type": "accounts"}, {"kind": "collection"}]}
        self.assertEqual(task_plan.annotate_steps(body)["step_products"], ["search_accounts", "collection"])

    def test_plan_status_uses_typed_rows(self):
        for kind, platform, row in (
                ("trending", "x", dict(title="Topic", position=1)),
                ("collection", "youtube", dict(id="abcdefghijk", title="Member", position=1)),
                ("search_accounts", "x", dict(id="20", name="Jane", handle="jane"))):
            with self.subTest(kind=kind):
                self.sba.client.plan_status.return_value = dict(delivered_stage=kind, status="completed",
                    results=[dict(row, platform=platform)], steps=[dict(kind=kind)])
                data = self.invoke(["plan-status", "plan_abc"])
                self.assertEqual(data["stage_delivery"][kind]["state"], "observed")
                self.assertEqual(data["step_products"], [kind])

    def test_legacy_planner_cannot_substitute_works(self):
        old = dict(status="ready", goal="search", steps=[{"kind": "search"}], plan_id="a"*64)
        self.sba.client.plan.return_value = old
        for args in (["--intent", "帮我搜20个咖啡相关的账号", "--platform", "x", "--query", "咖啡"],
                     ["--intent", "查看抖音热榜", "--platform", "douyin", "--query", "hot"],
                     ["--intent", "查看播放列表", "--platform", "youtube", "--query", "PL01234567890"],
                     ["--goal", "search_accounts", "--platform", "x", "--query", "coffee"]):
            with self.subTest(args=args):
                data = self.invoke(["plan", *args], 2)
                self.assertNotIn("plan_id", data)
                self.assertIn("--goal", data["error"])
                self.invoke(["run-plan", *args, "--tier", "sba", "--confirm", "--plan-id", "a"*64,
                             "--request-id", "request-1", "--max-credits", "300"], 2)
                self.sba.client.run_plan.assert_not_called()
        self.invoke(["quote", "--action", "search", "--platform", "x", "--target", "咖啡",
                     "--intent", "找咖啡博主"], 2)
        self.invoke(["plan", "--intent", "查看抖音热榜", "--platform", "douyin"], 2)
        self.invoke(["plan", "--intent", "查看抖音热榜"], 2)
        self.assertEqual(self.invoke(["plan", "--platform", "x", "--intent", "搜作品「热榜」",
                                      "--query", "热榜"])["step_products"], ["search_posts"])

    def test_public_account_terms_and_chart_dates(self):
        self.sba.client.plan.return_value = dict(goal="search_accounts", steps=[{"kind":"search_accounts"}])
        for platform, query, intent in (("wechat_mp", "咖啡", "列出20个咖啡公众号"), ("douyin", "实时", "搜'实时'账号")):
            self.invoke(["plan", "--platform", platform, "--query", query, "--intent", intent])
            self.assertEqual(self.sba.client.plan.call_args.args[0]["goal"], "search_accounts")
        self.sba.client.plan.reset_mock()
        for date in ("20251201", "2025.12.01", "12月1日"):
            self.invoke(["plan", "--platform", "douyin", "--intent", f"查{date}的热榜"], 2)
        self.sba.client.plan.assert_not_called()

    def test_typed_plan_run_requires_same_requoted_id_and_mode(self):
        args = ["--intent", "帮我搜20个咖啡相关的账号", "--platform", "twitter", "--query", "咖啡"]
        run = ["run-plan", *args, "--tier", "sba", "--confirm", "--plan-id", "a"*64,
               "--request-id", "request-1", "--max-credits", "300"]
        offer = dict(status="ready", goal="search_accounts", steps=[{"kind": "search_accounts",
                     "search_type": "accounts"}], platform="x", plan_id="a"*64)
        self.sba.client.plan.return_value = offer
        self.sba.client.run_plan.return_value = dict(status="queued")
        self.invoke(["plan", *args])
        self.assertEqual(self.sba.client.plan.call_args.args[0]["goal"], "search_accounts")
        for change in (dict(steps=[{"kind": "search_accounts", "search_type": "posts"}]),
                       dict(steps=[]), dict(platform="weibo"), dict(plan_id="b"*64)):
            with patch.dict(offer, change):
                self.invoke(run, 2)
        self.sba.client.run_plan.assert_not_called()
        self.invoke(run)
        self.sba.client.run_plan.assert_called_once()
        self.invoke(["plan", "--intent", "美国地区热榜", "--platform", "tiktok"], 2)
        self.invoke(["plan", "--intent", "搜账号和合集", "--platform", "x", "--query", "coffee"], 2)

    def test_auto_receipt_guard_and_no_author_or_regional_fallback(self):
        for cmd, mode, target in (CASES[0], CASES[2], (["hot", "tiktok"], "trending", "tiktok:hot"),
                                  (["collection", "tiktok:123456789"], "collection", "tiktok:123456789")):
            with self.subTest(cmd=cmd):
                self.sba.reset_mock()
                public = self.invoke([*cmd, "--review-gaps"], 2)
                self.assertIn("plan", public["follow_up"])
                self.sba.auto_receipt.assert_not_called()
                self.sba.search.assert_not_called()
                self.invoke([*cmd, "--max-credits", "90"], 2)
                self.assertEqual(self.sba.auto_receipt.call_args.args[:2], ("search", [target]))
                self.assertEqual(self.sba.search.call_args.args, ([target],))
                self.assertEqual(self.sba.search.call_args.kwargs["search_type"], mode)
                self.assertEqual(self.sba.search.call_args.kwargs["_auto_receipt"], "identity")
        self.free.fetch.assert_not_called()
        pending = empty()
        pending.status = "queued"
        self.sba.auto_receipt.return_value = ("identity", pending)
        self.sba.search.reset_mock()
        self.invoke(["hot", "x", "--max-credits", "90"])
        self.sba.search.assert_not_called()
        self.free.fetch.assert_not_called()

    def test_auto_retries_only_matching_input(self):
        for code, value in (("search_unavailable", "wrong"), ("public_timeout", "right"),
                            ("empty_result", "right"), ("search_unavailable", "right")):
            self.free.search.return_value = ResearchEnvelope("social_free", "social", "search", "failed",
                errors=[dict(platform="bilibili", query=value, code=code)])
            self.router.search(["bilibili:right"], search_type="accounts", max_credits=10)
        self.sba.search.assert_called_once()
        self.assertEqual(self.sba.search.call_args.args, (["bilibili:right"],))
        self.assertEqual(self.free.search.call_args.kwargs["search_type"], "user")

    def test_ambiguous_youtube_name_cannot_buy_or_return_an_author_feed(self):
        self.free.fetch.return_value = empty("collection")
        self.router.fetch("collection", ["youtube:ExampleChannel"], max_credits=50)
        self.free.fetch.assert_not_called()
        self.sba.search.assert_not_called()
        with self.assertRaises(ValueError):
            self.router.search([dict(platform="x", query="hot", region="JP")],
                               search_type="trending", tier="sba", max_credits=50)
        self.sba.search.assert_not_called()

    def test_gap_quote_fill_and_merge(self):
        for argv, mode, target in (CASES[0], CASES[2], (["hot", "threads"], "trending", "threads:hot")):
            with self.subTest(mode=mode):
                cmd = [*argv, "--limit", "20"]
                free = self.invoke([*cmd, "--tier", "free", "--review-gaps"], 2)
                plan = free["follow_up"]["plan"]
                q = estimate("search", target, mode)
                self.sba.checked_quote.return_value = q
                self.sba.quote_ceiling.return_value = 5
                quoted = self.invoke([*cmd, "--quote-gaps", plan])
                self.assertFalse(quoted["submitted"])
                self.assertEqual(self.sba.checked_quote.call_args.args,
                                 ("search", [target], {"limit": 20, "search_type": mode}))
                platform, query = target.split(":", 1)
                def send(values, **opts):
                    self.assertEqual(values, [target])
                    opts["_review_quote"](q, 5)
                    scope = dict(limit=20, sort="relevance", search_type=mode)
                    payload = dict(batch=dict(action="search", total=1, scope=scope),
                                   items=[dict(platform=platform, target=query, search_type=mode)])
                    self.assertTrue(opts["_match_batch"](payload, "b"))
                    with patch.dict(scope, search_type="posts"):
                        self.assertFalse(opts["_match_batch"](payload, "b"))
                    from yichen_research.providers.social_sba.adapter import SocialBatchProvider
                    hit = dict(id="42", handle="abc") if mode == "accounts" else dict(id="42", title="A", position=1)
                    items = SocialBatchProvider._normalize_result("search", platform, query,
                        dict(search_type=mode, items=[hit]))
                    return ResearchEnvelope("social_sba", "social", "search", "completed", items=items,
                        batch_id="b", billing=dict(charged_credits=5), coverage={"_jobs": [
                            dict(start=0, stop=1, state="completed", platform=platform, _target=query, search_type=mode)]})
                self.sba.search.side_effect = send
                paid = self.invoke([*cmd, "--fill-gaps", quoted["confirmation"], "--max-credits", "5"])
                merged = merge_gaps(free, paid)
                self.assertEqual(merged["count"], 1)
                self.assertEqual(merged["product_gaps"], [])
                with patch.dict(free["follow_up"], search_type="posts"), self.assertRaises(ValueError):
                    merge_gaps(free, paid)
                with patch.dict(q.raw, search_type="posts"):
                    self.invoke([*cmd, "--quote-gaps", plan], 2)
